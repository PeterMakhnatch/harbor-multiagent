from collections import Counter
from collections.abc import Mapping

from ... import native_evidence as e
from . import (
    aec_games as games,
    model_bill as billing,
    turn_diff,
    waypoint_policy as policy,
)


def requests(
    episode: e.Record, answers: Mapping[tuple[str, int], int]
) -> tuple[dict[billing.Request, e.Record], e.Record]:
    required: dict[billing.Request, e.Record] = {}
    seen: dict[tuple[str, str], int] = {}
    counter: Counter[str] = Counter()
    used: Counter[str] = Counter()
    for decision in turn_diff.decisions(episode):
        d = decision
        private = e.strict_object(d.wire, "recorded native actor input")

        def lookup(prompt: str) -> int:
            key = (d.role, prompt)
            if key in seen:
                used["cached"] += 1
                return seen[key]
            n = counter[d.role]
            identity = (d.role, n)
            e.require(
                identity in answers,
                "no provider answer for a new private waypoint input",
            )
            chosen = policy.index(answers[identity])
            required["original", d.role, n] = {
                "action": chosen,
                "input_sha256": games.digest(d.wire),
                "prompt_sha256": games.digest(prompt.encode()),
                "game_turn": d.global_turn,
                "seat_turn": d.local_turn,
            }
            seen[key] = chosen
            counter[d.role] += 1
            used["new"] += 1
            return chosen

        if policy.query(private) is None:
            used["no_signal"] += 1
        e.require(
            policy.move(private, lookup) == d.action,
            "waypoint decision and local motion do not reproduce native action",
        )
    e.require(
        len(required) == len(answers)
        and sum(used.values()) == sum(episode["actions_by_seat"].values()),
        "extra model answers or missing native actions",
    )
    return required, dict(used)


def verify(
    ledger: e.Record,
    proof: e.Record,
    reg: e.Record,
    tickets: set[str],
    hashes: set[str],
) -> tuple[e.Record, e.Record]:
    e.require(
        ledger.keys()
        == {"model", "endpoint", "served_provider", "prices_per_token_usd", "turns"}
        and (ledger["model"], ledger["endpoint"]) == (reg["model"], reg["provider"])
        and isinstance(ledger["served_provider"], str)
        and 0 < len(ledger["served_provider"]) <= 128,
        "different model route or unrecognized charge format",
    )
    rows = ledger["turns"]
    e.require(
        isinstance(rows, list) and 0 < len(rows) <= 6,
        "too many distinct waypoint calls for this game",
    )
    answers = {(r["role"], r["ordinal"]): r["action"] for r in rows}
    expected, uses = requests(proof["episode"], answers)
    paid = billing.settled(ledger, expected)["original"]
    ts = {r["ticket_sha256"] for r in rows}
    hs = {r["receipt_sha256"] for r in rows}
    e.require(
        not (ts & tickets or hs & hashes)
        and billing.usd(paid["usd"]) <= billing.usd(reg["cell_cap_usd"]),
        "duplicate provider receipt or charge above hard cap",
    )
    tickets.update(ts)
    hashes.update(hs)
    return paid, uses
