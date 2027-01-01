import os
import json
from pathlib import Path
import shutil
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml
import reuse


DOMAIN = os.getenv("DOMAIN")
REGISTRY = os.getenv("REGISTRY")
MANIFEST = os.getenv("MANIFEST")
ENV = os.getenv("ENV")
MAX_WORKERS = 4

def line():
    return "=" * 60

def require_env():
    if not ENV:
        raise ValueError("ENV is not set")
    if not MANIFEST:
        raise ValueError("MANIFEST is not set")
    if not REGISTRY:
        raise ValueError("REGISTRY is not set")
    if not DOMAIN:
        raise ValueError("DOMAIN is not set")


def get_paths():
    root = reuse.get_root("path")
    if not root:
        raise RuntimeError("Unable to determine repository root")

    manifest = root / MANIFEST / "final_ci_data.json"
    registry = root / REGISTRY / ENV

    return root, manifest, registry


def load_ci_data(manifest):
    if not manifest.is_file():
        raise FileNotFoundError(
            f"CI manifest not found: {manifest}"
        )

    if manifest.stat().st_size == 0:
        raise ValueError(
            f"CI manifest is empty: {manifest}"
        )

    try:
        with manifest.open() as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid CI manifest JSON: {manifest}"
        ) from exc

    if not isinstance(data, dict):
        raise ValueError("CI manifest must contain an object")

    if data.get("env") != ENV:
        raise ValueError(
            f"Environment mismatch: "
            f"workflow={ENV}, manifest={data.get('env')}"
        )

    apps = data.get("apps")

    if not isinstance(apps, dict):
        raise ValueError("CI manifest apps must be an object")

    return apps

def normalize_service_name(name):
    name = name.strip().lower()
    if "_" in name:
        name = name.replace("_", "-")
    if "." in name:
        name = name.replace(".", "-")
    return name

def validate_ci_app(app_name, app):
    if not isinstance(app, dict):
        raise ValueError(
            f"{app_name}: CI application data must be an object"
        )

    required = [
        "image",
        "path",
        "runtime",
        "extra_ci_data",
        "platform_file",
    ]

    for field in required:
        if field not in app:
            raise ValueError(
                f"{app_name}: missing CI field '{field}'"
            )

    if not app["image"]:
        raise ValueError(
            f"{app_name}: image is empty"
        )

    if not app["path"]:
        raise ValueError(
            f"{app_name}: path is empty"
        )

    if not app["runtime"]:
        raise ValueError(
            f"{app_name}: runtime is empty"
        )

    if not isinstance(app["extra_ci_data"], dict):
        raise ValueError(
            f"{app_name}: extra_ci_data must be an object"
        )


def load_platform_config(app_name, platform_file):
    if platform_file is None:
        return {}

    path = Path(platform_file)

    if not path.is_file():
        raise FileNotFoundError(
            f"{app_name}: platform_file does not exist: {path}"
        )

    if path.stat().st_size == 0:
        raise ValueError(
            f"{app_name}: platform_file is empty: {path}"
        )

    try:
        with path.open() as file:
            data = yaml.safe_load(file)
    except yaml.YAMLError as exc:
        raise ValueError(
            f"{app_name}: invalid kubapp.yml: {path}"
        ) from exc

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise ValueError(
            f"{app_name}: kubapp.yml must contain an object"
        )
    return data

def get_image_data(image):
    image = image.strip()

    last_slash = image.rfind("/")
    last_colon = image.rfind(":")
    if last_colon <= last_slash:
        raise ValueError(
            f"Invalid tagged image: {image}"
        )

    repository = image[:last_colon]
    tag = image[last_colon + 1:]

    if not repository or not tag:
        raise ValueError(
            f"Invalid image: {image}"
        )
    return repository, tag

def get_ci_healthcheck(app):
    extra_ci_data = app.get("extra_ci_data")
    if not isinstance(extra_ci_data, dict):
        raise ValueError(
            "extra_ci_data must be an object"
        )

    healthcheck = extra_ci_data.get("healthcheck")
    if not isinstance(healthcheck, dict):
        raise ValueError(
            "extra_ci_data.healthcheck must be an object"
        )
    return healthcheck

