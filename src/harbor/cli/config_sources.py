import json
import os
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from inspect import Parameter, signature
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse, urlunparse

import yaml

if TYPE_CHECKING:
    from requests import Response


CONFIG_FETCH_TIMEOUT_SEC = 30.0
MAX_CONFIG_SOURCE_BYTES = 16 * 1024 * 1024
MAX_MERGE_DEPTH = 64
_READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class ConfigSourceContent:
    text: str
    suffix: str


def merge_config(
    base: dict[str, Any],
    override: dict[str, Any],
    *,
    append_paths: frozenset[tuple[str, ...]] = frozenset(),
    exclusive_groups: dict[tuple[str, ...], tuple[frozenset[str], ...]] | None = None,
    path: tuple[str, ...] = (),
) -> dict[str, Any]:
    if len(path) > MAX_MERGE_DEPTH:
        raise ValueError(
            f"Config nesting exceeds maximum merge depth of {MAX_MERGE_DEPTH}"
        )
    merged = base.copy()
    groups = (exclusive_groups or {}).get(path, ())
    touched = [group for group in groups if not group.isdisjoint(override)]
    for group in groups:
        if touched and group not in touched:
            for key in group:
                merged.pop(key, None)
    for key, value in override.items():
        field_path = (*path, key)
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = merge_config(
                current,
                value,
                append_paths=append_paths,
                exclusive_groups=exclusive_groups,
                path=field_path,
            )
        elif field_path in append_paths and isinstance(value, list):
            merged[key] = (
                [*current, *value] if value and isinstance(current, list) else value
            )
        else:
            merged[key] = value
    return merged


def is_http_url(value: str) -> bool:
    if re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        parsed = urlparse(value)
        host_port = parsed.netloc.rpartition("@")[2]
        if "[" in host_port and not re.fullmatch(r"\[[^]]+\](?::[0-9]+)?", host_port):
            return False
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and (parsed.port is not None or not host_port.endswith(":"))
        )
    except ValueError:
        return False


def _safe_blob_segment(segment: str) -> bool:
    decoded = unquote(segment)
    return decoded not in {"", ".", ".."} and not re.search(
        r"[/\\\x00-\x1f\x7f]|%[0-9a-fA-F]{2}", decoded
    )


def github_blob_url_to_raw_url(url: str) -> str:
    if not is_http_url(url):
        return url
    parsed = urlparse(url)
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        return url

    parts = parsed.path.removeprefix("/").split("/")
    if parts[2:3] != ["blob"]:
        if "" not in parts or [part for part in parts if part][2:3] != ["blob"]:
            return url
    if len(parts) < 5 or not all(_safe_blob_segment(part) for part in parts):
        raise ValueError(f"Invalid GitHub blob URL: {url}")
    owner, repo, _, ref, *file_parts = parts

    raw_path = "/" + "/".join([owner, repo, ref, *file_parts])
    return urlunparse(("https", "raw.githubusercontent.com", raw_path, "", "", ""))


def config_source_suffix(source: str | Path) -> str:
    value = str(source)
    if is_http_url(value):
        # Rewriting a GitHub blob URL changes its host and prefix, not its suffix.
        return Path(urlparse(value).path).suffix.lower()
    return Path(value).suffix.lower()


def _check_source_size(size: int) -> None:
    if size > MAX_CONFIG_SOURCE_BYTES:
        raise ValueError(
            f"Config source exceeds maximum size of {MAX_CONFIG_SOURCE_BYTES} bytes"
        )


def _bounded_bytes(chunks: Iterable[bytes]) -> bytes:
    with BytesIO() as data:
        for chunk in chunks:
            _check_source_size(data.tell() + len(chunk))
            data.write(chunk)
        return data.getvalue()


