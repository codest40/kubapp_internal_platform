import subprocess
from error_handler import record_pipeline_error

def enter_error(app_name, error):
    stage="container_image_publish"
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)

class ImageManager:

    def __init__(self, app_name=None):
        self.app_name=app_name

    def authenticate(self, username=None, password=None):
        if not username or not password:
            error = ("Docker Hub username and password are required")
            enter_error(self.app_name, error)
        try:
            result = subprocess.run(
                [
                    "docker",
                    "login",
                    "--username",
                    username,
                    "--password-stdin",
                ],
                input=password,
                text=True,
                capture_output=True,
                timeout=60,
            )
        except Exception as exc:
            error = f"Docker Login attempt Failed. {exc}"
            enter_error(self.app_name, error)

        if result.returncode != 0:
            error = (
                f"Docker Hub authentication failed for {username}: "
                f"{result.stderr.strip()}"
            )
            enter_error(self.app_name, error)

        print(f"Docker Hub authentication successful for {username}")
        return True

    def push(self, image):
        if not image:
            error = ("Docker image is required for push")
            enter_error(self.app_name, error)

        print(f"Pushing Docker image to Docker Hub: {image}")
        try:
            result = subprocess.run(
                ["docker", "push", image],
                capture_output=True,
                text=True,
                timeout=700,
            )
        except Exception as exc:
            error = f"Docker Push attempt Failed. {exc}"
            enter_error(self.app_name, error)

        if result.returncode != 0:
            error = (
                f"Docker image push failed: {image} | "
                f"REASON: {result.stderr.strip()}"
            )
            enter_error(self.app_name, error)

        print(f"Docker image pushed successfully: {image}")
        return image
