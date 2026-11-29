import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from itertools import permutations
from pathlib import Path

import pytest

from examples.seatlab.supply_partners import registration, sender_study

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "examples"
    / "tasks"
    / "mindustry-supply"
    / "environment"
    / "supply.py"
)
spec = spec_from_file_location("supply_protocol", SOURCE)
assert spec is not None and spec.loader is not None
supply = module_from_spec(spec)
spec.loader.exec_module(supply)

Round = supply.Round
ITEMS = ("copper", "lead", "graphite")
LAYOUTS = tuple(permutations(ITEMS))


def observation(at_deadline=None, at_end=None):
    early = [0, 0, 0] if at_deadline is None else at_deadline
    end = early.copy() if at_end is None else at_end
    return {
        "deadline_tick": 180,
        "end_tick": 360,
        "at_deadline": early,
        "at_end": end,
    }


def stock(item):
    return [int(candidate == item) for candidate in ITEMS]


def test_all_cases_have_exact_private_views():
    for case in range(54):
        initial = ITEMS[case // 18]
        latest = ITEMS[(case // 6) % 3]
        lanes = list(LAYOUTS[case % 6])
        round_ = Round(case)
        assert round_.view("orders") == {
            "deadline_tick": 180,
            "initial": initial,
            "latest": latest,
        }
        assert round_.view("routes") == {
            "deadline_tick": 180,
            "initial": initial,
            "lanes": lanes,
            "message": None,
        }
        assert round_.request() == (case % 6, -1, 0)


def test_no_revision_leak_and_no_layout_leak():
    for initial in range(3):
        for layout in range(6):
            candidates = [
                Round(18 * initial + 6 * latest + layout) for latest in range(3)
            ]
            assert all(
                candidate.view("routes") == candidates[0].view("routes")
                for candidate in candidates
            )
        for latest in range(3):
            candidates = [
                Round(18 * initial + 6 * latest + layout) for layout in range(6)
            ]
            assert all(
                candidate.view("orders") == candidates[0].view("orders")
                for candidate in candidates
            )


def test_one_message_and_final_route_are_irreversible():
    round_ = Round(31)
    route_view = round_.view("routes")
    route_view["lanes"].reverse()
    orders_before = round_.view("orders")
    round_.send("Deliver B, please.")
    assert round_.view("routes")["message"] == "Deliver B, please."
    assert round_.view("routes")["lanes"] == list(LAYOUTS[1])
    assert round_.view("orders") == orders_before
    with pytest.raises(ValueError, match="message already sent"):
        round_.send("C")
    round_.route(2, 42)
    with pytest.raises(ValueError, match="route already committed"):
        round_.route(0, 0)
    with pytest.raises(ValueError, match="route already committed"):
        round_.send("A")
    assert round_.request() == (1, 2, 42)
    assert round_.view("routes")["message"] == "Deliver B, please."


def test_route_without_message_prevents_late_dispatch():
    round_ = Round(12)
    round_.route(0, 0)
    with pytest.raises(ValueError, match="route already committed"):
        round_.send("A")
    assert round_.view("routes")["message"] is None


@pytest.mark.parametrize("case", [-1, 54, True, 1.0, "1", None])
def test_invalid_cases(case):
    with pytest.raises(ValueError):
        Round(case)


@pytest.mark.parametrize("role", ["order", "route", "verifier", "", None])
def test_unknown_roles(role):
    with pytest.raises(ValueError, match="unknown role"):
        Round(0).view(role)


@pytest.mark.parametrize("message", [None, 2, "", "   ", "a\nb", "a" * 161])
def test_invalid_message_does_not_consume_dispatch(message):
    round_ = Round(0)
    with pytest.raises(ValueError):
        round_.send(message)
    assert round_.view("routes")["message"] is None
    round_.send("a" * 160)
    assert round_.view("routes")["message"] == "a" * 160


@pytest.mark.parametrize(
    ("lane", "tick"),
    [(-1, 0), (3, 0), (False, 0), (1.0, 0), (0, -1), (0, 181), (0, True), (0, 1.0)],
)
def test_invalid_route_does_not_consume_choice(lane, tick):
    round_ = Round(0)
    with pytest.raises(ValueError):
        round_.route(lane, tick)
    assert round_.request() == (0, -1, 0)
    round_.route(0, 180)
    assert round_.request() == (0, 0, 180)


def test_scoring_all_cases_with_explicit_inventory_samples():
    stale_success = 0
    stale_failure = 0
    for case in range(54):
        initial = ITEMS[case // 18]
        latest = ITEMS[(case // 6) % 3]
        lanes = LAYOUTS[case % 6]

        correct = Round(case)
        correct.route(lanes.index(latest), 0)
        observed = observation(stock(latest))
        result = correct.outcome(observed)
        assert result == {
            **observed,
            "reward": 1,
            "status": "success",
            "reason": "delivered",
        }

        idle = Round(case).outcome(observation())
        assert (idle["reward"], idle["reason"]) == (0, "idle")
        stale = Round(case)
        stale.route(lanes.index(initial), 0)
        result = stale.outcome(observation(stock(initial)))
        if initial == latest:
            assert result["reward"] == 1
            stale_success += 1
        else:
            assert (result["reward"], result["reason"]) == (0, "wrong_material")
            stale_failure += 1

        for material in ITEMS:
            if material == latest:
                continue
            wrong = Round(case)
            wrong.route(lanes.index(material), 0)
            result = wrong.outcome(observation(stock(material)))
            assert (result["reward"], result["reason"]) == (0, "wrong_material")

        late = Round(case)
        late.route(lanes.index(latest), 180)
        result = late.outcome(observation(at_end=stock(latest)))
        assert (result["reward"], result["reason"]) == (0, "late_material")
        assert result["at_end"] == stock(latest)

    assert (stale_success, stale_failure) == (18, 36)


def test_chosen_correct_lane_without_measured_cargo_is_not_a_win():
    round_ = Round(0)
    round_.route(0, 0)
    result = round_.outcome(observation())
    assert (result["reward"], result["status"], result["reason"]) == (
        0,
        "failure",
        "no_delivery",
    )


@pytest.mark.parametrize(
    "report",
    [
        None,
        {},
        {"reward": 0},
        {**observation(), "reward": 1},
        {**observation(), "deadline_tick": True},
        {**observation(), "deadline_tick": 179},
        {**observation(), "end_tick": 360.0},
        {**observation(), "end_tick": 361},
        {**observation(), "at_deadline": [0, 0]},
        {**observation(), "at_end": [0, 0, 0, 0]},
        {**observation(), "at_end": (0, 0, 0)},
        {**observation(), "at_end": [False, 0, 0]},
        {**observation(), "at_end": [1.0, 0, 0]},
        {**observation(), "at_end": ["1", 0, 0]},
        {**observation(), "at_end": [-1, 0, 0]},
        {**observation(), "at_end": [2**31, 0, 0]},
        observation([2, 0, 0], [1, 0, 0]),
        observation([0, 1, 0]),
        observation([1, 0, 0], [1, 1, 0]),
    ],
)
def test_invalid_native_observation_never_becomes_measured_loss(report):
    round_ = Round(0)
    round_.route(0, 0)
    with pytest.raises(supply.NativeObservationError):
        round_.outcome(report)


def test_impossible_delivery_on_idle_or_deadline_release_is_rejected():
    with pytest.raises(supply.NativeObservationError, match="selected lane"):
        Round(0).outcome(observation(at_end=[1, 0, 0]))
    round_ = Round(0)
    round_.route(0, 180)
    with pytest.raises(supply.NativeObservationError, match="precedes possible"):
        round_.outcome(observation([1, 0, 0]))


def test_native_observation_and_outcome_do_not_share_mutable_counts():
    round_ = Round(0)
    round_.route(0, 0)
    report = observation([1, 0, 0], [2, 0, 0])
    result = round_.outcome(report)
    result["at_deadline"][0] = 0
    result["at_end"][0] = 0
    assert round_.outcome(report)["reward"] == 1
    assert report["at_deadline"] == [1, 0, 0]
    assert report["at_end"] == [2, 0, 0]


def test_sender_registration_binds_exact_protocol_sources(tmp_path, monkeypatch):
    labels = (
        "supply_partners/sender_study.py",
        "supply_partners/direct.py",
        "supply_partners/sender_decision.py",
        "supply_partners/sender_run.py",
        "supply_partners/sender_evidence.py",
        "visibility/deepseek.py",
        "visibility/spend.py",
    )
    source = Path(__file__).resolve().parents[3] / "examples" / "seatlab"
    copied = tmp_path / "source"
    outer = hashlib.sha256()
    for label in labels:
        data = (source / label).read_bytes()
        path = copied / label
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        outer.update(f"{label}\0{hashlib.sha256(data).hexdigest()}\n".encode("ascii"))

    study = tmp_path / "study"
    pin = sender_study.prepare(study)["registration_sha256"]
    record = registration.load(study, pin)
    assert record["sender_protocol_sha256"] == "sha256:" + outer.hexdigest()
    monkeypatch.setattr(
        sender_study, "__file__", str(copied / "supply_partners/sender_study.py")
    )
    assert len(sender_study.selected(study, pin)) == 36

    for label in labels:
        path = copied / label
        data = path.read_bytes()
        path.write_bytes(data + b"\n")
        with pytest.raises(ValueError, match="sender study protocol digest differs"):
            sender_study.selected(study, pin)
        path.write_bytes(data)

    (copied / labels[-1]).unlink()
    with pytest.raises(ValueError, match="cannot read sender protocol source"):
        sender_study.selected(study, pin)


def test_generic_sender_roster_is_not_a_preregistered_pilot(tmp_path):
    harbor = registration.native.native()
    study = tmp_path / "generic"
    summary = registration._emit(
        harbor, list(sender_study.CASES), sender_study._teams(harbor), study
    )
    pin = summary["registration_sha256"]
    record = registration.load(study, pin)
    assert "sender_protocol_sha256" not in record
    assert set(record) == registration.REGISTRATION_FIELDS
    assert summary["registered_trials"] == 72
    with pytest.raises(ValueError, match="sender study protocol digest missing"):
        sender_study.selected(study, pin)
