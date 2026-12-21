import json
from unittest.mock import patch

import pytest

from harbor.agents.installed.openhands import OpenHands
from harbor.models.agent.context import AgentContext


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def counters(prompt, output, cache, cost):
    return {
        "accumulated_token_usage": {
            "prompt_tokens": prompt,
            "completion_tokens": output,
            "cache_read_tokens": cache,
        },
        "accumulated_cost": cost,
    }


def reply(content):
    return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def logs(tmp_path):
    path = tmp_path / "logs"
    path.mkdir()
    return path


@pytest.mark.parametrize("entry", ["sessions", "session", "events", "completions"])
def test_external_directory_is_not_used(logs, entry):
    session = logs / "sessions" / "trial"
    external = logs.parent / "external"
    target = {
        "sessions": session.parent,
        "session": session,
        "events": session / "events",
        "completions": logs / "completions",
    }[entry]
    external.mkdir()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(external, target_is_directory=True)
    put(session / "events/0.json", {"source": "agent", "message": "external event"})
    raw = entry == "completions"
    if raw:
        put(target / "a-1.json", {"response": reply("external completion")})
    agent = OpenHands(
        logs_dir=logs, trajectory_config={"raw_content": raw}, disable_tool_calls=raw
    )
    output = logs / "trajectory.json"
    output.write_text("stale")
    agent.populate_context_post_run(AgentContext())
    assert not output.exists()


@pytest.mark.parametrize(
    "setup",
    [
        "missing-session",
        "missing-events",
        "multiple",
        "empty-events",
        "bookkeeping",
        "empty-completions",
    ],
)
def test_unavailable_trajectory_removes_stale_file(logs, setup):
    session = logs / "sessions" / "first"
    if setup != "missing-session":
        session.mkdir(parents=True)
    if setup == "multiple":
        (session.parent / "second").mkdir()
    if setup in ("empty-events", "bookkeeping", "empty-completions"):
        (session / "events").mkdir()
    if setup == "bookkeeping":
        put(session / "events/0.json", {"source": "system", "message": None})
    raw = setup == "empty-completions"
    agent = OpenHands(
        logs_dir=logs, trajectory_config={"raw_content": raw}, disable_tool_calls=raw
    )
    output = logs / "trajectory.json"
    output.write_text("stale")
    if setup == "multiple":
        assert agent._get_session_dir() is None
    agent.populate_context_post_run(AgentContext())
    assert not output.exists()


def test_events_use_only_regular_contained_numeric_files(logs):
    session = logs / "sessions/trial"
    events = session / "events"
    outside = logs.parent / "external"
    bad = {
        "source": "agent",
        "message": "foreign",
        "args": {"openhands_version": "foreign"},
    }
    put(outside / "0.json", bad)
    put(events / "stray.json", bad)
    put(events / "-1.json", bad)
    (events / "1.json").symlink_to(outside / "0.json")
    (session.parent / "foreign").symlink_to(outside, target_is_directory=True)
    (events / "0.json").mkdir()
    put(events / "2.json", ["args"])
    put(events / "3.json", {"args": None})
    put(events / "4.json", {"args": ["agent_class"]})
    put(
        events / "5.json",
        {"args": {"openhands_version": "  ", "agent_class": 3, "tools": [{}, 1]}},
    )
    put(events / "6.json", {"args": {"openhands_version": 42, "tools": {}}})
    put(events / "10.json", {"source": "agent", "message": "second"})
    put(events / "7.json", {"source": "user", "message": "first"})
    agent = OpenHands(logs_dir=logs)
    assert agent._get_session_dir() == session
    assert agent._extract_version_and_metadata(events) == ("unknown", None, None)
    tools = [{"name": "run"}]
    put(
        events / "8.json",
        {
            "args": {
                "openhands_version": "1.2",
                "agent_class": "CodeAct",
                "tools": tools,
            }
        },
    )
    agent.populate_context_post_run(AgentContext())
    trajectory = json.loads((logs / "trajectory.json").read_text())
    assert [step["message"] for step in trajectory["steps"]] == ["first", "second"]
    assert trajectory["agent"] == {
        "name": "openhands",
        "version": "1.2",
        "extra": {"agent_class": "CodeAct"},
        "tool_definitions": tools,
    }


