from copy import deepcopy

from . import handoff_grade
from .tasklib import supply


def compare(
    tape: dict,
    reference_packet: dict,
    candidate_answers: list[dict],
    *,
    reference_arm: str,
    run_batch: handoff_grade.Batch,
) -> tuple[dict, dict]:
    if reference_arm not in ("baseline", "candidate"):
        raise ValueError("reference_arm must be baseline or candidate")
    handoff_grade.replay(tape, reference_packet)
    baseline = deepcopy(reference_packet[reference_arm])
    cache = {
        tuple(row["request"]): deepcopy(row["engine"])
        for row in reference_packet["rows"]
    }
    stats = {
        "reference_arm": reference_arm,
        "baseline_answers_reused": len(baseline),
        "native_actions_reused": 0,
        "native_actions_run": 0,
    }

    def cached_batch(actions: list[handoff_grade.Request]) -> list[dict]:
        missing = [action for action in actions if action not in cache]
        fresh = run_batch(missing) if missing else []
        if type(fresh) is not list or len(fresh) != len(missing):
            raise ValueError("invalid fresh native observation coverage")
        stats["native_actions_run"] = len(missing)
        stats["native_actions_reused"] = len(actions) - len(missing)
        cache.update(zip(missing, fresh, strict=True))
        return [cache[action] for action in actions]

    packet = handoff_grade.grade(
        tape, baseline, candidate_answers, run_batch=cached_batch
    )
    return packet, stats


def witness(tape: dict, packet: dict, *, turn_id: str | None = None) -> dict:
    report = handoff_grade.replay(tape, packet)
    if turn_id is None:
        selected = next(
            (row for row in report["rows"] if row["comparison"] == "losses"), None
        )
        if selected is None:
            return {
                "status": "no_measured_loss",
                "turn_id": None,
                "paired": report["paired"],
                "total": report["total"],
                "unknowns": ["unpaired comparisons"]
                if report["paired"] != report["total"]
                else [],
            }
    else:
        selected = next((row for row in report["rows"] if row["id"] == turn_id), None)
        if selected is None:
            raise ValueError("unknown handoff turn ID")

    turn = next(row for row in tape["rows"] if row["id"] == selected["id"])
    round_ = supply.Round(turn["case"])
    unknowns = []
    receiver_view = None
    if turn["message"] is None:
        unknowns.append("sender message and receiver view")
    else:
        round_.send(turn["message"])
        receiver_view = round_.view("routes")
    for arm in ("baseline", "candidate"):
        if selected[arm] is None:
            unknowns.append(f"{arm} action and measured inventory")
    return {
        "status": "measured_loss"
        if selected["comparison"] == "losses"
        else selected["comparison"],
        "turn_id": turn["id"],
        "model_visible": {"receiver_view": receiver_view},
        "scorer_only": {
            "case": turn["case"],
            "wave": turn["wave"],
            "sender": turn["sender"],
            "material_requested": round_.view("orders")["latest"],
            "baseline": selected["baseline"],
            "candidate": selected["candidate"],
            "comparison": selected["comparison"],
        },
        "unknowns": unknowns,
    }
