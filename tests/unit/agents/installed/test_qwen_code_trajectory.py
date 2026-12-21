"""Unit tests for Qwen Code ATIF trajectory conversion."""

import json
from pathlib import Path

import pytest

from harbor.agents.installed.qwen_code import QwenCode
from harbor.models.agent.context import AgentContext


def _write_jsonl(path: Path, events: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(event) for event in events) + "\n")


def _user_event(
    text: str,
    *,
    session_id: str = "session-1",
    timestamp: str = "2026-01-01T00:00:00Z",
    **extra,
) -> dict:
    return {
        "uuid": f"user-{timestamp}",
        "parentUuid": None,
        "sessionId": session_id,
        "timestamp": timestamp,
        "type": "user",
        "version": "0.19.11",
        "message": {"role": "user", "parts": [{"text": text}]},
        **extra,
    }


def _assistant_event(
    parts: list,
    *,
    session_id: str = "session-1",
    timestamp: str = "2026-01-01T00:00:01Z",
    **extra,
) -> dict:
    return {
        "uuid": f"assistant-{timestamp}",
        "parentUuid": None,
        "sessionId": session_id,
        "timestamp": timestamp,
        "type": "assistant",
        "version": "0.19.11",
        "model": "qwen3-coder-plus",
        "message": {"role": "model", "parts": parts},
        **extra,
    }


def _tool_result_event(
    call_id: str | int,
    output: object,
    *,
    session_id: str = "session-1",
    timestamp: str = "2026-01-01T00:00:02Z",
    **extra,
) -> dict:
    return {
        "uuid": f"tool-{timestamp}",
        "parentUuid": None,
        "sessionId": session_id,
        "timestamp": timestamp,
        "type": "tool_result",
        "version": "0.19.11",
        "message": {
            "role": "user",
            "parts": [
                {
                    "functionResponse": {
                        "id": call_id,
                        "name": "agent",
                        "response": {"output": output},
                    }
                }
            ],
        },
        **extra,
    }


def _write_subagent(
    project_dir: Path,
    *,
    session_id: str,
    agent_id: str,
    agent_name: str,
    parent_agent_id: str | None,
    events: list[dict],
) -> Path:
    transcript_path = project_dir / "subagents" / session_id / f"agent-{agent_id}.jsonl"
    _write_jsonl(transcript_path, events)
    transcript_path.with_suffix(".meta.json").write_text(
        json.dumps(
            {
                "agentId": agent_id,
                "agentType": agent_name,
                "parentSessionId": session_id,
                "parentAgentId": parent_agent_id,
                "status": "completed",
            }
        )
    )
    return transcript_path


