import argparse
import json
import math
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from . import mpe_feedback as p, mpe_panel

FIXTURE = Path(__file__).parent / "fixtures/mpe-full-feedback.json"


@dataclass(frozen=True, slots=True)
class Episode:
    observations: tuple[bytes, ...]
    rewards: tuple[float, ...]
    moves: str
    recovered: int

    def motion(self) -> bytes:
        return b"".join(v[:32] for v in self.observations)


def _binary(value: object, length: int) -> bytes:
    if type(value) is not str or len(value) != 2 * length:
        raise e.Invalid("wrong native episode buffer size")
    b = bytes.fromhex(value)
    e.require(b.hex() == value, "noncanonical buffer encoding")
    return b


def _trace(row: e.Record) -> Episode:
    e.require(
        row.keys()
        == {
            "seed",
            "goal",
            "arm",
            "speaker",
            "signals",
            "moves",
            "listener_f32le",
            "reward_f64le",
        },
        "wrong stock episode fields",
    )
    goal, mode, moves, signals = row["goal"], row["arm"], row["moves"], row["signals"]
    e.require(
        type(goal) is int
        and 0 <= goal < 3
        and mode in p.MODES
        and row["speaker"] == mpe_panel.COLORS[goal],
        "goal differs from stock speaker input or unknown arm",
    )
    symbol = p.speaker_action(bytes.fromhex(row["speaker"]), mode)
    e.require(
        type(moves) is str
        and len(moves) == p.CYCLES
        and set(moves) <= set("01234")
        and signals == str(symbol) * p.CYCLES,
        "invalid native action sequence",
    )
    n = p.CYCLES + 1
    body = _binary(row["listener_f32le"], n * p.VIEW.size)
    buf = _binary(row["reward_f64le"], n * p.AMOUNT.size)
    observations = tuple(
        body[i : i + p.VIEW.size] for i in range(0, len(body), p.VIEW.size)
    )
    rewards = tuple(v[0] for v in p.AMOUNT.iter_unpack(buf))
    recovered = 0
    for tick, (obs, r) in enumerate(zip(observations, rewards, strict=True)):
        v = p.VIEW.unpack(obs)
        e.require(
            all(math.isfinite(x) for x in v) and math.isfinite(r) and r <= 0,
            "non-finite stock transition",
        )
        expected = mpe_panel.SIGNALS[symbol] if tick else bytes(12)
        e.require(
            obs[32:] == expected,
            "native listener did not receive the registered signal",
        )
        if not tick:
            e.require(
                r == 0 and v[:2] == (0.0, 0.0),
                "episode opened after a reward or movement",
            )
        else:
            dx, dy = v[2 + 2 * goal : 4 + 2 * goal]
            e.require(
                math.isclose(-r, dx * dx + dy * dy, rel_tol=3e-7, abs_tol=1e-14),
                "reward clock or goal is inconsistent with the native state",
            )
        if tick < p.CYCLES:
            f = p.seat_frame(obs, r, mode, first_turn=not tick)
            e.require(
                int(moves[tick]) == p.move(f),
                "recorded action differs from its allowed actor input",
            )
            recovered += int(mode == "reward" and tick > 0 and p.target(f) == goal)
    return Episode(observations, rewards, moves, recovered)


def traces(source: e.Record) -> dict[tuple[int, int, str], Episode]:
    e.require(
        source.keys()
        == {"schema", "seeds", "cycles", "versions", "source_sha256", "episodes"}
        and source["schema"] == p.SCHEMA
        and source["cycles"] == p.CYCLES
        and source["source_sha256"] == mpe_panel.PINS,
        "wrong native feedback study",
    )
    mpe_panel.check_seeds(source["seeds"])
    versions = source["versions"]
    e.require(
        type(versions) is dict
        and versions.keys() == {*mpe_panel.GAME_VERSIONS, "numpy", "gymnasium"}
        and all(isinstance(v, str) and 1 <= len(v) <= 40 for v in versions.values())
        and all(versions[k] == v for k, v in mpe_panel.GAME_VERSIONS.items()),
        "wrong native game versions",
    )
    expected = {(s, g, m) for s in source["seeds"] for g in range(3) for m in p.MODES}
    rows = source["episodes"]
    e.require(
        isinstance(rows, list) and len(rows) == len(expected),
        "incomplete episode cohort",
    )
    out = {}
    for row in rows:
        e.require(isinstance(row, dict), "invalid episode")
        t = _trace(row)
        key = (row["seed"], row["goal"], row["arm"])
        e.require(
            type(key[0]) is int and key in expected and key not in out,
            "duplicate or unregistered episode",
        )
        out[key] = t
    return out


