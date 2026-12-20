import subprocess

from reuse import get_timestamp
from error_handler import record_pipeline_error


def enter_error(app_name, error):
    stage="container_validation"
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise RuntimeError(error)

class ValidateContainer:

    def __init__(
        self,
        app_name=None,
        app_dir=None,
        runtime=None,
        manifest=None,
        dockerfile=None,
    ):
        self.app_name = app_name
        self.app_dir = app_dir
        self.runtime = runtime
        self.manifest = manifest
        self.dockerfile = dockerfile

    def tag(self, image, user):
        if not user or not image:
            error = ("Image and Docker Hub user are required for tagging")
            enter_error(self.app_name, error)

        timestamp = get_timestamp()
        image_name = image.rsplit("/", 1)[-1]
        image_name, separator, existing_tag = image_name.partition(":")

        tag_suffix = f"{existing_tag}-{timestamp}" if separator else timestamp
        tagged_image = f"{user}/{image_name}:{tag_suffix}"

        try:
            subprocess.run(
                ["docker", "tag", image, tagged_image],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except Exception as exc:
            error = f"Docker Tag attempt Failed. {exc}"
            enter_error(self.app_name, error)

        print(f"Docker image tagged successfully: {tagged_image}")
        return tagged_image

    def validate_image(self, image):
        if not image:
            error = ("No Docker image provided for validation")
            enter_error(self.app_name, error)

        try:
            result = subprocess.run(
                ["docker", "image", "inspect", image],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except Exception as exc:
            error = f"Docker Image Inspect attempt Failed. {exc}"
            enter_error(self.app_name, error)

        if result.returncode != 0:
            error = (
                f"Image validation failed: {image} | "
                f"REASON: {result.stderr.strip()}"
            )
            enter_error(self.app_name, error)

        print(f"Docker image validation passed: {image}")
        return True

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
