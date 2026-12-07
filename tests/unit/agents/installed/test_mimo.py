"""Unit tests for MiMo provider configuration."""

import json
import os
import sys
from unittest.mock import patch

import pytest

from harbor.agents.installed.mimo import MiMo
from harbor.models.agent.context import AgentContext


def test_custom_provider_base_url_is_registered(temp_dir, monkeypatch):
    monkeypatch.setenv("CUSTOM_BASE_URL", "https://custom.example.test/v1")
    agent = MiMo(logs_dir=temp_dir, model_name="custom/model")

    command = agent._build_register_config_command()
    assert command is not None
    config = json.loads(command[command.index("'") + 1 : command.rindex("'")])

    assert config["provider"]["custom"]["options"]["baseURL"] == (
        "https://custom.example.test/v1"
    )


@pytest.mark.parametrize(
    "provider,key_env",
    [
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("gemini", "GOOGLE_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
        ("bedrock", "AWS_ACCESS_KEY_ID"),
    ],
)
@pytest.mark.parametrize("fallback", ["OPENAI_BASE_URL", "OPENAI_API_BASE"])
def test_native_clients_ignore_foreign_endpoint_fallbacks(
    temp_dir, provider, key_env, fallback
):
    with patch.dict(
        "os.environ",
        {fallback: "https://unrelated.example/v1", key_env: "native-key"},
        clear=True,
    ):
        agent = MiMo(logs_dir=temp_dir, model_name=f"{provider}/model")
        command = agent._build_register_config_command()
        config = json.loads(command[command.index("'") + 1 : command.rindex("'")])
        access = agent.model_connection

    client_provider = {"bedrock": "amazon-bedrock", "gemini": "google"}.get(
        provider, provider
    )
    options = config["provider"][client_provider].get("options", {})
    assert "baseURL" not in options
    assert access.user_supplied_base_url is None


@pytest.mark.parametrize(
    "env,overrides",
    [
        ({"ANTHROPIC_BASE_URL": "https://selected.example"}, {}),
        (
            {"OPENAI_BASE_URL": "https://selected.example"},
            {"model_api_format": "openai_chat_completions"},
        ),
        (
            {"OPENAI_BASE_URL": "https://unrelated.example/v1"},
            {"base_url": "https://selected.example"},
        ),
    ],
)
def test_native_clients_keep_selected_endpoint_overrides(temp_dir, env, overrides):
    with patch.dict(
        "os.environ", {**env, "ANTHROPIC_API_KEY": "native-key"}, clear=True
    ):
        agent = MiMo(logs_dir=temp_dir, model_name="anthropic/model", **overrides)
        command = agent._build_register_config_command()
        config = json.loads(command[command.index("'") + 1 : command.rindex("'")])

    assert (
        config["provider"]["anthropic"]["options"]["baseURL"]
        == "https://selected.example"
    )


@pytest.fixture
def mimo(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    return MiMo(logs_dir=logs, model_name="custom/model")


def _turn(finish, *parts, timestamp=0):
    return [
        {"type": "step_start", "timestamp": timestamp},
        *({"type": kind, "part": part} for kind, part in parts),
        {"type": "step_finish", "part": finish},
    ]


def _write_events(mimo, events):
    (mimo.logs_dir / "mimo.txt").write_text(
        "\n".join(map(json.dumps, events)), encoding="utf-8"
    )


def test_stdout_only_reads_regular_files_inside_logs(mimo, tmp_path):
    outside = tmp_path / "other.txt"
    outside.write_text('{"type":"error","error":"outside"}', encoding="utf-8")
    stdout = mimo.logs_dir / "mimo.txt"
    stdout.symlink_to(outside)
    assert mimo._error_messages() == []

    stdout.unlink()
    stdout.mkdir()
    assert mimo._contained_file(stdout) is None
    assert mimo._parse_stdout() == []

    stdout.rmdir()
    inside = mimo.logs_dir / "saved.txt"
    inside.write_text('{"type":"error","error":"inside"}', encoding="utf-8")
    stdout.symlink_to(inside)
    assert mimo._error_messages() == ["inside"]


def test_stdout_skips_bad_records_and_decodes_valid_ones(mimo):
    depth = sys.getrecursionlimit() + 1
    (mimo.logs_dir / "mimo.txt").write_bytes(
        b'{"type":"error","error":"before"}\n'
        + b"[" * depth
        + b"0"
        + b"]" * depth
        + b'\nnull\n"hello"\n[]\n3\ntrue\nnot json\n{"type":"error","error":"\xff"}'
    )
    assert mimo._error_messages() == ["before", "\ufffd"]


def test_malformed_nested_events_keep_valid_steps(mimo):
    text = ("text", {"type": "text", "text": "kept"})
    tool = ("tool_use", {"type": "tool", "tool": "read", "callID": "1", "state": []})
    trajectory = mimo._convert_events_to_trajectory(
        _turn([], ("text", None), text, tool)
        + _turn({"tokens": "bad", "cost": 0.25}, text)
        + _turn({"tokens": {"input": 3, "cache": []}}, text)
    )
    assert [step.message for step in trajectory.steps] == ["kept"] * 3
    call = trajectory.steps[0].tool_calls[0]
    assert (call.function_name, call.arguments) == ("read", {})
    assert trajectory.final_metrics.total_prompt_tokens == 3
    assert trajectory.final_metrics.total_cost_usd == 0.25


@pytest.mark.parametrize(
    "invalid", [True, "0", float("nan"), float("inf"), 10**20, 10**400]
)
def test_invalid_timestamp_omitted_without_losing_turn(mimo, invalid):
    trajectory = mimo._convert_events_to_trajectory(
        _turn({}, timestamp=invalid) + _turn({}, timestamp=1234)
    )
    assert [step.timestamp for step in trajectory.steps] == [
        None,
        "1970-01-01T00:00:01.234000+00:00",
    ]


@pytest.mark.parametrize("invalid", [True, -4, "8", 1.5])
def test_invalid_token_fields_do_not_affect_valid_counts(mimo, invalid):
    bad = dict.fromkeys(("input", "output", "reasoning"), invalid)
    bad["cache"] = {"read": invalid, "write": invalid}
    trajectory = mimo._convert_events_to_trajectory(
        _turn({"tokens": bad})
        + _turn({"tokens": {**bad, "input": 4}})
        + _turn({"tokens": {"output": 3, "cache": {"read": 2, "write": 1}}})
    )
    first, second, third = trajectory.steps
    assert first.metrics is None
    assert second.metrics.extra is None
    assert third.metrics.extra == {"cache_write_tokens": 1}
    totals = trajectory.final_metrics
    assert totals.total_prompt_tokens == 6
    assert totals.total_completion_tokens == 3
    assert totals.total_cached_tokens == 2


@pytest.mark.parametrize(
    "invalid", [True, -0.5, "1.0", float("nan"), float("inf"), 10**400]
)
def test_invalid_cost_does_not_affect_valid_cost_or_tokens(mimo, invalid):
    trajectory = mimo._convert_events_to_trajectory(
        _turn({"cost": invalid, "tokens": {"output": 1}})
        + _turn({"cost": 0.25, "tokens": {"output": 2, "reasoning": 1}})
    )
    assert trajectory.steps[0].metrics.cost_usd is None
    assert trajectory.steps[1].metrics.extra == {"reasoning_tokens": 1}
    assert trajectory.final_metrics.total_cost_usd == 0.25
    assert trajectory.final_metrics.total_completion_tokens == 3


def test_cumulative_cost_overflow_omits_only_total_cost(mimo):
    turn = _turn({"cost": sys.float_info.max, "tokens": {"input": 1}})
    trajectory = mimo._convert_events_to_trajectory(turn * 2)
    assert [step.metrics.cost_usd for step in trajectory.steps] == [
        sys.float_info.max,
        sys.float_info.max,
    ]
    assert trajectory.final_metrics.total_cost_usd is None
    assert trajectory.final_metrics.total_prompt_tokens == 2


@pytest.mark.parametrize("has_events", [False, True])
def test_stale_trajectory_symlink_is_unlinked_not_followed(mimo, tmp_path, has_events):
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"original")
    path = mimo.logs_dir / "trajectory.json"
    path.symlink_to(outside)
    if has_events:
        _write_events(mimo, _turn({"tokens": {"input": 1}}))

    mimo.populate_context_post_run(AgentContext())

    assert outside.read_bytes() == b"original"
    assert not path.is_symlink()
    if has_events:
        metrics = json.loads(path.read_bytes())["final_metrics"]
        assert metrics["total_prompt_tokens"] == 1
    else:
        assert not path.exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires a FIFO")
def test_stdout_fifo_is_not_a_contained_file(mimo):
    path = mimo.logs_dir / "mimo.txt"
    os.mkfifo(path)
    assert mimo._contained_file(path) is None


def test_trajectory_open_failure_preserves_context_metrics(mimo):
    path = mimo.logs_dir / "trajectory.json"
    path.mkdir()
    _write_events(
        mimo,
        _turn({"tokens": {"input": 4, "output": 3, "cache": {"read": 2}}, "cost": 0.5}),
    )
    context = AgentContext()
    mimo.populate_context_post_run(context)
    assert path.is_dir()
    assert context.n_input_tokens == 6
    assert context.n_output_tokens == 3
    assert context.n_cache_tokens == 2
    assert context.cost_usd == 0.5
