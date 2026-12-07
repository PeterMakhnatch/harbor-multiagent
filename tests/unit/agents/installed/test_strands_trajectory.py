from typing import Any, cast

import pytest

from harbor.agents.installed.strands_trajectory import (
    _matching_agent_step,
    _step_usage,
    _tool_calls,
    _tool_results,
    convert_strands_to_atif,
)
from harbor.models.trajectories import Metrics, Step, ToolCall


@pytest.mark.parametrize(
    ("model_provider", "usage", "expected_prompt_tokens"),
    [
        (
            "strands.models.openai.OpenAIModel",
            {
                "inputTokens": 10,
                "cacheReadInputTokens": 2,
                "cacheWriteInputTokens": 1,
                "outputTokens": 4,
                "totalTokens": 14,
            },
            10,
        ),
        (
            "strands.models.anthropic.AnthropicModel",
            {
                "inputTokens": 10,
                "cacheReadInputTokens": 2,
                "cacheWriteInputTokens": 1,
                "outputTokens": 4,
                "totalTokens": 14,
            },
            13,
        ),
        (
            None,
            {
                "inputTokens": 10,
                "cacheReadInputTokens": 2,
                "cacheWriteInputTokens": 1,
                "outputTokens": 4,
                "totalTokens": 17,
            },
            13,
        ),
        (
            None,
            {
                "inputTokens": 10,
                "cacheReadInputTokens": 2,
                "cacheWriteInputTokens": 1,
                "outputTokens": 4,
            },
            13,
        ),
    ],
)
def test_usage_uses_provider_specific_cache_accounting(
    model_provider: str | None,
    usage: dict[str, int],
    expected_prompt_tokens: int,
):
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={
            "usage": usage,
            "observed_model": {"provider": model_provider},
        },
        events=[],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert trajectory.final_metrics is not None
    assert trajectory.final_metrics.total_prompt_tokens == expected_prompt_tokens
    assert trajectory.final_metrics.total_cached_tokens == 2
    assert trajectory.final_metrics.total_completion_tokens == 4


def test_anthropic_message_usage_includes_separate_cache_tokens():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={
            "usage": {},
            "observed_model": {"provider": "strands.models.anthropic.AnthropicModel"},
        },
        events=[
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Done."}],
                    "metadata": {
                        "usage": {
                            "inputTokens": 10,
                            "cacheReadInputTokens": 2,
                            "cacheWriteInputTokens": 1,
                            "outputTokens": 4,
                            "totalTokens": 14,
                        }
                    },
                },
            }
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert trajectory.steps[0].metrics is not None
    assert trajectory.steps[0].metrics.prompt_tokens == 13
    assert trajectory.final_metrics is not None
    assert trajectory.final_metrics.total_prompt_tokens == 13


def test_usage_fallback_excludes_preexisting_factory_context():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"usage": {"inputTokens": True, "outputTokens": -1, "totalTokens": 10}},
        events=[
            {
                "kind": "message",
                "is_preexisting_context": True,
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Earlier answer"}],
                    "metadata": {
                        "usage": {
                            "inputTokens": 100,
                            "outputTokens": 50,
                        }
                    },
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Current answer"}],
                    "metadata": {
                        "usage": {
                            "inputTokens": 7,
                            "cacheWriteInputTokens": 2,
                            "outputTokens": 3,
                        }
                    },
                },
            },
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert trajectory.final_metrics is not None
    assert trajectory.final_metrics.total_prompt_tokens == 9
    assert trajectory.final_metrics.total_completion_tokens == 3
    assert trajectory.final_metrics.total_cached_tokens == 0
    assert trajectory.final_metrics.extra == {"cache_write_input_tokens": 2}
    assert trajectory.steps[0].is_copied_context is None


def test_llm_call_count_distinguishes_context_model_and_deterministic_messages():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"usage": {}},
        events=[
            {
                "kind": "message",
                "is_preexisting_context": True,
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Factory context"}],
                    "metadata": {
                        "usage": {
                            "inputTokens": 1,
                            "outputTokens": 1,
                            "totalTokens": 2,
                        }
                    },
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Model output"}],
                    "metadata": {
                        "usage": {
                            "inputTokens": 2,
                            "outputTokens": 1,
                            "totalTokens": 3,
                        }
                    },
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Deterministic end turn"}],
                },
            },
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert [step.llm_call_count for step in trajectory.steps] == [None, 1, 0]
    assert all(step.is_copied_context is None for step in trajectory.steps)


def test_user_text_and_unmatched_tool_result_are_both_preserved():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"usage": {}},
        events=[
            {
                "kind": "message",
                "message": {
                    "role": "user",
                    "content": [
                        {"text": "Additional context"},
                        {
                            "toolResult": {
                                "toolUseId": "unknown-call",
                                "content": [{"text": "Unmatched output"}],
                            }
                        },
                    ],
                },
            }
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert trajectory.steps[0].message == "Additional context\nUnmatched output"


def test_reasoning_and_mixed_tool_result_content_are_preserved():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"usage": {}},
        events=[
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"reasoningContent": {"reasoningText": None}},
                        {"reasoningContent": {"reasoningText": "not an object"}},
                        {
                            "reasoningContent": {
                                "reasoningText": {"text": "Inspect the repository."}
                            }
                        },
                        {
                            "toolUse": {
                                "toolUseId": "call-1",
                                "name": "shell",
                                "input": {"command": "pwd"},
                            }
                        },
                    ],
                    "metadata": {
                        "usage": {
                            "inputTokens": 1,
                            "outputTokens": 1,
                            "totalTokens": 2,
                        }
                    },
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "toolResult": {
                                "toolUseId": "call-1",
                                "content": [
                                    {"json": {"path": "/workspace"}},
                                    17,
                                ],
                            }
                        }
                    ],
                },
            },
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    agent_step = trajectory.steps[0]
    assert agent_step.reasoning_content == "Inspect the repository."
    assert agent_step.observation is not None
    assert agent_step.observation.results[0].content == '{"path": "/workspace"}\n17'


