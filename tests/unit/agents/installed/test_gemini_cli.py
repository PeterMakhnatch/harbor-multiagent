"""Unit tests for the Gemini CLI agent (trajectory support + OAuth auth)."""

import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from harbor.agents.installed.gemini_cli import GeminiCli
from harbor.models.agent.context import AgentContext

_OAUTH_MODEL = "google/gemini-3.1-pro-preview"


class TestGeminiCliSaveImage:
    """Test the _save_image method for extracting images from trajectories."""

    def test_save_image_creates_directory_and_file(self, temp_dir):
        """Test that _save_image creates the images directory and saves the file."""
        agent = GeminiCli(logs_dir=temp_dir)

        # Create a simple 1x1 red PNG image (base64 encoded)
        # This is a minimal valid PNG
        png_data = base64.b64encode(
            bytes.fromhex(
                "89504e470d0a1a0a0000000d49484452000000010000000108020000009"
                "0774de60000000c4944415408d763f8cfc0c0c000030001010018dd8db4"
                "0000000049454e44ae426082"
            )
        ).decode()

        result_path, media_type = agent._save_image(
            image_data=png_data,
            mime_type="image/png",
            step_id=1,
            obs_index=0,
        )

        assert result_path == "images/step_1_obs_0_img_0.png"
        assert media_type == "image/png"

        # Verify the file was created
        image_path = temp_dir / "images" / "step_1_obs_0_img_0.png"
        assert image_path.exists()
        assert image_path.stat().st_size > 0

    def test_save_image_handles_jpeg(self, temp_dir):
        """Test that _save_image correctly handles JPEG images."""
        agent = GeminiCli(logs_dir=temp_dir)

        # Create minimal JPEG data (just the header for testing)
        jpeg_data = base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF").decode()

        result_path, media_type = agent._save_image(
            image_data=jpeg_data,
            mime_type="image/jpeg",
            step_id=2,
            obs_index=1,
        )

        assert result_path == "images/step_2_obs_1_img_0.jpg"
        assert media_type == "image/jpeg"

    def test_save_image_with_image_index(self, temp_dir):
        """Test that _save_image correctly uses image_index for unique filenames."""
        agent = GeminiCli(logs_dir=temp_dir)

        png_data = base64.b64encode(
            bytes.fromhex(
                "89504e470d0a1a0a0000000d49484452000000010000000108020000009"
                "0774de60000000c4944415408d763f8cfc0c0c000030001010018dd8db4"
                "0000000049454e44ae426082"
            )
        ).decode()

        # Save multiple images with different image indices
        result_path_0, _ = agent._save_image(png_data, "image/png", 1, 0, 0)
        result_path_1, _ = agent._save_image(png_data, "image/png", 1, 0, 1)
        result_path_2, _ = agent._save_image(png_data, "image/png", 1, 0, 2)

        assert result_path_0 == "images/step_1_obs_0_img_0.png"
        assert result_path_1 == "images/step_1_obs_0_img_1.png"
        assert result_path_2 == "images/step_1_obs_0_img_2.png"

        # Verify all files exist
        assert (temp_dir / "images" / "step_1_obs_0_img_0.png").exists()
        assert (temp_dir / "images" / "step_1_obs_0_img_1.png").exists()
        assert (temp_dir / "images" / "step_1_obs_0_img_2.png").exists()

    def test_save_image_handles_invalid_base64(self, temp_dir):
        """Test that _save_image returns None for invalid base64 data."""
        agent = GeminiCli(logs_dir=temp_dir)

        result_path, media_type = agent._save_image(
            image_data="not-valid-base64!!!",
            mime_type="image/png",
            step_id=1,
            obs_index=0,
        )

        assert result_path is None
        assert media_type is None

    def test_save_image_handles_unsupported_mime_type(self, temp_dir):
        """Test that _save_image returns None for unsupported MIME types."""
        agent = GeminiCli(logs_dir=temp_dir)

        # Create valid base64 data
        valid_data = base64.b64encode(b"some image data").decode()

        result_path, media_type = agent._save_image(
            image_data=valid_data,
            mime_type="image/bmp",  # Unsupported MIME type
            step_id=1,
            obs_index=0,
        )

        assert result_path is None
        assert media_type is None

        # Also test other unsupported types
        result_path, media_type = agent._save_image(
            image_data=valid_data,
            mime_type="image/tiff",
            step_id=1,
            obs_index=0,
        )

        assert result_path is None
        assert media_type is None


