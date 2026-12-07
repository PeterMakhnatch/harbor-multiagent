import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from uuid import NAMESPACE_URL, uuid5

import pytest

from harbor.storage.api import upload_request_id


def test_upload_request_identity_tracks_metadata_and_bytes(tmp_path):
    source = tmp_path / "archive.tar.gz"
    source.write_bytes(b"archive")
    files = [("archive.tar.gz", source)]
    first = upload_request_id("trial", "trial-id", {"a": 1, "b": 2}, files)
    assert upload_request_id("trial", "trial-id", {"b": 2, "a": 1}, files) == first
    assert upload_request_id("trial", "trial-id", {"a": 2, "b": 2}, files) != first
    source.write_bytes(b"changed")
    assert upload_request_id("trial", "trial-id", {"a": 1, "b": 2}, files) != first


@pytest.mark.parametrize("field", ["kind", "resource", "logical_path"])
@pytest.mark.parametrize(
    "value",
    ["", "   ", "\u2003", "a\x00b", "a\x01b", "a\tb", "a\nb", "a\x1fb", "a\x7fb"],
)
def test_upload_request_identity_rejects_invalid_names(tmp_path, field, value):
    names = {"kind": "trial", "resource": "id", "logical_path": "archive"}
    names[field] = value
    with pytest.raises(ValueError, match=field):
        upload_request_id(
            names["kind"],
            names["resource"],
            {},
            [(names["logical_path"], tmp_path / "missing")],
        )


def test_upload_request_identity_rejects_duplicate_names_before_io(tmp_path):
    files = [("archive", tmp_path / "missing"), ("archive", tmp_path / "another")]
    with pytest.raises(ValueError, match="duplicate logical_path"):
        upload_request_id("trial", "id", {}, files)


def test_upload_request_identity_preserves_manifest_order_and_bytes(tmp_path):
    a = tmp_path / "a"
    a.write_bytes(b"a")
    b = tmp_path / "b"
    b.write_bytes(b"b")
    files = [("b", b), ("a", a)]
    expected = uuid5(
        NAMESPACE_URL,
        '{"files":[{"path":"b","sha256":'
        '"3e23e8160039594a33894f6564e1b1348bbd7a0088d42c4acb73eeaed59c009d"},'
        '{"path":"a","sha256":'
        '"ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"}],'
        '"kind":"trial","metadata":{"a":1},"resource":" id "}',
    )
    assert upload_request_id("trial", " id ", {"a": 1}, files) == str(expected)
    assert upload_request_id("trial", " id ", {"a": 1}, files[::-1]) != str(expected)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_upload_request_identity_rejects_nonfinite_metadata(tmp_path, value):
    source = tmp_path / "archive"
    source.write_bytes(b"archive")
    with pytest.raises(ValueError, match="metadata"):
        upload_request_id("trial", "id", {"nested": [value]}, [("archive", source)])


def test_upload_request_identity_rejects_directory(tmp_path):
    with pytest.raises(ValueError, match="path .*regular file"):
        upload_request_id("trial", "id", {}, [("archive", tmp_path)])


@pytest.mark.skipif(os.name != "posix", reason="Requires a POSIX device")
def test_upload_request_identity_rejects_device():
    with pytest.raises(ValueError, match="path .*regular file"):
        upload_request_id("trial", "id", {}, [("archive", Path(os.devnull))])


def test_upload_request_identity_accepts_symlink_to_regular_file(tmp_path):
    source = tmp_path / "archive"
    source.write_bytes(b"archive")
    link = tmp_path / "link"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    expected = upload_request_id("trial", "id", {}, [("archive", source)])
    assert upload_request_id("trial", "id", {}, [("archive", link)]) == expected


@pytest.mark.skipif(os.name != "posix", reason="Requires a POSIX device")
def test_upload_request_identity_checks_opened_file(tmp_path, monkeypatch):
    source = tmp_path / "archive"
    source.write_bytes(b"archive")
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, flags: real_open(os.devnull, flags))
    with pytest.raises(ValueError, match="path .*regular file"):
        upload_request_id("trial", "id", {}, [("archive", source)])


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFOs")
def test_upload_request_identity_rejects_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    subprocess.run(
        [
            sys.executable,
            "-c",
            dedent(
                """
                import sys
                from pathlib import Path
                from harbor.storage.api import upload_request_id

                try:
                    upload_request_id("trial", "id", {}, [("fifo", Path(sys.argv[1]))])
                except ValueError as exc:
                    assert "path" in str(exc) and "regular file" in str(exc)
                else:
                    raise AssertionError("FIFO accepted")
                """
            ),
            str(fifo),
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        check=True,
        timeout=5,
    )
