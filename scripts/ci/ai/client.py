"""
KUBAPP AI assessment client.
Provides a synchronous interface for KUBAPP CI code while communicating
with the assessment server through the MCP stdio transport.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error

AI_DIR = Path(__file__).resolve().parent
SERVER_PATH = AI_DIR / "server.py"
ASSESSMENT_TOOL = "assess_artifact"
ASSESSMENT_TIMEOUT = 600.0
PROVIDER_ENV_VARS = (
    "LLM_PROVIDER",
    "OPENAI_MODEL",
    "OPENAI_API_KEY",
    "GOOGLE_MODEL",
    "GOOGLE_API_KEY",
    "OLLAMA_MODEL",
    "OLLAMA_HOST",
)
RECOMMENDATION_PRIORITIES = {"low", "medium", "high"}


class AIClientError(RuntimeError):
    """Raised when an MCP assessment request fails."""


def enter_error(app_name="general_report", error=None, stage="unknown"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise AIClientError(error)

def validate_request(request):
    """Validate the request envelope before sending it to MCP."""
    if not isinstance(request, dict):
        error = ("Assessment request must be a dictionary.")
        enter_error(error=error, stage="request_validation")

    rules = request.get("rules")
    context = request.get("context")
    app_name = context.get("app_name")

    if not isinstance(context, dict) or not context:
        error = ("Assessment request must contain a non-empty context.")
        enter_error(error=error, stage="context_validation")

    if not isinstance(app_name, str) or not app_name:
        error = ("Assessment request must contain a non-empty app_name.")
        enter_error(error=error, stage="app_name_validation")

    if not isinstance(rules, dict) or not rules:
        error = "Assessment request must contain a non-empty ruleset."
        enter_error(app_name=app_name, error=error, stage="rules_validation")

    artifact_type = context.get("artifact_type")
    if not isinstance(artifact_type, str) or not artifact_type.strip():
        error = "Assessment context must specify an artifact_type."
        enter_error(app_name=app_name, error=error, stage="artifact_validation")

    if rules.get("artifact_type") != artifact_type:
        error = "Assessment context and ruleset artifact types do not match."
        enter_error(app_name=app_name, error=error, stage="artifact_validation")

    return {
        "context": context,
        "rules": rules,
    }


def validate_result(result, app_name):
    """Validate and preserve the complete assessment response."""
    if not isinstance(result, dict):
        error = "Invalid assessment response: expected a dictionary."
        enter_error(app_name=app_name, error=error, stage="result_validation")

    decision = result.get("decision")
    reason = result.get("reason")
    evidence = result.get("evidence")
    recommendations = result.get("recommendations")

    if type(decision) is not int or decision not in (0, 1):
        error = "Invalid assessment response: decision must be 0 or 1."
        enter_error(app_name=app_name, error=error, stage="decision_validation")

    if not isinstance(reason, str) or not reason.strip():
        error = "Invalid assessment response: reason is required."
        enter_error(app_name=app_name, error=error, stage="reason_validation")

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
        enter_error(app_name=app_name, error=error, stage="evidence_validation")

    if not isinstance(recommendations, list):
        error = (
            "Invalid assessment response: recommendations must "
            "be a list."
        )
        enter_error(app_name=app_name, error=error, stage="recommendations_validation")

    for index, recommendation in enumerate(recommendations):
        if not isinstance(recommendation, dict):
            error = (
                "Invalid assessment response: recommendation "
                f"{index} must be a dictionary."
            )
            enter_error(app_name=app_name, error=error, stage="recommendations_validation")

        priority = recommendation.get("priority")
        action = recommendation.get("action")
        rationale = recommendation.get("rationale")

        if ( not isinstance(priority, str) or
             priority not in RECOMMENDATION_PRIORITIES ):
            error = (
                "Invalid assessment response: recommendation "
                f"{index} has an invalid priority."
            )
            enter_error(app_name=app_name, error=error, stage="recommendations_validation")

        if not isinstance(action, str) or not action.strip():
            error = (
                "Invalid assessment response: recommendation "
                f"{index} requires a non-empty action."
            )
            enter_error(app_name=app_name, error=error, stage="actions_validation")

        if not isinstance(rationale, str) or not rationale.strip():
            error = (
                "Invalid assessment response: recommendation "
                f"{index} requires a non-empty rationale."
            )
            enter_error(app_name=app_name, error=error, stage="rationale_validation")

    return {
        "decision": decision,
        "reason": reason,
        "evidence": evidence,
        "recommendations": recommendations,
    }


def parse_tool_result(tool_result, app_name):
    """Extract and decode the assessment returned by the MCP tool."""
    if getattr(tool_result, "isError", False):
        error_messages = [
            item.text.strip()
            for item in getattr(tool_result, "content", [])
            if getattr(item, "type", None) == "text"
            and isinstance(getattr(item, "text", None), str)
            and item.text.strip()
        ]

        detail = (
            "; ".join(error_messages)
            if error_messages
            else "No error details were provided."
        )

        error = (
            f"The MCP assessment server reported a tool execution "
            f"error: {detail}"
        )
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")

    structured_content = getattr(
        tool_result,
        "structuredContent",
        None,
    )

    if isinstance(structured_content, dict):
        return validate_result(structured_content, app_name)

    text_items = [
        item.text
        for item in getattr(tool_result, "content", [])
        if getattr(item, "type", None) == "text"
        and isinstance(getattr(item, "text", None), str)
    ]

    if not text_items:
        error = ("The MCP assessment server returned no readable result.")
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")

    if len(text_items) != 1:
        error = (
            "The MCP assessment server returned an unexpected "
            "number of text results."
        )
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")

    try:
        result = json.loads(text_items[0])
    except json.JSONDecodeError as exc:
        error = (f"The MCP assessment server returned invalid JSON. {exc}")
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")
    return validate_result(result, app_name)


async def _mcp_entry(request):
    """Submit an assessment request through the MCP stdio transport."""

    context = request.get("context")
    app_name = context.get("app_name")
    if not SERVER_PATH.is_file():
        error = (f"Assessment server was not found: {SERVER_PATH}")
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")

    # Explicitly forward only the configuration required by the provider.
    provider_env = {
        name: os.environ[name]
        for name in PROVIDER_ENV_VARS
        if name in os.environ
    }

    error_file = os.environ.get("KUBAPP_CI_ERROR_FILE")
    if error_file:
        provider_env["KUBAPP_CI_ERROR_FILE"] = error_file

    print(
        "[AI CLIENT DEBUG] Provider configuration:",
        {
            name: (
                provider_env.get(name)
                if name in (
                    "LLM_PROVIDER",
                    "OPENAI_MODEL",
                    "GOOGLE_MODEL",
                    "OLLAMA_MODEL",
                )
                else bool(provider_env.get(name, "").strip())
            )
            for name in PROVIDER_ENV_VARS
        },
        file=sys.stderr,
        flush=True,
    )

    server_parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_PATH)],
        cwd=str(AI_DIR.parent.parent),
        env=provider_env,
    )

    async with stdio_client(server_parameters) as (
        read_stream,
        write_stream,
    ):
        async with ClientSession(
            read_stream,
            write_stream,
        ) as session:
            print(
                f"[AI CLIENT] MCP initialization started for {app_name}",
                file=sys.stderr,
                flush=True,
            )
            await session.initialize()
            print(
                f"[AI CLIENT] MCP initialization completed for {app_name}",
                file=sys.stderr,
                flush=True,
            )

            print(
                f"[AI CLIENT] Tool discovery started for {app_name}",
                file=sys.stderr,
                flush=True,
            )
            available_tools = await session.list_tools()
            print(
                f"[AI CLIENT] Tool discovery completed for {app_name}",
                file=sys.stderr,
                flush=True,
            )

            tool = next(
                (
                    item
                    for item in available_tools.tools
                    if item.name == ASSESSMENT_TOOL
                ),
                None,
            )

            if tool is None:
                error = (
                    "The MCP assessment server does not expose the "
                    f"required tool {ASSESSMENT_TOOL!r}."
                )
                enter_error(app_name=app_name, error=error, stage="mcp_assessment")

            print(
                f"[AI CLIENT] Assessment request started for {app_name}",
                file=sys.stderr,
                flush=True,
            )
            tool_result = await asyncio.wait_for(
                session.call_tool(
                    ASSESSMENT_TOOL,
                    {"request": request},
                ),
                timeout=ASSESSMENT_TIMEOUT,
            )
            print(
                f"[AI CLIENT] Assessment request completed for {app_name}",
                file=sys.stderr,
                flush=True,
            )
            return parse_tool_result(tool_result, app_name)


def mcp_entry(request):
    """
    Synchronous entry point used by scripts/ci/ai_analysis.py.
    Provider communication and assessment logic belong to the server.
    This function handles MCP transport and response validation only.
    """
    validated_request = validate_request(request)
    context = request.get("context")
    app_name = context.get("app_name")
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        error = (
            "mcp_entry() requires a synchronous execution context; "
            "it cannot run inside an active asyncio event loop."
        )
        enter_error(app_name=app_name, error=error, stage="mcp_execution")

    try:
        return asyncio.run(_mcp_entry(validated_request))
    except asyncio.TimeoutError as exc:
        error = (f"The MCP assessment request exceeded its time limit. {exc}")
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")
    except Exception as exc:
        print(
            "[AI CLIENT ERROR] Full exception traceback:",
            file=sys.stderr,
            flush=True,
        )
        import traceback
        traceback.print_exception(
            type(exc),
            exc,
            exc.__traceback__,
            file=sys.stderr,
        )
        error = (
            "MCP assessment communication failed. "
            f"The artifact must not proceed.  {exc}"
        )
        enter_error(app_name=app_name, error=error, stage="mcp_assessment")
