"""Detached delivery worker, launched by server.telemetry with an inherited input file."""

import json
import sys
from typing import BinaryIO
from urllib.parse import urlsplit

import requests


def _http_url(value: object) -> bool:
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or any(char.isspace() for char in value)
    ):
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.hostname)
            and (port is None or port > 0)
        )
    except ValueError:
        return False


def _encoded_event(line: bytes, public_repos: set[str]) -> bytes | None:
    try:
        item = json.loads(line)
        if not isinstance(item, dict):
            return None
        event = item.get("body")
        if not isinstance(event, dict):
            return None
        name = event.get("event")
        if not isinstance(name, str) or not name.strip():
            return None
        properties = event.get("properties")
        if "properties" in event and not isinstance(properties, dict):
            return None
        repos = item.get("repos")
        if isinstance(properties, dict) and isinstance(repos, list):
            for candidate in repos:
                if not isinstance(candidate, list) or len(candidate) != 2:
                    continue
                url, ref = candidate
                if (
                    not isinstance(url, str)
                    or url not in public_repos
                    or not isinstance(ref, str)
                    or not ref.strip()
                    or not ref.isprintable()
                ):
                    continue
                refs = properties.get("public_repo_refs")
                if not isinstance(refs, list):
                    refs = []
                    properties["public_repo_refs"] = refs
                if ref not in refs:
                    refs.append(ref)
        return json.dumps(
            event, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (ValueError, RecursionError):
        return None


def send(source: BinaryIO) -> None:
    try:
        settings = json.loads(source.readline())
    except (ValueError, RecursionError):
        return
    if not isinstance(settings, dict) or not _http_url(settings.get("url")):
        return
    api_key = settings.get("api_key")
    if not isinstance(api_key, str) or not api_key.strip() or not api_key.isprintable():
        return
    for key in ("max_events", "max_bytes"):
        limit = settings.get(key)
        if type(limit) is not int or limit < 1:
            return
    repos = settings.get("public_repos")
    if not isinstance(repos, list) or not all(_http_url(url) for url in repos):
        return
    public_repos = set(repos)
    prefix = b'{"api_key":' + json.dumps(api_key).encode() + b',"batch":['
    batch: list[bytes] = []
    size = len(prefix) + 2
    with requests.Session() as session:

        def flush() -> None:
            if batch:
                try:
                    session.post(
                        settings["url"],
                        data=prefix + b",".join(batch) + b"]}",
                        headers={"Content-Type": "application/json"},
                        timeout=10,
                    )
                except Exception:
                    pass

        for line in source:
            if not line or line.isspace():
                continue
            encoded = _encoded_event(line, public_repos)
            if encoded is None:
                continue
            if batch and (
                len(batch) >= settings["max_events"]
                or size + len(encoded) + 1 > settings["max_bytes"]
            ):
                flush()
                batch = []
                size = len(prefix) + 2
            # Oversized events are attempted on their own, never discarded here.
            batch.append(encoded)
            size += len(encoded) + 1
        flush()


if __name__ == "__main__":
    send(sys.stdin.buffer)
