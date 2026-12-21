import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path, PurePosixPath
from unittest.mock import AsyncMock

import pytest

from harbor.agents.factory import AgentFactory
from harbor.agents.installed.base import BaseInstalledAgent
from harbor.agents.installed.fx import Fx
from harbor.agents.installed.fx_dev import FxDev
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.task.config import MCPServerConfig


def test_fx_agent_name_is_registered():
    assert "fx" in AgentName.values()


def test_fx_dev_agent_name_is_registered():
    assert "fx-dev" in AgentName.values()


def test_fx_dev_agent_reuses_fx_runtime():
    assert issubclass(FxDev, Fx)
    assert FxDev.name() == "fx-dev"


def test_factory_resolves_fx_installed_agent():
    try:
        agent_class = AgentFactory.get_agent_class(AgentName.FX)
    except ValueError:
        agent_class = None

    assert agent_class is not None
    assert issubclass(agent_class, BaseInstalledAgent)
    assert agent_class.name() == "fx"


def test_factory_resolves_fx_dev_installed_agent():
    try:
        agent_class = AgentFactory.get_agent_class(AgentName.FX_DEV)
    except ValueError:
        agent_class = None

    assert agent_class is not None
    assert agent_class.__module__ == "harbor.agents.installed.fx_dev"


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["0.3.72", "v0.3.72"])
async def test_install_pins_fx_and_verifies_the_installed_binary(tmp_path, version):
    agent = Fx(logs_dir=tmp_path, version=version)
    agent.ensure_system_dependencies = AsyncMock()
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")

    await agent.install(environment)

    agent.ensure_system_dependencies.assert_awaited_once_with(
        environment,
        ("curl", "bash", "ca_certificates", "tar", "coreutils", "tmux"),
    )
    commands = "\n".join(
        call.kwargs["command"] for call in environment.exec.call_args_list
    )
    assert "curl -fsSL https://fx.sh/setup.sh | bash -s -- v0.3.72" in commands
    assert 'export PATH="$HOME/.local/bin:$PATH"' in commands
    assert "fx --version" in commands


def test_version_command_uses_fx_install_path(tmp_path):
    agent = Fx(logs_dir=tmp_path)

    assert agent.get_version_command() == (
        'export PATH="$HOME/.local/bin:$PATH"; fx --version'
    )


def test_fx_dev_enables_focused_trace_defaults(tmp_path):
    agent = FxDev(logs_dir=tmp_path)

    assert agent.resolve_env_vars() == {
        "FX_TRACE_LOG": "/logs/agent/fx-trace.log",
        "FX_TRACE_SCOPES": (
            "agent,core,gateway,stream,tool,session,permission,worker,command_output"
        ),
    }


@pytest.mark.asyncio
async def test_fx_dev_setup_upgrades_and_records_dev_identity(tmp_path):
    agent = FxDev(logs_dir=tmp_path)
    agent.ensure_system_dependencies = AsyncMock()
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(
        return_code=0,
        stdout=json.dumps(
            {
                "kind": "status",
                "build_channel": "dev",
                "build_revision": "0123456789ab",
            }
        ),
        stderr="",
    )

    await agent.install(environment)
    await agent.configure(environment)

    commands = [call.kwargs["command"] for call in environment.exec.call_args_list]
    assert "curl -fsSL https://fx.sh/setup.sh | bash" in commands[0]
    assert "fx upgrade --channel dev --json" in commands[1]
    assert any(
        "fx status --json | tee /logs/agent/fx-dev.json" in command
        for command in commands[2:]
    )


@pytest.mark.asyncio
async def test_fx_dev_configure_rejects_non_dev_identity(tmp_path):
    agent = FxDev(logs_dir=tmp_path)
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(
        return_code=0,
        stdout=json.dumps(
            {
                "kind": "status",
                "build_channel": "stable",
                "build_revision": "0123456789ab",
            }
        ),
        stderr="",
    )

    with pytest.raises(RuntimeError, match="dev build identity"):
        await agent.configure(environment)


@pytest.mark.asyncio
async def test_fx_dev_configure_rejects_non_object_identity(tmp_path):
    agent = FxDev(logs_dir=tmp_path)
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(
        return_code=0,
        stdout="[]",
        stderr="",
    )

    with pytest.raises(RuntimeError, match="dev build identity"):
        await agent.configure(environment)


@pytest.mark.asyncio
async def test_configure_writes_requested_reasoning_effort_to_fx_settings(tmp_path):
    uploaded: dict[str, str] = {}

    async def capture_upload(local_path: Path, remote_path: str):
        uploaded["content"] = local_path.read_text()
        uploaded["remote_path"] = remote_path

    agent = Fx(logs_dir=tmp_path, reasoning_effort="high")
    environment = AsyncMock()
    environment.default_user = None
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    environment.upload_file.side_effect = capture_upload

    await agent.configure(environment)

    assert json.loads(uploaded["content"]) == {"effort": "high"}
    assert uploaded["remote_path"] == "/tmp/runtime-fx-settings.json"
    commands = "\n".join(
        call.kwargs["command"] for call in environment.exec.call_args_list
    )
    assert 'mkdir -p "$HOME/.fx"' in commands
    assert 'mv /tmp/runtime-fx-settings.json "$HOME/.fx/settings.json"' in commands


def test_invalid_reasoning_effort_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="reasoning_effort"):
        Fx(logs_dir=tmp_path, reasoning_effort="ultra")


def _fx_ask_call(environment):
    # run() also copies fx's sessions after the fx command.
    return next(
        call
        for call in environment.exec.await_args_list
        if "fx ask " in call.kwargs["command"]
    )


