import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from harbor.cli.main import app
from harbor.models.trajectories.trajectory import Trajectory
from harbor.utils.traces_rl import (
    RL_FORMATS,
    discover_seat_trajectories,
    export_rl_traces,
)

MULTI = "trial-b__multi"
SINGLE = "trial-a__single"

AGENT1_STEPS: list[dict[str, Any]] = [
    {"step_id": 1, "source": "system", "message": "You are agent1."},
    {"step_id": 2, "source": "user", "message": "Fix the bug together."},
    {
        "step_id": 3,
        "source": "agent",
        "message": "Reading the file.",
        "tool_calls": [
            {
                "tool_call_id": "call-1",
                "function_name": "bash",
                "arguments": {"cmd": "cat a.py"},
            }
        ],
        "observation": {
            "results": [{"source_call_id": "call-1", "content": "print(1)"}]
        },
        "metrics": {
            "prompt_token_ids": [1, 2, 3],
            "completion_token_ids": [4, 5],
            "logprobs": [-0.1, -0.2],
        },
    },
    {"step_id": 4, "source": "user", "message": "[agent2] I will take the tests."},
    {
        "step_id": 5,
        "source": "agent",
        "message": "Patched.",
        "observation": {"results": [{"content": "world: build is green"}]},
        "metrics": {
            "prompt_token_ids": [1, 2, 3, 4, 5, 6, 7, 8],
            "completion_token_ids": [9],
            "logprobs": [-0.3],
        },
    },
]
AGENT1_ROLES = ["system", "user", "assistant", "tool", "user", "assistant", "user"]
AGENT1_MASK = [0, 0, 1, 0, 0, 1, 0]

AGENT2_STEPS: list[dict[str, Any]] = [
    {"step_id": 1, "source": "user", "message": "You are agent2. Write tests."},
    {
        "step_id": 2,
        "source": "agent",
        "message": "Earlier work.",
        "is_copied_context": True,
    },
    {"step_id": 3, "source": "agent", "message": "Dispatch.", "llm_call_count": 0},
    {
        "step_id": 4,
        "source": "agent",
        "message": "Tests written.",
        "reasoning_content": "Cover the patched branch.",
    },
    {"step_id": 5, "source": "user", "message": "[agent1] Patched."},
]
AGENT2_MASK = [0, 0, 0, 1, 0]

SOLO_STEPS: list[dict[str, Any]] = [
    {"step_id": 1, "source": "system", "message": "Solve the task."},
    {
        "step_id": 2,
        "source": "agent",
        "message": "Done.",
        "observation": {"results": [{"content": "ok"}]},
    },
]


def _write_trajectory(path: Path, steps: list[dict[str, Any]]) -> None:
    trajectory = {
        "schema_version": "ATIF-v1.7",
        "session_id": "session",
        "agent": {"name": "terminus-2", "version": "1.0"},
        "steps": steps,
    }
    if steps:
        Trajectory.model_validate(trajectory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trajectory))


def _write_result(
    trial_dir: Path, rewards: dict[str, Any] | None, **extra: Any
) -> None:
    trial_dir.mkdir(parents=True, exist_ok=True)
    (trial_dir / "agent").mkdir(exist_ok=True)
    result = {
        "task_name": "fix-bug",
        "trial_name": trial_dir.name,
        "verifier_result": None if rewards is None else {"rewards": rewards},
        "exception_info": None,
        **extra,
    }
    (trial_dir / "result.json").write_text(json.dumps(result))