def get_health_path(app, platform, type=None):
    platform_app = platform.get("app", {})
    if type == "healthPath" and platform_app.get("healthPath"):
        return platform_app["healthPath"]

    if type == "livePath" and platform_app.get("livePath"):
        return platform_app["livePath"]

    healthcheck = get_ci_healthcheck(app)
    endpoints = healthcheck.get("endpoints")
    if (
        not isinstance(endpoints, list)
        or not endpoints
        or not all(
            isinstance(endpoint, str) and endpoint.strip()
            for endpoint in endpoints
        )
    ):
        raise ValueError(
            "extra_ci_data.healthcheck.endpoints "
            "must be a non-empty list of paths"
        )

    if type == "healthPath":
        return endpoints[0]
    if type == "livePath":
        return endpoints[1] if len(endpoints) > 1 else endpoints[0]
    raise ValueError(
        f"Unsupported health path type: {type}"
    )

def get_port(app, platform):
    platform_app = platform.get("app", {})
    if "port" in platform_app:
        return platform_app["port"]

    healthcheck = get_ci_healthcheck(app)
    if "app_port" in healthcheck:
        return healthcheck["app_port"]
    raise ValueError(
            f"Invalid value healthcheck Ports supplied"
        )


def get_volume_data(app_name, platform):
    storage = platform.get("storage", {})

    volumes = storage.get("volumes", [])

    if volumes:
        volume_name = volumes[0].get("name")
    else:
        volume_name = None

    if not volume_name:
        volume_name = f"{app_name}-vol"

    volume_name = normalize_service_name(volume_name)
    mounts = storage.get("volumeMounts", [])

    if mounts:
        mount = mounts[0]

        mount_volume = mount.get(
            "name",
            volume_name,
        )
        mount_volume = normalize_service_name(mount_volume)
        mount_path = mount.get(
            "mountPath",
            "/tmp",
        )
    else:
        mount_volume = volume_name
        mount_path = "/tmp"

    return volume_name, mount_volume, mount_path


def get_no_vars(platform):
    runtime = platform.get("runtime", {})
    variables = runtime.get("env")

    if variables is None:
        return True

    if not isinstance(variables, dict):
        raise ValueError(
            "runtime.env must be an object"
        )
    return not bool(variables)


def discover_secret_file(app_name, app, root):
    app_dir = (root / app["path"]).resolve()

    candidates = [
        app_dir / "platform_secrets.yml",
        app_dir / "secrets.yml",
    ]

    for secret_file in candidates:
        if secret_file.is_file():
            relative_path = secret_file.relative_to(root)
            print(
                f"[{app_name}] Application secrets detected: "
                f"{relative_path}"
            )
            return str(relative_path)
    print(f"[{app_name}] No application secrets detected")
    return ""

