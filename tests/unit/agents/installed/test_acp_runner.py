from __future__ import annotations

import asyncio
import builtins
import contextlib
import importlib.util
import io
import json
import os
import sys
import types
from pathlib import Path

import pytest


def _load_acp_runner_module(monkeypatch: pytest.MonkeyPatch):
    class FakeRequestError(Exception):
        def __init__(self, code: int, message: str, data=None) -> None:
            super().__init__(message)
            self.code = code
            self.data = data

        @classmethod
        def method_not_found(cls, method: str):
            return cls(-32601, "Method not found", {"method": method})

        @classmethod
        def invalid_params(cls, data=None):
            return cls(-32602, "Invalid params", data)

        @classmethod
        def internal_error(cls, data=None):
            return cls(-32603, "Internal error", data)

        @classmethod
        def resource_not_found(cls, uri: str | None = None):
            return cls(-32002, "Resource not found", {"uri": uri} if uri else None)

    class FakeModel:
        def __init__(self, **kwargs) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

        def model_dump(self, **kwargs):
            return dict(self.__dict__)

    def _model(name: str):
        return type(name, (FakeModel,), {})

    schema_module = types.ModuleType("acp.schema")
    for name in [
        "AgentMessageChunk",
        "AgentPlanUpdate",
        "AgentThoughtChunk",
        "AllowedOutcome",
        "AuthCapabilities",
        "AvailableCommandsUpdate",
        "ClientCapabilities",
        "CreateTerminalResponse",
        "ConfigOptionUpdate",
        "CurrentModeUpdate",
        "DeniedOutcome",
        "EnvVarAuthMethod",
        "EnvVariable",
        "FileSystemCapabilities",
        "KillTerminalResponse",
        "ReadTextFileResponse",
        "ReleaseTerminalResponse",
        "RequestPermissionResponse",
        "SessionInfoUpdate",
        "TerminalExitStatus",
        "TerminalOutputResponse",
        "ToolCall",
        "ToolCallProgress",
        "ToolCallStart",
        "UsageUpdate",
        "UserMessageChunk",
        "WaitForTerminalExitResponse",
        "WriteTextFileResponse",
    ]:
        setattr(schema_module, name, _model(name))

    interfaces_module = types.ModuleType("acp.interfaces")
    interfaces_module.Client = object

    acp_module = types.ModuleType("acp")
    acp_module.PROTOCOL_VERSION = 1
    acp_module.RequestError = FakeRequestError
    acp_module.spawn_agent_process = None
    acp_module.text_block = lambda text: {"type": "text", "text": text}

    monkeypatch.setitem(sys.modules, "acp", acp_module)
    monkeypatch.setitem(sys.modules, "acp.interfaces", interfaces_module)
    monkeypatch.setitem(sys.modules, "acp.schema", schema_module)

    module_name = "tests.unit.agents.installed._acp_runner_under_test"
    monkeypatch.delitem(sys.modules, module_name, raising=False)

    runner_path = (
        Path(__file__).resolve().parents[4]
        / "src/harbor/agents/installed/acp_runner.py"
    )
    spec = importlib.util.spec_from_file_location(module_name, runner_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module, FakeRequestError


@pytest.mark.asyncio
async def test_run_advertises_fs_and_terminal_capabilities(tmp_path, monkeypatch):
    module, _ = _load_acp_runner_module(monkeypatch)
    captured = {}

    class FakeResponse:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

        def model_dump(self, **kwargs):
            return dict(self.__dict__)

    class FakeConn:
        async def initialize(self, protocol_version, client_capabilities, **kwargs):
            captured["client_capabilities"] = client_capabilities
            return FakeResponse(agent_info={"name": "fake-agent"}, auth_methods=[])

        async def new_session(self, cwd, mcp_servers, **kwargs):
            return FakeResponse(session_id="session-1", models=None)

        async def prompt(self, session_id, prompt, **kwargs):
            return {"stopReason": "end_turn"}

    class FakeProcessContext:
        async def __aenter__(self):
            return FakeConn(), object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        module, "spawn_agent_process", lambda *args, **kwargs: FakeProcessContext()
    )

    exit_code = await module.run(
        [
            "--instruction=hello",
            f"--logs-dir={tmp_path}",
            "--launcher=/bin/echo",
        ]
    )

    assert exit_code == 0
    capabilities = captured["client_capabilities"]
    assert capabilities.fs.read_text_file is True
    assert capabilities.fs.write_text_file is True
    assert capabilities.terminal is True
    assert capabilities.auth.terminal is False


