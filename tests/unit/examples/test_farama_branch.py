import json
from copy import deepcopy
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_branch as branch,
    aec_games as games,
    aec_receipt as receipts,
    branch_game,
    branch_matrix as matrix,
)
from examples.seatlab.handoff_channel.farama_runtime import tape_player

HERE = Path(games.__file__).parent / "fixtures" / "farama-harbor"


def source(name):
    pins = json.loads((HERE / "pins.json").read_bytes())
    pin = pins[name]
    file = HERE / name
    return branch.source(branch.load(file, pin), pin), pin, file


def test_silent_receiver_does_not_inherit_a_private_change_to_another_role(monkeypatch):
    pytest.importorskip("mpe2")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    base, pin, _ = source("speaker-listener-neither-1000.json")
    role, peer = games.ROLES[games.MPE]
    new = (base["turns"][0]["action"] + 1) % 3

    def forbidden(*args):
        pytest.fail("a silent receiver cannot observe the altered message")

    frame = branch.build(
        base, pin, branch.Edit(0, role, new, "same-frame"), forbidden, 0
    )
    assert frame["source_by_live_turn"] == ["changed_action"] + 49 * [
        "recorded_response"
    ]
    assert frame["episode"]["returns"] == base["returns"]
    agent = matrix.Count(matrix.authority(games.MPE, "reference-function"))
    history = branch.build(
        base, pin, branch.Edit(0, role, new, "same-history"), agent, 24
    )
    out = branch.verify(base, pin, history, receipts.signature(history))
    assert out["new_calls_by_seat"] == {role: 24, peer: 0}
    assert history["episode"] == frame["episode"]
    assert agent.total == 24


def test_a_different_first_move_can_change_the_winner_and_the_game_length(
    monkeypatch, tmp_path
):
    pytest.importorskip("pettingzoo.classic.tictactoe_v3")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    base, pin, path = source("tic-tac-toe-board-1000.json")
    role = games.ROLES[games.BOARD][0]
    edit = branch.Edit(0, role, 7, "same-history")
    data = branch.build(
        base, pin, edit, matrix.authority(games.BOARD, "reference-function"), 9
    )
    out = branch.verify(base, pin, data, receipts.signature(data))
    assert out["base_returns"][role] == 1 and out["branch_returns"][role] == -1
    assert sum(out["branch_actions_by_seat"].values()) == 8
    assert sum(out["base_actions_by_seat"].values()) == 7
    fake = deepcopy(data)
    fake["source_by_live_turn"][-1] = "recorded_response"
    with pytest.raises(e.Invalid):
        branch.verify(base, pin, fake, receipts.signature(fake))
    result = tmp_path / "too-few-calls.json"
    assert (
        branch_game.main(
            [
                "run",
                str(path),
                "--base-pin",
                pin,
                "--turn",
                "0",
                "--seat",
                role,
                "--action",
                "7",
                "--max-calls",
                "0",
                "--reference",
                "--out",
                str(result),
            ]
        )
        == 2
    )
    assert not result.exists()
    with pytest.raises(e.Invalid):
        branch.plan(base, branch.Edit(6, role, 3, "fresh-suffix"))


def test_recorded_player_refuses_a_different_frame_before_sending_any_action():
    role = "player_1"
    frame = {"seat": role, "legal_actions": [2, 3]}
    text = games.wire(frame).decode()
    pin = games.digest(text.encode())
    live = {"status": "your_turn", "turn": 0, "prompt": text}
    seen = []

    def send(turn, action):
        seen.append((turn["turn"], action))

    replies = iter([live, {"status": "closed"}])
    assert tape_player.play(role, [[pin, 2]], lambda: next(replies), send) == {
        "role": role,
        "submitted": 1,
        "closed": True,
    }
    assert seen == [(0, 2)]
    with pytest.raises(ValueError, match="differs"):
        tape_player.play(role, [["bad", 3]], lambda: live, send)
    with pytest.raises(ValueError, match="ended"):
        tape_player.play(role, [[pin, 3]], lambda: live, send)
    with pytest.raises(ValueError, match="early"):
        tape_player.play(role, [[pin, 3]], lambda: {"status": "closed"}, send)
    assert seen == [(0, 2), (0, 3)]
