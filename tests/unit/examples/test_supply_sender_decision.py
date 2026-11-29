import pytest

from examples.native_evidence import Record
from examples.seatlab.supply_partners.sender_decision import assess


LABELS = (
    (1, "copper", "copper"),
    (11, "copper", "lead"),
    (16, "copper", "graphite"),
    (21, "lead", "copper"),
    (25, "lead", "lead"),
    (30, "lead", "graphite"),
    (38, "graphite", "copper"),
    (42, "graphite", "lead"),
    (53, "graphite", "graphite"),
)


def _casebook(*, perfect: bool = False) -> Record:
    return {
        "receiver": 0,
        "cases": [
            {
                "case": case,
                "initial": initial,
                "latest": latest,
                "rows": [
                    {
                        "sender": sender,
                        "wave": wave,
                        "reward": int(perfect or sender == 1 or initial == latest),
                    }
                    for sender in (0, 1)
                    for wave in (0, 1)
                ],
            }
            for case, initial, latest in LABELS
        ],
        "coverage": {"requested": 36, "observed": 36, "unknown": 0, "complete": True},
    }


def _row(book: Record, case: int, sender: int, wave: int) -> Record:
    return next(
        row
        for entry in book["cases"]
        if entry["case"] == case
        for row in entry["rows"]
        if row["sender"] == sender and row["wave"] == wave
    )


def test_sender_decision_counts_only_registered_revised_pairs():
    book = _casebook()
    book["cases"].reverse()
    _row(book, 11, 0, 0)["reward"] = 1
    _row(book, 11, 1, 0)["reward"] = 0
    report = assess(book)
    assert report["verdict"] == "success"
    assert report["coverage"]["observed"] == 36
    assert report["revised"]["paired"] == {
        "requested": 12,
        "observed": 12,
        "unknown": 0,
        "gains": 11,
        "losses": 1,
        "net_gain": 10,
        "disagreements": 12,
    }
    assert report["revised"]["repeat_noise"]["requested"] == 12
    assert report["revised"]["repeat_noise"]["disagreements"] == 2
    assert report["unchanged"]["paired"]["requested"] == 6
    assert report["unchanged"]["paired"]["losses"] == 0


def test_sender_decision_does_not_accept_a_noise_tie():
    book = _casebook(perfect=True)
    _row(book, 11, 0, 0)["reward"] = 0
    report = assess(book)
    assert report["revised"]["paired"]["net_gain"] == 1
    assert report["revised"]["repeat_noise"]["disagreements"] == 1
    assert report["verdict"] == "criterion_not_met"


def test_sender_decision_unchanged_regression_cannot_be_offset_by_gain():
    book = _casebook()
    _row(book, 1, 1, 0)["reward"] = 0
    _row(book, 25, 0, 0)["reward"] = 0
    report = assess(book)
    assert report["revised"]["paired"]["net_gain"] == 12
    assert report["revised"]["repeat_noise"]["disagreements"] == 0
    assert report["unchanged"]["paired"]["net_gain"] == 0
    assert report["unchanged"]["paired"]["losses"] == 1
    assert report["verdict"] == "criterion_not_met"


@pytest.mark.parametrize("absent", [False, True])
def test_sender_decision_missing_reward_is_unknown_despite_claimed_coverage(absent):
    book = _casebook()
    row = _row(book, 11, 1, 1)
    if absent:
        book["cases"][1]["rows"].remove(row)
    else:
        row["reward"] = None
    report = assess(book)
    assert report["coverage"]["requested"] == 36
    assert report["coverage"]["observed"] == 35
    assert report["coverage"]["unknown"] == 1
    assert report["revised"]["paired"]["unknown"] == 1
    assert report["revised"]["paired"]["gains"] == 11
    assert report["revised"]["paired"]["losses"] == 0
    assert report["revised"]["repeat_noise"]["unknown"] == 1
    assert report["verdict"] == "insufficient"


def test_sender_decision_perfect_baseline_and_intervention_is_ceiling():
    report = assess(_casebook(perfect=True))
    assert report["verdict"] == "ceiling_no_change"
    assert report["revised"]["paired"]["net_gain"] == 0
    assert report["revised"]["baseline"]["wins"] == 12
    assert report["revised"]["intervention"]["wins"] == 12
    assert report["unchanged"]["baseline"]["wins"] == 6
    assert report["unchanged"]["intervention"]["wins"] == 6


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sender", 2),
        ("sender", False),
        ("wave", 2),
        ("receiver", 1),
        ("case", 1),
        ("reward", True),
        ("reward", 2),
    ],
)
def test_sender_decision_rejects_wrong_trial_coordinates_or_rewards(field, value):
    book = _casebook()
    _row(book, 11, 0, 0)[field] = value
    with pytest.raises(ValueError):
        assess(book)


def test_sender_decision_rejects_duplicate_coordinate():
    book = _casebook()
    rows = book["cases"][1]["rows"]
    rows[1] = rows[0].copy()
    with pytest.raises(ValueError, match="duplicate trial coordinate"):
        assess(book)


@pytest.mark.parametrize("invalid", ["receiver", "label", "duplicate", "case"])
def test_sender_decision_rejects_wrong_casebook_scope(invalid):
    book = _casebook()
    if invalid == "receiver":
        book["receiver"] = 1
    elif invalid == "label":
        book["cases"][1]["latest"] = "copper"
    elif invalid == "duplicate":
        book["cases"][1] = book["cases"][0]
    else:
        book["cases"][1]["case"] = 6
    with pytest.raises(ValueError):
        assess(book)
