import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from .. import capsule
from . import live, live_proof as proof

LIMIT = 16 * 1024 * 1024
REASONS = (
    "not_staged",
    "not_launched",
    "no_native_result",
    "native_exception",
    "no_native_reward",
)


def compare(packet: e.Record) -> e.Record:
    e.require(
        packet.keys()
        == {"schema", "seeds", "episodes", "condition", "trials", "unmeasured"}
        and packet["schema"] == proof.PANEL,
        "invalid registered commit panel",
    )
    result = proof.report(
        packet["seeds"], packet["episodes"], packet["condition"], packet["trials"]
    )
    absent = packet["unmeasured"]
    e.require(
        isinstance(absent, list) and len(absent) == len(result["missing"]),
        "missing trials lack dispositions",
    )
    for row, expected in zip(absent, result["missing"], strict=True):
        e.require(
            isinstance(row, dict)
            and row.keys() == {"seed", "arm", "reason"}
            and e.same({"seed": row["seed"], "arm": row["arm"]}, expected)
            and row["reason"] in REASONS,
            "invalid unmeasured cell",
        )
    result["missing"] = absent
    return result


def pack(parent: Path, seeds: list[int], episodes: int, condition: str) -> e.Record:
    proof.report(seeds, episodes, condition, [])
    rows, absent = [], []
    for seed in seeds:
        for arm in live.ARMS:
            root = parent / f"{seed}-{arm}"
            if not root.exists():
                absent.append({"seed": seed, "arm": arm, "reason": "not_staged"})
                continue
            expected = {
                "seed": seed,
                "arm": arm,
                "episodes": episodes,
                "condition": condition,
            }
            e.require(
                e.same(live.validate(root), expected),
                "staged trial differs from the requested plan",
            )
            folder = root / "trials"
            if not folder.exists():
                absent.append(
                    {
                        "seed": seed,
                        "arm": arm,
                        "reason": "no_native_result"
                        if (root / "launch-claimed").exists()
                        else "not_launched",
                    }
                )
                continue
            name = live.config(root, arm, episodes)["trial_name"]
            contents = list(folder.iterdir())
            e.require(
                all(p.name == name for p in contents), "unexpected extra native attempt"
            )
            result = folder / name / "result.json"
            if not result.is_file():
                absent.append({"seed": seed, "arm": arm, "reason": "no_native_result"})
                continue
            native = e.strict_object(
                e.read_bytes(result.parent, ("result.json",), 2 * 1024 * 1024),
                "native attempt",
            )
            if (
                native.get("exception_info") is not None
                or native.get("reward_valid") is False
            ):
                absent.append(
                    {
                        "seed": seed,
                        "arm": arm,
                        "reason": "native_exception"
                        if native.get("exception_info") is not None
                        else "no_native_reward",
                    }
                )
                continue
            rows.append(proof.collect(root))
    packet = {
        "schema": proof.PANEL,
        "seeds": seeds,
        "episodes": episodes,
        "condition": condition,
        "trials": rows,
        "unmeasured": absent,
    }
    compare(packet)
    return packet


def main() -> int:
    p = argparse.ArgumentParser(
        description="Compare first-attempt native dispatch teams. Never start Harbor or call a model."
    )
    cmds = p.add_subparsers(dest="op", required=True)
    collect = cmds.add_parser(
        "collect", help="collect DIR/SEED-{raw,guarded} into a portable file"
    )
    collect.add_argument("cells", type=Path)
    collect.add_argument("--seeds", type=int, nargs="+", required=True)
    collect.add_argument("--episodes", type=int, required=True)
    collect.add_argument(
        "--condition", choices=("fresh", "silent", "stale", "reordered"), required=True
    )
    collect.add_argument("--out", type=Path, required=True)
    check = cmds.add_parser(
        "report",
        help="replay the stock task and compare measured teams with the registered denominator",
    )
    check.add_argument("packet", type=Path)
    check.add_argument("--pin", help="required SHA-256 for the exact published bytes")
    check.add_argument("--require-gain", action="store_true")
    a = p.parse_args()
    try:
        if a.op == "collect":
            data = pack(a.cells.resolve(strict=True), a.seeds, a.episodes, a.condition)
            payload = capsule.encode_view(data) + b"\n"
            e.require(
                len(payload) <= LIMIT, "panel exceeds the portable archive size limit"
            )
            with a.out.open("xb") as f:
                f.write(payload)
            print(
                json.dumps(
                    {
                        "sha256": proof.seal(data),
                        "registered": 2 * len(a.seeds),
                        "collected": len(data["trials"]),
                    }
                )
            )
            return 0
        raw = e.read_bytes(a.packet.parent, (a.packet.name,), LIMIT)
        e.require(
            a.pin is None or a.pin == sha256(raw).hexdigest(), "receipt pin mismatch"
        )
        out = compare(e.strict_object(raw, "native commit comparison"))
        print(json.dumps(out, indent=2, allow_nan=False))
        return 3 if out["missing"] else int(a.require_gain and out["gate"] != "pass")
    except (
        e.Invalid,
        e.Incomplete,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RecursionError,
    ) as error:
        print(f"dispatch result: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
