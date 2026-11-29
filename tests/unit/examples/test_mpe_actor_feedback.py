import json
import struct
from fractions import Fraction

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    mpe_feedback as p,
    mpe_feedback_report as report,
)


def _layout():
    src = json.loads(report.FIXTURE.read_bytes())
    src["seeds"] = src["seeds"][:1]
    src["episodes"] = [r for r in src["episodes"] if r["seed"] == src["seeds"][0]]
    return src


def test_dropping_both_inputs_makes_different_goals_indistinguishable():
    src = _layout()
    data = report.traces(src)
    seed = src["seeds"][0]
    states = []
    targets = []
    for goal in range(3):
        trace = data[seed, goal, "reward"]
        obs, r = trace.observations[1], trace.rewards[1]
        states.append(p.seat_frame(obs, r, "neither", first_turn=False))
        targets.append(p.target(p.seat_frame(obs, r, "reward", first_turn=False)))
    assert (
        states[0] == states[1] == states[2]
        and states[0].previous_reward is None
        and states[0].symbol is None
    )
    assert targets == [0, 1, 2]
    assert (
        report.summarize(data, src["seeds"])["registered_gate"]
        == "not_the_registered_layouts"
    )


def test_blind_bound_holds_even_if_an_uninformed_listener_can_teleport():
    raw = struct.pack("<11f", 0, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0)
    bound = p.blind_distance_bound(raw)
    centroid = Fraction(1, 3)
    minimum = Fraction(4, 9)
    for x, y in ((centroid, centroid), (0, 0), (1, 0), (0, 1), (2, -3)):
        loss = sum((x - a) ** 2 + (y - b) ** 2 for a, b in ((0, 0), (1, 0), (0, 1))) / 3
        assert float(loss) >= bound
    assert 0 <= float(minimum) - bound < 1e-6


@pytest.mark.parametrize(
    "damage",
    ["absent", "wrong_goal", "future_reward", "wrong_action", "undelivered_message"],
)
def test_an_incomplete_or_shifted_trace_cannot_certify_the_controller(damage):
    src = _layout()
    row = src["episodes"][0]
    if damage == "absent":
        src["episodes"].pop()
    elif damage == "wrong_goal":
        row["speaker"] = src["episodes"][-1]["speaker"]
    elif damage == "wrong_action":
        row["moves"] = "4" + row["moves"][1:]
    elif damage == "undelivered_message":
        body = bytearray.fromhex(row["listener_f32le"])
        i = p.VIEW.size + 32
        body[i : i + 12] = bytes(12)
        row["listener_f32le"] = body.hex()
    else:
        body = bytearray.fromhex(row["reward_f64le"])
        body[8:16] = body[-8:]
        row["reward_f64le"] = body.hex()
    with pytest.raises(e.Invalid):
        report.traces(src)
