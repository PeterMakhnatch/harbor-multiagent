"""Unit tests for Copilot CLI token and cost capture from --usage-output-file."""

import json
from pathlib import Path, PurePosixPath
from typing import Any
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed.copilot_cli import CopilotCli
from harbor.models.agent.context import AgentContext


def _model_metrics(
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int = 0,
    nano_aiu: float | None = None,
    status: str | None = "complete",
) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "requests": {"count": 1, "cost": 1},
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": cache_write,
            "reasoningTokens": reasoning,
        },
    }
    if nano_aiu is not None:
        metrics["totalNanoAiu"] = nano_aiu
    if status is not None:
        metrics["aiCreditsStatus"] = status
    return metrics


def _snapshot(
    model_metrics: dict[str, dict[str, Any]],
    *,
    premium_requests: float = 1,
    status: str = "complete",
    session_start_time: str = "2026-10-30T00:57:05.400Z",
) -> dict[str, Any]:
    return {
        "totalPremiumRequestCost": premium_requests,
        "aiCreditsStatus": status,
        "sessionStartTime": session_start_time,
        "modelMetrics": model_metrics,
    }


# Shape and values from a real Copilot CLI 1.0.105 run.
_REAL_SNAPSHOT = _snapshot(
    {
        "gpt-6.1-sol": _model_metrics(
            input_tokens=16198,
            output_tokens=5,
            cache_write=16195,
            nano_aiu=4054350000,
        )
    }
)

_STDOUT_EVENTS = [
    {"type": "user.message", "id": "u1", "data": {"content": "Fix it"}},
    {
        "type": "assistant.message",
        "id": "a1",
        "data": {"model": "gpt-6.1-sol", "content": "Done.", "toolRequests": []},
    },
    {"type": "result", "sessionId": "sess-1", "exitCode": 0, "usage": {}},
]


def _populate(
    temp_dir: Path,
    usage: dict[str, Any] | str | None,
    *,
    baseline: dict[str, Any] | str | None = None,
) -> AgentContext:
    (temp_dir / "copilot-cli.jsonl").write_text(
        "\n".join(json.dumps(event) for event in _STDOUT_EVENTS) + "\n"
    )
    if usage is not None:
        (temp_dir / "copilot-usage.json").write_text(
            usage if isinstance(usage, str) else json.dumps(usage)
        )
    if baseline is not None:
        (temp_dir / "copilot-usage-baseline.json").write_text(
            baseline if isinstance(baseline, str) else json.dumps(baseline)
        )
    context = AgentContext()
    CopilotCli(logs_dir=temp_dir, model_name="gpt-6.1-sol").populate_context_post_run(
        context
    )
    return context


def _commands(mock_env: AsyncMock) -> list[str]:
    return [call.kwargs.get("command", "") for call in mock_env.exec.call_args_list]


