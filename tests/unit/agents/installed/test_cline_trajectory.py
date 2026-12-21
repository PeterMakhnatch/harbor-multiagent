"""Unit tests for the Cline CLI → ATIF trajectory converter."""

import sys

import pytest

from harbor.agents.installed.cline.trajectory import convert_messages_to_trajectory
from harbor.models.trajectories import Trajectory


def _doc(messages: list[dict], session_id: str = "sess-1") -> dict:
    return {"sessionId": session_id, "messages": messages}


def test_converts_simple_text_exchange():
    doc = _doc(
        [
            {"role": "user", "content": "What is 2 + 2?", "ts": 1776890894000},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "4."}],
                "ts": 1776890895000,
                "modelInfo": {"id": "claude-sonnet-4-6", "provider": "anthropic"},
                "metrics": {
                    "inputTokens": 100,
                    "outputTokens": 10,
                    "cacheReadTokens": 80,
                    "cacheWriteTokens": 0,
                    "cost": 0.001,
                },
            },
        ]
    )

    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="1.0.0"
    )

    assert isinstance(traj, Trajectory)
    assert traj.schema_version == "ATIF-v1.6"
    assert traj.session_id == "sess-1"
    assert traj.agent.name == "cline-cli"
    assert traj.agent.model_name == "claude-sonnet-4-6"
    assert [s.step_id for s in traj.steps] == [1, 2]
    assert traj.steps[0].source == "user"
    assert traj.steps[0].message == "What is 2 + 2?"
    assert traj.steps[1].source == "agent"
    assert traj.steps[1].message == "4."
    assert traj.steps[1].model_name == "claude-sonnet-4-6"
    assert traj.steps[1].metrics is not None
    assert traj.steps[1].metrics.prompt_tokens == 100
    assert traj.steps[1].metrics.completion_tokens == 10
    assert traj.steps[1].metrics.cached_tokens == 80
    assert traj.steps[1].metrics.cost_usd == pytest.approx(0.001)
    assert traj.final_metrics is not None
    assert traj.final_metrics.total_steps == 2
    assert traj.final_metrics.total_prompt_tokens == 100
    assert traj.final_metrics.total_cost_usd == pytest.approx(0.001)


def test_folds_tool_result_into_agent_step_observation():
    doc = _doc(
        [
            {"role": "user", "content": "List files.", "ts": 1},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "I'll list them."},
                    {
                        "type": "tool_use",
                        "id": "call_abc",
                        "name": "run_commands",
                        "input": {"commands": ["ls"]},
                    },
                ],
                "ts": 2,
                "modelInfo": {"id": "m"},
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_abc",
                        "content": "file1\nfile2",
                    }
                ],
                "ts": 3,
            },
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "Done."}],
                "ts": 4,
                "modelInfo": {"id": "m"},
            },
        ]
    )

    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )

    # 3 steps: user, agent (with tool_call + observation), agent ("Done.")
    assert [s.source for s in traj.steps] == ["user", "agent", "agent"]
    agent_step = traj.steps[1]
    assert agent_step.tool_calls is not None
    assert agent_step.tool_calls[0].tool_call_id == "call_abc"
    assert agent_step.tool_calls[0].function_name == "run_commands"
    assert agent_step.tool_calls[0].arguments == {"commands": ["ls"]}
    assert agent_step.observation is not None
    assert agent_step.observation.results[0].source_call_id == "call_abc"
    assert agent_step.observation.results[0].content == "file1\nfile2"


def test_extracts_thinking_as_reasoning_content():
    doc = _doc(
        [
            {"role": "user", "content": "hi", "ts": 1},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "text": "let me think"},
                    {"type": "text", "text": "hello"},
                ],
                "ts": 2,
                "modelInfo": {"id": "m"},
            },
        ]
    )
    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )
    assert traj.steps[1].reasoning_content == "let me think"
    assert traj.steps[1].message == "hello"


def test_sequential_step_ids_and_validation_passes():
    doc = _doc(
        [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
            {"role": "user", "content": "c"},
            {"role": "assistant", "content": [{"type": "text", "text": "d"}]},
        ]
    )
    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )
    assert [s.step_id for s in traj.steps] == [1, 2, 3, 4]


def test_missing_metrics_produces_no_totals():
    doc = _doc(
        [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
        ]
    )
    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )
    fm = traj.final_metrics
    assert fm is not None
    assert fm.total_steps == 2
    assert fm.total_prompt_tokens is None
    assert fm.total_cost_usd is None


