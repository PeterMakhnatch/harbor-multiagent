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

import hashlib
import io
import logging
import os
import shlex
import stat
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, override

logger = logging.getLogger(__name__)
_CHANGED_FILE = "file changed as we read it"


class TarExtractionLimitError(ValueError):
    """An archive extraction member or byte quota was exceeded."""


def _pack_diagnostics(stdout: str | None, stderr: str | None) -> Iterator[str]:
    for output in (stdout, stderr):
        for line in (output or "").splitlines():
            if diagnostic := line.strip():
                yield diagnostic


def tar_pack_changed_files(
    *, stdout: str | None = None, stderr: str | None = None
) -> list[str]:
    """Return diagnostics reporting files that changed while tar read them."""
    return [
        line
        for line in _pack_diagnostics(stdout, stderr)
        if line.endswith(_CHANGED_FILE)
    ]


def tar_pack_succeeded(
    return_code: int | None,
    *,
    stdout: str | None = None,
    stderr: str | None = None,
    logger: logging.Logger | None = None,
    strict: bool = False,
) -> bool:
    """Accept success or exit 1 with only GNU tar's changed-file warnings.

    Other tar implementations use exit 1 for fatal errors, so the status
    alone is insufficient. Callers must still validate/extract the archive.
    Pass only diagnostics: when stdout carries an archive stream, omit it.
    This check applies to packing, never unpacking or subsequent commands.
    Strict mode accepts only exit status zero.
    """
    if return_code != 1:
        return return_code == 0
    if strict:
        if logger is None:
            return False
        lines = tar_pack_changed_files(stdout=stdout, stderr=stderr)
    else:
        lines = list(_pack_diagnostics(stdout, stderr))
        if not all(line.endswith(_CHANGED_FILE) for line in lines):
            return False
    if lines and logger is not None:
        logger.warning(
            "tar reported files changed while packing; the archive may be "
            f"incomplete: {'; '.join(lines)}"
        )
    return bool(lines) and not strict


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
    source_path = Path(source_dir)
    if not source_path.is_dir():
        raise FileNotFoundError(f"Source directory {source_dir} does not exist")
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
    with Path(archive_path).open("wb") as fileobj:
        pack_dir(source_dir, fileobj, compress=compress, include_root=include_root)


def pack_dir_to_bytes(
    source_dir: Path | str, *, compress: bool = False, include_root: bool = True
) -> io.BytesIO:
    """Pack *source_dir* into an in-memory tar buffer, seeked to the start."""
    buffer = io.BytesIO()
    pack_dir(source_dir, buffer, compress=compress, include_root=include_root)
    buffer.seek(0)
    return buffer


class _ExtractionTarFile(tarfile.TarFile):
    members_left: int | None = None
    bytes_left: int | None = None
    written_paths: set[Path] | None = None

    def check_size(self, member: tarfile.TarInfo) -> None:
        if self.bytes_left is not None:
            if member.size < 0:
                raise tarfile.ReadError(f"Negative size for {member.name!r}")
            if member.size > self.bytes_left:
                raise TarExtractionLimitError(
                    f"{member.name!r} exceeds max_total_bytes "
                    f"({member.size} bytes requested, {self.bytes_left} remaining)"
                )

    def bounded_data_filter(
        self, member: tarfile.TarInfo, dest: str
    ) -> tarfile.TarInfo:
        filtered = tarfile.data_filter(member, dest)
        if self.members_left == 0:
            raise TarExtractionLimitError(f"{member.name!r} exceeds max_members")
        if filtered.isreg():
            self.check_size(filtered)
        return filtered

    @override
    def makefile(
        self,
        tarinfo: tarfile.TarInfo,
        targetpath: str | bytes | os.PathLike[str] | os.PathLike[bytes],
    ) -> None:
        # Charge the actual write, including when tarfile copies a link's target.
        if self.bytes_left is not None:
            self.check_size(tarinfo)
            self.bytes_left -= tarinfo.size
        super().makefile(tarinfo, targetpath)
        if self.written_paths is not None:
            self.written_paths.add(Path(os.fsdecode(targetpath)).resolve())


def _validate_quota(name: str, value: int | None, minimum: int) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a non-bool integer")
    if value < minimum:
        relation = "greater than zero" if minimum else "non-negative"
        raise ValueError(f"{name} must be {relation}")


def _extract_dir(
    fileobj: BinaryIO,
    target_dir: Path | str,
    max_members: int | None,
    max_total_bytes: int | None,
    written_paths: set[Path] | None,
) -> list[str]:
    _validate_quota("max_members", max_members, 1)
    _validate_quota("max_total_bytes", max_total_bytes, 0)
    target_path = Path(target_dir)
    target_path.mkdir(parents=True, exist_ok=True)
    refused: list[str] = []
    with _ExtractionTarFile.open(fileobj=fileobj, mode="r:*") as tar:
        tar.members_left = max_members
        tar.bytes_left = max_total_bytes
        tar.written_paths = written_paths
        bounded = max_members is not None or max_total_bytes is not None
        member_filter = tar.bounded_data_filter if bounded else "data"
        for member in tar:
            try:
                tar.extract(member, target_path, filter=member_filter)
            except tarfile.FilterError as e:
                logger.debug(f"Skipping refused tar member {member.name!r}: {e}")
                refused.append(str(e))
                continue
            if tar.members_left is not None:
                tar.members_left -= 1
    return refused


def extract_dir(
    fileobj: BinaryIO,
    target_dir: Path | str,
    *,
    max_members: int | None = None,
    max_total_bytes: int | None = None,
) -> list[str]:
    """Extract a tar stream into *target_dir*, returning why members were refused.

    Uses the ``data`` extraction filter: absolute paths, path traversal, and
    links escaping the destination are refused, while exec bits and in-tree
    symlinks are kept. Refused members are skipped individually — one unsafe
    member (e.g. an agent-created symlink to an absolute path) must not abort
    the rest of the archive. Optional quotas bound accepted members and bytes
    written to regular files.
    """
    return _extract_dir(fileobj, target_dir, max_members, max_total_bytes, None)


def extract_dir_with_digests(
    fileobj: BinaryIO,
    target_dir: Path | str,
    *,
    max_members: int | None = None,
    max_total_bytes: int | None = None,
) -> tuple[list[str], dict[str, tuple[str, int]]]:
    """Return refusals and the final SHA-256 and size of each regular file written."""
    paths: set[Path] = set()
    refused = _extract_dir(fileobj, target_dir, max_members, max_total_bytes, paths)
    root = Path(target_dir).resolve()
    digests: dict[str, tuple[str, int]] = {}
    for name in sorted(path.relative_to(root).as_posix() for path in paths):
        path = root / name
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):  # A later link may have replaced this file.
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            digests[name] = (f"sha256:{digest}", info.st_size)
    return refused, digests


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