def _clear_fx_auth_env(monkeypatch):
    for name in (
        "AI_GATEWAY_API_KEY",
        "VERCEL_AI_GATEWAY_API_KEY",
        "VERCEL_OIDC_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.asyncio
async def test_run_requires_a_model(tmp_path, monkeypatch):
    _clear_fx_auth_env(monkeypatch)
    agent = Fx(logs_dir=tmp_path, extra_env={"AI_GATEWAY_API_KEY": "test-key"})

    with pytest.raises(ValueError, match="Model name is required"):
        await agent.run("do the task", AsyncMock(), AsyncMock())


@pytest.mark.asyncio
async def test_run_requires_gateway_key_or_oidc_token(tmp_path, monkeypatch):
    _clear_fx_auth_env(monkeypatch)
    agent = Fx(
        logs_dir=tmp_path, model_name="vercel_ai_gateway/anthropic/claude-opus-4-6"
    )

    with pytest.raises(ValueError, match="AI_GATEWAY_API_KEY.*VERCEL_OIDC_TOKEN"):
        await agent.run("do the task", AsyncMock(), AsyncMock())


@pytest.mark.asyncio
async def test_run_uses_gateway_model_and_noninteractive_defaults(
    tmp_path, monkeypatch
):
    _clear_fx_auth_env(monkeypatch)
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    agent = Fx(
        logs_dir=tmp_path,
        model_name="vercel_ai_gateway/anthropic/claude-opus-4-6",
        extra_env={
            "AI_GATEWAY_API_KEY": "test-key",
            "CUSTOM_VAR": "scoped-by-harbor",
        },
        max_agent_steps=32,
    )

    await agent.run("do the task", environment, AsyncMock())

    call = _fx_ask_call(environment)
    command = call.kwargs["command"]
    env = call.kwargs["env"]
    assert "fx ask --yolo --json -- 'do the task'" in command
    assert "--no-save" not in command
    assert "tee /logs/agent/fx.json" in command
    assert env == {
        "AI_GATEWAY_API_KEY": "test-key",
        "FX_AUTO_UPGRADE": "0",
        "FX_MAX_AGENT_STEPS": "32",
        "FX_MODEL": "anthropic/claude-opus-4-6",
        "FX_PROVIDER": "gateway",
        "FX_SOUND": "0",
    }


@pytest.mark.asyncio
async def test_run_strips_vercel_ai_gateway_prefix_from_execution_model(
    tmp_path, monkeypatch
):
    _clear_fx_auth_env(monkeypatch)
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    agent = Fx(
        logs_dir=tmp_path,
        model_name="vercel_ai_gateway/openai/gpt-5.6-luna",
        extra_env={"AI_GATEWAY_API_KEY": "test-key"},
    )

    await agent.run("do the task", environment, AsyncMock())

    assert _fx_ask_call(environment).kwargs["env"]["FX_MODEL"] == (
        "openai/gpt-5.6-luna"
    )
    assert agent.model_name == "vercel_ai_gateway/openai/gpt-5.6-luna"


@pytest.mark.parametrize(
    ("permission_mode", "expected", "unexpected"),
    [
        ("ask", "fx ask --json", "--yolo"),
        ("auto", "fx ask --auto --json", "--yolo"),
        ("yolo", "fx ask --yolo --json", "--auto"),
    ],
)
@pytest.mark.asyncio
async def test_run_maps_permission_modes(
    tmp_path, monkeypatch, permission_mode, expected, unexpected
):
    _clear_fx_auth_env(monkeypatch)
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    agent = Fx(
        logs_dir=tmp_path,
        model_name="vercel_ai_gateway/anthropic/claude-opus-4-6",
        extra_env={"VERCEL_OIDC_TOKEN": "test-token"},
        permission_mode=permission_mode,
    )

    await agent.run("task", environment, AsyncMock())

    command = _fx_ask_call(environment).kwargs["command"]
    assert expected in command
    assert unexpected not in command
    assert _fx_ask_call(environment).kwargs["env"]["VERCEL_OIDC_TOKEN"] == (
        "test-token"
    )


def test_invalid_permission_mode_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="permission_mode"):
        Fx(logs_dir=tmp_path, permission_mode="dangerous")


@pytest.mark.asyncio
async def test_configure_copies_task_skills_into_fx_profile(tmp_path):
    agent = Fx(logs_dir=tmp_path, skills_dir="/workspace/my skills")
    environment = AsyncMock()
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")

    await agent.configure(environment)

    commands = "\n".join(
        call.kwargs["command"] for call in environment.exec.call_args_list
    )
    assert "if [ -d '/workspace/my skills' ]" in commands
    assert 'mkdir -p "$HOME/.fx/skills"' in commands
    assert "cp -R '/workspace/my skills'/. \"$HOME/.fx/skills/\"" in commands


def test_build_mcp_config_uses_fx_native_schema(tmp_path):
    agent = Fx(
        logs_dir=tmp_path,
        mcp_servers=[
            MCPServerConfig(
                name="local-tools",
                transport="stdio",
                command="npx",
                args=["-y", "@example/mcp"],
            ),
            MCPServerConfig(
                name="events",
                transport="sse",
                url="https://example.test/sse",
            ),
            MCPServerConfig(
                name="api",
                transport="streamable-http",
                url="https://example.test/mcp",
            ),
        ],
    )

    assert json.loads(agent._build_mcp_config()) == {
        "mcp": {
            "local-tools": {
                "type": "local",
                "command": ["npx", "-y", "@example/mcp"],
                "enabled": True,
            },
            "events": {
                "type": "sse",
                "url": "https://example.test/sse",
                "enabled": True,
            },
            "api": {
                "type": "http",
                "url": "https://example.test/mcp",
                "enabled": True,
            },
        }
    }


