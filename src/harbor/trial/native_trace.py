import importlib
import json
import os
import tempfile
from pathlib import Path, PurePosixPath

from harbor.models.trial.config import Participant
from harbor.models.trial.result import SeatTraceStatus
from harbor.utils.path_filter import filter_paths_by_patterns

OUTPUT = "trajectory.atif.jsonl"


def _check_tree(directory: Path) -> None:
    pending = [directory]
    count = 0
    size = 0
    while pending:
        folder = pending.pop()
        for path in folder.iterdir():
            count += 1
            if count > 4096 or path.is_symlink():
                raise ValueError("Unsupported session tree")
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                size += path.stat().st_size
                if size > 256 * 1024 * 1024:
                    raise ValueError("Session data exceeds 256 MiB")
            else:
                raise ValueError("Expected regular session files")


def _check_header(path: Path) -> None:
    with path.open("rb") as stream:
        line = stream.readline(32 * 1024 * 1024 + 1)
    if len(line) > 32 * 1024 * 1024:
        raise ValueError("Oversized ATIF header")
    record = json.loads(line)
    meta = record.get("meta", {})
    if (
        record.get("type") != "meta"
        or meta.get("document_type") != "trajectories"
        or not meta.get("schema_version", "").startswith("ATIF-v2.")
    ):
        raise ValueError("Expected a consolidated ATIF v2 trajectory")


def save_native_trace(
    agent_name: str,
    remote: PurePosixPath | None,
    logs: Path,
    participant: Participant,
) -> SeatTraceStatus:
    if not filter_paths_by_patterns(
        [OUTPUT], include=participant.include_logs, exclude=participant.exclude_logs
    ):
        return "filtered"
    if logs.is_symlink():
        return "missing"
    output = logs / OUTPUT
    if output.exists() or output.is_symlink():
        return "already_present"
    if remote is None or remote.name in ("", ".", ".."):
        return "unsupported"
    sessions = logs / remote.name
    if sessions.is_symlink() or not sessions.is_dir():
        return "missing"
    try:
        adapters = importlib.import_module("atif.adapters")
    except ModuleNotFoundError as error:
        if error.name in ("atif", "atif.adapters"):
            return "adapter_missing"
        raise
    if agent_name not in {adapter.format for adapter in adapters.list_adapters()}:
        return "unsupported"
    _check_tree(sessions)
    roots = [
        entry.path
        for entry in adapters.discover_sessions(agent_name, roots=(sessions,))
        if entry.path is not None and not entry.parent_session_id
    ]
    if len(roots) != 1:
        return "ambiguous" if roots else "missing"
    source = Path(roots[0]).resolve(strict=True)
    if not source.is_relative_to(sessions.resolve()) or not source.is_file():
        raise ValueError("Expected one local session")
    with tempfile.TemporaryDirectory(dir=logs) as tmp:
        events = Path(tmp) / "trajectory.atif-e.jsonl"
        ready = Path(tmp) / OUTPUT
        adapters.convert(source, events, from_format=agent_name, to_format="atif-e@2.0")
        adapters.convert(events, ready, from_format="atif-e@2.0")
        _check_header(ready)
        try:
            os.link(ready, output)
        except FileExistsError:
            return "already_present"
    return "written"
