import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from ... import native_evidence as e
from . import live, live_cost as billing, live_proof as proof

SCHEMA = "seatlab.native-dispatch-routing/v1"
ARMS = ("raw", "routed")
type Teams = dict[tuple[int, str], e.Record]
type Turn = tuple[int, str, str]


def design(seeds: list[int], episodes: int, condition: str) -> list[tuple[int, str]]:
    e.require(
        type(seeds) is list
        and 1 <= len(seeds) <= 256
        and len(set(seeds)) == len(seeds),
        "supply distinct enrolled seeds",
    )
    for seed in seeds:
        proof.settings(seed, episodes, condition)
    return [(s, a) for s in seeds for a in ARMS]


def panel(data: e.Record) -> tuple[Teams, Teams]:
    e.require(
        data.keys()
        == {
            "schema",
            "registration_sha256",
            "seeds",
            "episodes",
            "condition",
            "trials",
            "missing",
            "ledger",
        }
        and data["schema"] == SCHEMA
        and proof._hex(data["registration_sha256"]),
        "unknown routing archive",
    )
    slots = design(data["seeds"], data["episodes"], data["condition"])
    rows = data["trials"]
    e.require(type(rows) is list and len(rows) <= len(slots), "extra native teams")
    ids = set()
    hashes = set()
    actual = {}
    details = {}
    for row in rows:
        q = proof.replay(row)
        key = (row["seed"], row["arm"])
        e.require(
            key in slots
            and key not in actual
            and row["episodes"] == data["episodes"]
            and row["condition"] == data["condition"]
            and row["id"] not in ids
            and row["native_result_sha256"] not in hashes,
            "duplicate or unregistered native attempt",
        )
        actual[key] = row
        details[key] = q
        ids.add(row["id"])
        hashes.add(row["native_result_sha256"])
    e.require(
        e.same(
            data["missing"],
            [{"seed": s, "arm": a} for s, a in slots if (s, a) not in actual],
        ),
        "unmeasured teams do not match the registration",
    )
    return actual, details


def charges(
    data: e.Record, actual: Teams
) -> tuple[dict[Turn, e.Record], dict[Turn, Decimal | None]]:
    ledger = data["ledger"]
    e.require(
        isinstance(ledger, dict)
        and ledger.keys()
        == {
            "model",
            "endpoint",
            "served_provider",
            "instructions",
            "prices_per_token_usd",
            "turns",
        }
        and all(
            type(ledger[k]) is str and 0 < len(ledger[k]) <= 128
            for k in ("model", "endpoint", "served_provider")
        ),
        "invalid provider route",
    )
    rates = ledger["prices_per_token_usd"]
    e.require(
        type(rates) is dict and rates.keys() == {"input", "output", "cached_input"},
        "invalid token tariff",
    )
    prices = (
        billing.usd(rates["input"]),
        billing.usd(rates["cached_input"]),
        billing.usd(rates["output"]),
    )
    required = billing._turns(data, ledger["instructions"])
    skipped = {
        (s, a, "dispatch")
        for (s, a), r in actual.items()
        if r.get(proof.ROUTE_SOURCE) == "current_report_rule"
    }
    required = {k: v for k, v in required.items() if k not in skipped}
    seen = {}
    tickets = set()
    fees = {}
    registered = set(design(data["seeds"], data["episodes"], data["condition"]))
    rows = ledger["turns"]
    e.require(
        type(rows) is list and len(rows) <= 2 * len(registered),
        "too many provider calls",
    )
    for row in rows:
        e.require(
            isinstance(row, dict)
            and row.keys()
            == {
                "seed",
                "arm",
                "role",
                "prompt_sha256",
                "action_sha256",
                "receipt_sha256",
                "ticket_sha256",
                "input_tokens",
                "cached_input_tokens",
                "output_tokens",
                "usd",
                "status",
            },
            "unexpected billing fields",
        )
        k = (row["seed"], row["arm"], row["role"])
        e.require(
            type(row["seed"]) is int
            and k[:2] in registered
            and k[2] in live.ROLES
            and k not in seen
            and k not in skipped
            and proof._hex(row["prompt_sha256"]),
            "extra charge, repeated turn, or charged a skipped model",
        )
        cost = billing._cost(row, prices)
        e.require(
            row["status"] in ("accepted", "invalid", "unsettled")
            and (
                row["status"] == "accepted"
                and proof._hex(row["action_sha256"])
                or row["status"] != "accepted"
                and row["action_sha256"] is None
            ),
            "invalid completion status or action commitment",
        )
        if cost is not None:
            e.require(
                row["status"] != "unsettled"
                and all(proof._hex(row[p]) for p in ("ticket_sha256", "receipt_sha256"))
                and row["ticket_sha256"] not in tickets,
                "missing or duplicate provider receipt",
            )
            tickets.add(row["ticket_sha256"])
        else:
            e.require(
                row["status"] == "unsettled"
                and row["receipt_sha256"] is None
                and row["ticket_sha256"] is None,
                "unknown charge with settled receipt",
            )
        if k in required:
            e.require(
                row["status"] == "accepted"
                and required[k] == (row["prompt_sha256"], row["action_sha256"]),
                "charged turn does not match native actor observation and decision",
            )
        fees[k] = cost
        seen[k] = row
    e.require(
        required.keys() <= seen.keys(),
        "a completed model turn is missing its provider receipt",
    )
    return seen, fees


