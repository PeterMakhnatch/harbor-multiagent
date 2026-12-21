"""Unit tests for Grok Build ATIF trajectory conversion.

Fixture messages mirror the real ``chat_history.jsonl`` format written by the
grok CLI (v0.2.91) to ``~/.grok/sessions/<encoded-cwd>/<session-id>/``.
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from harbor.agents.installed.grok_build import GrokBuild, GrokUsage
from harbor.models.agent.context import AgentContext

MODEL = "xai/grok-4.5"


def _system(text="You are Grok released by xAI."):
    return {"type": "system", "content": text}


def _user(text):
    return {"type": "user", "content": [{"type": "text", "text": text}]}


def _reasoning(text):
    return {
        "type": "reasoning",
        "id": "",
        "summary": [{"type": "summary_text", "text": text}],
        "encrypted_content": "opaque",
    }


def _assistant(text, *, tool_calls=None, model_id="grok-4.5"):
    message = {"type": "assistant", "content": text, "model_id": model_id}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return message


def _tool_call(call_id, name, arguments):
    return {"id": call_id, "name": name, "arguments": arguments}


def _tool_result(call_id, content):
    return {"type": "tool_result", "tool_call_id": call_id, "content": content}


def _write_session(agent, messages):
    """Write messages as this agent's synced chat_history.jsonl."""
    session_dir = agent.logs_dir / "sessions" / "%2Fapp" / agent._session_id
    session_dir.mkdir(parents=True)
    path = session_dir / "chat_history.jsonl"
    path.write_text("\n".join(json.dumps(message) for message in messages))
    return path


