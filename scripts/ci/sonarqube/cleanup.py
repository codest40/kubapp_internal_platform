import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import reuse
import yaml

from .api import SonarQubeAPI
from .config import load_config, generate_project_key

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error

logger = logging.getLogger(__name__)
PROJECT_PREFIX = "kubapp_"
PAGE_SIZE = 500

PROJECT_ROOT = Path(reuse.get_root())
ANALYSIS_STATE_FILE = (
    PROJECT_ROOT
    / "gitops"
    / "state"
    / "sonarqube_analysis_state.json"
)

COMPATIBILITY_FILE = (
    Path(__file__).resolve().parent
    / "manifests"
    / "compatibility"
    / "default.yml"
)


class SonarQubeCleanupError(RuntimeError):
    pass

def enter_error(error, app_name="general_report", stage="sonarqube_cleanup"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise SonarQubeCleanupError(error)

def load_project_api_config(app_name):
    try:
        with COMPATIBILITY_FILE.open(
            "r",
            encoding="utf-8",
        ) as file:
            compatibility = yaml.safe_load(file)
    except (OSError, yaml.YAMLError) as exc:
        error = f"Unable to load SonarQube compatibility configuration: {exc}"
        enter_error(error, app_name=app_name)
    try:
        return compatibility["compatibility"]["api"]["projects"]
    except (TypeError, KeyError) as exc:
        error = f"Project API configuration is missing from compatibility file. {exc}"
        enter_error(error, app_name=app_name)

def get_active_projects(classified_apps):
    """
    Generate the SonarQube project keys for all classified components.
    Components remain protected even if their CI execution subsequently fails.
    """
    if not isinstance(classified_apps, dict):
        error = "classified_apps must be a dictionary."
        enter_error(error)

    active_projects = {}
    for components in classified_apps.values():
        if not isinstance(components, list):
            error = "Invalid classified_apps structure: components must be lists."
            enter_error(error)
        for component in components:
            if not isinstance(component, dict):
                error = "Invalid classified component: expected a dictionary."
                enter_error(error)
            app_name = component.get("app") or "general_report"
            if not app_name:
              app_name="general_report"
            try:
                app_name = component["app"]
                component_dir = component["component_dir"]
                runtime = component["runtime"]
            except (KeyError, TypeError) as exc:
                error = f"A classified component is missing required information. {exc}"
                enter_error(error, app_name=app_name)

            if not isinstance(app_name, str) or not app_name.strip():
                error = "A classified component has an invalid application name."
                enter_error(error, app_name="general_report")

            app_name = app_name.strip()
            project_key = generate_project_key(
                app_name=app_name,
                component_dir=component_dir,
            )

            active_projects[project_key] = {
                "app": app_name,
                "runtime": runtime,
                "component_dir": str(component_dir),
            }

    return active_projects


def call_project_api(api, projects_config, operation, parameters=None):
    """
    Execute a project API operation using compatibility mappings.
    """
    app_name="general_report"
    try:
        operation_config = projects_config[operation]
        method = operation_config["method"]
        endpoint = operation_config["endpoint"]
        parameter_mapping = operation_config.get("parameters", {})

    except (KeyError, TypeError) as exc:
        error = f"Invalid project API configuration for: {operation}. {exc}"
        enter_error(error, app_name=app_name)
    mapped_parameters = {}

    for logical_name, value in (parameters or {}).items():
        api_name = parameter_mapping.get(logical_name)

        if not api_name:
            error = (
                f"No API parameter mapping for '{logical_name}' "
                f"in project operation '{operation}'."
            )
            enter_error(error, app_name=app_name)
        mapped_parameters[api_name] = value

    if method.upper() == "GET":
        return api.get(endpoint, mapped_parameters)

    if method.upper() == "POST":
        return api.post(endpoint, mapped_parameters)
    error = (
        f"Unsupported HTTP method in project operation '{operation}': "
        f"{method}"
    )
    enter_error(error, app_name=app_name)


def get_all_projects(api, projects_config):
    """
    Retrieve every SonarQube project using pagination.
    Refuses to continue if pagination metadata is incomplete, preventing
    cleanup from operating on a potentially incomplete project inventory.
    """
    all_projects = []
    page = 1
    expected_total = None

    while True:
        response = call_project_api(
            api=api,
            projects_config=projects_config,
            operation="search",
            parameters={
                "page": page,
                "page_size": PAGE_SIZE,
            },
        )

        if not isinstance(response, dict):
            error = "SonarQube returned an invalid project search response."
            enter_error(error)

        components = response.get("components")
        paging = response.get("paging")

        if not isinstance(components, list):
            error = (
                "Project search response does not contain "
                "a valid components list."
            )
            enter_error(error)

        if not isinstance(paging, dict):
            error = (
                "Project search response does not contain "
                "pagination metadata."
            )
            enter_error(error)

        try:
            total = int(paging["total"])
            page_index = int(paging["pageIndex"])
            page_size = int(paging["pageSize"])

        except (KeyError, TypeError, ValueError) as exc:
            error = f"SonarQube returned invalid pagination metadata. {exc}"
            enter_error(error)

        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            error = (
                "SonarQube project inventory changed during pagination."
            )
            enter_error(error)

        if page_index != page or page_size < 1:
            error = "Unexpected SonarQube pagination response."
            enter_error(error)

        all_projects.extend(components)

        logger.info(
            "Retrieved SonarQube project page %s: %s/%s projects",
            page,
            len(all_projects),
            expected_total,
        )

        if len(all_projects) >= expected_total:
            break

        if not components:
            error = (
                "SonarQube returned an empty page before all projects "
                "were retrieved."
            )
            enter_error(error)
        page += 1

    if len(all_projects) != expected_total:
        error = (
            "Project inventory is incomplete. "
            f"Expected {expected_total}, retrieved {len(all_projects)}."
        )
        enter_error(error)
    return all_projects

def parse_analysis_date(value):
    """Parse an ISO-formatted timestamp and normalize it to UTC."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def update_sonarqube_projects(successful_apps):
    """
    Update the analysis state of successfully built KUBAPP components.
    Existing project records are preserved. Only components included
    in successful_apps receive an updated analyzed_at timestamp.
    """
    if not isinstance(successful_apps, dict):
        error = "successful_apps must be a dictionary."
        enter_error(error)

    if not successful_apps:
        logger.info(
            "No successfully built applications to update "
            "in SonarQube analysis state."
        )
        return

    state_file = ANALYSIS_STATE_FILE
    try:
        state_file.parent.mkdir(parents=True,  exist_ok=True)
    except (OSError, json.JSONDecodeError) as exc:
            error = f"Unable to create SonarQube analysis state dir: {exc}"
            enter_error(error)
    if state_file.exists():
        try:
            with state_file.open("r", encoding="utf-8") as file:
                state = json.load(file)
        except (OSError, json.JSONDecodeError) as exc:
            error = f"Unable to read SonarQube analysis state: {exc}"
            enter_error(error)
        if not isinstance(state, dict):
            error = "SonarQube analysis state must contain a JSON object."
            enter_error(error)
    else:
        state = {}

    analyzed_at = datetime.now(timezone.utc).isoformat()
    updated_projects = []
    for app_name, app_result in successful_apps.items():
        if not isinstance(app_name, str) or not app_name.strip():
            error = "Successful application has an invalid name."
            enter_error(error)

        if not isinstance(app_result, dict):
            error = f"Invalid build result for application: {app_name}"
            enter_error(error)
        component_path = app_result.get("path")
        runtime = app_result.get("runtime")

        if not isinstance(component_path, str) or not component_path.strip():
            error = f"Missing component path for application: {app_name}"
            enter_error(error)

        if not isinstance(runtime, str) or not runtime.strip():
            error = f"Missing runtime for application: {app_name}"
            enter_error(error)

        relative_path = Path(component_path)
        if relative_path.is_absolute():
            error = f"Component path must be relative: {app_name}"
            enter_error(error)

        component_dir = (PROJECT_ROOT / relative_path).resolve()
        try:
            component_dir.relative_to(PROJECT_ROOT.resolve())

        except ValueError as exc:
            error = f"Component path is outside the project root: {app_name}. {exc}"
            enter_error(error)

        project_key = generate_project_key(
            app_name=app_name,
            component_dir=component_dir,
        )

        state[project_key] = {
            "app": app_name,
            "runtime": runtime,
            "component_path": component_path,
            "analyzed_at": analyzed_at,
        }
        updated_projects.append(project_key)

    temporary_file = state_file.with_suffix(
        state_file.suffix + ".tmp"
    )

    try:
        with temporary_file.open("w", encoding="utf-8") as file:
            json.dump(
                state,
                file,
                indent=4,
            )
            file.write("\n")
        temporary_file.replace(state_file)

    except OSError as exc:
        if temporary_file.exists():
            temporary_file.unlink()

        error = f"Unable to update SonarQube analysis state: {exc}"
        enter_error(error)
    logger.info(
        "Updated SonarQube analysis state for %s application(s): %s",
        len(updated_projects),
        updated_projects,
    )


def load_sonarqube_analysis_state():
    """
    Load KUBAPP's local SonarQube analysis history.
    """
    if not ANALYSIS_STATE_FILE.exists():
        logger.warning(
            "SonarQube analysis state file does not exist: %s",
            ANALYSIS_STATE_FILE,
        )
        return {}

    try:
        with ANALYSIS_STATE_FILE.open(
            "r",
            encoding="utf-8",
        ) as file:
            state = json.load(file)

    except (OSError, json.JSONDecodeError) as exc:
        error = f"Unable to load SonarQube analysis state: {exc}"
        enter_error(error)

    if not isinstance(state, dict):
        error = "SonarQube analysis state must contain a JSON object."
        enter_error(error)
    for project_key, record in state.items():
        if not isinstance(project_key, str) or not isinstance(record, dict):
            error =  "Invalid record in SonarQube analysis state."
            enter_error(error)
    return state


def get_state_analysis_date(project_key, record):
    """
    Validate a local state record against its SonarQube project identity.
    Returns the parsed analyzed_at timestamp only when the record
    matches the expected project key.
    """
    if not isinstance(record, dict):
        return None

    app_name = record.get("app")
    runtime = record.get("runtime")
    component_path = record.get("component_path")
    analyzed_at = record.get("analyzed_at")

    if not all(
        isinstance(value, str) and value.strip()
        for value in (
            app_name,
            runtime,
            component_path,
            analyzed_at,
        )
    ):
        logger.warning(
            "Ignoring incomplete SonarQube state record: %s",
            project_key,
        )
        return None

    relative_path = Path(component_path)

    if relative_path.is_absolute():
        logger.warning(
            "Ignoring state record with absolute component path: %s",
            project_key,
        )
        return None

    component_dir = (
        PROJECT_ROOT / relative_path
    ).resolve()

    try:
        component_dir.relative_to(PROJECT_ROOT.resolve())

    except ValueError:
        logger.warning(
            "Ignoring state record with path outside project root: %s",
            project_key,
        )
        return None

    expected_key = generate_project_key(
        app_name=app_name,
        component_dir=component_dir,
    )

    if expected_key != project_key:
        logger.warning(
            "Ignoring mismatched SonarQube state record: %s",
            project_key,
        )
        return None

    return parse_analysis_date(analyzed_at)


def find_stale_projects(
    projects,
    active_projects,
    retention_days,
    analysis_state=None,
):
    """
    Identify inactive KUBAPP projects whose last analysis exceeds retention.
    Date priority:
        1. SonarQube lastAnalysisDate
        2. KUBAPP analyzed_at
        3. Retain if neither date is available
    """
    if retention_days < 1:
        error = "retention_days must be greater than zero."
        enter_error(error)
    if analysis_state is None:
        analysis_state = {}

    cutoff = datetime.now(timezone.utc) - timedelta(
        days=retention_days
    )

    candidates = []
    skipped = []

    for project in projects:
        project_key = project.get("key")

        if not isinstance(project_key, str):
            continue

        # Never touch projects outside KUBAPP's namespace.
        if not project_key.startswith(PROJECT_PREFIX):
            continue

        # Protect all components in the current application inventory.
        if project_key in active_projects:
            continue

        # Prefer SonarQube's analysis date.
        last_analysis = parse_analysis_date(
            project.get("lastAnalysisDate")
        )

        date_source = "SonarQube"
        # Fall back to KUBAPP's locally maintained timestamp.
        if last_analysis is None:
            state_record = analysis_state.get(project_key)

            if state_record is not None:
                last_analysis = get_state_analysis_date(
                    project_key=project_key,
                    record=state_record,
                )

            date_source = "KUBAPP state"

        # No reliable date: retain the project.
        if last_analysis is None:
            skipped.append({
                "key": project_key,
                "name": project.get("name"),
                "reason": "No valid analysis date available",
            })
            continue

        if last_analysis < cutoff:
            candidates.append({
                "key": project_key,
                "name": project.get("name"),
                "last_analysis": last_analysis,
                "date_source": date_source,
            })

    return candidates, skipped


def delete_project(api, projects_config, project_key):
    call_project_api(
        api=api,
        projects_config=projects_config,
        operation="delete",
        parameters={
            "project_key": project_key,
        },
    )


def cleanup_projects(
    classified_apps,
    retention_days=60,
    dry_run=True,
):
    """
    Find and optionally delete stale KUBAPP SonarQube projects.
    dry_run=True:
        Report deletion candidates without deleting anything.
    dry_run=False:
        Delete projects identified as stale.
    """
    if not isinstance(dry_run, bool):
        error = "dry_run must be a boolean."
        enter_error(error)

    app_name="general_report"
    config = load_config(app_name)
    if not config:
        error = "SonarQube is disabled. Cleanup cannot proceed."
        enter_error(error)
    active_projects = get_active_projects(classified_apps)
    if not active_projects:
        error = (
            "No active components were identified. "
            "Refusing to run cleanup without an active project inventory."
        )
        enter_error(error)

    api = SonarQubeAPI(config, app_name)
    projects_config = load_project_api_config(app_name)

    logger.info("=" * 70)
    logger.info("KUBAPP SonarQube project cleanup")
    logger.info("Retention period: %s days", retention_days)
    logger.info("Active components: %s", len(active_projects))
    logger.info("Execution mode: %s", "DRY RUN" if dry_run else "DELETE")
    logger.info("=" * 70)

    projects = get_all_projects(
        api=api,
        projects_config=projects_config,
    )

    analysis_state = load_sonarqube_analysis_state()
    candidates, skipped = find_stale_projects(
        projects=projects,
        active_projects=active_projects,
        retention_days=retention_days,
        analysis_state=analysis_state,
    )

    logger.info("Total SonarQube projects: %s", len(projects))
    logger.info("Protected active projects: %s", len(active_projects))
    logger.info("Stale projects identified: %s", len(candidates))
    logger.info("Projects skipped: %s", len(skipped))

    deleted = []
    failed = []

    for candidate in candidates:
        project_key = candidate["key"]
        logger.info(
            "Stale project: %s | Last analysis: %s | Date source: %s",
            project_key,
            candidate["last_analysis"].isoformat(),
            candidate["date_source"],
        )

        if dry_run:
            continue

        try:
            delete_project(
                api=api,
                projects_config=projects_config,
                project_key=project_key,
            )

            deleted.append(project_key)

            logger.info(
                "Successfully deleted SonarQube project: %s",
                project_key,
            )

        except Exception as exc:
            failed.append({
                "key": project_key,
                "error": str(exc),
            })

            logger.error(
                "Failed to delete SonarQube project %s: %s",
                project_key,
                exc,
            )

    for project in skipped:
        logger.warning(
            "Retaining project %s: %s",
            project["key"],
            project["reason"],
        )

    report = {
        "total_projects": len(projects),
        "active_projects": len(active_projects),
        "stale_candidates": len(candidates),
        "skipped_projects": len(skipped),
        "deleted_projects": deleted,
        "failed_deletions": failed,
        "dry_run": dry_run,
    }
    logger.info("SonarQube cleanup finished: %s", report)
    return report


def run_sonarqube_cleanup(classified_apps, successful_apps):
    """
    Update successful application records, then optionally run cleanup.
    Cleanup is skipped if the local state update fails, preventing
    deletion decisions based on outdated local analysis history.
    """
    try:
        update_sonarqube_projects(successful_apps)
    except Exception as exc:
        logger.exception(
            "Unable to update SonarQube analysis state. "
            "Skipping cleanup: %s",
            exc,
        )
        return

    enabled = (
        os.getenv("SONAR_CLEANUP_ENABLED", "false")
        .strip()
        .lower()
    )

    if enabled != "true":
        print("SonarQube cleanup is disabled.")
        return

    retention_days = int(
        os.getenv("SONAR_CLEANUP_RETENTION_DAYS", "60")
    )
    if not isinstance(retention_days, int) or retention_days < 1:
        error = "retention_days must be a positive integer."
        enter_error(error)

    delete_enabled = (
        os.getenv("SONAR_CLEANUP_DELETE", "false")
        .strip()
        .lower()
    )

    dry_run = delete_enabled != "true"
    print(
        "Starting SonarQube cleanup: "
        f"retention={retention_days} days, "
        f"dry_run={dry_run}"
    )

    try:
        report = cleanup_projects(
            classified_apps=classified_apps,
            retention_days=retention_days,
            dry_run=dry_run,
        )

        print("\nSONARQUBE CLEANUP REPORT")
        print(json.dumps(report, indent=4))

    except Exception as exc:
        print(f"SonarQube cleanup warning: {exc}")
