"""Post-run containment and metric validation tests for NemoAgent."""

import json
import os
from pathlib import Path

import pytest

from harbor.agents.installed.nemo_agent import NemoAgent
from harbor.models.agent.context import AgentContext

OUTPUT_NAME = "nemo-agent-output.txt"
TRAJECTORY_NAME = "trajectory.json"
TOKEN_FIELDS = (
    ("total_prompt_tokens", "n_input_tokens", 101),
    ("total_completion_tokens", "n_output_tokens", 202),
    ("total_cached_tokens", "n_cache_tokens", 303),
)


@pytest.fixture
def agent(tmp_path: Path) -> NemoAgent:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    return NemoAgent(
        logs_dir=logs_dir,
        model_name="nvidia_nim/meta/llama-3.3-70b-instruct",
    )


def _metrics() -> dict[str, object]:
    return {
        "total_prompt_tokens": 11,
        "total_completion_tokens": 22,
        "total_cached_tokens": 33,
        "total_cost_usd": 2.5,
    }


def _write_metrics(agent: NemoAgent, metrics: object) -> None:
    (agent.logs_dir / TRAJECTORY_NAME).write_text(
        json.dumps({"final_metrics": metrics}), encoding="utf-8"
    )


def _write_valid_inputs(agent: NemoAgent) -> None:
    (agent.logs_dir / OUTPUT_NAME).write_text("safe output\n", encoding="utf-8")
    _write_metrics(agent, _metrics())


def _prepopulated_context() -> AgentContext:
    return AgentContext(
        n_input_tokens=101,
        n_output_tokens=202,
        n_cache_tokens=303,
        cost_usd=4.5,
        metadata={"nemo_agent_final_output": "previous", "kept": True},
    )


def _forbid_open(monkeypatch: pytest.MonkeyPatch, *forbidden: Path) -> None:
    original_open = Path.open

    def guarded_open(path: Path, *args, **kwargs):
        if path in forbidden:
            raise AssertionError(f"unsafe post-run input opened: {path}")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)


def _assert_rejected_input(context: AgentContext, rejected_name: str) -> None:
    expected = _prepopulated_context()
    if rejected_name == OUTPUT_NAME:
        expected.n_input_tokens = 11
        expected.n_output_tokens = 22
        expected.n_cache_tokens = 33
        expected.cost_usd = 2.5
    else:
        expected.metadata = {"nemo_agent_final_output": "safe output", "kept": True}
    assert context == expected


@pytest.mark.parametrize("rejected_name", [OUTPUT_NAME, TRAJECTORY_NAME])
@pytest.mark.parametrize(
    "unsafe_kind",
    [
        "escaping-symlink",
        "dangling-symlink",
        "missing-component",
        "directory",
        pytest.param(
            "fifo",
            marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO"),
        ),
    ],
)
def test_unsafe_input_is_skipped_independently(
    agent: NemoAgent,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rejected_name: str,
    unsafe_kind: str,
) -> None:
    _write_valid_inputs(agent)
    input_path = agent.logs_dir / rejected_name
    payload_path = input_path.rename(agent.logs_dir / "payload")
    forbidden = [input_path]

    if unsafe_kind == "escaping-symlink":
        outside_path = payload_path.rename(tmp_path / rejected_name)
        input_path.symlink_to(outside_path)
        forbidden.append(outside_path)
    elif unsafe_kind == "dangling-symlink":
        input_path.symlink_to("absent-input")
    elif unsafe_kind == "missing-component":
        input_path.symlink_to(Path("absent-parent") / ".." / payload_path.name)
    elif unsafe_kind == "directory":
        input_path.mkdir()
    else:
        os.mkfifo(input_path)

    _forbid_open(monkeypatch, *forbidden)
    context = _prepopulated_context()
    agent.populate_context_post_run(context)

    _assert_rejected_input(context, rejected_name)


@pytest.mark.parametrize("rejected_name", [OUTPUT_NAME, TRAJECTORY_NAME])
@pytest.mark.parametrize("error", [PermissionError, UnicodeError])
def test_read_error_preserves_other_input(agent, monkeypatch, rejected_name, error):
    _write_valid_inputs(agent)
    read_text = Path.read_text

    def read_or_raise(path, *args, **kwargs):
        if path.name == rejected_name:
            raise error("cannot read log")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_or_raise)
    context = _prepopulated_context()
    agent.populate_context_post_run(context)
    _assert_rejected_input(context, rejected_name)