@pytest.mark.asyncio
async def test_run_fails_when_agent_does_not_advertise_model_selection(
    tmp_path, monkeypatch
):
    module, _ = _load_acp_runner_module(monkeypatch)
    prompt_called = False

    class FakeResponse:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

        def model_dump(self, **kwargs):
            return dict(self.__dict__)

    class FakeConn:
        async def initialize(self, protocol_version, client_capabilities, **kwargs):
            return FakeResponse(agent_info=None, auth_methods=[])

        async def new_session(self, cwd, mcp_servers, **kwargs):
            return FakeResponse(
                session_id="session-1", models=None, config_options=None
            )

        async def prompt(self, session_id, prompt, **kwargs):
            nonlocal prompt_called
            prompt_called = True
            return {"stopReason": "end_turn"}

    class FakeProcessContext:
        async def __aenter__(self):
            return FakeConn(), object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        module, "spawn_agent_process", lambda *args, **kwargs: FakeProcessContext()
    )
    monkeypatch.setenv("ACP_RUNNER_REQUESTED_MODEL", "openai/gpt-5-nano")

    exit_code = await module.run(
        [
            "--instruction=hello",
            f"--logs-dir={tmp_path}",
            "--launcher=/bin/echo",
        ]
    )

    assert exit_code == 1
    assert prompt_called is False
    summary = json.loads((tmp_path / "acp-summary.json").read_text())
    assert summary["set_model_candidates"] == []
    assert summary["set_model_skipped"] == {
        "reason": "agent_did_not_advertise_model_selection"
    }
    assert summary["set_model_error"] == {
        "message": "ACP agent did not advertise a model-selection mechanism"
    }
    assert summary["error"] == {
        "type": "RuntimeError",
        "message": "ACP agent did not advertise a model-selection mechanism",
    }


def _jsonable_fake_response():
    def _dump(value):
        if isinstance(value, dict):
            return {key: _dump(val) for key, val in value.items()}
        if isinstance(value, list):
            return [_dump(item) for item in value]
        if hasattr(value, "model_dump"):
            return value.model_dump()
        return value

    class FakeResponse:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

        def model_dump(self, **kwargs):
            return _dump(dict(self.__dict__))

    return FakeResponse


@pytest.mark.asyncio
async def test_run_uses_config_option_when_only_config_options_advertised(
    tmp_path, monkeypatch
):
    module, _ = _load_acp_runner_module(monkeypatch)
    FakeResponse = _jsonable_fake_response()
    legacy_calls: list[str] = []
    config_calls: list[tuple[str, str]] = []

    model_option = FakeResponse(
        id="model",
        category="model",
        options=[FakeResponse(value="gpt-5-nano")],
    )

    class FakeConn:
        async def initialize(self, protocol_version, client_capabilities, **kwargs):
            return FakeResponse(agent_info=None, auth_methods=[])

        async def new_session(self, cwd, mcp_servers, **kwargs):
            return FakeResponse(
                session_id="session-1", models=None, config_options=[model_option]
            )

        async def set_session_model(self, session_id, model_id, **kwargs):
            legacy_calls.append(model_id)
            return FakeResponse()

        async def set_config_option(self, session_id, config_id, value, **kwargs):
            config_calls.append((config_id, value))
            return FakeResponse()

        async def prompt(self, session_id, prompt, **kwargs):
            return {"stopReason": "end_turn"}

    class FakeProcessContext:
        async def __aenter__(self):
            return FakeConn(), object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        module, "spawn_agent_process", lambda *args, **kwargs: FakeProcessContext()
    )
    monkeypatch.setenv("ACP_RUNNER_REQUESTED_MODEL", "openai/gpt-5-nano")

    exit_code = await module.run(
        [
            "--instruction=hello",
            f"--logs-dir={tmp_path}",
            "--launcher=/bin/echo",
        ]
    )

    assert exit_code == 0
    assert legacy_calls == []
    assert config_calls == [("model", "gpt-5-nano")]
    summary = json.loads((tmp_path / "acp-summary.json").read_text())
    assert summary["set_model_mechanism"] == "session_config_option"
    assert summary["resolved_session_model_id"] == "gpt-5-nano"