class TestGeminiCliConvertTrajectory:
    """Test the _convert_gemini_to_atif method for multimodal trajectories."""

    def test_convert_text_only_trajectory(self, temp_dir):
        """Test converting a text-only Gemini trajectory."""
        agent = GeminiCli(logs_dir=temp_dir)

        gemini_trajectory = {
            "sessionId": "test-session",
            "messages": [
                {
                    "type": "user",
                    "content": "Hello",
                    "timestamp": "2026-01-26T12:00:00Z",
                },
                {
                    "type": "gemini",
                    "content": "Hi there!",
                    "timestamp": "2026-01-26T12:00:01Z",
                    "model": "gemini-3-flash-preview",
                    "tokens": {"input": 10, "output": 5},
                },
            ],
        }

        trajectory = agent._convert_gemini_to_atif(gemini_trajectory)

        assert trajectory is not None
        assert trajectory.schema_version == "ATIF-v1.7"
        assert trajectory.session_id == "test-session"
        assert len(trajectory.steps) == 2
        assert trajectory.steps[0].source == "user"
        assert trajectory.steps[1].source == "agent"
        assert not trajectory.has_multimodal_content()

    def test_thoughts_do_not_fill_empty_assistant_message(self, temp_dir):
        agent = GeminiCli(logs_dir=temp_dir)

        gemini_trajectory = {
            "sessionId": "test-reasoning-only",
            "messages": [
                {
                    "type": "gemini",
                    "content": "",
                    "timestamp": "2026-01-26T12:00:01Z",
                    "model": "gemini-3-flash-preview",
                    "thoughts": [
                        {
                            "subject": "Plan",
                            "description": "Inspect the workspace first.",
                        }
                    ],
                }
            ],
        }

        trajectory = agent._convert_gemini_to_atif(gemini_trajectory)

        assert trajectory is not None
        step = trajectory.steps[0]
        assert step.message == ""
        assert step.reasoning_content == "Plan: Inspect the workspace first."

    def test_convert_trajectory_with_image_tool_call(self, temp_dir):
        """Test converting a Gemini trajectory that includes image data."""
        agent = GeminiCli(logs_dir=temp_dir)

        # Create a minimal valid PNG for testing
        png_bytes = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108020000009"
            "0774de60000000c4944415408d763f8cfc0c0c000030001010018dd8db4"
            "0000000049454e44ae426082"
        )
        png_base64 = base64.b64encode(png_bytes).decode()

        gemini_trajectory = {
            "sessionId": "test-multimodal",
            "messages": [
                {
                    "type": "user",
                    "content": "Describe the image",
                    "timestamp": "2026-01-26T12:00:00Z",
                },
                {
                    "type": "gemini",
                    "content": "I will read the image.",
                    "timestamp": "2026-01-26T12:00:01Z",
                    "model": "gemini-3-flash-preview",
                    "toolCalls": [
                        {
                            "id": "call_1",
                            "name": "read_file",
                            "args": {"file_path": "/workspace/image.png"},
                            "result": [
                                {
                                    "functionResponse": {
                                        "id": "call_1",
                                        "name": "read_file",
                                        "response": {
                                            "output": "Binary content provided (1 item(s))."
                                        },
                                        "parts": [
                                            {
                                                "inlineData": {
                                                    "mimeType": "image/png",
                                                    "data": png_base64,
                                                }
                                            }
                                        ],
                                    }
                                }
                            ],
                        }
                    ],
                    "tokens": {"input": 100, "output": 50},
                },
            ],
        }

        trajectory = agent._convert_gemini_to_atif(gemini_trajectory)

        assert trajectory is not None
        assert trajectory.schema_version == "ATIF-v1.7"
        assert len(trajectory.steps) == 2

        # Check the agent step has multimodal observation
        agent_step = trajectory.steps[1]
        assert agent_step.source == "agent"
        assert agent_step.observation is not None
        assert len(agent_step.observation.results) == 1

        obs_content = agent_step.observation.results[0].content
        assert isinstance(obs_content, list)  # Multimodal content is a list
        assert len(obs_content) == 2  # Text + Image

        # Check text part
        assert obs_content[0].type == "text"
        assert "Binary content" in obs_content[0].text

        # Check image part
        assert obs_content[1].type == "image"
        assert obs_content[1].source.media_type == "image/png"
        assert obs_content[1].source.path == "images/step_2_obs_0_img_0.png"

        # Verify the image file was created
        image_path = temp_dir / "images" / "step_2_obs_0_img_0.png"
        assert image_path.exists()

        # Verify trajectory reports multimodal content
        assert trajectory.has_multimodal_content()

    def test_convert_trajectory_without_image_parts(self, temp_dir):
        """Test that trajectories without image parts remain text-only."""
        agent = GeminiCli(logs_dir=temp_dir)

        gemini_trajectory = {
            "sessionId": "test-text-tool",
            "messages": [
                {
                    "type": "user",
                    "content": "List files",
                    "timestamp": "2026-01-26T12:00:00Z",
                },
                {
                    "type": "gemini",
                    "content": "I will list the files.",
                    "timestamp": "2026-01-26T12:00:01Z",
                    "model": "gemini-3-flash-preview",
                    "toolCalls": [
                        {
                            "id": "call_1",
                            "name": "list_files",
                            "args": {"path": "/workspace"},
                            "result": [
                                {
                                    "functionResponse": {
                                        "id": "call_1",
                                        "name": "list_files",
                                        "response": {"output": "file1.txt\nfile2.txt"},
                                        "parts": [],  # No image parts
                                    }
                                }
                            ],
                        }
                    ],
                    "tokens": {"input": 50, "output": 25},
                },
            ],
        }

        trajectory = agent._convert_gemini_to_atif(gemini_trajectory)

        assert trajectory is not None
        agent_step = trajectory.steps[1]
        obs_content = agent_step.observation.results[0].content

        # Should be text-only (string, not list)
        assert isinstance(obs_content, str)
        assert "file1.txt" in obs_content
        assert not trajectory.has_multimodal_content()

    def test_convert_empty_trajectory(self, temp_dir):
        """Test that empty trajectories return None."""
        agent = GeminiCli(logs_dir=temp_dir)

        gemini_trajectory = {"sessionId": "empty", "messages": []}

        trajectory = agent._convert_gemini_to_atif(gemini_trajectory)
        assert trajectory is None