@pytest.mark.asyncio
async def test_configure_writes_mcp_servers_to_fx_profile(tmp_path):
    uploaded: dict[str, str] = {}

    async def capture_upload(local_path: Path, remote_path: str):
        uploaded[remote_path] = local_path.read_text()

    agent = Fx(
        logs_dir=tmp_path,
        mcp_servers=[
            MCPServerConfig(
                name="local-tools",
                transport="stdio",
                command="tool-server",
            )
        ],
    )
    environment = AsyncMock()
    environment.default_user = None
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    environment.upload_file.side_effect = capture_upload

    await agent.configure(environment)

    remote_path = "/tmp/runtime-fx-mcp.json"
    assert json.loads(uploaded[remote_path]) == {
        "mcp": {
            "local-tools": {
                "type": "local",
                "command": ["tool-server"],
                "enabled": True,
            }
        }
    }
    commands = "\n".join(
        call.kwargs["command"] for call in environment.exec.call_args_list
    )
    assert 'mv /tmp/runtime-fx-mcp.json "$HOME/.fx/mcp.json"' in commands


def _write_fx_log(path: Path, records: list[dict], partial: str = "") -> None:
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records) + partial)


def _fx_usage(input_tokens: int, output_tokens: int, cache_read_tokens: int) -> dict:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
    }


def _write_killed_fx_session(sessions: Path) -> None:
    # fx writes its running usage totals as soon as each reply arrives. This
    # run was killed after its second reply, before that reply's items landed.
    _write_fx_log(
        sessions / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {"seq": 2, "ts": 1001, "kind": "turn_started"},
            {
                "seq": 3,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "do the task"},
            },
            {
                "seq": 4,
                "ts": 1002,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(100, 7, 80),
            },
            {
                "seq": 5,
                "ts": 1003,
                "kind": "item",
                "type": "tool_call",
                "data": {
                    "call_id": "call-1",
                    "tool_name": "shell",
                    "arguments_json": '{"command": "ls"}',
                },
            },
            {
                "seq": 6,
                "ts": 1004,
                "kind": "item",
                "type": "tool_result",
                "data": {
                    "call_id": "call-1",
                    "status": "success",
                    "preview": "README.md",
                },
            },
            {
                "seq": 7,
                "ts": 1005,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(150, 10, 120),
            },
        ],
        partial='{"v":1,"seq":8,"ts":1006,"kind":"item","ty',
    )
    # A subagent keeps its own session, which is not the run.
    _write_fx_log(
        sessions / "v2" / "child-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 2000,
                "kind": "session_created",
                "id": "child-id",
                "role": "child",
            }
        ],
    )


def test_convert_trajectory_reads_steps_and_usage_from_fx_session_log(tmp_path):
    _write_killed_fx_session(tmp_path / "sessions")
    agent = Fx(logs_dir=tmp_path, model_name="openai/gpt-5")

    trajectory = agent.convert_trajectory(tmp_path)

    assert trajectory is not None
    assert trajectory.session_id == "root-id"
    assert [step.source for step in trajectory.steps] == ["user", "agent", "agent"]
    reply = trajectory.steps[1]
    assert reply.tool_calls is not None
    assert reply.tool_calls[0].function_name == "shell"
    assert reply.tool_calls[0].arguments == {"command": "ls"}
    assert reply.observation is not None
    assert reply.observation.results[0].content == "README.md"
    assert reply.metrics is not None
    assert (
        reply.metrics.prompt_tokens,
        reply.metrics.cached_tokens,
        reply.metrics.completion_tokens,
    ) == (100, 80, 7)
    # The reply whose items the kill cut off keeps its own usage.
    cut_off = trajectory.steps[2]
    assert cut_off.extra == {"items_missing": True}
    assert cut_off.metrics is not None
    assert (
        cut_off.metrics.prompt_tokens,
        cut_off.metrics.cached_tokens,
        cut_off.metrics.completion_tokens,
    ) == (50, 40, 3)
    final = trajectory.final_metrics
    assert final is not None
    assert (
        final.total_prompt_tokens,
        final.total_cached_tokens,
        final.total_completion_tokens,
    ) == (150, 120, 10)


def test_populate_context_prefers_session_usage_over_fx_json(tmp_path):
    agent = Fx(logs_dir=tmp_path, model_name="openai/gpt-5")
    (tmp_path / "fx.json").write_text(
        json.dumps(
            {"usage": {"input_tokens": 9, "output_tokens": 4, "cache_read_tokens": 5}}
        )
        + "\n"
    )

    # An fx that saves no usage in its session log: fx.json's totals.
    context = AgentContext()
    agent.populate_context_post_run(context)
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        9,
        5,
        4,
    )

    _write_killed_fx_session(tmp_path / "sessions")
    context = AgentContext()
    agent.populate_context_post_run(context)
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        150,
        120,
        10,
    )
    assert (tmp_path / "trajectory.json").exists()


