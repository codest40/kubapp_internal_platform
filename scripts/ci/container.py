import subprocess
import time
import requests
from error_handler import record_pipeline_error


def enter_error(app_name, error):
    stage="container_test"
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)

class ContainerManager:

    def __init__(self, app_name=None):
        self.app_name=app_name

    def validate(self, value, message):
        if not value:
            enter_error(self.app_name, message)

    def start_container(
        self,
        image,
        app_port,
    ):
        container_name=self.app_name

        self.validate(image, "Image name is required to start container")
        self.validate(
            container_name,
            "Container name is required to start container",
        )
        self.validate(
            app_port,
            "Application port is required to start container",
        )

        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-e",
                    "CI=true",
                    "-d",
                    "--name",
                    container_name,
                    "-p",
                    str(app_port),
                    image,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            error = f"Docker container creation timed out. {exc}"
            enter_error(self.app_name, error)
        except subprocess.CalledProcessError as exc:
            error = (
                f"Docker failed to create container {container_name}. "
                f"{exc.stderr}"
            )
            enter_error(self.app_name, error)
        except OSError as exc:
            error = f"Unable to execute Docker. {exc}"
            enter_error(self.app_name, error)

        try:
            result = subprocess.run(
                [
                    "docker",
                    "port",
                    container_name,
                    f"{app_port}/tcp",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )

            port_mapping = result.stdout.strip().splitlines()
            if not port_mapping:
                raise ValueError(
                    f"Unable to retrieve allocated host port for {container_name}"
                )
            host_port = int(port_mapping[0].rsplit(":", 1)[-1])

        except subprocess.TimeoutExpired as exc:
            error = f"Docker port retrieval timed out. {exc}"
            enter_error(self.app_name, error)
        except subprocess.CalledProcessError as exc:
            error = f"Unable to retrieve Docker port mapping. {exc.stderr}"
            enter_error(self.app_name, error)
        except (OSError, ValueError) as exc:
            error = f"Unable to retrieve allocated host port. {exc}"
            enter_error(self.app_name, error)
        print(
            f"Container started successfully: {container_name} "
            f"(host port: {host_port}, app port: {app_port})"
        )
        return container_name, host_port

    def test_container(
        self,
        container,
        host_port,
        endpoints,
        expected_status=200,
        retries=10,
        delay=2,
    ):
        self.validate(container, "Container name is required to test container")
        self.validate(host_port, "Host port is required to test container")
        self.validate(endpoints, "Container endpoints are required to test container")

        if isinstance(endpoints, str):
            endpoints = [endpoints]

        for endpoint in endpoints:
            self.validate(endpoint, "Container endpoint cannot be empty")

            url = f"http://localhost:{host_port}/{str(endpoint).lstrip('/')}"
            print(f"[{container}]: Testing {url}")

            for attempt in range(1, retries + 1):
                try:
                    response = requests.get(url, timeout=5)

                    if response.status_code == expected_status:
                        print(
                            f"Application health check passed: {url} "
                            f"returned HTTP {response.status_code}"
                        )
                        break

                    print(
                        f"[{container}] Health check attempt "
                        f"{attempt}/{retries} returned HTTP "
                        f"{response.status_code}"
                    )

                except requests.RequestException as exc:
                    print(
                        f"[{container}] Health check attempt "
                        f"{attempt}/{retries} failed: {exc}"
                    )

                if attempt < retries:
                    time.sleep(delay)
            else:
                msg=""
                try:
                    app_log = subprocess.run(
                        ["docker", "logs", container],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    msg = (
                        f"[{container}] log errors:\n{app_log.stderr}"
                        if app_log.stderr
                        else "No Docker log errors available."
                    )

                except Exception as exc:
                    msg = f"Docker app Log collection Failed. {exc}"

                error = (
                     f"Application health check failed: {url}\n "
                     f"[{container} Logs]: {msg}"
                )
                enter_error(self.app_name, error)

        return True

    def stop_container(self, container):
        self.validate(
            container,
            "Container name is required to stop container",
        )

        try:
            subprocess.run(
                ["docker", "stop", container],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception as exc:
            error = f"[{container}] Stop attempt failed. {exc}"
            enter_error(self.app_name, error)
        print(f"Container stopped successfully: {container}")
        return container

    def remove_container(self, container):
        self.validate(
            container,
            "Container name is required to remove container",
        )

        try:
            subprocess.run(
                ["docker", "rm", container],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except Exception as exc:
            error = f"[{container}] Remove attempt failed. {exc}"
            enter_error(self.app_name, error)

        print(f"Container removed successfully: {container}")
        return container
