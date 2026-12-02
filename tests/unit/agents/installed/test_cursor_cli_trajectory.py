"""Unit tests for Cursor CLI ATIF trajectory conversion (v1.7 semantics)."""

import json
from pathlib import Path

import litellm
import pytest
from pydantic import ValidationError

from harbor.agents.installed.cursor_cli import (
    CursorCli,
    CursorResult,
    CursorTokenPricing,
    CursorToolCall,
    CursorUsage,
    Event,
)
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Step

MODEL = "anthropic/claude-sonnet-4-5"


def _system(session_id="sess-1"):
    return {
        "type": "system",
        "subtype": "init",
        "session_id": session_id,
        "model": MODEL,
    }


def _assistant(text, *, model_call_id=None, ts=1_767_225_600_000):
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        "session_id": "sess-1",
        "model_call_id": model_call_id,
        "timestamp_ms": ts,
    }


def _thinking(text, ts=1_767_225_600_000):
    return {
        "type": "thinking",
        "subtype": "delta",
        "text": text,
        "session_id": "sess-1",
        "timestamp_ms": ts,
    }


def _tool_call(call_id, model_call_id, ts=1_767_225_601_000):
    return {
        "type": "tool_call",
        "subtype": "completed",
        "call_id": call_id,
        "model_call_id": model_call_id,
        "session_id": "sess-1",
        "timestamp_ms": ts,
        "tool_call": {
            "shellToolCall": {
                "args": {"command": "ls"},
                "result": {"success": {"stdout": "README.md"}},
            }
        },
    }


class TestCursorCliTrajectoryV17:
    def test_tool_calls_join_their_api_turn_step(self, temp_dir):
        agent = CursorCli(logs_dir=temp_dir, model_name=MODEL)
        events = [
            _system(),
            _thinking("Let me look around."),
            _assistant("Checking files.", model_call_id="mc-1"),
            _tool_call("tc-1", "mc-1"),
            _tool_call("tc-2", "mc-1", ts=1_767_225_602_000),
        ]

        trajectory = agent._convert_events_to_trajectory(events)

        assert trajectory.schema_version == "ATIF-v1.7"
        agent_steps = [s for s in trajectory.steps if s.source == "agent"]
        assert len(agent_steps) == 1
        step = agent_steps[0]
        assert step.message == "Checking files."
        assert step.reasoning_content == "Let me look around."
        assert step.tool_calls is not None and len(step.tool_calls) == 2
        assert step.llm_call_count == 1
        assert step.model_name == MODEL
        assert step.timestamp is not None

    def test_implicit_step_for_orphan_tool_call_keeps_timestamp_and_thinking(
        self, temp_dir
    ):
        agent = CursorCli(logs_dir=temp_dir, model_name=MODEL)
        events = [
            _system(),
            _thinking("Silent turn."),
            _tool_call("tc-1", "mc-orphan"),
        ]

        trajectory = agent._convert_events_to_trajectory(events)

        (step,) = trajectory.steps
        assert step.source == "agent"
        assert step.message == ""
        assert step.reasoning_content == "Silent turn."
        assert step.llm_call_count == 1
        assert step.timestamp is not None

    def test_trailing_thinking_becomes_final_step(self, temp_dir):
        agent = CursorCli(logs_dir=temp_dir, model_name=MODEL)
        events = [
            _system(),
            _assistant("Done.", model_call_id="mc-1"),
            _thinking("Unflushed final thought."),
        ]

        trajectory = agent._convert_events_to_trajectory(events)

        last = trajectory.steps[-1]
        assert last.source == "agent"
        assert last.message == ""
        assert last.reasoning_content == "Unflushed final thought."
        assert last.llm_call_count == 1

    def test_whitespace_only_trailing_thinking_is_dropped(self, temp_dir):
        agent = CursorCli(logs_dir=temp_dir, model_name=MODEL)
        events = [
            _system(),
            _assistant("Done.", model_call_id="mc-1"),
            _thinking("   "),
        ]

        trajectory = agent._convert_events_to_trajectory(events)

        # A truncated stream ending in a whitespace-only thinking delta must
        # not produce an empty agent step.
        assert len(trajectory.steps) == 1
        assert trajectory.steps[0].message == "Done."


