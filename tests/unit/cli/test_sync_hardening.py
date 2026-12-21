import asyncio
import hashlib
import os
import signal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
import toml
from typer.testing import CliRunner

from harbor.cli.main import app
from harbor.cli.sync import DigestChange, sync_dataset
from harbor.models.dataset.manifest import DatasetFileRef, DatasetManifest
from harbor.publisher.packager import Packager

MAX_BYTES = 4 * 1024 * 1024
OLD = "sha256:" + "0" * 64
NEW = "sha256:" + "1" * 64


class _RegistryClient:
    def __init__(self):
        self.closes = 0

    async def aclose(self):
        self.closes += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.aclose()


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    api = _RegistryClient()
    create = Mock(return_value=api)
    lookup = AsyncMock(return_value=SimpleNamespace(content_hash=NEW[7:]))
    monkeypatch.setattr("harbor.api.client.create_client", create)
    monkeypatch.setattr("harbor.cli.sync.task_version", lookup)
    return SimpleNamespace(api=api, create=create, lookup=lookup)


@pytest.fixture
def fifo_sentinel():
    if not hasattr(os, "mkfifo") or not hasattr(signal, "setitimer"):
        pytest.skip("FIFO sentinel requires POSIX signals")

    def fail_on_blocking_read(signum, frame):
        pytest.fail("Sync blocked on a FIFO instead of rejecting or skipping it")

    previous = signal.signal(signal.SIGALRM, fail_on_blocking_read)
    signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _manifest(dataset, *, files=(), tasks=()):
    dataset.mkdir(exist_ok=True)
    path = dataset / "dataset.toml"
    path.write_text(
        toml.dumps(
            {
                "dataset": {"name": "org/data"},
                "files": [{"path": name, "digest": OLD} for name in files],
                "tasks": [{"name": name, "digest": OLD} for name in tasks],
            }
        )
    )
    return path


def _config(task_dir, name):
    task_dir.mkdir()
    path = task_dir / "task.toml"
    path.write_text(f'[task]\nname = "{name}"\n')
    return path


def _invoke(path, *, upgrade=False, concurrency=50):
    args = ["sync", str(path), "--concurrency", str(concurrency)]
    if upgrade:
        args.append("--upgrade")
    return CliRunner().invoke(app, args, env={"COLUMNS": "160"})


def _assert_clean_failure(result):
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "error" in result.output.lower()
    assert "traceback" not in result.output.lower()


@pytest.mark.parametrize("upgrade", [False, True])
def test_sync_safe_files_and_literal_summary(tmp_path, upgrade, registry):
    dataset = tmp_path / "dataset"
    filename = "[red]notes.txt"
    path = _manifest(dataset, files=[filename, "link.txt"], tasks=["org/local"])
    content = b"dataset contents\n"
    (dataset / filename).write_bytes(content)
    (dataset / "link.txt").symlink_to(filename)
    config = _config(dataset / "local", "org/local")
    task = config.parent
    config.rename(task / "config-source.toml")
    config.symlink_to("config-source.toml")
    expected_file = "sha256:" + hashlib.sha256(content).hexdigest()
    expected_task = "sha256:" + Packager.compute_content_hash(task)[0]

    result = _invoke(path, upgrade=upgrade)

    assert result.exit_code == 0, result.exception
    assert "[file] [red]notes.txt" in result.output
    assert "[file] link.txt" in result.output
    assert "org/local" in result.output
    assert "Updated 3 digest(s)" in result.output
    synced = DatasetManifest.from_toml_file(path)
    assert [ref.digest for ref in synced.files] == [expected_file, expected_file]
    assert [ref.digest for ref in synced.tasks] == [expected_task]
    registry.create.assert_not_called()


def test_sync_dataset_preserves_digest_change_names(tmp_path):
    filename = "[red]notes.txt"
    path = _manifest(tmp_path, files=[filename])
    (tmp_path / filename).write_bytes(b"notes\n")

    first = sync_dataset(tmp_path)
    second = sync_dataset(tmp_path)

    assert first[0].name == second[0].name == r"\[file] [red]notes.txt"
    assert first[0].old == OLD
    assert first[0].new == second[0].new
    assert first[0].source == "local"
    assert second[0].source == "unchanged"
    assert DatasetManifest.from_toml_file(path).files[0].digest == first[0].new