def construct_registry(app_name, app, platform, secret_file):
    repository, tag = get_image_data(
        app["image"]
    )

    service = platform.get("service", {})
    application = platform.get("app", {})
    deploy = platform.get("deploy", {})
    features = platform.get("features", {})

    if not isinstance(service, dict):
        raise ValueError(
            f"{app_name}: service must be an object"
        )

    if not isinstance(application, dict):
        raise ValueError(
            f"{app_name}: app must be an object"
        )

    if not isinstance(deploy, dict):
        raise ValueError(
            f"{app_name}: deploy must be an object"
        )

    if not isinstance(features, dict):
        raise ValueError(
            f"{app_name}: features must be an object"
        )

    app_env = deploy.get("env", ENV)
    if app_env != ENV:
        raise ValueError(
            f"{app_name}: platform env={app_env} "
            f"does not match ENV={ENV}"
        )

    canonical_service = normalize_service_name(
      service.get("name", app_name)
    )

    volume_name, mount_volume, mount_path = (
        get_volume_data(canonical_service, platform)
    )

    service_monitor = features.get(
        "serviceMonitor",
        {}
    )

    top_volume = features.get(
        "topVolume",
        {}
    )

    tmp = features.get(
        "tmp",
        {}
    )

    registry = {
        "service": canonical_service,
        "type": "App",
        "runtime": app["runtime"],
        "computeType": service.get(
            "compute",
            "fargate",
        ),
        "dbAccess": service.get(
            "dbAccess", False,
        ),
        "context": app["path"],
        "image": repository,
        "tag": tag,
        "registry": "docker.io",
        "namespace": ENV,
        "env": app_env,
        "port": get_port(
            app,
            platform,
        ),
        "containerUid": deploy.get(
            "containerUid",
            10000,
        ),
        "basePath": application.get(
            "basePath",
            "/",
        ),
        "healthPath": get_health_path(
            app, platform, "healthPath",
        ),
        "livePath": get_health_path(
            app, platform, "livePath",
        ),
        "svc_monitor_enabled": service_monitor.get(
            "enabled",
            False,
        ),
        "volumes_enabled": top_volume.get(
            "enabled",
            False,
        ),
        "tmp_enabled": tmp.get(
            "enabled",
            False,
        ),
        "tmp_volume": volume_name,
        "mount_vol": mount_volume,
        "mount_path": mount_path,
        "NO_VARS": get_no_vars(
            platform
        ),
        "NO_SECRETS": not bool(secret_file),
        "secret_file": secret_file,
        "CREATED_AT": datetime.now().strftime(
            "%Y-%m-%d_%H-%M-%S"
        ),
    }
    return registry


def validate_registry(app_name, registry):
    required = {
        "service": str,
        "type": str,
        "computeType": str,
        "dbAccess": bool,
        "context": str,
        "image": str,
        "tag": str,
        "registry": str,
        "namespace": str,
        "env": str,
        "port": int,
        "containerUid": int,
        "basePath": str,
        "healthPath": str,
        "livePath": str,
        "svc_monitor_enabled": bool,
        "volumes_enabled": bool,
        "tmp_enabled": bool,
        "tmp_volume": str,
        "mount_vol": str,
        "mount_path": str,
        "NO_VARS": bool,
        "NO_SECRETS": bool,
        "secret_file": str,
        "CREATED_AT": str,
    }

    for field, expected_type in required.items():
        if field not in registry:
            raise ValueError(
                f"{app_name}: missing registry field '{field}'"
            )

        if not isinstance(
            registry[field],
            expected_type,
        ):
            raise ValueError(
                f"{app_name}: registry field '{field}' "
                f"must be {expected_type.__name__}"
            )

    reg = registry["type"]
    reg = reg.strip().lower()
    if reg != "app":
        raise ValueError(
            f"{app_name}: registry type must be App"
        )

    if registry["env"] != ENV:
        raise ValueError(
            f"{app_name}: registry environment mismatch"
        )

    if registry["port"] <= 0:
        raise ValueError(
            f"{app_name}: port must be greater than zero"
        )

    if registry["containerUid"] < 0:
        raise ValueError(
            f"{app_name}: containerUid cannot be negative"
        )


def write_registry(registry_dir, app_name, registry):
    file_path = registry_dir / f"{registry['service']}.json"

    with file_path.open("w") as file:
        json.dump(
            registry,
            file,
            indent=2,
        )
        file.write("\n")

    if not file_path.is_file():
        raise RuntimeError(
            f"{app_name}: registry file was not created"
        )

    return file_path