@pytest.mark.asyncio
async def test_run_uses_legacy_api_when_session_models_advertised(
    tmp_path, monkeypatch
):
    module, _ = _load_acp_runner_module(monkeypatch)
    FakeResponse = _jsonable_fake_response()
    legacy_calls: list[str] = []
    config_calls: list[tuple[str, str]] = []

    class FakeConn:
        async def initialize(self, protocol_version, client_capabilities, **kwargs):
            return FakeResponse(agent_info=None, auth_methods=[])

        async def new_session(self, cwd, mcp_servers, **kwargs):
            return FakeResponse(
                session_id="session-1",
                models=FakeResponse(
                    available_models=[FakeResponse(model_id="openai/gpt-5-nano")],
                    current_model_id=None,
                ),
                config_options=None,
            )

        async def set_session_model(self, session_id, model_id, **kwargs):
            legacy_calls.append(model_id)
            return FakeResponse()

        async def set_config_option(self, session_id, config_id, value, **kwargs):
            config_calls.append((config_id, value))
            return FakeResponse()

        async def prompt(self, session_id, prompt, **kwargs):
            return {"stopReason": "end_turn"}

    class FakeProcessContext:
        async def __aenter__(self):
            return FakeConn(), object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        module, "spawn_agent_process", lambda *args, **kwargs: FakeProcessContext()
    )
    monkeypatch.setenv("ACP_RUNNER_REQUESTED_MODEL", "openai/gpt-5-nano")

    exit_code = await module.run(
        [
            "--instruction=hello",
            f"--logs-dir={tmp_path}",
            "--launcher=/bin/echo",
        ]
    )

    assert exit_code == 0
    assert config_calls == []
    assert legacy_calls == ["openai/gpt-5-nano"]
    summary = json.loads((tmp_path / "acp-summary.json").read_text())
    assert summary["set_model_mechanism"] == "legacy_session_models"
    assert summary["resolved_session_model_id"] == "openai/gpt-5-nano"


@pytest.mark.asyncio
async def test_harbor_acp_client_supports_text_file_io(tmp_path, monkeypatch):
    module, _ = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")

    target_path = tmp_path / "nested" / "sample.txt"
    await client.write_text_file(
        content="alpha\nbeta\ngamma\n",
        path=str(target_path),
        session_id="session-1",
    )

    assert target_path.read_text() == "alpha\nbeta\ngamma\n"

    sliced = await client.read_text_file(
        path=str(target_path),
        session_id="session-1",
        line=2,
        limit=1,
    )
    assert sliced.content == "beta\n"


@pytest.mark.asyncio
async def test_harbor_acp_client_supports_terminal_lifecycle(
    tmp_path, monkeypatch, terminal_processes
):
    module, FakeRequestError = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")

    terminal = await client.create_terminal(
        command=sys.executable,
        args=["-c", "import sys; sys.stdout.write('abcdef')"],
        cwd=str(tmp_path),
        output_byte_limit=4,
        session_id="session-1",
    )

    wait_result = await client.wait_for_terminal_exit(
        session_id="session-1",
        terminal_id=terminal.terminal_id,
    )
    output = await client.terminal_output(
        session_id="session-1",
        terminal_id=terminal.terminal_id,
    )

    assert wait_result.exit_code == 0
    assert output.output == "cdef"
    assert output.truncated is True
    assert output.exit_status.exit_code == 0

    await client.release_terminal(
        session_id="session-1", terminal_id=terminal.terminal_id
    )

    with pytest.raises(FakeRequestError) as exc_info:
        await client.terminal_output(
            session_id="session-1",
            terminal_id=terminal.terminal_id,
        )

    assert exc_info.value.code == -32002


@pytest.fixture
async def terminal_processes(monkeypatch):
    processes = []
    original_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        await asyncio.sleep(0)
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    yield processes
    for process in processes:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()

    async def reap(process):
        if process.stdout is not None:
            with contextlib.suppress(RuntimeError):
                await process.stdout.read()
        await process.wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        for process in processes:
            group.create_task(reap(process))


async def _python_terminal(client, cwd, script, *args, **kwargs):
    terminal = await client.create_terminal(
        command=sys.executable,
        args=["-c", script, *args],
        cwd=str(cwd),
        session_id="session-1",
        **kwargs,
    )
    return terminal.terminal_id


def _runner_args(logs_dir):
    return ["--instruction=hello", f"--logs-dir={logs_dir}", "--launcher=/bin/echo"]


