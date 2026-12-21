"""Unit tests for Cortex Code ATIF trajectory conversion and log parsing."""

import json

import pytest

from harbor.agents.installed.cortex_code import (
    CortexCode,
    _convert_conversation_to_trajectory,
    _get_session_id_from_output,
    _load_main_conversation,
    _parse_usage_from_output,
)
from harbor.models.agent.context import AgentContext


def _over_nested_json() -> str:
    # The C decoder's nesting limit is separate from Python's recursion limit.
    depth = 100_000
    return '{"content":' + "[" * depth + "0" + "]" * depth + "}"


def _conversation() -> dict:
    return {
        "session_id": "sess-1",
        "connection_name": "default",
        "working_directory": "/app",
        "history": [
            {
                "role": "user",
                "content": [{"type": "text", "text": "List the files"}],
                "user_sent_time": "2026-01-01T00:00:00Z",
            },
            {
                "role": "assistant",
                "model": "claude-sonnet-4-5",
                "content": [
                    {"type": "thinking", "thinking": "I should run ls"},
                    {"type": "text", "text": "I'll list the files."},
                    {
                        "type": "tool_use",
                        "id": "tool-1",
                        "name": "bash",
                        "input": {"command": "ls"},
                    },
                ],
                "user_sent_time": "2026-01-01T00:00:01Z",
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tool-1",
                        "content": "file1\nfile2",
                    }
                ],
                "user_sent_time": "2026-01-01T00:00:02Z",
            },
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "Done."}],
                "user_sent_time": "2026-01-01T00:00:03Z",
            },
        ],
    }


