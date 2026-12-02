import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pytest

import harbor.trial.sync_trajectory as streaming
from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.codex import Codex
from harbor.environments.factory import EnvironmentFactory
from harbor.environments.ssh import StreamHandle, stop_process
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import (
    Agent,
    ContentPart,
    ImageSource,
    Step,
    Trajectory,
)
from harbor.trial.sync_trajectory import (
    _copy_referenced_media,
    _mirror_session_logs,
    _referenced_media_paths,
    _write_trajectory,
    sync_trajectory,
)


def native_message(agent_type, text):
    if agent_type is Codex:
        return {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:00Z",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            },
        }
    return {
        "type": "assistant",
        "sessionId": "session",
        "timestamp": "2026-01-01T00:00:00Z",
        "message": {
            "id": text,
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
    }


@pytest.fixture
def local_access():
    received = []
    synced = asyncio.Event()

    @contextlib.asynccontextmanager
    async def process(command):
        # Execute the real mirror commands against a local session directory.
        child = await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert child.stdout is not None
        chunks = []
        original_read = child.stdout.read

        async def read(size=-1):
            assert size > 0, "The mirror must bound reads locally"
            data = await original_read(size)
            chunks.append(data)
            return data

        try:
            with patch.object(child.stdout, "read", read):
                yield child
        finally:
            await stop_process(child)
            received.append(b"".join(chunks))
            synced.set()

    return SimpleNamespace(process=process, received=received, synced=synced)


@pytest.fixture(params=[ClaudeCode, Codex])
def sync(request, tmp_path, monkeypatch, local_access):
    agent_type = request.param
    agent = agent_type(logs_dir=tmp_path / "agent", model_name="test/model")
    remote = tmp_path / "remote" / "sessions"
    session = remote / ("projects/-app" if agent_type is ClaudeCode else "2026/01/01")
    session.mkdir(parents=True)
    source = session / "session.jsonl"
    source.touch()
    closed = []
    access = local_access

    @contextlib.asynccontextmanager
    async def open_access(handle):
        assert handle == environment.stream_handle
        try:
            yield access
        finally:
            closed.append(True)

    environment = SimpleNamespace(
        stream_enabled=True,
        logger=logging.getLogger(__name__),
        stream_handle=StreamHandle(
            provider="daytona", reference={"sandbox_id": "test"}
        ),
    )
    monkeypatch.setattr(EnvironmentFactory, "connect_ssh", open_access)
    with patch.object(
        agent_type,
        "remote_session_logs_dir",
        new_callable=PropertyMock,
        return_value=PurePosixPath(remote.as_posix()),
    ):
        yield SimpleNamespace(
            environment=environment,
            directory=agent.logs_dir,
            source=source,
            remote=remote,
            agent=agent,
            access=access,
            closed=closed,
            synced=access.synced,
            received=access.received,
            logs_dir=tmp_path / "mirror",
        )


async def download(sync):
    """One poll: extend the mirror, then publish when it changed."""
    if await _mirror_session_logs(
        sync.access,
        PurePosixPath(sync.remote.as_posix()),
        sync.logs_dir / "sessions",
    ):
        _write_trajectory(sync.agent, sync.directory, sync.logs_dir)


async def test_preview_reuses_native_converter_and_holds_back_partial_lines(sync):
    source, agent = sync.source, sync.agent
    first = (json.dumps(native_message(type(agent), "First")) + "\n").encode()
    source.write_bytes(first)
    await download(sync)
    path = sync.directory / "trajectory.json"
    preview = json.loads(path.read_text(encoding="utf-8"))
    expected = agent.convert_trajectory(sync.remote.parent).to_json_dict()
    assert preview == expected

    last = (
        json.dumps(native_message(type(agent), "café 世界"), ensure_ascii=False) + "\n"
    ).encode()
    split = last.index("é".encode()) + 1
    source.write_bytes(first + last[:split])
    await download(sync)
    mirrored = sync.logs_dir / "sessions" / source.relative_to(sync.remote)
    assert mirrored.read_bytes() == first
    assert json.loads(path.read_text(encoding="utf-8")) == preview

    source.write_bytes(first + last)
    await download(sync)
    assert mirrored.read_bytes() == first + last
    assert json.loads(path.read_text(encoding="utf-8"))["steps"][-1][
        "message"
    ].endswith("café 世界")

    source.write_text(json.dumps(native_message(type(agent), "New")) + "\n")
    await download(sync)
    assert [
        s["message"] for s in json.loads(path.read_text(encoding="utf-8"))["steps"]
    ] == ["New"]


async def test_mirror_reads_only_what_the_logs_gained(sync):
    first = (json.dumps(native_message(type(sync.agent), "First")) + "\n").encode()
    second = (json.dumps(native_message(type(sync.agent), "Second")) + "\n").encode()
    sync.source.write_bytes(first)
    await download(sync)
    sync.source.write_bytes(first + second)
    sync.received.clear()
    await download(sync)
    _, appended = sync.received
    assert appended == second

    sync.received.clear()
    assert not await _mirror_session_logs(
        sync.access,
        PurePosixPath(sync.remote.as_posix()),
        sync.logs_dir / "sessions",
    )
    assert len(sync.received) == 1


@pytest.mark.parametrize(
    ("file_count", "file_bytes", "total_bytes", "accepted"),
    [
        (2, 3, 6, True),
        (1, 3, 6, False),
        (2, 2, 6, False),
        (2, 3, 5, False),
    ],
    ids=["at-limit", "file-count", "file-size", "total-size"],
)
async def test_session_mirror_limits(
    tmp_path, monkeypatch, local_access, file_count, file_bytes, total_bytes, accepted
):
    monkeypatch.setattr(streaming, "MAX_SESSION_FILES", file_count)
    monkeypatch.setattr(streaming, "MAX_SESSION_FILE_BYTES", file_bytes)
    monkeypatch.setattr(streaming, "MAX_SESSION_TOTAL_BYTES", total_bytes)
    remote = tmp_path / "remote"
    remote.mkdir()
    (remote / "one.jsonl").write_bytes(b"{}\n")
    (remote / "two.jsonl").write_bytes(b"[]\n")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / "old.jsonl").write_bytes(b"0\n")

    def snapshot():
        return {path.name: path.read_bytes() for path in mirror.iterdir()}

    if accepted:
        assert await _mirror_session_logs(local_access, PurePosixPath(remote), mirror)
        assert snapshot() == {"one.jsonl": b"{}\n", "two.jsonl": b"[]\n"}
    else:
        with pytest.raises(ValueError):
            await _mirror_session_logs(local_access, PurePosixPath(remote), mirror)
        assert snapshot() == {"old.jsonl": b"0\n"}


