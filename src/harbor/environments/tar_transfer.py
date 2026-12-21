"""Shared tar-based helpers for environment directory transfers.

Cloud environments stage directories through a provider SDK before (or
instead of) ``docker cp``. Transferring a tree file-by-file through SDK
calls has two failure modes:

* **Fidelity loss** — per-file writes drop executable bits, symlinks, and
  empty directories that ``docker compose cp`` (the local Docker
  environment) preserves, so a task that works locally can silently
  degrade on a cloud provider.
* **Reliability** — every file is a separate network round-trip, and a
  failed or partial transfer can drop files silently.

Packing the tree into a single tar archive on one side and extracting it
on the other fixes both: tar carries modes, symlinks, and empty
directories, and a truncated archive fails loudly (gzip CRC / tar exit
status) instead of dropping files.
"""

from __future__ import annotations

import io
import logging
import os
import shlex
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import BinaryIO, cast

logger = logging.getLogger(__name__)

_MAX_MEMBERS = 100_000
_MAX_LOGICAL_BYTES = 4 * 1024**3
_MAX_METADATA_BYTES = 64 * 1024**2
_MAX_METADATA_HEADER_BYTES = 1024**2
_MAX_METADATA_DEPTH = 16
_METADATA_TYPES = {
    tarfile.XHDTYPE,
    tarfile.XGLTYPE,
    tarfile.SOLARIS_XHDTYPE,
    tarfile.GNUTYPE_LONGNAME,
    tarfile.GNUTYPE_LONGLINK,
}


def _checked_path(path: Path | str) -> Path:
    if "\0" in str(path):
        raise ValueError("Tar transfer path contains a NUL character")
    return Path(path)


def _source_directory(path: Path | str) -> Path:
    source = _checked_path(path)
    mode = source.lstat().st_mode
    if stat.S_ISLNK(mode):
        raise ValueError(f"Source directory {source} is a symlink")
    if not stat.S_ISDIR(mode):
        raise NotADirectoryError(f"Source {source} is not a directory")
    return source


class _TransferTarFile(tarfile.TarFile):
    _metadata_bytes = 0
    _metadata_depth = 0

    def _find_link_target(self, tarinfo: tarfile.TarInfo) -> tarfile.TarInfo:
        # Normal filesystem links need no data. Disallow tarfile's implicit
        # extraction of another member when a link cannot be created.
        raise tarfile.FilterError(f"Unable to create tar link {tarinfo.name!r}")


class _BoundedTarInfo(tarfile.TarInfo):
    def _proc_member(self, tar: _TransferTarFile) -> tarfile.TarInfo:
        if self.size < 0:
            raise ValueError("Negative tar member size")
        if self.type == tarfile.GNUTYPE_SPARSE:
            if self._sparse_structs[1]:  # ty: ignore[unresolved-attribute]
                raise ValueError("Extended GNU sparse tar metadata is unsupported")
        if self.type not in _METADATA_TYPES:
            return cast(tarfile.TarInfo, super()._proc_member(tar))  # ty: ignore[unresolved-attribute]
        blocks = (self.size + tarfile.BLOCKSIZE - 1) // tarfile.BLOCKSIZE
        tar._metadata_bytes += (blocks + 1) * tarfile.BLOCKSIZE
        if (
            self.size > _MAX_METADATA_HEADER_BYTES
            or tar._metadata_bytes > _MAX_METADATA_BYTES
            or tar._metadata_depth >= _MAX_METADATA_DEPTH
        ):
            raise ValueError("Tar metadata limit exceeded")
        tar._metadata_depth += 1
        try:
            return cast(tarfile.TarInfo, super()._proc_member(tar))  # ty: ignore[unresolved-attribute]
        finally:
            tar._metadata_depth -= 1

    def _proc_gnusparse_10(self, *args: object) -> None:
        raise ValueError("Extended GNU sparse tar metadata is unsupported")


