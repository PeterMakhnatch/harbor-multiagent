import json
from copy import deepcopy
from itertools import product
from uuid import uuid4

import pytest

from examples.native_evidence import Record
from examples.seatlab.supply_partners import panel


def _row(
    wave: int = 0,
    orders: int = 0,
    routes: int = 0,
    *,
    case: int = 0,
    request: tuple[int, int, int] = (0, 0, 0),
    deadline: tuple[int, int, int] = (1, 0, 0),
    end: tuple[int, int, int] = (1, 0, 0),
    reward: int = 1,
) -> Record:
    return {
        "wave": wave,
        "orders": orders,
        "routes": routes,
        "receipt": {
            "schema": "mindustry.supply-run/v1",
            "run": str(uuid4()),
            "case": case,
            "engine_sha256": panel.ENGINE_SHA256,
            "request": list(request),
            "engine": {
                "deadline_tick": 180,
                "end_tick": 360,
                "at_deadline": list(deadline),
                "at_end": list(end),
            },
            "reward": reward,
        },
    }


def _wrong(wave: int, orders: int, routes: int) -> Record:
    return _row(
        wave,
        orders,
        routes,
        request=(0, 1, 0),
        deadline=(0, 1, 0),
        end=(0, 1, 0),
        reward=0,
    )


def _summarize(rows: list[Record], cases: list[int] | None = None) -> Record:
    return panel.summarize(
        [0] if cases is None else cases, rows, source="scripted_native_worlds"
    )


def test_pairings_and_fixed_role_contrasts() -> None:
    rows = [
        _wrong(wave, orders, routes)
        if (orders, routes) == (0, 1)
        else _row(wave, orders, routes)
        for wave, orders, routes in product((0, 1), repeat=3)
    ]
    report = _summarize(rows)
    assert report["coverage"] == {
        "requested": 8,
        "observed": 8,
        "unknown": 0,
        "complete": True,
    }
    assert report["pairings"]["home"] == {
        "requested": 4,
        "observed": 4,
        "wins": 4,
        "losses": 0,
        "unknown": 0,
    }
    assert report["pairings"]["mixed"] == {
        "requested": 4,
        "observed": 4,
        "wins": 2,
        "losses": 2,
        "unknown": 0,
    }
    for key, wins in (("00", 2), ("01", 0), ("10", 2), ("11", 2)):
        assert report["pairings"][key]["wins"] == wins
    metrics = {
        (contrast["anchor"], contrast["fixed_role"]): contrast["metrics"]
        for contrast in report["contrasts"]
    }
    for key, delta in (
        ((0, "orders"), "-1"),
        ((0, "routes"), "0"),
        ((1, "orders"), "0"),
        ((1, "routes"), "-1"),
    ):
        assert metrics[key]["replacement_minus_original_reward"] == {
            "value": delta,
            "bounds": [delta, delta],
        }
        assert metrics[key]["cross_disagreement"]["value"] == (
            "1" if delta == "-1" else "0"
        )
        assert metrics[key]["within_disagreement"]["value"] == "0"
    encoded = json.dumps(report)
    assert all(row["receipt"]["run"] not in encoded for row in rows)


def test_missing_wave_is_unknown_not_a_loss() -> None:
    report = _summarize([_row(0), _row(1), _wrong(0, 0, 1)])
    assert report["coverage"] == {
        "requested": 8,
        "observed": 3,
        "unknown": 5,
        "complete": False,
    }
    assert report["pairings"]["01"] == {
        "requested": 2,
        "observed": 1,
        "wins": 0,
        "losses": 1,
        "unknown": 1,
    }
    metrics = report["contrasts"][0]["metrics"]
    assert metrics["complete_cases"] == 0
    assert metrics["replacement_minus_original_reward"] == {
        "value": None,
        "bounds": ["-1", "-1/2"],
    }
    assert metrics["cross_disagreement"] == {"value": None, "bounds": ["1/2", "1"]}


def test_late_idle_revised_and_unregistered_cases() -> None:
    late = _row(
        request=(1, 2, 180), case=7, deadline=(0, 0, 0), end=(0, 1, 0), reward=0
    )
    idle = _row(
        1, request=(1, -1, 0), case=7, deadline=(0, 0, 0), end=(0, 0, 0), reward=0
    )
    correct = _row(1, request=(1, 2, 0), case=7, deadline=(0, 1, 0), end=(0, 1, 0))
    report = panel.summarize(
        [0, 7], [late, idle, _row()], source="collected_native_trials"
    )
    assert report["source"] == "collected_native_trials"
    assert report["pairings"]["00"] == {
        "requested": 4,
        "observed": 3,
        "wins": 1,
        "losses": 2,
        "unknown": 1,
    }
    assert _summarize([correct], [7])["pairings"]["00"]["wins"] == 1
    with pytest.raises(ValueError):
        _summarize([late])


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("wave",), True),
        (("orders",), 2),
        (("routes",), -1),
        (("receipt", "schema"), "unknown"),
        (("receipt", "engine_sha256"), "bad"),
        (("receipt", "case"), 1),
        (("receipt", "case"), True),
        (("receipt", "run"), "12345678-1234-1234-8123-123456789abc"),
        (("receipt", "run"), uuid4().hex),
        (("receipt", "reward"), 0),
        (("receipt", "reward"), True),
        (("receipt", "request"), [1, 0, 0]),
        (("receipt", "request"), [0, 1, 0]),
        (("receipt", "request"), [0, 0, 180]),
        (("receipt", "request"), [0, -1, 0]),
        (("receipt", "request"), [0, 0, 181]),
        (("receipt", "engine", "end_tick"), 359),
        (("receipt", "engine", "at_end"), [0, 0, 0]),
        (("receipt", "engine", "at_end"), [1, 1, 0]),
        (("receipt", "engine", "at_deadline"), [True, 0, 0]),
        (("receipt", "engine", "at_deadline"), [1, 0, -1]),
        (("receipt", "engine", "at_deadline"), [1, 0]),
    ],
)
def test_rejects_invalid_or_contradictory_receipt(path: tuple[str, ...], value) -> None:
    row = _row()
    field = row
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = value
    with pytest.raises(ValueError):
        _summarize([row])


def test_duplicate_coordinate_and_world_are_rejected() -> None:
    row = _row()
    with pytest.raises(ValueError):
        _summarize([row, _row()])
    copy = deepcopy(row)
    copy["wave"] = 1
    with pytest.raises(ValueError):
        _summarize([row, copy])


@pytest.mark.parametrize("cases", [[], [0, 0], [True], [-1], [54]])
def test_invalid_case_registration(cases: list[int]) -> None:
    with pytest.raises(ValueError):
        _summarize([], cases)


def test_unknown_source_and_missing_receipt_are_rejected() -> None:
    with pytest.raises(ValueError):
        panel.summarize([0], [], source="model")
    row = _row()
    del row["receipt"]
    with pytest.raises(ValueError):
        _summarize([row])
