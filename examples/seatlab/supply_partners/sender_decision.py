from itertools import product

from ...native_evidence import Record
from .tasklib import supply

PILOT_CASES = (1, 11, 16, 21, 25, 30, 38, 42, 53)
COORDINATES = tuple(product((0, 1), repeat=2))
Grades = dict[tuple[int, int, int], int | None]
Pair = tuple[int | None, int | None]


def _index(value: object) -> bool:
    return type(value) is int and value in (0, 1)


def _grades(casebook: Record) -> Grades:
    receiver = casebook.get("receiver")
    if not _index(receiver) or receiver != 0:
        raise ValueError("expected receiver index 0")
    cases = casebook.get("cases")
    if not isinstance(cases, list) or len(cases) != len(PILOT_CASES):
        raise ValueError("expected exactly the nine pilot cases")
    grades: Grades = {}
    seen: set[int] = set()
    for entry in cases:
        if not isinstance(entry, dict):
            raise ValueError("invalid case record")
        case = entry.get("case")
        if type(case) is not int or case not in PILOT_CASES or case in seen:
            raise ValueError("unregistered or duplicate pilot case")
        seen.add(case)
        order = supply.Round(case).view("orders")
        if (entry.get("initial"), entry.get("latest")) != (
            order["initial"],
            order["latest"],
        ):
            raise ValueError("incorrect pilot case labels")
        rows = entry.get("rows")
        if not isinstance(rows, list) or len(rows) > len(COORDINATES):
            raise ValueError("invalid case rows")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid trial row")
            sender, wave = row.get("sender"), row.get("wave")
            reward = row.get("reward")
            if (
                not _index(sender)
                or not _index(wave)
                or type(row.get("case", case)) is not int
                or row.get("case", case) != case
                or not _index(row.get("receiver", 0))
                or row.get("receiver", 0) != 0
            ):
                raise ValueError("invalid trial coordinate")
            coordinate = (case, sender, wave)
            if coordinate in grades:
                raise ValueError("duplicate trial coordinate")
            if "reward" not in row or (reward is not None and not _index(reward)):
                raise ValueError("invalid trial reward")
            grades[coordinate] = reward
    return {
        (case, sender, wave): grades.get((case, sender, wave))
        for case in PILOT_CASES
        for sender, wave in COORDINATES
    }


def _counts(values: list[int | None]) -> Record:
    wins, losses = values.count(1), values.count(0)
    return {
        "requested": len(values),
        "observed": wins + losses,
        "unknown": values.count(None),
        "wins": wins,
        "losses": losses,
    }


def _pairs(values: list[Pair]) -> Record:
    observed = sum(a is not None and b is not None for a, b in values)
    gains, losses = values.count((0, 1)), values.count((1, 0))
    return {
        "requested": len(values),
        "observed": observed,
        "unknown": len(values) - observed,
        "gains": gains,
        "losses": losses,
        "net_gain": gains - losses,
        "disagreements": gains + losses,
    }


def _contrast(cases: list[int], grades: Grades) -> Record:
    return {
        "cases": cases,
        "baseline": _counts(
            [grades[case, 0, wave] for case in cases for wave in (0, 1)]
        ),
        "intervention": _counts(
            [grades[case, 1, wave] for case in cases for wave in (0, 1)]
        ),
        "paired": _pairs(
            [
                (grades[case, 0, wave], grades[case, 1, wave])
                for case in cases
                for wave in (0, 1)
            ]
        ),
        "repeat_noise": _pairs(
            [
                (grades[case, sender, 0], grades[case, sender, 1])
                for case in cases
                for sender in (0, 1)
            ]
        ),
    }


def assess(casebook: Record) -> Record:
    grades = _grades(casebook)
    changed = {
        entry["case"]
        for entry in casebook["cases"]
        if entry["initial"] != entry["latest"]
    }
    revised = _contrast([case for case in PILOT_CASES if case in changed], grades)
    unchanged = _contrast([case for case in PILOT_CASES if case not in changed], grades)
    counts = _counts(list(grades.values()))
    complete = counts["unknown"] == 0
    exceeds_noise = (
        revised["paired"]["net_gain"] > revised["repeat_noise"]["disagreements"]
    )
    no_regression = unchanged["paired"]["losses"] == 0
    if not complete:
        verdict = "insufficient"
    elif counts["wins"] == counts["requested"]:
        verdict = "ceiling_no_change"
    elif exceeds_noise and no_regression:
        verdict = "success"
    else:
        verdict = "criterion_not_met"
    return {
        "receiver": 0,
        "coverage": {**counts, "complete": complete},
        "revised": revised,
        "unchanged": unchanged,
        "criterion": {
            "complete": complete,
            "revised_net_gain_exceeds_repeat_noise": (
                exceeds_noise if complete else None
            ),
            "no_unchanged_regressions": (
                False if not no_regression else None if not complete else True
            ),
        },
        "verdict": verdict,
        "scope": {
            "statistics": (
                "Descriptive counts on nine selected cases, with two waves per pairing. "
                "Repeat disagreement is a comparison threshold, not a confidence "
                "interval or significance test. Unknown pairs do not count as losses."
            ),
            "intuition": (
                "Revised orders need current information. Unchanged orders check for "
                "regressions when the initial order remains correct."
            ),
            "confounding": (
                "A delivery score also depends on receiver interpretation and physical "
                "execution. Keeping the receiver index fixed does not prove identical "
                "receiver behavior, independent repeats, or use of the message. "
                "Recorded bytes alone do not authenticate model identity or attribute "
                "an effect to a particular sender behavior."
            ),
        },
    }
