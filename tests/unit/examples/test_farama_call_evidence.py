import json
from copy import deepcopy
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_games as game,
    model_bill as bill,
    model_spans,
    turn_diff,
)

ROOT = Path(game.__file__).parent / "fixtures" / "real-game-branch"


def sample(name):
    files = ("ledger", "original", "branch", "confirmed")
    return tuple(json.loads((ROOT / name / (k + ".json")).read_bytes()) for k in files)


def test_charges_bind_exactly_to_the_changed_role_and_game_turn(monkeypatch):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    ledger, original, branch, confirmed = sample("speaker-listener-message")
    good = bill.verify(ledger, original, branch, confirmed)
    assert good["new_calls_by_seat"] == {"speaker_0": 0, "listener_0": 1}
    rows = bill.required(original["episode"], "original", None) | bill.required(
        branch["episode"], "branch", branch["source_by_live_turn"]
    )
    for key, value in (
        ("role", "speaker_0"),
        ("game_turn", 0),
        ("prompt_sha256", ledger["turns"][0]["prompt_sha256"]),
        ("usd", "0"),
        ("ticket_sha256", ledger["turns"][0]["ticket_sha256"]),
        ("started_utc", ledger["turns"][-1]["ended_utc"]),
    ):
        bad = deepcopy(ledger)
        bad["turns"][-1][key] = value
        with pytest.raises(e.Invalid):
            bill.settled(bad, rows)
    bad = deepcopy(ledger)
    bad["turns"].pop()
    with pytest.raises(e.Invalid, match="one charge"):
        bill.settled(bad, rows)
    trace = model_spans.export(ledger, good)
    group = trace["resourceSpans"][0]["scopeSpans"][0]["spans"]
    paid = [s for s in group if s.get("parentSpanId")]
    assert len(paid) == 51
    assert all(
        s["traceId"] == group[0]["traceId"] and s["parentSpanId"] == group[0]["spanId"]
        for s in paid
    )
    attr = {kv["key"]: kv["value"] for kv in paid[-1]["attributes"]}
    assert attr["seatlab.role"] == {"stringValue": "listener_0"} and attr[
        "seatlab.game_turn"
    ] == {"intValue": "3"}
    assert (
        int(paid[-1]["startTimeUnixNano"])
        == bill.micros(ledger["turns"][-1]["started_utc"]) * 1000
    )


def test_same_score_does_not_imply_the_same_actor_observation(monkeypatch):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    visible = sample("speaker-listener-message")
    hidden = sample("speaker-listener-neither")
    a = turn_diff.difference(visible[1]["episode"], visible[2], "listener_0")
    b = turn_diff.difference(hidden[1]["episode"], hidden[2], "listener_0")
    assert a["first_changed_input"] == 1 and a["first_changed_action"] is None
    assert a["rows"][0]["fields"] == [
        {"field": "observation.delivered_symbol", "original": 2, "branch": 0}
    ]
    assert b["changed_actor_inputs"] == 0 and b["new_calls"] == 0 and b["rows"] == []
