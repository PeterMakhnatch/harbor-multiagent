import asyncio
import contextlib
import os
import traceback
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.agents.oracle import OracleAgent
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import TaskOS
from harbor.models.trial.paths import TrialPaths


def _make_multi_step_oracle_task(tmp_path: Path) -> Path:
    task_dir = tmp_path / "oracle-task"
    environment_dir = task_dir / "environment"
    environment_dir.mkdir(parents=True)

    (task_dir / "task.toml").write_text(
        "[environment]\n"
        "build_timeout_sec = 60.0\n\n"
        "[agent]\n"
        "timeout_sec = 10.0\n\n"
        "[verifier]\n"
        "timeout_sec = 10.0\n\n"
        "[[steps]]\n"
        'name = "step-one"\n'
        "[steps.agent]\n"
        "timeout_sec = 10.0\n"
        "[steps.verifier]\n"
        "timeout_sec = 10.0\n\n"
        "[[steps]]\n"
        'name = "step-two"\n'
        "[steps.agent]\n"
        "timeout_sec = 10.0\n"
        "[steps.verifier]\n"
        "timeout_sec = 10.0\n"
    )
    (environment_dir / "Dockerfile").write_text("FROM ubuntu:24.04\nWORKDIR /app\n")

    for step_name in ("step-one", "step-two"):
        step_solution_dir = task_dir / "steps" / step_name / "solution"
        step_solution_dir.mkdir(parents=True)
        (step_solution_dir / "solve.sh").write_text(
            f"#!/bin/bash\necho {step_name} > /tmp/{step_name}.txt\n"
        )
        (task_dir / "steps" / step_name / "instruction.md").write_text(
            f"Do {step_name}.\n"
        )
        step_tests_dir = task_dir / "steps" / step_name / "tests"
        step_tests_dir.mkdir(parents=True)
        (step_tests_dir / "test.sh").write_text("#!/bin/bash\nexit 0\n")

    return task_dir


def _make_windows_multi_step_oracle_task(tmp_path: Path) -> Path:
    task_dir = tmp_path / "windows-oracle-task"
    environment_dir = task_dir / "environment"
    environment_dir.mkdir(parents=True)

    (task_dir / "task.toml").write_text(
        "[environment]\n"
        'os = "windows"\n'
        "build_timeout_sec = 60.0\n\n"
        "[agent]\n"
        "timeout_sec = 10.0\n\n"
        "[verifier]\n"
        "timeout_sec = 10.0\n\n"
        "[[steps]]\n"
        'name = "step-one"\n'
        "[[steps]]\n"
        'name = "step-two"\n'
    )
    (environment_dir / "Dockerfile").write_text(
        "FROM mcr.microsoft.com/windows/servercore:ltsc2022\nWORKDIR C:\\app\n"
    )

    for step_name in ("step-one", "step-two"):
        step_dir = task_dir / "steps" / step_name
        step_solution_dir = step_dir / "solution"
        step_solution_dir.mkdir(parents=True)
        (step_solution_dir / "solve.bat").write_text(
            f"@echo off\r\necho {step_name} > C:\\{step_name}.txt\r\n"
        )
        (step_dir / "instruction.md").write_text(f"Do {step_name}.\n")
        step_tests_dir = step_dir / "tests"
        step_tests_dir.mkdir()
        (step_tests_dir / "test.bat").write_text("@echo off\r\nexit /b 0\r\n")

    return task_dir


@pytest.mark.asyncio
async def test_oracle_agent_uses_step_specific_solution_dirs(tmp_path: Path) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    trial_paths = TrialPaths(trial_dir=tmp_path / "trial")
    trial_paths.mkdir()

    environment = AsyncMock()
    environment.auto_mounting = True
    environment.is_path_mounted = MagicMock(return_value=True)
    environment.os = TaskOS.LINUX
    environment.scoped_exec_env = MagicMock(
        side_effect=lambda _env: contextlib.nullcontext()
    )
    environment.exec = AsyncMock(
        return_value=ExecResult(stdout="", stderr="", return_code=0)
    )
    environment.upload_dir = AsyncMock()

    agent = OracleAgent(
        logs_dir=trial_paths.agent_dir,
        task_dir=task_dir,
        trial_paths=trial_paths,
    )

    await agent.run(
        instruction="step one",
        environment=environment,
        context=AgentContext(),
    )
    await agent.run(
        instruction="step two",
        environment=environment,
        context=AgentContext(),
    )

    uploaded_source_dirs = [
        call.kwargs["source_dir"] for call in environment.upload_dir.call_args_list
    ]
    assert uploaded_source_dirs == [
        task_dir / "steps" / "step-one" / "solution",
        task_dir / "steps" / "step-two" / "solution",
    ]

    chmod_calls = [
        call
        for call in environment.exec.call_args_list
        if call.kwargs.get("user") == "root"
    ]
    assert len(chmod_calls) == 2
    assert all(
        call.kwargs["command"] == "chmod +x /solution/solve.sh" for call in chmod_calls
    )


