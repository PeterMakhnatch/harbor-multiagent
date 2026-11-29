import argparse
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from ... import native_evidence as e
from . import (
    aec_branch as br,
    aec_games as games,
    aec_receipt as native,
    model_bill as cost,
    navigation_panel as baseline,
    navigation_world as world,
    waypoint_policy,
    waypoint_receipt as scoreboard,
    waypoint_seat,
)

SCHEMA = "seatlab.native-waypoint-followup/v1"
GATE: e.Record = {
    "min_additional_targets": 4,
    "max_lost_targets": 0,
    "max_new_calls": 16,
    "enrolled_first_attempts": 8,
    "goal_radius": "0.1",
}


def verify(results: Path, pin: str, baseline_path: Path) -> e.Record:
    doc = br.load(results, pin)
    e.require(
        doc.keys() == {"schema", "registration", "registration_pin", "teams"}
        and doc["schema"] == SCHEMA,
        "unknown waypoint study",
    )
    reg = doc["registration"]
    e.require(
        reg["schema"] == "seatlab.prospective-waypoint-teams/v1"
        and native.signature(reg) == doc["registration_pin"]
        and e.same(reg["gate"], GATE),
        "different registration or success criteria",
    )
    old, rows = baseline.audit(baseline_path, reg["baseline"])
    base = br.load(baseline_path, reg["baseline"])
    cells = reg["cells"]
    teams = doc["teams"]
    e.require(
        cells.keys() == teams.keys() == base["files"].keys()
        and len(cells) == 8
        and old["gate"]
        and reg["model"] == old["model"]
        and reg["provider"] == old["provider"]
        and all(
            reg[key] == games.digest(Path(module.__file__).read_bytes())[7:]
            for key, module in (("policy", waypoint_policy), ("adapter", waypoint_seat))
        ),
        "worlds, inference route, installed controller or original comparison differ",
    )
    orig = {r["seed"]: r for r in rows}
    jobs: set[str] = set()
    trials: set[str] = set()
    sessions: set[str] = set()
    tickets: set[str] = set()
    hashes: set[str] = set()
    predicted = {}
    for key, fp in base["files"].items():
        src = br.load(baseline_path.parent / (key + ".json"), fp)
        predicted[key] = src["native"][waypoint_policy.LISTENER]["episode"]
        for finished in (src["original"], *src["native"].values()):
            if finished is not None:
                world.identity(finished, jobs, trials)
        tickets.update(r["ticket_sha256"] for r in src["ledger"]["turns"])
        hashes.update(r["receipt_sha256"] for r in src["ledger"]["turns"])
    gain = lost = hits = 0
    paid = Decimal(0)
    counts: Counter[str] = Counter()
    usage: Counter[str] = Counter()
    completed = []
    missing = []
    for key, item in sorted(teams.items()):
        e.require(isinstance(item, dict) or item is None, "invalid enrolled team")
        cfg = cells[key]
        seed = cfg["seed"]
        sess = cfg["session"]
        e.require(
            type(seed) is int
            and key == f"world-{seed}"
            and cfg["baseline_world_pin"] == base["files"][key]
            and cfg["task_pin"] == base["registration"]["cells"][key]["task_pin"]
            and str(UUID(sess, version=4)) == sess
            and sess not in sessions,
            "wrong first-attempt layout or duplicate session",
        )
        sessions.add(sess)
        if item is None:
            missing.append(seed)
            continue
        proof = item["native"]
        check = native.verify(proof, native.signature(proof))
        e.require(
            item.keys() == {"native", "ledger"}
            and proof["task_pin"] == cfg["task_pin"]
            and not check["scripted_reference"]
            and (check["game"], check["profile"], check["seed"])
            == (games.MPE, "message", seed),
            "new team is not a native trial on the matched layout",
        )
        world.identity(proof, jobs, trials)
        e.require(
            all(
                cost.micros(t["started_utc"]) >= cost.micros(reg["utc"])
                for t in item["ledger"]["turns"]
            ),
            "a fresh provider call predates registration",
        )
        fee, sources = scoreboard.verify(item["ledger"], proof, reg, tickets, hashes)
        paid += cost.usd(fee["usd"])
        counts.update(
            {
                k: fee[k]
                for k in ("calls", "input_tokens", "output_tokens", "cached_tokens")
            }
        )
        usage.update(sources)
        previous = orig[seed]["original"]["goal"]
        hit = check["within_target_radius"]
        gain += int(hit and not previous)
        lost += int(not hit and previous)
        hits += int(hit)
        completed.append(
            {
                "seed": seed,
                "baseline_hit": previous,
                "waypoint_hit": hit,
                "calls": fee["calls"],
                "usd": fee["usd"],
                "matches_replay_prediction": e.same(predicted[key], proof["episode"]),
                "native_trial": proof["harbor"]["trial_id"],
            }
        )
    dense = old["source_model_cost_among_complete"]
    e.require(
        paid <= cost.usd(reg["total_cap_usd"]) and counts["calls"] == usage["new"],
        "candidate cost or decision count differs",
    )
    return {
        "registered": len(cells),
        "completed": len(completed),
        "baseline_goals": old["original_goals"],
        "new_goals": hits,
        "gained": gain,
        "lost": lost,
        "missing": missing,
        "baseline_calls": dense["calls"],
        "waypoint_calls": counts["calls"],
        "baseline_usd": dense["usd"],
        "waypoint_usd": format(paid, "f"),
        "completed_candidate_tokens": {
            k: counts[k] for k in ("input_tokens", "cached_tokens", "output_tokens")
        },
        "exact_native_predictions": sum(
            row["matches_replay_prediction"] for row in completed
        ),
        "actions_by_source": dict(usage),
        "gate": not missing
        and gain - lost >= GATE["min_additional_targets"]
        and lost <= GATE["max_lost_targets"]
        and counts["calls"] <= GATE["max_new_calls"],
        "worlds": completed,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Compare recorded native end-to-end teams, their private model decisions, movement and metered cost; no provider required."
    )
    p.add_argument("results", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument(
        "--baseline",
        type=Path,
        default=Path(__file__).parent / "fixtures" / "role-replication" / "panel.json",
    )
    p.add_argument("--require-gate", action="store_true")
    a = p.parse_args(argv)
    try:
        summary = verify(a.results, a.pin, a.baseline)
        print(json.dumps(summary, indent=2, allow_nan=False))
        return int(a.require_gate and not summary["gate"])
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
