import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from ...native_evidence import Record
from ..visibility import deepseek, spend
from .registration import CELL_FIELDS, TICKET

_ROLES = ("orders", "routes")
_TOKENS = ("cache_hit", "cache_miss", "output")
_LOW = "estimated_usd_low"
_HIGH = "estimated_usd_high"
_HOLD = "unsettled_hold_usd"
_USAGE = (*_TOKENS, _LOW, _HIGH)
_ROW_FIELDS = {"run", "role", "served_model", *_USAGE, _HOLD}
_USD = re.compile(r"(?:0|[1-9][0-9]*)\.[0-9]{9}")
_MODELS = {deepseek.MODEL.casefold(), deepseek.REVISION.casefold()}
_ZERO = spend._usd(0)
_FULL = spend._usd(spend._HOLD)


def _coordinates(cells: list[Record]) -> dict[str, tuple[int, int, int, int]]:
    from .sender_study import CASES

    selected = {}
    seen = set()
    for cell in cells:
        if not isinstance(cell, dict) or set(cell) != CELL_FIELDS:
            raise ValueError("invalid sender cost cell")
        ticket = cell["ticket"]
        coordinate = tuple(cell[key] for key in ("case", "orders", "wave", "routes"))
        case, orders, wave, routes = coordinate
        if (
            not isinstance(ticket, str)
            or TICKET.fullmatch(ticket) is None
            or any(type(value) is not int for value in coordinate)
            or case not in CASES
            or orders not in (0, 1)
            or wave not in (0, 1)
            or routes != 0
            or ticket in selected
            or coordinate in seen
        ):
            raise ValueError("invalid or repeated sender cost cell")
        selected[ticket] = (case, orders, wave, routes)
        seen.add(coordinate)
    return selected


def _amount(value: object) -> Decimal:
    if not isinstance(value, str) or not _USD.fullmatch(value):
        raise ValueError("invalid sender ledger amount")
    return Decimal(value)


def _facts(row: dict[str, Any] | None) -> dict[str, Any]:
    absent = {
        **dict.fromkeys(_USAGE),
        "served_model": None,
        _HOLD: None,
    }
    if row is None:
        return {"status": "no_record", **absent}
    if set(row) != _ROW_FIELDS:
        raise ValueError("invalid sender ledger row fields")
    if (
        all(row[key] is None for key in _USAGE)
        and row["served_model"] is None
        and row[_HOLD] == _FULL
    ):
        return {"status": "unsettled", **absent, _HOLD: _FULL}
    if row[_HOLD] != _ZERO or not all(
        type(row[key]) is int and row[key] >= 0 for key in _TOKENS
    ):
        raise ValueError("invalid or partial sender ledger usage")
    low, high = _amount(row[_LOW]), _amount(row[_HIGH])
    if not low <= high <= Decimal(_FULL):
        raise ValueError("invalid sender ledger bounds")
    model = row["served_model"]
    if model is not None and (not isinstance(model, str) or not model):
        raise ValueError("invalid sender ledger model")
    verified_model = (
        model
        if isinstance(model, str) and model.isascii() and model.casefold() in _MODELS
        else None
    )
    return {
        "status": "measured",
        **{key: row[key] for key in _USAGE},
        "served_model": verified_model,
        _HOLD: _ZERO,
    }


def _index(
    report: dict[str, Any], selected: dict[str, tuple[int, int, int, int]]
) -> dict[tuple[str, str], dict[str, Any]]:
    if (
        report.get("schema") != "seatlab.direct-flash-cost/v1"
        or report.get("currency") != "USD"
        or not isinstance(report.get("calls"), list)
    ):
        raise ValueError("invalid sender ledger report")
    rows = {}
    for row in report["calls"]:
        if not isinstance(row, dict) or not isinstance(row.get("run"), str):
            raise ValueError("invalid sender ledger row identity")
        ticket = row["run"]
        if ticket not in selected:
            continue
        role = row.get("role")
        if role not in ("supply_orders", "supply_routes"):
            raise ValueError("unexpected sender ledger role")
        key = (ticket, role)
        if key in rows:
            raise ValueError("duplicate sender ledger row")
        rows[key] = row
    return rows


def _totals(facts: list[dict[str, Any]]) -> dict[str, Any]:
    measured = [item for item in facts if item["status"] == "measured"]
    unsettled = [item for item in facts if item["status"] == "unsettled"]
    low = sum((Decimal(item[_LOW]) for item in measured), Decimal(0))
    high = sum((Decimal(item[_HIGH]) for item in measured), Decimal(0))
    hold = sum((Decimal(item[_HOLD]) for item in unsettled), Decimal(0))
    recorded = bool(measured or unsettled)
    return {
        "measured_calls": len(measured),
        "unsettled_calls": len(unsettled),
        "no_record_calls": len(facts) - len(measured) - len(unsettled),
        **{
            key: sum(item[key] for item in measured) if measured else None
            for key in _TOKENS
        },
        "known_usd_low": f"{low:.9f}" if measured else None,
        "known_usd_high": f"{high:.9f}" if measured else None,
        _HOLD: f"{hold:.9f}" if recorded else None,
        "upper_usd_including_holds": f"{high + hold:.9f}" if recorded else None,
    }


def _summarize(report: Record, cells: list[Record]) -> Record:
    selected = _coordinates(cells)
    rows = _index(report, selected)
    trials = []
    by_role: dict[str, list[dict[str, Any]]] = {role: [] for role in _ROLES}
    for ticket, coordinate in sorted(selected.items(), key=lambda item: item[1]):
        case, orders, wave, routes = coordinate
        roles = {role: _facts(rows.get((ticket, f"supply_{role}"))) for role in _ROLES}
        for role, facts in roles.items():
            by_role[role].append(facts)
        trials.append(
            {
                "case": case,
                "orders": orders,
                "wave": wave,
                "routes": routes,
                "roles": roles,
                "totals": _totals(list(roles.values())),
            }
        )
    return {
        "schema": "seatlab.supply-sender-cost/v1",
        "currency": "USD",
        "price_source": "https://api-docs.deepseek.com/quick_start/pricing",
        "accounting_basis": (
            "Host ledger estimates and reservations, not signed provider billing. "
            "Totals cover recorded calls only; no_record does not prove no spend. "
            "Token totals cover measured calls only."
        ),
        "trials": trials,
        "by_role": {role: _totals(items) for role, items in by_role.items()},
        "totals": _totals([item for items in by_role.values() for item in items]),
    }


def summarize(root: Path, cells: list[Record]) -> Record:
    return _summarize(spend.report(root, run_prefix="ms-"), cells)
