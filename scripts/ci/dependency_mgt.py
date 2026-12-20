"""Dispatch dependency staging to runtime-specific managers."""

from __future__ import annotations

from pathlib import Path
from python_mgt import stage_python_dependency
from node_mgt import stage_node_dependency
from error_handler import record_pipeline_error

class DependencyStagingError(RuntimeError):
    """Raised when dependency staging fails."""

def enter_error(app_name, error, stage):
        record_pipeline_error(app_name=app_name, stage=stage, error=error)
        raise DependencyStagingError(error)

def stage_dependency(
    runtime: str,
    *,
    app_name: str,
    component_dir: str | Path,
    manifest: str | Path,
    execution_image: str,
    staging_root: str | Path | None = None,
    lockfile: str | Path | None = None,
) -> Path:
    """Stage dependencies using the selected runtime configuration."""

    if not isinstance(runtime, str) or not runtime.strip():
        error = ("runtime must be a nonempty string.")
        enter_error(app_name, error, stage="runtime_validation")

    runtime = runtime.strip().lower()

    if runtime == "python":
        return stage_python_dependency(
            app_name=app_name,
            component_dir=component_dir,
            manifest=manifest,
            execution_image=execution_image,
            staging_root=staging_root,
        )

    if runtime == "node":
        if lockfile is None:
            error = ("Node.js dependency staging requires package-lock.json.")
            enter_error(app_name, error, stage="lockfile_validation")

        return stage_node_dependency(
            app_name=app_name,
            component_dir=component_dir,
            manifest=manifest,
            lockfile=lockfile,
            execution_image=execution_image,
            staging_root=staging_root,
        )

    error = (f"Dependency staging is not implemented for runtime {runtime!r}.")
    enter_error(app_name, error, stage="dependency_validation")
