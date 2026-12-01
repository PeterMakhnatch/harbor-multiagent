"""Unit tests for Claude Code per-message usage -> Metrics conversion."""

import json
import os
from unittest.mock import Mock

import pytest

from harbor.agents.installed.claude_code import ClaudeCode
from harbor.models.agent.context import AgentContext

_ANTHROPIC_MODEL = "anthropic/claude-sonnet-4-5"
_OPENROUTER_MODEL = "openrouter/anthropic/claude-sonnet-4.5"
_BARE_MODEL = "claude-sonnet-4-5"
_CUSTOM_URL = "https://gateway.example.test/v1"


def _run(
    temp_dir,
    monkeypatch,
    model_name,
    transcript_models,
    *,
    base_url=None,
    env=None,
    pricing=None,
    stdout_cost=30.0,
):
    monkeypatch.setattr(
        os, "environ", {"LITELLM_LOCAL_MODEL_COST_MAP": "True", **(env or {})}
    )
    pricing = pricing if pricing is not None else Mock(return_value=(0.01, 0.02))
    monkeypatch.setattr("litellm.cost_per_token", pricing)
    agent = ClaudeCode(logs_dir=temp_dir, model_name=model_name, base_url=base_url)
    session_dir = temp_dir / "sessions" / "projects" / "-workspace"
    session_dir.mkdir(parents=True)
    events = [
        {
            "type": "assistant",
            "timestamp": f"2026-01-01T00:00:0{index}Z",
            "sessionId": "test-session",
            "version": "2.1.50",
            "message": {
                "id": f"msg_{index}",
                "role": "assistant",
                "content": [{"type": "text", "text": f"Response {index}."}],
                "usage": {"input_tokens": 100, "output_tokens": 50},
                **({"model": model} if model is not None else {}),
            },
        }
        for index, model in enumerate(transcript_models)
    ]
    (session_dir / "session.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n"
    )
    if stdout_cost is not None:
        (temp_dir / "claude-code.txt").write_text(
            json.dumps({"type": "result", "total_cost_usd": stdout_cost}) + "\n"
        )
    context = AgentContext()
    agent.populate_context_post_run(context)
    trajectory = json.loads((temp_dir / "trajectory.json").read_text())
    return trajectory, context, pricing


def _assert_costs(result, total, source, step_costs):
    trajectory, context, _ = result
    metrics = trajectory["final_metrics"]
    expected = pytest.approx(total) if total is not None else None
    assert metrics.get("total_cost_usd") == expected
    assert metrics.get("extra", {}).get("cost_source") == source
    assert context.cost_usd == expected
    steps = [step for step in trajectory["steps"] if step["source"] == "agent"]
    assert [step["metrics"].get("cost_usd") for step in steps] == step_costs


class TestBuildMetricsNoneUsage:
    """`_build_metrics` must tolerate usage fields that are present but ``None``.

    A streaming response interrupted mid-flight (e.g. the agent is killed on
    timeout) can emit a usage object like ``{"output_tokens": null, ...}``. The
    field is present, so ``dict.get(key, 0)`` returns ``None`` rather than the
    default, and the downstream arithmetic used to raise ``TypeError: int +
    NoneType`` — aborting the entire trajectory conversion and discarding token
    accounting for the whole trial.
    """

    def test_none_output_tokens_does_not_raise(self):
        metrics = ClaudeCode._build_metrics(
            {
                "input_tokens": 100,
                "output_tokens": None,
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
            }
        )
        assert metrics is not None
        assert metrics.prompt_tokens == 100
        assert metrics.completion_tokens == 0
        assert metrics.cached_tokens == 0

    def test_none_input_tokens_does_not_raise(self):
        metrics = ClaudeCode._build_metrics({"input_tokens": None, "output_tokens": 50})
        assert metrics is not None
        assert metrics.prompt_tokens == 0
        assert metrics.completion_tokens == 50

    def test_complete_usage_sums_input_and_cache(self):
        metrics = ClaudeCode._build_metrics(
            {
                "input_tokens": 1000,
                "output_tokens": 200,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 5,
            }
        )
        assert metrics is not None
        # prompt total = input + cache read + cache creation
        assert metrics.prompt_tokens == 1035
        assert metrics.completion_tokens == 200
        assert metrics.cached_tokens == 30

    def test_non_dict_usage_returns_none(self):
        assert ClaudeCode._build_metrics(None) is None
        assert ClaudeCode._build_metrics("not-a-dict") is None


