import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from harbor.agents.installed.goose import Goose
from harbor.models.agent.context import AgentContext


def message(*content, role="assistant", id="m1"):
    return {"type": "message", "message": {"id": id, "role": role, "content": content}}


def text(value):
    return {"type": "text", "text": value}


def stream(*events):
    return "\n".join(map(json.dumps, events))


def populate(logs):
    context = AgentContext()
    Goose(logs_dir=logs).populate_context_post_run(context)
    return context


def trajectory(logs):
    return json.loads((logs / "trajectory.json").read_text(encoding="utf-8"))


USAGE = {
    "input_tokens": 20,
    "output_tokens": 8,
    "total_tokens": 28,
    "cache_read_input_tokens": 9,
    "cache_write_input_tokens": 3,
    "cost_usd": 0.125,
}


def test_log_symlink_must_stay_in_logs(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "logs-other"
    outside.write_text(stream(message(text("outside")), {"type": "complete", **USAGE}))
    (logs / "goose.txt").symlink_to(outside)

    assert populate(logs).is_empty()
    assert not (logs / "trajectory.json").exists()


def test_trajectory_replaces_symlink_without_changing_target(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    target = tmp_path / "outside"
    target.write_text("keep")
    output = logs / "trajectory.json"
    output.symlink_to(target)
    (logs / "session").write_bytes(b"Current run: \xff")
    (logs / "goose.txt").symlink_to("session")

    populate(logs)

    assert target.read_text() == "keep"
    assert not output.is_symlink()
    assert trajectory(logs)["steps"][0]["message"] == "Current run: \ufffd"


@pytest.mark.parametrize("state", ["missing", "unreadable", "empty"])
def test_no_session_removes_stale_trajectory(tmp_path, state):
    output = tmp_path / "trajectory.json"
    output.write_text("old trajectory")
    session = tmp_path / "goose.txt"
    if state != "missing":
        session.write_text("unreadable session" if state == "unreadable" else "")

    if state == "unreadable":
        with patch.object(Path, "read_text", side_effect=PermissionError):
            context = populate(tmp_path)
    else:
        context = populate(tmp_path)

    assert not output.exists()
    assert context.is_empty()


def test_chunked_tool_turn_and_complete_usage(tmp_path):
    call = {"name": "read", "arguments": {"path": "notes"}}
    response = {"content": [text("first"), text("second")]}
    (tmp_path / "goose.txt").write_text(
        stream(
            message(text("Read notes"), role="user", id="prompt"),
            message({"type": "thinking", "thinking": "Check."}, text("Reading")),
            message(
                text(" notes"),
                {"type": "toolRequest", "id": "t1", "toolCall": {"value": call}},
            ),
            message(
                {"type": "toolResponse", "id": "t1", "toolResult": {"value": response}},
                role="user",
                id="result",
            ),
            message(text("Done"), id="m2"),
            {"type": "complete", **USAGE},
        )
    )

    context = populate(tmp_path)
    data = trajectory(tmp_path)
    prompt, step, final = data["steps"]
    assert (prompt["source"], prompt["message"]) == ("user", "Read notes")
    assert (step["source"], step["message"], step["reasoning_content"]) == (
        "agent",
        "Reading notes",
        "Check.",
    )
    assert step["tool_calls"] == [
        {"tool_call_id": "t1", "function_name": "read", "arguments": {"path": "notes"}}
    ]
    assert step["observation"]["results"] == [
        {"source_call_id": "t1", "content": "first\nsecond"}
    ]
    assert final["message"] == "Done" and "observation" not in final
    assert data["final_metrics"] == {
        "total_steps": 3,
        "total_prompt_tokens": 20,
        "total_completion_tokens": 8,
        "total_cached_tokens": 9,
        "total_cost_usd": 0.125,
        "extra": {"total_tokens": 28, "cache_write_tokens": 3},
    }
    assert context == AgentContext(
        n_input_tokens=20, n_output_tokens=8, n_cache_tokens=9, cost_usd=0.125
    )


def test_legacy_total_only(tmp_path):
    (tmp_path / "goose.txt").write_text(
        stream(message(text("done")), {"type": "complete", "total_tokens": 7})
    )

    assert populate(tmp_path) == AgentContext(n_input_tokens=7)
    assert trajectory(tmp_path)["final_metrics"] == {
        "total_steps": 1,
        "total_prompt_tokens": 7,
        "extra": {"total_tokens": 7},
    }


def test_context_survives_output_directory(tmp_path):
    output = tmp_path / "trajectory.json"
    output.mkdir()
    (tmp_path / "goose.txt").write_text(
        stream(message(text("done")), {"type": "complete", **USAGE})
    )

    assert populate(tmp_path) == AgentContext(
        n_input_tokens=20, n_output_tokens=8, n_cache_tokens=9, cost_usd=0.125
    )
    assert output.is_dir()


def test_parser_accepts_only_objects_and_recovers_after_bad_lines():
    valid = {"type": "complete", "total_tokens": 7}
    depth = sys.getrecursionlimit() + 1
    mixed = "\n".join(
        [
            "not JSON",
            "[" * depth + "]" * depth,
            stream(42, [1, 2], "text", False, None, valid),
        ]
    )
    assert Goose._parse_goose_stream_json(mixed) == [valid]


def test_malformed_chunks_do_not_discard_valid_siblings(tmp_path):
    result_content = [
        None,
        text(4),
        {"type": "image", "text": "ignore"},
        {"type": "text"},
        text("observed"),
    ]
    (tmp_path / "goose.txt").write_text(
        stream(
            42,
            [1, 2],
            {"type": "message", "message": False},
            {
                "type": "message",
                "message": {"id": "m1", "role": "assistant", "content": 7},
            },
            message(text("bad role"), role={}, id="bad"),
            message(
                7,
                {"type": "text"},
                text(["bad"]),
                {"type": "thinking", "thinking": 2, "text": "fallback"},
                {"type": "thinking", "text": []},
                {"type": "toolRequest", "toolCall": False},
                {"type": "toolRequest", "toolCall": {"value": []}},
                {
                    "type": "toolRequest",
                    "id": [],
                    "toolCall": {"value": {"name": 8, "arguments": '{"k": 1}'}},
                },
                text("kept"),
                id=[],
            ),
            message(
                {"type": "toolResponse", "toolResult": 2},
                {"type": "toolResponse", "toolResult": {"value": None}},
                {"type": "toolResponse", "toolResult": {"value": {"content": True}}},
                {
                    "type": "toolResponse",
                    "id": 2,
                    "toolResult": {"value": {"content": result_content}},
                },
                role="user",
                id="result",
            ),
            {
                "type": "message",
                "message": {"role": "assistant", "content": [text("next")]},
            },
        )
    )

    populate(tmp_path)
    first, second = trajectory(tmp_path)["steps"]
    assert first["message"] == "kept" and second["message"] == "next"
    assert first["reasoning_content"] == "fallback"
    (call,) = first["tool_calls"]
    assert isinstance(call["tool_call_id"], str) and len(call["tool_call_id"]) == 8
    assert call["function_name"] == "unknown"
    assert call["arguments"] == {"k": 1}
    assert first["observation"]["results"] == [{}, {"content": "observed"}]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({}, {}),
        ({"arguments": [1]}, {"raw": [1]}),
        ({"arguments": "[1]"}, {"raw": [1]}),
        ({"arguments": "not JSON"}, {"raw": "not JSON"}),
    ],
)
def test_incomplete_tool_request_keeps_arguments(tmp_path, value, expected):
    (tmp_path / "goose.txt").write_text(
        stream(message({"type": "toolRequest", "toolCall": {"value": value}}))
    )

    populate(tmp_path)
    (call,) = trajectory(tmp_path)["steps"][0]["tool_calls"]
    assert call["arguments"] == expected
    assert call["function_name"] == "unknown"
    assert len(call["tool_call_id"]) == 8