def _validate_member_size(member: tarfile.TarInfo) -> int:
    if member.size < 0:
        raise ValueError("Negative tar member size")
    end = 0
    sparse = cast("list[tuple[int, int]] | None", member.sparse)
    for offset, size in sparse or ():
        if offset == size == 0:  # Unused extent slots in GNU sparse headers.
            continue
        if offset < end or size < 0 or offset + size > member.size:
            raise ValueError("Invalid sparse tar member size")
        end = offset + size
    return member.size


def _archive_opener(path: str | bytes, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o666)


def tar_pack_succeeded(
    return_code: int | None,
    *,
    stdout: str | None = None,
    stderr: str | None = None,
    logger: logging.Logger | None = None,
) -> bool:
    """Accept success or exit 1 with only GNU tar's changed-file warnings.

    Other tar implementations use exit 1 for fatal errors, so the status
    alone is insufficient. Callers must still validate/extract the archive.
    Pass only diagnostics: when stdout carries an archive stream, omit it.
    This check applies to packing, never unpacking or subsequent commands.
    """
    if isinstance(return_code, bool):
        return False
    if return_code == 0:
        return True
    lines = [
        line.strip()
        for output in (stdout, stderr)
        for line in (output or "").splitlines()
        if line.strip()
    ]
    accepted = (
        return_code == 1
        and bool(lines)
        and all(line.endswith("file changed as we read it") for line in lines)
    )
    if accepted and logger is not None:
        logger.warning(
            "tar reported files changed while packing; the archive may be "
            f"incomplete: {'; '.join(lines)}"
        )
    return accepted


def pack_dir(
    source_dir: Path | str,
    fileobj: BinaryIO,
    *,
    compress: bool = True,
    include_root: bool = True,
) -> None:
    """Pack *source_dir* into a tar stream with full fidelity.

    The archive is rooted at ``.`` so it can be extracted directly into a
    target directory. Permissions, symlinks (kept as links, not followed),
    and empty directories are all preserved.

    With ``include_root=False`` the archive holds only the directory's
    children, without the ``.`` entry for the directory itself. Extracting
    that archive as root then leaves the target directory's own mode and
    owner as they were, instead of resetting them to the source's.
    """
    _pack_directory(
        _source_directory(source_dir),
        fileobj,
        compress=compress,
        include_root=include_root,
    )


def _pack_directory(
    source_path: Path,
    fileobj: BinaryIO,
    *,
    compress: bool,
    include_root: bool,
) -> None:
    mode = "w:gz" if compress else "w"
    with tarfile.open(fileobj=fileobj, mode=mode) as tar:
        if include_root:
            tar.add(source_path, arcname=".")
            return
        for child in sorted(source_path.iterdir()):
            tar.add(child, arcname=child.name)


def pack_dir_to_file(
    source_dir: Path | str,
    archive_path: Path | str,
    *,
    compress: bool = True,
    include_root: bool = True,
) -> None:
    """Pack *source_dir* into a tar archive file (see :func:`pack_dir`)."""
    source_path = _source_directory(source_dir)
    archive = _checked_path(archive_path)
    if archive.is_symlink():
        raise ValueError(f"Archive path {archive} is a symlink")
    if archive.is_dir():
        raise IsADirectoryError(f"Archive path {archive} is a directory")
    with open(archive, "wb", opener=_archive_opener) as fileobj:
        _pack_directory(
            source_path, fileobj, compress=compress, include_root=include_root
        )


def pack_dir_to_bytes(
    source_dir: Path | str, *, compress: bool = False, include_root: bool = True
) -> io.BytesIO:
    """Pack *source_dir* into an in-memory tar buffer, seeked to the start."""
    buffer = io.BytesIO()
    pack_dir(source_dir, buffer, compress=compress, include_root=include_root)
    buffer.seek(0)
    return buffer