class TestTrajectoryConversion:
    def test_full_conversation_maps_to_steps(self):
        trajectory = _convert_conversation_to_trajectory(
            _conversation(),
            model_name="provider/claude-sonnet-4-5",
            agent_version="1.2.3",
        )

        assert trajectory is not None
        assert trajectory.schema_version == "ATIF-v1.2"
        assert trajectory.agent.name == "cortex-code"
        assert trajectory.agent.version == "1.2.3"
        # Model name is taken from the first assistant turn.
        assert trajectory.agent.model_name == "claude-sonnet-4-5"
        assert trajectory.agent.extra == {
            "connection_name": "default",
            "working_directory": "/app",
        }

        steps = trajectory.steps
        assert [s.source for s in steps] == ["user", "agent", "agent", "agent"]
        assert steps[0].message == "List the files"
        assert steps[1].message == "I'll list the files."
        assert steps[1].model_name == "claude-sonnet-4-5"

        tool_step = steps[2]
        assert tool_step.tool_calls is not None
        assert tool_step.tool_calls[0].function_name == "bash"
        assert tool_step.tool_calls[0].arguments == {"command": "ls"}
        assert tool_step.observation is not None
        assert tool_step.observation.results[0].content == "file1\nfile2"
        assert tool_step.reasoning_content == "I should run ls"

        assert steps[3].message == "Done."
        assert trajectory.final_metrics.total_steps == 4

    def test_empty_history_returns_none(self):
        assert (
            _convert_conversation_to_trajectory(
                {"session_id": "x", "history": []},
                model_name=None,
                agent_version="1.0.0",
            )
            is None
        )

    def test_tool_call_without_result_still_emits_step(self):
        conversation = {
            "session_id": "s",
            "history": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "bash",
                            "input": {"command": "ls"},
                        }
                    ],
                    "user_sent_time": "2026-01-01T00:00:00Z",
                }
            ],
        }
        trajectory = _convert_conversation_to_trajectory(
            conversation, model_name="m", agent_version="1.0.0"
        )
        assert trajectory is not None
        assert len(trajectory.steps) == 1
        assert trajectory.steps[0].tool_calls[0].function_name == "bash"
        assert "no result" in trajectory.steps[0].message

    def test_malformed_timestamp_degrades_to_none(self):
        """A non-ISO timestamp must not abort the whole conversion."""
        conversation = {
            "session_id": "s",
            "history": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hi"}],
                    "user_sent_time": "not-a-timestamp",
                }
            ],
        }
        trajectory = _convert_conversation_to_trajectory(
            conversation, model_name="m", agent_version="1.0.0"
        )
        assert trajectory is not None
        assert len(trajectory.steps) == 1
        assert trajectory.steps[0].timestamp is None
        assert trajectory.steps[0].message == "hi"

    @pytest.mark.parametrize("history", ["not a list", {"role": "user"}, 42, None])
    def test_non_list_history_returns_none(self, history):
        assert (
            _convert_conversation_to_trajectory({"history": history}, "m", "1") is None
        )

    @pytest.mark.parametrize("bad", [None, "", 7, ["model"], {"name": "model"}])
    def test_skips_invalid_entries_and_normalizes_metadata(self, bad):
        conversation = {
            "session_id": bad,
            "working_directory": bad,
            "connection_name": bad,
            "history": [
                None,
                7,
                ["not an entry"],
                {"role": "assistant", "model": bad, "content": "first"},
                {"role": "assistant", "model": "from-log", "content": "second"},
            ],
        }
        trajectory = _convert_conversation_to_trajectory(
            conversation, "configured", "1"
        )
        assert trajectory is not None
        assert trajectory.session_id == "unknown"
        assert trajectory.agent.extra is None
        assert [(s.message, s.model_name) for s in trajectory.steps] == [
            ("first", "from-log"),
            ("second", "from-log"),
        ]

    @pytest.mark.parametrize("id_key", ["id", "tool_use_id"])
    @pytest.mark.parametrize("bad", [23, ["id"], {"id": "tool"}])
    def test_invalid_tool_fields_do_not_consume_or_discard_valid_calls(
        self, id_key, bad
    ):
        conversation = _conversation()
        conversation["history"][1]["content"].extend(
            [
                {"type": "tool_use", "tool_use": ["not a call"]},
                {"type": "tool_use", "tool_use": {id_key: bad, "name": bad}},
            ]
        )
        results = conversation["history"][2]["content"]
        results.insert(
            0, {"type": "tool_result", "tool_use_id": bad, "content": "wrong"}
        )
        trajectory = _convert_conversation_to_trajectory(conversation, "m", "1")
        assert trajectory is not None
        matched, unmatched = [step for step in trajectory.steps if step.tool_calls]
        assert matched.tool_calls[0].tool_call_id == "tool-1"
        assert matched.observation.results[0].content == "file1\nfile2"
        assert unmatched.tool_calls[0].tool_call_id == ""
        assert unmatched.tool_calls[0].function_name == ""
        assert unmatched.observation is None

    def test_tool_result_stringifies_non_string_text(self):
        conversation = _conversation()
        conversation["history"][2]["content"][0]["content"] = [
            {"text": {"count": 2}},
            {"text": ["x"]},
            {"text": "ok"},
        ]
        trajectory = _convert_conversation_to_trajectory(conversation, "m", "1")
        assert trajectory is not None
        assert (
            trajectory.steps[2].observation.results[0].content
            == '{"count": 2}\n["x"]\nok'
        )

    def test_tool_result_retains_unflattened_content_at_depth_limit(self):
        conversation = _conversation()
        result = "done"
        for _ in range(48):
            result = {"content": result}
        conversation["history"][2]["content"][0]["content"] = result
        trajectory = _convert_conversation_to_trajectory(conversation, "m", "1")
        assert trajectory is not None
        for _ in range(32):
            result = result["content"]
        assert json.loads(trajectory.steps[2].observation.results[0].content) == result

    def test_tool_result_preserves_string_when_decoder_nesting_limit_is_hit(self):
        conversation = _conversation()
        content = _over_nested_json()
        conversation["history"][2]["content"][0]["content"] = content
        trajectory = _convert_conversation_to_trajectory(conversation, "m", "1")
        assert trajectory is not None
        assert trajectory.steps[2].observation.results[0].content == content