def test_separates_thought_parts_from_visible_message(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    events = [
        _user_event("Inspect the repository."),
        _assistant_event(
            [
                {"text": "I should inspect the files first.", "thought": True},
                {"text": "I will inspect the repository."},
            ]
        ),
    ]

    trajectory = agent._convert_events_to_trajectory(events)

    assert trajectory is not None
    assert trajectory.schema_version == "ATIF-v1.7"
    assistant_step = trajectory.steps[1]
    assert assistant_step.message == "I will inspect the repository."
    assert assistant_step.reasoning_content == "I should inspect the files first."
    assert "I should inspect" not in assistant_step.message


def test_selects_chat_transcript_instead_of_subagent_or_workflow_jsonl(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    chat_path = project_dir / "chats" / "session-1.jsonl"
    _write_jsonl(chat_path, [_user_event("Main session")])
    _write_jsonl(
        project_dir / "subagents" / "session-1" / "agent-Explore-call_1.jsonl",
        [
            _user_event(
                "Subagent",
                timestamp="2030-01-01T00:00:00Z",
                agentId="Explore-call_1",
                agentName="Explore",
                isSidechain=True,
            )
        ],
    )
    _write_jsonl(
        project_dir / "workflows" / "workflow-1" / "journal.jsonl",
        [{"timestamp": "2040-01-01T00:00:00Z", "type": "workflow"}],
    )

    assert agent._find_session_jsonl() == chat_path


def test_embeds_subagent_trajectory_and_links_parent_tool_result(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    call_id = "call_parent"
    subagent_id = f"Explore-{call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate repository exploration."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": call_id,
                        "name": "agent",
                        "args": {
                            "subagent_type": "Explore",
                            "prompt": "Inspect the repository",
                        },
                    }
                }
            ]
        ),
        _tool_result_event(call_id, "Exploration completed."),
    ]
    _write_jsonl(chat_path, main_events)
    subagent_fields = {
        "agentId": subagent_id,
        "agentName": "Explore",
        "isSidechain": True,
    }
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=subagent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event("Inspect the repository.", **subagent_fields),
            _assistant_event(
                [
                    {"text": "First inspect files.", "thought": True},
                    {"text": "The repository contains Python sources."},
                ],
                **subagent_fields,
            ),
        ],
    )

    main_trajectory = agent._convert_events_to_trajectory(main_events)
    assert main_trajectory is not None
    trajectory = agent._embed_subagent_trajectories(main_trajectory, chat_path)

    assert trajectory.schema_version == "ATIF-v1.7"
    assert trajectory.subagent_trajectories is not None
    assert len(trajectory.subagent_trajectories) == 1
    subagent = trajectory.subagent_trajectories[0]
    assert subagent.trajectory_id == subagent_id
    assert subagent.session_id == session_id
    assert subagent.agent.extra == {
        "subagent_id": subagent_id,
        "subagent_name": "Explore",
        "parent_agent_id": None,
    }
    assert subagent.steps[1].reasoning_content == "First inspect files."
    assert subagent.steps[1].message == "The repository contains Python sources."

    parent_step = trajectory.steps[1]
    assert parent_step.observation is not None
    result = parent_step.observation.results[0]
    assert result.source_call_id == call_id
    assert result.subagent_trajectory_ref is not None
    assert result.subagent_trajectory_ref[0].trajectory_id == subagent_id


def test_nests_subagent_trajectories_using_parent_agent_metadata(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    parent_call_id = "call_parent"
    child_call_id = "call_child"
    parent_agent_id = f"Explore-{parent_call_id}"
    child_agent_id = f"general-purpose-{child_call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": parent_call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore"},
                    }
                }
            ]
        ),
        _tool_result_event(parent_call_id, "Done."),
    ]
    _write_jsonl(chat_path, main_events)
    parent_fields = {
        "agentId": parent_agent_id,
        "agentName": "Explore",
        "isSidechain": True,
    }
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=parent_agent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event("Explore.", **parent_fields),
            _assistant_event(
                [
                    {
                        "functionCall": {
                            "id": child_call_id,
                            "name": "agent",
                            "args": {"subagent_type": "general-purpose"},
                        }
                    }
                ],
                **parent_fields,
            ),
            _tool_result_event(child_call_id, "Nested work done.", **parent_fields),
        ],
    )
    child_fields = {
        "agentId": child_agent_id,
        "agentName": "general-purpose",
        "isSidechain": True,
    }
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=child_agent_id,
        agent_name="general-purpose",
        parent_agent_id=parent_agent_id,
        events=[
            _user_event("Do nested work.", **child_fields),
            _assistant_event([{"text": "Nested result."}], **child_fields),
        ],
    )

    main_trajectory = agent._convert_events_to_trajectory(main_events)
    assert main_trajectory is not None
    trajectory = agent._embed_subagent_trajectories(main_trajectory, chat_path)

    assert trajectory.subagent_trajectories is not None
    parent = trajectory.subagent_trajectories[0]
    assert parent.trajectory_id == parent_agent_id
    assert parent.subagent_trajectories is not None
    child = parent.subagent_trajectories[0]
    assert child.trajectory_id == child_agent_id
    assert parent.steps[1].observation is not None
    nested_ref = parent.steps[1].observation.results[0].subagent_trajectory_ref
    assert nested_ref is not None
    assert nested_ref[0].trajectory_id == child_agent_id