_TOKENS = {
    "inputTokens": 2,
    "outputTokens": 3,
    "cacheReadTokens": 4,
    "cacheWriteTokens": 5,
}
_INVALID_AMOUNTS = [False, True, -1, float("nan"), float("inf"), -float("inf")]


def _result(usage=None):
    return {
        "type": "result",
        "subtype": "success",
        "session_id": "sess-1",
        "duration_ms": 100,
        "duration_api_ms": 50,
        "is_error": False,
        "result": "Done",
        "usage": usage,
    }


def test_stdout_reads_only_objects_and_replaces_invalid_utf8(tmp_path):
    agent = CursorCli(logs_dir=tmp_path, model_name=MODEL)
    log = tmp_path / "stream"
    log.write_bytes(b'[]\n42\ntrue\n"string"\nnull\nbroken\n{"text":"\xff"}\n{}\n')
    (tmp_path / "cursor-cli.txt").symlink_to(log)
    assert agent._parse_stdout() == [{"text": "\ufffd"}, {}]


@pytest.mark.parametrize("kind", ["missing", "empty", "corrupt", "directory", "escape"])
def test_unusable_stdout_removes_stale_trajectory(tmp_path, kind):
    logs = tmp_path / "logs"
    logs.mkdir()
    agent = CursorCli(logs_dir=logs, model_name=MODEL)
    trajectory = logs / "trajectory.json"
    trajectory.write_text("stale")
    stdout = logs / "cursor-cli.txt"
    if kind == "escape":
        external = tmp_path / "external"
        external.write_text(json.dumps(_assistant("outside")))
        stdout.symlink_to(external)
    elif kind == "directory":
        stdout.mkdir()
    elif kind in ("empty", "corrupt"):
        stdout.write_text("" if kind == "empty" else "broken\nnull")

    agent.populate_context_post_run(AgentContext())
    assert not trajectory.exists()


def test_out_of_range_timestamps_keep_steps_and_skip_non_dicts(tmp_path):
    agent = CursorCli(logs_dir=tmp_path, model_name=MODEL)
    trajectory = agent._convert_events_to_trajectory(
        [None, [], 5, _assistant("Done", ts=10**400), _tool_call("tc", "mc", ts=10**20)]
    )
    assistant, orphan = trajectory.steps
    assert assistant.message == "Done"
    assert assistant.timestamp is None
    assert orphan.tool_calls[0].tool_call_id == "tc"
    assert orphan.timestamp is None


def test_tool_call_initializes_missing_observation(tmp_path):
    step = Step(step_id=1, source="agent", message="", tool_calls=[])
    CursorCli._apply_tool_call_event(
        CursorToolCall.model_validate(_tool_call("tc", "mc")), step
    )
    assert step.observation.results[0].source_call_id == "tc"
    assert json.loads(step.observation.results[0].content) == {
        "success": {"stdout": "README.md"}
    }


@pytest.mark.parametrize("field", [*_TOKENS, "totalCost", "cost"])
@pytest.mark.parametrize("value", _INVALID_AMOUNTS)
def test_usage_rejects_invalid_amounts(field, value):
    with pytest.raises(ValidationError):
        CursorUsage.model_validate({**_TOKENS, field: value})


@pytest.mark.parametrize("field", ["duration_ms", "duration_api_ms"])
@pytest.mark.parametrize("value", _INVALID_AMOUNTS)
def test_result_rejects_invalid_durations(field, value):
    with pytest.raises(ValidationError):
        CursorResult.model_validate({**_result(), field: value})


@pytest.mark.parametrize(
    "event",
    [
        _assistant("ok"),
        _thinking("thought"),
        _tool_call("tc", "mc"),
        {"type": "interaction_query", "session_id": "sess-1"},
    ],
)
def test_event_timestamps_reject_bool_but_accept_pre_epoch(event):
    Event.validate_python({**event, "timestamp_ms": -1})
    with pytest.raises(ValidationError):
        Event.validate_python({**event, "timestamp_ms": False})


