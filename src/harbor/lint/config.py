import errno
import os
import stat
import tomllib
from pathlib import Path
from typing import Any

MAX_LINT_CONFIG_BYTES = 1 * 1024 * 1024


class ConfigTooLargeError(ValueError):
    pass


def read_lint_toml(path: Path) -> dict[str, Any]:
    with open(
        path,
        "rb",
        opener=lambda file, flags: os.open(file, flags | getattr(os, "O_NONBLOCK", 0)),
    ) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", path)
        if info.st_size > MAX_LINT_CONFIG_BYTES:
            raise ConfigTooLargeError("TOML configuration exceeds the size limit.")
        data = stream.read(MAX_LINT_CONFIG_BYTES + 1)
    if len(data) > MAX_LINT_CONFIG_BYTES:
        raise ConfigTooLargeError("TOML configuration exceeds the size limit.")
    return tomllib.loads(data.decode("utf-8"))