def test_malformed_messages_and_tool_definitions_are_ignored():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={
            "usage": {},
            "observed_model": {"model_id": 42},
            "tools": [
                None,
                {"name": 17},
                {"name": "shell", "description": "Run a command."},
            ],
        },
        events=[
            cast(Any, None),
            cast(Any, []),
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": "not-a-block-list",
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "No usage available."}],
                    "metadata": {"usage": {}},
                },
            },
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert [step.message for step in trajectory.steps] == ["No usage available."]
    assert trajectory.agent.model_name is None
    assert trajectory.steps[0].metrics is None
    assert trajectory.agent.tool_definitions == [
        {
            "type": "function",
            "function": {
                "name": "shell",
                "description": "Run a command.",
            },
        }
    ]


def test_unmatched_results_cover_missing_ids_and_non_agent_steps():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"usage": {}},
        events=[
            {
                "kind": "message",
                "is_preexisting_context": True,
                "message": {
                    "role": "user",
                    "content": [{"text": "Factory context"}],
                },
            },
            {
                "kind": "message",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "toolResult": {
                                "content": [],
                            }
                        },
                        {
                            "toolResult": {
                                "toolUseId": "unknown-call",
                                "content": [{"text": "Unmatched output"}],
                            }
                        },
                    ],
                },
            },
        ],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert [step.message for step in trajectory.steps] == [
        "Factory context",
        "Unmatched output",
    ]
    assert all(step.is_copied_context is None for step in trajectory.steps)


def test_terminal_output_is_preserved_when_no_message_events_exist():
    trajectory = convert_strands_to_atif(
        instruction="Complete the task.",
        result={"output": "Done.", "usage": {}},
        events=[],
        agent_name="strands",
        agent_version="test",
        session_id="test-session",
    )

    assert [(step.source, step.message) for step in trajectory.steps] == [
        ("user", "Complete the task."),
        ("agent", "Done."),
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, {}),
        ('{"limit": 1}', {"limit": 1}),
        ("plain text", {"value": "plain text"}),
        ("[2]", {"value": "[2]"}),
        ([2], {"value": [2]}),
        (False, {"value": False}),
        (0, {"value": 0}),
    ],
)
def test_tool_call_preserves_non_object_arguments(value, expected):
    (call,) = _tool_calls([{"toolUse": {"input": value}}])
    assert call.arguments == expected


@pytest.mark.parametrize("call_id", [None, "", 12])
@pytest.mark.parametrize("content", [None, "text", {"text": "not a list"}])
def test_malformed_tool_results_do_not_supply_an_id_or_content(call_id, content):
    (result,) = _tool_results(
        [{"toolResult": {"toolUseId": call_id, "content": content}}]
    )
    assert result.source_call_id is None
    assert result.content is None


def test_empty_id_cannot_identify_an_agent_step():
    step = Step(
        step_id=1,
        source="agent",
        message="Calling a tool",
        tool_calls=[ToolCall(tool_call_id="", function_name="shell", arguments={})],
    )
    assert _matching_agent_step([step], "") is None


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (
            {
                "inputTokens": True,
                "outputTokens": False,
                "cacheReadInputTokens": -1,
                "cacheWriteInputTokens": "2",
                "totalTokens": 4,
            },
            None,
        ),
        (
            {
                "inputTokens": 5,
                "outputTokens": -1,
                "cacheReadInputTokens": 2,
                "cacheWriteInputTokens": True,
                "totalTokens": False,
            },
            (7, None, 2, None),
        ),
        ({"inputTokens": 0, "outputTokens": 0.5}, (0, None, 0, None)),
        ({"cacheWriteInputTokens": 0}, (0, None, 0, {"cache_write_input_tokens": 0})),
    ],
)
def test_step_and_final_metrics_accept_only_nonnegative_token_counts(usage, expected):
    trajectory = convert_strands_to_atif(
        instruction="Task",
        result={"usage": usage},
        events=[
            {
                "kind": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Done"}],
                    "metadata": {"usage": usage},
                },
            }
        ],
        agent_name="strands",
        agent_version="test",
        session_id=None,
    )
    step = trajectory.steps[0].metrics
    final = trajectory.final_metrics
    assert final is not None
    if expected is None:
        assert step is None
    else:
        assert step is not None
        assert (
            step.prompt_tokens,
            step.completion_tokens,
            step.cached_tokens,
            step.extra,
        ) == expected
    assert (
        final.total_prompt_tokens,
        final.total_completion_tokens,
        final.total_cached_tokens,
        final.extra,
    ) == (expected or (None, None, None, None))


@pytest.mark.parametrize("value", [True, False, -1, "3"])
def test_step_usage_ignores_invalid_cache_write_extras(value):
    step = Step(
        step_id=1,
        source="agent",
        message="Done",
        metrics=Metrics(prompt_tokens=7, extra={"cache_write_input_tokens": value}),
    )
    assert _step_usage([step], set()) == (7, None, None, None)
