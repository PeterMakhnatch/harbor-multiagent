"""Security regression tests for the standalone DeerFlow runner."""

from __future__ import annotations

import io
import json
import stat
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from harbor.agents.installed import deerflow_runner


_VALID_ENV = {
    "DEERFLOW_MODEL_NAME": "harbor-model",
    "DEERFLOW_SUBAGENT_ENABLED": "false",
    "DEERFLOW_THINKING_ENABLED": "true",
    "DEERFLOW_PLAN_MODE": "false",
    "DEERFLOW_RECURSION_LIMIT": "1000",
}


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    instruction: str = "Fix the task\n",
    overrides: dict[str, str] | None = None,
    summary_path: Path | str | None = None,
    client_error: ValueError | None = None,
) -> tuple[int, dict[str, Any] | None, dict[str, Any], str, Path]:
    captured: dict[str, Any] = {}

    class FakeDeerFlowClient:
        def __init__(self, **kwargs: Any) -> None:
            if client_error is not None:
                raise client_error
            captured["client_kwargs"] = kwargs

        def stream(self, message: str, **kwargs: Any):
            captured["message"] = message
            captured["stream_kwargs"] = kwargs
            return iter(())

    deerflow_client = ModuleType("deerflow.client")
    deerflow_client.DeerFlowClient = FakeDeerFlowClient  # type: ignore[attr-defined]
    langgraph_errors = ModuleType("langgraph.errors")
    langgraph_errors.GraphRecursionError = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "deerflow", ModuleType("deerflow"))
    monkeypatch.setitem(sys.modules, "deerflow.client", deerflow_client)
    monkeypatch.setitem(sys.modules, "langgraph", ModuleType("langgraph"))
    monkeypatch.setitem(sys.modules, "langgraph.errors", langgraph_errors)
    for name, value in _VALID_ENV.items():
        monkeypatch.setenv(name, value)
    for name, value in (overrides or {}).items():
        monkeypatch.setenv(name, value)
    output_path = Path(summary_path or tmp_path / "summary file.json")
    monkeypatch.setenv("DEERFLOW_SUMMARY_PATH", str(summary_path or output_path))
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(instruction))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", stderr)
    return_code = deerflow_runner.main()
    summary = (
        json.loads(output_path.read_text(encoding="utf-8"))
        if output_path.is_file()
        else None
    )
    return return_code, summary, captured, stderr.getvalue(), output_path


def test_valid_nested_model_and_multiline_instruction_preserve_protocol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    instruction = (
        "  First line\r\n  indented line with a nonbreaking\u00a0space\n\nLast line\n"
    )
    return_code, summary, captured, stderr, summary_path = _run(
        monkeypatch,
        tmp_path,
        instruction=instruction,
        overrides={
            "DEERFLOW_MODEL_NAME": "openrouter/openai/gpt-4o-mini",
            "DEERFLOW_SUBAGENT_ENABLED": "on",
            "DEERFLOW_THINKING_ENABLED": "off",
            "DEERFLOW_PLAN_MODE": "yes",
            "DEERFLOW_RECURSION_LIMIT": "1000001",
        },
    )

    assert return_code == 0
    assert summary is not None and summary["status"] == "completed"
    assert stderr == ""
    assert captured == {
        "client_kwargs": {
            "model_name": "openrouter/openai/gpt-4o-mini",
            "subagent_enabled": True,
            "thinking_enabled": False,
            "plan_mode": True,
        },
        "message": instruction.strip(),
        "stream_kwargs": {"recursion_limit": 1000001},
    }
    assert stat.S_IMODE(summary_path.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".summary file.json.*")) == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DEERFLOW_MODEL_NAME", ""),
        ("DEERFLOW_MODEL_NAME", "two words"),
        ("DEERFLOW_MODEL_NAME", "model\nforged"),
        ("DEERFLOW_MODEL_NAME", "openai//model"),
        ("DEERFLOW_MODEL_NAME", "/model"),
        ("DEERFLOW_MODEL_NAME", "model/"),
        ("DEERFLOW_MODEL_NAME", "--flag"),
        ("DEERFLOW_MODEL_NAME", "---"),
        ("DEERFLOW_MODEL_NAME", "openai/..."),
        ("DEERFLOW_MODEL_NAME", "openai/model?key=value"),
        ("DEERFLOW_SUBAGENT_ENABLED", "perhaps"),
        ("DEERFLOW_THINKING_ENABLED", "true\n"),
        ("DEERFLOW_PLAN_MODE", ""),
        ("DEERFLOW_RECURSION_LIMIT", "0"),
        ("DEERFLOW_RECURSION_LIMIT", "-1"),
        ("DEERFLOW_RECURSION_LIMIT", "1.5"),
        ("DEERFLOW_RECURSION_LIMIT", "1_000"),
        ("DEERFLOW_RECURSION_LIMIT", "99999999999999999999"),
        ("DEERFLOW_RECURSION_LIMIT", "10\n"),
    ],
)
def test_invalid_env_is_rejected_before_client_creation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, value: str
) -> None:
    return_code, summary, captured, stderr, _ = _run(
        monkeypatch, tmp_path, overrides={name: value}
    )

    assert return_code == 2
    assert captured == {}
    assert summary is not None and summary["status"] == "runner_error"
    assert name in summary["error"]["detail"]
    assert name in stderr


