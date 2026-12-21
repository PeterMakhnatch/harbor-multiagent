import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Barrier

import pytest

from harbor.server import downloads, storage
from harbor.server.models import APIError, DownloadMetadata
from harbor.server.storage import LocalStorage, Storage


def test_overlapping_copies_use_separate_temporary_paths(tmp_path, monkeypatch):
    first = tmp_path / "first"
    second = tmp_path / "second"
    destination = tmp_path / "output"
    first.write_bytes(b"first contents")
    second.write_bytes(b"second contents")
    destination.write_bytes(b"previous contents")

    ready = Barrier(2, timeout=5)
    copied = Barrier(2, timeout=5)
    temporary_paths = []
    copyfile = storage.shutil.copyfile

    def overlapping_copy(source, target):
        temporary_paths.append(Path(target))
        ready.wait()
        result = copyfile(source, target)
        assert destination.read_bytes() == b"previous contents"
        copied.wait()
        return result

    monkeypatch.setattr(storage.shutil, "copyfile", overlapping_copy)
    with ThreadPoolExecutor(max_workers=2) as executor:
        one = executor.submit(storage._copy, first, destination)
        two = executor.submit(storage._copy, second, destination)
        one.result(timeout=10)
        two.result(timeout=10)

    assert len(set(temporary_paths)) == 2
    assert all(path.parent == tmp_path for path in temporary_paths)
    assert destination.read_bytes() in {first.read_bytes(), second.read_bytes()}
    assert set(tmp_path.iterdir()) == {first, second, destination}


@pytest.mark.parametrize("phase", ["copy", "replace"])
@pytest.mark.parametrize("existing", [False, True])
def test_failed_copy_preserves_destination_and_cleans_temp(
    tmp_path, monkeypatch, phase, existing
):
    source = tmp_path / "source"
    source.write_text("new contents")
    destination = tmp_path / "output"
    if existing:
        destination.write_text("previous contents")

    def fail_copy(source, target):
        Path(target).write_text("partial contents")
        raise OSError("copy failed")

    def fail_replace(source, target):
        assert Path(source).read_text() == "new contents"
        assert Path(target) == destination
        raise OSError("replace failed")

    if phase == "copy":
        monkeypatch.setattr(storage.shutil, "copyfile", fail_copy)
    else:
        monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError, match=f"{phase} failed"):
        storage._copy(source, destination)

    expected = {source}
    if existing:
        expected.add(destination)
        assert destination.read_text() == "previous contents"
    assert set(tmp_path.iterdir()) == expected
    assert source.read_text() == "new contents"


def make_special_file(path, kind, target):
    if kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are unavailable on this platform")
        os.mkfifo(path)
    else:
        path.symlink_to(target)


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_artifact_paths_skip_special_files(tmp_path, kind):
    source = tmp_path / "source"
    source.mkdir()
    regular = source / "regular"
    regular.write_text("contents")
    empty = source / "empty"
    empty.mkdir()
    (source / "incomplete.tmp").write_text("unfinished")
    special = source / "special"
    make_special_file(special, kind, regular)
    (source / "dir-link").symlink_to(empty, target_is_directory=True)

    assert set(storage.artifact_paths(source)) == {regular, empty}

    destination = tmp_path / "destination"
    storage._copy(source, destination)
    assert set(destination.iterdir()) == {
        destination / "regular",
        destination / "empty",
    }
    assert (destination / "regular").read_text() == "contents"
    assert (destination / "empty").is_dir()


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory-link"])
async def test_copy_and_local_download_reject_special_sources(
    tmp_path, monkeypatch, kind
):
    root = tmp_path / "storage"
    root.mkdir()
    regular = root / "regular"
    regular.write_text("contents")
    special = root / "special"
    if kind == "directory-link":
        directory = root / "directory"
        directory.mkdir()
        special.symlink_to(directory, target_is_directory=True)
    else:
        make_special_file(special, kind, regular)
    destination = tmp_path / "destination"
    destination.write_text("previous contents")

    def no_copy(*args, **kwargs):
        pytest.fail("A special source must not reach copyfile")

    monkeypatch.setattr(storage.shutil, "copyfile", no_copy)
    with pytest.raises(ValueError):
        storage._copy(special, destination)
    with pytest.raises(ValueError):
        await LocalStorage(root).download(special.as_uri(), destination)

    assert destination.read_text() == "previous contents"
    assert regular.read_text() == "contents"
    assert set(tmp_path.iterdir()) == {root, destination}