@pytest.mark.asyncio
async def test_oracle_agent_uses_windows_step_specific_solve_bat(
    tmp_path: Path,
) -> None:
    task_dir = _make_windows_multi_step_oracle_task(tmp_path)
    trial_paths = TrialPaths(trial_dir=tmp_path / "trial")
    trial_paths.mkdir()

    environment = AsyncMock()
    environment.auto_mounting = True
    environment.is_path_mounted = MagicMock(return_value=True)
    environment.os = TaskOS.WINDOWS
    environment.scoped_exec_env = MagicMock(
        side_effect=lambda _env: contextlib.nullcontext()
    )
    environment.exec = AsyncMock(
        return_value=ExecResult(stdout="", stderr="", return_code=0)
    )
    environment.upload_dir = AsyncMock()

    agent = OracleAgent(
        logs_dir=trial_paths.agent_dir,
        task_dir=task_dir,
        trial_paths=trial_paths,
    )

    await agent.run(
        instruction="step one",
        environment=environment,
        context=AgentContext(),
    )

    environment.upload_dir.assert_awaited_once_with(
        source_dir=task_dir / "steps" / "step-one" / "solution",
        target_dir="C:/solution",
    )
    commands = [call.kwargs["command"] for call in environment.exec.call_args_list]
    assert commands == [
        r"(cmd /c C:\solution\solve.bat) > C:\logs\agent\oracle.txt 2>&1"
    ]


@pytest.mark.parametrize("task_os", [TaskOS.LINUX, TaskOS.WINDOWS])
@pytest.mark.parametrize("error", [None, RuntimeError, asyncio.CancelledError])
async def test_oracle_stages_solution_only_for_upload(tmp_path, task_os, error):
    make_task = (
        _make_windows_multi_step_oracle_task
        if task_os == TaskOS.WINDOWS
        else _make_multi_step_oracle_task
    )
    task_dir = make_task(tmp_path)
    source = task_dir / "steps/step-one/solution"
    (source / "dev").mkdir()
    (source / "dev/private.txt").write_text("local only")
    (source / ".harborignore").write_text("dev/\n")
    paths = TrialPaths(tmp_path / "trial")
    paths.mkdir()
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    environment = MagicMock(spec=BaseEnvironment)
    environment.os = task_os
    environment.auto_mounting = True
    environment.is_path_mounted = MagicMock(return_value=True)
    environment.exec = AsyncMock(return_value=ExecResult(return_code=0))
    environment.scoped_exec_env = MagicMock(return_value=contextlib.nullcontext())
    script = "solve.bat" if task_os == TaskOS.WINDOWS else "solve.sh"

    async def upload(*, source_dir, target_dir):
        assert source_dir != source
        assert set(path.name for path in source_dir.iterdir()) == {script}
        assert (source_dir / script).read_bytes() == (source / script).read_bytes()
        assert target_dir == (
            "C:/solution" if task_os == TaskOS.WINDOWS else "/solution"
        )
        if error:
            raise error("upload failed")

    environment.upload_dir = AsyncMock(side_effect=upload)
    with pytest.raises(error) if error else contextlib.nullcontext():
        await agent.run("Do the task.", environment, AgentContext())

    environment.upload_dir.assert_awaited_once()
    assert not environment.upload_dir.call_args.kwargs["source_dir"].exists()
    assert (source / "dev/private.txt").read_text() == "local only"
    if error:
        environment.exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_oracle_agent_raises_for_nonzero_solution_exit(tmp_path: Path) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    trial_paths = TrialPaths(trial_dir=tmp_path / "trial")
    trial_paths.mkdir()

    environment = AsyncMock()
    environment.is_path_mounted = MagicMock(return_value=True)
    environment.os = TaskOS.LINUX
    environment.scoped_exec_env = MagicMock(
        side_effect=lambda _env: contextlib.nullcontext()
    )
    environment.exec = AsyncMock(return_value=ExecResult(return_code=7))
    agent = OracleAgent(
        logs_dir=trial_paths.agent_dir,
        task_dir=task_dir,
        trial_paths=trial_paths,
    )

    with pytest.raises(NonZeroAgentExitCodeError, match="code 7"):
        await agent.run("step one", environment, AgentContext())

    assert (trial_paths.agent_dir / "exit-code.txt").read_text() == "7"