def test_folds_subagent_token_usage_into_root_final_metrics(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    call_id = "call_parent"
    subagent_id = f"Explore-{call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate repository exploration."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore", "prompt": "Inspect"},
                    }
                }
            ],
            usageMetadata={
                "promptTokenCount": 100,
                "candidatesTokenCount": 10,
                "cachedContentTokenCount": 5,
            },
        ),
        _tool_result_event(call_id, "Exploration completed."),
    ]
    _write_jsonl(chat_path, main_events)
    subagent_fields = {
        "agentId": subagent_id,
        "agentName": "Explore",
        "isSidechain": True,
    }
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=subagent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event("Inspect the repository.", **subagent_fields),
            _assistant_event(
                [{"text": "The repository contains Python sources."}],
                usageMetadata={
                    "promptTokenCount": 700,
                    "candidatesTokenCount": 70,
                    "cachedContentTokenCount": 35,
                },
                **subagent_fields,
            ),
        ],
    )

    main_trajectory = agent._convert_events_to_trajectory(main_events)
    assert main_trajectory is not None
    assert main_trajectory.final_metrics is not None
    assert main_trajectory.final_metrics.total_prompt_tokens == 100

    trajectory = agent._embed_subagent_trajectories(main_trajectory, chat_path)

    assert trajectory.final_metrics is not None
    assert trajectory.final_metrics.total_prompt_tokens == 800
    assert trajectory.final_metrics.total_completion_tokens == 80
    assert trajectory.final_metrics.total_cached_tokens == 40

    assert trajectory.subagent_trajectories is not None
    subagent_metrics = trajectory.subagent_trajectories[0].final_metrics
    assert subagent_metrics is not None
    assert subagent_metrics.total_prompt_tokens == 700


def test_malformed_subagent_falls_back_to_main_trajectory(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    call_id = "call_parent"
    subagent_id = f"Explore-{call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate repository exploration."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore", "prompt": "Inspect"},
                    }
                }
            ],
            usageMetadata={
                "promptTokenCount": 100,
                "candidatesTokenCount": 10,
                "cachedContentTokenCount": 5,
            },
        ),
        _tool_result_event(call_id, "Exploration completed."),
    ]
    _write_jsonl(chat_path, main_events)
    subagent_fields = {
        "agentId": subagent_id,
        "agentName": "Explore",
        "isSidechain": True,
    }
    # A non-ISO-8601 timestamp fails Step.validate_timestamp during conversion.
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=subagent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event(
                "Inspect the repository.",
                timestamp="not-a-timestamp",
                **subagent_fields,
            ),
        ],
    )

    context = AgentContext()
    agent.populate_context_post_run(context)

    # The valid main session is still written and its token accounting preserved.
    trajectory_path = temp_dir / "trajectory.json"
    assert trajectory_path.is_file()
    written = json.loads(trajectory_path.read_text())
    assert "subagent_trajectories" not in written
    assert context.n_input_tokens == 100
    assert context.n_output_tokens == 10
    assert context.n_cache_tokens == 5


def test_malformed_subagent_does_not_suppress_valid_siblings(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    bad_call_id = "call_bad"
    good_call_id = "call_good"
    bad_agent_id = f"Explore-{bad_call_id}"
    good_agent_id = f"Explore-{good_call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate twice."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": bad_call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore"},
                    }
                },
                {
                    "functionCall": {
                        "id": good_call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore"},
                    }
                },
            ]
        ),
        _tool_result_event(bad_call_id, "Failed."),
        _tool_result_event(good_call_id, "Done."),
    ]
    _write_jsonl(chat_path, main_events)
    # A non-ISO-8601 timestamp fails Step.validate_timestamp during conversion.
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=bad_agent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event(
                "Bad transcript.",
                timestamp="not-a-timestamp",
                agentId=bad_agent_id,
                agentName="Explore",
                isSidechain=True,
            ),
        ],
    )
    _write_subagent(
        project_dir,
        session_id=session_id,
        agent_id=good_agent_id,
        agent_name="Explore",
        parent_agent_id=None,
        events=[
            _user_event(
                "Good transcript.",
                agentId=good_agent_id,
                agentName="Explore",
                isSidechain=True,
            ),
            _assistant_event(
                [{"text": "Valid sibling result."}],
                agentId=good_agent_id,
                agentName="Explore",
                isSidechain=True,
            ),
        ],
    )

    main_trajectory = agent._convert_events_to_trajectory(main_events)
    assert main_trajectory is not None
    trajectory = agent._embed_subagent_trajectories(main_trajectory, chat_path)

    # The malformed transcript is skipped per file; its valid sibling survives.
    assert trajectory.subagent_trajectories is not None
    assert len(trajectory.subagent_trajectories) == 1
    assert trajectory.subagent_trajectories[0].trajectory_id == good_agent_id