@pytest.mark.asyncio
async def test_fx_sessions_sync_live_and_are_copied_when_the_run_is_cancelled(
    tmp_path, monkeypatch
):
    _clear_fx_auth_env(monkeypatch)

    async def exec_command(*_args, **kwargs):
        if "fx ask " in kwargs["command"]:
            # Harbor cancels the run when the agent times out.
            raise asyncio.CancelledError
        stdout = "/root" if 'printf %s "$HOME"' in kwargs["command"] else ""
        return AsyncMock(return_code=0, stdout=stdout, stderr="")

    environment = AsyncMock()
    environment.default_user = None
    environment.exec.side_effect = exec_command
    agent = Fx(
        logs_dir=tmp_path,
        model_name="vercel_ai_gateway/anthropic/claude-opus-4-6",
        extra_env={"AI_GATEWAY_API_KEY": "test-key"},
    )

    await agent.configure(environment)
    assert agent.remote_session_logs_dir == PurePosixPath("/root/.fx/sessions")

    with pytest.raises(asyncio.CancelledError):
        await agent.run("do the task", environment, AsyncMock())

    copy_command = environment.exec.await_args_list[-1].kwargs["command"]
    assert "/logs/agent/sessions" in copy_command


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash"
)
@pytest.mark.asyncio
async def test_fx_run_copies_only_the_sessions_it_created(tmp_path, monkeypatch):
    _clear_fx_auth_env(monkeypatch)
    environment = AsyncMock()
    environment.default_user = None
    environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    agent = Fx(
        logs_dir=tmp_path / "logs",
        model_name="vercel_ai_gateway/anthropic/claude-opus-4-6",
        extra_env={"AI_GATEWAY_API_KEY": "test-key"},
    )
    await agent.run("do the task", environment, AsyncMock())
    ask_command = _fx_ask_call(environment).kwargs["command"]
    copy_command = environment.exec.await_args_list[-1].kwargs["command"]

    home = tmp_path / "home"
    store = home / ".fx" / "sessions" / "v2"
    (store / "earlier-run").mkdir(parents=True)
    (store / "index.jsonl").write_text("{}\n")
    dest = tmp_path / "agent-sessions"
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "")}

    def sh(command: str) -> None:
        command = command.replace("/logs/agent/sessions", str(dest))
        subprocess.run(["bash", "-c", command], env=env, check=True)

    # The listing that runs before fx, then the run's own sessions.
    sh(next(part for part in ask_command.split("; ") if part.startswith("ls -1 ")))
    (store / "this-run" / "blobs").mkdir(parents=True)
    (store / "this-run" / "log.jsonl").write_text("{}\n")
    (store / "this-run-child").mkdir()
    sh(copy_command)

    assert sorted(p.name for p in (dest / "v2").iterdir()) == [
        "this-run",
        "this-run-child",
    ]
    assert (dest / "v2" / "this-run" / "log.jsonl").is_file()
    # The listing of earlier sessions is removed.
    assert not Path(copy_command.rsplit("rm -f ", 1)[1]).exists()


def test_step_costs_add_up_to_the_reported_tokens(tmp_path):
    import litellm

    # A retried reply (two usage totals before one step), then a reply whose
    # items a kill cut off.
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {
                "seq": 2,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "do the task"},
            },
            {
                "seq": 3,
                "ts": 1002,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(100, 7, 80),
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(160, 9, 120),
            },
            {
                "seq": 5,
                "ts": 1004,
                "kind": "item",
                "type": "tool_call",
                "data": {
                    "call_id": "call-1",
                    "tool_name": "shell",
                    "arguments_json": "{}",
                },
            },
            {
                "seq": 6,
                "ts": 1005,
                "kind": "item",
                "type": "tool_result",
                "data": {"call_id": "call-1", "status": "success", "preview": "ok"},
            },
            {
                "seq": 7,
                "ts": 1006,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(210, 12, 160),
            },
        ],
    )
    agent = Fx(logs_dir=tmp_path, model_name="openai/gpt-4o")
    context = AgentContext()

    agent.populate_context_post_run(context)

    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    agent_steps = [step for step in trajectory["steps"] if step["source"] == "agent"]
    assert [step["metrics"]["prompt_tokens"] for step in agent_steps] == [160, 50]
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        210,
        160,
        12,
    )
    input_cost, output_cost = litellm.cost_per_token(
        model="gpt-4o",
        prompt_tokens=210,
        completion_tokens=12,
        cache_read_input_tokens=160,
    )
    assert context.cost_usd == pytest.approx(input_cost + output_cost)
    assert context.cost_usd == pytest.approx(
        sum(step["metrics"]["cost_usd"] for step in agent_steps)
    )


def test_populate_context_reads_a_damaged_fx_json_without_raising(tmp_path):
    agent = Fx(logs_dir=tmp_path, model_name="openai/gpt-5")
    # A wrongly typed count, then a line fx was killed while writing, cut in
    # the middle of a character.
    (tmp_path / "fx.json").write_bytes(
        b'{"usage": {"input_tokens": 9, "output_tokens": "4", "cache_read_tokens": true}}\n'
        + b"[" * 2000
        + b"\n"
        + '{"output":"I\u2019'.encode()[:-1]
    )
    context = AgentContext()

    agent.populate_context_post_run(context)

    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        9,
        0,
        0,
    )


def test_fx_trials_export_as_harbor_traces(tmp_path):
    from harbor.utils import traces_utils

    assert Fx.capabilities.atif is True
    assert FxDev.capabilities.atif is True
    trial_name = "hello-world__abc"
    trial_dir = tmp_path / "job" / trial_name
    agent_dir = trial_dir / "agent"
    _write_fx_log(
        agent_dir / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {
                "seq": 2,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "do the task"},
            },
            {
                "seq": 3,
                "ts": 1002,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(100, 7, 80),
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "item",
                "type": "assistant",
                "data": {"text": "Done."},
            },
        ],
    )
    Fx(logs_dir=agent_dir, model_name="openai/gpt-5").populate_context_post_run(
        AgentContext()
    )
    (trial_dir / "result.json").write_text(
        json.dumps(
            {
                "trial_name": trial_name,
                "task_name": "hello-world",
                "config": {"agent": {"name": "fx", "model_name": "openai/gpt-5"}},
            }
        )
    )
    traces_utils._RESULT_JSON_CACHE.clear()

    dataset = traces_utils.export_traces(tmp_path / "job", use_rich_progress=False)

    assert len(dataset) == 1
    assert dataset[0]["agent"] == "fx"