@pytest.mark.parametrize("field", ["input", "output", "cache_read", "cache_write"])
@pytest.mark.parametrize("value", _INVALID_AMOUNTS)
def test_token_pricing_rejects_invalid_rates(field, value):
    with pytest.raises(ValidationError):
        CursorTokenPricing.model_validate({"input": 2, "output": 6, field: value})


@pytest.mark.parametrize(
    "field",
    [
        "input_cost_per_token",
        "output_cost_per_token",
        "cache_read_input_token_cost",
        "cache_creation_input_token_cost",
    ],
)
@pytest.mark.parametrize("value", _INVALID_AMOUNTS)
def test_invalid_litellm_rate_keeps_token_totals_without_cost(
    tmp_path, monkeypatch, field, value
):
    agent = CursorCli(logs_dir=tmp_path, model_name=MODEL)
    monkeypatch.setitem(
        litellm.model_cost,
        MODEL,
        {"input_cost_per_token": 1, "output_cost_per_token": 2, field: value},
    )
    fm = agent._convert_events_to_trajectory(
        [_assistant("ok"), _result(_TOKENS)]
    ).final_metrics
    assert fm.total_prompt_tokens == 11
    assert fm.total_cost_usd is None
    assert "cost_source" not in fm.extra


@pytest.mark.parametrize(
    "usage",
    [
        {**_TOKENS, "inputTokens": 10**400},
        {**_TOKENS, "inputTokens": 10**308},
        {**_TOKENS, "totalCost": 1e308},
    ],
)
def test_overflowing_cost_does_not_discard_usage(tmp_path, usage):
    agent = CursorCli(
        logs_dir=tmp_path, model_name=MODEL, pricing={"input": 2e6, "output": 6}
    )
    fm = agent._convert_events_to_trajectory(
        [_assistant("ok"), _result(usage), _result(usage)]
    ).final_metrics
    assert fm.total_completion_tokens == 6
    assert fm.total_cost_usd is None
    assert "cost_source" not in fm.extra


@pytest.mark.parametrize("unlink_fails", [False, True])
def test_trajectory_symlink_never_overwrites_target_and_context_survives(
    tmp_path, monkeypatch, unlink_fails
):
    logs = tmp_path / "logs"
    logs.mkdir()
    agent = CursorCli(
        logs_dir=logs, model_name=MODEL, pricing={"input": 2, "output": 6}
    )
    (logs / "cursor-cli.txt").write_text(
        "\n".join(map(json.dumps, [_assistant("ok"), _result(_TOKENS)]))
    )
    target = tmp_path / "protected"
    target.write_text("unchanged")
    trajectory = logs / "trajectory.json"
    trajectory.symlink_to(target)
    if unlink_fails:

        def deny_unlink(self, missing_ok=False):
            raise PermissionError("cannot unlink")

        monkeypatch.setattr(Path, "unlink", deny_unlink)

    context = AgentContext()
    agent.populate_context_post_run(context)
    assert target.read_text() == "unchanged"
    assert trajectory.is_symlink() == unlink_fails
    if not unlink_fails:
        assert json.loads(trajectory.read_text())["steps"][0]["message"] == "ok"
    assert context.n_input_tokens == 11
    assert context.n_output_tokens == 3
    assert context.n_cache_tokens == 4
    assert context.cost_usd == pytest.approx(40e-6)


@pytest.mark.parametrize("results", [[], [_result()]])
def test_missing_usage_remains_unknown(tmp_path, results):
    agent = CursorCli(logs_dir=tmp_path, model_name=MODEL)
    (tmp_path / "cursor-cli.txt").write_text(
        "\n".join(map(json.dumps, [_assistant("ok"), *results]))
    )
    context = AgentContext(
        n_input_tokens=1, n_output_tokens=1, n_cache_tokens=1, cost_usd=1.0
    )
    agent.populate_context_post_run(context)
    assert context.n_input_tokens is None
    assert context.n_output_tokens is None
    assert context.n_cache_tokens is None
    assert context.cost_usd is None