class TestGrokBuildTrajectoryConversion:
    def test_basic_conversation(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _system(),
            _user("Create hello.txt"),
            _reasoning("I need to create the file with the write tool."),
            _assistant(
                "",
                tool_calls=[
                    _tool_call(
                        "toolu_01",
                        "write",
                        json.dumps({"file_path": "hello.txt", "content": "hi\n"}),
                    )
                ],
            ),
            _tool_result("toolu_01", "The file hello.txt has been created."),
            _assistant("Done — created hello.txt."),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        assert trajectory.schema_version == "ATIF-v1.7"
        assert trajectory.session_id == agent._session_id
        assert trajectory.agent.name == "grok-build"
        assert trajectory.agent.model_name == MODEL

        assert [step.source for step in trajectory.steps] == [
            "system",
            "user",
            "agent",
            "agent",
        ]
        assert [step.step_id for step in trajectory.steps] == [1, 2, 3, 4]

        user_step = trajectory.steps[1]
        assert user_step.message == "Create hello.txt"

        tool_step = trajectory.steps[2]
        assert tool_step.reasoning_content == (
            "I need to create the file with the write tool."
        )
        assert tool_step.model_name == "grok-4.5"
        assert tool_step.tool_calls is not None
        assert len(tool_step.tool_calls) == 1
        assert tool_step.tool_calls[0].tool_call_id == "toolu_01"
        assert tool_step.tool_calls[0].function_name == "write"
        assert tool_step.tool_calls[0].arguments == {
            "file_path": "hello.txt",
            "content": "hi\n",
        }
        assert tool_step.observation is not None
        assert len(tool_step.observation.results) == 1
        assert tool_step.observation.results[0].source_call_id == "toolu_01"
        assert (
            tool_step.observation.results[0].content
            == "The file hello.txt has been created."
        )

        final_step = trajectory.steps[3]
        assert final_step.message == "Done — created hello.txt."
        assert final_step.tool_calls is None

        assert trajectory.final_metrics is not None
        assert trajectory.final_metrics.total_steps == 4

    def test_multiple_tool_calls_and_results_in_one_turn(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _user("Inspect the repo"),
            _assistant(
                "",
                tool_calls=[
                    _tool_call("call-1", "list_dir", json.dumps({"path": "."})),
                    _tool_call("call-2", "read_file", json.dumps({"path": "a.py"})),
                ],
            ),
            _tool_result("call-1", "a.py"),
            _tool_result("call-2", "print('hi')"),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        agent_step = trajectory.steps[1]
        assert agent_step.tool_calls is not None
        assert [call.tool_call_id for call in agent_step.tool_calls] == [
            "call-1",
            "call-2",
        ]
        assert agent_step.observation is not None
        assert [result.source_call_id for result in agent_step.observation.results] == [
            "call-1",
            "call-2",
        ]

    def test_string_and_dict_arguments_are_normalized(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _assistant(
                "",
                tool_calls=[
                    _tool_call("call-1", "tool_a", {"already": "dict"}),
                    _tool_call("call-2", "tool_b", "not-json"),
                    _tool_call("call-3", "tool_c", ""),
                ],
            ),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        tool_calls = trajectory.steps[0].tool_calls
        assert tool_calls is not None
        assert tool_calls[0].arguments == {"already": "dict"}
        assert tool_calls[1].arguments == {"raw_arguments": "not-json"}
        assert tool_calls[2].arguments == {}

    def test_orphan_tool_result_is_skipped(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _user("hello"),
            _tool_result("unknown-call", "orphan result"),
            _assistant("hi"),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        assert [step.source for step in trajectory.steps] == ["user", "agent"]

    def test_reasoning_content_parts_are_joined_with_summary(self, temp_dir):
        """Grok's reasoning_item_text joins summary parts then content parts;
        the converter must not drop content-only reasoning."""
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            {
                "type": "reasoning",
                "summary": [{"type": "summary_text", "text": "From summary."}],
                "content": [{"type": "reasoning_text", "text": "From content."}],
            },
            {
                "type": "reasoning",
                "summary": [],
                "content": [{"type": "reasoning_text", "text": "Content only."}],
            },
            _assistant("done"),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        step = trajectory.steps[0]
        assert step.reasoning_content == (
            "From summary.\nFrom content.\n\nContent only."
        )

    def test_trailing_reasoning_is_kept(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _user("hello"),
            _reasoning("Thinking about it..."),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        final_step = trajectory.steps[-1]
        assert final_step.source == "agent"
        assert final_step.message == ""
        assert final_step.reasoning_content == "Thinking about it..."

    def test_unknown_message_types_are_skipped(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [
            _user("hello"),
            {"type": "some_future_type", "data": "x"},
            None,
            [],
            _assistant("hi"),
        ]

        trajectory = agent._convert_messages_to_trajectory(messages)

        assert [step.source for step in trajectory.steps] == ["user", "agent"]

    def test_string_user_content_is_supported(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        messages = [{"type": "user", "content": "plain string"}]

        trajectory = agent._convert_messages_to_trajectory(messages)

        assert trajectory.steps[0].message == "plain string"


class TestGrokBuildPopulateContext:
    def test_populate_context_writes_trajectory(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        _write_session(
            agent,
            [
                _user("Create hello.txt"),
                _assistant("Done."),
            ],
        )

        agent.populate_context_post_run(AgentContext())

        trajectory_path = temp_dir / "trajectory.json"
        assert trajectory_path.exists()
        trajectory = json.loads(trajectory_path.read_text())
        assert trajectory["schema_version"] == "ATIF-v1.7"
        assert trajectory["session_id"] == agent._session_id
        assert len(trajectory["steps"]) == 2

    def test_populate_context_ignores_other_sessions(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        other_dir = temp_dir / "sessions" / "%2Fapp" / "other-session-id"
        other_dir.mkdir(parents=True)
        (other_dir / "chat_history.jsonl").write_text(
            json.dumps(_user("other session"))
        )

        agent.populate_context_post_run(AgentContext())

        assert not (temp_dir / "trajectory.json").exists()

    def test_populate_context_without_sessions_is_noop(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)

        agent.populate_context_post_run(AgentContext())

        assert not (temp_dir / "trajectory.json").exists()

    @pytest.mark.parametrize("history", [None, b"not JSON\nnull\n"])
    def test_missing_or_corrupt_history_removes_stale_trajectory(
        self, temp_dir, history
    ):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        trajectory = temp_dir / "trajectory.json"
        trajectory.write_text("stale")
        if history is not None:
            _write_session(agent, []).write_bytes(history)

        agent.populate_context_post_run(AgentContext())

        assert not trajectory.exists()

    @pytest.mark.parametrize(
        "link", ["history", "session", "sessions", "local_session"]
    )
    def test_symlinked_history_cannot_supply_trajectory(self, temp_dir, link):
        logs = temp_dir / "logs"
        agent = GrokBuild(logs_dir=logs, model_name=MODEL)
        history = _write_session(agent, [_assistant("not this run")])
        path = {
            "history": history,
            "session": history.parent,
            "sessions": logs / "sessions",
            "local_session": history.parent,
        }[link]
        target = (logs if link == "local_session" else temp_dir) / "elsewhere"
        path.rename(target)
        path.symlink_to(target, target_is_directory=target.is_dir())
        trajectory = logs / "trajectory.json"
        trajectory.write_text("stale")

        agent.populate_context_post_run(AgentContext())

        assert agent._find_chat_history_path() is None
        assert not trajectory.exists()

    def test_history_keeps_only_objects_and_decodes_invalid_utf8(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        history = _write_session(agent, [_user("first"), 0, [], None, "ignored"])
        with history.open("ab") as f:
            f.write(b'\n{"type":"assistant","content":"last\xff"}')

        assert agent._parse_chat_history(history) == [
            _user("first"),
            {"type": "assistant", "content": "last\ufffd"},
        ]

    def test_non_regular_logs_are_ignored(self, temp_dir):
        agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
        history = _write_session(agent, [])
        history.unlink()
        history.mkdir()
        (temp_dir / "grok-build.txt").mkdir()

        assert agent._find_chat_history_path() is None
        assert agent._parse_usage_report() == ([], None, None, True)

    def test_escaping_usage_report_cannot_supply_context(self, temp_dir):
        logs = temp_dir / "logs"
        agent = GrokBuild(logs_dir=logs, model_name=MODEL)
        _write_session(agent, [_assistant("done")])
        target = temp_dir / "other-report"
        target.write_text(
            '{"type":"end","usage":{"input_tokens":7},"total_cost_usd":1}'
        )
        (logs / "grok-build.txt").symlink_to(target)
        context = AgentContext()

        agent.populate_context_post_run(context)

        assert context.n_input_tokens is None
        assert context.cost_usd is None
        assert (logs / "trajectory.json").is_file()

    def test_exclusive_write_preserves_other_file_and_context(
        self, temp_dir, monkeypatch
    ):
        logs = temp_dir / "logs"
        agent = GrokBuild(logs_dir=logs, model_name=MODEL)
        _write_session(agent, [_assistant("done")])
        (logs / "grok-build.txt").write_text(
            '{"type":"end","usage":{"input_tokens":7},"total_cost_usd":0.25}'
        )
        trajectory = logs / "trajectory.json"
        other = temp_dir / "other-file"
        other.write_text("untouched")
        original_open = Path.open

        def open_after_link_appears(path, *args, **kwargs):
            if path == trajectory:
                trajectory.symlink_to(other)
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_after_link_appears)
        context = AgentContext()
        agent.populate_context_post_run(context)

        assert trajectory.is_symlink()
        assert other.read_text() == "untouched"
        assert context.n_input_tokens == 7
        assert context.cost_usd == 0.25


@pytest.mark.parametrize("field", list(GrokUsage.model_fields))
@pytest.mark.parametrize("value", [True, False, 1.0, "1", -1])
def test_token_counts_must_be_nonnegative_integers(field, value):
    with pytest.raises(ValidationError) as exc:
        GrokUsage.model_validate({field: value})
    assert exc.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("error", [OSError, RuntimeError])
def test_read_errors_discard_partial_history_and_usage(temp_dir, monkeypatch, error):
    agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
    history = _write_session(agent, [])
    (temp_dir / "grok-build.txt").touch()

    def interrupted(path):
        yield json.dumps(_user("partial"))
        yield '{"type":"usage","usage":{"input_tokens":3}}'
        raise error("read interrupted")

    monkeypatch.setattr("harbor.agents.installed.grok_build._iter_lines", interrupted)
    assert agent._parse_chat_history(history) == []
    assert agent._parse_usage_report() == ([], None, None, True)


@pytest.mark.parametrize("field", ["total_cost_usd_ticks", "total_cost_usd"])
def test_overflowing_cost_keeps_terminal_usage(temp_dir, field):
    agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
    event = {"type": "end", "usage": {"input_tokens": 9}, field: 10**500}
    (temp_dir / "grok-build.txt").write_text(json.dumps(event))

    assert agent._parse_usage_report() == ([], GrokUsage(input_tokens=9), None, True)


@pytest.mark.parametrize("rate", [True, False, -1.0, float("nan"), float("inf")])
def test_invalid_tier_is_not_selected(rate):
    key = "input_cost_per_token"
    assert GrokBuild._input_cost_tier(
        {key: 1.0, f"{key}_above_1k_tokens": rate}, 1000
    ) == (key, None)


@pytest.mark.parametrize("rate", [True, False, -1.0, float("nan"), float("inf")])
@pytest.mark.parametrize(
    "key",
    [
        "input_cost_per_token",
        "output_cost_per_token",
        "cache_creation_input_token_cost",
        "cache_read_input_token_cost",
        "input_cost_per_token_above_200k_tokens",
    ],
)
def test_invalid_pricing_does_not_produce_a_cost(temp_dir, monkeypatch, key, rate):
    import litellm

    agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
    monkeypatch.setitem(litellm.model_cost[MODEL], key, rate)
    usage = GrokUsage(
        input_tokens=200_000,
        output_tokens=1,
        cache_creation_input_tokens=1,
        cache_read_input_tokens=1,
    )

    assert agent._total_cost_usd([usage]) is None


@pytest.mark.parametrize("cost", [1e308, -0.01])
def test_invalid_cost_sum_is_not_published(temp_dir, monkeypatch, cost):
    import litellm

    agent = GrokBuild(logs_dir=temp_dir, model_name=MODEL)
    monkeypatch.setattr(litellm, "cost_per_token", lambda **kwargs: (cost, 0.0))
    assert agent._total_cost_usd([GrokUsage(input_tokens=1)] * 2) is None