def build_app_endpoints(root, apps):
    if not DOMAIN:
        raise ValueError("DOMAIN is not set")

    domain = DOMAIN.strip()

    if not domain:
        raise ValueError("DOMAIN cannot be empty")

    if "://" in domain:
        domain = domain.split("://", 1)[1].rstrip("/")

    endpoints_files = [
        root / "sys_monitor" / "backend" / "state" / "app_endpoints.json",
        root / "gitops" / "state" / "endpoints" / "app_endpoints.json",
    ]

    app_endpoints = {}

    for app_name, app in apps.items():
        platform = load_platform_config(
            app_name,
            app["platform_file"],
        )

        application = platform.get("app", {})
        service = platform.get("service", {})

        if not isinstance(application, dict):
            raise ValueError(
                f"{app_name}: app must be an object"
            )

        if not isinstance(service, dict):
            raise ValueError(
                f"{app_name}: service must be an object"
            )

        service_name = normalize_service_name(
            service.get("name", app_name)
        )

        base_url = f"https://{service_name}.{domain}"

        readiness_path = get_health_path(
            app,
            platform,
            "healthPath",
        )

        live_path = get_health_path(
            app,
            platform,
            "livePath",
        )

        app_endpoints[service_name] = {
            "url": base_url,
            "readiness": (
                f"{base_url}/{readiness_path.lstrip('/')}"
            ),
            "liveness": (
                f"{base_url}/{live_path.lstrip('/')}"
            ),
        }

    data = {
        "env": ENV,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "apps": app_endpoints,
    }

    for endpoints_file in endpoints_files:
        endpoints_file.parent.mkdir(parents=True, exist_ok=True)
        with endpoints_file.open("w") as file:
            json.dump(
                data,
                file,
                indent=2,
            )
            file.write("\n")

        print(
            f"[PLATFORM] Application endpoints written: "
            f"{endpoints_file}"
        )
    return endpoints_files

def reconcile_app_registry(registry_dir, desired_apps):
    """
    Only entries with type=App are managed here.
    """

    if not registry_dir.is_dir():
        raise FileNotFoundError(
            f"Registry directory not found: {registry_dir}"
        )

    desired_apps = set(desired_apps)

    removed = []

    for file_path in registry_dir.glob("*.json"):
        try:
            with file_path.open() as file:
                data = json.load(file)
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(
                f"Unable to read registry file: {file_path}"
            ) from exc

        # reconciler only owns App entries.
        registry_type = str(data.get("type", "")).strip().lower()
        if registry_type != "app":
            continue

        service = data.get("service")

        if not service:
            raise ValueError(
                f"App registry entry has no service: {file_path}"
            )

        if service not in desired_apps:
            file_path.unlink()
            removed.append(service)

            print(
                f"Removed stale App registry: "
                f"{file_path}"
            )

    print(
        f"✅ Application registry reconciliation complete: "
        f"{len(removed)} stale App(s) removed"
    )
    return True

def build_one_app(root, registry_dir, app_name, app):
    print(line())
    print(f"[PLATFORM] Processing {app_name}")

    validate_ci_app(
        app_name,
        app,
    )

    print(
        f"[{app_name}] CI data validated"
    )

    platform = load_platform_config(
        app_name,
        app["platform_file"],
    )

    if app["platform_file"]:
        print(
            f"[{app_name}] kubapp.yml loaded"
        )
    else:
        print(
            f"[{app_name}] No kubapp.yml - using defaults"
        )

    secret_file = discover_secret_file(app_name, app, root)
    if secret_file:
        print(
            f"[{app_name}] {secret_file} detected"
        )
    else:
        print(
            f"[{app_name}] No secret file detected"
        )

    registry = construct_registry(
        app_name,
        app,
        platform,
        secret_file,
    )

    validate_registry(
        app_name,
        registry,
    )

    print(
        f"[{app_name}] Registry validated"
    )

    file_path = write_registry(
        registry_dir,
        app_name,
        registry,
    )

    print(
        f"[{app_name}] Registry written: {file_path}"
    )
    return app_name, registry["service"], file_path