async def test_session_growth_after_listing_cannot_exceed_limit(
    tmp_path, monkeypatch, local_access
):
    monkeypatch.setattr(streaming, "MAX_SESSION_FILES", 1)
    monkeypatch.setattr(streaming, "MAX_SESSION_FILE_BYTES", 6)
    monkeypatch.setattr(streaming, "MAX_SESSION_TOTAL_BYTES", 6)
    remote = tmp_path / "remote"
    remote.mkdir()
    source = remote / "session.jsonl"
    source.write_bytes(b"{}\n[]\n")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    target = mirror / source.name
    target.write_bytes(b"{}\n")
    original_process = local_access.process
    first_command = True

    @contextlib.asynccontextmanager
    async def process(command):
        nonlocal first_command
        async with original_process(command) as child:
            yield child
        if first_command:
            first_command = False
            with source.open("ab") as file:
                file.write(b"0\n")

    local_access.process = process
    with pytest.raises(ValueError):
        await _mirror_session_logs(local_access, PurePosixPath(remote), mirror)
    assert target.read_bytes() == b"{}\n"
    assert list(mirror.iterdir()) == [target]


async def test_download_includes_new_transcripts_and_excludes_secrets(
    sync, monkeypatch
):
    (sync.remote / ".credentials.json").write_text('{"secret":"test"}')
    subagent = sync.source.parent / "session/subagents/agent-one.jsonl"
    subagent.parent.mkdir(parents=True)
    subagent.write_text("{}\n")
    snapshots = []

    def convert(logs_dir):
        snapshots.append({p.name for p in logs_dir.rglob("*") if p.is_file()})

    sync.source.write_text("{}\n")
    monkeypatch.setattr(sync.agent, "convert_trajectory", convert)
    await download(sync)
    subagent.unlink()
    await download(sync)
    assert snapshots == [{"session.jsonl", "agent-one.jsonl"}, {"session.jsonl"}]


