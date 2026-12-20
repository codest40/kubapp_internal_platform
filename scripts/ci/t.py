import os

def enter_error(app_name, stage=None, error=None):
    print(f"app_name: {app_name} \n"
        f"stage: {stage} \n"
        f"error: {error}"
    )

try:
    with open("t.env", "r") as file:
      print(file.open())
except Exception as exc:
    error = f"{exc}"
    enter_error(app_name="test", stage="initial_stage", error=error)
