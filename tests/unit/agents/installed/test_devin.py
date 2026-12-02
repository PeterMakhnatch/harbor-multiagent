from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed.devin import Devin
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import MCPServerConfig


@pytest.mark.parametrize(
    ("model_name", "expected"),
    [
        (None, None),
        ("", None),
        ("claude-opus-4.7", "claude-opus-4.7"),
        ("devin/claude-opus-4.7", "devin/claude-opus-4.7"),
        ("anthropic/claude-opus-4.7", "claude-opus-4.7"),
    ],
)
def test_execution_model_name_returns_devin_cli_slug(
    tmp_path, model_name: str | None, expected: str | None
) -> None:
    agent = Devin(logs_dir=tmp_path, model_name=model_name)

    assert agent._execution_model_name() == expected


def test_build_mcp_config_supports_all_transports(tmp_path) -> None:
    agent = Devin(
        logs_dir=tmp_path,
        mcp_servers=[
            MCPServerConfig(
                name="local",
                transport="stdio",
                command="python",
                args=["server.py", "--flag"],
            ),
            MCPServerConfig(
                name="events",
                transport="sse",
                url="http://events:8000/sse",
            ),
            MCPServerConfig(
                name="tools",
                transport="streamable-http",
                url="http://tools:8000/mcp",
            ),
        ],
    )

    assert Devin.capabilities.mcp_servers is True
    assert agent._build_mcp_config() == {
        "mcpServers": {
            "local": {
                "command": "python",
                "args": ["server.py", "--flag"],
            },
            "events": {
                "url": "http://events:8000/sse",
                "transport": "sse",
            },
            "tools": {
                "url": "http://tools:8000/mcp",
                "transport": "http",
            },
        }
    }


@pytest.mark.asyncio
async def test_write_mcp_config_uses_devin_config_directory(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Devin(
        logs_dir=tmp_path,
        mcp_servers=[
            MCPServerConfig(
                name="tools",
                transport="streamable-http",
                url="http://tools:8000/mcp",
            )
        ],
    )
    exec_as_agent = AsyncMock(
        return_value=SimpleNamespace(stdout="/custom/config/devin\n")
    )
    upload_config = AsyncMock()
    monkeypatch.setattr(agent, "exec_as_agent", exec_as_agent)
    monkeypatch.setattr(agent, "_upload_config_text", upload_config)

    await agent._write_mcp_config(environment=cast(BaseEnvironment, object()))

    exec_call = exec_as_agent.await_args
    assert exec_call is not None
    command = exec_call.kwargs["command"]
    assert "XDG_CONFIG_HOME" in command
    assert 'mkdir -p "$CONFIG_DIR"' in command
    upload_call = upload_config.await_args
    assert upload_call is not None
    uploaded = upload_call.kwargs
    assert uploaded["remote_path"] == "/custom/config/devin/mcp_config.json"
    assert uploaded["filename"] == "mcp_config.json"
    assert json.loads(uploaded["content"]) == agent._build_mcp_config()


@pytest.mark.asyncio
@pytest.mark.parametrize("skip_install", [False, True])
async def test_setup_writes_credentials_once(
    tmp_path, monkeypatch: pytest.MonkeyPatch, skip_install: bool
) -> None:
    agent = Devin(
        logs_dir=tmp_path,
        extra_env={"DEVIN_API_KEY": "secret"},
        skip_install=skip_install,
    )
    monkeypatch.setattr(agent, "ensure_system_dependencies", AsyncMock())
    monkeypatch.setattr(
        agent,
        "exec_as_agent",
        AsyncMock(return_value=SimpleNamespace(stdout="/data/devin\n")),
    )
    upload_config = AsyncMock()
    monkeypatch.setattr(agent, "_upload_config_text", upload_config)
    environment = AsyncMock()
    environment.exec.return_value = SimpleNamespace(return_code=1, stdout="")

    await agent.setup(cast(BaseEnvironment, environment))

    credentials = [
        call.kwargs["content"]
        for call in upload_config.await_args_list
        if call.kwargs["filename"] == "credentials.toml"
    ]
    assert credentials == ['windsurf_api_key = "secret"\n']
    assert "DEVIN_API_KEY" not in agent._extra_env


def _db_value(value):
    return json.dumps(value) if isinstance(value, dict) else value


def _write_db(
    path,
    nodes=((1, None, '{"role":"user","content":"hello"}'),),
    *,
    tip=1,
    metadata=None,
    session_id="session",
):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            "CREATE TABLE sessions (id, main_chain_id, metadata, last_activity_at);"
            "CREATE TABLE message_nodes "
            "(session_id, node_id, parent_node_id, chat_message, created_at);"
        )
        db.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, 1)",
            (session_id, tip, _db_value(metadata)),
        )
        db.executemany(
            "INSERT INTO message_nodes VALUES (?, ?, ?, ?, ?)",
            (
                (session_id, node, parent, _db_value(msg), node)
                for node, parent, msg in nodes
            ),
        )
        db.commit()