@pytest.mark.parametrize("upgrade", [False, True])
def test_sync_accepts_exact_size_limit(tmp_path, upgrade, registry):
    path = _manifest(tmp_path, files=["large.txt"], tasks=["org/local"])
    config = _config(tmp_path / "local", "org/local")
    for toml_path in (path, config):
        with toml_path.open("a") as stream:
            stream.write("\n#" + "x" * (MAX_BYTES - toml_path.stat().st_size - 2))
        assert toml_path.stat().st_size == MAX_BYTES
    with (tmp_path / "large.txt").open("wb") as stream:
        stream.truncate(MAX_BYTES)

    result = _invoke(tmp_path, upgrade=upgrade)

    assert result.exit_code == 0, result.exception
    assert "Updated 2 digest(s)" in result.output
    synced = DatasetManifest.from_toml_file(path)
    assert synced.files[0].digest != OLD
    assert synced.tasks[0].digest != OLD
    registry.create.assert_not_called()


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("concurrency", [0, -1])
def test_sync_invalid_concurrency(tmp_path, upgrade, concurrency, registry):
    path = _manifest(tmp_path, files=["local.txt"], tasks=["org/remote"])
    (tmp_path / "local.txt").write_text("updated")
    before = path.read_bytes()
    # A regressed upgrade must fail before it can block in Semaphore(0).
    registry.create.side_effect = AssertionError("Unexpected registry client")

    result = _invoke(path, upgrade=upgrade, concurrency=concurrency)

    _assert_clean_failure(result)
    assert "concurrency" in result.output.lower()
    assert path.read_bytes() == before
    registry.create.assert_not_called()


@pytest.mark.parametrize("flow", ["dataset", "normal", "upgrade"])
@pytest.mark.parametrize("kind", ["directory", "fifo", "oversized"])
def test_sync_rejects_invalid_manifest(tmp_path, flow, kind, request, registry):
    path = _manifest(tmp_path, tasks=["org/remote"])
    if kind == "directory":
        path.unlink()
        path.mkdir()
    elif kind == "fifo":
        request.getfixturevalue("fifo_sentinel")
        path.unlink()
        os.mkfifo(path)
    else:
        with path.open("a") as stream:
            stream.write("\n#" + "x" * MAX_BYTES + "\n")
    before = path.read_bytes() if kind == "oversized" else path.stat()

    if flow == "dataset":
        with pytest.raises((ValueError, FileNotFoundError)):
            sync_dataset(tmp_path)
    else:
        _assert_clean_failure(_invoke(tmp_path, upgrade=flow == "upgrade"))

    if kind == "oversized":
        assert path.read_bytes() == before
    else:
        after = path.stat()
        assert (after.st_mode, after.st_ino) == (before.st_mode, before.st_ino)
    registry.create.assert_not_called()


@pytest.mark.parametrize("upgrade", [False, True])
def test_sync_rejects_manifest_symlink_escape(tmp_path, upgrade, registry):
    dataset = tmp_path / "dataset"
    path = _manifest(dataset, tasks=["org/remote"])
    external = tmp_path / "outside.toml"
    path.rename(external)
    path.symlink_to(external)
    before = external.read_bytes()

    with pytest.raises(ValueError):
        sync_dataset(dataset)
    for argument in (dataset, path):
        _assert_clean_failure(_invoke(argument, upgrade=upgrade))
        assert external.read_bytes() == before
        assert path.is_symlink()
    registry.create.assert_not_called()


