import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import typer
from rich.console import Console

from harbor.cli.add import (
    _add_async,
    _read_task_config,
    _resolve_local_task,
    _resolve_package,
    _resolve_registered_task,
)
from harbor.models.dataset.manifest import DatasetManifest
from harbor.registry.client.base import EmptyDatasetError
from harbor.registry.errors import TaskVersionNotFoundError


@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    path = tmp_path / "[bold]" / "dataset.toml"
    path.parent.mkdir()
    path.write_text('[dataset]\nname = "org/dataset"\n')
    return path


@pytest.mark.parametrize(
    "value", ["", " ", " \t ", "org/a\x00b", "org/a\nb", "org/a\x1fb", "org/a\x7fb"]
)
async def test_invalid_package_rejects_whole_list_before_resolution(
    manifest_path: Path, value: str
) -> None:
    before = manifest_path.read_bytes()
    with (
        patch.object(DatasetManifest, "from_toml_file") as load_manifest,
        patch("harbor.cli.add._resolve_package", new_callable=AsyncMock) as resolve,
        pytest.raises(typer.BadParameter) as error,
    ):
        await _add_async(["org/valid", value], manifest_path, False)

    assert (
        str(error.value) == "Package must not be blank or contain control characters."
    )
    load_manifest.assert_not_called()
    resolve.assert_not_awaited()
    assert manifest_path.read_bytes() == before


@pytest.mark.parametrize("kind", ["directory", "fifo", "outside_link"])
def test_local_task_rejects_unsafe_config_before_hashing(
    tmp_path: Path, kind: str
) -> None:
    task = tmp_path / "task"
    task.mkdir()
    config = task / "task.toml"
    if kind == "directory":
        config.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are not supported")
        os.mkfifo(config)
    else:
        outside = tmp_path / "outside.toml"
        outside.write_text('[task]\nname = "org/task"\n')
        config.symlink_to(outside)

    with (
        patch("harbor.publisher.packager.Packager.compute_content_hash") as hash_task,
        pytest.raises(ValueError, match="regular file|outside"),
    ):
        _resolve_local_task(task)
    hash_task.assert_not_called()


@pytest.mark.parametrize("mode", [stat.S_IFCHR, stat.S_IFBLK])
def test_device_configs_are_rejected_before_open(tmp_path: Path, mode: int) -> None:
    (tmp_path / "task.toml").touch()
    with (
        patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=mode)),
        patch("harbor.cli.add.os.open") as open_file,
        pytest.raises(ValueError, match="regular file"),
    ):
        _read_task_config(tmp_path)
    open_file.assert_not_called()


def test_opened_config_type_is_checked(tmp_path: Path) -> None:
    (tmp_path / "task.toml").write_text("# valid TOML")
    with (
        patch(
            "harbor.cli.add.os.fstat",
            return_value=SimpleNamespace(st_mode=stat.S_IFIFO),
        ),
        pytest.raises(ValueError, match="regular file"),
    ):
        _read_task_config(tmp_path)


@pytest.mark.parametrize("size", [4 * 1024 * 1024, 4 * 1024 * 1024 + 1])
def test_task_config_size_limit(tmp_path: Path, size: int) -> None:
    (tmp_path / "task.toml").write_bytes(b"#" + b"a" * (size - 1))
    if size > 4 * 1024 * 1024:
        with pytest.raises(ValueError, match="4 MiB"):
            _read_task_config(tmp_path)
    else:
        assert _read_task_config(tmp_path).task is None


def test_config_limit_still_applies_when_size_changes_after_stat(
    tmp_path: Path,
) -> None:
    (tmp_path / "task.toml").write_bytes(b"#" + b"a" * (4 * 1024 * 1024))
    with (
        patch(
            "harbor.cli.add.os.fstat",
            return_value=SimpleNamespace(st_mode=stat.S_IFREG, st_size=0),
        ),
        pytest.raises(ValueError, match="4 MiB"),
    ):
        _read_task_config(tmp_path)


