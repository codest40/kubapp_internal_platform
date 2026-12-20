import time
import sys
from pathlib import Path
from urllib.parse import urlencode

from .api import SonarQubeAPI

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error


def enter_error(error, app_name, stage="sonarqube_result"):
    record_pipeline_error(
        app_name=app_name,
        stage=stage,
        error=error,
    )
    raise RuntimeError(error)


def get_analysis_result(config, task, app_name):
    api = SonarQubeAPI(config, app_name)
    task_id = task["task_id"]
    project_key = task["project_key"]
    timeout = config["timeout"]
    interval = config["poll_interval"]
    start_time = time.monotonic()

    sonar_host = config["host_url"].rstrip("/")
    dashboard_url = (
        f"{sonar_host}/dashboard?"
        f"{urlencode({'id': project_key})}"
    )

    print(
        f"[{app_name}] Waiting for SonarQube analysis...",
        flush=True,
    )

    while True:
        elapsed = time.monotonic() - start_time

        if elapsed >= timeout:
            error = (
                f"[{app_name}] SonarQube analysis timed out."
            )
            enter_error(error, app_name=app_name)

        response = api.get(
            "/api/ce/task",
            params={"id": task_id},
        )

        ce_task = response.get("task", {})

        if not isinstance(ce_task, dict):
            enter_error(
                f"[{app_name}] SonarQube response is missing valid task data.",
                app_name=app_name,
            )

        status = ce_task.get("status")

        if status == "SUCCESS":
            break

        if status in {"FAILED", "CANCELED"}:
            error = (
                f"[{app_name}] SonarQube analysis failed: "
                f"{status}. "
                f"{ce_task.get('errorMessage', '')}"
            )
            enter_error(error, app_name=app_name)

        if status not in {"PENDING", "IN_PROGRESS"}:
            error = (
                f"[{app_name}] Unexpected SonarQube task "
                f"status: {status}"
            )
            enter_error(error, app_name=app_name)

        time.sleep(min(interval, timeout - elapsed))

    quality_response = api.get(
        "/api/qualitygates/project_status",
        params={
            "projectKey": project_key,
        },
    )

    if not isinstance(quality_response, dict):
        enter_error(
            f"[{app_name}] Invalid SonarQube quality-gate response.",
            app_name=app_name,
        )

    project_status = quality_response.get(
        "projectStatus",
        {},
    )

    if not isinstance(project_status, dict):
        enter_error(
            f"[{app_name}] SonarQube response is missing valid project status.",
            app_name=app_name,
        )

    quality_gate = project_status.get("status")

    if quality_gate not in {"OK", "ERROR", "WARN", "NONE"}:
        error = (
            f"[{app_name}] Invalid SonarQube quality-gate "
            f"response: {quality_gate}"
        )
        enter_error(error, app_name=app_name)

    passed = quality_gate == "OK"

    result = {
        "app_name": app_name,
        "project_key": project_key,
        "analysis_status": "SUCCESS",
        "quality_gate": quality_gate,
        "passed": passed,
        "dashboard_url": dashboard_url,
    }

    print(
        f"[{app_name}] SonarQube quality gate: "
        f"{quality_gate}",
        flush=True,
    )

    return result
