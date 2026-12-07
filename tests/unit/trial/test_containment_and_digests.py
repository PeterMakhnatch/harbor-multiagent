import asyncio
import hashlib
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from harbor.environments.base import ServiceOperationsUnsupportedError
from harbor.models.task.config import TaskOS
from harbor.models.trial.artifact_manifest import (
    ArtifactManifestEntry,
    compute_artifact_digest,
)
from tests.unit.environments.test_base_reset_dirs import _make_environment
from tests.unit.trial.test_seats import (
    EVENTS,
    _config,
    _participant,
    _seats_trial,
    _task_dir,
    index,
)


async def _trial(tmp_path, **kwargs):
    return await _seats_trial(
        _config(
            _task_dir(tmp_path),
            *(_participant(name) for name in ("maya", "raj", "lee")),
            **kwargs,
        )
    )


async def test_seat_stops_follow_artifact_collection_and_precede_log_upload(tmp_path):
    trial = await _trial(
        tmp_path, artifacts=[{"source": "/submission", "service": "maya"}]
    )

    result = await trial.run()

    assert result.exception_info is None
    download = next(
        e for e in EVENTS if e[:3] == ("compose", "cp", "maya:/submission/.")
    )
    upload = next(e for e in EVENTS if e[-1] == "main:/logs/seats")
    stops = [e for e in EVENTS if e[:2] == ("compose", "stop")]
    assert sorted(e[2] for e in stops) == ["lee", "maya", "raj"]
    for stop in stops:
        assert index(*download) < index(*stop) < index(*upload) < index("verify")


@pytest.mark.parametrize(
    "error,level",
    [(RuntimeError, "WARNING"), (ServiceOperationsUnsupportedError, "DEBUG")],
)
async def test_timed_out_and_failed_seat_stops_do_not_prevent_grading(
    tmp_path, monkeypatch, caplog, error, level
):
    trial = await _trial(tmp_path)
    stopped = []
    cancelled = asyncio.Event()

    async def stop(service):
        if service == "maya":
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        if service == "raj":
            raise error("stop unavailable")
        stopped.append((service, cancelled.is_set()))

    monkeypatch.setattr("harbor.trial.seats._SEAT_STOP_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(trial.agent_environment, "stop_service", stop)
    with caplog.at_level("DEBUG", logger=trial.logger.name):
        result = await asyncio.wait_for(trial.run(), timeout=5)

    assert cancelled.is_set()
    assert stopped == [("lee", False)]
    assert any(
        record.levelname == level and "stop unavailable" in record.getMessage()
        for record in caplog.records
    )
    assert result.exception_info is None
    assert result.verifier_result.rewards == {"maya": 1}


@pytest.mark.parametrize(
    "stream,delete,already_stopped,should_stop",
    [
        (True, False, False, False),
        (True, True, False, True),
        (False, False, False, True),
        (False, True, True, False),
    ],
)
async def test_stop_preserves_retained_stream_and_skips_stopped_environment(
    tmp_path, stream, delete, already_stopped, should_stop
):
    trial = await _trial(tmp_path, environment={"delete": delete})
    trial._is_agent_environment_stopped = already_stopped
    stop = AsyncMock()
    trial.agent_environment = SimpleNamespace(stream_enabled=stream, stop_service=stop)

    await trial._stop_seat_containers()

    assert sorted(call.args[0] for call in stop.await_args_list) == (
        ["lee", "maya", "raj"] if should_stop else []
    )


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory permissions")
@pytest.mark.parametrize("operation", ["reset", "ensure", "empty"])
@pytest.mark.parametrize("sticky", [True, False])
async def test_log_directory_modes(tmp_path, operation, sticky):
    env = _make_environment(tmp_path, TaskOS.LINUX)
    modes = [0o755, 0o775, 0o777, 0o1777]
    targets = []
    for mode in modes:
        parent = tmp_path / f"shared '{mode:o}'"
        parent.mkdir()
        parent.chmod(mode)
        targets.append(parent / "logs")

    options = {} if sticky else {"sticky": False}
    if operation == "reset":
        await env.reset_dirs(
            remove_dirs=[], create_dirs=targets, chmod_dirs=targets, **options
        )
    elif operation == "ensure":
        await env.ensure_dirs(targets, **options)
    else:
        await env.empty_dirs(targets, **options)
    subprocess.run(["sh", "-ec", env.exec_calls[0]["command"]], check=True)

    for target, mode in zip(targets, modes, strict=True):
        expected_parent = mode | stat.S_ISVTX if sticky and mode & 0o022 else mode
        assert stat.S_IMODE(target.parent.stat().st_mode) == expected_parent
        assert stat.S_IMODE(target.stat().st_mode) == (0o1777 if sticky else 0o777)


def test_digest_streams_file_and_handles_missing_path(tmp_path):
    data = bytes(range(256)) * 513
    path = tmp_path / "evidence.bin"
    path.write_bytes(data)
    assert compute_artifact_digest(path) == (
        hashlib.sha256(data).hexdigest(),
        len(data),
    )
    assert compute_artifact_digest(tmp_path / "missing") == (None, None)


def test_legacy_manifest_entry_requires_no_digest_fields():
    entry = ArtifactManifestEntry.model_validate(
        {"source": "/x", "destination": "artifacts/x", "type": "file", "status": "ok"}
    )
    assert (entry.sha256, entry.size_bytes) == (None, None)


@pytest.mark.skipif(os.name != "posix", reason="requires symlinks and a FIFO")
def test_tree_digest_uses_sorted_file_records_and_link_targets(tmp_path: Path):
    tree = tmp_path / "tree"
    nested = tree / "nested"
    nested.mkdir(parents=True)
    earlier = tree / "earlier"
    earlier.mkdir()
    (earlier / "dangling").symlink_to("missing")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private").write_bytes(b"not an artifact")
    link = nested / "link"
    link.symlink_to("../../outside", target_is_directory=True)
    (tree / "z").write_bytes(b"last")
    (tree / "a").write_bytes(b"first")
    os.mkfifo(tree / "pipe")

    digest = hashlib.sha256()
    for name, data in [("a", b"first"), ("z", b"last")]:
        digest.update(
            f"F\0{name}\0{len(data)}\0{hashlib.sha256(data).hexdigest()}\n".encode()
        )
    digest.update(b"L\0earlier/dangling\0missing\nL\0nested/link\0../../outside\n")
    assert compute_artifact_digest(link) == (None, None)
    assert compute_artifact_digest(tree) == (digest.hexdigest(), 9)
    assert compute_artifact_digest(tree / "pipe") == (None, None)


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory permissions")
def test_unreadable_subtree_has_no_partial_digest(tmp_path):
    subtree = tmp_path / "private"
    subtree.mkdir()
    (subtree / "data").write_bytes(b"private")
    subtree.chmod(0)
    try:
        if os.access(subtree, os.R_OK):
            pytest.skip("test user can read directories without the read permission")
        assert compute_artifact_digest(tmp_path) == (None, None)
    finally:
        subtree.chmod(0o700)