def _image_tool_call_events(image_bytes: bytes) -> list[dict]:
    encoded = base64.b64encode(image_bytes).decode()
    return [
        {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:00Z",
            "payload": {
                "type": "function_call",
                "call_id": "call_1",
                "name": "view_image",
                "arguments": "{}",
            },
        },
        {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:01Z",
            "payload": {
                "type": "function_call_output",
                "call_id": "call_1",
                "output": [
                    {
                        "type": "input_image",
                        "image_url": f"data:image/png;base64,{encoded}",
                    }
                ],
            },
        },
    ]


def _session_logs(tmp_path, events: list[dict]) -> Path:
    logs_dir = tmp_path / "mirror"
    session = logs_dir / "sessions" / "2026" / "01" / "01" / "session.jsonl"
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text("\n".join(json.dumps(event) for event in events) + "\n")
    return logs_dir


def test_streamed_trajectory_carries_referenced_media(tmp_path):
    agent = Codex(logs_dir=tmp_path / "agent", model_name="test/model")
    image_bytes = b"\x89PNG\r\n\x1a\nstreamed"
    logs_dir = _session_logs(
        tmp_path,
        [
            {"type": "session_meta", "payload": {"id": "session"}},
            *_image_tool_call_events(image_bytes),
        ],
    )
    step_dir = tmp_path / "steps" / "run" / "agent"

    assert _write_trajectory(agent, step_dir, logs_dir)

    trajectory = json.loads((step_dir / "trajectory.json").read_text())
    (part,) = trajectory["steps"][0]["observation"]["results"][0]["content"]
    assert part["source"]["path"].startswith("images/")
    assert (step_dir / part["source"]["path"]).read_bytes() == image_bytes
    assert (agent.logs_dir / part["source"]["path"]).read_bytes() == image_bytes
    assert not list(step_dir.glob("images/*.tmp"))

    _write_trajectory(agent, step_dir, logs_dir)
    _write_trajectory(agent, agent.logs_dir, logs_dir)
    assert len(list((step_dir / "images").iterdir())) == 1
    assert len(list((agent.logs_dir / "images").iterdir())) == 1


def _media_trajectory(reference: str) -> Trajectory:
    return Trajectory(
        session_id="session",
        agent=Agent(name="codex", version="1"),
        steps=[
            Step(
                step_id=1,
                source="agent",
                message=[
                    ContentPart(type="text", text="shot"),
                    ContentPart(
                        type="image",
                        source=ImageSource(media_type="image/png", path=reference),
                    ),
                ],
            )
        ],
    )


def test_streamed_trajectory_copies_embedded_subagent_media(tmp_path):
    source = tmp_path / "agent"
    target = tmp_path / "preview"
    (source / "images").mkdir(parents=True)
    (source / "images" / "root.png").write_bytes(b"root")
    (source / "images" / "child.png").write_bytes(b"child")
    trajectory = _media_trajectory("images/root.png")
    child = _media_trajectory("images/child.png")
    child.trajectory_id = "child"
    trajectory.subagent_trajectories = [child]

    _copy_referenced_media(source, trajectory, target)

    assert (target / "images" / "root.png").read_bytes() == b"root"
    assert (target / "images" / "child.png").read_bytes() == b"child"


def test_referenced_media_walks_deep_trajectory_graph():
    root = _media_trajectory("images/root.png")
    current = root
    for index in range(1_100):
        child = _media_trajectory(f"images/{index}.png")
        child.trajectory_id = str(index)
        current.subagent_trajectories = [child]
        current = child

    assert _referenced_media_paths(root) == {
        "images/root.png",
        *(f"images/{index}.png" for index in range(1_100)),
    }


