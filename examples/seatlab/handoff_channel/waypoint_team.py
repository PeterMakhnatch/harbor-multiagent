import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from ... import native_evidence as e
from ..visibility import seat_command
from . import (
    aec_branch as br,
    aec_bridge as bridge,
    aec_games as games,
    aec_reference,
    waypoint_policy as policy,
    waypoint_seat,
)
from .farama_runtime import score as scoring


def reference() -> int:
    packet = e.strict_object(sys.stdin.buffer.read(4097), "waypoint backend request")
    e.require(
        packet.keys() == {"schema", "prompt"}
        and packet["schema"] == "seatlab.seat-turn/v1"
        and isinstance(packet["prompt"], str),
        "invalid waypoint request",
    )
    fields = e.strict_object(
        packet["prompt"].rsplit("\n", 1)[-1].encode(), "private waypoint observation"
    )
    e.require(
        fields.keys() == {"schema", "seat", "observation", "waypoints"}
        and fields["schema"] == policy.SCHEMA
        and fields["waypoints"] == [0, 1, 2],
        "invalid waypoint options",
    )
    obs = fields["observation"]
    role = fields["seat"]
    if role == policy.SPEAKER and obs.keys() == {"landmark_color"}:
        choice = aec_reference.choose(
            {
                "schema": "seatlab.aec-actor/v1",
                "game": games.GAME_NAMES[games.MPE],
                "seat": role,
                "observation": obs,
                "legal_actions": [0, 1, 2],
            }
        )
    elif role == policy.LISTENER and obs.keys() == {"delivered_symbol"}:
        choice = policy.index(obs["delivered_symbol"])
    else:
        raise e.Invalid("unexpected private observation for reference backend")
    print(json.dumps({"text": json.dumps({"action": choice})}))
    return 0


def write_new(path: Path, data: e.Record) -> None:
    with path.open("xb") as f:
        f.write(games.wire(data) + b"\n")


def prepare(dest: Path, config: Path | None) -> tuple[Path, dict[str, Path]]:
    roles = games.ROLES[games.MPE]
    exe = str(Path(sys.executable).absolute())
    backend = (
        Path(__file__).with_name("waypoint_reference_command.py").resolve(strict=True)
    )
    real = config is not None
    if config is not None:
        b = e.strict_object(
            e.read_bytes(config.parent, (config.name,), 65536),
            "role-specific backend commands",
        )
        e.require(
            b.keys() == set(roles), "supply one backend per registered native role"
        )
        for spec in b.values():
            seat_command._configured_seat(spec).require_executable()
    else:
        b = {r: {"argv": [exe, "-IB", str(backend)], "env": []} for r in roles}
    dest = dest.absolute()
    dest.mkdir(mode=0o700, exist_ok=False)
    trial = str(uuid4())
    commands = {}
    states = {}
    for role in roles:
        priv = dest / (role + "-backend.json")
        states[role] = dest / (role + ".sqlite3")
        write_new(priv, b[role])
        commands[role] = {
            "argv": [
                exe,
                "-IB",
                str(Path(waypoint_seat.__file__)),
                "--role",
                role,
                "--trial",
                trial,
                "--state",
                str(states[role]),
                "--backend",
                str(priv),
            ],
            "env": b[role]["env"],
        }
    target = dest / "commands.json"
    write_new(target, commands)
    write_new(
        dest / "team.json",
        {
            "schema": "seatlab.waypoint-team/v1",
            "session": trial,
            "backend": "custom" if real else "local reference; no model",
        },
    )
    return target, states


def local(dest: Path, cmd: Path, states: dict[str, Path], seed: int) -> e.Record:
    report = bridge.run(
        argparse.Namespace(
            game=games.MPE,
            profile="message",
            seed=seed,
            out=dest / "episode.json",
            commands=cmd,
        )
    )
    source = br.load(dest / "episode.json", report["receipt_sha256"])
    grade = scoring.score(
        {"game": games.MPE, "profile": "message", "seed": seed}, source
    )
    requests = {}
    for role, dbpath in states.items():
        with closing(
            sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            count, settled = db.execute(
                "SELECT count(*),count(waypoint) FROM intents"
            ).fetchone()
            e.require(count == settled, "request not settled")
            requests[role] = count
    return {
        **report,
        "local_stock_simulator": True,
        "within_target_radius": grade["within_target_radius"],
        "grade": grade["reward"],
        "backend_calls_by_role": requests,
        "commands": str(cmd),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Prepare two waypoint seats for native Harbor, or run a stock simulator with the same command programs. Reference mode makes no model or network calls."
    )
    p.add_argument("action", choices=("prepare", "local"))
    p.add_argument(
        "directory", type=Path, help="new directory, not reused across trials"
    )
    p.add_argument("--seed", type=int)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--reference", action="store_true")
    group.add_argument(
        "--backends",
        type=Path,
        help="JSON: one trusted command configuration for each seat",
    )
    a = p.parse_args(argv)
    try:
        os.umask(0o077)
        e.require(
            (a.action == "local") == (a.seed is not None),
            "--seed is required for local only",
        )
        if a.seed is not None:
            games.configuration(games.MPE, "message", a.seed)
        cmd, states = prepare(a.directory, a.backends)
        res = (
            local(cmd.parent, cmd, states, a.seed)
            if a.action == "local"
            else {
                "commands": str(cmd),
                "run_with": "live_game run TASK NEW_RUN_DIRECTORY --commands "
                + str(cmd),
            }
        )
        print(json.dumps(res, indent=2))
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        TimeoutError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
