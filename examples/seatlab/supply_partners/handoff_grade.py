from collections.abc import Callable

from . import handoff_tape
from .tasklib import supply

SCHEMA = "seatlab.supply-handoff-grade/v1"
MAX_TURNS = supply.CASE_COUNT * 4 * len(handoff_tape.SENDERS)
MAX_ACTIONS = MAX_TURNS * 2
Request = tuple[int, int, int]
Batch = Callable[[list[Request]], list[dict]]


def _turns(tape: dict) -> dict[str, dict]:
    rows = handoff_tape.verify_tape(tape)
    if len(rows) > MAX_TURNS or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("invalid handoff tape coverage")
    return {row["id"]: row for row in rows}


def _answers(rows: list[dict], turns: dict[str, dict]) -> dict[str, supply.Round]:
    if type(rows) is not list or len(rows) > min(MAX_TURNS, len(turns)):
        raise ValueError("invalid handoff answer list")
    result = {}
    for row in rows:
        if type(row) is not dict or row.keys() != {"id", "lane", "release_tick"}:
            raise ValueError("invalid handoff answer fields")
        turn_id = row["id"]
        if type(turn_id) is not str or turn_id not in turns or turn_id in result:
            raise ValueError("unknown or duplicate handoff answer ID")
        turn = turns[turn_id]
        if turn["message"] is None:
            raise ValueError("handoff answer for unavailable sender")
        round_ = supply.Round(turn["case"])
        round_.send(turn["message"])
        round_.route(row["lane"], row["release_tick"])
        result[turn_id] = round_
    return result


def _requests(*arms: dict[str, supply.Round]) -> dict[Request, supply.Round]:
    return {round_.request(): round_ for arm in arms for round_ in arm.values()}


def _inventories(rows: list[dict], requests: dict[Request, supply.Round]) -> dict:
    if type(rows) is not list or len(rows) != len(requests) or len(rows) > MAX_ACTIONS:
        raise ValueError("invalid native observation coverage")
    result = {}
    for row in rows:
        if type(row) is not dict or row.keys() != {"request", "engine"}:
            raise ValueError("invalid native observation fields")
        action = row["request"]
        if (
            type(action) is not list
            or len(action) != 3
            or any(type(n) is not int for n in action)
        ):
            raise ValueError("invalid native observation request")
        request = tuple(action)
        if request not in requests or request in result:
            raise ValueError("unknown or duplicate native observation request")
        requests[request].outcome(row["engine"])
        result[request] = row["engine"]
    return result


def grade(
    tape: dict, baseline: list[dict], candidate: list[dict], *, run_batch: Batch
) -> dict:
    turns = _turns(tape)
    requests = _requests(_answers(baseline, turns), _answers(candidate, turns))
    actions = sorted(requests)
    observations = run_batch(actions) if actions else []
    if type(observations) is not list or len(observations) != len(actions):
        raise ValueError("native batch did not return one observation per request")
    rows = [
        {"request": list(action), "engine": engine}
        for action, engine in zip(actions, observations, strict=True)
    ]
    _inventories(rows, requests)
    return {
        "schema": SCHEMA,
        "tape_sha256": handoff_tape.pin(tape),
        "baseline": [dict(row) for row in baseline],
        "candidate": [dict(row) for row in candidate],
        "rows": rows,
    }


def _score(round_: supply.Round | None, inventories: dict) -> dict | None:
    if round_ is None:
        return None
    _, lane, tick = round_.request()
    outcome = round_.outcome(inventories[round_.request()])
    return {
        "reward": outcome["reward"],
        "reason": outcome["reason"],
        "lane": lane,
        "material": round_.view("routes")["lanes"][lane],
        "release_tick": tick,
        "at_deadline": dict(zip(supply.ITEMS, outcome["at_deadline"], strict=True)),
        "at_end": dict(zip(supply.ITEMS, outcome["at_end"], strict=True)),
    }


def _compare(
    report: dict, turn: dict, baseline: dict | None, candidate: dict | None
) -> str:
    if turn["message"] is None:
        report["missing_sender"] += 1
        return "missing_sender"
    if baseline is None:
        report["missing_baseline"] += 1
    if candidate is None:
        report["missing_candidate"] += 1
    if baseline is None or candidate is None:
        if baseline is None and candidate is None:
            return "missing_both"
        return "missing_baseline" if baseline is None else "missing_candidate"
    before, after = baseline["reward"], candidate["reward"]
    report["paired"] += 1
    report["baseline_wins"] += before
    report["candidate_wins"] += after
    key = {
        (0, 0): "both_failed",
        (0, 1): "gains",
        (1, 0): "losses",
        (1, 1): "both_won",
    }[before, after]
    report[key] += 1
    return key


def replay(tape: dict, packet: dict) -> dict:
    turns = _turns(tape)
    if (
        type(packet) is not dict
        or packet.keys() != {"schema", "tape_sha256", "baseline", "candidate", "rows"}
        or type(packet["schema"]) is not str
        or packet["schema"] != SCHEMA
        or type(packet["tape_sha256"]) is not str
        or packet["tape_sha256"] != handoff_tape.pin(tape)
    ):
        raise ValueError("invalid handoff grade packet or tape pin")
    baseline = _answers(packet["baseline"], turns)
    candidate = _answers(packet["candidate"], turns)
    requests = _requests(baseline, candidate)
    inventories = _inventories(packet["rows"], requests)
    report = {
        "total": len(turns),
        "paired": 0,
        "baseline_wins": 0,
        "candidate_wins": 0,
        "gains": 0,
        "losses": 0,
        "both_failed": 0,
        "both_won": 0,
        "missing_baseline": 0,
        "missing_candidate": 0,
        "missing_sender": 0,
        "unique_game_actions": len(requests),
        "rows": [],
    }
    for turn_id, turn in turns.items():
        before = _score(baseline.get(turn_id), inventories)
        after = _score(candidate.get(turn_id), inventories)
        report["rows"].append(
            {
                "id": turn_id,
                "case": turn["case"],
                "wave": turn["wave"],
                "sender": turn["sender"],
                "baseline": before,
                "candidate": after,
                "comparison": _compare(report, turn, before, after),
            }
        )
    report["verdict"] = (
        "regression"
        if report["losses"]
        else "incomplete"
        if report["paired"] != report["total"]
        else "no_regression"
    )
    return report
