import math
import struct
from dataclasses import dataclass

from ... import native_evidence as e
from . import (
    aec_games as games,
    aec_reference,
    mpe_feedback as feedback,
    navigation_world as w,
)

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Trail:
    landmarks: tuple[Point, ...]
    target: int
    positions: tuple[Point, ...]
    moves: tuple[int, ...]
    received: tuple[int | None, ...]
    terminal_distance: float
    reached: bool


def trace(proof: e.Record) -> Trail:
    episode = proof["episode"]
    game = episode["game"]
    profile = episode["profile"]
    seed = episode["seed"]
    games.configuration(game, profile, seed)
    e.require(
        game == games.MPE and profile == "message",
        "navigation plot needs the stock game and the message-only interface",
    )
    env, versions = games.native(game)
    target = None
    landmarks: tuple[Point, ...] = ()
    positions = []
    actions = []
    received = []
    try:
        e.require(
            e.same(versions, episode["versions"])
            and len(episode["turns"]) == games.MAX_STEPS[game],
            "missing callbacks or different native game versions",
        )
        env.reset(seed=seed)
        for row in episode["turns"]:
            seat = row["seat"]
            e.require(
                env.agents and env.agent_selection == seat,
                "drawn role is not the native active role",
            )
            obs, reward, term, trunc, _ = env.last()
            raw = games.encode_observation(game, seat, obs)
            e.require(
                games.digest(games.wire(raw)) == row["observation_sha256"]
                and row["terminated"] == bool(term)
                and row["truncated"] == bool(trunc),
                "drawn observation is not the native recorded observation",
            )
            act = row["action"]
            dead = bool(term or trunc)
            e.require((act is None) == dead, "native retirement or game action differs")
            if seat == w.SPEAKER and not dead:
                frame, _ = games.actor(
                    game, profile, seat, raw, float(reward), not positions
                )
                g = aec_reference.choose(frame)
                e.require(target in (None, g), "the designated landmark changed")
                target = g
            if seat == w.LISTENER:
                v = struct.unpack("<11f", bytes.fromhex(raw["f32le"]))
                rel = tuple(zip(v[2:8:2], v[3:8:2], strict=True))
                if target is None:
                    raise e.Invalid("speaker target not yet available to offline reviewer")
                landmarks = landmarks or rel
                px, py = (
                    landmarks[target][0] - rel[target][0],
                    landmarks[target][1] - rel[target][1],
                )
                e.require(
                    all(
                        math.isclose(x - px, dx, abs_tol=1e-6, rel_tol=1e-6)
                        and math.isclose(y - py, dy, abs_tol=1e-6, rel_tol=1e-6)
                        for (x, y), (dx, dy) in zip(landmarks, rel, strict=True)
                    ),
                    "landmarks do not agree on the coordinate frame",
                )
                positions.append((px, py))
                if not dead:
                    f = feedback.seat_frame(
                        bytes.fromhex(raw["f32le"]),
                        float(reward),
                        profile,
                        first_turn=not actions,
                    )
                    received.append(f.symbol)
                    actions.append(act)
            env.step(act)
        e.require(
            not env.agents
            and target is not None
            and len(actions) == feedback.CYCLES
            and len(positions) == len(actions) + 1,
            "map has no verified endpoint",
        )
        assert target is not None
        distance = math.dist(positions[-1], landmarks[target])
        terminal = proof["grade"]["native_terminal"][w.LISTENER]
        hit = proof["grade"]["within_target_radius"]
        e.require(
            math.isclose(distance * distance, -terminal, abs_tol=2e-7, rel_tol=1e-6)
            and type(hit) is bool
            and (distance <= 0.1) == hit,
            "plotted endpoint disagrees with the native target check",
        )
        return Trail(
            landmarks,
            target,
            tuple(positions),
            tuple(actions),
            tuple(received),
            distance,
            hit,
        )
    finally:
        env.close()
