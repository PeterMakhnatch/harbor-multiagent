import argparse
import json
import os
import runpy
import sys
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_bridge,
    aec_games as games,
    aec_pack as pack,
    aec_receipt as receipts,
    branch_native,
)

AGENT = "examples.seatlab.handoff_channel.command_player:LivePlayer"


def config(task: Path, directory: Path) -> e.Record:
    scene, _ = pack.registered(task)
    game = scene["game"]
    base = pack.job(task, directory / "jobs")
    base["participants"] = [
        {"seat": r, "import_path": AGENT, "kwargs": {"role": r, "game": game}}
        for r in games.ROLES[game]
    ]
    return base


def launch(task: Path, directory: Path, commands: Path | None) -> None:
    from ..visibility import calendar_driver
    from . import command_player

    cfg = config(task, directory)
    s, _ = pack.registered(task)
    roles = games.ROLES[s["game"]]
    owners = aec_bridge._owners(commands, roles)
    for owner in owners.values():
        owner.require_executable()
    harbor = calendar_driver._entrypoint(Path(sys.executable).parent / "harbor")
    e.require(not command_player.BOUND, "game players are already bound")
    directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    with (directory / "job.json").open("x", encoding="utf8") as stream:
        json.dump(cfg, stream, sort_keys=True)
    command_player.BOUND.update(owners)
    env = calendar_driver._native_env(directory)
    root = Path(__file__).resolve().parents[3]
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env["PYTHONPATH"]
    os.environ.clear()
    os.environ.update(env)
    sys.path[:0] = env["PYTHONPATH"].split(os.pathsep)
    os.chdir(directory)
    sys.argv = [str(harbor), "run", "-c", str(directory / "job.json")]
    runpy.run_path(str(harbor), run_name="__main__")


def collect(task: Path, job: Path) -> e.Record:
    from . import command_player

    proof = receipts.collect(task, job)
    episode = proof["episode"]
    roles = games.ROLES[episode["game"]]
    trial, cfg, _, _ = receipts._job(job, task)
    out = receipts.native.document(trial, "result.json")
    rows = e.seat_map(out["seat_results"], "completed participants", roles)
    actual = e.seat_map(cfg["participants"], "registered participants", roles)
    expected = e.seat_map(
        config(task, job.parent.parent)["participants"], "expected participants", roles
    )
    tapes = branch_native.tapes(episode)
    for r in roles:
        e.require(
            e.same(actual[r], receipts.ns.normalize(receipts.ns.native(), expected[r])),
            "different registered live role",
        )
        info = rows[r]["agent_info"]
        meta = rows[r]["agent_result"]["metadata"]
        e.require(
            info.get("name") == command_player.NAME
            and info.get("version") == "1.0.0"
            and info.get("model_info") is None
            and e.same(
                meta,
                {
                    "schema": command_player.SCHEMA,
                    "role": r,
                    "closed": True,
                    "moves": tapes[r],
                },
            ),
            "live participant did not acknowledge the complete native episode",
        )
    return proof


def main() -> int:
    p = argparse.ArgumentParser(
        description="Play a stock PettingZoo game inside Harbor using two actual host command seats. No player credentials enter the containers."
    )
    sub = p.add_subparsers(dest="action", required=True)
    r = sub.add_parser("run")
    r.add_argument("task", type=Path)
    r.add_argument("run_directory", type=Path)
    choice = r.add_mutually_exclusive_group(required=True)
    choice.add_argument("--commands", type=Path)
    choice.add_argument("--reference", action="store_true")
    c = sub.add_parser("collect")
    c.add_argument("task", type=Path)
    c.add_argument("job", type=Path)
    c.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        task = a.task.resolve(strict=True)
        if a.action == "run":
            launch(
                task,
                a.run_directory.resolve(),
                a.commands.resolve(strict=True) if a.commands else None,
            )
        else:
            proof = collect(task, a.job.resolve(strict=True))
            raw = games.wire(proof) + b"\n"
            with a.out.open("xb") as stream:
                stream.write(raw)
            print(
                json.dumps(
                    {
                        "pin": games.digest(raw),
                        "reward": proof["grade"]["reward"],
                        "actions": proof["episode"]["actions_by_seat"],
                    }
                )
            )
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        e.Invalid,
        e.Incomplete,
        ImportError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
