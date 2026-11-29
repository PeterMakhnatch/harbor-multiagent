import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from .. import evidence
from . import action, live_proof as proof, live_report

KINDS = (
    "no_current_report",
    "outside_report",
    "lower_ranked_in_report",
    "best_in_report",
)


def advice(local: action.Shipment, chosen: str) -> tuple[str, str]:
    if chosen not in action.BAY_SET:
        raise ValueError("illegal draft action")
    if local.revision != 2 or local.best_reported is None:
        return KINDS[0], chosen
    if chosen not in local.reported:
        return KINDS[1], local.best_reported
    if chosen != local.best_reported:
        return KINDS[2], local.best_reported
    return KINDS[3], chosen


def entries(team: e.Record, phase: str) -> list[e.Record]:
    e.require(phase in ("draft", "submitted"), "unknown decision phase")
    scenario = proof.settings(team["seed"], team["episodes"], team["condition"])
    world = proof._world(scenario, team["inventory"])
    view = world.view("dispatch")
    private = action.observe(view)
    original = team[phase]
    choices = {r["id"]: r["bay"] for r in original["rows"]}
    actions = {i: advice(s, choices[i]) for i, s in private.items()}
    proposal = {"rows": [{"id": i, "bay": bay} for i, (_, bay) in actions.items()]}
    world.submit("dispatch", original)
    dossier = world.evidence()
    grades = evidence._score(dossier)["rows"]
    _, projected = proof._outcome(scenario, team["inventory"], proposal)
    out = []
    for raw, case, grade, other in zip(
        view["cases"], dossier["cases"], grades, projected, strict=True
    ):
        i = raw["id"]
        e.require(
            i == case["id"] == grade["id"], "stock and local shipment identities differ"
        )
        kind, bay = actions[i]
        coverage = (
            "unseen"
            if kind == KINDS[0]
            else "true"
            if set(private[i].reported) == set(case["after"])
            else "false"
        )
        out.append(
            {
                "seed": team["seed"],
                "arm": team["arm"],
                "shipment": i,
                "phase": phase,
                "available_before_commit": {
                    "utilities": raw["utilities"],
                    "delivered_reports": raw["messages"],
                    "chosen": choices[i],
                    "status": kind,
                    "best_if_report_trusted": bay if kind != KINDS[0] else None,
                },
                "available_only_to_scorer": {
                    "actual_bays": case["after"],
                    "current_report_truth": coverage,
                    "choice_feasible": grade["feasible"],
                    "choice_optimal": grade["optimal"],
                    "projected_optimal": other,
                },
            }
        )
    return out


def summarize(rows: list[e.Record]) -> e.Record:
    fields = (
        "shipments",
        "true_current_reports",
        "false_current_reports",
        "unseen_current_reports",
        "original_optimal",
        "projected_optimal",
        "repairs",
        "breaks",
    )
    groups: dict[str, Counter[str]] = {
        k: Counter(dict.fromkeys(fields, 0)) for k in KINDS
    }
    examples: dict[str, e.Record] = {}
    for row in rows:
        local, truth = row["available_before_commit"], row["available_only_to_scorer"]
        label = local["status"]
        g = groups[label]
        good, after = truth["choice_optimal"], truth["projected_optimal"]
        g.update(
            (
                "shipments",
                f"{truth['current_report_truth']}_current_reports",
            )
        )
        g["original_optimal"] += int(good)
        g["projected_optimal"] += int(after)
        g["repairs"] += int(after and not good)
        g["breaks"] += int(good and not after)
        if not good and label not in examples:
            examples[label] = {k: row[k] for k in ("seed", "arm", "shipment")}
    totals: Counter[str] = Counter()
    for g in groups.values():
        totals.update(g)
    e.require(
        totals["shipments"] == len(rows)
        and totals["projected_optimal"] - totals["original_optimal"]
        == totals["repairs"] - totals["breaks"],
        "stock accounting does not reconcile",
    )
    return {
        "totals": dict(totals),
        "visible_at_commit": {k: dict(v) for k, v in groups.items()},
        "example_misses": examples,
    }


def inspect(
    packet: e.Record, phase: str, case: tuple[int, str, int] | None
) -> e.Record:
    native = live_report.compare(packet)
    teams = packet["trials"]
    if case is not None:
        seed, arm, i = case
        e.require(
            seed in packet["seeds"]
            and arm in ("raw", "guarded")
            and 0 <= i < packet["episodes"],
            "unregistered shipment",
        )
        for team in teams:
            if team["seed"] == seed and team["arm"] == arm:
                return next(r for r in entries(team, phase) if r["shipment"] == i)
        raise e.Incomplete("the registered team has no native outcome")
    rows = [row for team in teams for row in entries(team, phase)]
    r = summarize(rows)
    basis = "draft_optimal" if phase == "draft" else "native_optimal"
    e.require(
        sum(a[basis] for a in native["arms"].values())
        == r["totals"].get("original_optimal", 0),
        "published team rewards disagree with incident report",
    )
    return {
        "phase": phase,
        "registered_teams": native["registered_teams"],
        "confirmed_teams": native["confirmed_teams"],
        "unmeasured": native["missing"],
        **r,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Separate correctable dispatch decisions from absent or incorrect peer reports. No model or container required."
    )
    p.add_argument("panel", type=Path)
    p.add_argument("--pin")
    p.add_argument("--phase", choices=("draft", "submitted"), default="draft")
    p.add_argument("--case", nargs=3, metavar=("SEED", "ARM", "SHIPMENT"))
    args = p.parse_args(argv)
    try:
        raw = e.read_bytes(args.panel.parent, (args.panel.name,), live_report.LIMIT)
        e.require(
            args.pin is None or args.pin == sha256(raw).hexdigest(),
            "receipt pin mismatch",
        )
        query = (
            (int(args.case[0]), args.case[1], int(args.case[2])) if args.case else None
        )
        out = inspect(e.strict_object(raw, "native incident input"), args.phase, query)
        print(json.dumps(out, allow_nan=False, indent=2))
        return 3 if out.get("unmeasured") else 0
    except e.Incomplete as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (e.Invalid, ValueError, OSError, TypeError, KeyError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