class TestCopilotCliUsageFile:
    def test_snapshot_populates_tokens_cost_and_trajectory(self, temp_dir):
        context = _populate(temp_dir, _REAL_SNAPSHOT)

        assert context.n_input_tokens == 16198
        assert context.n_cache_tokens == 0
        assert context.n_output_tokens == 5
        assert context.cost_usd == pytest.approx(0.0405435)
        assert context.model_usage is not None
        model_usage = context.model_usage["gpt-6.1-sol"]
        assert model_usage.n_input_tokens == 16198
        assert model_usage.cost_usd == pytest.approx(0.0405435)
        assert context.metadata is not None
        assert context.metadata["copilot_usage"] == {
            "source": "usage-output-file",
            "premium_requests": 1,
            "ai_credits_status": "complete",
            "nano_aiu": 4054350000,
            "cache_write_tokens": 16195,
            "reasoning_tokens": 0,
        }

        final_metrics = json.loads((temp_dir / "trajectory.json").read_text())[
            "final_metrics"
        ]
        assert final_metrics["total_prompt_tokens"] == 16198
        assert final_metrics["total_cached_tokens"] == 0
        assert final_metrics["total_completion_tokens"] == 5
        assert final_metrics["total_cost_usd"] == pytest.approx(0.0405435)
        assert final_metrics["extra"]["copilot_usage"]["cache_write_tokens"] == 16195

    def test_sums_models_and_counts_cache_reads(self, temp_dir):
        context = _populate(
            temp_dir,
            _snapshot(
                {
                    "claude-opus-5.5": _model_metrics(
                        input_tokens=1000,
                        output_tokens=50,
                        cache_read=600,
                        cache_write=300,
                        nano_aiu=2e9,
                    ),
                    "gpt-6.1-sol": _model_metrics(
                        input_tokens=200, output_tokens=10, cache_read=100, nano_aiu=1e9
                    ),
                }
            ),
        )

        assert context.n_input_tokens == 1200
        assert context.n_cache_tokens == 700
        assert context.n_output_tokens == 60
        assert context.cost_usd == pytest.approx(0.03)
        assert context.model_usage is not None
        assert set(context.model_usage) == {"claude-opus-5.5", "gpt-6.1-sol"}

    @pytest.mark.parametrize(
        "usage",
        [
            _snapshot(
                {
                    "byok-model": _model_metrics(input_tokens=10, output_tokens=1),
                    "gpt-6.1-sol": _model_metrics(
                        input_tokens=10, output_tokens=1, nano_aiu=1e9
                    ),
                }
            ),
            _snapshot(
                {
                    "gpt-6.1-sol": _model_metrics(
                        input_tokens=10, output_tokens=1, nano_aiu=1e9
                    )
                },
                status="partial",
            ),
        ],
        ids=["unpriced-model", "partial-credits"],
    )
    def test_incomplete_pricing_leaves_cost_unknown(self, temp_dir, usage):
        context = _populate(temp_dir, usage)

        assert context.n_input_tokens == sum(
            metrics["usage"]["inputTokens"]
            for metrics in usage["modelMetrics"].values()
        )
        assert context.cost_usd is None
        assert context.metadata is not None
        assert context.metadata["copilot_usage"]["nano_aiu"] is None

    def test_resumed_run_subtracts_baseline_from_same_session(self, temp_dir):
        baseline = _snapshot(
            {
                "gpt-6.1-sol": _model_metrics(
                    input_tokens=1000, output_tokens=40, cache_read=200, nano_aiu=1e9
                )
            }
        )
        current = _snapshot(
            {
                "gpt-6.1-sol": _model_metrics(
                    input_tokens=2500, output_tokens=90, cache_read=900, nano_aiu=3e9
                ),
                "claude-haiku-5.5": _model_metrics(
                    input_tokens=100, output_tokens=5, nano_aiu=1e8
                ),
            },
            premium_requests=3,
        )

        context = _populate(temp_dir, current, baseline=baseline)

        assert context.n_input_tokens == 1600
        assert context.n_cache_tokens == 700
        assert context.n_output_tokens == 55
        assert context.cost_usd == pytest.approx(0.021)
        assert context.metadata is not None
        assert context.metadata["copilot_usage"]["premium_requests"] == 2

    def test_baseline_from_another_session_is_ignored(self, temp_dir):
        baseline = _snapshot(
            {"gpt-6.1-sol": _model_metrics(input_tokens=1000, output_tokens=40)},
            session_start_time="2026-10-29T00:00:00.000Z",
        )

        context = _populate(temp_dir, _REAL_SNAPSHOT, baseline=baseline)

        assert context.n_input_tokens == 16198
        assert context.n_output_tokens == 5

    def test_invalid_baseline_falls_back_to_full_snapshot(self, temp_dir):
        context = _populate(temp_dir, _REAL_SNAPSHOT, baseline="{not json")

        assert context.n_input_tokens == 16198
        assert context.n_output_tokens == 5
        assert context.cost_usd is not None

    @pytest.mark.parametrize("usage", [None, "{not json"], ids=["missing", "invalid"])
    def test_missing_or_invalid_usage_keeps_existing_behavior(self, temp_dir, usage):
        context = _populate(temp_dir, usage)

        assert context.n_input_tokens is None
        assert context.n_cache_tokens is None
        assert context.n_output_tokens == 0
        assert context.cost_usd is None
        assert context.model_usage is None
        assert "copilot_usage" not in (context.metadata or {})
        assert (temp_dir / "trajectory.json").exists()


@pytest.mark.parametrize(
    "filename", ["copilot-usage.json", "copilot-usage-baseline.json"]
)
def test_usage_ignores_escaping_symlinks(tmp_path, filename):
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "snapshot.json"
    outside.write_text(json.dumps(_REAL_SNAPSHOT))
    (logs / filename).symlink_to(outside)

    if filename == "copilot-usage.json":
        context = _populate(logs, None)
        assert context.n_input_tokens is None
        assert context.n_output_tokens == 0
        assert context.cost_usd is None
    else:
        context = _populate(logs, _REAL_SNAPSHOT)
        assert context.n_input_tokens == 16198
        assert context.cost_usd == pytest.approx(0.0405435)


