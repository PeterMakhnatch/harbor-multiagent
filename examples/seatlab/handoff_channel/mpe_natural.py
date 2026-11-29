import argparse
import json
import sys
from hashlib import sha256
from importlib import import_module, metadata
from pathlib import Path
from typing import Any

from ... import native_evidence as e
from . import (
    mpe_capture,
    mpe_episodes,
    mpe_feedback as p,
    mpe_feedback_report as readout,
    mpe_panel,
)


def check_one(
    game: Any, traces: dict[tuple[int, int, str], readout.Episode], seed: int, mode: str
) -> None:
    speaker, listener = mpe_panel.ROLES
    observations, infos = game.reset(seed=seed)
    sender = mpe_episodes._native(observations[speaker], 3)
    goal = mpe_panel.COLORS.index(sender.hex())
    trial = traces[seed, goal, mode]
    symbol = goal if mode == "message" else 0
    if (
        infos != {speaker: {}, listener: {}}
        or mpe_episodes._native(observations[listener], 11) != trial.observations[0]
    ):
        raise ValueError(
            "unmodified parallel reset differs from the matched initial state"
        )
    for tick, move in enumerate(trial.moves, start=1):
        observations, rewards, term, trunc, infos = game.step(
            {speaker: symbol, listener: int(move)}
        )
        if (
            term != {speaker: False, listener: False}
            or trunc != {speaker: tick == p.CYCLES, listener: tick == p.CYCLES}
            or infos != {speaker: {}, listener: {}}
        ):
            raise ValueError("unmodified parallel episode ended at a different point")
        if (
            mpe_episodes._native(observations[speaker], 3) != sender
            or mpe_episodes._native(observations[listener], 11)
            != trial.observations[tick]
        ):
            raise ValueError(
                "unaltered parallel observation differs from the collected AEC trace"
            )
        if (
            rewards[speaker] != trial.rewards[tick]
            or rewards[listener] != trial.rewards[tick]
        ):
            raise ValueError(
                "unaltered parallel rewards differ from the collected AEC trace"
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Replay recorded actions in Farama’s unmodified public parallel_env at its naturally sampled goals. No goal overrides or model calls."
    )
    parser.add_argument("receipt", type=Path, nargs="?", default=readout.FIXTURE)
    parser.add_argument("--pin")
    a = parser.parse_args()
    try:
        buf = e.read_bytes(a.receipt.parent, (a.receipt.name,), 4 << 20)
        pin = "sha256:" + sha256(buf).hexdigest()
        e.require(a.pin is None or pin == a.pin, "receipt pin differs")
        src = e.strict_object(buf, "public game receipt")
        data = readout.traces(src)
        versions, pins = mpe_capture.runtime()
        e.require(
            src["versions"] == versions and src["source_sha256"] == pins,
            "simulator version differs from receipt",
        )
        game = import_module("mpe2.simple_speaker_listener_v4").parallel_env(
            max_cycles=p.CYCLES, continuous_actions=False, render_mode=None
        )
        try:
            for s in src["seeds"]:
                for mode in p.MODES:
                    check_one(game, data, s, mode)
        finally:
            game.close()
        n = len(src["seeds"]) * len(p.MODES)
        print(
            json.dumps(
                {
                    "receipt_sha256": pin,
                    "native_entry_point": "simple_speaker_listener_v4.parallel_env",
                    "unmodified_resets": n,
                    "full_episodes": n,
                    "matched_actions_and_rewards": n * p.CYCLES,
                },
                indent=2,
            )
        )
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        metadata.PackageNotFoundError,
        ImportError,
        ValueError,
        OSError,
        TypeError,
        KeyError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