async def test_local_storage_rejects_invalid_keys_and_link_components(tmp_path):
    root = tmp_path / "storage"
    root.mkdir()
    directory = root / "directory"
    directory.mkdir()
    stored = directory / "stored"
    stored.write_text("stored contents")
    (root / "file-link").symlink_to(stored)
    (root / "dir-link").symlink_to(directory, target_is_directory=True)
    source = tmp_path / "source"
    source.write_text("new contents")
    destination = tmp_path / "downloaded"
    backend = LocalStorage(root)

    for key in ("file-link", "dir-link/stored", "nul\x00name"):
        with pytest.raises(ValueError):
            await backend.upload(source, key)
        with pytest.raises(ValueError):
            await backend.download((root / key).as_uri(), destination)

    assert stored.read_text() == "stored contents"
    assert not destination.exists()
    assert set(root.iterdir()) == {directory, root / "file-link", root / "dir-link"}
    assert set(directory.iterdir()) == {stored}


class HeadBackend(Storage):
    def __init__(self, metadata):
        self.metadata = metadata

    async def stat(self, uri):
        return self.metadata

    async def download(self, uri, destination):
        pytest.fail("HEAD must not transfer the artifact")


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_directory_uri_with_query_is_rejected(method):
    class NoAccess(Storage):
        def local_path(self, uri):
            pytest.fail("Directory URI must be rejected before accessing storage")

    with pytest.raises(APIError) as error:
        await downloads.response(
            NoAccess(), "memory://bucket/dir/?sig=1", method=method
        )
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    ("uri", "name", "expected"),
    [
        ("memory://bucket/object", r"C:\reports\result.txt", "result.txt"),
        ("memory://bucket/C%3A%5Creports%5Cresult.txt", None, "result.txt"),
        ("memory://bucket/object", "result\x00\r\n\t\x7f.txt", "result.txt"),
        ("memory://bucket/object", ".", "artifact"),
        ("memory://bucket/object", "..", "artifact"),
        ("memory://bucket/object", "\x00\x1f\x7f", "artifact"),
        ("memory://bucket", None, "artifact"),
        ("memory://bucket", "", "artifact"),
    ],
)
def test_filename_for_normalizes_basename(uri, name, expected):
    assert downloads.filename_for(uri, name) == expected


@pytest.mark.parametrize("size", [-1, True, False, "12", 1.5])
async def test_head_rejects_invalid_backend_sizes(size):
    backend = HeadBackend(DownloadMetadata.model_construct(size=size))
    with pytest.raises(APIError) as error:
        await downloads.response(backend, "memory://bucket/file", method="HEAD")
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "media_type", ["text/plain\r", "text/plain\n", "text/\x00plain"]
)
async def test_head_rejects_unsafe_backend_media_type(media_type):
    backend = HeadBackend(DownloadMetadata(size=1, media_type=media_type))
    with pytest.raises(APIError) as error:
        await downloads.response(backend, "memory://bucket/file", method="HEAD")
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    ("size", "filename", "disposition"),
    [
        (0, "report.txt", 'attachment; filename="report.txt"'),
        (12, "résumé 1.txt", "attachment; filename*=utf-8''r%C3%A9sum%C3%A9%201.txt"),
    ],
)
async def test_head_valid_metadata_header_shape(size, filename, disposition):
    backend = HeadBackend(
        DownloadMetadata(
            size=size, filename=filename, media_type="application/octet-stream"
        )
    )
    response = await downloads.response(backend, "memory://bucket/file", method="HEAD")
    assert response.status_code == 200
    assert response.body == b""
    assert response.headers["content-length"] == str(size)
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"] == disposition
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
async def test_local_response_rejects_special_files(tmp_path, kind):
    target = tmp_path / "regular"
    target.write_text("contents")
    special = tmp_path / "special"
    make_special_file(special, kind, target)

    class LocalBackend(Storage):
        def local_path(self, uri):
            return special

        async def download(self, uri, destination):
            pytest.fail("Invalid local paths must not fall back to remote downloads")

    with pytest.raises(APIError) as error:
        await downloads.response(LocalBackend(), "memory://bucket/file")
    assert error.value.status_code == 400
    assert target.read_text() == "contents"


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
async def test_remote_response_rejects_special_files_and_cleans_up(
    tmp_path, monkeypatch, kind
):
    target = tmp_path / "regular"
    target.write_text("contents")
    destinations = []
    monkeypatch.setattr(
        downloads,
        "TemporaryDirectory",
        partial(tempfile.TemporaryDirectory, dir=tmp_path),
    )

    class Backend(Storage):
        async def download(self, uri, destination):
            destinations.append(destination)
            make_special_file(destination, kind, target)

    with pytest.raises(APIError) as error:
        await downloads.response(Backend(), "memory://bucket/file")
    assert error.value.status_code == 404
    assert len(destinations) == 1
    assert not destinations[0].parent.exists()
    assert set(tmp_path.iterdir()) == {target}
    assert target.read_text() == "contents"