@pytest.mark.parametrize("flow", ["dataset", "normal", "upgrade"])
@pytest.mark.parametrize(
    "kind",
    [
        "absolute",
        "traversal",
        "parent",
        "root",
        "symlink",
        "directory",
        "fifo",
        "oversized",
        "missing",
    ],
)
def test_sync_rejects_unsafe_file_ref(tmp_path, flow, kind, request, registry):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    sibling = tmp_path / "dataset-sibling"
    sibling.mkdir()
    outside = sibling / "outside.txt"
    outside.write_text("outside contents")
    (dataset / "safe.txt").write_text("changed")
    name = "bad.txt"
    target = dataset / name
    if kind == "absolute":
        name = str(outside)
    elif kind == "traversal":
        name = "../dataset-sibling/outside.txt"
    elif kind == "parent":
        name = ".."
    elif kind == "root":
        name = "."
    elif kind == "symlink":
        target.symlink_to(outside)
    elif kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        request.getfixturevalue("fifo_sentinel")
        os.mkfifo(target)
    elif kind == "oversized":
        with target.open("wb") as stream:
            stream.truncate(MAX_BYTES + 1)
    path = _manifest(dataset, files=["safe.txt", name], tasks=["org/remote"])
    before = path.read_bytes()

    if flow == "dataset":
        with pytest.raises((ValueError, FileNotFoundError)):
            sync_dataset(dataset)
    else:
        _assert_clean_failure(_invoke(path, upgrade=flow == "upgrade"))

    assert path.read_bytes() == before
    assert outside.read_text() == "outside contents"
    registry.create.assert_not_called()


@pytest.mark.parametrize("kind", ["absolute", "traversal"])
def test_sync_rejects_unsafe_ref_even_when_model_validation_is_bypassed(
    tmp_path, kind, monkeypatch
):
    path = _manifest(tmp_path, files=["safe.txt"])
    target = tmp_path / "safe.txt"
    target.write_text("contents")
    (tmp_path / "nested").mkdir()
    manifest = DatasetManifest.from_toml_file(path)
    name = str(target) if kind == "absolute" else "nested/../safe.txt"
    manifest.files[0] = DatasetFileRef.model_construct(path=name, digest=OLD)
    before = path.read_bytes()
    monkeypatch.setattr(
        DatasetManifest, "from_toml", classmethod(lambda cls, content: manifest)
    )

    with pytest.raises(ValueError):
        sync_dataset(tmp_path)

    assert manifest.files[0].digest == OLD
    assert path.read_bytes() == before


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize(
    "kind", ["directory", "fifo", "oversized", "symlink", "directory-symlink"]
)
def test_sync_skips_unsafe_task_config(tmp_path, upgrade, kind, request, registry):
    dataset = tmp_path / "dataset"
    path = _manifest(dataset, tasks=["org/unsafe", "org/local"])
    config = _config(dataset / "unsafe", "org/unsafe")
    good = _config(dataset / "local", "org/local").parent
    if kind == "directory":
        config.unlink()
        config.mkdir()
    elif kind == "fifo":
        request.getfixturevalue("fifo_sentinel")
        config.unlink()
        os.mkfifo(config)
    elif kind == "oversized":
        with config.open("a") as stream:
            stream.write("\n#" + "x" * MAX_BYTES + "\n")
    elif kind == "directory-symlink":
        external = tmp_path / "external-task"
        config.parent.rename(external)
        config.parent.symlink_to(external, target_is_directory=True)
    else:
        external = tmp_path / "external.toml"
        config.rename(external)
        config.symlink_to(external)

    result = _invoke(dataset, upgrade=upgrade)

    assert result.exit_code == 0, result.exception
    synced = DatasetManifest.from_toml_file(path)
    assert synced.tasks[0].digest == (NEW if upgrade else OLD)
    assert synced.tasks[1].digest == "sha256:" + Packager.compute_content_hash(good)[0]
    if upgrade:
        registry.lookup.assert_awaited_once_with(
            registry.api, organization="org", name="unsafe", ref="latest"
        )
        assert registry.api.closes == 1
    else:
        registry.create.assert_not_called()


