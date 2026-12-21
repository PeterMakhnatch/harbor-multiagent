"""Unit tests for shared tar-based directory transfer helpers."""

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from harbor.environments import tar_transfer
from harbor.environments.tar_transfer import (
    copy_via_tar,
    extract_dir,
    extract_dir_from_bytes,
    extract_dir_from_file,
    pack_dir_to_bytes,
    pack_dir_to_file,
    remote_pack_command,
    remote_unpack_command,
    tar_pack_succeeded,
)


_requires_posix_fs = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Verifies POSIX fidelity (symlinks, exec bits) not representable on NTFS",
)


def _make_source_tree(root: Path) -> Path:
    src = root / "source"
    (src / "nested").mkdir(parents=True)
    (src / "empty-dir").mkdir()
    (src / "nested" / "data.txt").write_text("nested-data")
    (src / ".hidden").write_text("hidden")
    (src / "empty.txt").touch()
    script = src / "solve.sh"
    script.write_text("#!/bin/sh\necho ok\n")
    script.chmod(0o755)
    (src / "link.txt").symlink_to("nested/data.txt")
    return src


def _assert_fidelity(extracted: Path) -> None:
    assert (extracted / "nested" / "data.txt").read_text() == "nested-data"
    assert (extracted / ".hidden").read_text() == "hidden"
    assert (extracted / "empty.txt").exists()
    assert (extracted / "empty.txt").stat().st_size == 0
    assert (extracted / "solve.sh").stat().st_mode & 0o100
    assert (extracted / "link.txt").is_symlink()
    assert (extracted / "link.txt").read_text() == "nested-data"
    assert (extracted / "empty-dir").is_dir()