class TestOutputStreamParsing:
    def test_parse_usage_accumulates_anthropic_and_openai_keys(self, temp_dir):
        (temp_dir / "cortex-code.txt").write_text(
            "\n".join(
                json.dumps(e)
                for e in [
                    {"type": "system", "subtype": "init", "session_id": "sess-9"},
                    {
                        "type": "assistant",
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 20,
                            "cache_read_input_tokens": 10,
                        },
                    },
                    {
                        "type": "result",
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 3,
                            "cached_tokens": 2,
                        },
                    },
                ]
            )
            + "\n"
        )

        # input is cache-inclusive: 100+10 (Anthropic) + 5 (OpenAI) = 115.
        assert _parse_usage_from_output(temp_dir) == (115, 23, 12)

    def test_parse_usage_openai_prompt_total_not_inflated_by_cache(self, temp_dir):
        """OpenAI prompt_tokens already includes cached tokens; the cache count
        must not be added on top (that would overstate input)."""
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps(
                {
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 20,
                        "cached_tokens": 30,
                    }
                }
            )
            + "\n"
        )
        assert _parse_usage_from_output(temp_dir) == (100, 20, 30)

    def test_parse_usage_includes_cache_write_tokens(self, temp_dir):
        """Anthropic cache-write (cache_creation_input_tokens) is billed input and
        must be counted (both in the input total and the cache portion), matching
        claude_code."""
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps(
                {
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cache_read_input_tokens": 10,
                        "cache_creation_input_tokens": 5,
                    }
                }
            )
            + "\n"
        )
        # input incl cache = 100 + 10 read + 5 write = 115; cache = 10 + 5 = 15
        assert _parse_usage_from_output(temp_dir) == (115, 20, 15)

    def test_parse_usage_does_not_double_count_dual_style_record(self, temp_dir):
        """A single record carrying both Anthropic- and OpenAI-style keys must
        count once (prefer input/output_tokens), not sum both styles."""
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps(
                {
                    "type": "result",
                    "usage": {
                        "input_tokens": 100,
                        "prompt_tokens": 100,
                        "output_tokens": 20,
                        "completion_tokens": 20,
                    },
                }
            )
            + "\n"
        )
        assert _parse_usage_from_output(temp_dir) == (100, 20, 0)

    def test_get_session_id_from_init_record(self, temp_dir):
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps({"type": "system", "subtype": "init", "session_id": "sess-9"})
            + "\n"
        )
        assert _get_session_id_from_output(temp_dir) == "sess-9"

    def test_missing_output_file_is_safe(self, temp_dir):
        assert _parse_usage_from_output(temp_dir) == (0, 0, 0)
        assert _get_session_id_from_output(temp_dir) is None

    def test_parse_usage_tolerates_null_values(self, temp_dir):
        """Interrupted/aborted runs can emit explicit null usage numbers;
        summing must not crash on them."""
        (temp_dir / "cortex-code.txt").write_text(
            "\n".join(
                json.dumps(e)
                for e in [
                    {
                        "usage": {
                            "input_tokens": None,
                            "output_tokens": None,
                            "cache_read_input_tokens": None,
                        }
                    },
                    {"usage": {"input_tokens": 10, "output_tokens": 2}},
                ]
            )
            + "\n"
        )
        assert _parse_usage_from_output(temp_dir) == (10, 2, 0)

    def test_load_main_conversation_skips_non_object_files(self, temp_dir):
        """A conversations log that decodes to a list/scalar must be skipped, not
        crash the .get() lookups (this runs outside the trajectory try/except)."""
        from harbor.agents.installed.cortex_code import _load_main_conversation

        conv_dir = temp_dir / "cortex-code-snapshot" / "conversations"
        conv_dir.mkdir(parents=True)
        (conv_dir / "bad.json").write_text("[1, 2, 3]")  # a list, not an object
        (conv_dir / "good.json").write_text(
            json.dumps({"session_id": "s1", "session_type": "main"})
        )
        assert _load_main_conversation(temp_dir, "s1") == {
            "session_id": "s1",
            "session_type": "main",
        }

    @pytest.mark.parametrize("bad", [True, False, -9, 2.5, "12", {"n": 12}, [12], None])
    def test_invalid_usage_counts_and_aliases(self, temp_dir, bad):
        usage_records = [
            {
                "input_tokens": bad,
                "cache_creation_input_tokens": bad,
                "cache_read_input_tokens": bad,
                "cached_input_tokens": 3,
                "cached_tokens": 8,
                "output_tokens": bad,
                "completion_tokens": 4,
            },
            {
                "prompt_tokens": bad,
                "completion_tokens": bad,
                "cached_input_tokens": bad,
                "cached_tokens": 5,
            },
            {"cached_tokens": bad},
        ]
        (temp_dir / "cortex-code.txt").write_text(
            "\n".join(json.dumps({"usage": usage}) for usage in usage_records)
        )
        assert _parse_usage_from_output(temp_dir) == (3, 4, 8)

    def test_zero_counts_fall_through_to_positive_aliases(self, temp_dir):
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps(
                {
                    "usage": {
                        "input_tokens": 0,
                        "prompt_tokens": 99,
                        "cache_read_input_tokens": 0,
                        "cached_input_tokens": 7,
                        "output_tokens": 0,
                        "completion_tokens": 4,
                    }
                }
            )
        )
        assert _parse_usage_from_output(temp_dir) == (7, 4, 7)

    def test_recovers_valid_stream_records_after_malformed_json(self, temp_dir):
        event = {
            "type": "system",
            "subtype": "init",
            "session_id": "s",
            "usage": {"input_tokens": 5},
        }
        (temp_dir / "cortex-code.txt").write_text(
            "\n".join(
                [_over_nested_json(), "{bad", "null", "[]", "42", json.dumps(event)]
            )
        )
        assert _get_session_id_from_output(temp_dir) == "s"
        assert _parse_usage_from_output(temp_dir) == (5, 0, 0)

    @pytest.mark.parametrize("inside", [True, False])
    def test_output_symlink_is_read_only_within_logs(self, tmp_path, inside):
        logs = tmp_path / "logs"
        logs.mkdir()
        stream = (logs if inside else tmp_path) / "stream"
        stream.write_text(
            json.dumps(
                {
                    "type": "system",
                    "subtype": "init",
                    "session_id": "s",
                    "usage": {"input_tokens": 9},
                }
            )
        )
        (logs / "cortex-code.txt").symlink_to(stream)
        assert _get_session_id_from_output(logs) == ("s" if inside else None)
        assert _parse_usage_from_output(logs) == ((9, 0, 0) if inside else (0, 0, 0))


