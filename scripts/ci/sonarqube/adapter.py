import os
import sys
from pathlib import Path
from reuse import run_platform_command


CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error

def enter_error(error, app_name, stage="sonarqube_analysis"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)

def run_analysis(
    config,
    app_name,
    project_key,
    component_dir,
    runtime,
):
    component_dir = Path(component_dir).resolve()

    if not component_dir.is_dir():
        error = (
            f"[{app_name}] Invalid component directory: "
            f"{component_dir}"
        )
        enter_error(error, app_name=app_name)

    if not project_key:
        error = f"[{app_name}] SonarQube project key is required."
        enter_error(error, app_name=app_name)

    scanner_workdir = component_dir / ".scannerwork"
    report_file = scanner_workdir / "report-task.txt"

    try:
        if report_file.exists():
            report_file.unlink()
    except OSError as exc:
        error = f"[{app_name}] Could not remove the previous SonarQube report. {exc}"
        enter_error(error, app_name=app_name)

    command = [
        config["scanner_bin"],
        f"-Dsonar.projectKey={project_key}",
        f"-Dsonar.projectName={app_name}",
        f"-Dsonar.projectBaseDir={component_dir}",
        "-Dsonar.sources=.",
        "-Dsonar.scm.provider=git",
        f"-Dsonar.exclusions={config['exclusions']}",
    ]

    environment = os.environ.copy()
    environment["SONAR_TOKEN"] = config["token"]
    print(
        f"[{app_name}] Starting SonarQube source analysis "
        f"for runtime: {runtime}",
        flush=True,
    )

    run_platform_command(
        command,
        cwd=component_dir,
        label=f"[{app_name}] SonarQube Analysis",
        env=environment,
    )

    if not report_file.is_file():
        error = (
            f"[{app_name}] SonarScanner completed without "
            "generating report-task.txt."
        )
        enter_error(error, app_name=app_name)

    try:
        report_content = report_file.read_text(encoding="utf-8")
    except OSError as exc:
        error = f"[{app_name}] Could not read the SonarQube analysis report. {exc}"
        enter_error(error, app_name=app_name)

    task_data = {}
    for line in report_content.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        task_data[key.strip()] = value.strip()

    task_id = task_data.get("ceTaskId")
    if not task_id:
        error = (
            f"[{app_name}] SonarQube analysis task ID "
            "was not generated."
        )
        enter_error(error, app_name=app_name)
    print(
        f"[{app_name}] SonarQube analysis submitted. "
        f"Task: {task_id}",
        flush=True,
    )

    return {
        "app_name": app_name,
        "project_key": project_key,
        "task_id": task_id,
    }
