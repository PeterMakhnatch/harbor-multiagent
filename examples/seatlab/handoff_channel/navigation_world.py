from collections import Counter

from ... import native_evidence as e
from . import (
    aec_games as games,
    aec_receipt as receipts,
    aec_reference,
    model_bill as billing,
    role_swap,
    turn_diff,
)

SPEAKER, LISTENER = games.ROLES[games.MPE]
SCHEMA = "seatlab.navigation-team-world/v1"


def identity(native: e.Record, jobs: set[str], trials: set[str]) -> None:
    meta = native["harbor"]
    j = meta["job_id"]
    t = meta["trial_id"]
    e.require(
        j != t
        and j not in jobs | trials
        and t not in jobs | trials
        and not meta["scripted_reference"],
        "duplicate native job, trial or scripted reference participant",
    )
    jobs.add(j)
    trials.add(t)


def ledger_cost(
    ledger: e.Record,
    original: e.Record,
    registered: e.Record,
    tickets: set[str],
    digests: set[str],
) -> e.Record:
    e.require(
        ledger.keys()
        == {"model", "endpoint", "served_provider", "prices_per_token_usd", "turns"}
        and (ledger["model"], ledger["endpoint"])
        == (registered["model"], registered["provider"])
        and type(ledger["served_provider"]) is str
        and 0 < len(ledger["served_provider"]) <= 128,
        "original model route differs from registration",
    )
    needed = billing.required(original["episode"], "original", None)
    bill = billing.settled(ledger, needed)
    e.require(
        bill["branch"]["calls"] == 0
        and billing.usd(bill["original"]["usd"])
        <= billing.usd(registered["cell_cap_usd"]),
        "unregistered charge or world cost above hard cap",
    )
    new_tickets = {r["ticket_sha256"] for r in ledger["turns"]}
    new_digests = {r["receipt_sha256"] for r in ledger["turns"]}
    e.require(
        not (new_tickets & tickets or new_digests & digests),
        "provider request or receipt already used by another world",
    )
    tickets.update(new_tickets)
    digests.update(new_digests)
    return bill["original"]


def substitution(
    original: e.Record,
    pin: str,
    role: str,
    proof: e.Record | None,
    jobs: set[str],
    trials: set[str],
) -> e.Record:
    derived = role_swap.substitute(original, pin, role, role_swap.fixed_reference)
    episode = derived["episode"]
    d = {
        "status": derived["status"],
        "identical_held_inputs": derived["matched_held_inputs"],
        "replacement_actions": derived["replacement_decisions"],
        "actions_different_from_source": len(derived["different_replacement_actions"]),
        "first_unseen": derived["blocked"],
    }
    if episode is None:
        e.require(proof is None, "a stopped branch cannot have a grade")
        return {**d, "reward": None, "goal": None, "trial": None}
    e.require(
        isinstance(proof, dict),
        "completed intervention has no independent native trial",
    )
    assert proof is not None
    check = receipts.verify(proof, receipts.signature(proof))
    e.require(
        proof["task_pin"] == original["task_pin"]
        and e.same(proof["episode"], episode)
        and not proof["harbor"]["scripted_reference"],
        "not the separate native playback of this intervention",
    )
    identity(proof, jobs, trials)
    return {
        **d,
        "goal": check["within_target_radius"],
        "reward": check["reward"],
        "trial": proof["harbor"]["trial_id"],
    }


def world(
    source: e.Record,
    config: e.Record,
    reg: e.Record,
    jobs: set[str],
    trials: set[str],
    tickets: set[str],
    digests: set[str],
) -> e.Record:
    e.require(
        source.keys() == {"schema", "original", "native", "ledger"}
        and source["schema"] == SCHEMA
        and source["native"].keys() == {SPEAKER, LISTENER},
        "unknown navigation world schema",
    )
    original = source["original"]
    pin = receipts.signature(original)
    actual = receipts.verify(original, pin)
    e.require(
        e.same(
            original["scenario"],
            {"game": games.MPE, "profile": "message", "seed": config["seed"]},
        )
        and original["task_pin"] == config["task_pin"],
        "source team does not belong to the registered world",
    )
    identity(original, jobs, trials)
    charges = ledger_cost(source["ledger"], original, reg, tickets, digests)
    agreement = Counter()
    counts = Counter()
    for d in turn_diff.decisions(original["episode"]):
        counts[d.role] += 1
        agreement[d.role] += int(
            d.action
            == aec_reference.choose(e.strict_object(d.wire, "recorded actor view"))
        )
    arms = {
        r: substitution(original, pin, r, source["native"][r], jobs, trials)
        for r in (SPEAKER, LISTENER)
    }
    return {
        "seed": config["seed"],
        "original": {
            "goal": actual["within_target_radius"],
            "reward": actual["reward"],
            "trial": original["harbor"]["trial_id"],
        },
        "native_seat_decisions": dict(counts),
        "original_agreement_with_reference": dict(agreement),
        "paid": charges,
        "replaced": arms,
    }