def _build_job(tmp_path: Path) -> Path:
    job = tmp_path / "job"
    job.mkdir()
    (job / "result.json").write_text(json.dumps({"stats": {}}))

    multi = job / MULTI
    _write_result(
        multi,
        {"reward": 1.0, "agent2": 0.25},
        seat_results=[
            {"seat": "agent1", "under_test": True, "exception_info": None},
            {"seat": "agent2", "under_test": False, "exception_info": None},
        ],
    )
    _write_trajectory(multi / "seats/agent1/agent/trajectory.json", AGENT1_STEPS)
    _write_trajectory(multi / "seats/agent2/agent/trajectory.json", AGENT2_STEPS)

    single = job / SINGLE
    _write_result(single, {"accuracy": 0.5, "speed": 1.5})
    _write_trajectory(single / "agent/trajectory.json", SOLO_STEPS)
    _write_trajectory(single / "agent/trajectory.cont-1.json", SOLO_STEPS)
    _write_trajectory(
        single / "agent/trajectory.summarization-1-summary.json", SOLO_STEPS
    )

    _write_result(
        job / "trial-w__exception",
        {"reward": 1.0},
        exception_info={"exception_type": "AgentTimeoutError"},
    )
    _write_trajectory(job / "trial-w__exception/agent/trajectory.json", SOLO_STEPS)
    _write_result(job / "trial-x__no-reward", None)
    _write_trajectory(job / "trial-x__no-reward/agent/trajectory.json", SOLO_STEPS)
    _write_result(job / "trial-y__empty", {"reward": 1.0})
    _write_trajectory(job / "trial-y__empty/agent/trajectory.json", [])
    _write_result(job / "trial-z__no-trajectory", {"reward": 1.0})
    return job


