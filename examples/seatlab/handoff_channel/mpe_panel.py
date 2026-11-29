import argparse
import json
import math
import struct
import sys
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from . import panel
from .limits import Case, Panel

SCHEMA = "seatlab.mpe-native-moves/v1"
GAME_VERSIONS = {"mpe2": "1.1.1", "pettingzoo": "1.26.1"}
PINS = {
    "mpe2/simple_speaker_listener/simple_speaker_listener.py": "c09baa241c91c90b5027c0f7fd8fcd01c59a9ec07d3b1d36bd4e9f0b6125783e",
    "mpe2/_mpe_utils/core.py": "5578e48334bff321881b095d22391726fbb7096c7ad50456cc928e9bcc04f315",
    "mpe2/_mpe_utils/simple_env.py": "ac5753a926e2dde45fad63738ce5c9af7bed1d67daad2f54e47f66c28b0e818a",
}
ROLES = ("speaker_0", "listener_0")
ACTIONS = ("stay", "left", "right", "down", "up")
OFFSETS = ((0.0, 0.0), (-0.05, 0.0), (0.05, 0.0), (0.0, -0.05), (0.0, 0.05))
COLORS = tuple(
    struct.pack("<3f", *[0.65 if i == g else 0.15 for i in range(3)]).hex()
    for g in range(3)
)
SIGNALS = tuple(
    struct.pack("<3f", *[float(i == g) for i in range(3)]) for g in range(3)
)
FIXTURE = Path(__file__).parent / "fixtures/mpe-speaker-listener.json"


def check_seeds(seeds: object) -> None:
    e.require(
        isinstance(seeds, list)
        and 1 <= len(seeds) <= 64
        and all(type(s) is int and 0 <= s < 2**31 for s in seeds)
        and seeds == sorted(set(seeds)),
        "supply 1 to 64 unique sorted native seed integers",
    )


def _own(views: object) -> bytes:
    if not isinstance(views, list) or len(views) != 3:
        raise e.Invalid("missing transmitted symbol")
    inputs = []
    for i, src in enumerate(views):
        if type(src) is not str or len(src) != 88:
            raise e.Invalid("wrong native listener observation size")
        raw = bytes.fromhex(src)
        e.require(
            raw.hex() == src and raw[32:] == SIGNALS[i],
            "native observation did not deliver the registered message",
        )
        inputs.append(raw[:32])
    e.require(
        len(set(inputs)) == 1, "a signal changed the listener's private observation"
    )
    return inputs[0]


def _rewards(raw: object) -> tuple[float, ...]:
    if (
        not isinstance(raw, list)
        or len(raw) != 3
        or not isinstance(raw[0], list)
        or len(raw[0]) != 5
    ):
        raise e.Invalid("wrong native action matrix")
    e.require(
        raw[0] == raw[1] == raw[2],
        "a signal directly changed the stock reward of a fixed move",
    )
    out = []
    for s in raw[0]:
        if type(s) is not str or not 1 <= len(s) <= 32:
            raise e.Invalid("invalid encoded reward")
        v = float.fromhex(s)
        e.require(
            v.hex() == s and math.isfinite(v) and v <= 0.0,
            "invalid native squared-distance reward",
        )
        out.append(v)
    return tuple(out)


def _decision(row: e.Record) -> tuple[Case, int]:
    goal = row["goal"]
    e.require(
        type(goal) is int and 0 <= goal < 3 and row["sender"] == COLORS[goal],
        "goal not grounded in the native speaker input",
    )
    own = _own(row["views"])
    physical = struct.unpack("<8f", own)
    e.require(
        physical[:2] == (0, 0)
        and all(math.isfinite(v) and abs(v) <= 2 for v in physical[2:]),
        "unexpected listener geometry before movement",
    )
    x, y = physical[2 + 2 * goal : 4 + 2 * goal]
    scores = _rewards(row["rewards"])
    estimates = [-((x - dx) ** 2 + (y - dy) ** 2) for dx, dy in OFFSETS]
    for observed, estimated, (dx, dy) in zip(scores, estimates, OFFSETS, strict=True):
        error = 2e-13 + 4e-7 * (
            abs(x) * (abs(x) + abs(dx)) + abs(y) * (abs(y) + abs(dy))
        )
        e.require(
            abs(observed - estimated) <= error,
            "native move reward disagrees with its visible geometry",
        )
    best = max(scores)
    wins = tuple(int(v == best) for v in scores)
    predicted = max(range(len(ACTIONS)), key=estimates.__getitem__)
    case = Case(f"mpe-{row['seed']}-{goal}", bytes.fromhex(row["sender"]), own, wins)
    return case, wins[predicted]


