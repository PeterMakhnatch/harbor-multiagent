from itertools import product
from pathlib import Path

from ...native_evidence import Record
from . import replay
from .tasklib import supply

SCHEMA = "seatlab.supply-casebook/v1"


def _row(case: int, wave: int, sender: int, receipt: Record | None) -> Record:
    coordinate = {"wave": wave, "sender": sender}
    if receipt is None:
        return {
            **coordinate,
            "reward": None,
            "lane": None,
            "material": None,
            "release_tick": None,
            "at_deadline": None,
            "at_end": None,
            "reason": None,
        }
    round_ = supply.Round(case)
    _, lane, tick = receipt["request"]
    if lane != -1:
        round_.route(lane, tick)
    outcome = round_.outcome(receipt["engine"])
    return {
        **coordinate,
        "reward": outcome["reward"],
        "lane": lane,
        "material": round_.view("routes")["lanes"][lane] if lane != -1 else None,
        "release_tick": tick,
        "at_deadline": dict(zip(supply.ITEMS, outcome["at_deadline"], strict=True)),
        "at_end": dict(zip(supply.ITEMS, outcome["at_end"], strict=True)),
        "reason": outcome["reason"],
    }


def read(path: Path, pin: str, *, receiver: int = 0) -> Record:
    if type(receiver) is not int or receiver not in (0, 1):
        raise ValueError("receiver must be 0 or 1")
    packet, report = replay._validated_packet(path, pin)
    receipts = {
        (row["receipt"]["case"], row["wave"], row["orders"]): row["receipt"]
        for row in packet["rows"]
        if row["routes"] == receiver
    }
    cases = []
    for case in packet["cases"]:
        view = supply.Round(case).view("orders")
        cases.append(
            {
                "case": case,
                "initial": view["initial"],
                "latest": view["latest"],
                "rows": [
                    _row(case, wave, sender, receipts.get((case, wave, sender)))
                    for wave, sender in product(range(2), repeat=2)
                ],
            }
        )
    requested = 4 * len(cases)
    observed = len(receipts)
    return {
        "schema": SCHEMA,
        "source": report["source"],
        "provenance": report["provenance"],
        "receiver": receiver,
        "coverage": {
            "requested": requested,
            "observed": observed,
            "unknown": requested - observed,
            "complete": requested == observed,
        },
        "cases": cases,
    }
