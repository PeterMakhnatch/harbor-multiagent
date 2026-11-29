import argparse
import math
import sys
from hashlib import sha256
from importlib import import_module, metadata
from pathlib import Path
from typing import Any

from ... import native_evidence as e
from . import mpe_panel as result
from .panel import packet


class _GoalDraw:
    def __init__(self, rng: Any, goal: int):
        self.rng, self.goal = rng, goal
        self.goals = self.positions = 0

    def integers(self, count: int) -> int:
        if self.goals or self.positions or count != 3:
            raise ValueError("unexpected goal sampling in the upstream reset")
        self.rng.integers(count)
        self.goals += 1
        return self.goal

    def uniform(self, low: int, high: int, size: int) -> Any:
        if self.goals != 1 or self.positions >= 5 or (low, high, size) != (-1, 1, 2):
            raise ValueError(
                "unexpected physical layout sampling in the upstream reset"
            )
        self.positions += 1
        return self.rng.uniform(low, high, size)


def _view(game: Any, role: str, width: int) -> str:
    v = game.observe(role)
    if v.shape != (width,) or v.dtype.name != "float32":
        raise ValueError("stock observation width or precision changed")
    return v.astype("<f4", copy=False).tobytes().hex()


def _cycle(game: Any, symbol: int, move: int, terminal: bool) -> None:
    for role, action in zip(result.ROLES, (symbol, move), strict=True):
        if game.agent_selection != role:
            raise ValueError("unexpected upstream turn order")
        game.step(action)
    if any(game.terminations.values()) or set(game.truncations.values()) != {terminal}:
        raise ValueError("unexpected upstream episode boundary")


def reset_layout(game: Any, rng_factory: Any, seed: int, target: int | None) -> None:
    game.reset(seed=seed)
    if target is not None:
        draws = _GoalDraw(rng_factory(seed)[0], target)
        game.scenario.reset_world(game.world, draws)
        if (draws.goals, draws.positions) != (1, 5):
            raise ValueError("matched goal reset did not consume the native draws")


def _rollout(
    game: Any, rng_factory: Any, seed: int, target: int | None, symbol: int, move: int
) -> tuple[str, str, str]:
    reset_layout(game, rng_factory, seed, target)
    sender = _view(game, result.ROLES[0], 3)
    _cycle(game, symbol, 0, False)
    receiver = _view(game, result.ROLES[1], 11)
    _cycle(game, symbol, move, False)
    _cycle(game, symbol, 0, True)
    reward = float(game.rewards[result.ROLES[1]])
    if reward != game.rewards[result.ROLES[0]] or not math.isfinite(reward):
        raise ValueError("upstream shared reward mismatch")
    return sender, receiver, reward.hex()


def _row(game: Any, rng: Any, seed: int, target: int | None) -> e.Record:
    senders = set()
    views, rewards = [], []
    for symbol in range(3):
        group = [_rollout(game, rng, seed, target, symbol, move) for move in range(5)]
        senders.update(s for s, _, _ in group)
        seen = {v for _, v, _ in group}
        if len(seen) != 1:
            raise ValueError("the listener saw different inputs before committing")
        views.append(seen.pop())
        rewards.append([r for _, _, r in group])
    if len(senders) != 1:
        raise ValueError("upstream seeded resets did not preserve the speaker input")
    sender = senders.pop()
    goal = result.COLORS.index(sender)
    if target is not None and goal != target:
        raise ValueError("matched reset did not produce the requested goal color")
    return {
        "seed": seed,
        "reset": "natural" if target is None else "matched",
        "goal": goal,
        "sender": sender,
        "views": views,
        "rewards": rewards,
    }


def runtime() -> tuple[dict[str, str], dict[str, str]]:
    versions = {
        n: metadata.version(n) for n in (*result.GAME_VERSIONS, "gymnasium", "numpy")
    }
    if any(versions[k] != v for k, v in result.GAME_VERSIONS.items()):
        raise ValueError("install the pinned optional speaker-listener packages")
    dist = metadata.distribution("mpe2")
    pins = {
        name: sha256(Path(str(dist.locate_file(name))).read_bytes()).hexdigest()
        for name in result.PINS
    }
    if pins != result.PINS:
        raise ValueError("upstream game source differs from the verified version")
    return versions, pins


def open_game(cycles: int) -> Any:
    game = import_module("mpe2.simple_speaker_listener_v4").raw_env(
        max_cycles=cycles, continuous_actions=False, render_mode=None
    )
    if tuple(game.possible_agents) != result.ROLES or [
        int(game.action_space(s).n) for s in result.ROLES
    ] != [3, 5]:
        game.close()
        raise ValueError("unexpected native agents or legal actions")
    return game


def capture(seeds: list[int]) -> e.Record:
    result.check_seeds(seeds)
    versions, pins = runtime()
    game = open_game(3)
    try:
        rng = import_module("gymnasium.utils.seeding").np_random
        rows = [
            _row(game, rng, seed, target)
            for seed in seeds
            for target in (None, 0, 1, 2)
        ]
    finally:
        game.close()
    data = {
        "schema": result.SCHEMA,
        "versions": versions,
        "source_sha256": pins,
        "seeds": seeds,
        "rows": rows,
    }
    result.panels(data)
    return data


def main() -> int:
    p = argparse.ArgumentParser(
        description="Capture all five native listener moves in a three-cycle Farama control. Optional game installation; never calls a model."
    )
    p.add_argument("--first-seed", type=int, default=0)
    p.add_argument("--layouts", type=int, default=24)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        if not 1 <= a.layouts <= 64:
            raise ValueError("use 1 to 64 layouts")
        data = capture(list(range(a.first_seed, a.first_seed + a.layouts)))
        raw = packet(data) + b"\n"
        with a.out.open("xb") as f:
            f.write(raw)
        print(
            f"{len(data['rows']) * 15} native three-cycle rollouts; sha256:{sha256(raw).hexdigest()}"
        )
        return 0
    except (
        ImportError,
        metadata.PackageNotFoundError,
        ValueError,
        OSError,
        e.Invalid,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