def test_referenced_media_walk_bounds_unique_nodes_in_a_cyclic_graph(
    tmp_path, monkeypatch
):
    root, left, right, shared = (
        _media_trajectory(f"images/{name}.png")
        for name in ("root", "left", "right", "shared")
    )
    root.subagent_trajectories = [left, right]
    left.subagent_trajectories = [shared]
    right.subagent_trajectories = [shared]
    shared.subagent_trajectories = [root]
    monkeypatch.setattr(streaming, "MAX_TRAJECTORY_NODES", 4)
    assert _referenced_media_paths(root) == {
        f"images/{name}.png" for name in ("root", "left", "right", "shared")
    }

    source = tmp_path / "agent"
    (source / "images").mkdir(parents=True)
    (source / "images/root.png").write_bytes(b"root")
    target = tmp_path / "preview"
    monkeypatch.setattr(streaming, "MAX_TRAJECTORY_NODES", 3)
    with pytest.raises(ValueError):
        _copy_referenced_media(source, root, target)
    assert not target.exists()


@pytest.mark.parametrize(
    "reference",
    [
        "images/link.png",
        "images/linkdir/secret.png",
        "images/internal-link.png",
        pytest.param(
            "images/fifo.png",
            marks=pytest.mark.skipif(
                not hasattr(os, "mkfifo"), reason="FIFO creation unavailable"
            ),
        ),
        "images/../../secret.png",
        "images/../images/real.png",
        "/secret.png",
        "",
        ".",
    ],
)
def test_streamed_media_copy_stays_inside_the_agent_dir(tmp_path, reference):
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"outside")
    agent_dir = tmp_path / "agent"
    (agent_dir / "images").mkdir(parents=True)
    (agent_dir / "images" / "real.png").write_bytes(b"real")
    (agent_dir / "images" / "link.png").symlink_to(secret)
    (agent_dir / "images" / "linkdir").symlink_to(tmp_path)
    (agent_dir / "images" / "internal-link.png").symlink_to("real.png")
    if reference == "images/fifo.png":
        os.mkfifo(agent_dir / "images" / "fifo.png")
    step_dir = tmp_path / "steps" / "run" / "agent"

    _copy_referenced_media(agent_dir, _media_trajectory(reference), step_dir)

    assert not step_dir.exists() or not any(step_dir.rglob("*"))
    assert secret.read_bytes() == b"outside"
    assert (agent_dir / "images" / "real.png").read_bytes() == b"real"


def test_streamed_media_copy_never_writes_through_a_target_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "other.png").write_bytes(b"untouched")
    agent_dir = tmp_path / "agent"
    (agent_dir / "images").mkdir(parents=True)
    (agent_dir / "images" / "real.png").write_bytes(b"real")
    step_dir = tmp_path / "steps" / "run" / "agent"
    step_dir.mkdir(parents=True)
    (step_dir / "images").symlink_to(outside)

    _copy_referenced_media(agent_dir, _media_trajectory("images/real.png"), step_dir)

    assert sorted(outside.iterdir()) == [outside / "other.png"]
    assert (outside / "other.png").read_bytes() == b"untouched"


@pytest.mark.parametrize("size", [4, 5])
def test_streamed_media_copy_respects_size_limit(tmp_path, monkeypatch, size):
    monkeypatch.setattr(streaming, "MAX_MEDIA_BYTES", 4)
    source = tmp_path / "agent"
    source.mkdir()
    content = b"x" * size
    (source / "image.png").write_bytes(content)
    target = tmp_path / "preview"

    _copy_referenced_media(source, _media_trajectory("image.png"), target)

    if size == 4:
        assert (target / "image.png").read_bytes() == content
    else:
        assert not target.exists()


def _record_replacements(monkeypatch, target):
    temporary_paths = []
    original_replace = os.replace

    def replace(source, destination):
        if Path(destination) == target:
            temporary_paths.append(Path(source))
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    return temporary_paths