@pytest.mark.parametrize(
    "timeout", [float("nan"), float("inf"), float("-inf"), 0, -0.5, True, "1"]
)
def test_oracle_rejects_invalid_timeout(tmp_path: Path, timeout) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    with pytest.raises(ValueError, match="agent_timeout_sec"):
        OracleAgent(
            logs_dir=paths.agent_dir,
            task_dir=task_dir,
            trial_paths=paths,
            agent_timeout_sec=timeout,
        )


@pytest.mark.parametrize(
    "extra_env",
    [
        {"private\nkey": "private-value"},
        {"KEY\x00": "private-value"},
        {"KEY=invalid": "private-value"},
        {"1KEY": "private-value"},
        {"": "private-value"},
        {"KEY": "private-value\x00"},
        {1: "private-value"},
        {"KEY": 1},
    ],
)
def test_oracle_rejects_invalid_env_without_values(tmp_path, extra_env) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    with pytest.raises(ValueError, match="extra_env") as exc:
        OracleAgent(
            logs_dir=paths.agent_dir,
            task_dir=task_dir,
            trial_paths=paths,
            extra_env=extra_env,
        )
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("field", ["logs_dir", "task_dir"])
@pytest.mark.parametrize("kind", ["file", "file_parent", "nul", "none", "empty"])
def test_oracle_rejects_invalid_directory(tmp_path, field, kind) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    file_path = tmp_path / "file"
    file_path.touch()
    invalid = {
        "file": file_path,
        "file_parent": file_path / "child",
        "nul": tmp_path / "invalid\x00",
        "none": None,
        "empty": "",
    }[kind]
    kwargs = {"logs_dir": paths.agent_dir, "task_dir": task_dir, field: invalid}
    with pytest.raises(ValueError, match=field):
        OracleAgent(trial_paths=paths, **kwargs)


def test_oracle_requires_existing_task_directory(tmp_path) -> None:
    paths = TrialPaths(tmp_path / "trial")
    with pytest.raises(ValueError, match="task_dir"):
        OracleAgent(
            logs_dir=paths.agent_dir,
            task_dir=tmp_path / "missing",
            trial_paths=paths,
        )


def _oracle_environment(task_os: TaskOS = TaskOS.LINUX) -> MagicMock:
    environment = MagicMock(spec=BaseEnvironment)
    environment.os = task_os
    environment.is_path_mounted.return_value = True
    environment.exec = AsyncMock(return_value=ExecResult(return_code=0))
    environment.scoped_exec_env.return_value = contextlib.nullcontext()
    environment.upload_dir = AsyncMock()
    return environment


@pytest.mark.parametrize("timeout, expected", [(None, None), (0.01, 1), (1.5, 2)])
async def test_oracle_exec_timeout_and_missing_logs_dir(
    tmp_path, timeout, expected
) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(
        logs_dir=paths.agent_dir,
        task_dir=task_dir,
        trial_paths=paths,
        agent_timeout_sec=timeout,
        extra_env={"TOKEN": "a valid\nmultiline value", "_EMPTY": ""},
    )
    assert not paths.agent_dir.exists()
    environment = _oracle_environment()
    await agent.run("Do the task.", environment, AgentContext())
    actual = environment.exec.call_args.kwargs["timeout_sec"]
    assert actual == expected
    if expected is not None:
        assert type(actual) is int


async def test_oracle_does_not_fall_back_to_linux_script_for_windows(tmp_path) -> None:
    task_dir = tmp_path / "task"
    (task_dir / "solution").mkdir(parents=True)
    (task_dir / "solution" / "solve.sh").write_text("exit 0\n")
    (task_dir / "tests").mkdir()
    (task_dir / "tests" / "test.bat").write_text("@echo off\r\nexit /b 0\r\n")
    (task_dir / "task.toml").write_text('[environment]\nos = "windows"\n')
    (task_dir / "instruction.md").write_text("Do the task.\n")
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    environment = _oracle_environment(TaskOS.WINDOWS)
    with pytest.raises(FileNotFoundError, match=r"solve\.bat"):
        await agent.run("Do the task.", environment, AgentContext())
    environment.upload_dir.assert_not_awaited()
    environment.exec.assert_not_awaited()


