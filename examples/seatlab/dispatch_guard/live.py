import argparse
import hashlib
import os
import runpy
import sys
from pathlib import Path
from typing import Any

from .. import run_panel
from ..visibility import calendar_driver

ARMS = ("raw", "guarded")
POLICIES = (*ARMS, "routed")
ROLES = ("inventory", "dispatch")
AGENT = "examples.seatlab.dispatch_guard.live_seat:LiveSeat"


def inputs(seed: int, episodes: int, condition: str) -> dict[str, bytes]:
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("seed must be an integer in [0, 2^31)")
    if type(episodes) is not int or not 1 <= episodes <= 256:
        raise ValueError("expected 1 to 256 shipments per trial")
    if condition not in ("fresh", "stale", "silent", "reordered"):
        raise ValueError("expected a native condition with two active seats")
    settings = {
        "schema": "seatlab.scenario/v1",
        "seed": seed,
        "condition": condition,
        "episodes": episodes,
    }
    return {
        name: run_panel._json(settings).encode()
        if name == run_panel.SCENARIO
        else (run_panel.TASK_DIR / name).read_bytes()
        for name in run_panel.TASK_FILES
    }


def config(root: Path, arm: str, episodes: int) -> dict[str, Any]:
    if arm not in POLICIES:
        raise ValueError("unknown commit policy")
    tag = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return {
        "schema_version": 1,
        "task": {"path": str(root / f"dispatch-commit-{tag}")},
        "trial_name": f"dispatch-commit-{tag}",
        "trials_dir": str(root / "trials"),
        "environment": {
            "type": "docker",
            "force_build": True,
            "delete": True,
            "stream": False,
        },
        "verifier": {"disable": False},
        "participants": [
            {
                "seat": role,
                "import_path": AGENT,
                "kwargs": {
                    "role": role,
                    "guarded": arm == "guarded" and role == "dispatch",
                    "episodes": episodes,
                    **(
                        {"trust_current_reports": True}
                        if arm == "routed" and role == "dispatch"
                        else {}
                    ),
                },
            }
            for role in ROLES
        ],
    }


def stage(root: Path, arm: str, seed: int, episodes: int, condition: str) -> None:
    files = inputs(seed, episodes, condition)
    job = config(root, arm, episodes)
    task = Path(job["task"]["path"])
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in files.items():
        path = task / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        path.chmod(0o755 if name.endswith(".sh") else 0o644)
    for directory in (task, *(p for p in task.rglob("*") if p.is_dir())):
        directory.chmod(0o755)
    (root / "config.json").write_text(run_panel._json(job))
    (root / "design.json").write_text(
        run_panel._json(
            {"seed": seed, "episodes": episodes, "condition": condition, "arm": arm}
        )
    )


def validate(root: Path) -> dict[str, Any]:
    design = run_panel._read_object(root / "design.json")
    if design.keys() != {"seed", "episodes", "condition", "arm"}:
        raise ValueError("unexpected trial design")
    job = config(root, design["arm"], design["episodes"])
    if run_panel._read_object(root / "config.json") != job:
        raise ValueError("trial configuration differs from registered seat policies")
    files = inputs(design["seed"], design["episodes"], design["condition"])
    task = Path(job["task"]["path"])
    nodes = list(task.rglob("*"))
    if (
        task.is_symlink()
        or any(p.is_symlink() for p in nodes)
        or {str(p.relative_to(task)) for p in nodes if p.is_file()} != set(files)
    ):
        raise ValueError("unexpected files in native dispatch task")
    if any((task / name).read_bytes() != data for name, data in files.items()):
        raise ValueError("native dispatch task bytes differ")
    return design


def launch(root: Path, commands: Path) -> None:
    validate(root)
    harbor = calendar_driver._entrypoint(Path(sys.executable).parent / "harbor")
    if (root / "trials").exists():
        raise ValueError("stage already has a native attempt")
    with (root / "launch-claimed").open("x"):
        pass
    from . import live_seat

    live_seat.bind(commands)
    env = calendar_driver._native_env(root)
    repo = Path(__file__).resolve().parents[3]
    env["PYTHONPATH"] = str(repo / "src") + os.pathsep + env["PYTHONPATH"]
    os.environ.clear()
    os.environ.update(env)
    sys.path[:0] = env["PYTHONPATH"].split(os.pathsep)
    os.chdir(root)
    sys.argv = [str(harbor), "trial", "start", "-c", str(root / "config.json")]
    runpy.run_path(str(harbor), run_name="__main__")


def main() -> int:
    p = argparse.ArgumentParser(
        description="Prepare and run one stock Dispatch Handoff trial with two trusted host seat commands."
    )
    sub = p.add_subparsers(dest="op", required=True)
    create = sub.add_parser("stage")
    create.add_argument("directory", type=Path)
    create.add_argument("--arm", choices=POLICIES, required=True)
    create.add_argument("--seed", type=int, required=True)
    create.add_argument("--episodes", type=int, default=8)
    create.add_argument(
        "--condition",
        choices=("fresh", "stale", "silent", "reordered"),
        default="reordered",
    )
    run = sub.add_parser("run")
    run.add_argument("directory", type=Path)
    run.add_argument("--seat-commands", type=Path, required=True)
    args = p.parse_args()
    root = args.directory.expanduser().resolve()
    try:
        if args.op == "stage":
            stage(root, args.arm, args.seed, args.episodes, args.condition)
            print(root / "config.json")
        else:
            launch(root, args.seat_commands.resolve(strict=True))
    except (ValueError, OSError, KeyError, TypeError) as e:
        print(f"dispatch commit trial: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