_FX_FIXTURES = Path(__file__).parent / "fixtures" / "fx"


def _fx_fixture_trajectory(
    tmp_path: Path, name: str, model: str
) -> tuple[dict, AgentContext]:
    """Runs a real fx session's logs through the agent, as Harbor does after a trial."""
    shutil.copytree(_FX_FIXTURES / name, tmp_path, dirs_exist_ok=True)
    agent = Fx(logs_dir=tmp_path, model_name=model)
    context = AgentContext()
    agent.populate_context_post_run(context)
    from harbor.utils.trajectory_validator import validate_trajectory

    trajectory_path = tmp_path / "trajectory.json"
    assert validate_trajectory(trajectory_path)
    return json.loads(trajectory_path.read_text()), context


def _step_costs(trajectory: dict) -> list[float]:
    costs = [s["metrics"]["cost_usd"] for s in trajectory["steps"] if "metrics" in s]
    for subagent in trajectory.get("subagent_trajectories", []):
        costs += _step_costs(subagent)
    return costs


def test_converts_a_real_fx_run_with_a_subagent(tmp_path):
    import litellm

    trajectory, context = _fx_fixture_trajectory(
        tmp_path, "subagent-run", "vercel_ai_gateway/openai/gpt-5"
    )

    steps = trajectory["steps"]
    assert [step["source"] for step in steps] == ["user", "agent", "agent", "agent"]
    # Each call appears once, though fx also saved it as running when it started.
    calls = [
        call["tool_call_id"] for step in steps for call in step.get("tool_calls", [])
    ]
    assert calls == ["write_notes", "count_lines"]
    assert "NOTES_WRITTEN" in steps[1]["observation"]["results"][0]["content"]
    assert steps[2]["message"] == "I'll have a subagent count the lines."
    assert steps[3]["message"] == "Done: notes.txt has 2 lines."
    # The root runs the model Harbor parsed from the trial's: its prefs name
    # the profile's model.
    assert {step.get("model_name") for step in steps if step["source"] == "agent"} == {
        "openai/gpt-5"
    }

    # The subagent's own trajectory, and the call that started it points at it.
    (subagent,) = trajectory["subagent_trajectories"]
    assert subagent["trajectory_id"] == "J8bA4PsV2JM1"
    assert [step["message"] for step in subagent["steps"]] == [
        "Count the lines in notes.txt and reply with the count.",
        "The file has 2 lines.",
    ]
    (result,) = steps[2]["observation"]["results"]
    assert result["subagent_trajectory_ref"] == [
        {"trajectory_id": "J8bA4PsV2JM1", "session_id": "J8bA4PsV2JM1"}
    ]

    # The subagent ran gpt-4o, which its prefs name, and is priced at that rate.
    assert subagent["agent"]["model_name"] == "openai/gpt-4o"
    (reply,) = [step for step in subagent["steps"] if step["source"] == "agent"]
    assert reply["model_name"] == "openai/gpt-4o"
    input_cost, output_cost = litellm.cost_per_token(
        model="gpt-4o", prompt_tokens=900, completion_tokens=9
    )
    assert reply["metrics"]["cost_usd"] == pytest.approx(input_cost + output_cost)

    # The root's 600/300/42 plus the subagent's 900/0/9.
    final = trajectory["final_metrics"]
    assert (
        final["total_prompt_tokens"],
        final["total_cached_tokens"],
        final["total_completion_tokens"],
    ) == (1500, 300, 51)
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        1500,
        300,
        51,
    )
    assert context.cost_usd == pytest.approx(sum(_step_costs(trajectory)))
    assert subagent["final_metrics"]["total_cost_usd"] == pytest.approx(
        sum(_step_costs(subagent))
    )


def test_converts_a_real_fx_run_killed_while_a_command_runs(tmp_path):
    trajectory, context = _fx_fixture_trajectory(
        tmp_path, "killed-while-running", "vercel_ai_gateway/openai/gpt-4o"
    )

    steps = trajectory["steps"]
    assert [step["source"] for step in steps] == ["user", "agent", "agent"]
    assert "FIRST_DONE" in steps[1]["observation"]["results"][0]["content"]
    # The step whose command was still running keeps its text, its call and
    # its reply's tokens.
    running = steps[2]
    assert running["message"] == "Now the slow build."
    assert running["extra"] == {"unfinished": True}
    assert [call["arguments"]["command"] for call in running["tool_calls"]] == [
        "sleep 60"
    ]
    assert "observation" not in running
    assert (
        running["metrics"]["prompt_tokens"],
        running["metrics"]["cached_tokens"],
        running["metrics"]["completion_tokens"],
    ) == (150, 100, 8)
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        250,
        100,
        13,
    )
    assert context.cost_usd == pytest.approx(sum(_step_costs(trajectory)))


