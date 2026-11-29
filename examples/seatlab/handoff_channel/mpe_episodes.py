import argparse
import sys
from hashlib import sha256
from importlib import import_module, metadata
from pathlib import Path
from typing import Any

from ... import native_evidence as e
from . import mpe_capture as capture, mpe_feedback as policy, mpe_panel, panel


def _native(obs: Any, n: int) -> bytes:
    if obs.shape != (n,) or obs.dtype.name != "float32":
        raise ValueError("unexpected PettingZoo actor observation")
    return obs.astype("<f4", copy=False).tobytes()


def episode(game: Any, rng: Any, seed: int, goal: int, mode: str) -> e.Record:
    capture.reset_layout(game, rng, seed, goal)
    symbols, actions = [], []
    bodies, feedback = bytearray(), bytearray()
    senders = set()
    speaker, listener = mpe_panel.ROLES
    for tick in range(policy.CYCLES):
        if game.agent_selection != speaker:
            raise ValueError("expected the speaker turn")
        obs, reward_s, done, truncated, info = game.last()
        if done or truncated or info:
            raise ValueError("unexpected speaker transition")
        sender = _native(obs, 3)
        senders.add(sender)
        sym = policy.speaker_action(sender, mode)
        game.step(sym)
        if game.agent_selection != listener:
            raise ValueError("expected the listener turn")
        obs, reward, done, truncated, info = game.last()
        if done or truncated or info or reward != reward_s:
            raise ValueError("unexpected listener transition or non-shared reward")
        body = _native(obs, 11)
        action = policy.move(
            policy.seat_frame(body, float(reward), mode, first_turn=tick == 0)
        )
        symbols.append(str(sym))
        actions.append(str(action))
        bodies.extend(body)
        feedback.extend(policy.AMOUNT.pack(float(reward)))
        game.step(action)
    if (
        any(game.terminations.values())
        or not all(game.truncations.values())
        or game.rewards[speaker] != game.rewards[listener]
    ):
        raise ValueError("stock episode did not complete all 25 cycles")
    bodies.extend(_native(game.observe(listener), 11))
    feedback.extend(policy.AMOUNT.pack(float(game.rewards[listener])))
    if len(senders) != 1:
        raise ValueError("speaker goal changed mid-episode")
    return {
        "seed": seed,
        "goal": goal,
        "arm": mode,
        "speaker": senders.pop().hex(),
        "signals": "".join(symbols),
        "moves": "".join(actions),
        "listener_f32le": bodies.hex(),
        "reward_f64le": feedback.hex(),
    }


def run(seeds: list[int]) -> e.Record:
    mpe_panel.check_seeds(seeds)
    versions, pins = capture.runtime()
    game = capture.open_game(policy.CYCLES)
    try:
        rng = import_module("gymnasium.utils.seeding").np_random
        rows = [
            episode(game, rng, seed, g, mode)
            for seed in seeds
            for g in range(3)
            for mode in policy.MODES
        ]
    finally:
        game.close()
    return {
        "schema": policy.SCHEMA,
        "seeds": seeds,
        "cycles": policy.CYCLES,
        "versions": versions,
        "source_sha256": pins,
        "episodes": rows,
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Run actual 25-cycle PettingZoo teams with or without intermediate rewards. Uses no model or external service."
    )
    p.add_argument("--first-seed", type=int, default=policy.SEEDS[0])
    p.add_argument("--layouts", type=int, default=len(policy.SEEDS))
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        if not 1 <= a.layouts <= 64:
            raise ValueError("use 1 to 64 layouts")
        data = run(list(range(a.first_seed, a.first_seed + a.layouts)))
        raw = panel.packet(data) + b"\n"
        with a.out.open("xb") as f:
            f.write(raw)
        print(
            f"{len(data['episodes'])} full stock episodes, {policy.CYCLES} cycles each; sha256:{sha256(raw).hexdigest()}"
        )
        return 0
    except (
        metadata.PackageNotFoundError,
        ImportError,
        ValueError,
        OSError,
        e.Invalid,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