def test_contained_symlinks_are_read(agent: NemoAgent) -> None:
    real_dir = agent.logs_dir / "real"
    real_dir.mkdir()
    (real_dir / OUTPUT_NAME).write_text(
        "first line\n\n  final answer  \n\n", encoding="utf-8"
    )
    metrics = _metrics()
    metrics["total_cost_usd"] = 4
    (real_dir / TRAJECTORY_NAME).write_text(
        json.dumps({"final_metrics": metrics}), encoding="utf-8"
    )
    (agent.logs_dir / OUTPUT_NAME).symlink_to(Path("real") / OUTPUT_NAME)
    (agent.logs_dir / TRAJECTORY_NAME).symlink_to(Path("real") / TRAJECTORY_NAME)

    context = _prepopulated_context()
    agent.populate_context_post_run(context)

    assert context.metadata == {
        "nemo_agent_final_output": "final answer",
        "kept": True,
    }
    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
        context.cost_usd,
    ) == (11, 22, 33, 4.0)
    assert type(context.cost_usd) is float


def test_missing_inputs_preserve_existing_context(agent: NemoAgent) -> None:
    context = _prepopulated_context()
    agent.populate_context_post_run(context)

    assert context == _prepopulated_context()


def test_invalid_utf8_is_replaced_for_both_inputs(agent: NemoAgent) -> None:
    (agent.logs_dir / OUTPUT_NAME).write_bytes(b"first\nfinal \xff\n")
    (agent.logs_dir / TRAJECTORY_NAME).write_bytes(
        b'{"ignored":"\xff","final_metrics":{"total_prompt_tokens":7}}'
    )

    context = _prepopulated_context()
    agent.populate_context_post_run(context)

    assert context.metadata is not None
    assert context.metadata["nemo_agent_final_output"] == "final \ufffd"
    assert context.n_input_tokens == 7
    assert context.n_output_tokens == 202
    assert context.n_cache_tokens == 303
    assert context.cost_usd == 4.5


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param("{not json", id="malformed"),
        pytest.param("[" * 2000 + "0" + "]" * 2000, id="deep"),
        pytest.param("[]", id="list-root"),
        pytest.param("null", id="null-root"),
        pytest.param('{"final_metrics":["item"]}', id="list-metrics"),
        pytest.param('{"final_metrics":true}', id="bool-metrics"),
    ],
)
def test_invalid_trajectory_preserves_metrics(agent: NemoAgent, contents: str) -> None:
    (agent.logs_dir / OUTPUT_NAME).write_text("safe output\n", encoding="utf-8")
    (agent.logs_dir / TRAJECTORY_NAME).write_text(contents, encoding="utf-8")
    context = _prepopulated_context()

    agent.populate_context_post_run(context)

    _assert_rejected_input(context, TRAJECTORY_NAME)


@pytest.mark.parametrize("field,attribute,previous", TOKEN_FIELDS)
@pytest.mark.parametrize("invalid", [True, -1, 1.5, "1", None])
def test_invalid_token_count_preserves_only_that_field(
    agent: NemoAgent, field: str, attribute: str, previous: int, invalid: object
) -> None:
    metrics = _metrics()
    metrics[field] = invalid
    _write_metrics(agent, metrics)
    context = _prepopulated_context()

    agent.populate_context_post_run(context)

    expected = {
        "n_input_tokens": 11,
        "n_output_tokens": 22,
        "n_cache_tokens": 33,
    }
    expected[attribute] = previous
    assert {name: getattr(context, name) for name in expected} == expected
    assert context.cost_usd == 2.5


@pytest.mark.parametrize(
    "invalid",
    [
        True,
        -0.01,
        float("nan"),
        float("inf"),
        float("-inf"),
        "1.5",
        None,
        pytest.param(10**400, id="out-of-range-integer"),
    ],
)
def test_invalid_cost_preserves_cost_and_accepts_counts(
    agent: NemoAgent, invalid: object
) -> None:
    metrics = _metrics()
    metrics["total_cost_usd"] = invalid
    _write_metrics(agent, metrics)
    context = _prepopulated_context()

    agent.populate_context_post_run(context)

    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
        context.cost_usd,
    ) == (11, 22, 33, 4.5)


def test_explicit_zeroes_replace_prepopulated_values(agent: NemoAgent) -> None:
    _write_metrics(agent, dict.fromkeys(_metrics(), 0))
    context = _prepopulated_context()

    agent.populate_context_post_run(context)

    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
        context.cost_usd,
    ) == (0, 0, 0, 0.0)
    assert type(context.cost_usd) is float