@pytest.mark.parametrize("suffix", ["jsonl", "json"])
def test_session_symlink_outside_logs_is_ignored(tmp_path, suffix):
    logs = tmp_path / "logs"
    logs.mkdir()
    target = tmp_path / "session"
    target.write_text('{"messages":[{"type":"gemini","tokens":{"input":17}}]}')
    (logs / f"gemini-cli.trajectory.{suffix}").symlink_to(target)

    context = AgentContext()
    GeminiCli(logs_dir=logs).populate_context_post_run(context)

    assert context.n_input_tokens is None
    assert not (logs / "trajectory.json").exists()


@pytest.mark.parametrize("link_directory", [True, False], ids=["directory", "file"])
def test_image_symlink_does_not_modify_target(tmp_path, link_directory):
    logs = tmp_path / "logs"
    logs.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = external / "step_1_obs_0_img_0.png"
    target.write_bytes(b"original")
    images = logs / "images"
    if link_directory:
        images.symlink_to(external, target_is_directory=True)
    else:
        images.mkdir()
        (images / target.name).symlink_to(target)

    result = GeminiCli(logs_dir=logs)._save_image("YWJj", "image/png", 1, 0)

    assert result == (None, None)
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize(("data", "mime"), [(b"YWJj", "image/png"), ("YWJj", [])])
def test_image_fields_require_strings(tmp_path, data, mime):
    assert GeminiCli(logs_dir=tmp_path)._save_image(data, mime, 1, 0) == (None, None)
    assert not (tmp_path / "images" / "step_1_obs_0_img_0.png").exists()