class TestRoundTrip:
    @_requires_posix_fs
    def test_file_round_trip_preserves_fidelity(self, temp_dir):
        src = _make_source_tree(temp_dir)
        archive = temp_dir / "archive.tar.gz"
        pack_dir_to_file(src, archive)

        extracted = temp_dir / "extracted"
        extract_dir_from_file(archive, extracted)
        _assert_fidelity(extracted)

    @_requires_posix_fs
    def test_bytes_round_trip_preserves_fidelity(self, temp_dir):
        src = _make_source_tree(temp_dir)
        buffer = pack_dir_to_bytes(src)

        extracted = temp_dir / "extracted"
        extract_dir_from_bytes(buffer.getvalue(), extracted)
        _assert_fidelity(extracted)

    def test_empty_dir_round_trip(self, temp_dir):
        src = temp_dir / "empty-source"
        src.mkdir()
        buffer = pack_dir_to_bytes(src)

        extracted = temp_dir / "extracted"
        extract_dir_from_bytes(buffer.getvalue(), extracted)
        assert extracted.is_dir()
        assert list(extracted.iterdir()) == []

    def test_pack_missing_dir_raises(self, temp_dir):
        with pytest.raises(FileNotFoundError):
            pack_dir_to_bytes(temp_dir / "missing")

    def test_extract_truncated_archive_raises(self, temp_dir):
        src = temp_dir / "source"
        src.mkdir()
        (src / "data.txt").write_text("data " * 4096)
        archive = temp_dir / "archive.tar.gz"
        pack_dir_to_file(src, archive)
        truncated = archive.read_bytes()[: archive.stat().st_size // 2]

        with pytest.raises(Exception):
            extract_dir_from_bytes(truncated, temp_dir / "extracted")

    def test_extract_skips_unsafe_members_and_keeps_the_rest(self, temp_dir):
        """Unsafe members (path traversal, absolute-path symlinks like
        claude-code's ``debug/latest``) are skipped without being written —
        and without aborting the rest of the archive."""
        import tarfile

        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            escape = tarfile.TarInfo(name="../escape.txt")
            escape_data = b"escape"
            escape.size = len(escape_data)
            tar.addfile(escape, io.BytesIO(escape_data))

            abs_link = tarfile.TarInfo(name="latest")
            abs_link.type = tarfile.SYMTYPE
            abs_link.linkname = "/logs/agent/sessions/debug/x.txt"
            tar.addfile(abs_link)

            safe = tarfile.TarInfo(name="safe.txt")
            safe_data = b"safe"
            safe.size = len(safe_data)
            tar.addfile(safe, io.BytesIO(safe_data))

        target = temp_dir / "extracted"
        extract_dir_from_bytes(buffer.getvalue(), target)

        assert not (temp_dir / "escape.txt").exists()
        assert not (target / "escape.txt").exists()
        assert not (target / "latest").is_symlink()
        assert (target / "safe.txt").read_text() == "safe"


class TestTransferValidation:
    @pytest.mark.parametrize("return_code", [True, False])
    def test_boolean_tar_status_is_not_an_exit_code(self, return_code):
        assert not tar_pack_succeeded(
            return_code, stderr="tar: .: file changed as we read it"
        )

    @pytest.mark.parametrize(
        ("source_name", "error"),
        [
            ("missing", FileNotFoundError),
            ("not-a-directory", NotADirectoryError),
            ("bad\0path", ValueError),
        ],
    )
    def test_invalid_source_preserves_archive(self, temp_dir, source_name, error):
        (temp_dir / "not-a-directory").touch()
        archive = temp_dir / "existing.tar"
        archive.write_bytes(b"existing data")
        with pytest.raises(error):
            pack_dir_to_file(temp_dir / source_name, archive)
        assert archive.read_bytes() == b"existing data"

    @_requires_posix_fs
    @pytest.mark.parametrize("dangling", [False, True])
    def test_symlink_source_is_refused(self, temp_dir, dangling):
        source = temp_dir / "source"
        if not dangling:
            source.mkdir()
        link = temp_dir / "link"
        link.symlink_to(source, target_is_directory=True)
        archive = temp_dir / "existing.tar"
        archive.write_bytes(b"existing data")
        with pytest.raises(ValueError, match="symlink"):
            pack_dir_to_bytes(link)
        with pytest.raises(ValueError, match="symlink"):
            pack_dir_to_file(link, archive)
        assert archive.read_bytes() == b"existing data"

    @_requires_posix_fs
    @pytest.mark.parametrize("dangling", [False, True])
    def test_symlink_archive_path_is_refused(self, temp_dir, dangling):
        source = temp_dir / "source"
        source.mkdir()
        archive = temp_dir / "archive.tar"
        if not dangling:
            archive.write_bytes(b"existing data")
        link = temp_dir / "link.tar"
        link.symlink_to(archive)
        with pytest.raises(ValueError, match="symlink"):
            pack_dir_to_file(source, link)
        if dangling:
            assert not archive.exists()
        else:
            assert archive.read_bytes() == b"existing data"

    def test_directory_archive_path_is_refused(self, temp_dir):
        source = temp_dir / "source"
        source.mkdir()
        with pytest.raises(IsADirectoryError):
            pack_dir_to_file(source, temp_dir)

    def test_nul_archive_path_is_refused(self, temp_dir):
        with pytest.raises(ValueError, match="NUL"):
            pack_dir_to_file(temp_dir, temp_dir / "bad\0path")

    @_requires_posix_fs
    @pytest.mark.parametrize("dangling", [False, True])
    def test_symlink_extraction_root_is_refused(self, temp_dir, dangling):
        source = temp_dir / "source"
        source.mkdir()
        (source / "data.txt").write_text("data")
        target = temp_dir / "target"
        if not dangling:
            target.mkdir()
        link = temp_dir / "link"
        link.symlink_to(target, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            extract_dir(pack_dir_to_bytes(source), link)
        assert not (target / "data.txt").exists()

    def test_nul_extraction_root_is_refused(self, temp_dir):
        with pytest.raises(ValueError, match="NUL"):
            extract_dir(pack_dir_to_bytes(temp_dir), temp_dir / "bad\0path")


class TestExtractionLimits:
    @pytest.mark.parametrize(
        ("members", "logical_bytes", "error"),
        [(2, 5, None), (1, 5, "member count"), (2, 4, "logical byte")],
    )
    def test_member_and_byte_limits(
        self, temp_dir, monkeypatch, members, logical_bytes, error
    ):
        source = temp_dir / "source"
        source.mkdir()
        (source / "a").write_bytes(b"ab")
        (source / "b").write_bytes(b"cde")
        buffer = pack_dir_to_bytes(source, compress=True, include_root=False)
        target = temp_dir / "target"
        monkeypatch.setattr(tar_transfer, "_MAX_MEMBERS", members)
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", logical_bytes)
        if error is None:
            assert extract_dir(buffer, target) == []
            assert (target / "b").read_bytes() == b"cde"
        else:
            with pytest.raises(ValueError, match=error):
                extract_dir(buffer, target)
            assert not (target / "b").exists()
        assert (target / "a").read_bytes() == b"ab"

    @pytest.mark.parametrize(
        ("members", "logical_bytes", "error"),
        [(1, 5, "member count"), (2, 4, "logical byte")],
    )
    def test_refused_entries_count_toward_limits(
        self, temp_dir, monkeypatch, members, logical_bytes, error
    ):
        source = temp_dir / "source"
        source.mkdir()
        (source / "a").write_bytes(b"ab")
        (source / "b").write_bytes(b"cde")
        buffer = pack_dir_to_bytes(source, include_root=False)
        original_extract = tarfile.TarFile.extract

        def extract(tar, member, *args, **kwargs):
            if member.name == "a":
                raise tarfile.FilterError("synthetic refusal")
            return original_extract(tar, member, *args, **kwargs)

        monkeypatch.setattr(tarfile.TarFile, "extract", extract)
        monkeypatch.setattr(tar_transfer, "_MAX_MEMBERS", members)
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", logical_bytes)
        target = temp_dir / "target"
        with pytest.raises(ValueError, match=error):
            extract_dir(buffer, target)
        assert list(target.iterdir()) == []

    @pytest.mark.parametrize(
        "limit", ["_MAX_METADATA_HEADER_BYTES", "_MAX_METADATA_BYTES"]
    )
    def test_metadata_limits(self, temp_dir, monkeypatch, limit):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
            member = tarfile.TarInfo("data.txt")
            member.pax_headers = {"comment": "ordinary PAX metadata"}
            member.size = 4
            tar.addfile(member, io.BytesIO(b"data"))
        buffer.seek(0)
        metadata = tarfile.TarInfo.frombuf(
            buffer.read(tarfile.BLOCKSIZE), "utf-8", "strict"
        )
        allowed = (
            metadata.size
            if limit == "_MAX_METADATA_HEADER_BYTES"
            else 2 * tarfile.BLOCKSIZE
        )
        target = temp_dir / "target"
        buffer.seek(0)
        monkeypatch.setattr(tar_transfer, limit, allowed)
        assert extract_dir(buffer, target) == []
        assert (target / "data.txt").read_text() == "data"
        buffer.seek(0)
        monkeypatch.setattr(tar_transfer, limit, allowed - 1)
        refused_target = temp_dir / "refused-target"
        with pytest.raises(ValueError, match="metadata limit"):
            extract_dir(buffer, refused_target)
        assert list(refused_target.iterdir()) == []

    def test_sparse_member_counts_holes_and_accepts_unused_extents(
        self, temp_dir, monkeypatch
    ):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            member = tarfile.TarInfo("data")
            member.pax_headers = {
                "GNU.sparse.map": "1,2,0,0",
                "GNU.sparse.realsize": "4",
            }
            member.size = 2
            tar.addfile(member, io.BytesIO(b"ok"))
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", 4)
        target = temp_dir / "target"
        buffer.seek(0)
        assert extract_dir(buffer, target) == []
        assert (target / "data").read_bytes() == b"\0ok\0"
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", 3)
        buffer.seek(0)
        with pytest.raises(ValueError, match="logical byte"):
            extract_dir(buffer, temp_dir / "over-limit")
        assert not (temp_dir / "over-limit" / "data").exists()

    def test_uncompressed_archive_at_nonzero_stream_offset(self, temp_dir, monkeypatch):
        source = temp_dir / "source"
        source.mkdir()
        (source / "data").write_bytes(b"data")
        archive = pack_dir_to_bytes(source, include_root=False).getvalue()
        prefix = b"\0" * (10 * tarfile.BLOCKSIZE)
        buffer = io.BytesIO(prefix + archive)
        buffer.seek(len(prefix))
        monkeypatch.setattr(tar_transfer, "_MAX_MEMBERS", 1)
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", 4)
        target = temp_dir / "target"
        assert extract_dir(buffer, target) == []
        assert (target / "data").read_bytes() == b"data"

    @_requires_posix_fs
    def test_hardlink_is_preserved_or_refused_without_copy(self, temp_dir, monkeypatch):
        source = temp_dir / "source"
        source.mkdir()
        data = source / "a"
        data.write_bytes(b"data")
        os.link(data, source / "b")
        buffer = pack_dir_to_bytes(source, include_root=False)
        monkeypatch.setattr(tar_transfer, "_MAX_LOGICAL_BYTES", 4)

        target = temp_dir / "target"
        assert extract_dir(buffer, target) == []
        assert (target / "a").samefile(target / "b")

        def refuse_link(*args, **kwargs):
            raise OSError("links unavailable")

        monkeypatch.setattr(os, "link", refuse_link)
        buffer.seek(0)
        no_links = temp_dir / "no-links"
        refused = extract_dir(buffer, no_links)
        assert len(refused) == 1
        assert (no_links / "a").read_bytes() == b"data"
        assert not (no_links / "b").exists()


class TestPackWithoutRoot:
    def test_no_root_member(self, temp_dir):
        src = _make_source_tree(temp_dir)

        buffer = pack_dir_to_bytes(src, compress=True, include_root=False)

        with tarfile.open(fileobj=buffer, mode="r:gz") as tar:
            names = tar.getnames()
        assert "." not in names
        assert not any(name.startswith("./") for name in names)
        assert {"nested", "nested/data.txt", "empty-dir", "solve.sh"} <= set(names)

    @_requires_posix_fs
    def test_round_trip_preserves_fidelity(self, temp_dir):
        src = _make_source_tree(temp_dir)
        archive = temp_dir / "archive.tar.gz"
        pack_dir_to_file(src, archive, include_root=False)

        extracted = temp_dir / "extracted"
        extract_dir_from_file(archive, extracted)
        _assert_fidelity(extracted)

    @_requires_posix_fs
    def test_extraction_leaves_target_dir_mode_alone(self, temp_dir):
        """A target prepared with its own mode (e.g. by ``empty_dirs``) keeps
        it; with a ``.`` member, GNU tar run as root resets it to the
        source's mode."""
        if shutil.which("tar") is None:
            pytest.skip("needs a tar binary")
        src = _make_source_tree(temp_dir)
        src.chmod(0o700)
        archive = temp_dir / "archive.tar.gz"
        pack_dir_to_file(src, archive, include_root=False)
        target = temp_dir / "target"
        target.mkdir()
        target.chmod(0o777)

        subprocess.run(["tar", "-xzf", str(archive), "-C", str(target)], check=True)

        assert target.stat().st_mode & 0o777 == 0o777
        _assert_fidelity(target)

    def test_empty_source_extracts_cleanly(self, temp_dir):
        src = temp_dir / "empty-source"
        src.mkdir()

        buffer = pack_dir_to_bytes(src, compress=True, include_root=False)

        extracted = temp_dir / "extracted"
        extract_dir_from_bytes(buffer.getvalue(), extracted)
        assert extracted.is_dir()
        assert list(extracted.iterdir()) == []

    def test_default_keeps_root_member(self, temp_dir):
        src = temp_dir / "source"
        src.mkdir()
        (src / "a.txt").write_text("a")

        with tarfile.open(fileobj=pack_dir_to_bytes(src), mode="r") as tar:
            assert "." in tar.getnames()


class TestRemoteCommands:
    def test_unpack_command_quotes_paths(self):
        cmd = remote_unpack_command("/tmp/a b.tar.gz", "/dest/with space")
        assert "'/tmp/a b.tar.gz'" in cmd
        assert "'/dest/with space'" in cmd
        assert cmd.startswith("mkdir -p ")
        assert "tar -xzf" in cmd

    def test_unpack_command_keeps_owners_by_default(self):
        assert "--no-same-owner" not in remote_unpack_command("/tmp/a.tar.gz", "/d")

    def test_unpack_command_no_same_owner(self):
        cmd = remote_unpack_command("/tmp/a.tar.gz", "/d", no_same_owner=True)
        assert cmd == "mkdir -p /d && tar -xzf /tmp/a.tar.gz --no-same-owner -C /d"

    def test_pack_command_quotes_paths(self):
        cmd = remote_pack_command("/src/with space", "/tmp/a b.tar.gz")
        assert "'/src/with space'" in cmd
        assert "'/tmp/a b.tar.gz'" in cmd
        assert "tar -czf" in cmd


def file(mode: int) -> Callable[[Path], None]:
    def create(path: Path) -> None:
        path.write_text(path.name)
        path.chmod(mode)

    return create


def symlink(target: str) -> Callable[[Path], None]:
    return lambda path: path.symlink_to(target)


def fifo(path: Path) -> None:
    os.mkfifo(path)


def describe(path: Path) -> str:
    """What a copied entry looks like, e.g. "file 0o755" or "link to ../x"."""
    if not os.path.lexists(path):
        return "missing"
    if path.is_symlink():
        return f"link to {os.readlink(path)}"
    if path.is_fifo():
        return "fifo"
    return f"file {oct(stat.S_IMODE(path.stat().st_mode))}"


class CopyCase(NamedTuple):
    name: str
    path: str
    create: Callable[[Path], None]
    expect: str


# fmt: off
COPY_CASES = [
    #        name                 path       create                   expect
    CopyCase("plain file",        "plain",   file(0o644),             "file 0o644"),
    CopyCase("setuid binary",     "suid",    file(0o4755),            "file 0o755"),
    CopyCase("world-writable",    "shared",  file(0o666),             "file 0o644"),
    CopyCase("link inside",       "sub/up",  symlink("../plain"),     "link to ../plain"),
    CopyCase("absolute link",     "abs",     symlink("/etc/passwd"),  "missing"),
    CopyCase("link out of copy",  "escape",  symlink("../outside"),   "missing"),
    CopyCase("fifo",              "pipe",    fifo,                    "missing"),
]
# fmt: on


@_requires_posix_fs
class TestCopyViaTar:
    @pytest.fixture(scope="class")
    def source(self, tmp_path_factory: pytest.TempPathFactory) -> Path:
        source = tmp_path_factory.mktemp("copy") / "artifact"
        (source / "sub").mkdir(parents=True)
        for case in COPY_CASES:
            case.create(source / case.path)
        return source

    @pytest.mark.parametrize("case", COPY_CASES, ids=lambda case: case.name)
    def test_copy(self, source: Path, tmp_path: Path, case: CopyCase):
        copy_via_tar(source, tmp_path)

        assert describe(tmp_path / "artifact" / case.path) == case.expect

    def test_returns_refused_entries(self, source: Path, tmp_path: Path):
        refused = copy_via_tar(source, tmp_path)

        assert len(refused) == 3  # absolute link, link out of copy, fifo

    def test_copies_a_single_file(self, tmp_path: Path):
        source = tmp_path / "answer.json"
        source.write_text("{}")

        copy_via_tar(source, tmp_path / "copy")

        assert (tmp_path / "copy" / "answer.json").read_text() == "{}"
