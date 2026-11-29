import json
from copy import deepcopy

import pytest

from examples.seatlab.supply_partners import (
    handoff_grade,
    handoff_physics,
    handoff_reference,
    handoff_tape,
)
from examples.seatlab.supply_partners.tasklib import supply

SAMPLES = handoff_physics.TABLE.parent


def _read(name: str) -> dict:
    return json.loads((SAMPLES / name).read_bytes())


def _table() -> handoff_physics.StockTable:
    return handoff_physics.StockTable(
        _read("conveyor-stock.json"), handoff_physics.TABLE_PIN
    )


def test_stock_lookup_matches_prior_harbor_trials():
    table = _table()
    for filename in ("different.outcomes.json", "same.outcomes.json"):
        for row in _read(filename)["rows"]:
            receipt = row["receipt"]
            action = receipt["request"]
            (stock,) = table.batch([tuple(action)])
            assert stock == receipt["engine"]
            assert (
                supply.score_request(receipt["case"], action, stock)
                == receipt["reward"]
            )


def test_peer_message_is_the_only_source_of_the_changed_order():
    plan = handoff_tape.plan([0, 6, 12], 1)
    rows = handoff_tape.verify_tape(handoff_tape.freeze(plan, []))
    tape = handoff_tape.freeze(
        plan, [{"id": r["id"], "message": "Dispatch now."} for r in rows]
    )
    prompts = handoff_tape.receiver_requests(tape)
    assert len({r["prompt"] for r in prompts}) == 1
    actions = [{"id": r["id"], "lane": 0, "release_tick": 0} for r in prompts]
    packet = handoff_grade.grade(tape, actions, actions, run_batch=_table().batch)
    report = handoff_grade.replay(tape, packet)
    assert report["unique_game_actions"] == 1
    assert [r["baseline"]["reward"] for r in report["rows"]] == [1, 1, 0, 0, 0, 0]


def test_reference_reuse_does_not_rerun_the_world_or_hide_an_unpaired_loss():
    tape = _read("handoff-control.tape.json")
    reference = _read("handoff-control.grade.json")
    candidate = deepcopy(reference["candidate"])
    missing_id = candidate.pop()["id"]

    def unexpected(_):
        pytest.fail("a recorded action ran again")

    packet, info = handoff_reference.compare(
        tape, reference, candidate, reference_arm="baseline", run_batch=unexpected
    )
    report = handoff_grade.replay(tape, packet)
    assert info["native_actions_run"] == 0 and info["baseline_answers_reused"] == 36
    assert report["verdict"] == "regression" and report["losses"] == 24
    assert report["missing_candidate"] == 1 and report["paired"] == 35
    witness = handoff_reference.witness(tape, packet, turn_id=missing_id)
    assert witness["scorer_only"]["candidate"] is None
    assert "latest" not in witness["model_visible"]["receiver_view"]


def test_changed_tape_and_reflected_measurements_are_not_reusable():
    tape = _read("handoff-control.tape.json")
    reference = _read("handoff-control.grade.json")
    reference["rows"][0] = reference["rows"][1]
    with pytest.raises(ValueError):
        handoff_grade.replay(tape, reference)
    tape["rows"][0]["message"] = "Changed."
    with pytest.raises(ValueError):
        handoff_tape.receiver_requests(tape)


def test_deadline_guard_never_corrects_the_material_or_loses_a_delivery():
    from itertools import product

    from examples.seatlab.supply_partners.handoff_deadline import Deadlines

    table = _table()
    guard = Deadlines(table)
    moves = [
        (layout, lane, tick)
        for layout, lane, tick in handoff_physics.coordinates()
        if lane >= 0
    ]
    stocks = dict(zip(moves, table.batch(moves), strict=True))
    unchanged = improved = wrong = 0
    for case, (lane, tick) in product(
        range(supply.CASE_COUNT), product(range(3), range(181))
    ):
        layout = case % len(supply.LAYOUTS)
        lanes = list(supply.LAYOUTS[layout])
        raw = [layout, lane, tick]
        decision = guard.project(lanes, lane, tick)
        assert decision["lane"] == lane
        adjusted = [layout, decision["lane"], decision["release_tick"]]
        before = supply.score_request(case, raw, stocks[tuple(raw)])
        after = supply.score_request(case, adjusted, stocks[tuple(adjusted)])
        correct_lane = lanes[lane] == supply.Round(case).view("orders")["latest"]
        assert before <= after and after == int(correct_lane)
        unchanged += before
        improved += after - before
        wrong += not correct_lane
    assert (unchanged, improved, wrong) == (5184, 4590, 19548)
