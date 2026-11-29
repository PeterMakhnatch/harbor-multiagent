import json
from pathlib import Path

import pytest

from examples.seatlab.supply_partners import sender_cost

_TICKET = "ms-" + "a" * 24
_OTHER = "ms-" + "b" * 24
_FOREIGN = "ms-" + "c" * 24
_ZERO = "0.000000000"
_HOLD = "0.010000000"
_MODEL = "DeepSeek-V4.1-Flash-1017"


def _cell(ticket=_TICKET, **changes):
    return {"ticket": ticket, "case": 1, "orders": 0, "wave": 0, "routes": 0, **changes}


def _measured(ticket=_TICKET, role="supply_orders", **changes):
    return {
        "run": ticket,
        "role": role,
        "served_model": _MODEL,
        "cache_hit": 7,
        "cache_miss": 11,
        "output": 13,
        "estimated_usd_low": "0.000009471",
        "estimated_usd_high": "0.000018942",
        "unsettled_hold_usd": _ZERO,
        **changes,
    }


def _unsettled(ticket=_TICKET, role="supply_routes", **changes):
    return _measured(
        ticket,
        role,
        **{
            "served_model": None,
            "cache_hit": None,
            "cache_miss": None,
            "output": None,
            "estimated_usd_low": None,
            "estimated_usd_high": None,
            "unsettled_hold_usd": _HOLD,
            **changes,
        },
    )


def _receipt(*calls):
    return {
        "schema": "seatlab.direct-flash-cost/v1",
        "currency": "USD",
        "calls": list(calls),
    }


def test_sender_cost_joins_exact_tickets_and_distinguishes_zero_hold_and_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    cells = [_cell(_OTHER, orders=1, wave=1), _cell()]
    zero = _measured(
        _OTHER,
        cache_hit=0,
        cache_miss=0,
        output=0,
        estimated_usd_low=_ZERO,
        estimated_usd_high=_ZERO,
    )
    root = tmp_path / "not-a-real-ledger"

    def report(path, *, run_prefix):
        assert path == root
        assert run_prefix == "ms-"
        return _receipt(
            _measured(_FOREIGN, served_model="private-provider-identifier"),
            _measured(_TICKET + "-different"),
            zero,
            _unsettled(),
            _measured(),
        )

    monkeypatch.setattr(sender_cost.spend, "report", report)
    summary = sender_cost.summarize(root, cells)
    first, second = summary["trials"]
    assert first["orders"] == 0
    assert first["roles"]["orders"]["served_model"] == _MODEL
    assert first["roles"]["routes"]["status"] == "unsettled"
    assert first["roles"]["routes"]["cache_hit"] is None
    assert first["roles"]["routes"]["unsettled_hold_usd"] == _HOLD
    assert second["roles"]["orders"]["status"] == "measured"
    assert second["roles"]["orders"]["cache_hit"] == 0
    assert second["roles"]["orders"]["estimated_usd_high"] == _ZERO
    assert second["roles"]["routes"]["status"] == "no_record"
    assert second["roles"]["routes"]["unsettled_hold_usd"] is None
    assert second["roles"]["routes"]["estimated_usd_low"] is None
    assert summary["totals"] == {
        "measured_calls": 2,
        "unsettled_calls": 1,
        "no_record_calls": 1,
        "cache_hit": 7,
        "cache_miss": 11,
        "output": 13,
        "known_usd_low": "0.000009471",
        "known_usd_high": "0.000018942",
        "unsettled_hold_usd": _HOLD,
        "upper_usd_including_holds": "0.010018942",
    }
    assert summary["by_role"]["routes"]["known_usd_low"] is None
    assert summary["by_role"]["routes"]["upper_usd_including_holds"] == _HOLD
    assert first["totals"]["upper_usd_including_holds"] == "0.010018942"
    assert second["totals"]["upper_usd_including_holds"] == _ZERO
    exported = json.dumps(summary)
    for secret in (_TICKET, _OTHER, _FOREIGN, "private-provider-identifier", str(root)):
        assert secret not in exported
    assert not root.exists()


def test_sender_cost_no_records_have_no_known_amounts():
    summary = sender_cost._summarize(_receipt(), [_cell()])
    totals = summary["totals"]
    assert totals["no_record_calls"] == 2
    assert totals["measured_calls"] == totals["unsettled_calls"] == 0
    for field in (
        "cache_hit",
        "cache_miss",
        "output",
        "known_usd_low",
        "known_usd_high",
        "unsettled_hold_usd",
        "upper_usd_including_holds",
    ):
        assert totals[field] is None


def test_sender_cost_keeps_known_cost_without_exporting_unrecognized_model():
    summary = sender_cost._summarize(
        _receipt(_measured(served_model="private-provider-identifier")), [_cell()]
    )
    role = summary["trials"][0]["roles"]["orders"]
    assert role["status"] == "measured"
    assert role["served_model"] is None
    assert role["estimated_usd_high"] == "0.000018942"
    assert "private-provider-identifier" not in json.dumps(summary)


@pytest.mark.parametrize(
    "rows",
    [
        [_measured(), _measured()],
        [_measured(role="inventory")],
        [_measured(cache_hit=None)],
        [_measured(cache_miss=True)],
        [_measured(output=-1)],
        [_measured(estimated_usd_high=None)],
        [_measured(estimated_usd_high="0.000000000")],
        [_measured(estimated_usd_high="0.010000001")],
        [_measured(estimated_usd_low="0.0")],
        [_measured(estimated_usd_low="NaN")],
        [_measured(unsettled_hold_usd=_HOLD)],
        [_unsettled(cache_hit=0)],
        [_unsettled(unsettled_hold_usd=_ZERO)],
        [_unsettled(unsettled_hold_usd="0.005000000")],
        [_unsettled(served_model=_MODEL)],
        [{key: value for key, value in _measured().items() if key != "output"}],
    ],
)
def test_sender_cost_rejects_invalid_selected_ledger_rows(rows):
    with pytest.raises(ValueError):
        sender_cost._summarize(_receipt(*rows), [_cell()])


@pytest.mark.parametrize(
    "cells",
    [
        [_cell(), _cell(orders=1)],
        [_cell(), _cell(_OTHER)],
        [_cell(routes=1)],
        [_cell(case=2)],
        [_cell(wave=True)],
        [_cell("ms-invalid")],
    ],
)
def test_sender_cost_rejects_invalid_selected_cells(cells):
    with pytest.raises(ValueError):
        sender_cost._summarize(_receipt(), cells)
