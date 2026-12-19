import json
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from harbor.models.trial.config import Participant
from harbor.trial import native_trace


def _link(child: str, call: str) -> dict:
    return {
        "action_id": call,
        "canonical": {
            "type": "subagent",
            "subagent": {"trajectory_id": f"root#sub-{child}"},
        },
    }


def _events(child: str, fault: str):
    envelope = {
        "type": "event",
        "session_id": "root",
        "trajectory_id": f"root#sub-{child}",
    }
    parent = "other" if fault == "wrong-parent" else "root"
    patch = {"parent_reason": "subagent", "parent_trajectory_id": parent}
    yield {**envelope, "event": {"trajectory": patch}}
    if fault == "truncated":
        return
    step = {"source": "agent", "metrics": {"input_tokens": 50}}
    if fault == "nested":
        step["actions"] = [_link("third", "call-3")]
    yield {**envelope, "event": {"step": step}}
    if fault == "late-error":
        raise ValueError("interrupted conversion")


def _consolidate(events: Path, result: Path, links: list, fault: str):
    rows = [
        {
            "type": "meta",
            "meta": {"document_type": "trajectories", "schema_version": "ATIF-v2.0"},
        },
        {"type": "trajectory", "trajectory_id": "root"},
        {
            "type": "step",
            "session_id": "root",
            "trajectory_id": "root",
            "step": {"actions": links},
        },
    ]
    for line in events.read_text().splitlines()[1:]:
        if fault == "merge-error":
            raise ValueError("failed to consolidate")
        record = json.loads(line)
        event = record.pop("event")
        if fault == "dropped" and record["trajectory_id"].endswith("-second"):
            continue
        rows.append({**record, **event, "type": next(iter(event))})
    result.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.mark.parametrize(
    ("fault", "expected", "status"),
    [
        ("none", ("first", "second"), "written"),
        ("repeat", ("first", "second"), "written"),
        ("orphan", ("first", "second"), "written_partial"),
        ("nested", ("first", "second"), "written_partial"),
        ("missing", ("first",), "written_partial"),
        ("malformed", ("first",), "written_partial"),
        ("wrong-session", ("first",), "written_partial"),
        ("wrong-parent", ("first",), "written_partial"),
        ("conflicting-id", ("first",), "written_partial"),
        ("truncated", ("first",), "written_partial"),
        ("late-error", ("first",), "written_partial"),
        ("merge-error", (), "written_partial"),
        ("dropped", (), "written_partial"),
    ],
)
def test_direct_claude_children(
    tmp_path: Path, monkeypatch, fault: str, expected: tuple[str, ...], status: str
):
    logs = tmp_path / "seats" / "reviewer" / "agent"
    source = logs / "sessions" / "projects" / "-app" / "root.jsonl"
    children = source.parent / source.stem / "subagents"
    children.mkdir(parents=True)
    source.write_text("root")
    (logs / "trajectory.json").write_text("v1")
    sibling = tmp_path / "seats" / "second" / "agent"
    sibling.mkdir(parents=True)
    (sibling / "trajectory.json").write_text("other seat")
    links = [_link("first", "call-1"), _link("second", "call-2")]
    if fault in ("repeat", "conflicting-id"):
        links.append(_link("second", "call-2" if fault == "repeat" else "call-3"))
    for child in ("first", "second", "orphan"):
        if child == "second" and fault == "missing":
            continue
        if child == "orphan" and fault != "orphan":
            continue
        issue = fault if child == "second" else "none"
        session = "other" if issue == "wrong-session" else "root"
        body = json.dumps({"sessionId": session, "agentId": child})
        if issue == "malformed":
            body += "\n{"
        (children / f"agent-{child}.jsonl").write_text(body)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    converted = []

    def convert(path, result, *, from_format, to_format=None):
        if from_format == "claude-code":
            assert path == source and to_format == "atif-e@2.0"
            result.write_text("events\n")
        else:
            _consolidate(path, result, links, fault)

    def iter_events(path, *, from_format):
        assert from_format == "claude-code"
        child = path.stem.removeprefix("agent-")
        converted.append(child)
        return _events(child, fault if child == "second" else "none")

    adapters = SimpleNamespace(
        list_adapters=lambda: [SimpleNamespace(format="claude-code")],
        discover_sessions=lambda *args, **kwargs: [
            SimpleNamespace(path=source, parent_session_id=None)
        ],
        convert=convert,
        iter_events=iter_events,
    )
    monkeypatch.setattr(
        native_trace, "importlib", SimpleNamespace(import_module=lambda name: adapters)
    )
    participant = Participant(seat="reviewer", name="claude-code", native_atif_v2=True)
    result = native_trace.save_native_trace(
        "claude-code", PurePosixPath("/logs/agent/sessions"), logs, participant
    )
    assert result == status
    assert "orphan" not in converted and len(converted) == len(set(converted))
    output = logs / native_trace.OUTPUT
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [r["trajectory_id"] for r in rows if r["type"] == "trajectory"] == [
        "root",
        *(f"root#sub-{child}" for child in expected),
    ]
    assert [r["trajectory"]["parent_action_id"] for r in rows if "trajectory" in r] == [
        f"call-{i}" for i in range(1, len(expected) + 1)
    ]
    assert sum("metrics" in r.get("step", {}) for r in rows) == len(expected)
    assert {
        p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p != output
    } == before