@pytest.mark.parametrize(
    ("source", "action", "message", "expected"),
    [
        (None, None, None, "system"),
        ([], None, "hi", "system"),
        ("unrecognized", None, "hi", "system"),
        ("agent", "system", "setup", "system"),
        ("environment", None, "hi", "system"),
        ("user", None, "Initializing workspace", "system"),
        ("user", None, 42, "user"),
    ],
)
@pytest.mark.parametrize("ts", [None, "", "---", 4, "2026-06-01T00:00:00Z"])
def test_effective_source_and_timestamp(logs, source, action, message, expected, ts):
    event = {
        "source": source,
        "action": action,
        "message": message,
        "timestamp": ts,
        "tool_call_metadata": {"tool_call_id": "x"},
        "llm_metrics": counters(4, 2, 1, 0.25),
        "observation": True,
        "cause": 1,
    }
    step = OpenHands(logs_dir=logs)._convert_event_to_step(event, 1)
    assert step.source == expected
    assert step.message == ("" if message is None else str(message))
    assert step.timestamp == (ts if ts == "2026-06-01T00:00:00Z" else None)
    assert step.tool_calls is step.observation is step.metrics is None


@pytest.mark.parametrize("metadata", [None, [], "malformed"])
@pytest.mark.parametrize("content", [None, 0, {"status": "ok"}])
def test_observation_without_tool_metadata(logs, metadata, content):
    event = {
        "source": "agent",
        "tool_call_metadata": metadata,
        "observation": "run",
        "cause": 0,
        "content": content,
    }
    step = OpenHands(logs_dir=logs)._convert_event_to_step(event, 1)
    assert step.tool_calls is None
    assert step.observation is not None
    (result,) = step.observation.results
    assert result.source_call_id is None
    assert result.content == ("" if content is None else str(content))


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        {"choices": None},
        {"choices": {}},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"message": "x"}]},
        {"choices": [{"message": {"tool_calls": {}}}]},
        {"choices": [{"message": {"tool_calls": [None]}}]},
        {"choices": [{"message": {"tool_calls": [{"function": []}]}}]},
    ],
)
def test_malformed_model_response_keeps_observation(logs, response):
    meta = {"tool_call_id": 3, "function_name": None, "model_response": response}
    event = {
        "source": "agent",
        "tool_call_metadata": meta,
        "observation": "run",
        "cause": 0,
    }
    step = OpenHands(logs_dir=logs)._convert_event_to_step(event, 1)
    assert step.tool_calls and step.tool_calls[0].arguments == {}
    assert isinstance(step.tool_calls[0].tool_call_id, str)
    assert isinstance(step.tool_calls[0].function_name, str)
    assert step.observation and step.observation.results[0].source_call_id is None


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (None, {}),
        ([], {}),
        ("[]", {}),
        ("garbage", {}),
        ('{"command":"pwd"}', {"command": "pwd"}),
        ({"x": 1}, {"x": 1}),
    ],
)
def test_tool_arguments_and_observation_merge(logs, args, expected):
    events = logs / "events"
    meta = {
        "tool_call_id": "t1",
        "function_name": "run",
        "model_response": {
            "choices": [
                {"message": {"tool_calls": [{"function": {"arguments": args}}]}}
            ]
        },
    }
    event = {"source": "agent", "tool_call_metadata": meta}
    put(events / "0.json", event)
    put(events / "1.json", {**event, "cause": 0, "observation": "run", "content": "ok"})
    trajectory = OpenHands(logs_dir=logs)._convert_events_to_trajectory(events)
    assert trajectory is not None
    (step,) = trajectory.steps
    assert step.tool_calls and step.tool_calls[0].arguments == expected
    assert step.observation and step.observation.results[0].source_call_id == "t1"