@pytest.mark.asyncio
async def test_release_terminal_detaches_without_killing_process(
    tmp_path, monkeypatch, terminal_processes
):
    module, FakeRequestError = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    terminal_id = await _python_terminal(
        client,
        tmp_path,
        "from pathlib import Path\n"
        "import sys, time\n"
        "print('abcdef', flush=True)\n"
        "for _ in range(3000):\n"
        "    if Path('resume').exists():\n"
        "        break\n"
        "    time.sleep(0.01)\n"
        "else:\n"
        "    raise RuntimeError('resume timed out')\n"
        "sys.stdout.buffer.write(b'x' * (2 * 1024 * 1024))\n"
        "sys.stdout.flush()\n"
        "Path('progress').touch()\n"
        "time.sleep(30)\n",
        output_byte_limit=4,
    )
    state = client._terminals[terminal_id]
    process, reader = state.process, state.reader_task
    async with asyncio.timeout(5):
        while True:
            output = await client.terminal_output("session-1", terminal_id)
            if output.truncated:
                break
            await asyncio.sleep(0.01)
    assert output.output == "def\n"

    await client.release_terminal("session-1", terminal_id)

    assert process.returncode is None
    assert terminal_id not in client._terminals
    assert reader.cancelled()
    assert state.output == ""
    assert state.truncated is False
    with pytest.raises(FakeRequestError) as exc_info:
        await client.terminal_output("session-1", terminal_id)
    assert exc_info.value.code == -32002

    (tmp_path / "resume").touch()
    async with asyncio.timeout(5):
        while not (tmp_path / "progress").exists():
            await asyncio.sleep(0.01)
    assert process.returncode is None
    assert state.output == ""
    assert state.truncated is False

    await asyncio.wait_for(client.aclose(), timeout=5)
    assert process.returncode is not None


def test_jsonable_distinguishes_cycles_from_shared_references(monkeypatch):
    module, _ = _load_acp_runner_module(monkeypatch)
    cyclic = {}
    cyclic["items"] = [cyclic]
    shared = {"value": (1, {2})}
    assert module._jsonable([cyclic, shared, shared]) == [
        {"items": ["[circular reference]"]},
        {"value": [1, [2]]},
        {"value": [1, [2]]},
    ]
    recursive_list = []
    recursive_list.append(recursive_list)
    assert module._jsonable(recursive_list) == ["[circular reference]"]


def test_jsonable_depth_bound(monkeypatch):
    module, _ = _load_acp_runner_module(monkeypatch)
    assert module.MAX_JSONABLE_DEPTH == 64
    monkeypatch.setattr(module, "MAX_JSONABLE_DEPTH", 3)
    assert module._jsonable([[[1]]]) == [[[1]]]
    assert module._jsonable([[[[1]]]]) == [[[["[max depth exceeded]"]]]]


@pytest.mark.parametrize(
    ("kind", "error_code"),
    [
        ("nul", -32602),
        ("missing", -32002),
        ("directory", -32602),
        ("fifo", -32602),
        ("oversized", -32602),
        ("invalid_utf8", -32602),
        ("open_error", -32602),
    ],
)
@pytest.mark.asyncio
async def test_read_text_file_rejects_invalid_targets(
    tmp_path, monkeypatch, kind, error_code
):
    module, FakeRequestError = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    monkeypatch.setattr(module, "MAX_READ_TEXT_FILE_BYTES", 8)
    target = tmp_path / ("file\0.txt" if kind == "nul" else "target")
    if kind == "nul":
        with pytest.raises(FakeRequestError) as exc_info:
            await client.write_text_file("content", str(target), "session-1")
        assert exc_info.value.code == -32602
    elif kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"):
            pytest.skip("FIFO and nonblocking open are not supported")
        os.mkfifo(target)

        def guard_high_level_open(original):
            def guarded(path, *args, **kwargs):
                assert path not in (target, str(target))
                return original(path, *args, **kwargs)

            return guarded

        monkeypatch.setattr(io, "open", guard_high_level_open(io.open))
        monkeypatch.setattr(builtins, "open", guard_high_level_open(builtins.open))
    elif kind == "oversized":
        target.write_bytes(b"123456789")
    elif kind == "invalid_utf8":
        target.write_bytes(b"abc\xff")
    elif kind == "open_error":
        target.write_text("content")

    original_open = os.open

    def guarded_open(path, flags, *args, **kwargs):
        if Path(path) == target:
            if kind == "fifo":
                assert flags & os.O_NONBLOCK
            if kind == "open_error":
                raise PermissionError("denied")
        return original_open(path, flags, *args, **kwargs)

    if kind in {"fifo", "open_error"}:
        monkeypatch.setattr(os, "open", guarded_open)
    with pytest.raises(FakeRequestError) as exc_info:
        await client.read_text_file(str(target), "session-1")
    assert exc_info.value.code == error_code


