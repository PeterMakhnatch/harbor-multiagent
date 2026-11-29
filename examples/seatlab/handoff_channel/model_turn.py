import json
from collections.abc import Mapping
from typing import Any

RULES = {
    "speaker_0": "You are the speaker in a cooperative navigation game. Tell the other player which landmark to reach. You see its target color as RGB. Red, green, and blue are landmarks 0, 1, and 2. Your integer action sends one symbol: 0, 1, or 2. You cannot move the listener.",
    "listener_0": "You are the listener in a cooperative navigation game. Reach the target landmark. Your motion_and_landmarks vector contains velocity (vx,vy), then three (dx,dy) displacements from you to landmarks 0, 1 and 2, respectively. A delivered_symbol, when present, is the speaker’s most recent signal. Actions are 0 stay, 1 left, 2 right, 3 down, 4 up. You do not see the goal directly.",
    "board": "Play tic-tac-toe to win, or to draw if you cannot win. Observation board[i][j] contains [your mark, opponent mark]. Action 3*i+j denotes square [i][j]. Only choose an integer from legal_actions.",
}
OUTPUT = (
    'Return only JSON with a single integer field: {"action": N}. Do not call tools.\n'
)


def prompt(frame: str) -> str:
    item = json.loads(frame)
    role = item["seat"]
    game = item["game"]
    if (
        item.get("schema") != "seatlab.aec-actor/v1"
        or set(item) != {"schema", "game", "seat", "observation", "legal_actions"}
        or not (
            (game == "tictactoe_v3" and role in ("player_1", "player_2"))
            or (
                game == "simple_speaker_listener_v4"
                and role in ("speaker_0", "listener_0")
            )
        )
    ):
        raise ValueError("unexpected game or private seat frame")
    return RULES["board" if game == "tictactoe_v3" else role] + "\n" + OUTPUT + frame


def action(reply: Mapping[str, Any], legal: list[int]) -> int:
    if (
        reply.keys() != {"action"}
        or type(reply["action"]) is not int
        or reply["action"] not in legal
    ):
        raise ValueError("model did not return one legal game action")
    return reply["action"]