def test_user_message_with_mixed_text_and_tool_result_preserves_both():
    """A user message containing both a tool_result and extra text must not
    silently drop either: the result is attached to the prior agent step's
    observation, and the text becomes its own user step."""
    doc = _doc(
        [
            {"role": "user", "content": "Do it.", "ts": 1},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "call_1",
                        "name": "run",
                        "input": {"cmd": "ls"},
                    },
                ],
                "ts": 2,
                "modelInfo": {"id": "m"},
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_1",
                        "content": "file1",
                    },
                    {"type": "text", "text": "btw keep going"},
                ],
                "ts": 3,
            },
        ]
    )

    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )

    assert [s.source for s in traj.steps] == ["user", "agent", "user"]
    agent_step = traj.steps[1]
    assert agent_step.observation is not None
    assert agent_step.observation.results[0].source_call_id == "call_1"
    assert agent_step.observation.results[0].content == "file1"
    assert traj.steps[2].message == "btw keep going"


def test_user_message_with_orphan_tool_result_and_text_preserves_both():
    """An unmatched tool_result (no prior tool_use with that id) alongside text
    should fold the orphan into the user step's message, not drop it."""
    doc = _doc(
        [
            {"role": "user", "content": "hi", "ts": 1},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "hello"}],
                "ts": 2,
                "modelInfo": {"id": "m"},
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_missing",
                        "content": "stray",
                    },
                    {"type": "text", "text": "continue"},
                ],
                "ts": 3,
            },
        ]
    )

    traj = convert_messages_to_trajectory(
        doc, agent_name="cline-cli", agent_version="v"
    )

    assert [s.source for s in traj.steps] == ["user", "agent", "user"]
    last = traj.steps[2].message
    assert isinstance(last, str)
    assert "continue" in last
    assert "call_missing" in last
    assert "stray" in last


def test_empty_messages_raises():
    with pytest.raises(ValueError):
        convert_messages_to_trajectory(
            {"sessionId": "s", "messages": []},
            agent_name="cline-cli",
            agent_version="v",
        )


def _convert(*messages):
    return convert_messages_to_trajectory(
        _doc(list(messages)), agent_name="cline-cli", agent_version="v"
    )


@pytest.mark.parametrize("ts", [True, 10**400, 1e300, float("nan"), float("inf")])
def test_invalid_timestamp_omits_only_the_timestamp(ts):
    step = _convert({"role": "assistant", "content": "answer", "ts": ts}).steps[0]
    assert step.timestamp is None
    assert step.message == "answer"


@pytest.mark.parametrize("bad", [True, -1, "7", float("nan"), float("inf")])
def test_invalid_metrics_are_absent_from_step_and_totals(bad):
    fields = (
        "inputTokens",
        "outputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "cost",
    )
    traj = _convert({"role": "assistant", "metrics": dict.fromkeys(fields, bad)})
    assert traj.steps[0].metrics is None
    assert traj.final_metrics.model_dump(exclude_none=True) == {"total_steps": 1}


def test_partial_metrics_sum_only_reported_fields():
    traj = _convert(
        {"role": "user", "content": "q", "metrics": {"cost": 5}},
        {"role": "assistant", "metrics": {}},
        {"role": "assistant", "metrics": {"inputTokens": 2, "outputTokens": 1.0}},
        {"role": "assistant", "metrics": {"inputTokens": 3, "cacheReadTokens": 0}},
        {"role": "assistant", "metrics": {"cacheWriteTokens": 0, "cost": 10**400}},
    )
    assert traj.steps[1].metrics is None
    assert traj.steps[2].metrics.model_dump(exclude_none=True) == {"prompt_tokens": 2}
    assert traj.steps[4].metrics.model_dump(exclude_none=True) == {
        "extra": {"cache_write_tokens": 0}
    }
    assert traj.final_metrics.model_dump(exclude_none=True) == {
        "total_steps": 5,
        "total_prompt_tokens": 5,
        "total_cached_tokens": 0,
    }


def test_overflowed_cost_total_stays_absent_after_later_reports():
    costs = (sys.float_info.max, sys.float_info.max, 1)
    traj = _convert(*({"role": "assistant", "metrics": {"cost": c}} for c in costs))
    assert [step.metrics.cost_usd for step in traj.steps] == list(costs)
    assert traj.final_metrics.total_cost_usd is None


def test_invalid_model_ids_fall_back_to_first_nonempty_string():
    traj = _convert(
        *({"role": "assistant", "modelInfo": {"id": i}} for i in ("", 7, "m", []))
    )
    assert traj.agent.model_name == "m"
    assert [step.model_name for step in traj.steps] == ["m"] * 4


def test_non_object_session_raises_value_error():
    with pytest.raises(ValueError, match="object"):
        convert_messages_to_trajectory([], agent_name="cline-cli", agent_version="v")
