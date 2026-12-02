"""Tests for the Step model's ATIF-v1.7 additions.

Covers:
- Step.llm_call_count field
- validate_llm_call_count_zero_fields validator
"""

import pytest
from pydantic import ValidationError

from harbor.models.trajectories import (
    Metrics,
    Observation,
    ObservationResult,
    Step,
    ToolCall,
)


class TestStepLlmCallCount:
    """Tests for the Step.llm_call_count field."""

    def test_accepts_null_default(self):
        step = Step(step_id=1, source="user", message="hi")
        assert step.llm_call_count is None

    @pytest.mark.parametrize("count", [0, 1, 2, 10])
    def test_accepts_non_negative_counts(self, count: int):
        # Use source="user" for count=0 to avoid tripping the
        # llm_call_count=0 validator (exercised separately below).
        if count == 0:
            step = Step(step_id=1, source="user", message="hi", llm_call_count=0)
        else:
            step = Step(
                step_id=1,
                source="agent",
                message="x",
                llm_call_count=count,
            )
        assert step.llm_call_count == count

    def test_rejects_non_integer(self):
        with pytest.raises(ValidationError):
            Step(
                step_id=1,
                source="agent",
                message="x",
                llm_call_count="one",  # type: ignore[arg-type]
            )

    @pytest.mark.parametrize("count", [-1, -100])
    def test_rejects_negative_counts(self, count: int):
        # The RFC defines semantics only for null / 0 / 1 / >1. Negative
        # values are meaningless and must be rejected by the ge=0 constraint.
        with pytest.raises(ValidationError) as exc_info:
            Step(
                step_id=1,
                source="agent",
                message="x",
                llm_call_count=count,
            )
        assert "llm_call_count" in str(exc_info.value)


class TestLlmCallCountZeroValidator:
    """Tests for validate_llm_call_count_zero_fields.

    On a source:"agent" step with llm_call_count=0, metrics and
    reasoning_content MUST be absent. tool_calls, observation, and
    extra fields remain valid.
    """

    def test_accepts_deterministic_dispatch_with_tool_calls(self):
        step = Step(
            step_id=1,
            source="agent",
            message="",
            llm_call_count=0,
            tool_calls=[
                ToolCall(
                    tool_call_id="c1",
                    function_name="rule_based_router__dispatch",
                    arguments={"case": "premium_customer"},
                )
            ],
            observation=Observation(
                results=[ObservationResult(source_call_id="c1", content="routed")]
            ),
        )
        assert step.llm_call_count == 0
        assert step.metrics is None
        assert step.reasoning_content is None

    def test_rejects_metrics_on_zero_llm_call_count(self):
        with pytest.raises(ValidationError) as exc_info:
            Step(
                step_id=1,
                source="agent",
                message="x",
                llm_call_count=0,
                metrics=Metrics(prompt_tokens=1),
            )
        assert "metrics" in str(exc_info.value)
        assert "must be absent" in str(exc_info.value)

    def test_rejects_reasoning_content_on_zero_llm_call_count(self):
        with pytest.raises(ValidationError) as exc_info:
            Step(
                step_id=1,
                source="agent",
                message="x",
                llm_call_count=0,
                reasoning_content="thinking...",
            )
        assert "reasoning_content" in str(exc_info.value)
        assert "must be absent" in str(exc_info.value)

    def test_validator_scoped_to_agent_source(self):
        # llm_call_count=0 on a user step is a no-op for this validator.
        step = Step(step_id=1, source="user", message="hi", llm_call_count=0)
        assert step.llm_call_count == 0

    def test_non_zero_llm_call_count_permits_metrics(self):
        step = Step(
            step_id=1,
            source="agent",
            message="x",
            llm_call_count=2,
            metrics=Metrics(prompt_tokens=10, completion_tokens=5),
            reasoning_content="aggregated across 2 calls",
        )
        assert step.llm_call_count == 2
        assert step.metrics is not None


@pytest.mark.parametrize(
    "timestamp",
    [
        None,
        "2026-01-01T12:30:00Z",
        "2026-01-01T12:30:00+05:30",
        "2026-01-01T12:30:00.123456",
        "2026-01-01 12:30:00+00:00",
    ],
)
def test_timestamp_preserves_supported_iso_formats(timestamp):
    step = Step(step_id=1, source="user", message="", timestamp=timestamp)
    assert step.timestamp == timestamp


@pytest.mark.parametrize("separator", ["\x00", "\x1f", "\t", "\n", "\r", "\x7f"])
def test_timestamp_rejects_control_separator(separator):
    with pytest.raises(ValidationError, match="timestamp"):
        Step(
            step_id=1,
            source="user",
            message="",
            timestamp=f"2026-01-01{separator}12:30:00+00:00",
        )


@pytest.mark.parametrize("function_name", ["", "mcp__server.tool", "read file"])
def test_step_preserves_tool_only_messages_and_tool_names(function_name):
    step = Step(
        step_id=1,
        source="agent",
        message="",
        tool_calls=[
            ToolCall(tool_call_id="c1", function_name=function_name, arguments={})
        ],
    )
    assert step.message == ""
    assert step.tool_calls is not None
    assert step.tool_calls[0].function_name == function_name


@pytest.mark.parametrize("character", ["\x00", "\x1f", "\t", "\n", "\r", "\x7f"])
def test_step_rejects_control_characters_in_tool_names(character):
    with pytest.raises(ValidationError, match="function_name"):
        Step(
            step_id=1,
            source="agent",
            message="",
            tool_calls=[
                ToolCall(
                    tool_call_id="c1",
                    function_name=f"shell{character}command",
                    arguments={},
                )
            ],
        )


def test_step_preserves_terminal_transcripts_and_empty_content_arrays():
    transcript = "line 1\r\n\x1b[31mline 2\t\x00\x7f\x1b[0m"
    step = Step(
        step_id=1,
        source="agent",
        message=transcript,
        reasoning_content=transcript,
    )
    assert step.message == transcript
    assert step.reasoning_content == transcript
    assert Step(step_id=1, source="agent", message=[]).message == []


@pytest.mark.parametrize(
    "overrides",
    [{"step_id": 0}, {"step_id": -1}, {"source": "agent\x00"}],
)
def test_step_retains_step_id_and_source_constraints(overrides):
    payload = {"step_id": 1, "source": "agent", "message": ""}
    with pytest.raises(ValidationError):
        Step.model_validate(payload | overrides)