def test_escaping_jsonl_cannot_produce_or_leave_a_stale_trajectory(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "events"
    outside.write_text(json.dumps(_STDOUT_EVENTS[0]))
    (logs / "copilot-cli.jsonl").symlink_to(outside)
    atif = logs / "trajectory.json"
    atif.write_text("stale trajectory")

    context = AgentContext()
    CopilotCli(logs_dir=logs).populate_context_post_run(context)
    assert not atif.exists()
    assert context.n_output_tokens is None


def test_reads_contained_logs_with_utf8_replacement(tmp_path):
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "events").write_bytes(
        b'{"type":"user.message","data":{"content":"\xff"}}'
    )
    (tmp_path / "copilot-cli.jsonl").symlink_to(nested / "events")
    (tmp_path / "copilot-usage.json").write_bytes(
        json.dumps(_REAL_SNAPSHOT).encode().replace(b"gpt-6.1-sol", b"model-\xff")
    )

    context = AgentContext()
    CopilotCli(logs_dir=tmp_path).populate_context_post_run(context)
    assert context.model_usage["model-\ufffd"].n_input_tokens == 16198
    assert (
        json.loads((tmp_path / "trajectory.json").read_text())["steps"][0]["message"]
        == "\ufffd"
    )


def test_nonregular_logs_do_not_mask_valid_usage(tmp_path):
    (tmp_path / "copilot-cli.jsonl").mkdir()
    (tmp_path / "copilot-usage-baseline.json").mkdir()
    (tmp_path / "copilot-usage.json").write_text(json.dumps(_REAL_SNAPSHOT))
    context = AgentContext()
    CopilotCli(logs_dir=tmp_path).populate_context_post_run(context)
    assert context.n_input_tokens == 16198
    assert not (tmp_path / "trajectory.json").exists()


def test_trajectory_write_refuses_new_symlink_and_keeps_context(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    atif = logs / "trajectory.json"
    outside = tmp_path / "keep.txt"
    outside.write_text("keep")
    original_unlink = Path.unlink

    def replace_after_unlink(path, *, missing_ok=False):
        original_unlink(path, missing_ok=missing_ok)
        if path == atif:
            path.symlink_to(outside)

    monkeypatch.setattr(Path, "unlink", replace_after_unlink)
    context = _populate(logs, _REAL_SNAPSHOT)
    assert atif.is_symlink()
    assert outside.read_text() == "keep"
    assert context.n_output_tokens == 5
    assert context.cost_usd == pytest.approx(0.0405435)


@pytest.mark.parametrize(
    "counter",
    [
        "inputTokens",
        "outputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "reasoningTokens",
    ],
)
@pytest.mark.parametrize("invalid", [True, -1, 1.0, "1"])
def test_invalid_snapshot_token_rejects_usage(tmp_path, counter, invalid):
    metrics = _model_metrics(input_tokens=7, output_tokens=3)
    metrics["usage"][counter] = invalid
    context = _populate(tmp_path, _snapshot({"model": metrics}))
    assert context.model_usage is None
    assert context.n_input_tokens is None
    assert context.n_output_tokens == 0


@pytest.mark.parametrize("field", ["totalNanoAiu", "totalPremiumRequestCost"])
@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf"), "1"])
def test_invalid_snapshot_amount_rejects_usage(tmp_path, field, invalid):
    metrics = _model_metrics(input_tokens=7, output_tokens=3)
    snapshot = _snapshot({"model": metrics})
    (metrics if field == "totalNanoAiu" else snapshot)[field] = invalid
    context = _populate(tmp_path, snapshot)
    assert context.model_usage is None
    assert context.n_output_tokens == 0


def test_regressed_baseline_clamps_counters_without_losing_valid_delta(tmp_path):
    before = _model_metrics(
        input_tokens=8,
        output_tokens=3,
        cache_read=4,
        cache_write=2,
        reasoning=1,
        nano_aiu=50,
    )
    after = _model_metrics(input_tokens=2, output_tokens=5, nano_aiu=40)
    context = _populate(
        tmp_path,
        _snapshot({"model": after}),
        baseline=_snapshot({"model": before}, premium_requests=2),
    )
    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
    ) == (0, 2, 0)
    assert context.cost_usd is None
    usage = context.metadata["copilot_usage"]
    assert usage["nano_aiu"] is None
    assert (
        usage["premium_requests"]
        == usage["reasoning_tokens"]
        == usage["cache_write_tokens"]
        == 0
    )


def test_nonfinite_usage_totals_are_not_reported(tmp_path, monkeypatch):
    metrics = _model_metrics(input_tokens=7, output_tokens=3, nano_aiu=1e308)
    snapshot = _snapshot({"model1": metrics, "model2": metrics})
    context = _populate(tmp_path, snapshot)
    assert context.metadata["copilot_usage"]["nano_aiu"] is None
    assert context.cost_usd == pytest.approx(2e297)
    # Exercise USD overflow with two models instead of billions of models.
    monkeypatch.setattr("harbor.agents.installed.copilot_cli._USD_PER_NANO_AIU", 1.0)
    context = _populate(tmp_path, snapshot)
    assert context.cost_usd is None
    assert context.n_output_tokens == 6