def create_rollback_snapshot(root, registry_dir, env):
    """
    Snapshot the current registry and Helm values before deployment.
    Stores them under:
    gitops/state/rollback_options/<env>/<timestamp>/
    Retains only the latest five snapshots per environment.
    """

    registry_files = sorted(
        path for path in registry_dir.glob("*.json")
        if path.is_file()
    )

    values_dir = root / "gitops" / "envs" / env / "apps"

    values_files = sorted(
        values_dir.glob("*/values.yaml")
    ) if values_dir.is_dir() else []

    if not registry_files and not values_files:
        print(
            f"[ROLLBACK] No existing registry or Helm values "
            f"files for {env}. Skipping snapshot."
        )
        return None

    snapshot_root = (
        root / "gitops" / "state" / "rollback_options" / env
    )
    snapshot_root.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )

    snapshot_dir = snapshot_root / timestamp
    temp_dir = snapshot_root / f".tmp-{timestamp}"

    try:
        # Build the snapshot in a temporary directory first.
        # Rename it only after all files have been copied.
        temp_dir.mkdir()
        registry_snapshot = temp_dir / "registry"
        registry_snapshot.mkdir()

        for source_file in registry_files:
            shutil.copy2(
                source_file,
                registry_snapshot / source_file.name
            )

        values_snapshot = temp_dir / "envs" / "apps"
        values_snapshot.mkdir(parents=True)

        for source_file in values_files:
            service_dir = values_snapshot / source_file.parent.name
            service_dir.mkdir(parents=True, exist_ok=True)

            shutil.copy2(
                source_file,
                service_dir / source_file.name
            )

        copied_registry = list(registry_snapshot.glob("*.json"))
        copied_values = list(values_snapshot.glob("*/values.yaml"))

        if len(copied_registry) != len(registry_files):
            raise RuntimeError(
                "Rollback registry snapshot is incomplete."
            )

        if len(copied_values) != len(values_files):
            raise RuntimeError(
                "Rollback Helm values snapshot is incomplete."
            )

        temp_dir.rename(snapshot_dir)

    except Exception:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        raise

    print(
        f"[ROLLBACK] Snapshot created: {snapshot_dir} "
        f"({len(registry_files)} registry files, "
        f"{len(values_files)} Helm values files)"
    )

    # Keep only the five newest snapshots for this environment.
    snapshots = sorted(
        (
            path for path in snapshot_root.iterdir()
            if path.is_dir() and not path.name.startswith(".tmp-")
        ),
        key=lambda path: path.name,
        reverse=True
    )

    for old_snapshot in snapshots[5:]:
        shutil.rmtree(old_snapshot)
        print(
            f"[ROLLBACK] Removed old snapshot: {old_snapshot.name}"
        )
    return snapshot_dir

def main():
    require_env()
    root, manifest, registry_dir = get_paths()
    print(line())
    print("BUILD APPLICATION REGISTRY")
    print(line())
    print(f"ENV: {ENV}")
    print(f"MANIFEST: {manifest}")
    print(f"REGISTRY: {registry_dir}")
    print(line())

    apps = load_ci_data(manifest)
    registry_dir.mkdir(parents=True, exist_ok=True)
    rollback_snapshot = create_rollback_snapshot(root, registry_dir, ENV)
    desired_services = set()

    if not apps:
        success = True
        print("No applications found in CI manifest")
    else:
      futures = {}
      with ThreadPoolExecutor(
          max_workers=min(
              MAX_WORKERS,
              len(apps),
          )
      ) as executor:

          for app_name, app in apps.items():
              future = executor.submit(
                  build_one_app,
                  root,
                  registry_dir,
                  app_name,
                  app,
              )

              futures[future] = app_name

          success = True

          for future in as_completed(futures):
              app_name = futures[future]

              try:
                  app_name, service_name, file_path = future.result()
                  desired_services.add(service_name)
                  print(
                      f"✅ {app_name}: platform registry completed"
                  )
              except Exception as exc:
                  success = False
                  print(
                      f"❌ {app_name}: platform registry failed - {exc}"
                  )

      print(line())

    if not success:
        raise RuntimeError("One or more application registries failed")

    build_app_endpoints(root, apps)
    print(
        f"Application registry build completed: "
        f"{len(apps)} application(s)"
    )

    print(line())
    success = reconcile_app_registry(
      registry_dir=registry_dir,
      desired_apps=desired_services,
    )

    if not success:
        print(f"❌ FAILED: Application registry reconcilation. "
              f"Check {registry_dir}" )
        raise RuntimeError("Application registry reconciliation failed")
    print(line())


if __name__ == "__main__":
    main()