@pytest.mark.parametrize(
    ("costs", "expected_usd"),
    [
        ({"total_credit_cost": 3.25, "total_acu_cost": 5}, 3.25),
        ({"total_credit_cost": 0, "total_acu_cost": 5}, 10.0),
        ({"total_credit_cost": 0.0}, 0.0),
    ],
)
def test_populate_context_from_main_chain(tmp_path, costs, expected_usd):
    logs = tmp_path / "logs #1"
    logs.mkdir()
    usage = {
        "request_id": "req-1",
        "metrics": {
            "input_tokens": 10,
            "cache_read_tokens": 2,
            "cache_creation_tokens": 3,
            "output_tokens": 4,
        },
    }
    calls = [
        {"id": "a", "name": "read", "arguments": {"file": "one"}},
        {"id": "b", "function": {"name": "list", "arguments": '{"dir":"two"}'}},
    ]
    _write_db(
        logs / "sessions.db",
        [
            (1, None, {"role": "user", "content": "start"}),
            (2, 1, {"role": "assistant", "content": "abandoned", "metadata": usage}),
            (3, 1, {"role": "assistant", "tool_calls": calls, "metadata": usage}),
            (4, 3, {"role": "tool", "tool_call_id": "b", "content": "second"}),
            (5, 4, {"role": "tool", "tool_call_id": "a", "content": "first"}),
            (6, 5, {"role": "assistant", "content": "duplicate", "metadata": usage}),
            (
                7,
                6,
                {
                    "role": "assistant",
                    "content": "done",
                    "metadata": {
                        "request_id": "req-2",
                        "metrics": {"output_tokens": 1},
                    },
                },
            ),
        ],
        tip=7,
        metadata=costs,
    )
    ctx = AgentContext()
    Devin(logs_dir=logs).populate_context_post_run(ctx)
    trajectory = json.loads((logs / "trajectory.json").read_text())
    assert trajectory["session_id"] == "session"
    steps = trajectory["steps"]
    assert [s["message"] for s in steps] == ["start", "Tool call", "duplicate", "done"]
    assert steps[1]["timestamp"] == "1970-01-01T00:00:03Z"
    assert steps[1]["tool_calls"] == [
        {"tool_call_id": "a", "function_name": "read", "arguments": {"file": "one"}},
        {"tool_call_id": "b", "function_name": "list", "arguments": {"dir": "two"}},
    ]
    assert steps[1]["observation"]["results"] == [
        {"source_call_id": "a", "content": "first"},
        {"source_call_id": "b", "content": "second"},
    ]
    assert steps[1]["metrics"] == {
        "prompt_tokens": 15,
        "completion_tokens": 4,
        "cached_tokens": 2,
    }
    assert "metrics" not in steps[2]
    assert steps[3]["metrics"] == {"prompt_tokens": 0, "completion_tokens": 1}
    assert trajectory["final_metrics"] == {
        "total_prompt_tokens": 15,
        "total_completion_tokens": 5,
        "total_cached_tokens": 2,
        "total_cost_usd": expected_usd,
        "total_steps": 4,
        "extra": costs,
    }
    assert (
        ctx.n_input_tokens,
        ctx.n_output_tokens,
        ctx.n_cache_tokens,
        ctx.cost_usd,
    ) == (
        15,
        5,
        2,
        expected_usd,
    )


def test_parent_cycle_visits_each_node_once(tmp_path):
    _write_db(
        tmp_path / "sessions.db",
        [
            (1, 2, {"role": "user", "content": "one"}),
            (2, 1, {"role": "assistant", "content": "two"}),
        ],
        tip=2,
    )
    # Keep a traversal regression from hanging the pytest process.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            "from harbor.agents.installed.devin import Devin; "
            "from harbor.models.agent.context import AgentContext; "
            "Devin(logs_dir=Path(sys.argv[1])).populate_context_post_run(AgentContext())",
            str(tmp_path),
        ],
        check=True,
        timeout=10,
    )
    steps = json.loads((tmp_path / "trajectory.json").read_text())["steps"]
    assert [s["message"] for s in steps] == ["one", "two"]


@pytest.mark.parametrize(
    "filename",
    ["sessions.db", "sessions.db-wal", "sessions.db-shm", "sessions.db-journal"],
)
def test_db_readers_reject_external_symlinks(tmp_path, filename):
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "outside"
    db_path = logs / "sessions.db"
    _write_db(
        outside if filename == "sessions.db" else db_path,
        metadata={"total_credit_cost": 1},
    )
    if filename != "sessions.db":
        outside.touch()
    (logs / filename).symlink_to(outside)
    agent = Devin(logs_dir=logs)
    assert agent._load_messages_from_db() is None
    assert agent._load_session_costs("session") == {}


