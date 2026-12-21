import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from daytona import Resources
from daytona._async.snapshot import SnapshotState
from daytona.common.errors import (
    DaytonaAuthenticationError,
    DaytonaError,
    DaytonaNotFoundError,
)

from harbor.environments.base import SandboxBuildFailedError
from harbor.environments.daytona.snapshots import DaytonaSnapshotService
from harbor.utils.logger import logger


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DaytonaSnapshotService:
    monkeypatch.delenv("DAYTONA_TARGET", raising=False)
    (tmp_path / "Dockerfile").write_text("FROM ubuntu:24.04\n")
    return DaytonaSnapshotService(
        logger=logger.getChild("test"),
        env_hash="0123456789ab",
        dockerfile_path=tmp_path / "Dockerfile",
    )


def client(get: AsyncMock) -> SimpleNamespace:
    return SimpleNamespace(
        snapshot=SimpleNamespace(get=get, create=AsyncMock(), delete=AsyncMock())
    )


@pytest.mark.parametrize("name", ["", "has space", "line\nbreak", "x" * 129])
async def test_invalid_template_name_is_rejected_before_lookup(service, name):
    daytona = client(AsyncMock())
    with pytest.raises(ValueError, match="snapshot name"):
        await service.resolve_template(daytona, name, assume_global_on_missing=True)
    daytona.snapshot.get.assert_not_awaited()


async def test_lookup_error_is_not_snapshot_absence(service):
    get = AsyncMock(side_effect=DaytonaAuthenticationError("private detail"))
    daytona = client(get)
    with pytest.raises(DaytonaError) as raised:
        await service.resolve_template(
            daytona, "valid-name", assume_global_on_missing=True
        )
    assert "private detail" not in str(raised.value)
    with pytest.raises(DaytonaError):
        await service.ensure_auto(daytona, Resources())
    daytona.snapshot.create.assert_not_awaited()


async def test_sdk_context_contains_only_selected_files(service, tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM ubuntu:24.04\nCOPY app.txt /app.txt\n")
    (tmp_path / "app.txt").write_text("application data")
    (tmp_path / ".env").write_text("DUMMY=not-for-build")
    image = service._validated_image()
    assert [ctx.archive_path for ctx in image._context_list] == ["app.txt"]


@pytest.mark.parametrize(
    "kind", ["sensitive", "symlink", "hardlink", "ignore", "secret_arg"]
)
async def test_unsafe_selected_context_prevents_snapshot_create(
    service, tmp_path, kind
):
    (tmp_path / "Dockerfile").write_text("FROM ubuntu:24.04\nCOPY app /app\n")
    app = tmp_path / "app"
    app.mkdir()
    (app / "data.txt").write_text("application data")
    if kind == "sensitive":
        (app / ".env").write_text("DUMMY=not-for-build")
    elif kind == "symlink":
        (app / "link.txt").symlink_to(app / "data.txt")
    elif kind == "hardlink":
        os.link(app / "data.txt", app / "alias")
    elif kind == "secret_arg":
        (tmp_path / "Dockerfile").write_text(
            "FROM ubuntu:24.04\nARG API_KEY=private-detail\n"
        )
    else:
        (tmp_path / ".dockerignore").write_text("app/data.txt\n")
    daytona = client(AsyncMock(side_effect=DaytonaNotFoundError("missing")))
    with pytest.raises(ValueError) as raised:
        await service.ensure_auto(daytona, Resources())
    assert "private-detail" not in str(raised.value)
    daytona.snapshot.create.assert_not_awaited()


async def test_build_failed_reason_does_not_expose_provider_details(
    service, monkeypatch
):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    get = AsyncMock(
        side_effect=[
            SimpleNamespace(state=SnapshotState.BUILDING),
            SimpleNamespace(
                state=SnapshotState.BUILD_FAILED,
                error_reason="exit code: 2; private detail",
            ),
        ]
    )
    daytona = client(get)
    with pytest.raises(SandboxBuildFailedError, match="exit code: 2") as raised:
        await service.resolve_template(
            daytona, "valid-name", assume_global_on_missing=False
        )
    assert "private detail" not in str(raised.value)
    daytona.snapshot.delete.assert_not_awaited()


async def test_waiter_cancellation_does_not_unlock_snapshot(service, monkeypatch):
    entered = asyncio.Event()
    finish = asyncio.Event()
    daytona = client(AsyncMock(side_effect=DaytonaNotFoundError("missing")))
    state = SnapshotState.ERROR

    async def get(name):
        if state == SnapshotState.ERROR:
            return SimpleNamespace(state=state, error_reason=None)
        if state == SnapshotState.ACTIVE:
            return SimpleNamespace(state=state)
        raise DaytonaNotFoundError("missing")

    async def delete(snapshot):
        nonlocal state
        entered.set()
        await finish.wait()
        state = None

    async def create(*args, **kwargs):
        nonlocal state
        state = SnapshotState.ACTIVE

    daytona.snapshot.get.side_effect = get
    daytona.snapshot.delete.side_effect = delete
    daytona.snapshot.create.side_effect = create
    yield_to_loop = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    holder = asyncio.create_task(service.ensure_auto(daytona, Resources()))
    await asyncio.wait_for(entered.wait(), timeout=2)
    waiter = asyncio.create_task(service.ensure_auto(daytona, Resources()))
    await yield_to_loop(0)
    assert daytona.snapshot.delete.await_count == 1
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    follower = asyncio.create_task(service.ensure_auto(daytona, Resources()))
    await yield_to_loop(0)
    assert daytona.snapshot.delete.await_count == 1
    finish.set()
    assert await holder == await follower
    daytona.snapshot.delete.assert_awaited_once()
    daytona.snapshot.create.assert_awaited_once()
