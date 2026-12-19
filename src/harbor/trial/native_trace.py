import importlib
import json
import os
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import NamedTuple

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


class _ChildLink(NamedTuple):
    session: str
    trajectory: str
    action: str


def _claude_links(path: Path) -> tuple[dict[str, _ChildLink | None], set[str], bool]:
    """Match direct delegations by name only. Never turn a log field into a path."""
    links: dict[str, _ChildLink | None] = {}
    present: set[str] = set()
    partial = False
    with path.open("rb") as stream:
        for line in stream:
            record = json.loads(line)
            if record["type"] == "trajectory":
                present.add(record["trajectory_id"])
            if record["type"] != "step":
                continue
            for action in record["step"].get("actions", []):
                canonical = action.get("canonical") or {}
                if canonical.get("type") != "subagent":
                    continue
                session = record.get("session_id")
                child = (canonical.get("subagent") or {}).get("trajectory_id")
                action_id = action.get("action_id")
                prefix = f"{session}#sub-"
                if (
                    not session
                    or record["trajectory_id"] != session
                    or not action_id
                    or not child
                    or not child.startswith(prefix)
                    or child == prefix
                ):
                    partial = True
                    continue
                name = f"agent-{child.removeprefix(prefix)}.jsonl"
                link = _ChildLink(session, child, action_id)
                if name in links and links[name] != link:
                    links[name] = None
                    partial = True
                else:
                    links[name] = link
    return links, present, partial


def _append_child(
    adapters: ModuleType, path: Path, link: _ChildLink, events: Path
) -> None:
    """Stage one whole child. A malformed tail must not leak a partial turn."""
    with path.open("rb") as native:
        for line in native:
            if not line.strip():
                continue
            entry = json.loads(line)
            if (
                not isinstance(entry, dict)
                or entry.get("sessionId", link.session) != link.session
                or (
                    "agentId" in entry
                    and f"{link.session}#sub-{entry['agentId']}" != link.trajectory
                )
            ):
                raise ValueError("Inconsistent Claude child transcript")
    linked = answered = False
    with tempfile.TemporaryFile(dir=events.parent) as staged:
        for record in adapters.iter_events(path, from_format="claude-code"):
            if (
                record.get("type") != "event"
                or record.get("session_id") != link.session
                or record.get("trajectory_id") != link.trajectory
            ):
                raise ValueError("Unexpected Claude child identity")
            event = record["event"]
            patch = event.get("trajectory") or {}
            if "parent_trajectory_id" in patch:
                if (
                    patch["parent_trajectory_id"] != link.session
                    or patch.get("parent_reason") != "subagent"
                    or patch.get("parent_action_id", link.action) != link.action
                ):
                    raise ValueError("Inconsistent Claude parent link")
                patch["parent_action_id"] = link.action
                linked = True
            answered |= (event.get("step") or {}).get("source") == "agent"
            staged.write(json.dumps(record, allow_nan=False).encode() + b"\n")
        if not linked or not answered:
            raise ValueError("Incomplete Claude child transcript")
        staged.seek(0)
        with events.open("ab") as combined:
            shutil.copyfileobj(staged, combined)


def _include_claude_children(
    adapters: ModuleType, source: Path, events: Path, ready: Path
) -> tuple[Path, bool]:
    """Use the SDK to fold linked children, preserving the valid root on failure."""
    links, present, partial = _claude_links(ready)
    directory = source.parent / source.stem / "subagents"
    files = {path.name: path for path in directory.glob("*.jsonl")}
    partial |= files.keys() != links.keys()
    added: set[str] = set()
    for index, name in enumerate(sorted(files.keys() & links.keys())):
        link = links[name]
        if link is None or link.trajectory in present:
            continue
        if index >= 64:
            partial = True
            break
        try:
            _append_child(adapters, files[name], link, events)
        except Exception:
            partial = True
            continue
        added.add(link.trajectory)
    if not added:
        return ready, partial
    merged = ready.with_name("with-children.atif.jsonl")
    adapters.convert(events, merged, from_format="atif-e@2.0")
    _check_header(merged)
    merged_links, merged_ids, incomplete = _claude_links(merged)
    if merged_ids != present | added or merged_links != links:
        return ready, True
    return merged, partial or incomplete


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
        partial = False
        if agent_name == "claude-code":
            try:
                ready, partial = _include_claude_children(
                    adapters, source, events, ready
                )
            except Exception:
                partial = True
        try:
            os.link(ready, output)
        except FileExistsError:
            return "already_present"
    return "written_partial" if partial else "written"