def _read_local_config(value: str) -> str:
    with open(
        value,
        "rb",
        opener=lambda path, flags: os.open(path, flags | getattr(os, "O_NONBLOCK", 0)),
    ) as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Config source is not a regular file: {value}")
        _check_source_size(info.st_size)
        data = _bounded_bytes(iter(partial(file.read, _READ_CHUNK_BYTES), b""))
    if b"\x00" in data:
        raise ValueError(f"Config source contains a NUL byte: {value}")
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _discard_redirect_body(response: "Response", **_: Any) -> None:
    if response.is_redirect:
        response.close()
        # Requests consumes redirect content even when stream=True.
        response._content = b""
        response._content_consumed = True


def _config_fetch_options(get: Callable[..., object]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "timeout": CONFIG_FETCH_TIMEOUT_SEC,
        "stream": True,
        "hooks": {"response": _discard_redirect_body},
    }
    try:
        parameters = signature(get, follow_wrapped=False).parameters
    except (TypeError, ValueError):
        pass
    else:
        if not any(p.kind == Parameter.VAR_KEYWORD for p in parameters.values()):
            for name in ("stream", "hooks"):
                if name not in parameters:
                    options.pop(name)
    return options


def _read_response_text(response: "Response") -> str:
    from requests.compat import chardet

    response.raise_for_status()
    final_url = getattr(response, "url", None)
    if isinstance(final_url, str) and not is_http_url(final_url):
        raise ValueError(f"Invalid final config URL: {final_url}")
    iter_content = getattr(response, "iter_content", None)
    if not callable(iter_content):
        text = response.text
        if not isinstance(text, str):
            raise ValueError("Config response does not contain text")
        _check_source_size(len(text))
        if not text.isascii():
            size = 0
            for offset in range(0, len(text), _READ_CHUNK_BYTES):
                size += len(text[offset : offset + _READ_CHUNK_BYTES].encode("utf-8"))
                _check_source_size(size)
        return text

    data = _bounded_bytes(iter_content(chunk_size=_READ_CHUNK_BYTES))
    if not data:
        return ""
    encoding = getattr(response, "encoding", None)
    if not encoding and chardet is not None:
        encoding = chardet.detect(data)["encoding"]
    try:
        return data.decode(encoding or "utf-8", errors="replace")
    except (LookupError, TypeError):
        return data.decode("utf-8", errors="replace")


def read_config_source(source: str | Path) -> ConfigSourceContent:
    suffix = config_source_suffix(source)
    value = str(source)
    if not is_http_url(value):
        try:
            text = _read_local_config(value)
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"Failed to read config from {value}: {exc}") from exc
        return ConfigSourceContent(text=text, suffix=suffix)

    import requests

    url = github_blob_url_to_raw_url(value)
    try:
        response = requests.get(url, **_config_fetch_options(requests.get))
        try:
            text = _read_response_text(response)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except requests.RequestException as exc:
        raise ValueError(f"Failed to fetch config from {value}: {exc}") from exc
    return ConfigSourceContent(text=text, suffix=suffix)


def load_config_source(source: str | Path) -> Any:
    content = read_config_source(source)
    if content.suffix in {".yaml", ".yml"}:
        return yaml.safe_load(content.text)
    if content.suffix == ".json":
        return json.loads(content.text)
    raise ValueError(f"Unsupported config file format: {content.suffix}")


def load_config_sources(
    sources: Iterable[str | Path],
    *,
    append_paths: frozenset[tuple[str, ...]] = frozenset(),
    exclusive_groups: dict[tuple[str, ...], tuple[frozenset[str], ...]] | None = None,
) -> dict[str, Any]:
    """Load and merge ordered config layers using the caller's merge rules."""
    config: dict[str, Any] = {}
    for source in sources:
        try:
            layer = load_config_source(source)
        except (ValueError, yaml.YAMLError, RecursionError) as exc:
            raise ValueError(f"Failed to load config from {source}: {exc}") from exc
        if not isinstance(layer, dict):
            raise ValueError(f"Config {source} must contain a mapping")
        try:
            config = merge_config(
                config,
                layer,
                append_paths=append_paths,
                exclusive_groups=exclusive_groups,
            )
        except ValueError as exc:
            raise ValueError(f"Failed to merge config from {source}: {exc}") from exc
    return config