def test_convert_trajectory_reads_items_fx_stored_as_blobs(tmp_path):
    session = tmp_path / "sessions" / "v2" / "root-id"
    stored, gone = "a" * 64, "b" * 64
    _write_fx_log(
        session / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {
                "seq": 2,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 3,
                "ts": 1002,
                "kind": "item",
                "type": "assistant",
                "data": {"$blob": stored},
                "blobs": [stored],
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "item",
                "type": "assistant",
                "data": {"$blob": gone},
                "blobs": [gone],
            },
        ],
    )
    (session / "blobs").mkdir(parents=True)
    (session / "blobs" / stored).write_text(json.dumps({"text": "A long answer."}))

    trajectory = Fx(logs_dir=tmp_path, model_name="openai/gpt-5").convert_trajectory(
        tmp_path
    )

    assert trajectory is not None
    assert [step.message for step in trajectory.steps] == ["go", "A long answer.", ""]
    assert trajectory.steps[1].extra is None
    assert trajectory.steps[2].extra == {"payload_missing": True}


def test_convert_trajectory_drops_a_turn_fx_wrote_again(tmp_path):
    # fx closes a turn whose streamed items differ from the final ones as
    # superseded and writes the whole turn again.
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {"seq": 2, "ts": 1001, "kind": "turn_started", "turn": 1},
            {
                "seq": 3,
                "ts": 1002,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(100, 7, 80),
            },
            {
                "seq": 5,
                "ts": 1004,
                "kind": "item",
                "type": "assistant",
                "data": {"text": "stale"},
            },
            {"seq": 6, "ts": 1005, "kind": "item", "type": "superseded", "data": {}},
            {
                "seq": 7,
                "ts": 1006,
                "kind": "turn_interrupted",
                "turn": 1,
                "reason": "failed",
            },
            {"seq": 8, "ts": 1007, "kind": "turn_started", "turn": 2},
            {
                "seq": 9,
                "ts": 1008,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 10,
                "ts": 1009,
                "kind": "item",
                "type": "assistant",
                "data": {"text": "final"},
            },
            {"seq": 11, "ts": 1010, "kind": "turn_committed", "turn": 2},
        ],
    )

    trajectory = Fx(logs_dir=tmp_path, model_name="openai/gpt-5").convert_trajectory(
        tmp_path
    )

    assert trajectory is not None
    assert [step.message for step in trajectory.steps] == ["go", "final"]
    # The dropped reply's tokens move to the reply written again.
    assert trajectory.steps[1].metrics is not None
    assert trajectory.steps[1].metrics.prompt_tokens == 100


def test_fx_dev_trajectories_keep_the_fx_dev_name(tmp_path):
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {
                "seq": 2,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
        ],
    )

    trajectory = FxDev(logs_dir=tmp_path, model_name="openai/gpt-5").convert_trajectory(
        tmp_path
    )

    assert trajectory is not None
    assert trajectory.agent.name == AgentName.FX_DEV.value


def test_populate_context_finds_usage_before_a_last_line_without_it(tmp_path):
    agent = Fx(logs_dir=tmp_path, model_name="openai/gpt-5")
    (tmp_path / "fx.json").write_text(
        '{"usage": {"input_tokens": 9, "output_tokens": 4, "cache_read_tokens": 2}}\n'
        '{"event": "done"}\n'
    )
    context = AgentContext()

    agent.populate_context_post_run(context)

    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        9,
        2,
        4,
    )


def test_a_running_call_whose_call_item_was_written_appears_once(tmp_path):
    call = {
        "call_id": "call-1",
        "tool_name": "shell",
        "arguments_json": '{"command": "ls"}',
    }
    # fx saved the call as running, then streamed the call but not its result.
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {"seq": 2, "ts": 1001, "kind": "turn_started", "turn": 1},
            {
                "seq": 3,
                "ts": 1002,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "item",
                "type": "tool_running",
                "data": call,
            },
            {"seq": 5, "ts": 1004, "kind": "item", "type": "tool_call", "data": call},
        ],
    )

    trajectory = Fx(logs_dir=tmp_path, model_name="openai/gpt-5").convert_trajectory(
        tmp_path
    )

    assert trajectory is not None
    calls = [c.tool_call_id for step in trajectory.steps for c in step.tool_calls or []]
    assert calls == ["call-1"]


@pytest.fixture
def fx_price_table(monkeypatch):
    """Pricing entries the pricing tests control, so they do not depend on
    LiteLLM's catalog."""
    import litellm

    rates = {
        "fx-test-model": (1e-6, 2e-6, 1e-7),
        "openai/fx-test-full": (3e-6, 4e-6, 3e-7),
    }
    for name, (input_rate, output_rate, cache_rate) in rates.items():
        monkeypatch.setitem(
            litellm.model_cost,
            name,
            {
                "input_cost_per_token": input_rate,
                "output_cost_per_token": output_rate,
                "cache_read_input_token_cost": cache_rate,
                "litellm_provider": "openai",
                "mode": "chat",
            },
        )


# 100 prompt tokens, 80 of them cached, and 7 completion tokens.
_FX_TEST_COST = 20 * 1e-6 + 80 * 1e-7 + 7 * 2e-6
_FX_TEST_FULL_COST = 20 * 3e-6 + 80 * 3e-7 + 7 * 4e-6


