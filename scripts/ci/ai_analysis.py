import json
import threading
from pathlib import Path

from ai.client import mcp_entry
from error_handler import record_pipeline_error


RULES_DIR = Path(__file__).resolve().parent / "ai" / "rules"
AI_ASSESSMENT_LOCK = threading.Lock()
RULE_FILES = {
    "command": "commands.json",
    "script": "scripts.json",
    "module": "modules.json",
    "dockerfile": "dockerfile.json",
}
RECOMMENDATION_PRIORITIES = {"low", "medium", "high"}

def enter_error(app_name, error, fail=True):
    stage="ai_analysis_entry"
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    if fail:
        raise RuntimeError(error)

def analyze_data(args):
    """
    Assess a KUBAPP CI artifact before execution or use.
    """
    if not isinstance(args, dict):
        error = ("Execution context must be a dictionary.")
        enter_error(app_name="general_report", error=error)

    if not args:
        error = ("Execution context cannot be empty.")
        enter_error(app_name="general_report", error=error)

    app_name = args.get("app_name", "unknown")
    artifact_type = args.get("artifact_type")
    if not isinstance(artifact_type, str):
        error = (
            "Execution context must specify an artifact_type."
        )
        enter_error(app_name=app_name, error=error)

    if artifact_type not in RULE_FILES:
        error = (
            f"Artifact type {artifact_type} NOT Supported!!"
        )
        enter_error(app_name=app_name, error=error)

    rules_filename = RULE_FILES.get(artifact_type)
    if rules_filename is None:
        error = (
            f"Unsupported artifact_type: {artifact_type!r}. "
            f"Supported types: {', '.join(RULE_FILES)}."
        )
        enter_error(app_name=app_name, error=error)

    rules_file_path = RULES_DIR / rules_filename
    if not rules_file_path.is_file():
        error = (
            f"KUBAPP security rules not found: {rules_file_path}"
        )
        enter_error(app_name=app_name, error=error)

    try:
        with rules_file_path.open("r", encoding="utf-8") as rules_file:
            rules = json.load(rules_file)
    except (OSError, json.JSONDecodeError) as exc:
        error = (
            f"Failed to load KUBAPP security rules: {exc}"
        )
        enter_error(app_name=app_name, error=error)

    if not isinstance(rules, dict):
        error = f"Invalid security rules format in {rules_filename}."
        enter_error(app_name=app_name, error=error)

    ruleset_id = rules.get("ruleset_id")
    ruleset_version = rules.get("ruleset_version")

    if not isinstance(ruleset_id, str) or not ruleset_id.strip():
        error = (
            f"Invalid ruleset configuration: ruleset_id is missing "
            f"from {rules_filename}."
        )
        enter_error(app_name=app_name, error=error)

    if (
        not isinstance(ruleset_version, str)
        or not ruleset_version.strip()
    ):
        error = (
            f"Invalid ruleset configuration: ruleset_version is "
            f"missing from {rules_filename}."
        )
        enter_error(app_name=app_name, error=error)

    if rules.get("artifact_type") != artifact_type:
        error = (
            f"Ruleset artifact_type does not match the requested "
            f"artifact type {artifact_type!r}."
        )
        enter_error(app_name=app_name, error=error)

    request = {
        "context": args,
        "rules": rules,
    }

    try:
        with AI_ASSESSMENT_LOCK:
            print(
                f"ℹ️  Locked Resource: AI_ASSESSMENT Ongoing "
                f"for {app_name} build"
            )
            result = mcp_entry(request)
            print(f"✅ AI_ASSESSMENT Completed for {app_name}")
    except Exception:
        error = (
            "KUBAPP security assessment failed. "
            f"Error Reraised."
        )
        enter_error(app_name=app_name, error=error, fail=False)
        raise

    if not isinstance(result, dict):
        error = (
            "Invalid assessment response: expected a dictionary."
        )
        enter_error(app_name=app_name, error=error)

    decision = result.get("decision")
    reason = result.get("reason")
    evidence = result.get("evidence")
    recommendations = result.get("recommendations")

    if type(decision) is not int or decision not in (0, 1):
        error = (
            "Invalid assessment response: decision must be 0 or 1."
        )
        enter_error(app_name=app_name, error=error)

    if not isinstance(reason, str) or not reason.strip():
        error = (
            "Invalid assessment response: reason is required."
        )
        enter_error(app_name=app_name, error=error)

    if (
        not isinstance(evidence, list)
        or not all(
            isinstance(item, str) and item.strip()
            for item in evidence
        )
    ):
        error = (
            "Invalid assessment response: evidence must be "
            "a list of non-empty strings."
        )
        enter_error(app_name=app_name, error=error)

    if not isinstance(recommendations, list):
        error = (
            "Invalid assessment response: recommendations must "
            "be a list."
        )
        enter_error(app_name=app_name, error=error)

    for index, recommendation in enumerate(recommendations):
        if not isinstance(recommendation, dict):
            error = (
                "Invalid assessment response: recommendation "
                f"{index} must be a dictionary."
            )
            enter_error(app_name=app_name, error=error)

        priority = recommendation.get("priority")
        action = recommendation.get("action")
        rationale = recommendation.get("rationale")

        if (
            not isinstance(priority, str)
            or priority not in RECOMMENDATION_PRIORITIES
        ):
            error = (
                "Invalid assessment response: recommendation "
                f"{index} has an invalid priority."
            )
            enter_error(app_name=app_name, error=error)

        if not isinstance(action, str) or not action.strip():
            error = (
                "Invalid assessment response: recommendation "
                f"{index} requires a non-empty action."
            )
            enter_error(app_name=app_name, error=error)

        if not isinstance(rationale, str) or not rationale.strip():
            error = (
                "Invalid assessment response: recommendation "
                f"{index} requires a non-empty rationale."
            )
            enter_error(app_name=app_name, error=error)

    return {
        "ruleset_id": ruleset_id,
        "ruleset_version": ruleset_version,
        "artifact_type": artifact_type,
        "app_name": args.get("app_name", "unknown"),
        "decision": decision,
        "reason": reason,
        "evidence": evidence,
        "recommendations": recommendations,
    }
