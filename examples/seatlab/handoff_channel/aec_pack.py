import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as e
from . import aec_games as games
from .farama_runtime import layout


def describe(files: dict[str, bytes]) -> str:
    return games.digest(
        games.wire(
            {
                "files": [
                    [p, games.digest(files[p]), p in layout.EXECUTABLES]
                    for p in sorted(files)
                ]
            }
        )
    )


def export(task: Path, game: str, profile: str, seed: int) -> str:
    files = layout.files(game, profile, seed)
    task.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        dest = task / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(data)
        dest.chmod(0o755 if name in layout.EXECUTABLES else 0o644)
    return describe(files)


def registered(task: Path) -> tuple[e.Record, str]:
    from .farama_runtime.layout import SCENE

    raw = e.read_bytes(task, Path(SCENE).parts, 2048)
    s = e.strict_object(raw, "assigned game")
    e.require(
        s.keys() == {"game", "profile", "seed"}, "fixed native registration required"
    )
    expected = layout.files(s["game"], s["profile"], s["seed"])
    e.require(
        {
            p.relative_to(task).as_posix()
            for p in task.rglob("*")
            if not p.is_dir() or p.is_symlink()
        }
        == set(expected),
        "native task file set differs",
    )
    for name, data in expected.items():
        e.require(
            e.read_bytes(task, Path(name).parts, 1 << 20) == data
            and bool((task / name).stat().st_mode & 0o111)
            == (name in layout.EXECUTABLES),
            f"different registered task source: {name}",
        )
    return s, describe(expected)


def job(task: Path, jobs: Path) -> e.Record:
    s, _ = registered(task)
    e.require(
        not jobs.resolve().is_relative_to(task.resolve()),
        "jobs must be outside the task",
    )
    return {
        "schema_version": 1,
        "participants": [{"seat": r, "name": "oracle"} for r in games.ROLES[s["game"]]],
        "n_attempts": 1,
        "n_concurrent_trials": 1,
        "retry": {"max_retries": 0},
        "jobs_dir": str(jobs.resolve()),
        "environment": {"type": "docker", "delete": True},
        "verifier": {"disable": False},
        "tasks": [{"path": str(task.resolve())}],
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Build and qualify a native Harbor task around a stock two-seat game."
    )
    sub = p.add_subparsers(required=True, dest="cmd")
    b = sub.add_parser("create")
    b.add_argument("task", type=Path)
    b.add_argument("--game", choices=tuple(games.ROLES), required=True)
    b.add_argument("--profile", required=True)
    b.add_argument("--seed", type=int, required=True)
    j = sub.add_parser("job")
    j.add_argument("task", type=Path)
    j.add_argument("--jobs", type=Path, required=True)
    try:
        a = p.parse_args()
        if a.cmd == "create":
            out = {"task_pin": export(a.task, a.game, a.profile, a.seed)}
        else:
            out = job(a.task, a.jobs)
        print(json.dumps(out, indent=2))
        return 0
    except (ValueError, OSError, e.Invalid, e.Incomplete) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