class TestEndpointCostSelection:
    @pytest.mark.parametrize("stdout_cost", [30.0, None])
    @pytest.mark.parametrize(
        ("model_name", "base_url", "env"),
        [
            (_ANTHROPIC_MODEL, None, {}),
            (_ANTHROPIC_MODEL, "https://api.anthropic.com/", {}),
            ("bedrock/anthropic.claude-sonnet-4-5-v1:0", None, {}),
            (
                _ANTHROPIC_MODEL,
                None,
                {
                    "CLAUDE_CODE_USE_BEDROCK": "1",
                    "ANTHROPIC_BASE_URL": _CUSTOM_URL,
                },
            ),
        ],
    )
    def test_native_cost_precedence(
        self, temp_dir, monkeypatch, model_name, base_url, env, stdout_cost
    ):
        result = _run(
            temp_dir,
            monkeypatch,
            model_name,
            [_BARE_MODEL],
            base_url=base_url,
            env=env,
            stdout_cost=stdout_cost,
        )
        expected = stdout_cost if stdout_cost is not None else 0.03
        source = None if stdout_cost is not None else "litellm_estimate"
        _assert_costs(result, expected, source, [0.03])

    @pytest.mark.parametrize(
        ("model_name", "base_url", "env", "transcript_model"),
        [
            (_OPENROUTER_MODEL, None, {}, _BARE_MODEL),
            (_OPENROUTER_MODEL, None, {}, "sonnet"),
            (_OPENROUTER_MODEL, None, {}, None),
            (_ANTHROPIC_MODEL, _CUSTOM_URL, {}, _BARE_MODEL),
            (
                _ANTHROPIC_MODEL,
                None,
                {"ANTHROPIC_BASE_URL": _CUSTOM_URL},
                _BARE_MODEL,
            ),
        ],
    )
    def test_custom_routes_use_litellm(
        self, temp_dir, monkeypatch, model_name, base_url, env, transcript_model
    ):
        result = _run(
            temp_dir,
            monkeypatch,
            model_name,
            [transcript_model],
            base_url=base_url,
            env=env,
        )
        _assert_costs(result, 0.03, "litellm_estimate", [0.03])
        models = [call.kwargs["model"] for call in result[2].call_args_list]
        assert models == [model_name]

    def test_distinct_step_models(self, temp_dir, monkeypatch):
        haiku = "openrouter/anthropic/claude-haiku-4.5"
        result = _run(
            temp_dir,
            monkeypatch,
            _OPENROUTER_MODEL,
            [haiku, None, "haiku"],
            env={"ANTHROPIC_DEFAULT_HAIKU_MODEL": "anthropic/claude-haiku-4.5"},
        )
        _assert_costs(result, 0.09, "litellm_estimate", [0.03, 0.03, 0.03])
        models = [call.kwargs["model"] for call in result[2].call_args_list]
        assert models == [haiku, _OPENROUTER_MODEL, haiku]

    def test_unpriceable_custom_route(self, temp_dir, monkeypatch):
        model = "openrouter/vendor/unlisted-model"
        pricing = Mock(side_effect=ValueError("unknown model"))
        result = _run(
            temp_dir, monkeypatch, model, ["vendor/unlisted-model"], pricing=pricing
        )
        _assert_costs(result, None, None, [None])
        assert result[2].call_args.kwargs["model"] == model