@pytest.mark.parametrize(
    "invalid",
    [True, False, -1, None, "12", float("nan"), float("inf"), -float("inf"), []],
)
def test_invalid_usage_is_not_reported(logs, invalid):
    agent = OpenHands(logs_dir=logs)
    events = logs / "events"
    event = {
        "source": "agent",
        "message": "event",
        "llm_metrics": counters(invalid, invalid, invalid, invalid),
    }
    put(events / "0.json", event)
    trajectory = agent._convert_events_to_trajectory(events)
    assert trajectory is not None and trajectory.final_metrics is None
    (step,) = trajectory.steps
    assert not step.metrics or not step.metrics.model_dump(exclude_none=True)
    completions = logs / "completions"
    usage = dict(
        event["llm_metrics"]["accumulated_token_usage"], cache_read_input_tokens=invalid
    )
    put(
        completions / "1.json",
        {"response": {**reply("ok"), "usage": usage}, "cost": invalid},
    )
    trajectory = agent._convert_completions_to_trajectory(completions, events)
    assert trajectory is not None
    (step,) = trajectory.steps
    assert not step.metrics or not step.metrics.model_dump(exclude_none=True)
    assert not trajectory.final_metrics or not trajectory.final_metrics.model_dump(
        exclude_none=True
    )


def test_high_water_marks_and_last_usable_totals(logs):
    events = logs / "events"
    snapshots = [
        counters(20, 5, 10, 1),
        counters(None, 4, 2, None),
        counters(26, 7, 12, 1.5),
        {},
        None,
        {"accumulated_token_usage": "bad", "accumulated_cost": True},
    ]
    for i, metrics in enumerate(snapshots):
        put(
            events / f"{i}.json",
            {"source": "agent", "message": str(i), "llm_metrics": metrics},
        )
    trajectory = OpenHands(logs_dir=logs)._convert_events_to_trajectory(events)
    assert trajectory and trajectory.final_metrics
    assert trajectory.final_metrics.model_dump(exclude_none=True) == {
        "total_prompt_tokens": 26,
        "total_completion_tokens": 7,
        "total_cached_tokens": 12,
        "total_cost_usd": 1.5,
    }
    middle, last = (trajectory.steps[i].metrics for i in (1, 2))
    assert not middle or not middle.model_dump(exclude_none=True)
    assert last and last.model_dump(exclude_none=True) == {
        "prompt_tokens": 6,
        "completion_tokens": 2,
        "cached_tokens": 2,
        "cost_usd": 0.5,
    }


@pytest.mark.parametrize(
    "timestamp", [None, True, "0", float("inf"), float("nan"), 10**400, 1e80, 0]
)
def test_completion_timestamp_and_cost_range(logs, timestamp):
    completions = logs / "completions"
    put(
        completions / "0.json",
        {"timestamp": timestamp, "response": reply("ok"), "cost": 10**400},
    )
    trajectory = OpenHands(logs_dir=logs)._convert_completions_to_trajectory(
        completions, logs / "events"
    )
    assert trajectory
    (step,) = trajectory.steps
    assert step.timestamp == (
        "1970-01-01T00:00:00+00:00"
        if type(timestamp) is int and timestamp == 0
        else None
    )
    assert not step.metrics or step.metrics.cost_usd is None


