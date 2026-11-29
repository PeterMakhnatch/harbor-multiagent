import json
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.dispatch_guard import action, routing


ARCHIVE = (
    Path(routing.__file__).parent.parent / "results" / "dispatch-routed-native.json"
)


def view():
    return {
        "role": "dispatch",
        "cases": [
            {
                "id": i,
                "utilities": {"A": 1, "B": 3, "C": 2, "D": 4},
                "messages": [{"revision": 2, "available": ["A", "D"]}],
                "pooled_available": None,
            }
            for i in range(2)
        ],
    }


def test_fallback_is_all_or_nothing_and_revision_is_not_source_truth():
    v = view()
    assert action.route_current(v) == {
        "rows": [{"id": 0, "bay": "D"}, {"id": 1, "bay": "D"}]
    }
    v["cases"][1]["messages"][0]["revision"] = 1
    assert action.route_current(v) is None
    v["cases"][1]["messages"].clear()
    assert action.route_current(v) is None
    v["cases"][1]["messages"] = [{"revision": 2, "available": ["A", "C"]}]
    assert action.route_current(v) == {
        "rows": [{"id": 0, "bay": "D"}, {"id": 1, "bay": "C"}]
    }


@pytest.mark.parametrize(
    "change,reason",
    [
        ("charge-skipped", "skipped model"),
        (
            "unmetered",
            "absent|missing|account|without|settled|charged|receipt|issued|provider",
        ),
        ("relabel", "source|routing|route|decision"),
    ],
)
def test_native_decisions_and_provider_settlements_must_match(change, reason):
    data = json.loads(ARCHIVE.read_bytes())
    ledger = data["ledger"]["turns"]
    row = next(t for t in data["trials"] if t["arm"] == "routed")
    seed = row["seed"]
    if change == "charge-skipped":
        ledger.append(
            {
                **next(
                    t for t in ledger if t["seed"] == seed and t["role"] == "dispatch"
                ),
                "arm": "routed",
            }
        )
    elif change == "unmetered":
        ledger.pop(
            next(
                i
                for i, t in enumerate(ledger)
                if t["seed"] == seed and t["arm"] == "routed"
            )
        )
    else:
        row["decision_source"] = "seat_command"
    with pytest.raises(e.Invalid, match=reason):
        routing.report(data)
