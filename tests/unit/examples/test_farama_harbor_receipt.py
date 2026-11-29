import copy
import json
import threading
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_games as games,
    aec_pack as pack,
    aec_receipt as receipts,
)
from examples.seatlab.handoff_channel.farama_runtime.world import Handoff

SAMPLES = Path(games.__file__).parent / "fixtures" / "farama-harbor"


def test_private_seat_receipt_can_be_retried_but_cannot_commit_a_later_move():
    a, b = games.ROLES[games.BOARD]
    w = Handoff((a, b))
    calls = []
    wire = b'{"legal_actions":[4,5]}'

    def run():
        calls.append(w.choose(0, a, wire, [4, 5]))
        calls.append(w.choose(1, b, wire, [4, 5]))
        w.finish("closed")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    o = w.request(a, {"op": "observe"})
    assert o == {"status": "your_turn", "turn": 0, "prompt": wire.decode()}
    action = {"op": "act", "turn": 0, "action": 4, "input_sha256": games.digest(wire)}
    with pytest.raises(ValueError):
        w.request(b, action)
    with pytest.raises(ValueError):
        w.request(a, {**action, "action": 9})
    assert w.request(a, action) == {"status": "accepted", "turn": 0}
    assert w.request(b, {"op": "observe"}) == o
    assert w.request(a, action) == {"status": "accepted", "turn": 0}
    with pytest.raises(ValueError):
        w.request(a, {**action, "action": 5})
    assert w.request(b, {**action, "action": 5}) == {"status": "accepted", "turn": 0}
    thread.join(5)
    assert not thread.is_alive() and calls == [
        (4, games.digest(wire)),
        (5, games.digest(wire)),
    ]
    assert w.request(a, {"op": "observe"}) == {"status": "closed"}


def test_native_job_rejects_a_task_whose_role_instructions_changed(tmp_path):
    t = tmp_path / "board"
    pin = pack.export(t, games.BOARD, "board", 1204)
    assert pack.registered(t) == (
        {"game": games.BOARD, "profile": "board", "seed": 1204},
        pin,
    )
    assert [p["seat"] for p in pack.job(t, tmp_path / "jobs")["participants"]] == list(
        games.ROLES[games.BOARD]
    )
    (t / "instructions/player_1.md").write_text("different rules")
    with pytest.raises(e.Invalid, match="different registered task source"):
        pack.job(t, tmp_path / "jobs")


def test_a_new_receipt_pin_cannot_reverse_a_native_board_outcome():
    pytest.importorskip("pettingzoo.classic.tictactoe_v3")
    name = "tic-tac-toe-board-1204.json"
    doc = json.loads((SAMPLES / name).read_bytes())
    pin = json.loads((SAMPLES / "pins.json").read_bytes())[name]
    result = receipts.verify(doc, pin)
    assert result["reward"] == 1.0 and result["returns"] == {
        "player_1": 1.0,
        "player_2": -1.0,
    }
    bad = copy.deepcopy(doc)
    bad["grade"]["reward"] = 0.0
    bad["source_sha256"]["grade"] = receipts.signature(bad["grade"])
    bad["source_sha256"]["reward"] = games.digest(b"0.0\n")
    with pytest.raises(e.Invalid, match="portable replay differs"):
        receipts.verify(bad, receipts.signature(bad))
