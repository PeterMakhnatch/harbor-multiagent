import hashlib
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from itertools import chain
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from typing import Any

from harbor.environments.base import BaseEnvironment
from harbor.systems.models import ServiceAccess, ServiceSnapshotRecord


class BaseService(ABC):
    @abstractmethod
    def name(self) -> str: ...

    async def prepare(self) -> None: ...

    async def prepare_sandbox(self, environment: BaseEnvironment) -> ServiceAccess:
        return ServiceAccess(service=self.name())

    async def prepare_agent(self, name: str, role: str | None = None) -> ServiceAccess:
        return ServiceAccess(service=self.name())

    async def snapshot(self, dest: Path) -> ServiceSnapshotRecord:
        dest.mkdir(parents=True, exist_ok=True)
        return ServiceSnapshotRecord(service=self.name())

    async def stop(self) -> None: ...


def _redactor(secrets: Mapping[str, str]) -> Callable[[Any], Any]:
    labels = {token: label for label, token in secrets.items() if token}
    if not labels:
        return lambda value: value
    tokens = sorted(labels, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, tokens)))
    markers = {
        token: f"[REDACTED:{label}]"
        if label and not pattern.search(label)
        else "[REDACTED]"
        for token, label in labels.items()
    }

    def redact(value: Any) -> Any:
        if isinstance(value, str) and pattern.search(value):
            # Only the text before each marker is eligible for a shorter match.
            pieces = [(value, "")]
            for token in tokens:
                if token not in value:
                    continue
                masked = []
                for text, marker in pieces:
                    *prefixes, tail = text.split(token)
                    masked.extend((prefix, markers[token]) for prefix in prefixes)
                    masked.append((tail, marker))
                pieces = masked
            return "".join(chain.from_iterable(pieces))
        if isinstance(value, Mapping):
            return {redact(key): redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, tuple):
            return tuple(redact(item) for item in value)
        return value

    return redact


def redact_secrets(value: Any, secrets: Mapping[str, str]) -> Any:
    return _redactor(secrets)(value)


def write_service_jsonl(
    dest: Path,
    filename: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    secrets: Mapping[str, str] = {},
) -> tuple[Path, str, int]:
    if (
        any(part in filename for part in ("..", "/", "\\", "\0"))
        or PureWindowsPath(filename).drive
        or not filename.endswith(".jsonl")
    ):
        raise ValueError(f"Invalid service JSONL filename: {filename!r}")

    dest.mkdir(parents=True, exist_ok=True)
    out_path = dest / filename
    redact = _redactor(secrets)
    encoder = json.JSONEncoder(
        ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    digest = hashlib.sha256()
    n_bytes = 0
    temporary = NamedTemporaryFile(mode="wb", dir=dest, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary as output:
            for row in rows:
                record = row if isinstance(row, dict) else dict(row)
                encoded = (encoder.encode(redact(record)) + "\n").encode("utf-8")
                output.write(encoded)
                digest.update(encoded)
                n_bytes += len(encoded)
        temporary_path.replace(out_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return out_path, f"sha256:{digest.hexdigest()}", n_bytes