def extract_dir(fileobj: BinaryIO, target_dir: Path | str) -> list[str]:
    """Extract a tar stream into *target_dir*, returning why members were refused.

    Uses the ``data`` extraction filter: absolute paths, path traversal, and
    links escaping the destination are refused, while exec bits and in-tree
    symlinks are kept. Refused members are skipped individually — one unsafe
    member (e.g. an agent-created symlink to an absolute path) must not abort
    the rest of the archive.

    Extraction stops before a member would exceed 100,000 members or 4 GiB
    of logical data, with separate metadata bounds. Earlier files remain.
    Extended GNU sparse metadata is unsupported. Unavailable filesystem links
    are refused rather than copied as files.
    """
    target_path = _checked_path(target_dir)
    if target_path.is_symlink():
        raise ValueError(f"Extraction directory {target_path} is a symlink")
    target_path.mkdir(parents=True, exist_ok=True)
    refused: list[str] = []
    logical_bytes = 0
    with _TransferTarFile.open(
        fileobj=fileobj, mode="r:*", tarinfo=_BoundedTarInfo
    ) as tar:
        for count, member in enumerate(tar, start=1):
            if count > _MAX_MEMBERS:
                raise ValueError("Tar member count limit exceeded")
            logical_bytes += _validate_member_size(member)
            if logical_bytes > _MAX_LOGICAL_BYTES:
                raise ValueError("Tar logical byte limit exceeded")
            stored_bytes = tar.offset - member.offset_data
            stored_limit = (
                (member.size + tarfile.BLOCKSIZE - 1) // tarfile.BLOCKSIZE
            ) * tarfile.BLOCKSIZE
            if not 0 <= stored_bytes <= stored_limit:
                raise ValueError("Tar stored byte limit exceeded")
            try:
                tar.extract(member, target_path, filter="data")
            except tarfile.FilterError as e:
                logger.debug(f"Skipping refused tar member {member.name!r}: {e}")
                refused.append(str(e))
    return refused


def extract_dir_from_file(archive_path: Path | str, target_dir: Path | str) -> None:
    """Extract a tar archive file into *target_dir* (see :func:`extract_dir`)."""
    with Path(archive_path).open("rb") as fileobj:
        extract_dir(fileobj, target_dir)


def copy_via_tar(source: Path, target_dir: Path) -> list[str]:
    """Copy the file or directory *source* into *target_dir* through a tar archive.

    The copy ends up at ``target_dir / source.name`` and is extracted with the
    ``data`` filter. Symlinks are archived as links, not followed. Returns why
    members were refused (see :func:`extract_dir`).
    """
    # A directory is extracted into its own copy, so the filter treats links
    # out of the directory as escaping.
    is_dir = source.is_dir() and not source.is_symlink()
    with tempfile.TemporaryFile() as fileobj:
        with tarfile.open(fileobj=fileobj, mode="w") as tar:
            tar.add(source, arcname="." if is_dir else source.name)
        fileobj.seek(0)
        dest = target_dir / source.name if is_dir else target_dir
        return extract_dir(fileobj, dest)


def extract_dir_from_bytes(data: bytes, target_dir: Path | str) -> None:
    """Extract an in-memory tar archive into *target_dir*."""
    extract_dir(io.BytesIO(data), target_dir)


def remote_unpack_command(
    archive_path: str, target_dir: str, *, no_same_owner: bool = False
) -> str:
    """POSIX-shell command extracting a staged gzipped archive remotely.

    tar exits non-zero on a truncated or corrupt archive (gzip CRC), so a
    partial transfer fails loudly instead of dropping files.

    ``no_same_owner`` adds ``--no-same-owner``: tar run as root otherwise
    restores the archive's owner IDs, which are the host user's and may not
    exist in the sandbox. Extracted files are then owned by the extracting
    user, as with ``docker cp``.
    """
    owner_flag = " --no-same-owner" if no_same_owner else ""
    return (
        f"mkdir -p {shlex.quote(target_dir)} && "
        f"tar -xzf {shlex.quote(archive_path)}{owner_flag} "
        f"-C {shlex.quote(target_dir)}"
    )


def remote_pack_command(source_dir: str, archive_path: str) -> str:
    """POSIX-shell command packing a remote directory into a gzipped archive."""
    return f"tar -czf {shlex.quote(archive_path)} -C {shlex.quote(source_dir)} ."