def panels(archive: e.Record) -> tuple[panel.Study, panel.Study, e.Record]:
    e.require(
        archive.keys() == {"schema", "versions", "source_sha256", "seeds", "rows"}
        and archive["schema"] == SCHEMA
        and archive["source_sha256"] == PINS,
        "wrong Farama evidence or game source",
    )
    versions = archive["versions"]
    e.require(
        type(versions) is dict
        and versions.keys() == {*GAME_VERSIONS, "gymnasium", "numpy"}
        and all(type(v) is str and 1 <= len(v) <= 40 for v in versions.values())
        and all(versions[k] == v for k, v in GAME_VERSIONS.items()),
        "unsupported native package versions",
    )
    seeds = archive["seeds"]
    check_seeds(seeds)
    rows = archive["rows"]
    e.require(
        isinstance(rows, list) and len(rows) == 4 * len(seeds),
        "incomplete native layout enrollment",
    )
    data: dict[tuple[int, str, int], tuple[Case, int, e.Record]] = {}
    for r in rows:
        e.require(
            type(r) is dict
            and r.keys() == {"seed", "reset", "goal", "sender", "views", "rewards"},
            "invalid native layout fields",
        )
        e.require(
            type(r["seed"]) is int
            and r["seed"] in seeds
            and r["reset"] in ("natural", "matched"),
            "unregistered layout or reset method",
        )
        case, correct = _decision(r)
        key = (r["seed"], r["reset"], r["goal"])
        e.require(key not in data, "duplicate native layout/goal")
        data[key] = case, correct, r
    for s in seeds:
        natural = [
            r
            for (seed, mode, _), (_, _, r) in data.items()
            if mode == "natural" and seed == s
        ]
        e.require(
            len(natural) == 1 and all((s, "matched", g) in data for g in range(3)),
            "incomplete goal-matched set",
        )
        original = natural[0]
        twin = data[s, "matched", original["goal"]][2]
        e.require(
            all(original[k] == twin[k] for k in ("sender", "views", "rewards")),
            "forced goal did not reproduce its unmodified upstream reset",
        )
        e.require(
            len({data[s, "matched", g][0].receiver for g in range(3)}) == 1,
            "goal change also changed the listener's private layout",
        )
    studies = []
    metrics = {}
    for mode in ("natural", "matched"):
        keys = sorted(k for k in data if k[1] == mode)
        cases = [data[k][0] for k in keys]
        studies.append(
            panel.Study(Panel(cases), ACTIONS, {"speaker_color": [k[2] for k in keys]})
        )
        metrics[mode] = {
            "source_worlds": len(cases),
            "native_rollouts": 15 * len(cases),
            "distinct_listener_layouts": len({c.receiver for c in cases}),
            "geometry_wins": sum(data[k][1] for k in keys),
        }
    return studies[0], studies[1], metrics


def _portable(s: panel.Study) -> e.Record:
    return {
        "schema": panel.SCHEMA,
        "actions": list(s.actions),
        "worlds": [
            {
                "id": c.label,
                "sender": c.sender.hex(),
                "receiver": c.receiver.hex(),
                "wins": list(c.wins),
                "weight": c.weight,
                "channels": {name: values[i] for name, values in s.channels.items()},
            }
            for i, c in enumerate(s.panel.cases)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Check whether native Farama moves distinguish silence from communication. No simulator or network required."
    )
    p.add_argument("receipt", type=Path, nargs="?", default=FIXTURE)
    p.add_argument("--pin", help="expected sha256:... of this receipt")
    p.add_argument(
        "--export",
        choices=("natural", "matched"),
        help="export the selected generic panel",
    )
    p.add_argument("--out", type=Path)
    p.add_argument("--require-contrast", action="store_true")
    args = p.parse_args(argv)
    try:
        if bool(args.export) != bool(args.out):
            raise ValueError("use --export and --out together")
        raw = e.read_bytes(args.receipt.parent, (args.receipt.name,), 2 << 20)
        pin = "sha256:" + sha256(raw).hexdigest()
        e.require(
            args.pin is None or args.pin == pin, "wrong native receipt commitment"
        )
        src = e.strict_object(raw, "Farama move evidence")
        normal, paired, stats = panels(src)
        for mode, study in (("natural", normal), ("matched", paired)):
            p_ = study.panel
            stats[mode].update(
                best_moves_by_symbols={str(k): p_.best(k).score for k in (1, 2, 3)},
                speaker_colors=p_.fixed(study.channels["speaker_color"]).score,
            )
        passed = (
            stats["natural"]["best_moves_by_symbols"]["1"] == normal.panel.weight
            and stats["matched"]["best_moves_by_symbols"]["1"] < paired.panel.weight
            and all(
                stats[mode]["speaker_colors"]
                == stats[mode]["geometry_wins"]
                == stats[mode]["source_worlds"]
                for mode in stats
            )
        )
        if args.export:
            with args.out.open("xb") as f:
                f.write(
                    panel.packet(
                        _portable(normal if args.export == "natural" else paired)
                    )
                    + b"\n"
                )
        print(
            json.dumps(
                {
                    "source_sha256": pin,
                    "versions": src["versions"],
                    "comparison": stats,
                    "contrast_passed": passed,
                },
                indent=2,
                allow_nan=False,
            )
        )
        return int(args.require_contrast and not passed)
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        OverflowError,
        RecursionError,
        e.Invalid,
        e.Incomplete,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