def test_corrupt_subagent_metadata_falls_back_to_event_agent_id(temp_dir):
    agent = QwenCode(logs_dir=temp_dir, model_name="qwen3-coder-plus")
    project_dir = temp_dir / "qwen-sessions" / "project"
    session_id = "session-1"
    call_id = "call_parent"
    subagent_id = f"Explore-{call_id}"
    chat_path = project_dir / "chats" / f"{session_id}.jsonl"
    main_events = [
        _user_event("Delegate."),
        _assistant_event(
            [
                {
                    "functionCall": {
                        "id": call_id,
                        "name": "agent",
                        "args": {"subagent_type": "Explore"},
                    }
                }
            ]
        ),
        _tool_result_event(call_id, "Done."),
    ]
    _write_jsonl(chat_path, main_events)
    transcript_path = (
        project_dir / "subagents" / session_id / f"agent-{subagent_id}.jsonl"
    )
    _write_jsonl(
        transcript_path,
        [
            _user_event(
                "Work without metadata.",
                agentId=subagent_id,
                agentName="Explore",
                isSidechain=True,
            ),
            _assistant_event(
                [{"text": "Recovered from events."}],
                agentId=subagent_id,
                agentName="Explore",
                isSidechain=True,
            ),
        ],
    )
    transcript_path.with_suffix(".meta.json").write_text("{corrupt json")

    main_trajectory = agent._convert_events_to_trajectory(main_events)
    assert main_trajectory is not None
    trajectory = agent._embed_subagent_trajectories(main_trajectory, chat_path)

    assert trajectory.subagent_trajectories is not None
    assert len(trajectory.subagent_trajectories) == 1
    subagent = trajectory.subagent_trajectories[0]
    assert subagent.trajectory_id == subagent_id
    assert subagent.agent.extra == {
        "subagent_id": subagent_id,
        "subagent_name": "Explore",
        "parent_agent_id": None,
    }


def test_session_discovery_skips_unsafe_links_and_recovers_utf8(tmp_path):
    logs = tmp_path / "logs"
    agent = QwenCode(logs_dir=logs)
    chats = logs / "qwen-sessions/project/chats"
    chats.mkdir(parents=True)
    outside = tmp_path / "outside.jsonl"
    _write_jsonl(outside, [_user_event("outside", timestamp="2099-01-01T00:00:00Z")])
    (chats / "external.jsonl").symlink_to(outside)
    (chats / "dangling.jsonl").symlink_to(tmp_path / "missing")
    (chats / "directory.jsonl").mkdir()
    assert agent._find_session_jsonl() is None
    assert agent._parse_jsonl_file(chats / "external.jsonl") == []

    recorded = logs / "recorded"
    recorded.write_bytes(
        json.dumps(_user_event("byte")).encode().replace(b"byte", b"\xff")
    )
    (chats / "session.jsonl").symlink_to(recorded)
    agent.populate_context_post_run(AgentContext())
    written = json.loads((logs / "trajectory.json").read_text())
    assert written["steps"][0]["message"] == "\ufffd"


@pytest.mark.parametrize("dangling", [False, True])
def test_external_session_and_subagent_directories_are_ignored(tmp_path, dangling):
    logs = tmp_path / "logs"
    logs.mkdir()
    agent = QwenCode(logs_dir=logs)
    outside = tmp_path / "elsewhere"
    if not dangling:
        _write_jsonl(outside / "project/chats/session.jsonl", [_user_event("outside")])
        _write_jsonl(outside / "agent-x.jsonl", [_user_event("outside", agentId="x")])
    sessions = logs / "qwen-sessions"
    sessions.symlink_to(outside, target_is_directory=True)
    assert agent._find_session_jsonl() is None

    sessions.unlink()
    project = sessions / "project"
    chat = project / "chats/session.jsonl"
    _write_jsonl(chat, [_user_event("main")])
    subagents = project / "subagents"
    subagents.mkdir()
    (subagents / "session").symlink_to(outside, target_is_directory=True)
    assert agent._load_subagent_trajectories(chat) == []