class TestConversationLoading:
    def _write_conversation(self, temp_dir, name, data):
        conv_dir = temp_dir / "cortex-code-snapshot" / "conversations"
        conv_dir.mkdir(parents=True, exist_ok=True)
        (conv_dir / name).write_text(json.dumps(data))
        return conv_dir

    def test_prefers_main_session_type(self, temp_dir):
        self._write_conversation(
            temp_dir, "a.json", {"session_id": "sub", "session_type": "subagent"}
        )
        self._write_conversation(
            temp_dir, "b.json", {"session_id": "main", "session_type": "main"}
        )
        main = _load_main_conversation(temp_dir, session_id=None)
        assert main is not None
        assert main["session_id"] == "main"

    def test_pins_to_known_session_id(self, temp_dir):
        self._write_conversation(temp_dir, "a.json", {"session_id": "one"})
        self._write_conversation(temp_dir, "b.json", {"session_id": "two"})
        main = _load_main_conversation(temp_dir, session_id="two")
        assert main is not None
        assert main["session_id"] == "two"

    def test_backfills_history_from_jsonl_sidecar(self, temp_dir):
        conv_dir = self._write_conversation(
            temp_dir, "s.json", {"session_id": "s", "history": []}
        )
        (conv_dir / "s.history.jsonl").write_text(
            json.dumps({"role": "user", "content": [{"type": "text", "text": "hi"}]})
            + "\n"
        )
        main = _load_main_conversation(temp_dir, session_id="s")
        assert main is not None
        assert len(main["history"]) == 1

    def test_missing_snapshot_returns_none(self, temp_dir):
        assert _load_main_conversation(temp_dir, session_id=None) is None

    def test_conversations_directory_must_be_inside_logs(self, tmp_path):
        external = self._write_conversation(tmp_path, "main.json", _conversation())
        logs = tmp_path / "logs"
        snapshot = logs / "cortex-code-snapshot"
        snapshot.mkdir(parents=True)
        (snapshot / "conversations").symlink_to(external, target_is_directory=True)
        assert _load_main_conversation(logs, "sess-1") is None

    def test_skips_external_conversation_even_when_session_matches(self, tmp_path):
        logs = tmp_path / "logs"
        valid = {"session_id": "local"}
        conv_dir = self._write_conversation(logs, "local.json", valid)
        external = tmp_path / "external.json"
        external.write_text(json.dumps(_conversation()))
        (conv_dir / "main.json").symlink_to(external)
        assert _load_main_conversation(logs, "sess-1") == valid

    def test_does_not_backfill_from_external_sidecar(self, tmp_path):
        logs = tmp_path / "logs"
        metadata = {"session_id": "s", "history": []}
        conv_dir = self._write_conversation(logs, "s.json", metadata)
        external = tmp_path / "history"
        external.write_text(json.dumps({"role": "user", "content": "external"}))
        (conv_dir / "s.history.jsonl").symlink_to(external)
        assert _load_main_conversation(logs, "s") == metadata

    def test_sidecar_preserves_only_decodable_objects_in_order(self, temp_dir):
        data = {"session_id": "s"}
        conv_dir = self._write_conversation(temp_dir, "s.json", data)
        (conv_dir / "bad.json").write_text(_over_nested_json())
        entries = _conversation()["history"]
        (conv_dir / "s.history.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(entries[0]),
                    "[]",
                    "true",
                    _over_nested_json(),
                    "42",
                    "{",
                    json.dumps(entries[1]),
                ]
            )
        )
        assert _load_main_conversation(temp_dir, "s") == {
            **data,
            "history": entries[:2],
        }

    def test_mixed_last_updated_and_deterministic_tie(self, temp_dir):
        for name, timestamp in [
            ("z", "2026-02"),
            ("x", 3),
            ("a", "2026-02"),
            ("b", {"t": 1}),
        ]:
            self._write_conversation(
                temp_dir,
                f"{name}.json",
                {"session_id": name, "last_updated": timestamp},
            )
        assert _load_main_conversation(temp_dir, None)["session_id"] == "z"