def test_safe_local_config_symlink_is_loaded_and_hashed(tmp_path: Path) -> None:
    task = tmp_path / "task"
    task.mkdir()
    (task / "config").mkdir()
    config = task / "task.toml"
    config.write_text('[task]\nname = "org/task"\n')
    original = _resolve_local_task(task)
    config.rename(task / "config" / "actual.toml")
    config.symlink_to("config/actual.toml")
    assert _resolve_local_task(task) == original


@pytest.mark.parametrize("contents", [b"[invalid", b"\xff", b"[task]\nname = 4"])
def test_task_config_rejects_invalid_contents(tmp_path: Path, contents: bytes) -> None:
    (tmp_path / "task.toml").write_bytes(contents)
    with pytest.raises(ValueError):
        _read_task_config(tmp_path)


async def test_add_reports_literal_markup_in_manifest_path(
    manifest_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task = tmp_path / "task"
    task.mkdir()
    (task / "task.toml").write_text('[task]\nname = "org/task"\n')
    with patch("harbor.cli.add.console", Console(width=240)):
        await _add_async([str(task)], manifest_path, False)
    assert "[bold]" in capsys.readouterr().out
    assert DatasetManifest.from_toml_file(manifest_path).tasks[0].name == "org/task"


@pytest.mark.parametrize("fatal", [False, True])
async def test_add_reports_literal_markup_in_resolution_errors(
    manifest_path: Path, capsys: pytest.CaptureFixture[str], fatal: bool
) -> None:
    before = manifest_path.read_bytes()
    error = EmptyDatasetError("[bold]") if fatal else ValueError("[bold]")
    with patch("harbor.cli.add._resolve_package", new=AsyncMock(side_effect=error)):
        if fatal:
            with pytest.raises(typer.Exit) as exit_error:
                await _add_async(["[italic]"], manifest_path, False)
            assert exit_error.value.exit_code == 1
        else:
            await _add_async(["[italic]"], manifest_path, False)
    output = capsys.readouterr().out
    assert "[bold]" in output
    if not fatal:
        assert "[italic]" in output
    assert manifest_path.read_bytes() == before


@pytest.mark.parametrize("outcome", ["found", "missing", "failure"])
async def test_registered_task_lookup_closes_sdk_client(outcome: str) -> None:
    client = MagicMock()
    client.__aenter__.return_value = client
    lookup = AsyncMock(return_value=SimpleNamespace(content_hash="a" * 64))
    if outcome == "missing":
        lookup.return_value = None
    elif outcome == "failure":
        lookup.side_effect = RuntimeError("lookup failed")

    with (
        patch("harbor.api.client.create_client", return_value=client),
        patch("harbor.cli.add.task_version", lookup),
    ):
        if outcome == "found":
            ref = await _resolve_registered_task("org", "task", "latest")
            assert ref.digest == "sha256:" + "a" * 64
        else:
            expected = (
                TaskVersionNotFoundError if outcome == "missing" else RuntimeError
            )
            with pytest.raises(expected):
                await _resolve_registered_task("org", "task", "latest")

    lookup.assert_awaited_once_with(
        client, organization="org", name="task", ref="latest"
    )
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("failure", [False, True])
async def test_package_type_lookup_closes_sdk_client(failure: bool) -> None:
    client = MagicMock()
    client.__aenter__.return_value = client
    client.packages.get = AsyncMock(return_value=SimpleNamespace(type="task"))
    if failure:
        client.packages.get.side_effect = RuntimeError("lookup failed")
    digest = "sha256:" + "a" * 64

    with patch("harbor.api.client.create_client", return_value=client):
        if failure:
            with pytest.raises(RuntimeError, match="lookup failed"):
                await _resolve_package(f"org/task@{digest}", False)
        else:
            resolved = await _resolve_package(f"org/task@{digest}", False)
            assert resolved.tasks[0].digest == digest
    client.packages.get.assert_awaited_once_with(organization_name="org", name="task")
    client.__aexit__.assert_awaited_once()


async def test_digest_resolution_does_not_create_sdk_client() -> None:
    digest = "sha256:" + "a" * 64
    with patch("harbor.api.client.create_client") as factory:
        ref = await _resolve_registered_task("org", "task", digest)
    assert ref.digest == digest
    factory.assert_not_called()