@pytest.mark.parametrize("dangling", [False, True])
def test_subagent_file_and_metadata_links_do_not_import_external_data(
    tmp_path, dangling
):
    logs = tmp_path / "logs"
    agent = QwenCode(logs_dir=logs)
    project = logs / "qwen-sessions/project"
    directory = project / "subagents/session"
    good = directory / "agent-good.jsonl"
    _write_jsonl(good, [_user_event("kept", agentId="good")])
    transcript = tmp_path / "transcript"
    metadata = tmp_path / "metadata"
    if not dangling:
        _write_jsonl(transcript, [_user_event("outside", agentId="external")])
        metadata.write_text('{"agentId": "external-metadata"}')
    (directory / "agent-link.jsonl").symlink_to(transcript)
    good.with_suffix(".meta.json").symlink_to(metadata)
    roots = agent._load_subagent_trajectories(project / "chats/session.jsonl")
    assert [root.trajectory_id for root in roots] == ["good"]


@pytest.mark.parametrize(
    "events", [None, [], [_user_event("invalid", timestamp="bad")]]
)
def test_empty_or_failed_run_removes_stale_trajectory(tmp_path, events):
    agent = QwenCode(logs_dir=tmp_path)
    stale = tmp_path / "trajectory.json"
    stale.write_text("previous run")
    if events is not None:
        _write_jsonl(tmp_path / "qwen-sessions/project/chats/session.jsonl", events)
    agent.populate_context_post_run(AgentContext())
    assert not stale.exists()


def test_unreadable_transcript_does_not_leave_stale_trajectory(tmp_path, monkeypatch):
    agent = QwenCode(logs_dir=tmp_path)
    chat = tmp_path / "qwen-sessions/project/chats/session.jsonl"
    _write_jsonl(chat, [_user_event("unreadable")])
    stale = tmp_path / "trajectory.json"
    stale.write_text("previous run")

    def deny_read(self, *args, **kwargs):
        assert self == chat.resolve()
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", deny_read)
    agent.populate_context_post_run(AgentContext())
    assert not stale.exists()


def test_parent_chains_stop_at_64_and_rootless_cycles_do_not_hide_valid_roots(tmp_path):
    agent = QwenCode(logs_dir=tmp_path)
    project = tmp_path / "qwen-sessions/project"
    chat = project / "chats/session.jsonl"
    _write_jsonl(chat, [_user_event("main")])
    parents = {str(i): str(i - 1) if i else None for i in range(70)}
    parents.update({"cycle-a": "cycle-b", "cycle-b": "cycle-a", "self": "self"})
    for child, parent in parents.items():
        _write_subagent(
            project,
            session_id="session",
            agent_id=child,
            agent_name="worker",
            parent_agent_id=parent,
            events=[_assistant_event([], usageMetadata={"promptTokenCount": 1})],
        )
    context = AgentContext()
    agent.populate_context_post_run(context)
    assert context.n_input_tokens == 64
    children = json.loads((tmp_path / "trajectory.json").read_text())[
        "subagent_trajectories"
    ]
    for i in range(64):
        (node,) = children
        assert node["trajectory_id"] == str(i)
        children = node.get("subagent_trajectories", [])
    assert children == []


@pytest.mark.parametrize(("length", "expected"), [(2, 2), (70, 64)])
def test_usage_summation_bounds_depth_and_counts_cycles_once(
    tmp_path, length, expected
):
    agent = QwenCode(logs_dir=tmp_path)
    node = agent._convert_events_to_trajectory(
        [_assistant_event([], usageMetadata={"promptTokenCount": 1})]
    )
    assert node is not None
    nodes = [node.model_copy() for _ in range(length)]
    for i, item in enumerate(nodes):
        item.subagent_trajectories = [nodes[(i + 1) % length]]
    assert agent._sum_subagent_usage(nodes[:1]) == (expected, 0, 0, 0.0)


