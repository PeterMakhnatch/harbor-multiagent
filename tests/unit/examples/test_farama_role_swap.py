import json
from copy import deepcopy
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_branch as branch,
    aec_receipt as receipts,
    game_report,
    role_swap as swap,
)

ROOT = Path(swap.__file__).parent / "fixtures" / "role-swap"


def source(cell):
    study = branch.load(game_report.ROOT / "study.json", game_report.BUNDLED_PIN)
    pin = study["files"][cell]["original"]
    return branch.load(game_report.ROOT / cell / "original.json", pin), pin


def test_different_board_stops_before_inventing_an_opponent_move():
    pytest.importorskip("pettingzoo.classic.tictactoe_v3")
    orig, pin = source("tic-tac-toe-board")
    changed = swap.substitute(orig, pin, "player_1", swap.fixed_reference)
    assert (
        changed["status"] == "new_held_response_required"
        and changed["episode"] is None
        and changed["replacement_grade"] is None
    )
    assert (
        changed["blocked"]["role"] == "player_2"
        and changed["blocked"]["reason"] == "private_input_changed"
        and changed["blocked"]["changed_fields"]
        == ["observation.board", "legal_actions"]
    )
    assert changed["matched_held_inputs"] == 0 and len(changed["decision_lineage"]) == 1
    bad = deepcopy(changed)
    bad["replacement_grade"] = 0
    bad["blocked"] = None
    with pytest.raises(e.Invalid, match="role attribution"):
        swap.verify(orig, pin, bad, receipts.signature(bad))


def test_local_role_swap_leaves_the_recorded_teammate_intact(monkeypatch):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    orig, pin = source("speaker-listener-message")
    v = swap.substitute(orig, pin, "listener_0", swap.fixed_reference)
    assert (
        v["status"] == "complete"
        and v["matched_held_inputs"] == 25
        and v["replacement_grade"] > v["original_grade"]
    )
    pub = json.loads(
        (ROOT / "speaker-listener-message-listener_0.native.json").read_bytes()
    )
    assert (
        v["episode"] == pub["episode"]
        and pub["grade"]["within_target_radius"] is True
        and orig["grade"]["within_target_radius"] is False
    )
    old = [
        (d["input_sha256"], d["action"])
        for d in orig["episode"]["turns"]
        if d["seat"] == "speaker_0" and d["action"] is not None
    ]
    kept = [
        (d["input_sha256"], d["action"])
        for d in v["decision_lineage"]
        if d["source"] == "held_recording"
    ]
    assert kept == old
