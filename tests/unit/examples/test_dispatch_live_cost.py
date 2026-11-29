import json
from hashlib import sha256
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab import capsule
from examples.seatlab.dispatch_guard import live_cost as cost, live_proof as proof


FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "examples/seatlab/results/dispatch-commit-control.json"
)


def sample() -> tuple[e.Record, e.Record]:
    panel = json.loads(FIXTURE.read_bytes())
    rules = {r: "simulated instructions for " + r for r in ("dispatch", "inventory")}
    ledger = {
        "schema": cost.SCHEMA,
        "panel_sha256": proof.seal(panel),
        "model": "simulated",
        "endpoint": "offline",
        "served_provider": "reference",
        "instructions": rules,
        "prices_per_token_usd": {
            "input": "0.000002",
            "cached_input": "0.000001",
            "output": "0.000003",
        },
        "turns": [],
    }
    for row in panel["trials"]:
        world = proof._world(
            proof.settings(row["seed"], 8, "reordered"), row["inventory"]
        )
        for role, field in (("inventory", "inventory"), ("dispatch", "draft")):
            text = (
                rules[role]
                + "\n"
                + capsule.encode_view(world.view(role)).decode("ascii")
            )
            uid = sha256((row["id"] + role).encode()).hexdigest()
            ledger["turns"].append(
                {
                    "seed": row["seed"],
                    "arm": row["arm"],
                    "role": role,
                    "prompt_sha256": sha256(text.encode()).hexdigest(),
                    "action_sha256": proof.seal(row[field]),
                    "receipt_sha256": sha256(uid.encode()).hexdigest(),
                    "ticket_sha256": uid,
                    "input_tokens": 17,
                    "cached_input_tokens": 9,
                    "output_tokens": 4,
                    "usd": "0.000037",
                    "status": "accepted",
                }
            )
    return panel, ledger


def test_cache_price_and_each_first_action_are_bound():
    panel, ledger = sample()
    r = cost.report(panel, ledger)
    assert (r["issued_turns"], r["turns_bound_to_native_actions"], r["total_usd"]) == (
        4,
        4,
        "0.000148",
    )
    assert r["roles"]["inventory"]["known_usd"] == "0.000074"
    arm = next(r for r in panel["trials"] if r["arm"] == "guarded")
    receipt = next(
        t for t in ledger["turns"] if t["arm"] == "guarded" and t["role"] == "dispatch"
    )
    receipt["action_sha256"] = proof.seal(arm["submitted"])
    with pytest.raises(e.Invalid, match="first decision"):
        cost.report(panel, ledger)


@pytest.mark.parametrize("fault", ["ticket", "tariff", "prompt", "missing"])
def test_a_charge_cannot_cover_another_seat(fault):
    panel, ledger = sample()
    first, other = ledger["turns"][:2]
    if fault == "ticket":
        first["ticket_sha256"] = other["ticket_sha256"]
    elif fault == "tariff":
        first["cached_input_tokens"] = 0
    elif fault == "prompt":
        first["prompt_sha256"] = other["prompt_sha256"]
    else:
        ledger["turns"].pop()
    with pytest.raises(e.Invalid):
        cost.report(panel, ledger)


def test_paid_unfinished_team_and_unknown_charge_are_not_free():
    panel, ledger = sample()
    panel["trials"] = [row for row in panel["trials"] if row["arm"] == "raw"]
    panel["unmeasured"] = [
        {"seed": 910099, "arm": "guarded", "reason": "no_native_reward"}
    ]
    ledger["panel_sha256"] = proof.seal(panel)
    charge = next(
        t for t in ledger["turns"] if t["arm"] == "guarded" and t["role"] == "dispatch"
    )
    charge.update(
        status="unsettled",
        usd=None,
        input_tokens=None,
        output_tokens=None,
        cached_input_tokens=None,
        ticket_sha256=None,
        receipt_sha256=None,
        action_sha256=None,
    )
    r = cost.report(panel, ledger)
    assert (
        r["turns_bound_to_native_actions"],
        r["issued_without_complete_native_team"],
        r["unknown_charges"],
        r["known_usd"],
        r["total_usd"],
    ) == (2, 2, 1, "0.000111", None)
