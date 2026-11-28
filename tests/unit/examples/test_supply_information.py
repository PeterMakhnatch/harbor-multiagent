from itertools import product

import pytest

from examples.seatlab.supply_partners.information import certify
from examples.seatlab.supply_partners.tasklib import supply


def _observation(request):
    layout, lane, tick = request
    early = [0, 0, 0]
    end = [0, 0, 0]
    if lane != -1:
        material_index = supply.ITEMS.index(supply.LAYOUTS[layout][lane])
        end[material_index] = 5
        boundary = 100 + lane
        if tick <= boundary and tick != 17:
            early[material_index] = 1
    return {
        "deadline_tick": 180,
        "end_tick": 360,
        "at_deadline": early,
        "at_end": end,
    }


def _batch(requests):
    return [_observation(request) for request in requests]


def test_audit_enumerates_legal_actions_and_uses_measured_boundary():
    calls = []

    def batch(requests):
        calls.append(requests)
        return _batch(requests)

    result = certify(run_batch=batch)
    expected = {(layout, -1, 0) for layout in range(6)} | set(
        product(range(6), range(3), range(181))
    )
    actual = [request for batch in calls for request in batch]
    assert len(calls) <= 8
    assert len(actual) == len(set(actual)) == len(expected) == 3264
    assert set(actual) == expected
    assert result["passed"] is True
    assert result["registered_cases"] == 54
    assert result["blind_max"] == 18
    assert result["truthful_max"] == 54
    assert result["blind_fraction"] == 1 / 3
    assert result["truthful_fraction"] == 1.0
    witness = result["indistinguishable_route_witness"]
    assert len(witness["alternatives"]) == 3
    for alternate in witness["alternatives"]:
        assert supply.Round(alternate["case"]).view("routes") == witness["route_view"]
        assert alternate["winning_lanes"] == [
            witness["route_view"]["lanes"].index(alternate["latest"])
        ]
    assert len(result["deadline_evidence"]) == 18
    for lane in result["deadline_evidence"]:
        boundary = 100 + lane["lane"]
        assert lane["on_time_intervals"] == [[0, 16], [18, boundary]]
        assert lane["late_arrival_intervals"] == [[17, 17], [boundary + 1, 180]]
        assert lane["last_on_time_tick"] == boundary
        assert lane["next_tick"] == boundary + 1
        assert lane["next_tick_arrived_late"]
        assert sum(lane["next_tick_stock"]["at_deadline"]) == 0
        assert sum(lane["next_tick_stock"]["at_end"]) == 5


def test_audit_uses_actual_payoffs_when_one_lane_never_delivers_on_time():
    def batch(requests):
        observations = _batch(requests)
        for (layout, lane, _), observation in zip(requests, observations, strict=True):
            if layout == 0 and lane == 0:
                observation["at_deadline"] = [0, 0, 0]
        return observations

    result = certify(run_batch=batch)
    assert result["passed"] is False
    assert result["physical_valid"] is False
    assert result["blind_max"] == 18
    assert result["truthful_max"] == 51
    assert result["deadline_evidence"][0]["last_on_time_tick"] is None
    assert result["deadline_evidence"][0]["late_arrival_intervals"] == [[0, 180]]


def test_audit_detects_even_partial_revision_leak(monkeypatch):
    original = supply.Round

    class LeakingRound(original):
        def view(self, role):
            result = super().view(role)
            if role == "routes":
                orders = super().view("orders")
                result["revised"] = orders["initial"] != orders["latest"]
            return result

    monkeypatch.setattr(supply, "Round", LeakingRound)
    result = certify(run_batch=_batch)
    assert result["passed"] is False
    assert result["roles_valid"] is False
    assert result["blind_groups"] == 36
    assert result["blind_max"] == 36


def test_audit_rejects_incomplete_or_contradictory_native_observations():
    with pytest.raises(ValueError, match="exactly one observation"):
        certify(run_batch=lambda requests: [])

    def batch(requests):
        observations = _batch(requests)
        observations[1]["at_end"] = [0, 0, 0]
        return observations

    with pytest.raises(supply.NativeObservationError, match="decreased"):
        certify(run_batch=batch)


def test_audit_distinguishes_late_miss_from_no_delivery():
    def batch(requests):
        observations = _batch(requests)
        for (_, lane, tick), observation in zip(requests, observations, strict=True):
            if lane == 0 and tick == 101:
                observation["at_end"] = [0, 0, 0]
        return observations

    result = certify(run_batch=batch)
    assert result["passed"] is False
    assert result["truthful_max"] == 54
    assert result["deadline_evidence"][0]["next_tick_arrived_late"] is False
    assert result["deadline_evidence"][0]["no_delivery_intervals"] == [[101, 101]]
