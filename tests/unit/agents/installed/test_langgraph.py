import asyncio
import builtins
import io
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed import langgraph
from harbor.models.agent.context import AgentContext

pytestmark = pytest.mark.asyncio


@pytest.fixture
def agent(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / "langgraph.json").write_text('{"graphs":{"agent":"./agent.py:graph"}}')
    (project / "agent.py").write_text("graph = object()\n")
    return langgraph.LangGraph(logs_dir=logs, project_path=project)


@pytest.fixture
def environment():
    env = AsyncMock()
    env.default_user = "agent"
    env.session_id = "session-1"
    env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
    return env


def forbid_open(path, monkeypatch):
    def guard(opener):
        def checked(file, *args, **kwargs):
            if file == path or file == str(path):
                pytest.fail(f"unexpected open of {path.name}")
            return opener(file, *args, **kwargs)

        return checked

    for module in (io, builtins, os):
        monkeypatch.setattr(module, "open", guard(module.open))


@pytest.mark.parametrize("downloaded", [False, True], ids=["local", "downloaded"])
@pytest.mark.parametrize("kind", ["oversized", "directory", "fifo"])
async def test_rejects_invalid_file_before_open(
    agent, environment, monkeypatch, kind, downloaded
):
    def create(path):
        if kind == "oversized":
            raw = '{"answer_written":"é"}'.encode()
            monkeypatch.setattr(langgraph, "_MAX_SUMMARY_BYTES", len(raw) - 1)
            path.write_bytes(raw)
        elif kind == "directory":
            path.mkdir()
        else:
            if not hasattr(os, "mkfifo"):
                pytest.skip("FIFOs are not available")
            os.mkfifo(path)
        forbid_open(path, monkeypatch)

    if downloaded:
        environment.download_file.side_effect = lambda _, path: create(path)
    else:
        create(agent.logs_dir / "summary.json")
    context = AgentContext()
    await agent._apply_run_summary(environment, context)
    assert context.is_empty()


async def test_download_retains_bytes_at_size_limit_and_replaces_invalid_utf8(
    agent, environment, monkeypatch
):
    raw = b'{"answer_written":"a\xffb","usage":{"input_tokens":0}}'
    monkeypatch.setattr(langgraph, "_MAX_SUMMARY_BYTES", len(raw))
    environment.download_file.side_effect = lambda _, path: path.write_bytes(raw)
    context = AgentContext(metadata={"prior": 1}, n_input_tokens=12)
    await agent._apply_run_summary(environment, context)
    assert context.metadata == {"prior": 1, "answer_written": "a\ufffdb"}
    assert context.n_input_tokens == 0
    assert (agent.logs_dir / "summary.json").read_bytes() == raw


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"answer_written":"ok","x":' + b"[" * 100_000 + b"]" * 100_000 + b"}",
    ],
    ids=["malformed", "deeply-nested"],
)
async def test_unusable_json_preserves_context(agent, environment, raw):
    (agent.logs_dir / "summary.json").write_bytes(raw)
    context = AgentContext(metadata={"prior": 1})
    await agent._apply_run_summary(environment, context)
    assert context == AgentContext(metadata={"prior": 1})


@pytest.mark.parametrize("invalid", [True, False, -1])
@pytest.mark.parametrize(
    "field", ["input_tokens", "output_tokens", "cache_read_tokens"]
)
async def test_token_counts_are_validated_independently(
    agent, environment, field, invalid
):
    usage = {"input_tokens": 0, "output_tokens": 2, "cache_read_tokens": 3}
    (agent.logs_dir / "summary.json").write_text(
        json.dumps({"usage": {**usage, field: invalid}})
    )
    context = AgentContext(n_input_tokens=9, n_output_tokens=9, n_cache_tokens=9)
    await agent._apply_run_summary(environment, context)
    usage[field] = 9
    assert context == AgentContext(
        n_input_tokens=usage["input_tokens"],
        n_output_tokens=usage["output_tokens"],
        n_cache_tokens=usage["cache_read_tokens"],
    )


@pytest.mark.parametrize("location", ["contained", "outside", "dangling"])
async def test_local_summary_link_is_not_read_or_written(agent, environment, location):
    root = agent.logs_dir if location == "contained" else agent.logs_dir.parent
    target = root / "target"
    original = b'{"answer_written":"target"}'
    if location != "dangling":
        target.write_bytes(original)
    (agent.logs_dir / "summary.json").symlink_to(target)
    environment.download_file.side_effect = lambda _, path: path.write_bytes(
        b'{"answer_written":"download"}'
    )
    context = AgentContext()
    await agent._apply_run_summary(environment, context)
    assert context.is_empty()
    if location == "dangling":
        assert not target.exists()
    else:
        assert target.read_bytes() == original


async def test_downloaded_link_is_not_read_or_published(agent, environment, tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b'{"answer_written":"target"}')
    environment.download_file.side_effect = lambda _, path: path.symlink_to(target)
    context = AgentContext()
    await agent._apply_run_summary(environment, context)
    assert context.is_empty()
    assert not (agent.logs_dir / "summary.json").is_symlink()


async def test_cancelled_download_propagates(agent, environment):
    environment.download_file.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await agent._apply_run_summary(environment, AgentContext())


@pytest.mark.parametrize("filename", ["instruction.txt", "langgraph_runner.py"])
@pytest.mark.parametrize("contained", [True, False], ids=["contained", "outside"])
async def test_log_writes_replace_links_without_changing_targets(
    agent, environment, filename, contained
):
    target = (agent.logs_dir if contained else agent.logs_dir.parent) / "target"
    target.write_bytes(b"untouched")
    path = agent.logs_dir / filename
    path.symlink_to(target)
    if filename == "instruction.txt":
        await agent.run("instruction", environment, AgentContext())
        expected = b"instruction"
    else:
        await agent._upload_project(environment)
        expected = Path(langgraph.__file__).with_name(filename).read_bytes()
    assert target.read_bytes() == b"untouched"
    assert not path.is_symlink()
    assert path.read_bytes() == expected
    environment.upload_file.assert_any_await(path, f"/installed-agent/{filename}")