class TestPopulateContext:
    def test_populate_context_writes_trajectory_and_tokens(self, temp_dir):
        agent = CortexCode(logs_dir=temp_dir, model_name="claude-sonnet-4-5")
        conv_dir = temp_dir / "cortex-code-snapshot" / "conversations"
        conv_dir.mkdir(parents=True)
        (conv_dir / "main.json").write_text(json.dumps(_conversation()))
        (temp_dir / "cortex-code.txt").write_text(
            "\n".join(
                json.dumps(e)
                for e in [
                    {"type": "system", "subtype": "init", "session_id": "sess-1"},
                    {"usage": {"input_tokens": 100, "output_tokens": 20}},
                ]
            )
            + "\n"
        )

        from harbor.models.agent.context import AgentContext

        context = AgentContext()
        agent.populate_context_post_run(context)

        assert (temp_dir / "trajectory.json").exists()
        assert context.n_input_tokens == 100
        assert context.n_output_tokens == 20

    def test_populate_context_input_tokens_include_cache(self, temp_dir):
        """n_input_tokens is documented as including cache; the cache portion is
        also surfaced in n_cache_tokens (matches claude_code for comparability)."""
        agent = CortexCode(logs_dir=temp_dir, model_name="claude-sonnet-4-5")
        (temp_dir / "cortex-code.txt").write_text(
            json.dumps(
                {
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cache_read_input_tokens": 10,
                    }
                }
            )
            + "\n"
        )

        from harbor.models.agent.context import AgentContext

        context = AgentContext()
        agent.populate_context_post_run(context)

        assert context.n_input_tokens == 110  # 100 uncached + 10 cache
        assert context.n_cache_tokens == 10
        assert context.n_output_tokens == 20

    def test_replaces_trajectory_symlink_without_writing_its_target(self, tmp_path):
        logs = tmp_path / "logs"
        conv_dir = logs / "cortex-code-snapshot" / "conversations"
        conv_dir.mkdir(parents=True)
        (conv_dir / "main.json").write_text(json.dumps(_conversation()))
        external = tmp_path / "external"
        external.write_text("untouched")
        path = logs / "trajectory.json"
        path.symlink_to(external)
        CortexCode(logs_dir=logs).populate_context_post_run(AgentContext())
        assert external.read_text() == "untouched"
        assert not path.is_symlink()
        assert json.loads(path.read_text())["session_id"] == "sess-1"

    @pytest.mark.parametrize(
        "outcome", ["no conversation", "no steps", "conversion error"]
    )
    def test_removes_stale_trajectory_even_without_replacement(
        self, temp_dir, monkeypatch, outcome
    ):
        path = temp_dir / "trajectory.json"
        path.write_text("previous run")
        if outcome != "no conversation":
            conv_dir = temp_dir / "cortex-code-snapshot" / "conversations"
            conv_dir.mkdir(parents=True)
            (conv_dir / "main.json").write_text(
                json.dumps(
                    _conversation()
                    if outcome == "conversion error"
                    else {"history": []}
                )
            )
        if outcome == "conversion error":

            def fail_conversion(*args, **kwargs):
                raise ValueError("invalid conversation")

            monkeypatch.setattr(
                "harbor.agents.installed.cortex_code._convert_conversation_to_trajectory",
                fail_conversion,
            )
        CortexCode(logs_dir=temp_dir).populate_context_post_run(AgentContext())
        assert not path.exists()

    def test_does_not_overwrite_trajectory_created_after_cleanup(
        self, temp_dir, monkeypatch
    ):
        conv_dir = temp_dir / "cortex-code-snapshot" / "conversations"
        conv_dir.mkdir(parents=True)
        (conv_dir / "main.json").write_text(json.dumps(_conversation()))
        path = temp_dir / "trajectory.json"

        def convert(*args, **kwargs):
            path.write_text("new owner")
            return _convert_conversation_to_trajectory(*args, **kwargs)

        monkeypatch.setattr(
            "harbor.agents.installed.cortex_code._convert_conversation_to_trajectory",
            convert,
        )
        CortexCode(logs_dir=temp_dir).populate_context_post_run(AgentContext())
        assert path.read_text() == "new owner"
