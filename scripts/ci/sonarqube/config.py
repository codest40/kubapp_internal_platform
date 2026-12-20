import os
import re
import sys
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error


class SonarQubeConfigError(RuntimeError):
    pass

def enter_error(error, app_name="general_report", stage="sonarqube_config"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise SonarQubeConfigError(error)

def load_config(app_name):
    enabled = os.getenv("SONAR_ENABLED", "true").strip().lower()
    if enabled not in {"true", "false"}:
        error = "SONAR_ENABLED must be either true or false."
        enter_error(error, app_name=app_name)

    if enabled == "false":
        return None

    host_url = os.getenv("SONAR_HOST_URL", "").strip().rstrip("/")
    token = os.getenv("SONAR_TOKEN", "").strip()
    #print(f"SONAR_HOST_URL={host_url}  and TOKEN={token}")
    scanner_bin = os.getenv(
        "SONAR_SCANNER_BIN",
        "sonar-scanner",
    ).strip()

    if not host_url:
        error = "SONAR_HOST_URL is not configured."
        enter_error(error, app_name=app_name)

    if not token:
        error = "SONAR_TOKEN is not configured."
        enter_error(error, app_name=app_name)

    if not scanner_bin:
        error = "SONAR_SCANNER_BIN cannot be empty."
        enter_error(error, app_name=app_name)

    try:
        poll_interval = int(os.getenv("SONAR_POLL_INTERVAL", "5"))
    except ValueError:
        error = "SONAR_POLL_INTERVAL must be a valid integer."
        enter_error(error, app_name=app_name)

    try:
        timeout = int(os.getenv("SONAR_ANALYSIS_TIMEOUT", "600"))
    except ValueError:
        error = "SONAR_ANALYSIS_TIMEOUT must be a valid integer."
        enter_error(error, app_name=app_name)

    if poll_interval < 1:
        error = "SONAR_POLL_INTERVAL must be greater than zero."
        enter_error(error, app_name=app_name)

    if timeout < 1:
        error = "SONAR_ANALYSIS_TIMEOUT must be greater than zero."
        enter_error(error, app_name=app_name)

    exclusions = os.getenv(
        "SONAR_SOURCE_EXCLUSIONS",
        "**/.git/**,**/.venv/**,**/venv/**,"
        "**/node_modules/**,**/__pycache__/**,"
        "**/.pytest_cache/**,**/dist/**,**/build/**",
    )

    return {
        "enabled": True,
        "host_url": host_url,
        "token": token,
        "scanner_bin": scanner_bin,
        "poll_interval": poll_interval,
        "timeout": timeout,
        "exclusions": exclusions,
    }


def generate_project_key(app_name, component_dir):
    """
    Generate a stable project key for each application component.
    """
    component_path = Path(component_dir).resolve()
    normalized_name = re.sub(
        r"[^a-zA-Z0-9_-]",
        "_",
        app_name,
    ).strip("_")

    if not normalized_name:
        normalized_name = "application"

    identity = str(component_path).encode("utf-8")

    import hashlib
    component_hash = hashlib.sha256(identity).hexdigest()[:12]

    return f"kubapp_{normalized_name}_{component_hash}"
