import argparse
import json
import re
import sys
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from .. import capsule
from . import live, live_proof as proof, live_report

SCHEMA = "seatlab.dispatch-turn-charges/v1"
MAX = 16 << 20
MONEY = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,12})?")


def usd(value: object) -> Decimal:
    e.require(
        isinstance(value, str) and MONEY.fullmatch(value) is not None,
        "expected nonnegative decimal USD",
    )
    return Decimal(str(value))


def _turns(
    panel: e.Record, rules: e.Record
) -> dict[tuple[int, str, str], tuple[str, str]]:
    e.require(
        rules.keys() == set(live.ROLES)
        and all(isinstance(s, str) and 0 < len(s) <= 8192 for s in rules.values()),
        "missing original role instructions",
    )
    pairs = {}
    for row in panel["trials"]:
        scenario = proof.settings(row["seed"], row["episodes"], row["condition"])
        world = proof._world(scenario, row["inventory"])
        for role, field in (("inventory", "inventory"), ("dispatch", "draft")):
            raw = (
                rules[role].encode("utf-8")
                + b"\n"
                + capsule.encode_view(world.view(role))
            )
            pairs[row["seed"], row["arm"], role] = (
                sha256(raw).hexdigest(),
                proof.seal(row[field]),
            )
    return pairs


def _cost(v: e.Record, rates: tuple[Decimal, Decimal, Decimal]) -> Decimal | None:
    fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    if v["usd"] is None:
        e.require(
            v["status"] == "unsettled" and all(v[k] is None for k in fields),
            "unsettled charge must stay unknown",
        )
        return None
    e.require(
        all(type(v[k]) is int and 0 <= v[k] <= 2**25 for k in fields),
        "invalid text token count",
    )
    n, c, o = (v[k] for k in fields)
    e.require(c <= n, "cached tokens exceed prompt tokens")
    money = usd(v["usd"])
    e.require(
        (n - c) * rates[0] + c * rates[1] + o * rates[2] == money,
        "token prices do not reconcile with the charge",
    )
    return money


def report(panel: e.Record, ledger: e.Record) -> e.Record:
    result = live_report.compare(panel)
    e.require(
        ledger.keys()
        == {
            "schema",
            "panel_sha256",
            "model",
            "endpoint",
            "served_provider",
            "prices_per_token_usd",
            "instructions",
            "turns",
        }
        and ledger["schema"] == SCHEMA
        and ledger["panel_sha256"] == proof.seal(panel),
        "ledger does not bind this native panel",
    )
    for key in ("model", "endpoint", "served_provider"):
        e.require(
            isinstance(ledger[key], str) and 0 < len(ledger[key]) <= 128,
            "missing model route",
        )
    prices = ledger["prices_per_token_usd"]
    e.require(
        isinstance(prices, dict)
        and prices.keys() == {"input", "cached_input", "output"},
        "expected text-only tariff",
    )
    rates = tuple(usd(prices[k]) for k in ("input", "cached_input", "output"))
    turns = _turns(panel, ledger["instructions"])
    expected = {
        (s, a, r) for s in panel["seeds"] for a in live.ARMS for r in live.ROLES
    }
    rows = ledger["turns"]
    e.require(
        isinstance(rows, list) and len(rows) <= len(expected),
        "more calls than first turns",
    )
    charged, unknown, linked = Decimal(0), 0, 0
    seen, tickets = set(), set()
    by_role = {
        r: {
            "calls": 0,
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "known_usd": Decimal(0),
        }
        for r in live.ROLES
    }
    for v in rows:
        e.require(
            isinstance(v, dict)
            and v.keys()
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
            "unknown or missing billing fields",
        )
        key = v["seed"], v["arm"], v["role"]
        e.require(
            type(key[0]) is int and key in expected and key not in seen,
            "extra or repeated paid seat",
        )
        seen.add(key)
        e.require(
            proof._hex(v["prompt_sha256"])
            and v["status"] in ("accepted", "invalid", "unsettled"),
            "invalid turn status or prompt commitment",
        )
        e.require(
            (v["status"] == "accepted" and proof._hex(v["action_sha256"]))
            or (v["status"] != "accepted" and v["action_sha256"] is None),
            "invalid action commitment",
        )
        price = _cost(v, (rates[0], rates[1], rates[2]))
        role_total = by_role[v["role"]]
        role_total["calls"] += 1
        if price is None:
            unknown += 1
        else:
            e.require(
                v["status"] != "unsettled"
                and proof._hex(v["receipt_sha256"])
                and proof._hex(v["ticket_sha256"])
                and v["ticket_sha256"] not in tickets,
                "missing or repeated provider receipt",
            )
            tickets.add(v["ticket_sha256"])
            charged += price
            role_total["known_usd"] += price
            for col in ("input_tokens", "cached_input_tokens", "output_tokens"):
                role_total[col] += v[col]
        if key in turns:
            e.require(
                v["status"] == "accepted"
                and turns[key] == (v["prompt_sha256"], v["action_sha256"]),
                "provider prompt or first decision differs from the native seat",
            )
            linked += 1
    e.require(turns.keys() <= seen, "a completed native seat has no provider receipt")
    return {
        "model": ledger["model"],
        "endpoint": ledger["endpoint"],
        "registered_turns": len(expected),
        "issued_turns": len(seen),
        "native_teams": result["confirmed_teams"],
        "turns_bound_to_native_actions": linked,
        "issued_without_complete_native_team": len(seen) - linked,
        "unissued": len(expected) - len(seen),
        "unknown_charges": unknown,
        "known_usd": format(charged, "f"),
        "total_usd": None if unknown else format(charged, "f"),
        "roles": {
            role: {**values, "known_usd": format(values["known_usd"], "f")}
            for role, values in by_role.items()
        },
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Bind token-priced model receipts to the actual first actions of a native Dispatch panel. No network or credentials."
    )
    p.add_argument("panel", type=Path)
    p.add_argument("ledger", type=Path)
    p.add_argument("--ledger-pin")
    args = p.parse_args()
    try:

        def load(path: Path, pin: str | None = None) -> e.Record:
            raw = e.read_bytes(path.parent, (path.name,), MAX)
            e.require(
                pin is None or sha256(raw).hexdigest() == pin, "wrong receipt file"
            )
            return e.strict_object(raw, "public evidence")

        result = report(load(args.panel), load(args.ledger, args.ledger_pin))
        print(json.dumps(result, indent=2, allow_nan=False))
        return 3 if result["unknown_charges"] else 0
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        e.Invalid,
        e.Incomplete,
    ) as err:
        print(f"dispatch billing: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
