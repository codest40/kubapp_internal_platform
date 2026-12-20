import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import sys
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CI_DIR))
from error_handler import record_pipeline_error


class SonarQubeAPIError(RuntimeError):
    pass

def enter_error(error, app_name="general_report", stage="sonarqube_api"):
    record_pipeline_error(app_name=app_name, stage=stage, error=error)
    raise SonarQubeAPIError(error)

class SonarQubeAPI:
    def __init__(self, config, app_name):
        self.app_name = app_name
        self.host_url = config["host_url"].rstrip("/")
        self.token = config["token"]

    def request(self, method, endpoint, params=None):
        url = f"{self.host_url}{endpoint}"

        encoded_params = urllib.parse.urlencode(
            params or {},
            doseq=True,
        )

        data = None
        if method.upper() == "GET" and encoded_params:
            url = f"{url}?{encoded_params}"

        elif method.upper() == "POST":
            data = encoded_params.encode("utf-8")

        credentials = base64.b64encode(
            f"{self.token}:".encode("utf-8")
        ).decode("ascii")

        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Basic {credentials}",
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method=method.upper(),
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=30,
            ) as response:

                body = response.read().decode("utf-8")
                if not body:
                    return {}

                return json.loads(body)

        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode(
                "utf-8",
                errors="replace",
            )

            error = (
                f"SonarQube API request failed: "
                f"{method.upper()} {endpoint} "
                f"(HTTP {exc.code}): {error_body}: "
                f"{exc}"
            )
            enter_error(error, app_name=self.app_name)

        except urllib.error.URLError as exc:
            error = f"Unable to communicate with SonarQube: {exc}"
            enter_error(error, app_name=self.app_name)

    def get(self, endpoint, params=None):
        return self.request("GET", endpoint, params)

    def post(self, endpoint, params=None):
        return self.request("POST", endpoint, params)