def test_sync_upgrade_manifest_swap_cannot_write_outside_dataset(tmp_path, registry):
    dataset = tmp_path / "dataset"
    path = _manifest(dataset, tasks=["org/remote"])
    original = dataset / "original.toml"
    original_content = path.read_bytes()
    external = tmp_path / "outside.toml"
    external.write_text("external contents\n")
    before = external.read_bytes()

    async def lookup(api, *, organization, name, ref):
        path.rename(original)
        path.symlink_to(external)
        return SimpleNamespace(content_hash=NEW[7:])

    registry.lookup.side_effect = lookup

    result = _invoke(dataset, upgrade=True)

    _assert_clean_failure(result)
    assert original.read_bytes() == original_content
    assert path.is_symlink()
    assert external.read_bytes() == before
    registry.lookup.assert_awaited_once()
    assert registry.api.closes == 1


@pytest.mark.parametrize("failure", [False, True])
def test_sync_upgrade_closes_client_on_lookup_success_and_error(
    tmp_path, registry, failure
):
    path = _manifest(tmp_path, tasks=["org/a", "org/b"])
    if failure:

        async def lookup(api, *, organization, name, ref):
            if name == "a":
                raise RuntimeError("service unavailable")
            return SimpleNamespace(content_hash=NEW[7:])

        registry.lookup.side_effect = lookup

    result = _invoke(path, upgrade=True)

    assert result.exit_code == 0, result.exception
    registry.create.assert_called_once_with()
    assert registry.api.closes == 1
    registry.lookup.assert_has_awaits(
        [
            call(registry.api, organization="org", name="a", ref="latest"),
            call(registry.api, organization="org", name="b", ref="latest"),
        ],
        any_order=True,
    )
    synced = DatasetManifest.from_toml_file(path)
    assert [ref.digest for ref in synced.tasks] == [OLD if failure else NEW, NEW]
    if failure:
        assert "Warning" in result.output
        assert "service unavailable" in result.output


@pytest.mark.asyncio
async def test_registry_lookup_skips_malformed_names_and_keeps_valid_sibling(
    registry, capsys
):
    from harbor.cli.sync import _fetch_registry_digests

    result = await _fetch_registry_digests(
        ["missing-slash", "/empty-org", "empty-name/", "org/valid"], 2
    )

    assert result == {"org/valid": NEW}
    registry.lookup.assert_awaited_once_with(
        registry.api, organization="org", name="valid", ref="latest"
    )
    assert registry.api.closes == 1
    output = capsys.readouterr().out
    for name in ("missing-slash", "/empty-org", "empty-name/"):
        assert name in output
    assert "warning" in output.lower()


@pytest.mark.asyncio
async def test_registry_client_closes_when_lookup_is_cancelled(registry):
    from harbor.cli.sync import _fetch_registry_digests

    registry.lookup.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await _fetch_registry_digests(["org/valid"], 1)

    assert registry.api.closes == 1


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("name", ["missing-slash", "/empty-org", "empty-name/"])
def test_sync_invalid_manifest_task_name_fails_cleanly(
    tmp_path, upgrade, name, registry
):
    path = _manifest(tmp_path, tasks=[name, "org/valid"])
    before = path.read_bytes()

    _assert_clean_failure(_invoke(path, upgrade=upgrade))

    assert path.read_bytes() == before
    registry.create.assert_not_called()


def test_summary_treats_dynamic_cells_as_literal_text(monkeypatch, capsys):
    from harbor.cli.sync import _print_summary

    monkeypatch.setenv("COLUMNS", "160")
    changes = [
        DigestChange(
            name=r"\[file] [red]notes.txt",
            old="[blue]old",
            new="[green]new",
            source="[cyan]source",
        ),
        DigestChange(
            name="org/[magenta]task",
            old=OLD,
            new=NEW,
            source="registry",
        ),
    ]

    _print_summary(changes, Path("[yellow]dataset.toml"))

    output = capsys.readouterr().out
    for value in (
        "[file] [red]notes.txt",
        "org/[magenta]task",
        "[blue]old",
        "[green]new",
        "[cyan]source",
        "[yellow]dataset.toml",
    ):
        assert value in output
    assert changes[0].name == r"\[file] [red]notes.txt"
