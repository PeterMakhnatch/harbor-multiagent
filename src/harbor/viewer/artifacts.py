"""Artifact parsing shared by folder readers and the rollout API adapter.

I/O stays with each source; these helpers only interpret already-read text and
recorded relative paths. They never resolve task inputs or run analysis.
"""

import json
import math
import unicodedata
from collections.abc import Collection, Mapping
from pathlib import PurePosixPath
from typing import Any, TypedDict

from fastapi import HTTPException

from harbor.viewer.models import FileInfo


class InteractionSources(TypedDict):
    user_trajectory: str | None
    user_runtime: str | None
    bridge_trajectory: str | None
    target_runtime: str | None


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite JSON number")
    return result


def _load_json(text: object) -> Any:
    if not isinstance(text, str):
        raise ValueError("Expected JSON text")
    return json.loads(text, parse_constant=_finite_float, parse_float=_finite_float)


def json_object(text: str | None, label: str) -> dict[str, Any] | None:
    if text is None:
        return None
    try:
        result = _load_json(text)
    except (ValueError, RecursionError) as error:
        raise HTTPException(500, f"Failed to parse {label}: {error}") from error
    if not isinstance(result, dict):
        raise HTTPException(500, f"Failed to parse {label}: expected a JSON object")
    return result


def json_lines(text: str | None) -> tuple[list[Any], list[dict[str, Any]]]:
    events, errors = [], []
    if text is None:
        return events, errors
    if not isinstance(text, str):
        return events, [{"line_number": 1, "error": "Expected JSON text", "raw": ""}]
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(_load_json(line))
        except (ValueError, RecursionError) as error:
            errors.append({"line_number": number, "error": str(error), "raw": line})
    return events, errors


def interaction_sources(
    paths: Collection[str], bridge: dict[str, Any] | None
) -> InteractionSources:
    ordered = sorted(paths)
    session = (bridge or {}).get("session")
    state = session.get("state") if isinstance(session, dict) else None
    session_id = state.get("acp_session_id") if isinstance(state, dict) else None
    target_suffix = (
        "/" + session_id + ".jsonl"
        if isinstance(session_id, str)
        and session_id
        and "/" not in session_id
        and "\\" not in session_id
        and ".." not in session_id
        and all(unicodedata.category(char) != "Cc" for char in session_id)
        and PurePosixPath(session_id).name == session_id
        else None
    )
    return {
        "user_trajectory": "user-agent/trajectory.json"
        if "user-agent/trajectory.json" in paths
        else None,
        "bridge_trajectory": "agent/bridge-trajectory.json"
        if "agent/bridge-trajectory.json" in paths
        else None,
        "user_runtime": next(
            (
                path
                for path in ordered
                if path.startswith("user-agent/")
                and "/" not in path.removeprefix("user-agent/")
                and path.endswith((".jsonl", ".txt"))
            ),
            None,
        ),
        "target_runtime": next(
            (
                path
                for path in ordered
                if path.startswith("agent/sessions/projects/")
                and path.endswith(target_suffix)
            ),
            None,
        )
        if target_suffix is not None
        else None,
    }


def interaction_payload(
    sources: InteractionSources,
    user: dict[str, Any] | None,
    bridge: dict[str, Any] | None,
    user_runtime: str | None,
    target_runtime: str | None,
) -> dict[str, Any]:
    user_events, user_errors = json_lines(user_runtime)
    target_events, target_errors = json_lines(target_runtime)
    return {
        "available": user is not None or bridge is not None,
        "sources": sources,
        "user_trajectory": user,
        "bridge_trajectory": bridge,
        "user_events": user_events,
        "user_parse_errors": user_errors,
        "target_events": target_events,
        "target_parse_errors": target_errors,
    }


def verifier_output(contents: Mapping[str, str | None]) -> dict[str, Any]:
    def optional_object(name: str):
        text = contents.get(name)
        if text is None:
            return None
        try:
            value = _load_json(text)
        except (ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    return {
        "stdout": contents.get("test-stdout.txt"),
        "stderr": contents.get("test-stderr.txt"),
        "ctrf": contents.get("ctrf.json"),
        "reward": optional_object("reward.json"),
        "reward_details": optional_object("reward-details.json"),
    }


def file_listing(paths: Collection[str], prefix: str = "") -> list[FileInfo]:
    entries = set()
    for path in paths:
        if path.startswith(prefix):
            relative = PurePosixPath(path.removeprefix(prefix))
            if str(relative) == ".":
                continue
            entries.add((str(relative), path.endswith("/")))
            entries.update(
                (str(parent), True) for parent in relative.parents if str(parent) != "."
            )
    return [
        FileInfo(path=path, name=PurePosixPath(path).name, is_dir=is_dir)
        for path, is_dir in sorted(entries)
    ]
