import math
from collections.abc import Callable

from ... import native_evidence as e
from . import aec_games as games

SCHEMA = "seatlab.aec-command-episode/v1"
Choose = Callable[[int, str, bytes, list[int]], tuple[int, str]]


def episode(
    game: str,
    profile: str,
    seed: int,
    choose: Choose,
    *,
    inspect_turn: int | None = None,
) -> tuple[e.Record, e.Record | None]:
    games.configuration(game, profile, seed)
    env, versions = games.native(game)
    roles = games.ROLES[game]
    rows: list[e.Record] = []
    retired: set[str] = set()
    counts = {r: 0 for r in roles}
    rewards: dict[str, list[float]] = {r: [] for r in roles}
    inspected = None
    try:
        env.reset(seed=seed)
        for position in range(games.MAX_STEPS[game]):
            if not env.agents:
                break
            role = env.agent_selection
            e.require(
                role in roles and role not in retired,
                "unexpected or previously retired native actor",
            )
            obs, last, terminated, truncated, info = env.last()
            amount = float(last)
            e.require(
                math.isfinite(amount) and isinstance(info, dict),
                "invalid native last() transition",
            )
            source = games.encode_observation(game, role, obs)
            row: e.Record = {
                "seat": role,
                "observation_sha256": games.digest(games.wire(source)),
                "previous_reward": amount,
                "terminated": bool(terminated),
                "truncated": bool(truncated),
            }
            if terminated or truncated:
                env.step(None)
                retired.add(role)
                row.update(action=None, input_sha256=None, native_rewards=None)
            else:
                frame, choices = games.actor(
                    game, profile, role, source, amount, counts[role] == 0
                )
                buf = games.wire(frame)
                if position == inspect_turn:
                    inspected = frame
                action, ack = choose(position, role, buf, choices)
                e.require(
                    type(action) is int
                    and action in choices
                    and env.action_space(role).contains(action)
                    and ack == games.digest(buf),
                    f"turn {position}: action or input acknowledgment differs",
                )
                env.step(action)
                counts[role] += 1
                after = games.native_rewards(env.rewards, roles)
                for r in roles:
                    rewards[r].append(after[r])
                row.update(action=action, input_sha256=ack, native_rewards=after)
            rows.append(row)
        e.require(
            not env.agents and retired == set(roles) and all(counts.values()),
            "incomplete native episode",
        )
    finally:
        env.close()
    data = {
        "schema": SCHEMA,
        "game": game,
        "profile": profile,
        "seed": seed,
        "versions": versions,
        "turns": rows,
        "actions_by_seat": counts,
        "returns": {r: math.fsum(rewards[r]) for r in roles},
    }
    return data, inspected


def replay(
    record: e.Record, *, inspect_turn: int | None = None
) -> tuple[e.Record, e.Record | None]:
    e.require(
        record.keys()
        == {
            "schema",
            "game",
            "profile",
            "seed",
            "versions",
            "turns",
            "actions_by_seat",
            "returns",
        }
        and record["schema"] == SCHEMA,
        "wrong native command episode schema",
    )
    game, profile, seed = record["game"], record["profile"], record["seed"]
    games.configuration(game, profile, seed)
    tape = record["turns"]
    e.require(
        type(tape) is list
        and 2 < len(tape) <= games.MAX_STEPS[game]
        and all(type(t) is dict for t in tape),
        "invalid native turn count or row",
    )
    if inspect_turn is not None:
        e.require(
            type(inspect_turn) is int and 0 <= inspect_turn < len(tape),
            "turn falls outside this episode",
        )

    def take(pos: int, role: str, buf: bytes, choices: list[int]) -> tuple[int, str]:
        e.require(pos < len(tape), "native game requests a missing decision")
        row = tape[pos]
        e.require(row.get("seat") == role, "recorded seat order differs")
        return row.get("action"), row.get("input_sha256")

    actual, frame = episode(game, profile, seed, take, inspect_turn=inspect_turn)
    for i, (a, b) in enumerate(zip(actual["turns"], tape)):
        e.require(e.same(a, b), f"turn {i}: native transition differs")
    e.require(
        e.same(actual, record), "episode enrollment, length, versions or returns differ"
    )
    if inspect_turn is not None:
        e.require(frame is not None, "a retired seat receives no actor frame")
    return actual, frame