@pytest.mark.parametrize(
    "value", [True, False, -1, "2", float("nan"), float("inf"), -float("inf"), 1.5, 0]
)
def test_usage_validation_in_trajectory_and_context(tmp_path, value):
    complete = {"type": "complete", **dict.fromkeys(USAGE, value)}
    (tmp_path / "goose.txt").write_text(stream(message(text("done")), complete))
    context = populate(tmp_path)
    metrics = trajectory(tmp_path)["final_metrics"]

    if type(value) is int and value == 0:
        assert context == AgentContext(
            n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0, cost_usd=0.0
        )
        assert metrics["extra"] == {"total_tokens": 0, "cache_write_tokens": 0}
    elif value == 1.5:
        assert context == AgentContext(cost_usd=1.5)
        assert metrics == {"total_steps": 1, "total_cost_usd": 1.5}
    else:
        assert context.is_empty()
        assert metrics == {"total_steps": 1}


def test_unrepresentable_cost_does_not_discard_valid_usage(tmp_path):
    complete = {"type": "complete", **USAGE, "cost_usd": 10**400, "total_tokens": -1}
    (tmp_path / "goose.txt").write_text(stream(message(text("done")), complete))

    assert populate(tmp_path) == AgentContext(
        n_input_tokens=20, n_output_tokens=8, n_cache_tokens=9
    )
    assert trajectory(tmp_path)["final_metrics"]["extra"] == {"cache_write_tokens": 3}