def test_trajectory_symlink_is_replaced_not_followed(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    target = tmp_path / "external"
    target.write_text("original")
    trajectory = logs / "trajectory.json"
    trajectory.symlink_to(target)
    (logs / "gemini-cli.trajectory.json").write_text(
        '{"messages":[{"type":"user","content":"current"}]}'
    )

    GeminiCli(logs_dir=logs).populate_context_post_run(AgentContext())

    assert not trajectory.is_symlink()
    assert json.loads(trajectory.read_text())["steps"][0]["message"] == "current"
    assert target.read_text() == "original"


@pytest.mark.parametrize("session", [None, "broken JSON", "", '{"messages":[]}'])
def test_stale_trajectory_is_removed_without_usable_session(tmp_path, session):
    trajectory = tmp_path / "trajectory.json"
    trajectory.write_text('{"session_id":"stale"}')
    if session is not None:
        (tmp_path / "gemini-cli.trajectory.jsonl").write_text(session)

    GeminiCli(logs_dir=tmp_path).populate_context_post_run(AgentContext())

    assert not trajectory.exists()


def test_jsonl_updates_and_rewind_feed_context_and_trajectory(tmp_path):
    agent = GeminiCli(logs_dir=tmp_path)
    path = tmp_path / "gemini-cli.trajectory.jsonl"
    records = [
        {"$set": {"sessionId": "current"}},
        {"type": "user", "id": "u", "content": "start"},
        {"type": "message_update", "id": "g", "tokens": {"tool": 2}},
        {"type": "gemini", "id": "g", "content": "draft", "tokens": {"input": 12}},
        {"type": "message_update", "id": "g", "tokens": {"cached": 3, "thoughts": 4}},
        {"type": "gemini", "id": "discard", "tokens": {"input": 999}},
        {"$rewindTo": "discard"},
        {"type": "message_update", "id": "g", "content": "answer"},
        {"type": "gemini", "id": "end", "content": "done", "tokens": {"output": 7}},
    ]
    path.write_text("\n".join(map(json.dumps, records)))
    session = agent._load_gemini_session(path)
    assert session["sessionId"] == "current"
    assert [m["id"] for m in session["messages"]] == ["u", "g", "end"]
    assert session["messages"][1]["tokens"] == {
        "input": 12,
        "cached": 3,
        "thoughts": 4,
        "tool": 2,
    }

    context = AgentContext()
    agent.populate_context_post_run(context)

    atif = json.loads((tmp_path / "trajectory.json").read_text())
    assert atif["session_id"] == "current"
    assert [step["message"] for step in atif["steps"]] == ["start", "answer", "done"]
    totals = atif["final_metrics"]
    assert totals["total_prompt_tokens"] == context.n_input_tokens == 12
    assert totals["total_completion_tokens"] == context.n_output_tokens == 13
    assert totals["total_cached_tokens"] == context.n_cache_tokens == 3


def test_session_loader_recovers_valid_records_after_bad_json(tmp_path):
    agent = GeminiCli(logs_dir=tmp_path)
    path = tmp_path / "session"
    assert agent._load_gemini_session(path) is None
    too_deep = b"[" * (sys.getrecursionlimit() + 1)
    path.write_bytes(too_deep + b"]" * len(too_deep))
    assert agent._load_gemini_session(path) is None
    path.write_bytes(
        too_deep + b'\nnull\n{"type":[]}\n{"$set":{"sessionId":42}}\n'
        b'{"type":"user","id":"u","content":"\xff"}'
    )

    session = agent._load_gemini_session(path)

    assert session["sessionId"] == "unknown"
    assert [m["content"] for m in session["messages"]] == ["\ufffd"]


@pytest.mark.parametrize("payload", ['{"messages":{}}', '{"messages":1}', '["noise"]'])
def test_no_trajectory_for_invalid_message_collection(tmp_path, payload):
    agent = GeminiCli(logs_dir=tmp_path)
    path = tmp_path / "gemini-cli.trajectory.json"
    path.write_text(payload)
    assert agent._load_gemini_session(path) is None
    data = json.loads(payload)
    if isinstance(data, dict):
        assert agent._convert_gemini_to_atif(data) is None
    agent.populate_context_post_run(AgentContext())
    assert not (tmp_path / "trajectory.json").exists()


@pytest.mark.parametrize("bad", [True, -5, 2.5, "7", None, [], {}])
def test_invalid_counts_do_not_contribute_to_usage(tmp_path, bad):
    fields = ("input", "output", "tool", "thoughts", "cached")
    messages = [
        None,
        {"type": "gemini", "tokens": "invalid"},
        {"type": "gemini", "tokens": dict.fromkeys(fields, bad)},
        {"type": "gemini", "tokens": dict(zip(fields, (11, 2, 3, 4, 5), strict=True))},
    ]
    (tmp_path / "gemini-cli.trajectory.json").write_text(
        json.dumps({"messages": messages})
    )
    context = AgentContext()
    GeminiCli(logs_dir=tmp_path).populate_context_post_run(context)

    atif = json.loads((tmp_path / "trajectory.json").read_text())
    missing, invalid, valid = atif["steps"]
    assert "metrics" not in missing
    counts = invalid["metrics"]
    assert (
        counts["prompt_tokens"]
        == counts["completion_tokens"]
        == counts["cached_tokens"]
        == 0
    )
    assert counts["extra"] == {"thoughts_tokens": 0, "tool_tokens": 0}
    totals = atif["final_metrics"]
    assert totals["total_prompt_tokens"] == context.n_input_tokens == 11
    assert totals["total_completion_tokens"] == context.n_output_tokens == 9
    assert totals["total_cached_tokens"] == context.n_cache_tokens == 5
    assert valid["metrics"]["extra"] == {"thoughts_tokens": 4, "tool_tokens": 3}


@pytest.mark.parametrize("session_id", [[], ""])
def test_malformed_fields_do_not_discard_valid_siblings(tmp_path, session_id):
    results = [
        42,
        {"functionResponse": "invalid"},
        {"functionResponse": {"response": [], "parts": 123}},
        {
            "functionResponse": {
                "response": {"output": "kept"},
                "parts": [0, {"inlineData": ["invalid"]}],
            }
        },
        {"functionResponse": {"response": {"output": ["invalid"]}}},
    ]
    messages = [
        {"type": "gemini", "thoughts": 2, "toolCalls": {"invalid": True}},
        {
            "type": "gemini",
            "model": {},
            "content": [{"text": 3}, {"text": "answer"}],
            "thoughts": [
                0,
                {"description": []},
                {"subject": {}, "description": "reason"},
            ],
            "toolCalls": [
                3,
                {"id": [], "name": "invalid"},
                {"id": "invalid", "name": []},
                {"id": "first", "name": "read", "result": 7},
                {"id": "second", "name": "inspect", "args": [1], "result": results},
            ],
        },
    ]
    atif = GeminiCli(logs_dir=tmp_path)._convert_gemini_to_atif(
        {"sessionId": session_id, "messages": messages}
    )

    assert atif.session_id == "unknown"
    empty, step = atif.steps
    assert empty.reasoning_content is None and not empty.tool_calls
    assert step.model_name is None
    assert step.message.strip() == "answer"
    assert step.reasoning_content == "reason"
    assert [(c.tool_call_id, c.arguments) for c in step.tool_calls] == [
        ("first", {}),
        ("second", {}),
    ]
    assert [(r.source_call_id, r.content) for r in step.observation.results] == [
        ("first", None),
        ("second", "kept"),
    ]


@pytest.mark.parametrize(
    ("pricing", "tokens", "expected"),
    [
        ({"input_cost_per_token": float("nan")}, (1, 0, 0), None),
        ({"output_cost_per_token": float("inf")}, (1, 0, 0), None),
        ({"cache_read_input_token_cost": float("-inf")}, (1, 0, 0), None),
        ({"input_cost_per_token": -1}, (1, 0, 0), None),
        ({"input_cost_per_token": "invalid"}, (1, 0, 0), None),
        ({"output_cost_per_token": 1e308}, (0, 2, 0), None),
        ({"input_cost_per_token": 1.0}, (10**400, 0, 0), None),
        ({"input_cost_per_token": 0.5, "output_cost_per_token": 2.0}, (4, 1, 2), 4.0),
        (
            {"input_cost_per_token": 0.5, "cache_read_input_token_cost": 0.0},
            (4, 0, 2),
            1.0,
        ),
    ],
)
def test_cost_estimates(tmp_path, monkeypatch, pricing, tokens, expected):
    agent = GeminiCli(logs_dir=tmp_path, model_name="google/gemini-3-pro")
    litellm = SimpleNamespace(model_cost={"gemini-3-pro": pricing})
    monkeypatch.setitem(sys.modules, "litellm", litellm)
    assert agent._compute_cost_from_pricing(*tokens) == expected


class TestResolveOAuthCredsPath:
    """Test _resolve_oauth_creds_path() priority logic."""

    def test_default_returns_none(self, tmp_path, monkeypatch, temp_dir):
        """Default (no env vars) returns None even if ~/.gemini creds exist."""
        gemini_dir = tmp_path / ".gemini"
        gemini_dir.mkdir()
        (gemini_dir / "oauth_creds.json").write_text("{}")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent._resolve_oauth_creds_path() is None

    def test_explicit_path_via_env(self, tmp_path, monkeypatch, temp_dir):
        """GEMINI_OAUTH_CREDS_PATH env var selects a specific oauth_creds.json."""
        creds_file = tmp_path / "custom-creds.json"
        creds_file.write_text("{}")
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent._resolve_oauth_creds_path() == creds_file

    def test_explicit_path_via_extra_env(self, tmp_path, monkeypatch, temp_dir):
        """GEMINI_OAUTH_CREDS_PATH via extra_env (--ae) works."""
        creds_file = tmp_path / "custom-creds.json"
        creds_file.write_text("{}")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(
            logs_dir=temp_dir,
            model_name=_OAUTH_MODEL,
            extra_env={"GEMINI_OAUTH_CREDS_PATH": str(creds_file)},
        )
        assert agent._resolve_oauth_creds_path() == creds_file

    def test_explicit_path_missing_raises(self, monkeypatch, temp_dir):
        """GEMINI_OAUTH_CREDS_PATH pointing to nonexistent file raises."""
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", "/tmp/does-not-exist.json")
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        with pytest.raises(ValueError, match="non-existent file"):
            agent._resolve_oauth_creds_path()

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes"])
    def test_force_oauth_truthy_uses_home(self, value, tmp_path, monkeypatch, temp_dir):
        """Truthy GEMINI_FORCE_OAUTH uses ~/.gemini/oauth_creds.json."""
        gemini_dir = tmp_path / ".gemini"
        gemini_dir.mkdir()
        (gemini_dir / "oauth_creds.json").write_text("{}")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_FORCE_OAUTH", value)
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent._resolve_oauth_creds_path() == gemini_dir / "oauth_creds.json"

    @pytest.mark.parametrize("value", ["0", "false", "FALSE", "no"])
    def test_force_oauth_falsy_returns_none(
        self, value, tmp_path, monkeypatch, temp_dir
    ):
        """Falsy GEMINI_FORCE_OAUTH does not use ~/.gemini/oauth_creds.json."""
        gemini_dir = tmp_path / ".gemini"
        gemini_dir.mkdir()
        (gemini_dir / "oauth_creds.json").write_text("{}")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_FORCE_OAUTH", value)
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent._resolve_oauth_creds_path() is None

    def test_force_oauth_missing_raises(self, tmp_path, monkeypatch, temp_dir):
        """Truthy GEMINI_FORCE_OAUTH with missing ~/.gemini creds raises."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_FORCE_OAUTH", "true")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        with pytest.raises(ValueError, match="does not exist"):
            agent._resolve_oauth_creds_path()

    def test_force_oauth_invalid_raises(self, monkeypatch, temp_dir):
        """Invalid GEMINI_FORCE_OAUTH values raise instead of being ignored."""
        monkeypatch.setenv("GEMINI_FORCE_OAUTH", "sometimes")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        with pytest.raises(ValueError, match="cannot parse"):
            agent._resolve_oauth_creds_path()


class TestModelConnectionAuthType:
    """Test Gemini authentication routing through model access."""

    def test_api_key_selects_gemini_api_key(self, monkeypatch, temp_dir):
        """GEMINI_API_KEY selects the gemini-api-key auth method."""
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent.model_connection.provider == "gemini"
        assert agent.model_connection.api_key == "test-key"

    def test_google_api_key_selects_gemini_api_key(self, monkeypatch, temp_dir):
        """GOOGLE_API_KEY also selects the gemini-api-key auth method."""
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setenv("GOOGLE_API_KEY", "test-key")

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent.model_connection.provider == "gemini"
        assert agent.model_connection.api_key == "test-key"

    def test_vertex_flag_selects_vertex_ai(self, monkeypatch, temp_dir):
        """A truthy GOOGLE_GENAI_USE_VERTEXAI selects the vertex-ai method."""
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent.model_connection.provider is None

    def test_vertex_takes_precedence_over_api_key(self, monkeypatch, temp_dir):
        """Vertex wins when both the Vertex flag and an API key are present."""
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent.model_connection.provider is None

    def test_api_key_via_extra_env(self, monkeypatch, temp_dir):
        """GEMINI_API_KEY supplied via extra_env (--ae) is detected."""
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

        agent = GeminiCli(
            logs_dir=temp_dir,
            model_name=_OAUTH_MODEL,
            extra_env={"GEMINI_API_KEY": "test-key"},
        )
        assert agent.model_connection.provider == "gemini"
        assert agent.model_connection.api_key == "test-key"

    def test_no_credentials_returns_none(self, monkeypatch, temp_dir):
        """With no recognized credentials, selection is left to the CLI."""
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        assert agent.model_connection.provider == "gemini"
        assert agent.model_connection.api_key is None


class TestGeminiRunAuth:
    """Test that run() wires auth correctly."""

    @pytest.mark.asyncio
    async def test_uploads_oauth_creds_when_present(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """When oauth_creds.json exists, it's uploaded to the container."""
        creds_file = tmp_path / "oauth_creds.json"
        creds_file.write_text(json.dumps({"access_token": "tok"}))
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        await agent.run("do something", mock_env, AsyncMock())

        mock_env.upload_file.assert_called_once()
        assert str(mock_env.upload_file.call_args[0][0]) == str(creds_file)
        assert (
            mock_env.upload_file.call_args[0][1]
            == "/tmp/gemini-secrets/oauth_creds.json"
        )

        # Should chown the uploaded file
        root_exec_calls = [
            c
            for c in mock_env.exec.call_args_list
            if c.kwargs.get("user") == "root" and "chown" in c.kwargs.get("command", "")
        ]
        assert len(root_exec_calls) == 1

    @pytest.mark.asyncio
    async def test_skips_chown_when_no_default_user(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """When default_user is None, skip chown."""
        creds_file = tmp_path / "oauth_creds.json"
        creds_file.write_text("{}")
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = None
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        await agent.run("do something", mock_env, AsyncMock())

        mock_env.upload_file.assert_called_once()
        # No chown call
        root_exec_calls = [
            c
            for c in mock_env.exec.call_args_list
            if c.kwargs.get("user") == "root" and "chown" in c.kwargs.get("command", "")
        ]
        assert len(root_exec_calls) == 0

    @pytest.mark.asyncio
    async def test_uses_api_key_when_no_oauth_creds(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """When no oauth_creds.json, uses GEMINI_API_KEY (no upload)."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        await agent.run("do something", mock_env, AsyncMock())

        mock_env.upload_file.assert_not_called()

        # Run command should carry GEMINI_API_KEY
        run_call = next(
            c
            for c in mock_env.exec.call_args_list
            if "GEMINI_API_KEY" in c.kwargs["env"]
        )
        assert run_call.kwargs["env"]["GEMINI_API_KEY"] == "test-key"

    @pytest.mark.asyncio
    async def test_pins_api_key_auth_in_settings(self, tmp_path, monkeypatch, temp_dir):
        """API-key runs pre-select gemini-api-key auth in settings.json so
        headless mode does not fail with "Invalid auth method selected"."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        await agent.run("do something", mock_env, AsyncMock())

        settings_call = next(
            c
            for c in mock_env.exec.call_args_list
            if "settings.json" in c.kwargs["command"]
        )
        assert "gemini-api-key" in settings_call.kwargs["command"]

    @pytest.mark.asyncio
    async def test_pins_oauth_personal_auth_in_settings(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """OAuth runs pre-select oauth-personal auth in settings.json."""
        creds_file = tmp_path / "oauth_creds.json"
        creds_file.write_text(json.dumps({"access_token": "tok"}))
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")
        await agent.run("do something", mock_env, AsyncMock())

        settings_call = next(
            c
            for c in mock_env.exec.call_args_list
            if "settings.json" in c.kwargs["command"]
        )
        assert "oauth-personal" in settings_call.kwargs["command"]


class TestGeminiAcpAuth:
    """acp_install()/acp_teardown() mirror run()'s auth wiring: the ACP-spawned
    CLI is headless too, so auth is resolved and pinned the same way."""

    @staticmethod
    def _mock_env(probe_stdout: str = "none:/usr/bin/node:/usr/bin/gemini"):
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        # acp_install's binary probe parses this stdout.
        mock_env.exec.return_value = AsyncMock(
            return_code=0, stdout=probe_stdout, stderr=""
        )
        return mock_env

    @pytest.mark.asyncio
    async def test_acp_install_uploads_oauth_creds_and_pins_auth(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """Configured OAuth creds are injected and oauth-personal pre-selected."""
        creds_file = tmp_path / "oauth_creds.json"
        creds_file.write_text(json.dumps({"access_token": "tok"}))
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = self._mock_env()
        await agent.acp_install(mock_env)

        mock_env.upload_file.assert_called_once()
        assert str(mock_env.upload_file.call_args[0][0]) == str(creds_file)
        settings_call = next(
            c
            for c in mock_env.exec.call_args_list
            if "settings.json" in c.kwargs["command"]
        )
        assert "oauth-personal" in settings_call.kwargs["command"]

    @pytest.mark.asyncio
    async def test_acp_install_pins_env_auth_without_oauth(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """Env-credential setups pre-select their auth method, no upload."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = self._mock_env()
        await agent.acp_install(mock_env)

        mock_env.upload_file.assert_not_called()
        settings_call = next(
            c
            for c in mock_env.exec.call_args_list
            if "settings.json" in c.kwargs["command"]
        )
        assert "gemini-api-key" in settings_call.kwargs["command"]

    @staticmethod
    def _root_link_command(mock_env) -> str:
        link_call = next(
            c for c in mock_env.exec.call_args_list if c.kwargs.get("user") == "root"
        )
        return link_call.kwargs["command"]

    @pytest.mark.asyncio
    async def test_acp_install_exposes_node_when_image_has_none(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """Without a system node, gemini is pinned and node is symlinked."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = self._mock_env("none:/home/agent/.nvm/node:/home/agent/.nvm/gemini")
        await agent.acp_install(mock_env)

        command = self._root_link_command(mock_env)
        assert "/usr/local/bin/gemini" in command
        assert "/home/agent/.nvm/node" in command
        assert "/usr/local/bin/node" in command

    @pytest.mark.asyncio
    async def test_acp_install_leaves_system_node_alone(
        self, tmp_path, monkeypatch, temp_dir
    ):
        """A pre-existing system node stays first on PATH; gemini is pinned to
        the node it was installed with instead of relying on PATH order."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)

        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = self._mock_env(
            "/usr/bin/node:/home/agent/.nvm/node:/home/agent/.nvm/gemini"
        )
        await agent.acp_install(mock_env)

        command = self._root_link_command(mock_env)
        assert "/usr/local/bin/gemini" in command
        # A bare symlink would never reference the node interpreter; only the
        # pinned wrapper does.
        assert "/home/agent/.nvm/node" in command
        assert "/usr/local/bin/node" not in command

    @pytest.mark.asyncio
    async def test_acp_teardown_removes_oauth_material(self, temp_dir):
        """Injected OAuth creds must not outlive the ACP session."""
        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)
        mock_env = AsyncMock()
        mock_env.default_user = "agent"
        mock_env.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")

        await agent.acp_teardown(mock_env)

        cleanup_calls = [
            c
            for c in mock_env.exec.call_args_list
            if "oauth_creds.json" in c.kwargs.get("command", "")
        ]
        assert len(cleanup_calls) == 1
        assert "/tmp/gemini-secrets" in cleanup_calls[0].kwargs["command"]


class TestGeminiAcpEnv:
    """acp_env() resolves the same env-credential auth run() would, since the
    target's run() never executes in simulated-user trials."""

    def test_copies_env_credentials(self, monkeypatch, temp_dir):
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "proj-1")
        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)

        env = agent.acp_env()
        assert env["GEMINI_API_KEY"] == "test-key"
        assert env["GOOGLE_GENAI_USE_VERTEXAI"] == "true"
        assert env["GOOGLE_CLOUD_PROJECT"] == "proj-1"

    def test_copies_extra_env_credentials(self, monkeypatch, temp_dir):
        monkeypatch.delenv("GEMINI_OAUTH_CREDS_PATH", raising=False)
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        agent = GeminiCli(
            logs_dir=temp_dir,
            model_name=_OAUTH_MODEL,
            extra_env={"GEMINI_API_KEY": "extra-key"},
        )

        assert agent.acp_env()["GEMINI_API_KEY"] == "extra-key"

    def test_oauth_mode_passes_only_project_vars(self, tmp_path, monkeypatch, temp_dir):
        creds_file = tmp_path / "oauth_creds.json"
        creds_file.write_text(json.dumps({"access_token": "tok"}))
        monkeypatch.setenv("GEMINI_OAUTH_CREDS_PATH", str(creds_file))
        monkeypatch.delenv("GEMINI_FORCE_OAUTH", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "proj-1")
        agent = GeminiCli(logs_dir=temp_dir, model_name=_OAUTH_MODEL)

        env = agent.acp_env()
        assert "GEMINI_API_KEY" not in env
        assert env["GOOGLE_CLOUD_PROJECT"] == "proj-1"


class TestAtifV17Augmentation:
    """llm_call_count stamping on converted Gemini trajectories (ATIF v1.7)."""

    def _trajectory(self, temp_dir, messages):
        agent = GeminiCli(logs_dir=temp_dir, model_name="google/gemini-3-pro")
        return agent._convert_gemini_to_atif(
            {"sessionId": "sess-1", "messages": messages}
        )

    def test_agent_steps_carry_llm_call_count(self, temp_dir):
        messages = [
            {"type": "user", "content": "Fix it.", "timestamp": "2026-01-01T00:00:00Z"},
            {
                "type": "gemini",
                "content": "Done.",
                "timestamp": "2026-01-01T00:00:01Z",
                "model": "gemini-3-pro",
                "tokens": {"input": 1200, "output": 30},
            },
        ]
        trajectory = self._trajectory(temp_dir, messages)

        assert trajectory is not None
        agent_step = next(s for s in trajectory.steps if s.source == "agent")
        assert agent_step.llm_call_count == 1