@pytest.mark.parametrize("kwargs", [None, ["tools"], "tools", {"tools": []}])
def test_raw_completion_order_content_and_usage(logs, kwargs):
    events = logs / "sessions/trial/events"
    put(
        events / "0.json",
        {"args": {"tools": [{"name": "run"}], "openhands_version": "1"}},
    )
    files = logs / "completions"
    put(files / "z-2.json", {"response": reply("last"), "fncall_messages": "bad"})
    put(
        files / "s-inf.json",
        {
            "fncall_messages": [
                None,
                {"role": "tool", "content": [None, {"text": "obs"}]},
                3,
            ],
            "response": {**reply("second"), "usage": {"cache_read_tokens": 3}},
            "cost": 2,
        },
    )
    put(
        files / "r-nan.json",
        {
            "kwargs": kwargs,
            "messages": [
                None,
                {"role": "system", "content": "system"},
                {"role": "user", "content": [None, {"text": 0}, {"text": "user"}]},
            ],
            "response": {
                **reply(["junk", {"text": "a"}, {"text": "b"}]),
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 6,
                    "cache_read_tokens": True,
                    "cache_read_input_tokens": 2,
                },
            },
            "cost": 0.5,
        },
    )
    put(files / "a-0.json", ["kwargs"])
    foreign = logs.parent / "foreign.json"
    put(foreign, {"response": reply("external"), "cost": 1000})
    (files / "b-0.json").symlink_to(foreign)
    agent = OpenHands(
        logs_dir=logs, trajectory_config={"raw_content": True}, disable_tool_calls=True
    )
    context = AgentContext()
    agent.populate_context_post_run(context)
    trajectory = json.loads((logs / "trajectory.json").read_text())
    assert [s["message"] for s in trajectory["steps"]] == [
        "system",
        "user",
        "ab",
        "second",
        "last",
    ]
    assert trajectory["agent"].get("tool_definitions") == (
        [{"name": "run"}] if isinstance(kwargs, dict) else None
    )
    assert trajectory["steps"][2]["observation"]["results"] == [{"content": "obs"}]
    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
        context.cost_usd,
    ) == (10, 6, 5, 2.5)


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        {"choices": "x"},
        {"choices": [1]},
        {"choices": [{"message": None}], "usage": []},
        {"choices": [], "usage": {"prompt_tokens": 1.5}},
    ],
)
def test_malformed_completion_without_steps_or_usage(logs, response):
    files = logs / "completions"
    put(files / "1.json", {"response": response, "messages": "invalid", "kwargs": None})
    put(files / "2.json", {"fncall_messages": {"role": "tool"}})
    assert (
        OpenHands(logs_dir=logs)._convert_completions_to_trajectory(
            files, logs / "events"
        )
        is None
    )


def test_fractional_event_tokens_and_zero_cost_do_not_create_final_metrics(logs):
    events = logs / "events"
    put(
        events / "0.json",
        {"source": "agent", "message": "ok", "llm_metrics": counters(1.5, 0, 0, 0)},
    )
    trajectory = OpenHands(logs_dir=logs)._convert_events_to_trajectory(events)
    assert trajectory and trajectory.final_metrics is None
    assert (
        trajectory.steps[0].metrics
        and trajectory.steps[0].metrics.prompt_tokens is None
    )


def test_metrics_only_completion_keeps_valid_usage(logs):
    files = logs / "completions"
    put(
        files / "1.json",
        {
            "response": {"usage": {"prompt_tokens": 8, "completion_tokens": 2.5}},
            "cost": 0.1,
        },
    )
    trajectory = OpenHands(logs_dir=logs)._convert_completions_to_trajectory(
        files, logs / "events"
    )
    assert trajectory and trajectory.final_metrics
    assert trajectory.final_metrics.model_dump(exclude_none=True) == {
        "total_prompt_tokens": 8,
        "total_cost_usd": 0.1,
    }


@pytest.mark.parametrize("valid", [False, True])
def test_output_symlink_never_writes_or_unlinks_outside(logs, valid):
    foreign = logs.parent / "foreign.json"
    foreign.write_text("untouched")
    output = logs / "trajectory.json"
    output.symlink_to(foreign)
    if valid:
        put(
            logs / "sessions/s/events/0.json",
            {
                "source": "agent",
                "message": "ok",
                "llm_metrics": {"accumulated_cost": 0.25},
            },
        )
    context = AgentContext()
    OpenHands(logs_dir=logs).populate_context_post_run(context)
    assert output.is_symlink() and foreign.read_text() == "untouched"
    assert context.cost_usd == (0.25 if valid else None)
    assert (
        context.n_input_tokens
        is context.n_output_tokens
        is context.n_cache_tokens
        is None
    )


def test_write_error_preserves_partial_context_metrics(logs):
    put(
        logs / "sessions/s/events/0.json",
        {
            "source": "agent",
            "message": "ok",
            "llm_metrics": counters(7, None, None, 0.25),
        },
    )
    context = AgentContext(n_cache_tokens=100, n_output_tokens=100)
    with patch("json.dump", side_effect=OSError("disk full")) as failed_write:
        OpenHands(logs_dir=logs).populate_context_post_run(context)
    failed_write.assert_called_once()
    assert context.n_input_tokens == 7 and context.cost_usd == 0.25
    assert context.n_output_tokens is context.n_cache_tokens is None