@pytest.mark.asyncio
async def test_read_text_file_exact_byte_limit_and_newline_slicing(
    tmp_path, monkeypatch
):
    module, _ = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    assert module.MAX_READ_TEXT_FILE_BYTES == 16 * 1024 * 1024
    payload = "é\r\nβ\rX\n".encode()
    monkeypatch.setattr(module, "MAX_READ_TEXT_FILE_BYTES", len(payload))
    target = tmp_path / "sample.txt"
    target.write_bytes(payload)
    response = await client.read_text_file(str(target), "session-1")
    assert response.content == "é\nβ\nX\n"
    response = await client.read_text_file(str(target), "session-1", line=2, limit=1)
    assert response.content == "β\n"


@pytest.mark.asyncio
async def test_create_terminal_redacts_env_but_preserves_child_values(
    tmp_path, monkeypatch, terminal_processes
):
    module, _ = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    names = [
        "api_key",
        "CLIENT_SECRET",
        "refresh_Token",
        "PASSWORD",
        "HTTP_AUTHORIZATION",
        "CREDENTIALS_FILE",
        "session_cookie",
        "PRIVATE_CERT",
        "bearer_header",
        "UNSENSITIVE_LABEL",
    ]
    expected = {name: f"test-value-{index}" for index, name in enumerate(names)}
    terminal_id = await _python_terminal(
        client,
        tmp_path,
        "import json, os, sys; print(json.dumps({k: os.environ[k] for k in sys.argv[1:]}))",
        *names,
        env=[
            module.EnvVariable(name=name, value=value)
            for name, value in expected.items()
        ],
    )
    await client.wait_for_terminal_exit("session-1", terminal_id)
    output = await client.terminal_output("session-1", terminal_id)
    assert json.loads(output.output) == expected
    events = [
        json.loads(line)
        for line in (tmp_path / "acp-events.jsonl").read_text().splitlines()
    ]
    (event,) = [entry for entry in events if entry["event_type"] == "create_terminal"]
    assert event["payload"]["env"] == [
        {"name": name, "value": value if name == "UNSENSITIVE_LABEL" else "[REDACTED]"}
        for name, value in expected.items()
    ]


@pytest.mark.parametrize(("exists", "error_code"), [(True, -32602), (False, -32002)])
@pytest.mark.asyncio
async def test_create_terminal_rejects_invalid_cwd(
    tmp_path, monkeypatch, terminal_processes, exists, error_code
):
    module, FakeRequestError = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    target = tmp_path / "not-a-directory"
    if exists:
        target.write_text("file")
    with pytest.raises(FakeRequestError) as exc_info:
        await _python_terminal(client, target, "pass")
    assert exc_info.value.code == error_code
    assert terminal_processes == []


@pytest.mark.parametrize(("limit", "expected"), [(None, "éz"), (2, "z"), (0, "")])
@pytest.mark.asyncio
async def test_create_terminal_bounds_output_bytes(
    tmp_path, monkeypatch, terminal_processes, limit, expected
):
    module, _ = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    assert module.DEFAULT_TERMINAL_OUTPUT_BYTE_LIMIT == 1024 * 1024
    monkeypatch.setattr(module, "DEFAULT_TERMINAL_OUTPUT_BYTE_LIMIT", 3)
    terminal_id = await _python_terminal(
        client,
        tmp_path,
        "import sys; sys.stdout.buffer.write(b'foo\\xc3\\xa9z')",
        output_byte_limit=limit,
    )
    await client.wait_for_terminal_exit("session-1", terminal_id)
    output = await client.terminal_output("session-1", terminal_id)
    assert output.output == expected
    assert output.truncated is True