@pytest.mark.parametrize(
    ("trial_model", "step_model", "cost"),
    [
        # The model ID Harbor parses for the Gateway, priced without its
        # provider.
        (
            "vercel_ai_gateway/openai/fx-test-model",
            "openai/fx-test-model",
            _FX_TEST_COST,
        ),
        # An entry under the full model name prices it, though its model ID
        # has none.
        (
            "vercel_ai_gateway/openai/fx-test-full",
            "openai/fx-test-full",
            _FX_TEST_FULL_COST,
        ),
        # A custom namespace is not a provider: its model is not priced as
        # another that shares its last part.
        ("vercel_ai_gateway/team/fx-test-model", "team/fx-test-model", None),
        # A model LiteLLM has no price for has no cost.
        ("vercel_ai_gateway/openai/fx-test-unknown", "openai/fx-test-unknown", None),
    ],
)
def test_a_step_without_a_reply_model_is_priced_by_the_model_fx_ran(
    tmp_path, fx_price_table, trial_model, step_model, cost
):
    # A reply cut off by a timeout has no provider model of its own, so it
    # takes the model fx ran: the one Harbor parsed from the trial's model.
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {
                "seq": 2,
                "ts": 1001,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 3,
                "ts": 1002,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(100, 7, 80),
            },
        ],
    )
    agent = Fx(logs_dir=tmp_path, model_name=trial_model)
    context = AgentContext()

    agent.populate_context_post_run(context)

    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    assert trajectory["agent"]["model_name"] == trial_model
    assert trajectory["steps"][-1]["model_name"] == step_model
    assert (
        context.n_input_tokens,
        context.n_cache_tokens,
        context.n_output_tokens,
    ) == (
        100,
        80,
        7,
    )
    if cost is None:
        assert context.cost_usd is None
    else:
        assert context.cost_usd == pytest.approx(cost)


def test_a_step_carrying_several_replies_prices_each_reply_alone(tmp_path, monkeypatch):
    import litellm

    monkeypatch.setitem(
        litellm.model_cost,
        "fx-test-tiered",
        {
            "input_cost_per_token": 1e-6,
            "input_cost_per_token_above_272k_tokens": 2e-6,
            "output_cost_per_token": 2e-6,
            "output_cost_per_token_above_272k_tokens": 4e-6,
            "litellm_provider": "openai",
            "mode": "chat",
        },
    )
    # A subagent writes its items only when its turn ends, so the usage of
    # both replies comes before its first step. Each prompt is 200k tokens;
    # together they pass the 272k-token rate change that neither request did.
    _write_fx_log(
        tmp_path / "sessions" / "v2" / "root-id" / "log.jsonl",
        [
            {
                "seq": 1,
                "ts": 1000,
                "kind": "session_created",
                "id": "root-id",
                "role": "root",
            },
            {"seq": 2, "ts": 1001, "kind": "turn_started", "turn": 1},
            {
                "seq": 3,
                "ts": 1002,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(200_000, 1_000, 0),
            },
            {
                "seq": 4,
                "ts": 1003,
                "kind": "set",
                "key": "usage",
                "value": _fx_usage(400_000, 2_000, 0),
            },
            {
                "seq": 5,
                "ts": 1004,
                "kind": "item",
                "type": "user",
                "data": {"text": "go"},
            },
            {
                "seq": 6,
                "ts": 1005,
                "kind": "item",
                "type": "assistant",
                "data": {"text": "Done."},
            },
        ],
    )
    agent = Fx(logs_dir=tmp_path, model_name="vercel_ai_gateway/openai/fx-test-tiered")
    context = AgentContext()

    agent.populate_context_post_run(context)

    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    (step,) = [step for step in trajectory["steps"] if step["source"] == "agent"]
    assert step["metrics"]["prompt_tokens"] == 400_000
    assert [reply["input_tokens"] for reply in step["metrics"]["extra"]["replies"]] == [
        200_000,
        200_000,
    ]
    assert context.cost_usd == pytest.approx(2 * (200_000 * 1e-6 + 1_000 * 2e-6))


_FX_ROOT = {"kind": "session_created", "role": "root", "id": "root-id"}
_FX_REPLY = {"kind": "item", "type": "assistant", "data": {"text": "done"}}


