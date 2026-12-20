import sys
from pathlib import Path

from .config import load_config, generate_project_key
from .adapter import run_analysis
from .result import get_analysis_result
from .provisioner import SonarQubeProvisioner

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error

BASE_DIR = Path(__file__).resolve().parent
MANIFEST_DIR = BASE_DIR / "manifests"


def enter_error(error, app_name="general_report", stage="sonarqube_entry"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)

def _skipped_result(app_name, reason):
    print(
        f"[{app_name}] SonarQube integration skipped: {reason}",
        flush=True,
    )

    return {
        "app_name": app_name,
        "analysis_status": "SKIPPED",
        "quality_gate": "DISABLED",
        "passed": True,
    }


def analyze_source(app_name, component_dir, runtime):
    """
    Provision KUBAPP-managed SonarQube resources,
    execute source analysis, and retrieve the Quality Gate result.
    """

    if not isinstance(app_name, str) or not app_name.strip():
        error = "Invalid application name supplied to SonarQube."
        enter_error(error)

    app_name = app_name.strip()
    config = load_config(app_name)
    if config is None:
        return _skipped_result(
            app_name,
            "integration is disabled.",
        )

    runtime = str(runtime).strip().lower()
    if not runtime or Path(runtime).name != runtime:
        error = f"[{app_name}] Invalid SonarQube runtime: {runtime}"
        enter_error(error, app_name=app_name)

    manifest_path = MANIFEST_DIR / f"{runtime}.yml"
    if not manifest_path.is_file():
        error = (
            f"[{app_name}] SonarQube manifest not found for "
            f"runtime '{runtime}': {manifest_path}"
        )
        enter_error(error, app_name=app_name)

    component_path = Path(component_dir).resolve()
    if not component_path.is_dir():
        error = (
            f"[{app_name}] Invalid component directory: "
            f"{component_path}"
        )
        enter_error(error, app_name=app_name)

    project_key = generate_project_key(
        app_name,
        component_path,
    )

    # Reconcile SonarQube resources before analysis.
    provisioner = SonarQubeProvisioner(
        manifest_path=manifest_path,
        app_name=app_name,
    )

    provisioning_result = provisioner.provision(
        project_key=project_key,
        project_name=app_name,
    )

    if not isinstance(provisioning_result, dict):
        error = "SonarQube provisioner returned an invalid result."
        enter_error(error, app_name=app_name)
    if "enabled" not in provisioning_result:
        error = "SonarQube provisioner result is missing 'enabled'."
        enter_error(error, app_name=app_name)
    if not provisioning_result.get("enabled"):
        return _skipped_result(
            app_name,
            "disabled in the runtime manifest.",
        )

    # Run analysis using the exact project key that was provisioned.
    task = run_analysis(
        config=config,
        app_name=app_name,
        project_key=project_key,
        component_dir=component_path,
        runtime=runtime,
    )

    return get_analysis_result(
        config=config,
        task=task,
        app_name=app_name,
    )


__all__ = ["analyze_source"]
