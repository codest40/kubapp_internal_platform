from __future__ import annotations

import sys
import argparse
import copy
import logging
import re
from pathlib import Path
from typing import Any
import yaml
from .api import SonarQubeAPI
from .config import load_config

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
MANIFEST_DIR = BASE_DIR / "manifests"
COMPATIBILITY_DIR = MANIFEST_DIR / "compatibility"


def enter_error(error, app_name, stage="sonarqube_provisioner"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)


class SonarQubeProvisioner:

    def __init__(
        self,
        manifest_path: str | Path,
        app_name: str = "general_report",
        dry_run: bool = False,
    ):
        if not isinstance(app_name, str) or not app_name.strip():
            raise ValueError("A valid app_name must be supplied.")

        self.app_name = app_name.strip()
        self.manifest_path = Path(manifest_path)
        self.dry_run = dry_run

        self.manifest = self._load_yaml(self.app_name, self.manifest_path)
        sonarqube_config = self.manifest.get("sonarqube", {})

        if not isinstance(sonarqube_config, dict):
            enter_error(
                "The sonarqube manifest section must be a mapping.",
                app_name=self.app_name,
            )

        self.enabled = sonarqube_config.get("enabled", False)

        if not isinstance(self.enabled, bool):
            enter_error(
                "The sonarqube.enabled value must be a boolean.",
                app_name=self.app_name,
            )

        if not self.enabled:
            logger.info(
                "SonarQube provisioning is disabled in the manifest."
            )
            self.config = None
            self.api = None
            self.version = None
            self.compatibility = {}
            self.api_config = {}
            return

        self.config = load_config(app_name=self.app_name)

        if self.config is None:
            enter_error(
                "Cannot initialize SonarQube provisioner: "
                "SonarQube integration is disabled or unavailable.",
                app_name=self.app_name,
            )

        self.api = SonarQubeAPI(
            self.config,
            app_name=self.app_name,
        )

        self.version = self._detect_version()
        self.compatibility = self._load_compatibility()
        self.api_config = self.compatibility["api"]

        logger.info(
            "Connected to SonarQube version %s",
            self.version,
        )

    # ---------------------------------------------------------
    # YAML AND CONFIGURATION
    # ---------------------------------------------------------

    @staticmethod
    def _load_yaml(app_name, path: Path) -> dict:

        if not path.exists():
            enter_error(
                f"Configuration file not found: {path}",
                app_name=app_name,
            )

        try:
            with path.open("r", encoding="utf-8") as file:
                data = yaml.safe_load(file) or {}

        except (OSError, yaml.YAMLError) as exc:
            enter_error(
                f"Could not load SonarQube configuration {path}: {exc}",
                app_name=app_name,
            )

        if not isinstance(data, dict):
            enter_error(
                f"Expected a YAML mapping in {path}",
                app_name=app_name,
            )

        return data

    @staticmethod
    def _deep_merge(
        base: dict[str, Any],
        override: dict[str, Any],
    ) -> dict[str, Any]:

        result = copy.deepcopy(base)

        for key, value in override.items():
            if (
                key in result
                and isinstance(result[key], dict)
                and isinstance(value, dict)
            ):
                result[key] = SonarQubeProvisioner._deep_merge(
                    result[key],
                    value,
                )
            else:
                result[key] = copy.deepcopy(value)

        return result

    # ---------------------------------------------------------
    # SONARQUBE VERSION AND COMPATIBILITY
    # ---------------------------------------------------------

    def _detect_version(self) -> str:

        response = self.api.get("/api/system/status")

        if not isinstance(response, dict):
            enter_error(
                "Invalid response while detecting SonarQube version.",
                app_name=self.app_name,
            )

        version = response.get("version")

        if not isinstance(version, str) or not version.strip():
            enter_error(
                "Could not determine SonarQube server version.",
                app_name=self.app_name,
            )

        return version.strip()

    def _load_compatibility(self) -> dict:

        default_path = COMPATIBILITY_DIR / "default.yml"
        default_data = self._load_yaml(self.app_name, default_path)

        default_compatibility = default_data.get("compatibility")

        if not isinstance(default_compatibility, dict):
            enter_error(
                "Default compatibility configuration is invalid.",
                app_name=self.app_name,
            )

        version_match = re.match(r"^(\d+)\.(\d+)", self.version)

        if not version_match:
            enter_error(
                f"Unsupported SonarQube version format: {self.version}",
                app_name=self.app_name,
            )

        major, minor = version_match.groups()

        version_path = (
            COMPATIBILITY_DIR
            / f"sonarqube_{major}_{minor}.yml"
        )

        if version_path.exists():
            version_data = self._load_yaml(
                self.app_name,
                version_path,
            )

            version_compatibility = version_data.get("compatibility")

            if not isinstance(version_compatibility, dict):
                enter_error(
                    f"Invalid compatibility configuration: {version_path}",
                    app_name=self.app_name,
                )

            compatibility = self._deep_merge(
                default_compatibility,
                version_compatibility,
            )

            logger.info(
                "Loaded version compatibility configuration: %s",
                version_path.name,
            )

        else:
            compatibility = default_compatibility

            logger.warning(
                "No version-specific compatibility file found for %s. "
                "Using default configuration.",
                self.version,
            )

        api_config = compatibility.get("api")

        if not isinstance(api_config, dict):
            enter_error(
                "Compatibility configuration is missing a valid API section.",
                app_name=self.app_name,
            )

        return compatibility

    # ---------------------------------------------------------
    # API ABSTRACTION
    # ---------------------------------------------------------

    def _api_call(
        self,
        category: str,
        operation: str,
        parameters: dict[str, Any] | None = None,
    ) -> dict:

        if not isinstance(parameters, dict) and parameters is not None:
            enter_error(
                "API parameters must be supplied as a dictionary.",
                app_name=self.app_name,
            )

        parameters = parameters or {}

        category_config = self.api_config.get(category)

        if not isinstance(category_config, dict):
            enter_error(
                f"API category is not configured: {category}",
                app_name=self.app_name,
            )

        operation_config = category_config.get(operation)

        if not isinstance(operation_config, dict):
            enter_error(
                f"API operation not configured: {category}.{operation}",
                app_name=self.app_name,
            )

        method = operation_config.get("method", "GET")

        if not isinstance(method, str):
            enter_error(
                f"Invalid HTTP method for {category}.{operation}.",
                app_name=self.app_name,
            )

        method = method.upper()

        endpoint = operation_config.get("endpoint")

        if not isinstance(endpoint, str) or not endpoint.strip():
            enter_error(
                f"Missing or invalid endpoint for {category}.{operation}",
                app_name=self.app_name,
            )

        parameter_mapping = operation_config.get("parameters", {})

        if not isinstance(parameter_mapping, dict):
            enter_error(
                f"Invalid parameter mapping for {category}.{operation}",
                app_name=self.app_name,
            )

        api_parameters = {}

        for logical_name, value in parameters.items():
            api_name = parameter_mapping.get(logical_name)

            if not isinstance(api_name, str) or not api_name:
                enter_error(
                    f"Parameter '{logical_name}' is not mapped for "
                    f"{category}.{operation}",
                    app_name=self.app_name,
                )

            if value is not None:
                api_parameters[api_name] = value

        logger.debug(
            "%s %s parameters=%s",
            method,
            endpoint,
            api_parameters,
        )

        if self.dry_run and method != "GET":
            logger.info(
                "[DRY RUN] Would execute %s %s with %s",
                method,
                endpoint,
                api_parameters,
            )
            return {}

        if method == "GET":
            return self.api.get(
                endpoint,
                params=api_parameters,
            )

        if method == "POST":
            return self.api.post(
                endpoint,
                params=api_parameters,
            )

        enter_error(
            f"Unsupported HTTP method: {method}",
            app_name=self.app_name,
        )

    # ---------------------------------------------------------
    # PROJECT
    # ---------------------------------------------------------

    def provision_project(
        self,
        project_key: str,
        project_name: str,
    ) -> dict:

        response = self._api_call(
            "projects",
            "search",
            {"project_key": project_key},
        )

        if not isinstance(response, dict):
            enter_error(
                "Invalid response while searching for SonarQube project.",
                app_name=self.app_name,
            )

        projects = response.get("components", [])

        if not isinstance(projects, list):
            enter_error(
                "SonarQube returned an invalid project list.",
                app_name=self.app_name,
            )

        if any(not isinstance(project, dict) for project in projects):
            enter_error(
                "SonarQube returned an invalid project entry.",
                app_name=self.app_name,
            )

        existing_project = next(
            (
                project
                for project in projects
                if project.get("key") == project_key
            ),
            None,
        )

        if existing_project:
            logger.info(
                "SonarQube project already exists: %s",
                project_key,
            )

            return {
                "key": project_key,
                "name": existing_project.get("name", project_name),
                "exists": True,
                "created": False,
            }

        logger.info(
            "SonarQube project does not exist: %s",
            project_key,
        )

        if self.dry_run:
            logger.info(
                "[DRY RUN] Would create SonarQube project: %s",
                project_key,
            )

            return {
                "key": project_key,
                "name": project_name,
                "exists": False,
                "created": False,
                "planned": True,
            }

        create_response = self._api_call(
            "projects",
            "create",
            {
                "project_key": project_key,
                "name": project_name,
            },
        )

        if not isinstance(create_response, dict):
            enter_error(
                "Invalid response while creating SonarQube project.",
                app_name=self.app_name,
            )

        project_data = create_response.get("project", create_response)

        if not isinstance(project_data, dict):
            enter_error(
                "SonarQube returned invalid project creation data.",
                app_name=self.app_name,
            )

        created_key = project_data.get("key", project_key)

        if created_key != project_key:
            enter_error(
                "SonarQube created a project with an unexpected key. "
                f"Expected '{project_key}', received '{created_key}'.",
                app_name=self.app_name,
            )

        logger.info(
            "SonarQube project created successfully: %s",
            project_key,
        )

        return {
            "key": project_key,
            "name": project_name,
            "exists": True,
            "created": True,
        }

    # ---------------------------------------------------------
    # QUALITY PROFILE
    # ---------------------------------------------------------

    def _get_all_active_rules(
        self,
        profile_key: str,
        page_size: int = 500,
    ) -> list[dict]:

        if not isinstance(profile_key, str) or not profile_key.strip():
            enter_error(
                "A valid Quality Profile key is required.",
                app_name=self.app_name,
            )

        if not isinstance(page_size, int) or page_size <= 0:
            enter_error(
                "Quality Profile pagination page_size must be positive.",
                app_name=self.app_name,
            )

        active_rules = []
        page = 1
        total = None

        while True:
            response = self._api_call(
                "quality_profiles",
                "active_rules",
                {
                    "profile_key": profile_key,
                    "activation": "true",
                    "page": page,
                    "page_size": page_size,
                },
            )

            if not isinstance(response, dict):
                enter_error(
                    "Invalid response while retrieving active "
                    "Quality Profile rules.",
                    app_name=self.app_name,
                )

            rules = response.get("rules")

            if not isinstance(rules, list):
                enter_error(
                    "SonarQube response does not contain a valid "
                    "active rules list.",
                    app_name=self.app_name,
                )

            if any(not isinstance(rule, dict) for rule in rules):
                enter_error(
                    "SonarQube returned an invalid active rule entry.",
                    app_name=self.app_name,
                )

            if any(
                not isinstance(rule.get("key"), str) or not rule["key"]
                for rule in rules
            ):
                enter_error(
                    "SonarQube returned an active rule without a valid key.",
                    app_name=self.app_name,
                )

            paging = response.get("paging")

            if not isinstance(paging, dict):
                enter_error(
                    "SonarQube response is missing pagination metadata. "
                    "Cannot safely reconcile Quality Profile rules.",
                    app_name=self.app_name,
                )

            try:
                current_page = int(paging["pageIndex"])
                current_page_size = int(paging["pageSize"])
                current_total = int(paging["total"])

            except (KeyError, TypeError, ValueError):
                enter_error(
                    "SonarQube returned invalid pagination metadata. "
                    "Cannot safely reconcile Quality Profile rules.",
                    app_name=self.app_name,
                )

            if current_page != page:
                enter_error(
                    f"Expected pagination page {page}, "
                    f"but SonarQube returned page {current_page}.",
                    app_name=self.app_name,
                )

            if current_page_size <= 0 or current_total < 0:
                enter_error(
                    "SonarQube returned invalid pagination values.",
                    app_name=self.app_name,
                )

            if total is None:
                total = current_total

            elif current_total != total:
                enter_error(
                    "The total number of active rules changed during "
                    "pagination. Aborting Quality Profile reconciliation.",
                    app_name=self.app_name,
                )

            if len(rules) > current_page_size:
                enter_error(
                    "SonarQube returned more rules than the reported "
                    "page size.",
                    app_name=self.app_name,
                )

            if not rules and len(active_rules) < total:
                enter_error(
                    "SonarQube returned an empty page before all active "
                    "rules were retrieved.",
                    app_name=self.app_name,
                )

            active_rules.extend(rules)

            logger.info(
                "Retrieved active rules page %s: %s/%s",
                page,
                len(active_rules),
                total,
            )

            if len(active_rules) == total:
                break

            if len(active_rules) > total:
                enter_error(
                    "Retrieved more active rules than SonarQube reported.",
                    app_name=self.app_name,
                )

            page += 1

        logger.info(
            "Retrieved all %s active rules from Quality Profile.",
            len(active_rules),
        )

        return active_rules

    def provision_quality_profile(self) -> dict | None:

        sonarqube_config = self.manifest.get("sonarqube", {})
        profile_config = sonarqube_config.get("quality_profile")

        if profile_config is None:
            logger.info("No Quality Profile configuration found.")
            return None

        if not isinstance(profile_config, dict):
            enter_error(
                "Quality Profile configuration must be a mapping.",
                app_name=self.app_name,
            )

        name = profile_config.get("name")
        language = profile_config.get("language")
        rules = profile_config.get("rules", [])

        if not isinstance(name, str) or not name.strip():
            enter_error(
                "Quality Profile requires a valid name.",
                app_name=self.app_name,
            )

        if not isinstance(language, str) or not language.strip():
            enter_error(
                "Quality Profile requires a valid language.",
                app_name=self.app_name,
            )

        if not isinstance(rules, list):
            enter_error(
                "Quality Profile rules must be a list.",
                app_name=self.app_name,
            )

        if any(not isinstance(rule, str) or not rule.strip() for rule in rules):
            enter_error(
                "Quality Profile contains an invalid rule key.",
                app_name=self.app_name,
            )

        if len(rules) != len(set(rules)):
            enter_error(
                "Quality Profile contains duplicate rule keys.",
                app_name=self.app_name,
            )

        name = name.strip()
        language = language.strip()

        logger.info(
            "Provisioning Quality Profile: %s (%s)",
            name,
            language,
        )

        search_response = self._api_call(
            "quality_profiles",
            "search",
            {"language": language},
        )

        if not isinstance(search_response, dict):
            enter_error(
                "Invalid response while searching Quality Profiles.",
                app_name=self.app_name,
            )

        profiles = search_response.get("profiles", [])

        if not isinstance(profiles, list):
            enter_error(
                "SonarQube returned an invalid Quality Profile list.",
                app_name=self.app_name,
            )

        if any(not isinstance(profile, dict) for profile in profiles):
            enter_error(
                "SonarQube returned an invalid Quality Profile entry.",
                app_name=self.app_name,
            )

        existing_profile = next(
            (
                profile
                for profile in profiles
                if profile.get("name") == name
                and profile.get("language") == language
            ),
            None,
        )

        profile_planned = False

        if existing_profile:
            profile_key = existing_profile.get("key")

            if not isinstance(profile_key, str) or not profile_key:
                enter_error(
                    f"Existing Quality Profile '{name}' has no valid key.",
                    app_name=self.app_name,
                )

            logger.info(
                "Quality Profile already exists: %s",
                name,
            )

        else:
            logger.info(
                "Quality Profile does not exist: %s",
                name,
            )

            if self.dry_run:
                logger.info(
                    "[DRY RUN] Would create Quality Profile: %s",
                    name,
                )

                profile_key = None
                profile_planned = True

            else:
                create_response = self._api_call(
                    "quality_profiles",
                    "create",
                    {
                        "name": name,
                        "language": language,
                    },
                )

                if not isinstance(create_response, dict):
                    enter_error(
                        "Invalid response while creating Quality Profile.",
                        app_name=self.app_name,
                    )

                profile_data = create_response.get(
                    "profile",
                    create_response,
                )

                if not isinstance(profile_data, dict):
                    enter_error(
                        "SonarQube returned invalid Quality Profile "
                        "creation data.",
                        app_name=self.app_name,
                    )

                profile_key = profile_data.get("key")

                if not profile_key:
                    search_response = self._api_call(
                        "quality_profiles",
                        "search",
                        {"language": language},
                    )

                    if not isinstance(search_response, dict):
                        enter_error(
                            "Invalid response while resolving the created "
                            "Quality Profile.",
                            app_name=self.app_name,
                        )

                    profiles = search_response.get("profiles", [])

                    if not isinstance(profiles, list):
                        enter_error(
                            "Invalid Quality Profile list while resolving "
                            "the created profile.",
                            app_name=self.app_name,
                        )

                    if any(
                        not isinstance(profile, dict)
                        for profile in profiles
                    ):
                        enter_error(
                            "Invalid Quality Profile entry while resolving "
                            "the created profile.",
                            app_name=self.app_name,
                        )

                    created_profile = next(
                        (
                            profile
                            for profile in profiles
                            if profile.get("name") == name
                            and profile.get("language") == language
                        ),
                        None,
                    )

                    if created_profile:
                        profile_key = created_profile.get("key")

                if not isinstance(profile_key, str) or not profile_key:
                    enter_error(
                        f"Could not resolve the key for Quality Profile "
                        f"'{name}' after creation.",
                        app_name=self.app_name,
                    )

        profile = {
            "name": name,
            "language": language,
            "key": profile_key,
        }

        if not rules:
            logger.info(
                "No rules declared for Quality Profile %s",
                name,
            )
            return profile

        if profile_planned:
            for rule in rules:
                logger.info(
                    "[DRY RUN] Would activate rule %s on profile %s",
                    rule,
                    name,
                )
            return profile

        active_rules = self._get_all_active_rules(
            profile_key=profile_key,
        )

        active_rule_keys = {
            rule["key"]
            for rule in active_rules
        }

        declared_rule_keys = set(rules)

        for rule in declared_rule_keys - active_rule_keys:
            logger.info("Activating rule: %s", rule)

            self._api_call(
                "quality_profiles",
                "activate_rule",
                {
                    "profile_key": profile_key,
                    "rule": rule,
                },
            )

            if not self.dry_run:
                logger.info(
                    "Rule activated successfully: %s",
                    rule,
                )

        for rule in active_rule_keys - declared_rule_keys:
            logger.info(
                "Deactivating undeclared rule: %s",
                rule,
            )

            self._api_call(
                "quality_profiles",
                "deactivate_rule",
                {
                    "profile_key": profile_key,
                    "rule": rule,
                },
            )

            if not self.dry_run:
                logger.info(
                    "Rule deactivated successfully: %s",
                    rule,
                )

        if not self.dry_run:
            logger.info(
                "Quality Profile reconciliation completed: %s",
                name,
            )

        return profile

    def associate_quality_profile(
        self,
        profile: dict | None,
        project_key: str,
    ) -> None:

        if profile is None:
            return

        if not isinstance(profile, dict):
            enter_error(
                "Invalid Quality Profile supplied for project association.",
                app_name=self.app_name,
            )

        if not profile.get("key"):
            logger.info(
                "Skipping Quality Profile association: "
                "profile key is unavailable."
            )
            return

        name = profile.get("name")
        language = profile.get("language")

        if not name or not language:
            enter_error(
                "Quality Profile is missing its name or language.",
                app_name=self.app_name,
            )

        self._api_call(
            "quality_profiles",
            "add_project",
            {
                "language": language,
                "quality_profile": name,
                "project_key": project_key,
            },
        )

        logger.info(
            "Associated Quality Profile '%s' with project '%s'.",
            name,
            project_key,
        )

    # ---------------------------------------------------------
    # QUALITY GATE
    # ---------------------------------------------------------

    def _rating_threshold(self, value: str) -> int:

        ratings = {
            "A": 1,
            "B": 2,
            "C": 3,
            "D": 4,
            "E": 5,
        }

        rating = str(value).upper()

        if rating not in ratings:
            enter_error(
                f"Invalid SonarQube rating: {value}",
                app_name=self.app_name,
            )

        return ratings[rating]

    def _translate_conditions(
        self,
        conditions: dict,
    ) -> list[dict]:

        if not isinstance(conditions, dict):
            enter_error(
                "Quality Gate conditions must be a mapping.",
                app_name=self.app_name,
            )

        translated = []
        declared_metrics = set()

        valid_groups = {"overall", "new_code"}

        for group, group_conditions in conditions.items():

            if group not in valid_groups:
                enter_error(
                    f"Unsupported Quality Gate condition group: {group}",
                    app_name=self.app_name,
                )

            if not isinstance(group_conditions, dict):
                enter_error(
                    f"Invalid condition group: {group}",
                    app_name=self.app_name,
                )

            for metric, threshold in group_conditions.items():

                if group == "new_code":
                    metric_mapping = {
                        "bugs": "new_bugs",
                        "vulnerabilities": "new_vulnerabilities",
                        "security_rating": "new_security_rating",
                    }
                else:
                    metric_mapping = {
                        "bugs": "bugs",
                        "vulnerabilities": "vulnerabilities",
                        "security_rating": "security_rating",
                    }

                if metric in ("bugs", "vulnerabilities"):
                    try:
                        numeric_threshold = int(threshold)
                    except (TypeError, ValueError):
                        enter_error(
                            f"Invalid threshold for Quality Gate metric "
                            f"'{metric}': {threshold}",
                            app_name=self.app_name,
                        )

                    if numeric_threshold < 0:
                        enter_error(
                            f"Quality Gate threshold for '{metric}' "
                            "cannot be negative.",
                            app_name=self.app_name,
                        )

                    condition = {
                        "metric": metric_mapping[metric],
                        "operator": "GT",
                        "error_threshold": str(numeric_threshold),
                    }

                elif metric == "security_rating":
                    condition = {
                        "metric": metric_mapping[metric],
                        "operator": "GT",
                        "error_threshold": str(
                            self._rating_threshold(threshold)
                        ),
                    }

                elif metric == "security_hotspots_reviewed":
                    if group != "new_code":
                        enter_error(
                            "security_hotspots_reviewed is only supported "
                            "under the new_code condition group.",
                            app_name=self.app_name,
                        )

                    try:
                        numeric_threshold = float(threshold)
                    except (TypeError, ValueError):
                        enter_error(
                            "Invalid threshold for "
                            "security_hotspots_reviewed.",
                            app_name=self.app_name,
                        )

                    if not 0 <= numeric_threshold <= 100:
                        enter_error(
                            "security_hotspots_reviewed threshold "
                            "must be between 0 and 100.",
                            app_name=self.app_name,
                        )

                    condition = {
                        "metric": "new_security_hotspots_reviewed",
                        "operator": "LT",
                        "error_threshold": str(numeric_threshold),
                    }

                else:
                    enter_error(
                        f"Unsupported Quality Gate metric: {metric}",
                        app_name=self.app_name,
                    )

                metric_name = condition["metric"]

                if metric_name in declared_metrics:
                    enter_error(
                        f"Duplicate Quality Gate metric: {metric_name}",
                        app_name=self.app_name,
                    )

                declared_metrics.add(metric_name)
                translated.append(condition)

        return translated

    def provision_quality_gate(self) -> dict | None:

        sonarqube_config = self.manifest.get("sonarqube", {})
        gate_config = sonarqube_config.get("quality_gate")

        if gate_config is None:
            logger.info("No Quality Gate configuration found.")
            return None

        if not isinstance(gate_config, dict):
            enter_error(
                "Quality Gate configuration must be a mapping.",
                app_name=self.app_name,
            )

        gate_name = gate_config.get("name")

        if not isinstance(gate_name, str) or not gate_name.strip():
            enter_error(
                "Quality Gate requires a valid name.",
                app_name=self.app_name,
            )

        gate_name = gate_name.strip()

        desired_conditions = self._translate_conditions(
            gate_config.get("conditions", {})
        )

        logger.info(
            "Provisioning Quality Gate: %s",
            gate_name,
        )

        list_response = self._api_call(
            "quality_gates",
            "list",
        )

        if not isinstance(list_response, dict):
            enter_error(
                "Invalid response while retrieving Quality Gates.",
                app_name=self.app_name,
            )

        gates = list_response.get("qualitygates", [])

        if not isinstance(gates, list):
            enter_error(
                "SonarQube returned an invalid Quality Gate list.",
                app_name=self.app_name,
            )

        if any(not isinstance(gate, dict) for gate in gates):
            enter_error(
                "SonarQube returned an invalid Quality Gate entry.",
                app_name=self.app_name,
            )

        existing_gate = next(
            (
                gate
                for gate in gates
                if gate.get("name") == gate_name
            ),
            None,
        )

        gate_planned = False

        if existing_gate:
            logger.info(
                "Quality Gate already exists: %s",
                gate_name,
            )

            gate_details = self._api_call(
                "quality_gates",
                "show",
                {"name": gate_name},
            )

        else:
            logger.info(
                "Quality Gate does not exist: %s",
                gate_name,
            )

            if self.dry_run:
                logger.info(
                    "[DRY RUN] Would create Quality Gate: %s",
                    gate_name,
                )

                gate_details = {"conditions": []}
                gate_planned = True

            else:
                self._api_call(
                    "quality_gates",
                    "create",
                    {"name": gate_name},
                )

                gate_details = self._api_call(
                    "quality_gates",
                    "show",
                    {"name": gate_name},
                )

        if not isinstance(gate_details, dict):
            enter_error(
                "Invalid response while retrieving Quality Gate details.",
                app_name=self.app_name,
            )

        existing_conditions = gate_details.get("conditions", [])

        if not isinstance(existing_conditions, list):
            enter_error(
                "SonarQube returned an invalid Quality Gate conditions list.",
                app_name=self.app_name,
            )

        if any(
            not isinstance(condition, dict)
            for condition in existing_conditions
        ):
            enter_error(
                "SonarQube returned an invalid Quality Gate condition.",
                app_name=self.app_name,
            )

        existing_metrics = [
            condition.get("metric")
            for condition in existing_conditions
        ]

        if len(existing_metrics) != len(set(existing_metrics)):
            enter_error(
                "SonarQube returned duplicate conditions for a Quality Gate.",
                app_name=self.app_name,
            )

        for desired in desired_conditions:

            matching_condition = next(
                (
                    condition
                    for condition in existing_conditions
                    if condition.get("metric") == desired["metric"]
                    and condition.get("op") == desired["operator"]
                    and str(condition.get("error"))
                    == desired["error_threshold"]
                ),
                None,
            )

            if matching_condition:
                logger.info(
                    "Quality Gate condition already matches: %s",
                    desired["metric"],
                )
                continue

            metric_condition = next(
                (
                    condition
                    for condition in existing_conditions
                    if condition.get("metric") == desired["metric"]
                ),
                None,
            )

            if metric_condition:
                condition_id = metric_condition.get("id")

                if not condition_id:
                    enter_error(
                        f"Cannot update condition for {desired['metric']}: "
                        "missing condition ID.",
                        app_name=self.app_name,
                    )

                logger.info(
                    "Updating Quality Gate condition: %s",
                    desired["metric"],
                )

                self._api_call(
                    "quality_gates",
                    "update_condition",
                    {
                        "condition_id": condition_id,
                        "metric": desired["metric"],
                        "operator": desired["operator"],
                        "error_threshold": desired["error_threshold"],
                    },
                )

            else:
                logger.info(
                    "Creating Quality Gate condition: %s",
                    desired["metric"],
                )

                self._api_call(
                    "quality_gates",
                    "create_condition",
                    {
                        "gate_name": gate_name,
                        "metric": desired["metric"],
                        "operator": desired["operator"],
                        "error_threshold": desired["error_threshold"],
                    },
                )

        desired_metrics = {
            condition["metric"]
            for condition in desired_conditions
        }

        for condition in existing_conditions:
            metric = condition.get("metric")

            if metric in desired_metrics:
                continue

            condition_id = condition.get("id")

            if not condition_id:
                enter_error(
                    f"Cannot delete undeclared Quality Gate condition "
                    f"{metric}: missing condition ID.",
                    app_name=self.app_name,
                )

            logger.info(
                "Deleting undeclared Quality Gate condition: %s",
                metric,
            )

            self._api_call(
                "quality_gates",
                "delete_condition",
                {"condition_id": condition_id},
            )

            if not self.dry_run:
                logger.info(
                    "Quality Gate condition deleted successfully: %s",
                    metric,
                )

        if not self.dry_run:
            logger.info(
                "Quality Gate reconciliation completed: %s",
                gate_name,
            )

        gate_id = (
            gate_details.get("id")
            or (existing_gate or {}).get("id")
        )

        if not gate_id and not self.dry_run:
            enter_error(
                f"Could not resolve the ID for Quality Gate '{gate_name}'.",
                app_name=self.app_name,
            )

        return {
            "name": gate_name,
            "id": gate_id,
        }

    def associate_quality_gate(
        self,
        gate: dict | None,
        project_key: str,
    ) -> None:

        if gate is None:
            return

        if not isinstance(gate, dict):
            enter_error(
                "Invalid Quality Gate supplied for project association.",
                app_name=self.app_name,
            )

        if not gate.get("id"):
            logger.info(
                "Skipping Quality Gate association: "
                "gate ID is unavailable."
            )
            return

        gate_name = gate.get("name")

        if not gate_name:
            enter_error(
                "Quality Gate is missing its name.",
                app_name=self.app_name,
            )

        self._api_call(
            "quality_gates",
            "select",
            {
                "gate_id": gate["id"],
                "project_key": project_key,
            },
        )

        logger.info(
            "Associated Quality Gate '%s' with project '%s'.",
            gate_name,
            project_key,
        )

    # ---------------------------------------------------------
    # PROVISIONING ORCHESTRATION
    # ---------------------------------------------------------

    def provision(
        self,
        project_key: str | None = None,
        project_name: str | None = None,
    ) -> dict:

        if not self.enabled:
            logger.info(
                "SonarQube provisioning is disabled in the manifest."
            )
            return {"enabled": False}

        if (project_key is None) != (project_name is None):
            enter_error(
                "Both project_key and project_name must be supplied "
                "when provisioning a project.",
                app_name=self.app_name,
            )

        if project_key is not None:
            if (
                not isinstance(project_key, str)
                or not project_key.strip()
                or not isinstance(project_name, str)
                or not project_name.strip()
            ):
                enter_error(
                    "project_key and project_name must be non-empty strings.",
                    app_name=self.app_name,
                )

            project_key = project_key.strip()
            project_name = project_name.strip()

        logger.info("Starting SonarQube provisioning.")

        project = None

        if project_key and project_name:
            project = self.provision_project(
                project_key=project_key,
                project_name=project_name,
            )

        profile = self.provision_quality_profile()
        gate = self.provision_quality_gate()

        if project and project.get("exists"):
            self.associate_quality_profile(
                profile=profile,
                project_key=project_key,
            )

            self.associate_quality_gate(
                gate=gate,
                project_key=project_key,
            )

        elif project and project.get("planned"):
            logger.info(
                "[DRY RUN] Skipping project associations because "
                "the project does not yet exist."
            )

        logger.info("SonarQube provisioning completed.")

        return {
            "enabled": True,
            "project": project,
            "quality_profile": profile,
            "quality_gate": gate,
            "dry_run": self.dry_run,
        }


def main() -> None:

    parser = argparse.ArgumentParser(
        description="Provision SonarQube resources from a YAML manifest."
    )

    parser.add_argument(
        "--manifest",
        default=str(MANIFEST_DIR / "python.yml"),
        help="Path to the SonarQube manifest.",
    )

    parser.add_argument(
        "--app-name",
        default="cli_run",
        help="Application name used for pipeline error reporting.",
    )

    parser.add_argument(
        "--project-key",
        help="SonarQube project key.",
    )

    parser.add_argument(
        "--project-name",
        help="SonarQube project display name.",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show intended changes without executing POST requests.",
    )

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    provisioner = SonarQubeProvisioner(
        manifest_path=args.manifest,
        app_name=args.app_name,
        dry_run=args.dry_run,
    )

    provisioner.provision(
        project_key=args.project_key,
        project_name=args.project_name,
    )


if __name__ == "__main__":
    main()
