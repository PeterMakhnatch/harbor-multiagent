from itertools import product
from typing import Any

from ...native_evidence import Record, canonical_uuid
from ..partner_native import repeat_math
from .tasklib import runtime, supply

SCHEMA = "seatlab.mindustry-supply-panel/v1"
ENGINE_SHA256 = runtime.ENGINE_SHA256
SOURCES = (
    "scripted_native_worlds",
    "collected_native_trials",
    "published_native_outcomes",
)
SCOPE = (
    "Finite descriptive contrasts on registered cases in two waves. Bounds cover "
    "missing binary rewards only. Pairings recur in different contrasts; do not pool "
    "them. Distinct world identifiers do not attest participant identity or independence. "
    "Scripted native worlds measure authored controls, not model behavior."
)
REPLAY_SCOPE = (
    "Replay verifies the frozen outcome bytes and recomputes physical grades. "
    "It does not authenticate native collection or agent identity."
)
Coordinate = tuple[int, int, int, int]


def _integer(value: Any, lo: int, hi: int) -> bool:
    return type(value) is int and lo <= value <= hi


def _grade(receipt: Any) -> tuple[int, str, int]:
    if not isinstance(receipt, dict) or set(receipt) != {
        "schema",
        "run",
        "case",
        "engine_sha256",
        "request",
        "engine",
        "reward",
    }:
        raise ValueError("invalid supply receipt")
    if (
        receipt["schema"] != "mindustry.supply-run/v1"
        or receipt["engine_sha256"] != ENGINE_SHA256
    ):
        raise ValueError("invalid supply receipt schema or engine")
    run = receipt["run"]
    if not canonical_uuid(run, version=4):
        raise ValueError("expected a canonical world UUID4")
    case, reward = receipt["case"], receipt["reward"]
    if not _integer(case, 0, 53) or not _integer(reward, 0, 1):
        raise ValueError("invalid case or reward")
    if supply.score_request(case, receipt["request"], receipt["engine"]) != reward:
        raise ValueError("reported reward contradicts receiver inventory")
    return case, run, reward


def _counts(grades: list[int | None]) -> dict[str, int]:
    wins, losses = grades.count(1), grades.count(0)
    return {
        "requested": len(grades),
        "observed": wins + losses,
        "wins": wins,
        "losses": losses,
        "unknown": len(grades) - wins - losses,
    }


def _contrasts(cases: list[int], grades: dict[Coordinate, int]) -> list[Record]:
    contrasts = []
    for anchor in (0, 1):
        partner = 1 - anchor
        for role, mixed in (
            ("orders", (anchor, partner)),
            ("routes", (partner, anchor)),
        ):
            quartets: list[repeat_math.Quartet] = [
                (
                    grades.get((case, 0, anchor, anchor)),
                    grades.get((case, 1, anchor, anchor)),
                    grades.get((case, 0, *mixed)),
                    grades.get((case, 1, *mixed)),
                )
                for case in cases
            ]
            contrasts.append(
                {
                    "fixed_role": role,
                    "anchor": anchor,
                    "new_partner": partner,
                    "metrics": repeat_math.summarize(quartets),
                }
            )
    return contrasts


def summarize(cases: list[int], rows: list[Record], *, source: str) -> Record:
    if source not in SOURCES:
        raise ValueError("unknown evidence source")
    if (
        not isinstance(cases, list)
        or not 1 <= len(cases) <= 54
        or any(not _integer(case, 0, 53) for case in cases)
        or len(set(cases)) != len(cases)
    ):
        raise ValueError("expected distinct registered cases in 0..53")
    expected = set(product(cases, (0, 1), (0, 1), (0, 1)))
    if not isinstance(rows, list) or len(rows) > len(expected):
        raise ValueError("invalid panel rows")
    grades: dict[Coordinate, int] = {}
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "wave",
            "orders",
            "routes",
            "receipt",
        }:
            raise ValueError("invalid panel row")
        wave, orders, routes = row["wave"], row["orders"], row["routes"]
        if not all(_integer(index, 0, 1) for index in (wave, orders, routes)):
            raise ValueError("invalid panel coordinate")
        case, run, reward = _grade(row["receipt"])
        coordinate = (case, wave, orders, routes)
        if coordinate not in expected or coordinate in grades or run in seen:
            raise ValueError("unregistered or duplicate coordinate or world")
        grades[coordinate] = reward
        seen.add(run)

    pairs = {
        f"{orders}{routes}": [
            grades.get((case, wave, orders, routes))
            for case in cases
            for wave in (0, 1)
        ]
        for orders, routes in product((0, 1), repeat=2)
    }
    return {
        "schema": SCHEMA,
        "source": source,
        "coverage": {
            "requested": len(expected),
            "observed": len(grades),
            "unknown": len(expected) - len(grades),
            "complete": len(expected) == len(grades),
        },
        "pairings": {
            **{key: _counts(values) for key, values in pairs.items()},
            "home": _counts(pairs["00"] + pairs["11"]),
            "mixed": _counts(pairs["01"] + pairs["10"]),
        },
        "contrasts": _contrasts(cases, grades),
        "scope": (
            f"{SCOPE} {REPLAY_SCOPE}"
            if source == "published_native_outcomes"
            else SCOPE
        ),
    }
