import math
import struct
from hashlib import sha256
from importlib import import_module, metadata
from typing import Any

from ... import native_evidence as e
from . import mpe_feedback as feedback, mpe_panel, panel

MPE = "speaker-listener"
BOARD = "tic-tac-toe"
ROLES = {MPE: mpe_panel.ROLES, BOARD: ("player_1", "player_2")}
GAME_NAMES = {MPE: "simple_speaker_listener_v4", BOARD: "tictactoe_v3"}
PROFILES = {MPE: feedback.MODES, BOARD: ("board",)}
MAX_STEPS = {MPE: 2 * feedback.CYCLES + 2, BOARD: 11}
SCHEMA = "seatlab.aec-actor/v1"


def digest(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


def configuration(game: str, profile: str, seed: int) -> None:
    e.require(
        type(game) is str
        and game in ROLES
        and type(profile) is str
        and profile in PROFILES[game],
        "unknown game or actor interface",
    )
    e.require(
        type(seed) is int and 0 <= seed < 2**31,
        "seed must be a nonnegative 31-bit integer",
    )


def native(game: str) -> tuple[Any, e.Record]:
    if game == MPE:
        module = import_module("mpe2.simple_speaker_listener_v4")
        env = module.env(
            max_cycles=feedback.CYCLES, continuous_actions=False, render_mode=None
        )
        packages = ("mpe2", "pettingzoo", "gymnasium", "numpy")
    elif game == BOARD:
        env = import_module("pettingzoo.classic.tictactoe_v3").env(render_mode=None)
        packages = ("pettingzoo", "gymnasium", "numpy")
    else:
        raise e.Invalid("unsupported game")
    try:
        versions = {k: metadata.version(k) for k in packages}
        e.require(
            env.metadata["name"] == GAME_NAMES[game]
            and tuple(env.possible_agents) == ROLES[game],
            "native game or seat order differs",
        )
        return env, versions
    except BaseException:
        env.close()
        raise


def encode_observation(game: str, role: str, obs: Any) -> e.Record:
    if game == MPE:
        n = 3 if role == ROLES[MPE][0] else 11
        e.require(
            obs.shape == (n,) and str(obs.dtype) == "float32",
            "native role vector differs",
        )
        body = obs.astype("<f4", copy=False).tobytes()
        return {"f32le": body.hex()}
    e.require(
        isinstance(obs, dict) and set(obs) == {"observation", "action_mask"},
        "native board fields differ",
    )
    cells, mask = obs["observation"], obs["action_mask"]
    e.require(
        cells.shape == (3, 3, 2)
        and mask.shape == (9,)
        and str(cells.dtype) == str(mask.dtype) == "int8",
        "native board shape differs",
    )
    data = cells.tobytes()
    allowed = mask.tobytes()
    e.require(
        set(data) <= {0, 1} and set(allowed) <= {0, 1},
        "native board contains a non-binary value",
    )
    return {"cells": data.hex(), "mask": allowed.hex()}


def actor(
    game: str, profile: str, role: str, raw: e.Record, reward: float, first: bool
) -> tuple[e.Record, list[int]]:
    if game == MPE:
        body = bytes.fromhex(raw["f32le"])
        if role == ROLES[MPE][0]:
            e.require(
                body.hex() in mpe_panel.COLORS,
                "stock speaker did not receive a landmark color",
            )
            obs: e.Record = {"landmark_color": list(struct.unpack("<3f", body))}
            choices = list(range(3))
        else:
            obs = feedback.seat_frame(body, reward, profile, first_turn=first).fields()
            choices = list(range(5))
    else:
        visible = bytes.fromhex(raw["cells"])
        obs = {
            "board": [
                [[visible[6 * i + 2 * j], visible[6 * i + 2 * j + 1]] for j in range(3)]
                for i in range(3)
            ]
        }
        choices = [i for i, a in enumerate(bytes.fromhex(raw["mask"])) if a]
    e.require(bool(choices), "no legal action on a live turn")
    return {
        "schema": SCHEMA,
        "game": GAME_NAMES[game],
        "seat": role,
        "observation": obs,
        "legal_actions": choices,
    }, choices


def native_rewards(rewards: e.Record, roles: tuple[str, str]) -> dict[str, float]:
    e.require(
        set(rewards) == set(roles)
        and all(math.isfinite(float(x)) for x in rewards.values()),
        "missing or nonfinite native seat reward",
    )
    return {k: float(rewards[k]) for k in roles}


def action_reply(reply: str, wire: bytes, choices: list[int]) -> tuple[int, str]:
    obj = e.strict_object(reply.encode("utf-8"), "command seat action")
    ack = digest(wire)
    e.require(
        obj.keys() == {"action", "input_sha256"}
        and type(obj["action"]) is int
        and obj["action"] in choices
        and obj["input_sha256"] == ack,
        "seat must acknowledge its exact input and return a legal action",
    )
    return obj["action"], ack


def wire(frame: e.Record) -> bytes:
    return panel.packet(frame)
