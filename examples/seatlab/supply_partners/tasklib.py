from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

TASK_DIR = Path(__file__).resolve().parents[2] / "tasks" / "mindustry-supply"


def _source(name: str) -> SimpleNamespace:
    # Importing writes __pycache__ into the native task and changes its study pin.
    return SimpleNamespace(**run_path(str(TASK_DIR / "environment" / f"{name}.py")))


supply = _source("supply")
runtime = _source("runtime")
