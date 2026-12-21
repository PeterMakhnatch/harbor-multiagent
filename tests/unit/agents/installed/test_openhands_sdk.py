import json
import os
import sys
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed.openhands_sdk import OpenHandsSDK
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext


@pytest.fixture
def agent(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    return OpenHandsSDK(
        logs_dir=logs, model_name="openai/test", extra_env={"LLM_API_KEY": "test-key"}
    )


def read_usage(agent, **metrics):
    (agent.logs_dir / "trajectory.json").write_text(
        json.dumps({"final_metrics": metrics}), encoding="utf-8"
    )
    context = AgentContext()
    agent.populate_context_post_run(context)
    return context


@pytest.mark.parametrize("cost", [0, 0.25])
def test_valid_usage(agent, cost):
    context = read_usage(
        agent,
        total_prompt_tokens=17,
        total_completion_tokens=3,
        total_cached_tokens=5,
        total_cost_usd=cost,
    )
    assert context == AgentContext(
        n_input_tokens=17, n_output_tokens=3, n_cache_tokens=5, cost_usd=cost
    )
    assert type(context.cost_usd) is float


def test_missing_usage(agent):
    assert read_usage(agent) == AgentContext(
        n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0
    )


@pytest.mark.parametrize(
    ("key", "field"),
    [
        ("total_prompt_tokens", "n_input_tokens"),
        ("total_completion_tokens", "n_output_tokens"),
        ("total_cached_tokens", "n_cache_tokens"),
    ],
)
@pytest.mark.parametrize("invalid", [True, -1, "4", 4.0])
def test_invalid_token_count_only_zeros_its_field(agent, key, field, invalid):
    metrics = dict(
        total_prompt_tokens=17, total_completion_tokens=3, total_cached_tokens=5
    )
    metrics[key] = invalid
    context = read_usage(agent, **metrics, total_cost_usd=0.25)
    expected = AgentContext(
        n_input_tokens=17, n_output_tokens=3, n_cache_tokens=5, cost_usd=0.25
    )
    setattr(expected, field, 0)
    assert context == expected


@pytest.mark.parametrize(
    "invalid",
    [True, -1, "4", float("nan"), float("inf"), pytest.param(10**400, id="overflow")],
)
def test_invalid_cost_preserves_tokens(agent, invalid):
    assert read_usage(
        agent,
        total_prompt_tokens=17,
        total_completion_tokens=3,
        total_cached_tokens=5,
        total_cost_usd=invalid,
    ) == AgentContext(n_input_tokens=17, n_output_tokens=3, n_cache_tokens=5)


@pytest.mark.parametrize("contained", [False, True])
def test_trajectory_symlink(agent, tmp_path, contained):
    target = (agent.logs_dir if contained else tmp_path) / "metrics.json"
    target.write_text('{"final_metrics":{"total_cost_usd":2}}', encoding="utf-8")
    (agent.logs_dir / "trajectory.json").symlink_to(target)
    context = AgentContext()
    agent.populate_context_post_run(context)
    assert context.cost_usd == (2.0 if contained else None)


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_nonregular_trajectory(agent, kind):
    path = agent.logs_dir / "trajectory.json"
    if kind == "directory":
        path.mkdir()
    elif hasattr(os, "mkfifo"):
        os.mkfifo(path)
    else:
        pytest.skip("FIFO files are unavailable")
    assert agent._contained_file(path) is None


def test_invalid_utf8_preserves_usage(agent):
    (agent.logs_dir / "trajectory.json").write_bytes(
        b'{"text":"\xff","final_metrics":{"total_prompt_tokens":19}}'
    )
    context = AgentContext()
    agent.populate_context_post_run(context)
    assert context.n_input_tokens == 19


@pytest.mark.parametrize(
    "payload",
    [
        b"not JSON",
        b"[]",
        b'{"final_metrics":null}',
        pytest.param(
            b"[" * (sys.getrecursionlimit() + 1) + b"]" * (sys.getrecursionlimit() + 1),
            id="deep-json",
        ),
    ],
)
def test_unusable_trajectory_preserves_context(agent, payload):
    (agent.logs_dir / "trajectory.json").write_bytes(payload)
    context = AgentContext(n_input_tokens=9, cost_usd=1.0)
    agent.populate_context_post_run(context)
    assert context == AgentContext(n_input_tokens=9, cost_usd=1.0)


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
async def test_run_replaces_stale_instruction_without_changing_target(
    agent, tmp_path, link
):
    target = tmp_path / "original.txt"
    target.write_bytes(b"keep")
    instruction = agent.logs_dir / "instruction.txt"
    if link == "symlink":
        instruction.symlink_to(target)
    else:
        instruction.hardlink_to(target)
    environment = AsyncMock(default_user=None)
    environment.exec.return_value = ExecResult(return_code=0)
    prompt = "Write a résumé."
    await agent.run(prompt, environment, AgentContext())
    environment.upload_file.assert_awaited_once_with(
        instruction, "/installed-agent/instruction.txt"
    )
    assert not instruction.is_symlink()
    assert instruction.read_bytes() == prompt.encode("utf-8")
    assert target.read_bytes() == b"keep"


async def test_run_rejects_symlinked_logs_directory(agent, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    agent.logs_dir.rmdir()
    agent.logs_dir.symlink_to(target, target_is_directory=True)
    environment = AsyncMock(default_user=None)
    with pytest.raises(ValueError, match="Unsafe instruction directory"):
        await agent.run("task", environment, AgentContext())
    environment.upload_file.assert_not_awaited()
    assert not (target / "instruction.txt").exists()
