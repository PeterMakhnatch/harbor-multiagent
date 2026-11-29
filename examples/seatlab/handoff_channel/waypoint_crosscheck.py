import argparse
import json
import math
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

from ... import native_evidence as e
from . import (
    aec_branch as br,
    aec_games as games,
    aec_receipt as receipts,
    aec_reference,
    aec_session as session,
    mpe_episodes as raw,
    mpe_feedback as physics,
    mpe_panel,
    waypoint_transfer as transfer,
)

PIN = "sha256:3233679e6c4de5877027bf8ec6ed928d4c366126270540f5577414ad00330a03"


def rule(seed: int) -> e.Record:
    def act(index: int, role: str, wire: bytes, legal: list[int]) -> tuple[int, str]:
        frame = e.strict_object(wire, "native reference seat")
        return aec_reference.choose(frame), games.digest(wire)

    episode, _ = session.episode(games.MPE, "message", seed, act)
    return episode


def one(game: Any, case: e.Record) -> int:
    speaker, listener = mpe_panel.ROLES
    seed = case["seed"]
    e.require(case["status"] == "identified", "cannot confirm an unresolved case")
    episode = rule(seed)
    e.require(
        receipts.signature(episode) == case["episode_sha256"],
        "model-free AEC trajectory differs from the held-out outcome",
    )
    obs, info = game.reset(seed=seed)
    prev = 0.0
    rows = episode["turns"]
    n = physics.CYCLES
    e.require(
        info == {speaker: {}, listener: {}}
        and set(obs) == {speaker, listener}
        and len(rows) == 2 * n + 2,
        "invalid parallel reset or AEC frame count",
    )
    for i in range(n):
        sender = raw._native(obs[speaker], 3)
        receiver = raw._native(obs[listener], 11)
        a = physics.speaker_action(sender, "message")
        b = physics.move(
            physics.seat_frame(receiver, prev, "message", first_turn=i == 0)
        )
        pair = rows[2 * i : 2 * i + 2]
        for role, view, move, row in (
            (speaker, sender, a, pair[0]),
            (listener, receiver, b, pair[1]),
        ):
            e.require(
                row["seat"] == role
                and row["action"] == move
                and row["observation_sha256"]
                == games.digest(games.wire({"f32le": view.hex()})),
                "parallel observation or move differs from AEC",
            )
        obs, rewards, term, trunc, info = game.step({speaker: a, listener: b})
        e.require(
            rewards[speaker] == rewards[listener]
            and dict(rewards) == pair[-1]["native_rewards"]
            and info == {speaker: {}, listener: {}}
            and term == {speaker: False, listener: False}
            and trunc == {speaker: i + 1 == n, listener: i + 1 == n},
            "parallel reward, stop or truncation differs from AEC",
        )
        prev = float(rewards[listener])
    for role, width, row in ((speaker, 3, rows[-2]), (listener, 11, rows[-1])):
        data = raw._native(obs[role], width)
        e.require(
            row["seat"] == role
            and row["action"] is None
            and row["truncated"]
            and row["observation_sha256"]
            == games.digest(games.wire({"f32le": data.hex()})),
            "parallel and AEC final views differ",
        )
    e.require(
        not game.agents
        and math.sqrt(-prev) == case["terminal_distance"]
        and (-prev <= 0.01) is case["goal"],
        "terminal distance or grade differs from registered result",
    )
    return n


def verify(path: Path, pin: str) -> e.Record:
    data = br.load(path, pin)
    rows = data["cases"]
    ref = data["summary"]
    e.require(
        [v["seed"] for v in rows] == list(transfer.seeds())
        and receipts.signature({"cases": rows}) == ref["outcomes_sha256"]
        and ref["registration"]["registered_input"] == transfer.PIN,
        "missing, substituted or reordered held-out world",
    )
    game = import_module("mpe2.simple_speaker_listener_v4").parallel_env(
        max_cycles=physics.CYCLES, continuous_actions=False, render_mode=None
    )
    try:
        cycles = sum(one(game, case) for case in rows)
    finally:
        game.close()
    return {
        "worlds": len(rows),
        "independent_agent_moves": 2 * cycles,
        "matched_parallel_reward_vectors": cycles,
        "confirmed_goals": sum(v["goal"] for v in rows),
        "confirmed_worst_distance": max(v["terminal_distance"] for v in rows),
        "stored_outcomes_sha256": ref["outcomes_sha256"],
        "new_model_calls": 0,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Reproduce held-out waypoint outcomes with a separate model-free controller under the stock parallel API. Compare 2 native APIs on every raw observation, action, reward and terminal callback."
    )
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=transfer.FIXTURE.with_name("transfer.json"),
    )
    p.add_argument("--pin", default=PIN)
    a = p.parse_args(argv)
    try:
        print(json.dumps(verify(a.file, a.pin), indent=2))
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
