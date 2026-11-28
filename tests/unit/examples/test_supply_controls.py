import pytest

from examples.native_evidence import Record
from examples.seatlab.supply_partners import controls
from examples.seatlab.supply_partners.tasklib import supply


def _empty_stock() -> Record:
    return {
        "deadline_tick": 180,
        "end_tick": 360,
        "at_deadline": [0, 0, 0],
        "at_end": [0, 0, 0],
    }


def test_scripted_handoff_uses_only_role_views():
    for layout in range(6):
        round_ = supply.Round(6 + layout)
        order = round_.view("orders")
        before = round_.view("routes")
        assert order["latest"] == "lead"
        assert "lanes" not in order
        assert "latest" not in before
        assert before["message"] is None
        with pytest.raises(ValueError):
            controls._select(before, 0)
        message = controls._dispatch(order, 1)
        round_.send(message)
        after = round_.view("routes")
        assert after == {**before, "message": message}
        assert after["lanes"][controls._select(after, 1)] == "lead"
        assert after["lanes"][controls._select(after, 0)] == "graphite"


def test_role_information_detects_revision_leak(monkeypatch):
    original = supply.Round

    class LeakingRound(original):
        def view(self, role):
            view = super().view(role)
            if role == "routes":
                view["revised"] = self._initial != self._latest
            return view

    assert controls._role_information()["passed"]
    monkeypatch.setattr(supply, "Round", LeakingRound)
    report = controls._role_information()
    assert not report["passed"]
    assert not report["routes_revision_isolated"]
    assert report["orders_layout_isolated"]


def test_qualification_records_measured_failures_and_fresh_requests():
    calls = []

    def no_delivery(requests):
        calls.append(requests)
        return [_empty_stock() for _ in requests]

    report = controls.qualify([7], run_batch=no_delivery)
    assert report["source"] == "scripted_native_worlds"
    assert not report["passed"]
    assert report["role_information"]["passed"]
    assert calls == [
        [(1, 2, 0), (1, -1, 0), (1, 0, 0), (1, 0, 0), (1, 2, 180)],
        [(1, 2, 0), (1, 0, 0), (1, 1, 0), (1, 2, 0)],
        [(1, 2, 0), (1, 0, 0), (1, 1, 0), (1, 2, 0)],
        [(1, 2, 0)] * 4,
        [(1, 2, 0)] * 4,
    ]
    physical = report["physical"]["controls"]
    assert physical["correct"]["revised"] == {
        "worlds": 1,
        "wins": 0,
        "expected_wins": 1,
        "stock_matches": 0,
    }
    assert physical["idle"]["revised"]["stock_matches"] == 1
    assert physical["late"]["revised"]["stock_matches"] == 0
    for arm in ("crossed", "neutral"):
        assert not report[arm]["passed"]
        assert report[arm]["repeat_disagreements"] == 0
        panel = report[arm]["panel"]
        assert panel["coverage"]["observed"] == 8
        assert panel["pairings"]["home"]["losses"] == 4
        assert panel["pairings"]["mixed"]["losses"] == 4


def test_qualification_checks_within_pair_repeat_disagreement():
    calls = 0

    def one_delivery(requests):
        nonlocal calls
        calls += 1
        observations = [_empty_stock() for _ in requests]
        if calls == 2:
            observations[0]["at_deadline"] = [0, 1, 0]
            observations[0]["at_end"] = [0, 1, 0]
        return observations

    report = controls.qualify([7], run_batch=one_delivery)
    assert report["crossed"]["repeat_disagreements"] == 1
    assert not report["crossed"]["passed"]
    assert report["neutral"]["repeat_disagreements"] == 0


def test_qualification_rejects_missing_or_invalid_native_observations():
    with pytest.raises(ValueError, match="exactly one observation"):
        controls.qualify([0], run_batch=lambda requests: [])

    def decreasing(requests):
        observations = [_empty_stock() for _ in requests]
        observations[0]["at_deadline"] = [1, 0, 0]
        return observations

    with pytest.raises(supply.NativeObservationError, match="decreased"):
        controls.qualify([0], run_batch=decreasing)