def test_db_alias_checks_sidecars_at_resolved_path(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    actual = logs / "snapshot"
    _write_db(actual)
    (logs / "sessions.db").symlink_to(actual)
    agent = Devin(logs_dir=logs)
    assert agent._load_messages_from_db() == (
        [({"role": "user", "content": "hello"}, 1)],
        "session",
    )
    outside = tmp_path / "outside"
    outside.touch()
    (logs / "snapshot-wal").symlink_to(outside)
    assert agent._load_messages_from_db() is None


@pytest.mark.parametrize(
    "filename", ["sessions.db", "sessions.db-wal", "sessions.db-shm"]
)
@pytest.mark.parametrize("kind", ["dangling", "directory"])
def test_db_readers_require_regular_files(tmp_path, filename, kind):
    if filename != "sessions.db":
        _write_db(tmp_path / "sessions.db", metadata={"total_acu_cost": 1})
    path = tmp_path / filename
    if kind == "dangling":
        path.symlink_to(tmp_path / "missing")
    else:
        path.mkdir()
    agent = Devin(logs_dir=tmp_path)
    assert agent._load_messages_from_db() is None
    assert agent._load_session_costs("session") == {}


def test_both_db_readers_open_read_only(tmp_path, monkeypatch):
    _write_db(tmp_path / "sessions.db", metadata={"total_acu_cost": 2})
    connect = sqlite3.connect

    def check_read_only(*args, **kwargs):
        conn = connect(*args, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM sessions WHERE 0")
        return conn

    monkeypatch.setattr(sqlite3, "connect", check_read_only)
    agent = Devin(logs_dir=tmp_path)
    assert agent._load_messages_from_db() is not None
    assert agent._load_session_costs("session") == {"total_acu_cost": 2.0}


@pytest.mark.parametrize("valid_db", [False, True])
def test_trajectory_symlink_never_updates_target(tmp_path, valid_db):
    logs = tmp_path / "logs"
    logs.mkdir()
    target = tmp_path / "outside"
    target.write_text("keep")
    trajectory = logs / "trajectory.json"
    trajectory.symlink_to(target)
    if valid_db:
        _write_db(logs / "sessions.db")
    Devin(logs_dir=logs).populate_context_post_run(AgentContext())
    assert target.read_text() == "keep"
    assert not trajectory.is_symlink()
    if valid_db:
        assert json.loads(trajectory.read_text())["session_id"] == "session"
    else:
        assert not trajectory.exists()


def test_exclusive_trajectory_write_preserves_new_file(tmp_path, monkeypatch):
    _write_db(tmp_path / "sessions.db", metadata={"total_credit_cost": 2})
    agent = Devin(logs_dir=tmp_path)
    path = tmp_path / "trajectory.json"
    load = agent._load_messages_from_db

    def concurrent_writer():
        path.write_text("other writer")
        return load()

    monkeypatch.setattr(agent, "_load_messages_from_db", concurrent_writer)
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    assert path.read_text() == "other writer"
    assert ctx.cost_usd == 2


@pytest.mark.parametrize("database", ["missing", "corrupt", "empty"])
def test_unusable_db_removes_stale_trajectory(tmp_path, database):
    db_path = tmp_path / "sessions.db"
    if database == "corrupt":
        db_path.write_bytes(b"not a database")
    elif database == "empty":
        _write_db(db_path, [])
    path = tmp_path / "trajectory.json"
    path.write_text("stale")
    agent = Devin(logs_dir=tmp_path)
    agent.populate_context_post_run(AgentContext())
    assert not path.exists()
    if database == "missing":
        assert agent._load_session_costs("session") == {}
        assert not db_path.exists()


@pytest.mark.parametrize("session_id", ["", 7, b"session", None])
def test_invalid_session_id(tmp_path, session_id):
    _write_db(tmp_path / "sessions.db", session_id=session_id)
    assert Devin(logs_dir=tmp_path)._load_messages_from_db() is None


@pytest.mark.parametrize("keep_valid", [False, True])
def test_invalid_chat_rows_do_not_discard_valid_messages(tmp_path, keep_valid):
    nodes = [(1, None, b"{}"), (2, None, "{"), (3, None, "[]"), (4, None, None)]
    msg = {"role": "user", "content": "survives"}
    if keep_valid:
        nodes.append((5, None, msg))
    _write_db(tmp_path / "sessions.db", nodes)
    result = Devin(logs_dir=tmp_path)._load_messages_from_db()
    assert result == (([(msg, 5)], "session") if keep_valid else None)


@pytest.mark.parametrize("metadata", [b'{"total_acu_cost": 2}', "{", "[]", "null", 1])
def test_invalid_cost_metadata(tmp_path, metadata):
    _write_db(tmp_path / "sessions.db", metadata=metadata)
    assert Devin(logs_dir=tmp_path)._load_session_costs("session") == {}


@pytest.mark.parametrize(
    "value", [True, False, -1, float("nan"), float("inf"), 10**400, "1", {}]
)
@pytest.mark.parametrize("key", ["total_credit_cost", "total_acu_cost"])
def test_invalid_cost_does_not_discard_other_cost(tmp_path, key, value):
    costs = {"total_credit_cost": 1, "total_acu_cost": 2}
    other = {k: float(v) for k, v in costs.items() if k != key}
    _write_db(tmp_path / "sessions.db", metadata={**costs, key: value})
    result = Devin(logs_dir=tmp_path)._load_session_costs("session")
    assert result == other
    assert all(type(cost) is float for cost in result.values())


def test_acu_conversion_overflow_omits_usd(tmp_path):
    _write_db(tmp_path / "sessions.db", metadata={"total_acu_cost": sys.float_info.max})
    ctx = AgentContext(cost_usd=3)
    Devin(logs_dir=tmp_path).populate_context_post_run(ctx)
    metrics = json.loads((tmp_path / "trajectory.json").read_text())["final_metrics"]
    assert metrics["extra"] == {"total_acu_cost": sys.float_info.max}
    assert "total_cost_usd" not in metrics
    assert ctx.cost_usd is None


@pytest.mark.parametrize(
    "field",
    ["output_tokens", "input_tokens", "cache_read_tokens", "cache_creation_tokens"],
)
@pytest.mark.parametrize(
    "value", [True, False, -1, 1.0, float("nan"), float("inf"), "1", {}]
)
def test_invalid_token_field_rejects_usage(field, value):
    metrics = {"output_tokens": 2, field: value}
    assert Devin._step_metrics({"metadata": {"metrics": metrics}}) is None


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        [],
        "invalid",
        {"metrics": []},
        {"metrics": {}},
        {"metrics": {"output_tokens": None}},
    ],
)
def test_missing_or_malformed_usage(metadata):
    assert Devin._step_metrics({"metadata": metadata}) is None


