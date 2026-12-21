"""Tests for strict tar packing and bounded, digesting extraction."""

import hashlib
import io
import logging
import sys
import tarfile
from pathlib import Path

import pytest

from harbor.environments.tar_transfer import (
    TarExtractionLimitError,
    extract_dir,
    extract_dir_with_digests,
    tar_pack_changed_files,
    tar_pack_succeeded,
)


CHANGED = "file changed as we read it"


def _archive(*entries: tuple[str, bytes] | tarfile.TarInfo) -> io.BytesIO:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for entry in entries:
            if isinstance(entry, tarfile.TarInfo):
                tar.addfile(entry)
                continue
            name, data = entry
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    buffer.seek(0)
    return buffer


def _directory(name: str) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type = tarfile.DIRTYPE
    return member


def _symlink(name: str, target: str) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type = tarfile.SYMTYPE
    member.linkname = target
    return member


def _digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def test_changed_files_are_stripped_filtered_and_ordered() -> None:
    stdout = (
        f"\n  tar: ./b.txt: {CHANGED}  \n"
        "tar: unrelated diagnostic\n"
        f"tar: ./a.txt: {CHANGED}\n"
    )
    stderr = f"  tar: ./c.txt: {CHANGED}  \n\ntar: another error\n"

    assert tar_pack_changed_files(stdout=stdout, stderr=stderr) == [
        f"tar: ./b.txt: {CHANGED}",
        f"tar: ./a.txt: {CHANGED}",
        f"tar: ./c.txt: {CHANGED}",
    ]


def test_permissive_pack_still_rejects_mixed_diagnostics() -> None:
    changed = f"tar: ./session.jsonl: {CHANGED}"

    assert tar_pack_succeeded(1, stderr=changed, strict=False)
    assert not tar_pack_succeeded(
        1, stdout="tar: permission denied", stderr=changed, strict=False
    )


def test_strict_pack_rejects_changed_files_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    log = logging.getLogger("test.strict-tar-pack")
    changed = f"tar: ./session.jsonl: {CHANGED}"

    with caplog.at_level(logging.WARNING, logger=log.name):
        assert not tar_pack_succeeded(1, stderr=changed, logger=log, strict=True)

    assert tar_pack_succeeded(0, stderr="ignored", strict=True)
    assert any(
        record.name == log.name
        and record.levelno == logging.WARNING
        and changed in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize("extract", [extract_dir, extract_dir_with_digests])
@pytest.mark.parametrize(
    "limits",
    [
        {"max_members": True},
        {"max_members": False},
        {"max_members": 0},
        {"max_members": -1},
        {"max_members": 1.5},
        {"max_total_bytes": True},
        {"max_total_bytes": False},
        {"max_total_bytes": -1},
        {"max_total_bytes": 1.5},
    ],
)
def test_extract_rejects_invalid_limits(extract, limits, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        extract(_archive(), tmp_path, **limits)


@pytest.mark.parametrize("extract", [extract_dir, extract_dir_with_digests])
def test_member_limit_raises_before_extracting_excess_member(
    extract, tmp_path: Path
) -> None:
    archive = _archive(_directory("empty"), ("first.txt", b""), ("second.txt", b""))

    with pytest.raises(TarExtractionLimitError):
        extract(archive, tmp_path, max_members=2, max_total_bytes=0)

    assert (tmp_path / "empty").is_dir()
    assert (tmp_path / "first.txt").read_bytes() == b""
    assert not (tmp_path / "second.txt").exists()


@pytest.mark.parametrize("extract", [extract_dir, extract_dir_with_digests])
def test_total_byte_limit_raises_before_writing_overflowing_file(
    extract, tmp_path: Path
) -> None:
    archive = _archive(("first.txt", b"123"), ("new/second.txt", b"4567"))

    with pytest.raises(TarExtractionLimitError):
        extract(archive, tmp_path, max_total_bytes=6)

    assert (tmp_path / "first.txt").read_bytes() == b"123"
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("extract", [extract_dir, extract_dir_with_digests])
def test_exact_limits_accept_directories_and_zero_byte_files(
    extract, tmp_path: Path
) -> None:
    archive = _archive(
        _directory("empty/"),
        ("zero.txt", b""),
        ("data.txt", b"1234"),
    )

    extract(archive, tmp_path, max_members=3, max_total_bytes=4)

    assert (tmp_path / "empty").is_dir()
    assert (tmp_path / "zero.txt").read_bytes() == b""
    assert (tmp_path / "data.txt").read_bytes() == b"1234"


def test_extract_with_digests_canonicalizes_sorts_and_retains_refusals(
    tmp_path: Path,
) -> None:
    archive = _archive(
        ("./z.txt", b"z"),
        _directory("empty/"),
        ("nested/./item.txt", b"old"),
        ("../escape.txt", b"escape"),
        _symlink("latest", "../outside"),
        ("nested/item.txt", b"new"),
        ("zero.txt", b""),
    )
    target = tmp_path / "target"
    target.mkdir()
    (target / "preexisting.txt").write_bytes(b"keep")

    refused, digests = extract_dir_with_digests(
        archive, target, max_members=5, max_total_bytes=7
    )

    assert digests == {
        "nested/item.txt": (_digest(b"new"), 3),
        "z.txt": (_digest(b"z"), 1),
        "zero.txt": (_digest(b""), 0),
    }
    assert list(digests) == ["nested/item.txt", "z.txt", "zero.txt"]
    assert (target / "nested/item.txt").read_bytes() == b"new"
    assert (target / "empty").is_dir()
    assert not (tmp_path / "escape.txt").exists()
    assert not (target / "latest").is_symlink()
    assert len(refused) == 2
    assert any("../escape.txt" in reason for reason in refused)
    assert any("latest" in reason for reason in refused)


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX symlinks")
def test_extract_with_digests_canonicalizes_in_tree_symlink_paths(
    tmp_path: Path,
) -> None:
    archive = _archive(
        _directory("actual/"),
        _symlink("alias", "actual"),
        ("alias/file.txt", b"data"),
        _symlink("file-link", "actual/file.txt"),
        ("file-link", b"replacement"),
        ("old-name", b"old"),
        _symlink("old-name", "actual/file.txt"),
    )

    refused, digests = extract_dir_with_digests(archive, tmp_path)

    assert refused == []
    assert digests == {"actual/file.txt": (_digest(b"replacement"), 11)}