@pytest.mark.parametrize(
    "kind",
    ["directory", "fifo", "outside_solution", "absolute_link", "indirect_absolute"],
)
async def test_oracle_validates_actual_script_before_upload(tmp_path, kind) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    script = task_dir / "steps" / "step-one" / "solution" / "solve.sh"
    script.unlink()
    if kind == "directory":
        script.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFO unavailable")
        os.mkfifo(script)
    elif kind == "outside_solution":
        script.symlink_to("../instruction.md")
    else:
        target = script.with_name("target.sh")
        target.write_text("exit 0\n")
        if kind == "indirect_absolute":
            alias = script.with_name("alias")
            alias.symlink_to(target)
            script.symlink_to(alias.name)
        else:
            script.symlink_to(target)
    environment = _oracle_environment()
    with pytest.raises(ValueError, match="Solution script"):
        await agent.run("Do the task.", environment, AgentContext())
    environment.upload_dir.assert_not_awaited()
    environment.exec.assert_not_awaited()

    await agent.run("Next step.", environment, AgentContext())
    assert environment.upload_dir.call_args.kwargs["source_dir"] == (
        task_dir / "steps" / "step-two" / "solution"
    )


async def test_oracle_preserves_relative_script_links_in_staging(tmp_path) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    source = task_dir / "steps" / "step-one" / "solution"
    script = source / "solve.sh"
    script.rename(source / "real.sh")
    script.symlink_to("real.sh")
    (source / ".harborignore").write_text("ignored.txt\n")
    (source / "ignored.txt").write_text("unused")
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    environment = _oracle_environment()

    async def upload(*, source_dir, target_dir):
        assert (source_dir / "solve.sh").readlink() == Path("real.sh")
        assert (source_dir / "solve.sh").is_file()

    environment.upload_dir.side_effect = upload
    await agent.run("Do the task.", environment, AgentContext())
    assert not environment.upload_dir.call_args.kwargs["source_dir"].exists()


async def test_oracle_rejects_invalid_container_path_before_upload(
    tmp_path, monkeypatch
) -> None:
    task_dir = _make_windows_multi_step_oracle_task(tmp_path)
    source = task_dir / "steps" / "step-one" / "solution"
    script = source / "solve%.bat"
    script.write_text("@echo off\r\nexit /b 0\r\n")
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    monkeypatch.setattr(agent, "_resolve_solution_paths", lambda: (source, script))
    environment = _oracle_environment(TaskOS.WINDOWS)
    with pytest.raises(ValueError):
        await agent.run("Do the task.", environment, AgentContext())
    environment.upload_dir.assert_not_awaited()
    environment.exec.assert_not_awaited()


async def test_oracle_rejects_invalid_solution_env_before_upload(tmp_path) -> None:
    task_dir = _make_multi_step_oracle_task(tmp_path)
    with (task_dir / "task.toml").open("a") as config:
        config.write('\n[solution.env]\nTOKEN = "private-value\\u0000"\n')
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(logs_dir=paths.agent_dir, task_dir=task_dir, trial_paths=paths)
    environment = _oracle_environment()
    with pytest.raises(ValueError, match=r"solution\.env") as exc:
        await agent.run("Do the task.", environment, AgentContext())
    assert "private-value" not in str(exc.value)
    environment.upload_dir.assert_not_awaited()
    environment.exec.assert_not_awaited()


@pytest.mark.parametrize("secret_in_error", [False, True])
async def test_oracle_backend_error_identity_and_secret_safety(
    tmp_path, secret_in_error
) -> None:
    secret = "private-value"
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(
        logs_dir=paths.agent_dir,
        task_dir=task_dir,
        trial_paths=paths,
        extra_env={"CUSTOM": secret},
    )
    environment = _oracle_environment()
    error = OSError("provider failed")

    async def execute(**kwargs):
        if secret_in_error:
            try:
                raise ValueError(secret)
            except ValueError as cause:
                raise error from cause
        raise error

    environment.exec.side_effect = execute
    if secret_in_error:
        with pytest.raises(RuntimeError, match="redacted") as exc:
            await agent.run("Do the task.", environment, AgentContext())
        assert secret not in "".join(traceback.format_exception(exc.value))
    else:
        with pytest.raises(OSError) as exc:
            await agent.run("Do the task.", environment, AgentContext())
        assert exc.value is error


async def test_oracle_download_error_does_not_log_secret(tmp_path, caplog) -> None:
    secret = "private-value"
    task_dir = _make_multi_step_oracle_task(tmp_path)
    paths = TrialPaths(tmp_path / "trial")
    agent = OracleAgent(
        logs_dir=paths.agent_dir,
        task_dir=task_dir,
        trial_paths=paths,
        extra_env={"API_TOKEN": secret},
    )
    environment = _oracle_environment()
    environment.is_path_mounted.return_value = False
    environment.download_file.side_effect = RuntimeError(f"provider failed: {secret}")

    await agent.run("Do the task.", environment, AgentContext())
    assert "Failed to download oracle.txt" in caplog.text
    assert secret not in caplog.text
