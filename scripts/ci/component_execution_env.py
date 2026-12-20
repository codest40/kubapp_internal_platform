"""Execution boundary for developer-controlled KUBAPP CI commands.

Component commands execute through Podman with configured resource limits,
filesystem restrictions, and network policy. Failure to establish the
container execution boundary must not trigger host-subprocess execution.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from podman_execution import PodmanExecution, PodmanExecutionError
from variables import RUNTIME_DEPENDENCY_CONFIG
from error_handler import record_pipeline_error


_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_VALUE_LIMIT = 32_768
_ERROR_OUTPUT_LIMIT = 4_000


class ComponentEnvironmentError(RuntimeError):
    """Raised when a component command cannot be executed correctly."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def enter_error(app_name, stage=None, error=None, returncode=None, stdout="", stderr="",):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise ComponentEnvironmentError(error, returncode=returncode, stdout=stdout, stderr=stderr)

@dataclass(frozen=True)
class ExecutionPolicy:
    network: str = "disabled"
    filesystem: str = "restricted"
    no_new_privileges: bool = True
    hide_docker_socket: bool = True
    cpu_quota_percent: int = 100
    memory_bytes: int = 512 * 1024 * 1024
    process_limit: int = 64
    timeout_seconds: int = 120

    def validate(self, app_name: str) -> None:
        if self.network not in {"disabled", "enabled"}:
            error = f"Unsupported network policy: {self.network!r}"
            enter_error(app_name, stage="network_validation", error=error)

        if self.filesystem != "restricted":
            error = f"Unsupported filesystem policy: {self.filesystem!r}"
            enter_error(app_name, stage="filesystem_validation", error=error)

        for name in (
            "cpu_quota_percent",
            "memory_bytes",
            "process_limit",
            "timeout_seconds",
        ):
            value = getattr(self, name)
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value <= 0
            ):
                error = f"Execution policy {name} must be a positive integer."
                enter_error(app_name, stage="policy_validation", error=error)

