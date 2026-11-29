import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as branch,
    aec_games as games,
    aec_receipt as receipts,
    model_bill as bill,
    navigation_world as w,
)

SCHEMA = "seatlab.navigation-role-panel/v1"
ENDPOINT = "terminal stock squared distance <= 0.01, not cumulative return"
REGISTERED_GATE = (
    "Complete all eight registered first attempts; no retries. At least four more "
    "layouts ending within the 0.1 target radius with the reference receiver and zero "
    "losses of a baseline success. Every complete intervention must match every turn, "
    "native target flag and both returns in a different Harbor trial. If a held "
    "teammate encounters an unknown input, record no score. All claimed model "
    "choices and charges must bind to unique provider receipts."
)


def summarize(rows: list[e.Record], registered: int, minimum: int) -> e.Record:
    e.require(
        type(registered) is int
        and 1 <= registered <= 128
        and type(minimum) is int
        and 0 <= minimum <= registered
        and len(rows) <= registered,
        "invalid panel size or success criterion",
    )
    known = [r for r in rows if r["replaced"][w.LISTENER]["goal"] is not None]
    new = sum(
        not r["original"]["goal"] and r["replaced"][w.LISTENER]["goal"] for r in known
    )
    lost = sum(
        r["original"]["goal"] and not r["replaced"][w.LISTENER]["goal"] for r in known
    )
    unknown = registered - len(known)
    balance = new - lost
    totals = {
        k: sum(r["paid"][k] for r in rows)
        for k in ("calls", "input_tokens", "cached_tokens", "output_tokens")
    }
    totals["usd"] = format(
        sum((bill.usd(r["paid"]["usd"]) for r in rows), Decimal(0)), "f"
    )
    sg = [r for r in rows if r["replaced"][w.SPEAKER]["goal"] is not None]
    return {
        "enrolled": registered,
        "completed_source_teams": len(rows),
        "identified_receiver_swaps": len(known),
        "identified_speaker_swaps": len(sg),
        "original_goals": sum(r["original"]["goal"] for r in rows),
        "receiver_swap_goals_among_identified": sum(
            r["replaced"][w.LISTENER]["goal"] for r in known
        ),
        "new_goals": new,
        "lost_goals": lost,
        "net_goals_range_if_missing": [balance - unknown, balance + unknown],
        "minimum_net_goals": minimum,
        "gate": len(rows) == registered
        and not unknown
        and lost == 0
        and balance >= minimum,
        "speaker_swaps_with_identical_entire_source_episode": sum(
            r["replaced"][w.SPEAKER]["actions_different_from_source"] == 0
            and r["replaced"][w.SPEAKER]["status"] == "complete"
            for r in rows
        ),
        "correct_original_signals": sum(
            r["original_agreement_with_reference"].get(w.SPEAKER, 0) for r in rows
        ),
        "original_signals": sum(r["native_seat_decisions"][w.SPEAKER] for r in rows),
        "speaker_turns_fixed_in_identified_receiver_swaps": sum(
            r["replaced"][w.LISTENER]["identical_held_inputs"] for r in known
        ),
        "verified_native_jobs": len(rows) + len(known) + len(sg),
        "source_model_cost_among_complete": totals,
    }


def audit(path: Path, pin: str) -> tuple[e.Record, list[e.Record]]:
    panel = branch.load(path, pin)
    e.require(
        panel.keys() == {"schema", "registration", "registration_pin", "files"}
        and panel["schema"] == SCHEMA,
        "unknown navigation replication",
    )
    reg = panel["registration"]
    e.require(
        receipts.signature(reg) == panel["registration_pin"]
        and reg["schema"] == "seatlab.prospective-navigation-role-replication/v1"
        and reg["gate"] == REGISTERED_GATE
        and reg["endpoint"] == ENDPOINT,
        "registration commitment mismatch",
    )
    cells = reg["cells"]
    files = panel["files"]
    e.require(
        isinstance(cells, dict)
        and len(cells) == 8
        and reg["actual_planned_calls"] == 400
        and isinstance(files, dict)
        and files.keys() == cells.keys(),
        "report one status for every registered team, even when missing",
    )
    trials: set[str] = set()
    jobs: set[str] = set()
    tickets: set[str] = set()
    hashes: set[str] = set()
    rows = []
    for slot, cfg in sorted(cells.items()):
        games.configuration(cfg["game"], cfg["profile"], cfg["seed"])
        e.require(
            slot == f"world-{cfg['seed']}"
            and cfg["game"] == games.MPE
            and cfg["profile"] == "message"
            and cfg["world"] == games.GAME_NAMES[games.MPE]
            and e.same(cfg["roles"], list(games.ROLES[games.MPE])),
            "unregistered game, seat order or invalid world path",
        )
        fp = files[slot]
        if fp is None:
            continue
        e.require(receipts._pin(fp), "invalid team commitment")
        data = branch.load(path.parent / (slot + ".json"), fp)
        rows.append(w.world(data, cfg, reg, jobs, trials, tickets, hashes))
    summary = summarize(rows, len(cells), 4)
    e.require(
        summary["verified_native_jobs"] == len(jobs) == len(trials)
        and summary["source_model_cost_among_complete"]["calls"]
        == len(tickets)
        == len(hashes)
        and bill.usd(summary["source_model_cost_among_complete"]["usd"])
        <= bill.usd(reg["total_cap_usd"]),
        "cohort identity, cost or request totals differ",
    )
    return {
        **summary,
        "model": reg["model"],
        "provider": reg["provider"],
        "registration_pin": panel["registration_pin"],
    }, rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Verify original MiMo decisions, paired reference substitutions and native grades for each enrolled navigation world. No Harbor install, API credentials or Docker."
    )
    p.add_argument("panel", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument(
        "--world",
        type=int,
        help="print the verified role outcomes and costs for one seed",
    )
    p.add_argument("--require-gate", action="store_true")
    a = p.parse_args(argv)
    try:
        result, rows = audit(a.panel, a.pin)
        out = result
        if a.world is not None:
            matches = [r for r in rows if r["seed"] == a.world]
            e.require(len(matches) == 1, "world missing or not in this registration")
            out = matches[0]
        print(json.dumps(out, indent=2, allow_nan=False))
        return int(a.require_gate and not result["gate"])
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
