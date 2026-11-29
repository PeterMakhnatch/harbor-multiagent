import copy
import json
import struct
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import aec_games as games, aec_session as session

FIXTURE = Path(games.__file__).parent / "fixtures" / "aec-board.json"


def test_visible_packets_do_not_depend_on_the_fields_that_are_withheld():
    f = struct.pack("<8f", 0, 0, -0.25, 0.5, 0.5, 0.25, 1, -1)

    def encoded(symbol: int, reward: float, profile: str):
        raw = {
            "f32le": (
                f + struct.pack("<3f", *(int(i == symbol) for i in range(3)))
            ).hex()
        }
        return games.wire(
            games.actor(games.MPE, profile, "listener_0", raw, reward, False)[0]
        )

    assert encoded(2, -2, "neither") == encoded(0, -0.3125, "neither")
    assert (
        encoded(2, -2, "reward")
        == encoded(0, -2, "reward")
        != encoded(0, -0.3125, "reward")
    )
    assert (
        encoded(2, -2, "message")
        == encoded(2, -0.3125, "message")
        != encoded(0, -0.3125, "message")
    )


def test_receiving_another_seats_ack_or_an_unoffered_action_is_not_success():
    wire = b'{"legal_actions":[3,5]}'
    for choice, ack in (
        (3, games.digest(b"other frame")),
        (4, games.digest(wire)),
        (True, games.digest(wire)),
    ):
        with pytest.raises(e.Invalid):
            games.action_reply(
                json.dumps({"action": choice, "input_sha256": ack}), wire, [3, 5]
            )


def test_stock_board_accepts_native_returns_but_not_a_modified_reward_or_score():
    pytest.importorskip("pettingzoo.classic.tictactoe_v3")
    data = json.loads(FIXTURE.read_bytes())
    received, frame = session.replay(data, inspect_turn=1)
    assert received["returns"] == {"player_1": 1.0, "player_2": -1.0}
    assert (
        frame is not None
        and frame["seat"] == "player_2"
        and set(frame["observation"]) == {"board"}
        and frame["legal_actions"] == list(range(1, 9))
    )
    for change in (
        "reward",
        "early_stop",
        "previous_reward",
        "ack",
        "version",
        "phantom",
        "win",
    ):
        damaged = copy.deepcopy(data)
        if change == "reward":
            damaged["turns"][0]["native_rewards"]["player_1"] = 0.75
        elif change == "early_stop":
            damaged["turns"].pop()
        elif change == "previous_reward":
            damaged["turns"][-1]["previous_reward"] = 0.0
        elif change == "ack":
            damaged["turns"][1]["input_sha256"] = damaged["turns"][0]["input_sha256"]
        elif change == "version":
            damaged["versions"]["pettingzoo"] = "other"
        elif change == "phantom":
            damaged["turns"].append(damaged["turns"][-1])
        else:
            damaged["returns"]["player_2"] = 1.0
        with pytest.raises(e.Invalid):
            session.replay(damaged)
    with pytest.raises(e.Invalid, match="retired"):
        session.replay(data, inspect_turn=len(data["turns"]) - 1)