def test_invalid_model_does_not_echo_sensitive_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = "sk-live-secret"
    return_code, summary, _, stderr, _ = _run(
        monkeypatch,
        tmp_path,
        overrides={"DEERFLOW_MODEL_NAME": f"{secret}\nforged"},
    )

    assert return_code == 2
    assert secret not in stderr
    assert secret not in json.dumps(summary)


@pytest.mark.parametrize(
    "path", ["relative-secret.json", "/", "/tmp/../secret.json", "/tmp/bad\nsecret"]
)
def test_invalid_summary_path_has_fixed_diagnostic_and_no_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    return_code, summary, captured, stderr, _ = _run(
        monkeypatch, tmp_path, summary_path=path
    )

    assert return_code == 2
    assert summary is None
    assert captured == {}
    assert stderr == "deerflow_runner: invalid DEERFLOW_SUMMARY_PATH\n"
    assert path not in stderr


def test_existing_summary_directory_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    return_code, summary, captured, stderr, _ = _run(
        monkeypatch, tmp_path, summary_path=tmp_path
    )

    assert return_code == 2
    assert summary is None
    assert captured == {}
    assert "invalid DEERFLOW_SUMMARY_PATH" in stderr


def test_unsafe_stdin_control_is_rejected_without_echo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    return_code, summary, captured, stderr, _ = _run(
        monkeypatch, tmp_path, instruction="Fix\x00secret-task"
    )

    assert return_code == 2
    assert captured == {}
    assert summary is not None and summary["status"] == "runner_error"
    assert "unsafe control characters" in stderr
    assert "secret-task" not in stderr


def test_client_value_error_is_not_reclassified_as_input_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    summary_path = tmp_path / "summary.json"
    with pytest.raises(ValueError, match="client setup failed"):
        _run(
            monkeypatch,
            tmp_path,
            summary_path=summary_path,
            client_error=ValueError("client setup failed"),
        )
    assert not summary_path.exists()


def test_atomic_summary_replaces_symlink_instead_of_following_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "target.json"
    target.write_text("do not overwrite", encoding="utf-8")
    summary_path = tmp_path / "summary.json"
    summary_path.symlink_to(target)

    deerflow_runner._write_summary(
        path=summary_path,
        status="completed",
        usage=deerflow_runner._zero_usage(),
        error=None,
    )

    assert target.read_text(encoding="utf-8") == "do not overwrite"
    assert not summary_path.is_symlink()
    assert json.loads(summary_path.read_text(encoding="utf-8"))["status"] == "completed"


def test_summary_tempfile_is_removed_when_replace_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail_replace(self: Path, target: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        deerflow_runner._write_summary(
            path=tmp_path / "summary.json",
            status="completed",
            usage=deerflow_runner._zero_usage(),
            error=None,
        )
    assert list(tmp_path.glob(".summary.json.*")) == []
