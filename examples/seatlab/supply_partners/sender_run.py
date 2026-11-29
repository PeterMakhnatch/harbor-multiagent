import asyncio
import os
import sqlite3
import tempfile
from pathlib import Path

from ... import native_evidence, native_study
from . import casebook, intake, sender_decision, sender_study

Record = native_evidence.Record


def worklist(study: Path, pin: str) -> Record:
    cells = sender_study.selected(study, pin)
    return {"registration_sha256": pin, "requested": len(cells), "cells": cells}


def _request(study: Path, pin: str, ticket: str) -> Record:
    cells = sender_study.selected(study, pin)
    cell = next((item for item in cells if item["ticket"] == ticket), None)
    if cell is None:
        raise ValueError("ticket is not in the registered fixed-receiver worklist")
    expected = sender_study.native_config(study, pin, cell)
    try:
        raw = native_evidence.read_bytes(study, ("configs", f"{ticket}.json"), 64 << 10)
        issued = native_evidence.strict_object(raw, "issued trial config")
    except (native_evidence.Incomplete, native_evidence.Invalid) as error:
        raise ValueError(str(error)) from error
    if not native_evidence.same(issued, expected):
        raise ValueError("issued config differs from the pinned registration")
    return expected


async def _native_run(request: Record) -> Record:
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial

    trial = await Trial.create(TrialConfig.model_validate(request))
    result = await trial.run()
    seats = result.seat_results or []
    return {
        "launched_trials": 1,
        "two_seats_finished": len(seats) == 2
        and all(seat.exception_info is None for seat in seats),
        "native_reward_valid": result.reward_valid,
        "native_error": result.exception_info is not None,
    }


def _bind_if_unspent(ticket: str) -> None:
    from ..visibility import spend
    from . import direct

    path = Path(os.environ.get("SEATLAB_SPEND_DIR", ""))
    if not path.is_absolute():
        raise ValueError("set the existing private SeatLab spend directory")
    try:
        charges = spend.report(path, run_prefix=ticket)
    except (OSError, sqlite3.Error) as error:
        raise ValueError("cannot read the existing SeatLab spend ledger") from error
    if charges["calls"]:
        raise ValueError("the shared ledger already records an attempt for this ticket")
    direct.bind_trial(ticket)


def run(study: Path, pin: str, ticket: str) -> Record:
    from ..visibility import deepseek

    study = study.resolve(strict=True)
    request = _request(study, pin, ticket)
    marker = study / f"{ticket}.first-attempt"
    if os.path.lexists(marker) or os.path.lexists(study / "trials" / ticket):
        raise ValueError("first attempt already recorded; reruns are not eligible")
    if deepseek.preflight()["balance_ok"] is not True:
        raise ValueError("DeepSeek balance preflight refused the trial")
    _bind_if_unspent(ticket)
    try:
        native_study.write_exclusive(marker, {"registration_sha256": pin}, 0o600)
    except FileExistsError:
        raise ValueError("another worker claimed this first attempt") from None
    return asyncio.run(_native_run(request))


def _report(study: Path, pin: str, packet: Path, ledger: Path | None) -> Record:
    cells = sender_study.selected(study, pin)
    inventory = intake.collect(study, pin, [study / "trials"], replay_path=packet)
    packet_pin = inventory["replay_sha256"]
    physical = casebook.read(packet, packet_pin, receiver=0)
    if physical["provenance"]["registration_sha256"] != pin:
        raise ValueError("outcomes do not belong to the registered study")
    decision = sender_decision.assess(physical)
    result = {
        "schema": "seatlab.supply-sender-report/v1",
        "registration_sha256": pin,
        "outcome_sha256": packet_pin,
        "coverage": physical["coverage"],
        "decision": decision,
        "cases": physical["cases"],
    }
    if ledger is not None:
        from .sender_cost import summarize

        try:
            result["spend"] = summarize(ledger.absolute(), cells)
        except sqlite3.Error as error:
            raise ValueError("cannot read the existing SeatLab spend ledger") from error
    return result


def report(study: Path, pin: str, packet: Path | None, ledger: Path | None) -> Record:
    if packet is not None:
        return _report(study, pin, packet, ledger)
    with tempfile.TemporaryDirectory(prefix="seatlab-sender-") as temporary:
        return _report(study, pin, Path(temporary) / "outcomes.json", ledger)
