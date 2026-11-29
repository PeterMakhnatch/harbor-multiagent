import argparse
import json
import sys
from importlib import metadata
from pathlib import Path

from ... import native_evidence as e
from ..visibility.seat_command import CommandSeat, load_commands
from . import aec_games as games, aec_session as session, panel


def _owners(path: Path | None, roles: tuple[str, str]) -> dict[str, CommandSeat]:
    if path is not None:
        return dict(zip(roles, load_commands(path, roles=roles), strict=True))
    program = Path(__file__).with_name("aec_reference.py").resolve()
    argv = [sys.executable, "-IB", "-S", str(program)]
    return {r: CommandSeat(argv, timeout=10.0) for r in roles}


def run(a: argparse.Namespace) -> e.Record:
    profile = a.profile or games.PROFILES[a.game][0]
    games.configuration(a.game, profile, a.seed)
    if a.out.exists() or a.out.is_symlink() or not a.out.parent.is_dir():
        raise ValueError("supply a new receipt path in an existing directory")
    owners = _owners(a.commands, games.ROLES[a.game])

    def choose(
        position: int, role: str, buf: bytes, allowed: list[int]
    ) -> tuple[int, str]:
        try:
            return games.action_reply(owners[role](buf.decode("utf-8")), buf, allowed)
        except (e.Invalid, ValueError, TimeoutError) as exc:
            raise ValueError(f"turn {position}, seat {role}: {exc}") from None

    record, _ = session.episode(a.game, profile, a.seed, choose)
    encoded = panel.packet(record) + b"\n"
    with a.out.open("xb") as f:
        f.write(encoded)
    return summary(record, games.digest(encoded))


def summary(record: e.Record, pin: str) -> e.Record:
    return {
        "receipt_sha256": pin,
        "game": record["game"],
        "profile": record["profile"],
        "actions_by_seat": record["actions_by_seat"],
        "native_returns": record["returns"],
        "retirements_without_actor_calls": sum(
            r["action"] is None for r in record["turns"]
        ),
    }


def check(a: argparse.Namespace) -> e.Record:
    data = e.read_bytes(a.receipt.parent, (a.receipt.name,), 1 << 20)
    pin = games.digest(data)
    e.require(a.pin is None or a.pin == pin, "receipt pin differs")
    record = e.strict_object(data, "native command receipt")
    fresh, inspected = session.replay(record, inspect_turn=a.turn)
    return inspected if inspected is not None else summary(fresh, pin)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run two trusted SeatLab command seats in a stock PettingZoo game, or replay the native episode with no agents."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser(
        "run",
        help="run one fully native episode; only actor-visible fields enter the two programs",
    )
    start.add_argument("game", choices=tuple(games.ROLES))
    start.add_argument("--seed", type=int, required=True)
    start.add_argument("--profile", choices=(*games.PROFILES[games.MPE], "board"))
    start.add_argument("--out", type=Path, required=True)
    seats = start.add_mutually_exclusive_group(required=True)
    seats.add_argument(
        "--reference",
        action="store_true",
        help="run the bundled programs through the real command transport",
    )
    seats.add_argument(
        "--commands",
        type=Path,
        help="existing SeatLab command config with the game's two role names",
    )
    again = commands.add_parser(
        "replay",
        help="check each native observation, action, reward and actor input, without running seat programs",
    )
    again.add_argument("receipt", type=Path)
    again.add_argument("--pin")
    again.add_argument(
        "--turn",
        type=int,
        help="after verification, print only the exact pre-action frame at this zero-based turn",
    )
    a = parser.parse_args(argv)
    try:
        report = run(a) if a.command == "run" else check(a)
    except (
        e.Invalid,
        e.Incomplete,
        TimeoutError,
        ImportError,
        metadata.PackageNotFoundError,
        OSError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
