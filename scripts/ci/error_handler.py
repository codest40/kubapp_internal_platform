import uuid
from pathlib import Path
import traceback
import os
import json
import fcntl
import threading
from datetime import datetime
import inspect


CI_ERROR_DIR = (
    Path(__file__).resolve().parents[2]
    / "gitops"
    / "state"
    / "ci_errors"
)

_ERROR_THREAD_LOCK = threading.Lock()


def init_file():
    """Initialise an execution-specific CI error file."""
    execution_id = uuid.uuid4().hex
    error_file = CI_ERROR_DIR / f"ci-{execution_id}.jsonl"
    CI_ERROR_DIR.mkdir(parents=True, exist_ok=True)
    error_file.touch(exist_ok=False)
    os.environ["KUBAPP_CI_ERROR_FILE"] = str(error_file.resolve())
    return error_file

def get_error_context():
    """Identify the function that originated the error report."""
    frame = inspect.currentframe()
    try:
        caller = frame.f_back

        helper_functions = {
            "record_pipeline_error",
            "enter_error",
        }

        while caller:
            if caller.f_code.co_name not in helper_functions:
                return {
                    "script": Path(caller.f_code.co_filename).name,
                    "function": caller.f_code.co_name,
                }

            caller = caller.f_back

        return {
            "script": "<unknown>",
            "function": "<unknown>",
        }

    finally:
        del frame

def record_pipeline_error( app_name, stage, error):
    """Record an important KUBAPP CI failure."""

    if not isinstance(error, (BaseException, str)):
        raise TypeError(
            "error must be an exception instance or string"
        )

    error_file = os.environ.get("KUBAPP_CI_ERROR_FILE")
    if not error_file:
        raise RuntimeError(
            "KUBAPP_CI_ERROR_FILE is not configured"
        )

    context = get_error_context()
    error_path = Path(error_file).resolve()
    error_record = {
        "app_name": app_name,
        "stage": stage,
        "script": context["script"],
        "function": context["function"],
        "error_type": (
            type(error).__name__
            if isinstance(error, BaseException)
            else "PipelineError"
        ),
        "timestamp": datetime.now().astimezone().isoformat(),
        "message": str(error),
        "traceback": (
            "".join(
                traceback.format_exception(
                    type(error),
                    error,
                    error.__traceback__,
                )
            )
            if isinstance(error, BaseException)
            else None
        ),
    }

    serialized_error = (
        json.dumps(error_record, ensure_ascii=False) + "\n"
    )

    lock_path = error_path.with_suffix(
        error_path.suffix + ".lock"
    )

    with _ERROR_THREAD_LOCK:
        with open(lock_path, "a", encoding="utf-8") as lock_file:
            fcntl.flock(
                lock_file.fileno(),
                fcntl.LOCK_EX,
            )

            try:
                with open(
                    error_path,
                    "a",
                    encoding="utf-8",
                ) as error_file_handle:

                    error_file_handle.write(serialized_error)
                    error_file_handle.flush()
                    os.fsync(error_file_handle.fileno())

            finally:
                fcntl.flock(
                    lock_file.fileno(),
                    fcntl.LOCK_UN,
                )


def read_pipeline_errors():
    """Read and return all recorded CI errors."""

    error_file = os.environ.get("KUBAPP_CI_ERROR_FILE")
    if not error_file:
        raise RuntimeError(
            "KUBAPP_CI_ERROR_FILE is not configured"
        )

    error_path = Path(error_file)
    if not error_path.exists():
        return []

    errors = []
    with error_path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                errors.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"Invalid CI error record at line {line_number}"
                ) from exc

    return errors


def print_pipeline_errors():
    """Print the consolidated CI error report."""

    errors = read_pipeline_errors()
    if not errors:
        print("No pipeline errors were recorded.")
        return

    print("\n")
    print("*" * 80)
    print(f"KUBAPP CI ERROR REPORT ({len(errors)} errors)")
    print("*" * 80)

    for index, error in enumerate(errors, start=1):

        print(f"\nERROR {index}")
        print("#" * 60)

        print(f"Application : {error['app_name']}")
        print(f"Stage       : {error['stage']}")
        print(f"Script      : {error['script']}")
        print(f"Function    : {error['function']}")
        print(f"Error type  : {error['error_type']}")
        print(f"Timestamp   : {error['timestamp']}")
        print(f"Message     : {error['message']}")

        if error.get("traceback"):
            print("\nTraceback:")
            print(error["traceback"])

    print("\n" + "=" * 80)


def cleanup_pipeline_errors():
    """Delete the execution-specific error and lock files."""

    error_file = os.environ.get("KUBAPP_CI_ERROR_FILE")

    if not error_file:
        return

    error_path = Path(error_file).resolve()
    lock_path = error_path.with_suffix(
        error_path.suffix + ".lock"
    )

    error_path.unlink(missing_ok=True)
    lock_path.unlink(missing_ok=True)
    os.environ.pop("KUBAPP_CI_ERROR_FILE", None)