@pytest.mark.parametrize("victim_exists", [True, False])
def test_streamed_media_copy_never_writes_through_a_temporary_symlink(
    tmp_path, monkeypatch, victim_exists
):
    victim = tmp_path / "outside.png"
    if victim_exists:
        victim.write_bytes(b"untouched")
    agent_dir = tmp_path / "agent"
    (agent_dir / "images").mkdir(parents=True)
    (agent_dir / "images" / "real.png").write_bytes(b"real")
    step_dir = tmp_path / "steps" / "run" / "agent"
    (step_dir / "images").mkdir(parents=True)
    temporary_path = step_dir / "images" / "real.png.tmp"
    temporary_path.symlink_to(victim)

    target = step_dir / "images" / "real.png"
    replacements = _record_replacements(monkeypatch, target)
    for _ in range(2):
        _copy_referenced_media(
            agent_dir, _media_trajectory("images/real.png"), step_dir
        )
        assert target.read_bytes() == b"real"
        target.unlink()

    assert victim.exists() == victim_exists
    if victim_exists:
        assert victim.read_bytes() == b"untouched"
    assert temporary_path.is_symlink()
    assert len(set(replacements)) == 2
    assert list(target.parent.iterdir()) == [temporary_path]


def test_trajectory_write_uses_unique_temporary_paths(tmp_path, monkeypatch):
    agent = Codex(logs_dir=tmp_path / "agent", model_name="test/model")
    step_dir = tmp_path / "preview"
    step_dir.mkdir()
    victim = tmp_path / "outside.json"
    victim.write_text("untouched")
    temporary_path = step_dir / "trajectory.tmp"
    temporary_path.symlink_to(victim)
    target = step_dir / "trajectory.json"
    replacements = _record_replacements(monkeypatch, target)

    for message in ("First", "Second"):
        logs_dir = _session_logs(tmp_path, [native_message(Codex, message)])
        assert _write_trajectory(agent, step_dir, logs_dir)
        assert json.loads(target.read_text())["steps"][-1]["message"] == message

    assert victim.read_text() == "untouched"
    assert temporary_path.is_symlink()
    assert len(set(replacements)) == 2
    assert set(step_dir.iterdir()) == {temporary_path, target}


@pytest.mark.parametrize("internal", [True, False])
def test_trajectory_write_rejects_destination_symlink(tmp_path, internal):
    agent = Codex(logs_dir=tmp_path / "agent", model_name="test/model")
    step_dir = tmp_path / "preview"
    step_dir.mkdir()
    victim = (step_dir if internal else tmp_path) / "previous.json"
    victim.write_text("untouched")
    target = step_dir / "trajectory.json"
    target.symlink_to(victim)

    assert not _write_trajectory(
        agent, step_dir, _session_logs(tmp_path, [native_message(Codex, "New")])
    )
    assert target.is_symlink()
    assert target.readlink() == victim
    assert victim.read_text() == "untouched"
    assert not list(step_dir.glob("*.tmp"))


def test_trajectory_write_cleans_up_after_failed_replace(tmp_path, monkeypatch):
    agent = Codex(logs_dir=tmp_path / "agent", model_name="test/model")
    step_dir = tmp_path / "preview"
    target = step_dir / "trajectory.json"
    assert _write_trajectory(
        agent, step_dir, _session_logs(tmp_path, [native_message(Codex, "First")])
    )
    published = target.read_bytes()
    original_replace = os.replace

    def replace(source, destination):
        if Path(destination) == target:
            raise OSError("disk full")
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    assert not _write_trajectory(
        agent, step_dir, _session_logs(tmp_path, [native_message(Codex, "Second")])
    )
    assert target.read_bytes() == published
    assert list(step_dir.iterdir()) == [target]