def test_malformed_parts_keep_valid_text_calls_and_only_matching_results(tmp_path):
    agent = QwenCode(logs_dir=tmp_path, model_name="fallback")
    events = [
        _user_event("ignored", message={"parts": None}),
        _user_event(
            "ignored", message={"parts": [False, {"text": 3}, {"text": "user"}]}
        ),
        _assistant_event(
            [
                None,
                {"text": []},
                {"text": "visible"},
                {"functionCall": None},
                {"functionCall": "bad"},
                {"functionCall": {"args": None}},
                {"functionCall": {"id": 0, "name": 7, "args": []}},
                {"functionCall": {"id": "later", "args": False}},
            ]
        ),
        {"type": "tool_result", "message": {"parts": "bad"}},
        {
            "type": "tool_result",
            "message": {
                "parts": [
                    None,
                    {"functionResponse": None},
                    {"functionResponse": ["bad"]},
                    {"functionResponse": {"id": 0, "response": None}},
                    {"functionResponse": {"id": 0, "response": ["bad"]}},
                ]
            },
        },
        _tool_result_event("", "must not attach"),
        _tool_result_event(0, {"result": "é"}),
        _tool_result_event("later", [1, "é"]),
    ]
    for event in events:
        event.update(sessionId=[1], model=3, version={"bad": True}, timestamp=42)
    trajectory = agent._convert_events_to_trajectory(events)
    assert trajectory is not None
    assert (
        trajectory.session_id,
        trajectory.agent.version,
        trajectory.agent.model_name,
    ) == ("unknown", "unknown", "fallback")
    user, assistant = trajectory.steps
    assert (user.message, assistant.message) == ("user", "visible")
    assert user.timestamp is assistant.timestamp is None
    assert [
        (tc.tool_call_id, tc.function_name, tc.arguments) for tc in assistant.tool_calls
    ] == [
        ("", "", {}),
        ("0", "7", {"value": []}),
        ("later", "", {"value": False}),
    ]
    assert [(r.source_call_id, r.content) for r in assistant.observation.results] == [
        ("0", '{"result": "é"}'),
        ("later", '[1, "é"]'),
    ]


@pytest.mark.parametrize("invalid", [True, -1, "8", 1.5, None])
def test_token_counts_accept_only_nonnegative_integers(tmp_path, invalid):
    agent = QwenCode(logs_dir=tmp_path)
    fields = (
        "promptTokenCount",
        "candidatesTokenCount",
        "cachedContentTokenCount",
        "thoughtsTokenCount",
    )
    trajectory = agent._convert_events_to_trajectory(
        [
            _assistant_event([], usageMetadata=dict.fromkeys(fields, invalid)),
            _assistant_event([], usageMetadata=dict(zip(fields, (9, 5, 3, 2)))),
        ]
    )
    assert trajectory is not None
    bad, good = (s.metrics for s in trajectory.steps)
    assert (bad.prompt_tokens, bad.completion_tokens, bad.cached_tokens, bad.extra) == (
        0,
        0,
        0,
        None,
    )
    assert good.extra == {"thoughts_tokens": 2}
    fm = trajectory.final_metrics
    assert (
        fm.total_prompt_tokens,
        fm.total_completion_tokens,
        fm.total_cached_tokens,
    ) == (9, 5, 3)


@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize(
    ("usage", "expected"), [(None, None), (["bad"], None), ({"promptTokenCount": 0}, 0)]
)
def test_missing_and_recorded_zero_usage_reach_context(
    tmp_path, delegated, usage, expected
):
    agent = QwenCode(logs_dir=tmp_path)
    project = tmp_path / "qwen-sessions/project"
    events = [
        _assistant_event([], message={"parts": None}, usageMetadata=usage),
        _assistant_event([]),
    ]
    if delegated:
        _write_subagent(
            project,
            session_id="session",
            agent_id="worker",
            agent_name="worker",
            parent_agent_id=None,
            events=events,
        )
    _write_jsonl(
        project / "chats/session.jsonl", [_user_event("main")] if delegated else events
    )
    context = AgentContext(n_input_tokens=1, n_output_tokens=1, n_cache_tokens=1)
    agent.populate_context_post_run(context)
    assert (
        context.n_input_tokens,
        context.n_output_tokens,
        context.n_cache_tokens,
    ) == (expected,) * 3
    metrics = json.loads((tmp_path / "trajectory.json").read_text())["final_metrics"]
    for key in (
        "total_prompt_tokens",
        "total_completion_tokens",
        "total_cached_tokens",
    ):
        assert metrics.get(key) == expected
