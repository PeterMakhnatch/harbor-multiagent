import json
import logging
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from harbor.environments.base import BaseEnvironment
from harbor.models.task.config import TaskOS
from harbor.models.trial.artifact_manifest import ArtifactManifestEntry
from harbor.models.trial.config import ArtifactConfig
from harbor.trial.artifact_handler import ArtifactHandler, artifact_host_path

pytestmark = pytest.mark.unit
CONVENTION_SOURCE = "/logs/artifacts"


def _handler(*artifacts: str) -> ArtifactHandler:
    return ArtifactHandler(artifacts=artifacts, logger=logging.getLogger(__name__))


def _environment() -> AsyncMock:
    environment = AsyncMock(spec=BaseEnvironment)
    environment.os = TaskOS.LINUX
    environment.is_path_mounted.return_value = True
    return environment


def _entry(name: str) -> ArtifactManifestEntry:
    return ArtifactManifestEntry(
        source=f"/{name}", destination=f"artifacts/{name}", type="file", status="ok"
    )


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="requires symbolic links")
@pytest.mark.parametrize("kind", ["leaf", "ancestor", "in_root_alias"])
async def test_upload_rejects_symlinks_before_staging(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    root = tmp_path / "artifacts"
    root.mkdir()
    other = root / "real" if kind == "in_root_alias" else tmp_path / "other"
    other.mkdir()
    (other / "result.txt").write_text("sample artifact")
    source = "/export/result.txt"
    if kind == "leaf":
        (root / "export").mkdir()
        (root / "export/result.txt").symlink_to(other / "result.txt")
    else:
        (root / "export").symlink_to(other, target_is_directory=True)
        if kind == "in_root_alias":
            source = "/export"

    environment = _environment()
    with (
        caplog.at_level(logging.WARNING, logger=__name__),
        patch("harbor.trial.artifact_handler.copy_via_tar") as copy,
    ):
        await _handler(source).upload_artifacts(
            environment,
            root,
            source_artifacts_dir=CONVENTION_SOURCE,
            target_artifacts_dir=CONVENTION_SOURCE,
        )
    copy.assert_not_called()
    environment.upload_file.assert_not_awaited()
    environment.upload_dir.assert_not_awaited()
    assert any(
        record.levelno == logging.WARNING and source in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="requires symbolic links")
async def test_mounted_symlink_is_not_enumerated(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    mounted = root / "logs/artifacts"
    mounted.parent.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    (other / "result.txt").write_text("sample artifact")
    mounted.symlink_to(other, target_is_directory=True)

    environment = _environment()
    with patch.object(Path, "iterdir", side_effect=AssertionError) as enumerate_dir:
        manifest = await _handler().download_artifacts(
            environment, root, source_artifacts_dir=CONVENTION_SOURCE
        )
    enumerate_dir.assert_not_called()
    environment.service_download_dir.assert_not_awaited()
    assert manifest.entries[0].status == "skipped"


@pytest.mark.asyncio
@pytest.mark.parametrize("exists", [False, True])
async def test_empty_or_missing_mounted_directory_is_empty(
    tmp_path: Path, exists: bool
) -> None:
    mounted = tmp_path / "logs/artifacts"
    if exists:
        mounted.mkdir(parents=True)
    manifest = await _handler().download_artifacts(
        _environment(), tmp_path, source_artifacts_dir=CONVENTION_SOURCE
    )
    assert manifest.entries[0].status == "empty"
    assert mounted.exists() is exists


@pytest.mark.parametrize("kind", ["symlink", "oversized", "directory"])
def test_unsafe_prior_manifest_is_not_opened(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "artifacts"
    root.mkdir()
    path = root / "manifest.json"
    prior = json.dumps([_entry("prior").model_dump(mode="json")])
    sentinel: Path | None = None
    if kind == "symlink":
        if os.name != "posix":
            pytest.skip("requires symbolic links")
        sentinel = tmp_path / "sentinel.json"
        sentinel.write_text(prior)
        path.symlink_to(sentinel)
    elif kind == "oversized":
        path.write_text(prior + " " * (10 * 1024 * 1024))
    else:
        path.mkdir()
        sentinel = path / "sentinel.json"
        sentinel.write_text(prior)

    with (
        patch(
            "harbor.trial.artifact_handler.open",
            create=True,
            side_effect=AssertionError,
        ) as open_file,
        patch.object(Path, "open", side_effect=AssertionError) as path_open,
    ):
        manifest = _handler()._write_manifest(root, [_entry("new")])
    open_file.assert_not_called()
    path_open.assert_not_called()
    assert manifest.entries == [_entry("new")]
    if sentinel is not None:
        assert sentinel.read_text() == prior
    if kind != "directory":
        assert not path.is_symlink()
        assert json.loads(path.read_text()) == manifest.to_json_data()


def test_non_list_manifest_is_rejected_before_entry_validation(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    path.write_text('{"source":"/prior"}')
    with patch.object(ArtifactManifestEntry, "model_validate") as validate:
        manifest = _handler()._write_manifest(tmp_path, [_entry("new")])
    validate.assert_not_called()
    assert manifest.entries == [_entry("new")]
    assert json.loads(path.read_text()) == manifest.to_json_data()


@pytest.mark.parametrize(
    "contents", [b"[", b"[" * 2000 + b"]" * 2000], ids=["malformed", "deep"]
)
def test_invalid_manifest_is_discarded(tmp_path: Path, contents: bytes) -> None:
    path = tmp_path / "manifest.json"
    path.write_bytes(contents)
    manifest = _handler()._write_manifest(tmp_path, [_entry("new")])
    assert manifest.entries == [_entry("new")]
    assert json.loads(path.read_text()) == manifest.to_json_data()


@pytest.mark.parametrize("invalid_utf8", [False, True])
def test_valid_prior_manifest_merges_before_new_entries(
    tmp_path: Path, invalid_utf8: bool
) -> None:
    path = tmp_path / "manifest.json"
    data = json.dumps([_entry("prior").model_dump(mode="json")]).encode()
    if invalid_utf8:
        data = data.replace(b"prior", b"pri\xffor")
    path.write_bytes(data)
    prior = _entry("pri\ufffdor" if invalid_utf8 else "prior")

    manifest = _handler()._write_manifest(tmp_path, [_entry("new")])

    assert manifest.entries == [prior, _entry("new")]
    assert json.loads(path.read_text()) == manifest.to_json_data()


def test_failed_manifest_replace_preserves_prior_and_cleans_temp(
    tmp_path: Path,
) -> None:
    path = tmp_path / "manifest.json"
    original = json.dumps([_entry("prior").model_dump(mode="json")])
    path.write_text(original)
    with patch.object(os, "replace", side_effect=OSError("failed")) as replace:
        manifest = _handler()._write_manifest(tmp_path, [_entry("new")])
    replace.assert_called_once()
    staged, destination = map(Path, replace.call_args.args)
    assert destination == path and staged != path and not staged.exists()
    assert manifest.entries == [_entry("prior"), _entry("new")]
    assert path.read_text() == original
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.parametrize(
    ("destination", "relative"),
    [
        ("/../reports/../summary.txt", "reports/summary.txt"),
        (r"..\reports\..\summary.txt", "reports/summary.txt"),
        (r"C:\reports\summary.txt", "reports/summary.txt"),
        (r"safe/C:/nested\D:relative/file.txt", "safe/nested/file.txt"),
    ],
)
def test_explicit_destination_normalizes_unsafe_components(
    tmp_path: Path, destination: str, relative: str
) -> None:
    artifact = ArtifactConfig.model_construct(source="/report", destination=destination)
    assert artifact_host_path(tmp_path, artifact) == tmp_path / relative


@pytest.mark.parametrize(
    "destination", ["", ".", "..", "/", "//", r"..\.\C:", "C:/D:prefix"]
)
def test_explicit_destination_cannot_collapse_to_root(
    tmp_path: Path, destination: str
) -> None:
    artifact = ArtifactConfig.model_construct(source="/report", destination=destination)
    with pytest.raises(ValueError):
        artifact_host_path(tmp_path, artifact)