@pytest.mark.parametrize("invalid", [True, -2, 2.5, "2"])
@pytest.mark.parametrize("field", ["input_tokens", "output_tokens"])
def test_malformed_stream_usage_is_salvaged_without_partial_totals(
    tmp_path, field, invalid
):
    malformed = {
        "type": "usage",
        "input_tokens": 30,
        "output_tokens": 20,
        field: invalid,
    }
    events = [
        {
            "type": "assistant.message",
            "data": {"content": "first", "outputTokens": invalid},
        },
        malformed,
        {"type": "assistant.message", "data": {"content": "next", "outputTokens": 5}},
        {"type": "usage", "input_tokens": 7, "output_tokens": 3},
    ]
    (tmp_path / "copilot-cli.jsonl").write_text("\n".join(map(json.dumps, events)))
    context = AgentContext()
    CopilotCli(logs_dir=tmp_path).populate_context_post_run(context)
    assert (context.n_input_tokens, context.n_output_tokens) == (7, 8)
    first, salvaged, last = json.loads((tmp_path / "trajectory.json").read_text())[
        "steps"
    ]
    assert first["message"] == "first" and not first.get("metrics")
    assert salvaged["extra"]["raw_event"] == malformed
    assert last["message"] == "next"


def test_missing_or_null_stream_counts_mean_zero(tmp_path):
    events = [
        {"type": "assistant.message", "data": {"content": "one", "outputTokens": None}},
        {"type": "usage", "input_tokens": None},
        {"type": "assistant.message", "data": {"content": "two"}},
        {"type": "usage", "output_tokens": None},
    ]
    (tmp_path / "copilot-cli.jsonl").write_text("\n".join(map(json.dumps, events)))
    context = AgentContext()
    CopilotCli(logs_dir=tmp_path).populate_context_post_run(context)
    assert context.n_output_tokens == 0
    assert context.n_input_tokens is None
    steps = json.loads((tmp_path / "trajectory.json").read_text())["steps"]
    assert [s["message"] for s in steps] == ["one", "two"]
    assert all(
        s["metrics"]["prompt_tokens"] == s["metrics"]["completion_tokens"] == 0
        for s in steps
    )


class TestCopilotCliUsageCommand:
    @staticmethod
    def _environment() -> AsyncMock:
        env = AsyncMock()
        env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        return env

    @pytest.mark.asyncio
    async def test_run_requests_usage_file_when_supported(self, temp_dir):
        env = self._environment()
        await CopilotCli(logs_dir=temp_dir).run("do it", env, AsyncMock())

        commands = _commands(env)
        assert any(
            c.endswith(
                "rm -f /logs/agent/copilot-usage.json "
                "/logs/agent/copilot-usage-baseline.json"
            )
            for c in commands
        )
        copilot = next(c for c in commands if "copilot --prompt" in c)
        assert (
            'case "$(copilot --help 2>/dev/null)" in *--usage-output-file*) '
            "usage_flag=--usage-output-file=/logs/agent/copilot-usage.json;; esac;"
        ) in copilot
        assert "--output-format=json $usage_flag " in copilot

    @pytest.mark.asyncio
    async def test_resume_keeps_previous_snapshot_as_baseline(self, temp_dir):
        env = self._environment()
        agent = CopilotCli(logs_dir=temp_dir)
        await agent.resume("continue", env, AsyncMock())

        commands = _commands(env)
        assert any(
            c.endswith(
                "if [ -f /logs/agent/copilot-usage.json ]; then "
                "mv /logs/agent/copilot-usage.json "
                "/logs/agent/copilot-usage-baseline.json; fi"
            )
            for c in commands
        )
        assert not any("rm -f /logs/agent/copilot-usage" in c for c in commands)

    @pytest.mark.asyncio
    async def test_simulated_user_writes_logs_to_its_logs_dir(self, temp_dir):
        env = self._environment()
        agent = CopilotCli(
            logs_dir=temp_dir,
            environment_logs_dir=PurePosixPath("/logs/user-agent"),
        )
        await agent.run("do it", env, AsyncMock())

        commands = _commands(env)
        assert any(
            c.endswith(
                "rm -f /logs/user-agent/copilot-usage.json "
                "/logs/user-agent/copilot-usage-baseline.json"
            )
            for c in commands
        )
        copilot = next(c for c in commands if "copilot --prompt" in c)
        assert (
            "usage_flag=--usage-output-file=/logs/user-agent/copilot-usage.json;;"
        ) in copilot
        assert copilot.endswith("tee /logs/user-agent/copilot-cli.jsonl")
        assert any(
            "cat /logs/user-agent/copilot-cli.jsonl "
            "> /logs/user-agent/copilot-cli.txt" in c
            for c in commands
        )
        assert any(
            "cp -R /logs/user-agent/copilot/session-state ~/.copilot/" in c
            for c in commands
        )
        assert any(
            "cp -R ~/.copilot/session-state /logs/user-agent/copilot/" in c
            for c in commands
        )
        assert "/logs/agent" not in "".join(commands)