def test_failed_media_copy_keeps_the_last_complete_trajectory(tmp_path, monkeypatch):
    agent = Codex(logs_dir=tmp_path / "agent", model_name="test/model")
    step_dir = tmp_path / "steps" / "run" / "agent"
    meta = {"type": "session_meta", "payload": {"id": "session"}}
    first = _image_tool_call_events(b"first")
    second = [
        {**event, "payload": {**event["payload"], "call_id": "call_2"}}
        for event in _image_tool_call_events(b"second")
    ]

    def image_parts() -> list[dict]:
        steps = json.loads((step_dir / "trajectory.json").read_text())["steps"]
        return [
            part
            for step in steps
            for result in step["observation"]["results"]
            for part in result["content"]
        ]

    _write_trajectory(agent, step_dir, _session_logs(tmp_path, [meta, *first]))
    published = (step_dir / "trajectory.json").read_text()
    assert len(image_parts()) == 1

    original_replace = os.replace

    def fail(source, destination):
        if Path(destination).parent == step_dir / "images":
            raise OSError("disk full")
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", fail)
    assert not _write_trajectory(
        agent, step_dir, _session_logs(tmp_path, [meta, *first, *second])
    )

    assert (step_dir / "trajectory.json").read_text() == published
    assert not list(step_dir.glob("**/*.tmp"))

    monkeypatch.undo()
    _write_trajectory(agent, step_dir, _session_logs(tmp_path, [meta, *first, *second]))
    parts = image_parts()
    assert len(parts) == 2
    for part in parts:
        assert (step_dir / part["source"]["path"]).is_file()


@pytest.mark.parametrize(
    "listing",
    [
        b"5 ../outside.jsonl\n",
        b"5 /outside.jsonl\n",
        b"\x1f\x8b\x08\x00 not a session listing",
        b"session.jsonl\x00ustar\x00",
    ],
    ids=["relative-path", "absolute-path", "gzip-shaped", "tar-shaped"],
)
async def test_invalid_listing_keeps_existing_mirror(tmp_path, listing):
    @contextlib.asynccontextmanager
    async def process(command):
        reader = asyncio.StreamReader()
        reader.feed_data(listing)
        reader.feed_eof()

        async def wait():
            return 0

        yield SimpleNamespace(
            stdout=reader, stdin=None, wait=wait, returncode=0, kill=lambda: None
        )

    mirror = tmp_path / "mirror" / "sessions"
    mirror.mkdir(parents=True)
    existing = mirror / "previous.jsonl"
    existing.write_bytes(b"{}\n")
    with pytest.raises(ValueError):
        await _mirror_session_logs(
            SimpleNamespace(process=process), PurePosixPath("/sessions"), mirror
        )
    assert list(mirror.iterdir()) == [existing]
    assert existing.read_bytes() == b"{}\n"


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
async def test_sync_preserves_agent_error_and_finalizes(sync, error):
    sync.source.write_text(json.dumps(native_message(type(sync.agent), "Done")) + "\n")
    with pytest.raises(error):
        async with sync_trajectory(sync.environment, sync.agent, sync.directory):
            await asyncio.wait_for(sync.synced.wait(), 3)
            raise error()
    assert sync.closed == [True]
    # Post-run conversion owns the same file after the sync has stopped.
    sync.source.write_text(json.dumps(native_message(type(sync.agent), "Final")) + "\n")
    shutil.copytree(sync.remote, sync.directory / "sessions")
    sync.agent.populate_context_post_run(AgentContext())
    final = json.loads((sync.directory / "trajectory.json").read_text(encoding="utf-8"))
    assert final["steps"][-1]["message"] == "Final"


@pytest.mark.parametrize("failure", ["ssh", "disk"])
async def test_sync_failure_does_not_fail_agent(sync, monkeypatch, failure):
    @contextlib.asynccontextmanager
    async def unavailable(command):
        sync.synced.set()
        raise OSError("Unavailable")
        yield

    if failure == "ssh":
        monkeypatch.setattr(sync.access, "process", unavailable)
    else:
        sync.directory.touch()
        sync.source.write_text(
            json.dumps(native_message(type(sync.agent), "Done")) + "\n"
        )
    async with sync_trajectory(sync.environment, sync.agent, sync.directory):
        await asyncio.wait_for(sync.synced.wait(), 3)
    assert sync.closed == [True]


async def test_disabled_sync_does_no_work(sync):
    sync.environment.stream_enabled = False
    async with sync_trajectory(sync.environment, sync.agent, sync.directory):
        pass
    assert not sync.directory.exists()
