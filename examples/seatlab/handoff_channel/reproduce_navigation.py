# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["mpe2==1.1.1", "pettingzoo==1.26.1", "gymnasium==1.4.0", "numpy==2.5.5", "pygame-ce==2.5.8", "scipy==1.18.1"]
# ///
import argparse
import os
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    waypoint_controls as controls,
    waypoint_crosscheck as crosscheck,
    waypoint_transfer as transfer,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reproduce SeatLab navigation results without a model key."
    )
    parser.add_argument(
        "--stress",
        action="store_true",
        help="Replay all 256 held-out layouts and compare both native game APIs.",
    )
    args = parser.parse_args()
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    path = transfer.FIXTURE
    original = path.with_name("panel.json")
    try:
        extra = controls.assess(path, transfer.PIN, original)
        live = extra["native_live_comparison"]
        e.require(
            live["gate"]
            and live["exact_native_predictions"] == live["registered"]
            and extra["reference_matches_every_live_team"]
            and extra["rotated_decoder_keeps_at_most_half_the_targets"],
            "public result does not reproduce",
        )
        n = live["registered"]
        print("SeatLab | Which agent missed the goal?")
        print(
            f"Original two-model teams:  {live['baseline_goals']}/{n} targets, {live['baseline_calls']} billed calls, ${live['baseline_usd']}."
        )
        print(
            f"Waypoint two-model teams:  {live['new_goals']}/{n} targets, {live['waypoint_calls']} billed calls, ${live['waypoint_usd']}."
        )
        print(
            f"Fresh teams matched {live['exact_native_predictions']}/{n} complete replay predictions."
        )
        print(
            f"Plain code reproduced {extra['exact_original_episodes']['reference']}/{n} live waypoint trajectories. Rotating the decoded message reached {extra['goals_per_mode']['rotate']}/{n} targets."
        )
        print(
            f"Verified {extra['native_rollouts']} simulator controls. This reproduction used no Docker and no model calls."
        )
        print(
            "Scope: 8 previously diagnosed layouts, one game, one model and endpoint."
        )
        if args.stress:
            result, _ = transfer.run(path, transfer.PIN, original)
            other = crosscheck.verify(path.with_name("transfer.json"), crosscheck.PIN)
            e.require(
                result["all_supported_and_at_least_90_percent"]
                and result["outcomes_sha256"] == other["stored_outcomes_sha256"]
                and result["reached"] == other["confirmed_goals"],
                "held-out result does not reproduce",
            )
            print(
                f"Frozen replies reached {result['reached']}/{result['enrolled']} new layouts without another model call. "
                f"Both native APIs agreed on {other['independent_agent_moves']:,} moves and "
                f"{other['matched_parallel_reward_vectors']:,} joint reward vectors."
            )
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