def summarize(study: dict[tuple[int, int, str], Episode], seeds: list[int]) -> e.Record:
    equal_actions = matching_episodes = beaten = 0
    bounds = []
    for s in seeds:
        initial = {study[s, g, m].observations[0] for g in range(3) for m in p.MODES}
        e.require(
            len(initial) == 1,
            "a matched goal or interface changed the initial observation",
        )
        lower = p.blind_distance_bound(initial.pop())
        bounds.append(lower)
        silent = [study[s, g, "neither"] for g in range(3)]
        e.require(
            len({(v.motion(), v.moves) for v in silent}) == 1,
            "the supposedly blind receiver changed behavior or saw a different layout across goals",
        )
        e.require(
            -math.fsum(v.rewards[-1] for v in silent) / 3 >= lower - 1e-12,
            "native blind outcome exceeds the no-information bound",
        )
        beaten += int(
            all(
                -math.fsum(study[s, g, m].rewards[-1] for g in range(3)) / 3
                < lower - 1e-12
                for m in ("message", "reward")
            )
        )
        for g in range(3):
            a, b = study[s, g, "message"], study[s, g, "reward"]
            equal_actions += sum(x == y for x, y in zip(a.moves, b.moves, strict=True))
            if a.moves == b.moves:
                e.require(
                    a.motion() == b.motion() and a.rewards == b.rewards,
                    "identical actions did not reproduce native motion and rewards",
                )
                matching_episodes += 1
    outcomes = {}
    for m in p.MODES:
        rows = [v for (_, _, mode), v in study.items() if m == mode]
        outcomes[m] = {
            "episodes": len(rows),
            "mean_terminal_reward": math.fsum(v.rewards[-1] for v in rows) / len(rows),
            "mean_native_return": math.fsum(math.fsum(v.rewards[1:]) for v in rows)
            / len(rows),
        }
    recovered = sum(v.recovered for v in study.values())
    pairs = 3 * len(seeds)
    return {
        "layouts": len(seeds),
        "episodes": len(study),
        "cycles": p.CYCLES,
        "outcomes": outcomes,
        "message_vs_reward": {
            "paired_episodes": pairs,
            "identical_episodes": matching_episodes,
            "identical_listener_actions": equal_actions,
            "listener_actions": pairs * p.CYCLES,
            "private_goal_recovered": recovered,
            "decisions_after_feedback": pairs * (p.CYCLES - 1),
        },
        "blind_reference": {
            "mean_optimistic_terminal_reward": -math.fsum(bounds) / len(seeds),
            "layouts_where_both_informed_arms_beat_bound": beaten,
            "layouts_checked": len(seeds),
        },
        "registered_gate": "not_the_registered_layouts"
        if tuple(seeds) != p.SEEDS
        else "pass"
        if matching_episodes == pairs and beaten >= 24
        else "not_established",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check which native actor inputs replace communication, using full PettingZoo episodes. No simulator or API key needed."
    )
    parser.add_argument("receipt", type=Path, nargs="?", default=FIXTURE)
    parser.add_argument("--pin", help="sha256:... of the public evidence")
    parser.add_argument("--require-gate", action="store_true")
    parser.add_argument(
        "--frame",
        nargs=4,
        metavar=("SEED", "GOAL", "ARM", "TURN"),
        help="emit only what the listener was allowed to see; turns are 0 through 24",
    )
    a = parser.parse_args(argv)
    try:
        raw = e.read_bytes(a.receipt.parent, (a.receipt.name,), 4 << 20)
        pin = "sha256:" + sha256(raw).hexdigest()
        e.require(
            a.pin is None or a.pin == pin, "wrong native episode receipt commitment"
        )
        archive = e.strict_object(raw, "actor feedback study")
        study = traces(archive)
        report = summarize(study, archive["seeds"])
        if a.frame:
            s, g, m, tick = (
                int(a.frame[0]),
                int(a.frame[1]),
                a.frame[2],
                int(a.frame[3]),
            )
            key = (s, g, m)
            e.require(key in study and 0 <= tick < p.CYCLES, "unknown actor frame")
            trial = study[key]
            f = p.seat_frame(
                trial.observations[tick], trial.rewards[tick], m, first_turn=not tick
            )
            out: e.Record = {
                "motion_and_landmarks": list(f.motion),
                "first_turn": f.first_turn,
            }
            if f.symbol is not None:
                out["delivered_symbol"] = f.symbol
            if f.previous_reward is not None:
                out["previous_reward"] = f.previous_reward
        else:
            out = {"receipt_sha256": pin, **report}
        print(json.dumps(out, allow_nan=False, indent=2))
        return int(a.require_gate and report["registered_gate"] != "pass")
    except (
        e.Invalid,
        e.Incomplete,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        OverflowError,
        RecursionError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