def test_null_optional_tokens_default_to_zero():
    metrics = Devin._step_metrics(
        {
            "metadata": {
                "metrics": {
                    "output_tokens": 0,
                    "input_tokens": None,
                    "cache_read_tokens": None,
                    "cache_creation_tokens": None,
                }
            }
        }
    )
    assert metrics is not None
    assert (
        metrics.prompt_tokens,
        metrics.completion_tokens,
        metrics.cached_tokens,
    ) == (0, 0, None)


@pytest.mark.parametrize(
    "value",
    [None, True, False, float("nan"), float("inf"), -(10**30), 10**400, "0", {}],
)
def test_invalid_timestamp(value):
    assert Devin._format_timestamp(value) is None


@pytest.mark.parametrize(
    ("value", "expected"), [(-1, "1969-12-31T23:59:59Z"), (1.5, "1970-01-01T00:00:01Z")]
)
def test_representable_timestamp(value, expected):
    assert Devin._format_timestamp(value) == expected


def test_malformed_messages_do_not_hide_valid_steps(tmp_path):
    usage = {"request_id": ["bad"], "metrics": {"output_tokens": 3}}
    messages = [
        None,
        {"role": "tool", "tool_call_id": {"bad": 1}, "content": "unused"},
        {"role": "tool", "tool_call_id": "", "content": "unused"},
        {"role": "assistant", "content": "plain", "tool_calls": 7, "metadata": ["bad"]},
        {
            "role": "assistant",
            "metadata": usage,
            "tool_calls": [
                5,
                {"function": "bad", "id": [], "name": 7, "arguments": "[1]"},
                {"id": "b", "function": {"name": "read", "arguments": "{"}},
            ],
        },
        {"role": "assistant", "content": "last", "metadata": usage},
    ]
    trajectory = Devin(logs_dir=tmp_path)._messages_to_trajectory(
        [(msg, None) for msg in messages]
    )
    assert trajectory is not None
    plain, calls, last = trajectory.steps
    assert (plain.message, plain.tool_calls, plain.metrics) == ("plain", None, None)
    assert calls.tool_calls is not None
    assert [
        (c.tool_call_id, c.function_name, c.arguments) for c in calls.tool_calls
    ] == [
        ("", "", {"value": [1]}),
        ("b", "read", {"raw": "{"}),
    ]
    assert calls.observation is None
    assert last.message == "last"
    assert trajectory.final_metrics is not None
    assert trajectory.final_metrics.total_completion_tokens == 6
