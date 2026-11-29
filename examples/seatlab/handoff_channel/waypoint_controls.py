import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as br,
    aec_games as games,
    aec_reference,
    aec_session as session,
    turn_diff,
    waypoint_panel as panel,
    waypoint_policy as policy,
)
from .farama_runtime.score import score

MODES = ("unchanged", "rotate", "fixed_0", "fixed_1", "fixed_2", "reference")


def inputs(
    source: e.Record, ledger: e.Record
) -> list[tuple[str, str | None, int | None]]:
    indexed = {
        (r["role"], r["prompt_sha256"]): policy.index(r["action"])
        for r in ledger["turns"]
    }
    seen = set()
    expected = []
    for d in turn_diff.decisions(source):
        frame = e.strict_object(d.wire, "original native frame")
        prompt = policy.query(frame)
        out = None
        if prompt is not None:
            key = (d.role, games.digest(prompt.encode()))
            e.require(key in indexed, "original intent has no paid answer")
            seen.add(key)
            out = indexed[key]
        expected.append((d.role, prompt, out))
    e.require(
        seen == indexed.keys() and len(seen) == len(ledger["turns"]),
        "unused or repeated paid intent",
    )
    return expected


def intervene(
    source: e.Record, expected: list[tuple[str, str | None, int | None]], mode: str
) -> e.Record:
    e.require(mode in MODES, "unknown waypoint control")
    count = 0

    def step(pos: int, role: str, wire: bytes, legal: list[int]) -> tuple[int, str]:
        nonlocal count
        e.require(0 <= pos < len(expected), "no registered decision at this turn")
        r, prompt, answer = expected[pos]
        frame = e.strict_object(wire, "new private actor input")
        e.require(
            r == role and prompt == policy.query(frame),
            "private model prompt changed; no valid past answer",
        )
        count += 1

        def choose(text: str) -> int:
            e.require(
                text == prompt and answer is not None,
                "no prior intent for this exact prompt",
            )
            point = policy.index(answer)
            if role == policy.LISTENER:
                if mode == "rotate":
                    return (point + 1) % 3
                if mode.startswith("fixed_"):
                    return int(mode[-1])
            return point

        action = (
            aec_reference.choose(frame)
            if mode == "reference"
            else policy.move(frame, choose)
        )
        return action, games.digest(wire)

    sc = {k: source[k] for k in ("game", "profile", "seed")}
    record, _ = session.episode(sc["game"], sc["profile"], sc["seed"], step)
    e.require(count == len(expected), "candidate terminated before the enrolled inputs")
    grade = score(sc, record)
    same = e.same(source, record)
    e.require(
        mode != "unchanged" or same,
        "unchanged controller does not reproduce the original game",
    )
    return {
        "goal": grade["within_target_radius"],
        "grade": grade["reward"],
        "exact_native_episode": same,
        "matched_model_input_slots": count,
    }


def assess(path: Path, pin: str, baseline: Path) -> e.Record:
    whole = panel.verify(path, pin, baseline)
    e.require(
        whole["completed"] == whole["registered"], "controls require all fresh teams"
    )
    doc = br.load(path, pin)
    cells = {}
    hits: Counter[str] = Counter()
    exact: Counter[str] = Counter()
    moves: Counter[str] = Counter()
    for key, team in sorted(doc["teams"].items()):
        src = team["native"]["episode"]
        expected = inputs(src, team["ledger"])
        cells[key] = {}
        for mode in MODES:
            report = intervene(src, expected, mode)
            hits[mode] += int(report["goal"])
            exact[mode] += int(report["exact_native_episode"])
            moves[mode] += report["matched_model_input_slots"]
            cells[key][mode] = report
    total = len(cells)
    return {
        "native_live_comparison": {k: v for k, v in whole.items() if k != "worlds"},
        "layouts": total,
        "native_rollouts": total * len(MODES),
        "new_model_calls": 0,
        "goals_per_mode": dict(hits),
        "exact_original_episodes": dict(exact),
        "matched_input_slots_per_mode": dict(moves),
        "best_constant_goal_hits": max(hits[f"fixed_{i}"] for i in range(3)),
        "reference_matches_every_live_team": exact["reference"] == total,
        "rotated_decoder_keeps_at_most_half_the_targets": 2 * hits["rotate"]
        <= hits["unchanged"],
        "by_world": cells,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Measure a wrong decoder, three fixed waypoints and a model-free controller on the same stock games. Refuse a counterfactual if a model-facing input changes."
    )
    p.add_argument("results", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument(
        "--baseline",
        type=Path,
        default=Path(__file__).parent / "fixtures" / "role-replication" / "panel.json",
    )
    p.add_argument("--by-world", action="store_true")
    a = p.parse_args(argv)
    try:
        data = assess(a.results, a.pin, a.baseline)
        if not a.by_world:
            del data["by_world"]
        print(json.dumps(data, indent=2, allow_nan=False))
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
