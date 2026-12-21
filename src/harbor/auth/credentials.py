"""Personal-API-key credential persistence and resolution.

Harbor authenticates with exactly one kind of credential: a long-lived
personal API key (``sk-harbor-<key_id>_<secret>``). It comes from one of two
sources, in precedence order:

1. The ``HARBOR_API_KEY`` environment variable (CI / scripting override).
2. ``~/.harbor/credentials.json``, written by ``harbor auth login``.

The stored file is immutable between login and logout — nothing rewrites it
during normal operation, so concurrent Harbor processes cannot race on it.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from harbor.auth.constants import CREDENTIALS_PATH

API_KEY_ENV_VAR = "HARBOR_API_KEY"
API_KEY_PREFIX = "sk-harbor-"

KeySource = Literal["env", "file"]

CREDENTIALS_VERSION = 1
MAX_CREDENTIALS_BYTES = 1 * 1024 * 1024


@dataclass(frozen=True)
class StoredCredentials:
    """Contents of ``~/.harbor/credentials.json``.

    Only ``api_key`` is required; the rest is display metadata captured at
    login time (the exchanged JWT carries the user id, but not the GitHub
    username or email). ``key_id``/``key_prefix`` are derived from the key.
    """

    api_key: str
    user_name: str | None = None
    email: str | None = None

    @property
    def key_id(self) -> str | None:
        return parse_key_id(self.api_key)

    @property
    def key_prefix(self) -> str | None:
        key_id = self.key_id
        return f"{API_KEY_PREFIX}{key_id}" if key_id else None


def get_env_api_key() -> str | None:
    """Return the ``HARBOR_API_KEY`` env value, or ``None`` when unset/blank."""
    value = os.environ.get(API_KEY_ENV_VAR)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _has_whitespace_or_control(value: str) -> bool:
    return any(
        character.isspace() or ord(character) <= 0x1F or ord(character) == 0x7F
        for character in value
    )


def parse_key_id(api_key: str) -> str | None:
    """Return the public ``key_id`` segment of ``sk-harbor-<key_id>_<secret>``."""
    if not api_key.startswith(API_KEY_PREFIX) or _has_whitespace_or_control(api_key):
        return None
    rest = api_key[len(API_KEY_PREFIX) :]
    sep = rest.find("_")
    if sep <= 0 or sep == len(rest) - 1:
        return None
    return rest[:sep]


def normalize_key_reference(ref: str) -> str | None:
    """Return the key id for a user-supplied key reference, or ``None``.

    Accepts a bare key id, a display prefix (``sk-harbor-<key_id>``), or a
    full key (``sk-harbor-<key_id>_<secret>``).
    """
    ref = ref.strip()
    if not ref:
        return None
    if not ref.startswith(API_KEY_PREFIX):
        return ref
    key_id = ref[len(API_KEY_PREFIX) :].split("_", 1)[0]
    return key_id or None


def read_json_object(path: Path, max_bytes: int) -> dict[str, Any] | None:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    nonblocking = getattr(os, "O_NONBLOCK", 0)

    def opener(file: str, flags: int) -> int:
        return os.open(file, flags | nonblocking | no_follow)

    expected: os.stat_result | None = None
    try:
        if no_follow == 0:
            expected = path.lstat()
            if not stat.S_ISREG(expected.st_mode):
                return None
        with open(path, "rb", opener=opener) as f:
            actual = os.fstat(f.fileno())
            if not stat.S_ISREG(actual.st_mode):
                return None
            if expected is not None and not os.path.samestat(expected, actual):
                return None
            if actual.st_size > max_bytes:
                return None
            raw = f.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _read_raw(path: Path) -> dict[str, Any] | None:
    return read_json_object(path, MAX_CREDENTIALS_BYTES)


def read_stored_credentials(path: Path | None = None) -> StoredCredentials | None:
    """Return the stored credentials, or ``None`` when absent or unreadable.

    A legacy (pre-PAT, GoTrue-session) file is treated as absent — use
    :func:`has_legacy_credentials` to detect it for messaging.
    """
    data = _read_raw(path or CREDENTIALS_PATH)
    if data is None:
        return None
    api_key = data.get("api_key")
    if (
        not isinstance(api_key, str)
        or not api_key.startswith(API_KEY_PREFIX)
        or _has_whitespace_or_control(api_key)
    ):
        return None

    def _str_or_none(key: str) -> str | None:
        value = data.get(key)
        return value if isinstance(value, str) and value else None

    return StoredCredentials(
        api_key=api_key,
        user_name=_str_or_none("user_name"),
        email=_str_or_none("email"),
    )


def has_legacy_credentials(path: Path | None = None) -> bool:
    """True when a credentials file exists but predates the PAT format."""
    data = _read_raw(path or CREDENTIALS_PATH)
    if data is None:
        return False
    api_key = data.get("api_key")
    return not (isinstance(api_key, str) and api_key.startswith(API_KEY_PREFIX))


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write *data* as JSON, readable by the owner only (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def write_stored_credentials(
    creds: StoredCredentials, path: Path | None = None
) -> None:
    """Atomically write *creds* to the credentials file (0600)."""
    data = {
        "version": CREDENTIALS_VERSION,
        **{k: v for k, v in asdict(creds).items() if v is not None},
        "created_at": datetime.now(UTC).isoformat(),
    }
    atomic_write_json(path or CREDENTIALS_PATH, data)


def delete_stored_credentials(path: Path | None = None) -> None:
    """Remove the credentials file (legacy-format files included)."""
    (path or CREDENTIALS_PATH).unlink(missing_ok=True)


def resolve_api_key() -> tuple[str, KeySource] | None:
    """Return ``(api_key, source)`` for the active credential, or ``None``.

    The env var wins so that CI and scripts can override a developer login.
    """
    env_key = get_env_api_key()
    if env_key is not None:
        return env_key, "env"
    stored = read_stored_credentials()
    if stored is not None:
        return stored.api_key, "file"
    return None
