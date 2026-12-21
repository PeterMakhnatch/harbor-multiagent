"""Stable request identities for retrying API-managed artifact publication."""

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5


def _validate_name(field: str, value: str) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError(f"{field} must be a non-blank string without ASCII controls")


def _open_regular_file(path: str | bytes, flags: int) -> int:
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise ValueError(f"file path {path!r} must refer to a regular file")

    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"file path {path!r} must refer to a regular file")
        if os.name == "posix":
            os.set_blocking(fd, True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def upload_request_id(
    kind: str, resource: str, metadata: dict[str, Any], files: list[tuple[str, Path]]
) -> str:
    _validate_name("kind", kind)
    _validate_name("resource", resource)
    seen: set[str] = set()
    for logical_path, _ in files:
        _validate_name("logical_path", logical_path)
        if logical_path in seen:
            raise ValueError(f"duplicate logical_path: {logical_path!r}")
        seen.add(logical_path)

    manifest = []
    for logical_path, path in files:
        with open(path, "rb", opener=_open_regular_file) as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        manifest.append({"path": logical_path, "sha256": digest})
    try:
        payload = json.dumps(
            {
                "kind": kind,
                "resource": resource,
                "metadata": metadata,
                "files": manifest,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except ValueError as exc:
        raise ValueError(f"invalid metadata: {exc}") from exc
    return str(uuid5(NAMESPACE_URL, payload))