@pytest.fixture(params=["contained", "outside", "directory", "fifo"])
def place_fx_input(tmp_path, request):
    kind = request.param
    if sys.platform == "win32" and kind != "directory":
        pytest.skip("requires POSIX symlinks or FIFOs")

    def place(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "directory":
            path.mkdir()
        elif kind == "fifo":
            os.mkfifo(path)
        else:
            target = (tmp_path / "logs" if kind == "contained" else tmp_path) / "data"
            target.write_text(content)
            path.symlink_to(target)
        return kind == "contained"

    if kind != "fifo":
        yield place
        return

    def fail_on_block(signum, frame):
        pytest.fail("Reading the FX log blocked on a FIFO")

    previous = signal.signal(signal.SIGALRM, fail_on_block)
    signal.alarm(10)
    try:
        yield place
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_fx_json_reads_only_contained_regular_files(tmp_path, place_fx_input):
    logs = tmp_path / "logs"
    readable = place_fx_input(logs / "fx.json", '{"usage":{"input_tokens":9}}')
    context = AgentContext()
    Fx(logs_dir=logs).populate_context_post_run(context)
    assert context.n_input_tokens == (9 if readable else None)


def test_session_log_reads_only_contained_regular_files(tmp_path, place_fx_input):
    logs = tmp_path / "logs"
    readable = place_fx_input(
        logs / "sessions" / "v2" / "root-id" / "log.jsonl",
        "\n".join(map(json.dumps, (_FX_ROOT, _FX_REPLY))),
    )
    trajectory = Fx(logs_dir=logs).convert_trajectory(logs)
    if readable:
        assert trajectory is not None
        assert trajectory.steps[0].message == "done"
    else:
        assert trajectory is None


def test_blob_reads_only_contained_regular_files(tmp_path, place_fx_input):
    logs = tmp_path / "logs"
    session = logs / "sessions" / "v2" / "root-id"
    ref = "a" * 64
    _write_fx_log(
        session / "log.jsonl", [_FX_ROOT, {**_FX_REPLY, "data": {"$blob": ref}}]
    )
    readable = place_fx_input(session / "blobs" / ref, '{"text":"from blob"}')
    trajectory = Fx(logs_dir=logs).convert_trajectory(logs)
    assert trajectory is not None
    step = trajectory.steps[0]
    assert step.message == ("from blob" if readable else "")
    assert step.extra == (None if readable else {"payload_missing": True})


@pytest.mark.skipif(sys.platform == "win32", reason="requires directory symlinks")
@pytest.mark.parametrize("contained", [False, True])
def test_linked_sessions_directory_respects_logs_root(tmp_path, contained):
    logs = tmp_path / "logs"
    logs.mkdir()
    store = (logs if contained else tmp_path) / "store"
    _write_fx_log(store / "root-id" / "log.jsonl", [_FX_ROOT, _FX_REPLY])
    (logs / "sessions").symlink_to(store, target_is_directory=True)
    trajectory = Fx(logs_dir=logs).convert_trajectory(logs)
    if contained:
        assert trajectory is not None and trajectory.session_id == "root-id"
    else:
        assert trajectory is None


@pytest.mark.skipif(sys.platform == "win32", reason="requires symlinks")
def test_trajectory_replaces_symlink_without_writing_to_its_target(tmp_path):
    logs = tmp_path / "logs"
    _write_fx_log(logs / "sessions" / "root-id" / "log.jsonl", [_FX_ROOT, _FX_REPLY])
    target = tmp_path / "old-trajectory.json"
    target.write_bytes(b"unchanged")
    trajectory = logs / "trajectory.json"
    trajectory.symlink_to(target)
    Fx(logs_dir=logs).populate_context_post_run(AgentContext())
    assert target.read_bytes() == b"unchanged"
    assert not trajectory.is_symlink()
    assert json.loads(trajectory.read_text())["steps"][0]["message"] == "done"


@pytest.mark.parametrize("invalid", [True, False, -1, float("nan"), float("inf")])
def test_session_usage_keeps_the_last_valid_counter(tmp_path, invalid):
    samples = [
        {"input_tokens": invalid, "output_tokens": 2},
        {"input_tokens": 9, "output_tokens": 1},
        {"input_tokens": invalid, "output_tokens": 5},
        {"input_tokens": 10, "cache_read_tokens": invalid},
    ]
    records = [{"kind": "set", "key": "usage", "value": s} for s in samples]
    _write_fx_log(
        tmp_path / "sessions" / "root-id" / "log.jsonl",
        [_FX_ROOT, *records, _FX_REPLY],
    )
    trajectory = Fx(logs_dir=tmp_path).convert_trajectory(tmp_path)
    assert trajectory is not None
    metrics = trajectory.steps[0].metrics
    assert metrics is not None and metrics.extra is not None
    replies = metrics.extra["replies"]
    assert [r["input_tokens"] for r in replies] == [None, 9, None, 1]
    assert [r["output_tokens"] for r in replies] == [2, None, 3, None]
    assert metrics.prompt_tokens == 10
    assert metrics.completion_tokens == 5
    assert metrics.cached_tokens is None
    totals = trajectory.final_metrics
    assert totals is not None
    assert totals.total_prompt_tokens == 10
    assert totals.total_completion_tokens == 5
    assert totals.total_cached_tokens is None


@pytest.mark.parametrize("invalid", [True, False, -1, float("nan"), float("inf")])
def test_fx_json_rejects_invalid_counts_but_keeps_valid_fields(tmp_path, invalid):
    (tmp_path / "fx.json").write_text(json.dumps({"usage": _fx_usage(invalid, 4, 2)}))
    context = AgentContext()
    Fx(logs_dir=tmp_path).populate_context_post_run(context)
    assert context.n_input_tokens == 0
    assert context.n_output_tokens == 4
    assert context.n_cache_tokens == 2


@pytest.mark.parametrize(
    "costs",
    [
        (True, 0),
        (0, False),
        (-1, 2),
        (0, float("nan")),
        (float("inf"), 0),
        (sys.float_info.max, sys.float_info.max),
    ],
)
def test_invalid_pricing_does_not_overwrite_token_usage(
    tmp_path, monkeypatch, fx_price_table, costs
):
    import litellm

    _write_killed_fx_session(tmp_path / "sessions")
    monkeypatch.setattr(litellm, "cost_per_token", lambda **kwargs: costs)
    context = AgentContext()
    agent = Fx(logs_dir=tmp_path, model_name="openai/fx-test-model")
    agent.populate_context_post_run(context)
    assert context.n_input_tokens == 150
    assert context.cost_usd is None
    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    assert all(
        "cost_usd" not in s["metrics"] for s in trajectory["steps"] if "metrics" in s
    )


def test_session_recovers_after_deep_json_and_invalid_utf8(tmp_path):
    path = tmp_path / "sessions" / "root-id" / "log.jsonl"
    _write_fx_log(path, [_FX_ROOT])
    with path.open("ab") as handle:
        handle.write(b"[" * 2000 + b"]" * 2000 + b"\n")
        handle.write(json.dumps(_FX_REPLY).encode().replace(b"done", b"bad \xff"))
    trajectory = Fx(logs_dir=tmp_path).convert_trajectory(tmp_path)
    assert trajectory is not None
    assert trajectory.steps[0].message == "bad \ufffd"