def report(data: e.Record) -> e.Record:
    actual, details = panel(data)
    turns, fees = charges(data, actual)
    arms: dict[str, e.Record] = {}
    pairs = []
    for arm in ARMS:
        values = [v for (s, a), v in details.items() if a == arm]
        issued = [k for k in turns if k[1] == arm]
        unknown = sum(fees[k] is None for k in issued)
        settled = sum(
            (cost for k in issued if (cost := fees[k]) is not None), Decimal(0)
        )
        arms[arm] = {
            "teams": len(values),
            "shipments": sum(r["episodes"] for r in values),
            "optimal": sum(r["native_optimal"] for r in values),
            "false_current_reports": sum(r["false_current_reports"] for r in values),
            "receiver_bypasses": sum(
                r.get(proof.ROUTE_SOURCE) == "current_report_rule"
                for (s, a), r in actual.items()
                if a == arm
            ),
            "paid_calls": len(issued),
            "input_tokens": sum(turns[k]["input_tokens"] or 0 for k in issued),
            "cached_tokens": sum(turns[k]["cached_input_tokens"] or 0 for k in issued),
            "output_tokens": sum(turns[k]["output_tokens"] or 0 for k in issued),
            "unknown_charges": unknown,
            "known_usd": format(settled, "f"),
            "total_usd": None if unknown else format(settled, "f"),
        }
    for s in data["seeds"]:
        if (s, "raw") in details and (s, "routed") in details:
            pairs.append(
                {"seed": s, **{a: details[s, a]["native_optimal"] for a in ARMS}}
            )
    a, b = arms["raw"], arms["routed"]
    gains = [p["routed"] - p["raw"] for p in pairs]
    complete = len(pairs) == len(data["seeds"]) and not any(
        r["unknown_charges"] for r in arms.values()
    )
    saving = Decimal(a["total_usd"]) - Decimal(b["total_usd"]) if complete else None
    passed = (
        complete
        and all(g >= 0 for g in gains)
        and saving is not None
        and saving > 0
        and b["paid_calls"] < a["paid_calls"]
    )
    return {
        "registered_seeds": len(data["seeds"]),
        "condition": data["condition"],
        "complete": complete,
        "model": data["ledger"]["model"],
        "provider": data["ledger"]["endpoint"],
        "arms": arms,
        "pairs": pairs,
        "wins": sum(g > 0 for g in gains),
        "losses": sum(g < 0 for g in gains),
        "ties": sum(g == 0 for g in gains),
        "missing": data["missing"],
        "saved_paid_calls": a["paid_calls"] - b["paid_calls"] if complete else None,
        "saved_usd": format(saving, "f") if saving is not None else None,
        "gate": "pass" if passed else ("not_established" if complete else "incomplete"),
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Replay the untouched stock world and account for every expected, skipped and paid model call. No credentials or network required."
    )
    p.add_argument("archive", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument("--require-gate", action="store_true")
    a = p.parse_args()
    try:
        raw = e.read_bytes(a.archive.parent, (a.archive.name,), billing.MAX)
        data = e.strict_object(raw, "warehouse routing archive")
        e.require(proof.seal(data) == a.pin, "wrong routing archive")
        out = report(data)
        print(json.dumps(out, indent=2))
        return (
            3 if not out["complete"] else int(a.require_gate and out["gate"] != "pass")
        )
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