class ComponentEnvironment:
    def __init__(
        self,
        app_name: str,
        component_dir: str | Path,
        component_env: Mapping[str, str],
        writable_paths: Sequence[str | Path] | None = None,
        policy: ExecutionPolicy | None = None,
        execution_image: str | None = None,
        dependency_dir: str | Path | None = None,
        runtime: str | None = None,
    ) -> None:
        if not isinstance(app_name, str) or not app_name.strip():
            error = "app_name must be a nonempty string."
            enter_error(app_name, stage="app_name_validation", error=error)

        if not isinstance(component_env, Mapping):
            error = "component_env must be an explicitly prepared mapping."
            enter_error(app_name, stage="env_validation", error=error)

        if runtime not in RUNTIME_DEPENDENCY_CONFIG:
            error = f"Unsupported dependency runtime: {runtime!r}"
            enter_error(app_name, stage="runtime_validation", error=error)

        if (
            not isinstance(execution_image, str)
            or not execution_image.strip()
        ):
            error = "A nonempty execution_image is required."
            enter_error(app_name, stage="image_validation", error=error)

        self.runtime = runtime
        self.runtime_dependency_config = RUNTIME_DEPENDENCY_CONFIG[runtime]
        self.execution_image = execution_image

        self.app_name = app_name
        try:
            self.component_dir = Path(component_dir).resolve(strict=True)
        except (OSError, RuntimeError, TypeError) as exc:
            error = f"Cannot resolve component directory: {exc}"
            enter_error(app_name, stage="path_validation", error=error)

        self.policy = policy or ExecutionPolicy()
        if not isinstance(self.policy, ExecutionPolicy):
            error = "policy must be an ExecutionPolicy instance."
            enter_error(self.app_name, stage="policy_validation", error=error)
        self.policy.validate(self.app_name)
        self.dependency_dir: Path | None = None

        if not self.component_dir.is_dir():
            error = f"[{app_name}] Component directory does not exist."
            enter_error(app_name, stage="path_validation", error=error)

        self.component_env = self._validate_environment(component_env, app_name)

        supplied_paths = (
            [self.component_dir]
            if writable_paths is None
            else writable_paths
        )
        self.writable_paths = self._validate_writable_paths(supplied_paths, self.app_name)
        self.last_execution_mode: str | None = None

        if dependency_dir is not None:
            self.set_dependency_environment(dependency_dir)

    @staticmethod
    def _validate_environment(
        component_env: Mapping[str, str],
        app_name: str,
    ) -> dict[str, str]:
        validated: dict[str, str] = {}

        for name, value in component_env.items():
            if (
                not isinstance(name, str)
                or not _ENV_NAME_PATTERN.fullmatch(name)
            ):
                error = (
                    "Component environment contains an invalid variable name."
                )
                enter_error(app_name, stage="env_validation", error=error)

            if not isinstance(value, str):
                error = f"Environment variable {name!r} must have a string value."
                enter_error(app_name, stage="env_validation", error=error)

            if "\x00" in value:
                error = f"Environment variable {name!r} contains a NUL byte."
                enter_error(app_name, stage="env_validation", error=error)

            if len(value) > _ENV_VALUE_LIMIT:
                error = f"Environment variable {name!r} exceeds the size limit."
                enter_error(app_name, stage="env_validation", error=error)
            validated[name] = value
        return validated

    def _validate_writable_paths(
        self,
        paths: Sequence[str | Path],
        app_name: str,
    ) -> list[Path]:
        validated: list[Path] = []

        for supplied_path in paths:
            try:
                path = Path(supplied_path).resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                error = f"Cannot resolve writable path: {supplied_path}:  {exc}"
                enter_error(app_name, stage="path_validation", error=error)

            if not path.is_dir():
                error = f"Writable path must be an existing directory: {path}"
                enter_error(app_name, stage="path_validation", error=error)

            if path == Path("/"):
                error = "The filesystem root cannot be writable."
                enter_error(app_name, stage="filesystem_validation", error=error)

            validated.append(path)

        if self.component_dir not in validated:
            error = "The component directory must be explicitly writable."
            enter_error(app_name, stage="path_validation", error=error)

        return list(dict.fromkeys(validated))

    @staticmethod
    def _launcher_environment() -> dict[str, str]:
        env = {
            "HOME": str(Path.home()),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
        }

        for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            value = os.environ.get(name)
            if value:
                env[name] = value

        return env

    def _validate_command(self, command: Sequence[str], app_name) -> list[str]:
        if isinstance(command, (str, bytes)):
            error = "Command must be a sequence of arguments, not a string."
            enter_error(app_name, stage="datatype_validation", error=error)

        if not command:
            error = "Command cannot be empty."
            enter_error(app_name, stage="value_validation", error=error)

        if any(
            not isinstance(part, str) or not part or "\x00" in part
            for part in command
        ):
            error = "Command arguments must be nonempty strings without NUL bytes."
            enter_error(app_name, stage="value_validation", error=error)

        return list(command)

    def _resolve_working_directory(
        self,
        cwd: str | Path | None,
        app_name: str,
    ) -> Path:
        try:
            working_dir = Path(
                cwd if cwd is not None else self.component_dir
            ).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            error = f"Cannot resolve the command working directory. {exc}"
            enter_error(app_name, stage="path_validation", error=error)

        if not working_dir.is_dir():
            error = f"Command working directory is not a directory: {working_dir}"
            enter_error(app_name, stage="path_validation", error=error)

        try:
            working_dir.relative_to(self.component_dir)
        except ValueError as exc:
            error = (
            f"Command working directory must remain inside the component. {exc}"
            )
            enter_error(app_name, stage="path_validation", error=error)
        return working_dir

    def _resolve_timeout(self, timeout_seconds: int | None, app_name: str) -> int:
        timeout = (
            self.policy.timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )

        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or timeout <= 0
        ):
            error = "timeout_seconds must be a positive integer."
            enter_error(app_name, stage="datatype_validation", error=error)

        return timeout

    def _report_degraded_execution(self, reason: str) -> None:
        message = (
            f"[{self.app_name}] WARNING: {reason} "
            "OS-level isolation must not be assumed where the relevant "
            "restriction has not been demonstrated."
        )
        warnings.warn(message, RuntimeWarning, stacklevel=2)
        print(message, flush=True)

    @staticmethod
    def _limited_output(value: str) -> str:
        if len(value) <= _ERROR_OUTPUT_LIMIT:
            return value
        return value[:_ERROR_OUTPUT_LIMIT] + "\n[output truncated]"

    def set_dependency_environment(
        self,
        dependency_dir: str | Path,
    ) -> None:
        """Attach a prepared dependency directory for read-only execution."""

        try:
            path = Path(dependency_dir).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            error = f"Dependency environment must be an accessible directory. {exc}"
            enter_error(self.app_name, stage="dependency_validation", error=error)

        if not path.is_dir():
            error = "Dependency environment must be an existing directory."
            enter_error(self.app_name, stage="dependency_validation", error=error)

        config = self.runtime_dependency_config
        if not isinstance(config, dict):
            error = (
                f"Incomplete dependency configuration for runtime: "
                f"{self.runtime!r}"
            )
            enter_error(self.app_name, stage="datatype_validation", error=error)

        runtime_dir = path / config["dependency_path"]
        if not runtime_dir.is_dir():
            error = (
                "Prepared dependency environment is missing its runtime "
                f"directory: {config['dependency_path']}"
            )
            enter_error(self.app_name, stage="dependency_validation", error=error)

        required_path = path / config["required_path"]
        if not (
            required_path.is_file()
            or required_path.is_symlink()
        ):
            error = (
                "Prepared dependency environment is missing its required "
                f"runtime file: {config['required_path']}"
            )
            enter_error(self.app_name, stage="dependency_validation", error=error)
        self.dependency_dir = path

    def run(
        self,
        command: Sequence[str],
        cwd: str | Path | None = None,
        label: str | None = None,
        timeout_seconds: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command_args = self._validate_command(command, self.app_name)
        working_dir = self._resolve_working_directory(cwd, self.app_name)
        timeout = self._resolve_timeout(timeout_seconds, self.app_name)
        command_label = label or "Component command"
        start_time = time.monotonic()

        if not isinstance(self.execution_image, str) or not self.execution_image:
            error = f"[{self.app_name}] No execution image has been configured."
            enter_error(self.app_name, stage="image_validation", error=error)

        if self.policy.network == "disabled":
            self._report_degraded_execution(
                "Disabled network policy is implemented by this backend."
            )
        try:
            backend = PodmanExecution(
                app_name=self.app_name,
                image=self.execution_image,
                component_dir=self.component_dir,
                component_env=self.component_env,
                writable_paths=self.writable_paths,
                cpu_quota_percent=self.policy.cpu_quota_percent,
                memory_bytes=self.policy.memory_bytes,
                process_limit=self.policy.process_limit,
                no_new_privileges=self.policy.no_new_privileges,
                hide_docker_socket=self.policy.hide_docker_socket,
                network=self.policy.network,
                dependency_dir=self.dependency_dir,
                runtime=self.runtime,
            )

            result = backend.run(
                command=command_args,
                cwd=working_dir,
                timeout_seconds=timeout,
            )
            self.last_execution_mode = "podman"

        except PodmanExecutionError as exc:
            self.last_execution_mode = "podman_failed"
            error = (f"[{self.app_name}] Unable to execute {command_label} "
                f"Error Reraised.")
            enter_error(self.app_name, stage="podman_execution", error=error)

        elapsed = time.monotonic() - start_time

        if result.returncode != 0:
            stdout = result.stdout or ""
            stderr = result.stderr or ""

            summary = (
                f"[{self.app_name}] {command_label} failed with exit code "
                f"{result.returncode} after {elapsed:.2f}s."
            )

            if stdout:
                summary += "\nstdout:\n" + self._limited_output(stdout)

            if stderr:
                summary += "\nstderr:\n" + self._limited_output(stderr)

            enter_error(
              self.app_name, stage="command_execution", error=summary,
              returncode=result.returncode, stdout=stdout, stderr=stderr,
            )

        return result