def _export(
    job: Path, tmp_path: Path, **kwargs: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    output = tmp_path / "out" / "rows.jsonl"
    summary = export_rl_traces(job, output, **kwargs)
    lines = output.read_text(encoding="utf-8").splitlines()
    return summary, [json.loads(line) for line in lines]


def _turns_and_mask(row: dict[str, Any]) -> tuple[list[dict[str, Any]], list[int]]:
    match row["format"]:
        case "verifiers":
            return row["messages"], row["loss_mask"]
        case "prime-rl":
            prompt, mask = row["prompt"], row["completion_mask_by_turn"]
            return prompt + row["completion"], [0] * len(prompt) + mask
        case "skyrl":
            return row["messages"], row["trainable_masks"]
        case "verl":
            prompt, mask = row["prompt"], row["response_mask_by_turn"]
            return prompt + row["response"], [0] * len(prompt) + mask
        case _:
            turns = row["local_messages"]
            return turns, [int(i in row["trainable_turns"]) for i in range(len(turns))]


@pytest.mark.parametrize("format", RL_FORMATS)
def test_every_format_masks_observations_and_trains_agent_turns(tmp_path, format):
    summary, rows = _export(_build_job(tmp_path), tmp_path, format=format)

    assert [(row["trial_name"], row["seat"], row["episode"]) for row in rows] == [
        (SINGLE, "agent", 0),
        (SINGLE, "agent", 1),
        (MULTI, "agent1", 0),
        (MULTI, "agent2", 0),
    ]
    assert summary["exported_rows"] == 4
    assert summary["seats"] == ["agent", "agent1", "agent2"]
    assert summary["format"] == format
    for row in rows:
        turns, mask = _turns_and_mask(row)
        assert row["format"] == format
        assert row["task_name"] == "fix-bug"
        assert row["valid"] is True
        assert mask == row["loss_mask_by_turn"]
        assert [int(turn["trainable"]) for turn in turns] == mask
        assert all(turn["role"] == "assistant" for turn, bit in zip(turns, mask) if bit)
        prompt_roles = {turn["role"] for turn in turns[: row["n_prompt_turns"]]}
        assert prompt_roles <= {"system", "user"}

    agent1_turns, agent1_mask = _turns_and_mask(rows[2])
    assert [turn["role"] for turn in agent1_turns] == AGENT1_ROLES
    assert agent1_mask == AGENT1_MASK
    assert agent1_turns[3]["tool_call_id"] == "call-1"
    assert agent1_turns[4]["content"] == "[agent2] I will take the tests."
    assert agent1_turns[6]["content"] == "world: build is green"
    assert rows[2]["n_prompt_turns"] == 2
    assert _turns_and_mask(rows[3])[1] == AGENT2_MASK


def test_format_specific_fields(tmp_path):
    job = _build_job(tmp_path)
    by_format = {
        format: _export(job, tmp_path, format=format)[1] for format in RL_FORMATS
    }
    ids = {"trial_name": MULTI, "task_name": "fix-bug", "seat": "agent1", "episode": 0}
    rollout = f"{MULTI}:agent1:0"

    verifiers = by_format["verifiers"][2]
    assert verifiers["info"] == ids
    assert verifiers["team_reward"] == 1.0
    assert verifiers["reward"] == 1.0

    prime = by_format["prime-rl"][2]
    assert prime["rollout_id"] == rollout
    assert [turn["role"] for turn in prime["prompt"]] == ["system", "user"]
    assert prime["completion_mask_by_turn"] == AGENT1_MASK[2:]

    skyrl = by_format["skyrl"][2]
    assert (skyrl["trajectory_id"], skyrl["agent_name"]) == (rollout, "agent1")

    verl = by_format["verl"][3]
    assert verl["reward_model"] == {"ground_truth_reward": 0.25}
    assert verl["extra_info"]["uid"] == MULTI
    assert verl["extra_info"]["traj_uid"] == f"{MULTI}:agent2:0"
    assert verl["response_mask_by_turn"] == AGENT2_MASK[1:]

    c3_agent1, c3_agent2 = by_format["c3"][2:]
    assert c3_agent1["episode_id"] == c3_agent2["episode_id"] == MULTI
    assert (c3_agent1["agent_role"], c3_agent2["agent_role"]) == ("agent1", "agent2")
    assert c3_agent1["trainable_turns"] == [2, 5]
    assert (c3_agent1["team_reward"], c3_agent1["seat_reward"]) == (1.0, 1.0)
    assert (c3_agent2["team_reward"], c3_agent2["seat_reward"]) == (1.0, 0.25)
    assert by_format["c3"][0]["seat_reward"] == 1.0  # mean of accuracy and speed


def test_token_masks_align_with_token_ids(tmp_path):
    _, rows = _export(_build_job(tmp_path), tmp_path, format="prime-rl")

    agent1, agent2 = rows[2], rows[3]
    assert agent1["has_token_ids"] is True
    assert agent1["token_ids"] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert agent1["completion_mask"] == [0, 0, 0, 1, 1, 0, 0, 0, 1]
    assert agent1["logprobs"] == [0.0, 0.0, 0.0, -0.1, -0.2, 0.0, 0.0, 0.0, -0.3]
    assert agent2["has_token_ids"] is False
    assert "token_ids" not in agent2 and "completion_mask" not in agent2


def test_rewritten_prompt_history_drops_token_masks(tmp_path):
    trial = tmp_path / "trial__rewritten"
    _write_result(trial, {"reward": 1.0})
    steps = json.loads(json.dumps(AGENT1_STEPS))
    steps[4]["metrics"]["prompt_token_ids"] = [1, 2, 3, 99, 5, 6]
    _write_trajectory(trial / "agent/trajectory.json", steps)

    _, rows = _export(trial, tmp_path)

    assert rows[0]["has_token_ids"] is False
    assert rows[0]["loss_mask"] == AGENT1_MASK


def test_validity_gating_skips_bad_trials_and_reports_reasons(tmp_path):
    summary, rows = _export(_build_job(tmp_path), tmp_path)

    assert {row["trial_name"] for row in rows} == {SINGLE, MULTI}
    assert summary["skipped_rows"] == 4
    assert summary["invalid_rows"] == 0
    assert summary["skipped_reasons"] == {
        "exception": 1,
        "missing_reward": 1,
        "missing_trajectory": 1,
        "empty_steps": 1,
    }


def test_include_invalid_exports_tagged_rows(tmp_path):
    summary, rows = _export(_build_job(tmp_path), tmp_path, valid_only=False)

    reasons = {row["trial_name"]: row["invalid_reason"] for row in rows}
    assert reasons == {
        SINGLE: None,
        MULTI: None,
        "trial-w__exception": "exception",
        "trial-x__no-reward": "missing_reward",
        "trial-y__empty": "empty_steps",
    }
    assert all(row["valid"] is (row["invalid_reason"] is None) for row in rows)
    assert (
        next(r for r in rows if r["trial_name"] == "trial-x__no-reward")["reward"]
        is None
    )
    assert (summary["exported_rows"], summary["invalid_rows"]) == (7, 3)
    assert summary["skipped_rows"] == 1
    assert summary["skipped_reasons"]["missing_trajectory"] == 1


def test_seat_exception_invalidates_the_trial(tmp_path):
    trial = tmp_path / "trial__seat-timeout"
    _write_result(
        trial,
        {"reward": 1.0},
        seat_results=[
            {"seat": "agent1", "exception_info": None},
            {"seat": "agent2", "exception_info": {"exception_type": "AgentTimeout"}},
        ],
    )
    _write_trajectory(trial / "seats/agent1/agent/trajectory.json", AGENT1_STEPS)
    _write_trajectory(trial / "seats/agent2/agent/trajectory.json", AGENT2_STEPS)

    summary, rows = _export(trial, tmp_path)

    assert rows == []
    assert summary["skipped_reasons"]["exception"] == 2


def test_seat_filter(tmp_path):
    summary, rows = _export(_build_job(tmp_path), tmp_path, seat="agent2")

    assert [(row["trial_name"], row["seat"]) for row in rows] == [(MULTI, "agent2")]
    assert summary["seats"] == ["agent2"]


def test_export_is_deterministic_and_atomic(tmp_path):
    job = _build_job(tmp_path)
    output = tmp_path / "out" / "rows.jsonl"

    export_rl_traces(job, output, format="c3")
    first = output.read_bytes()
    export_rl_traces(job, output, format="c3")

    assert output.read_bytes() == first
    assert [path.name for path in output.parent.iterdir()] == ["rows.jsonl"]


def test_discovers_alternate_seat_layouts_and_orders_episodes(tmp_path):
    trial = tmp_path / "trial"
    _write_trajectory(trial / "agent/seats/agent1/trajectory.json", AGENT1_STEPS)
    _write_trajectory(trial / "seats/agent2/trajectory.cont-10.json", AGENT2_STEPS)
    _write_trajectory(trial / "seats/agent2/trajectory.cont-2.json", AGENT2_STEPS)
    _write_trajectory(trial / "seats/agent2/trajectory.json", AGENT2_STEPS)
    _write_trajectory(trial / "agent/trajectory.json", SOLO_STEPS)

    seats = discover_seat_trajectories(trial)

    assert sorted(seats) == ["agent1", "agent2"]
    assert [path.name for path in seats["agent2"]] == [
        "trajectory.json",
        "trajectory.cont-2.json",
        "trajectory.cont-10.json",
    ]


def test_no_recursive_stops_below_direct_children(tmp_path):
    job = _build_job(tmp_path)

    nested, _ = _export(tmp_path, tmp_path, recursive=False)
    direct, _ = _export(job, tmp_path, recursive=False)

    assert nested["exported_rows"] == 0
    assert direct["exported_rows"] == 4


def test_rejects_unknown_format_and_non_jsonl_output(tmp_path):
    job = _build_job(tmp_path)

    with pytest.raises(ValueError, match="format must be one of"):
        export_rl_traces(job, tmp_path / "rows.jsonl", format="sharegpt")
    with pytest.raises(ValueError, match=".jsonl"):
        export_rl_traces(job, tmp_path / "rows.json")
    assert not (tmp_path / "rows.jsonl").exists()


def test_cli_export_rl(tmp_path):
    job = _build_job(tmp_path)
    output = tmp_path / "cli.jsonl"

    result = CliRunner().invoke(
        app,
        ["traces", "export-rl", "-p", str(job), "-o", str(output), "-f", "c3"]
        + ["--seat", "agent1", "--json"],
    )

    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["exported_rows"] == 1
    assert summary["format"] == "c3"
    assert summary["seats"] == ["agent1"]
    assert summary["output_path"] == str(output)
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [row["agent_role"] for row in rows] == ["agent1"]
    assert rows[0]["trainable_turns"] == [2, 5]


def test_cli_include_invalid_and_bad_format(tmp_path):
    job = _build_job(tmp_path)
    output = tmp_path / "cli.jsonl"
    args = ["traces", "export-rl", "--path", str(job), "--output", str(output)]

    included = CliRunner().invoke(app, [*args, "--include-invalid", "--json"])
    rejected = CliRunner().invoke(app, [*args, "--format", "sharegpt"])

    assert included.exit_code == 0, included.output
    assert json.loads(included.stdout)["invalid_rows"] == 3
    assert rejected.exit_code != 0