@pytest.mark.asyncio
async def test_concurrent_terminal_creates_and_detach_respect_active_limit(
    tmp_path, monkeypatch, terminal_processes
):
    module, FakeRequestError = _load_acp_runner_module(monkeypatch)
    client = module.HarborAcpClient(logs_dir=tmp_path, permission_mode="allow")
    assert module.MAX_ACTIVE_TERMINALS == 32
    monkeypatch.setattr(module, "MAX_ACTIVE_TERMINALS", 2)

    async def create():
        return await _python_terminal(client, tmp_path, "import time; time.sleep(30)")

    async def attempt():
        try:
            return await create()
        except FakeRequestError as exc:
            return exc

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(attempt()) for _ in range(3)]
    results = [task.result() for task in tasks]
    accepted = [result for result in results if isinstance(result, str)]
    rejected = [result for result in results if isinstance(result, FakeRequestError)]
    assert len(accepted) == len(terminal_processes) == 2
    assert len(rejected) == 1 and rejected[0].code == -32602
    released, retained = accepted
    released_state = client._terminals[released]
    released_reader = released_state.reader_task
    retained_reader = client._terminals[retained].reader_task
    await client.release_terminal("session-1", released)
    assert released_state.process.returncode is None
    assert released_reader.cancelled()
    with pytest.raises(FakeRequestError) as exc_info:
        await create()
    assert exc_info.value.code == -32602
    assert len(terminal_processes) == 2

    await asyncio.wait_for(client.aclose(), timeout=5)
    assert all(process.returncode is not None for process in terminal_processes)
    assert retained_reader.done()
    with pytest.raises(FakeRequestError) as exc_info:
        await client.terminal_output("session-1", retained)
    assert exc_info.value.code == -32002
    await asyncio.wait_for(client.aclose(), timeout=5)


@pytest.mark.parametrize(
    ("value", "error_type"),
    [("{", "JSONDecodeError"), ("{}", "ValueError"), ("null", "ValueError")],
)
@pytest.mark.asyncio
async def test_run_invalid_mcp_json_writes_summary_without_launcher(
    tmp_path, monkeypatch, value, error_type
):
    module, _ = _load_acp_runner_module(monkeypatch)
    monkeypatch.setenv("ACP_RUNNER_MCP_SERVERS_JSON", value)
    launcher_calls = []
    monkeypatch.setattr(
        module,
        "spawn_agent_process",
        lambda *args, **kwargs: launcher_calls.append(args),
    )
    assert await module.run(_runner_args(tmp_path)) == 1
    assert launcher_calls == []
    summary = json.loads((tmp_path / "acp-summary.json").read_text())
    assert summary["error"]["type"] == error_type
    assert summary["error"]["message"]


@pytest.mark.asyncio
async def test_run_summary_preserves_previous_file_if_replace_fails(
    tmp_path, monkeypatch
):
    module, _ = _load_acp_runner_module(monkeypatch)
    monkeypatch.setenv("ACP_RUNNER_MCP_SERVERS_JSON", "{")
    summary_path = tmp_path / "acp-summary.json"
    summary_path.write_text('{"previous": true}')
    sources = []

    def failed_replace(source, destination):
        source = Path(source)
        sources.append(source)
        assert Path(destination) == summary_path
        assert source.parent == tmp_path and source != summary_path
        assert json.loads(source.read_text())["error"]["type"] == "JSONDecodeError"
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", failed_replace)
    with pytest.raises(OSError, match="replace failed"):
        await module.run(_runner_args(tmp_path))
    assert len(sources) == 1 and not sources[0].exists()
    assert json.loads(summary_path.read_text()) == {"previous": True}


@pytest.mark.asyncio
async def test_run_closes_unreleased_terminal_when_session_fails(
    tmp_path, monkeypatch, terminal_processes
):
    module, _ = _load_acp_runner_module(monkeypatch)
    monkeypatch.setenv("ACP_RUNNER_MCP_SERVERS_JSON", "[]")
    FakeResponse = _jsonable_fake_response()
    readers = []

    @contextlib.asynccontextmanager
    async def spawn_agent(client, *args, **kwargs):
        class FakeConn:
            async def initialize(self, **kwargs):
                return FakeResponse(agent_info=None, auth_methods=[])

            async def new_session(self, **kwargs):
                terminal_id = await _python_terminal(
                    client, tmp_path, "import time; time.sleep(30)"
                )
                readers.append(client._terminals[terminal_id].reader_task)
                raise RuntimeError("session failed")

        yield FakeConn(), object()

    monkeypatch.setattr(module, "spawn_agent_process", spawn_agent)
    assert await asyncio.wait_for(module.run(_runner_args(tmp_path)), timeout=5) == 1
    assert len(terminal_processes) == len(readers) == 1
    assert terminal_processes[0].returncode is not None
    assert readers[0].done()
    summary = json.loads((tmp_path / "acp-summary.json").read_text())
    assert summary["error"] == {"type": "RuntimeError", "message": "session failed"}
