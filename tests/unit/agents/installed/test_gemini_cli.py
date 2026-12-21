"""Unit tests for the Gemini CLI agent (trajectory support + OAuth auth)."""

import base64
import json
from pathlib import Path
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


@pytest.fixture
def gemini_pricing(monkeypatch):
    import litellm

    monkeypatch.setattr(
        litellm,
        "model_cost",
        {
            "google/gemini-3-pro": {
                "input_cost_per_token": 0.125,
                "output_cost_per_token": 0.25,
                "cache_read_input_token_cost": None,
            },
            "gemini/gemini-3-pro": {
                "input_cost_per_token": 0.25,
                "output_cost_per_token": 0.5,
                "cache_read_input_token_cost": 0.125,
            },
            "gemini-3-pro": {
                "input_cost_per_token": 0.5,
                "output_cost_per_token": 1.0,
            },
            "gemini/gemini-3-flash": {
                "input_cost_per_token": 0.0625,
                "output_cost_per_token": 0.125,
                "cache_read_input_token_cost": 0.0,
            },
            "gemini-3.1-flash-lite": {
                "input_cost_per_token": 0.0,
                "output_cost_per_token": 0.0,
                "cache_read_input_token_cost": 0.125,
            },
        },
    )


@pytest.mark.parametrize("invalid_token", [None, True, False, 7.0, "7"])
def test_token_counts_ignore_non_integer_values(
    temp_dir, gemini_pricing, invalid_token
):
    agent = GeminiCli(logs_dir=temp_dir, model_name="google/gemini-3-pro")
    valid_tokens = {"input": 12, "output": 3, "cached": 4, "thoughts": 2, "tool": 1}
    messages = [
        {
            "type": "gemini",
            "content": "Empty usage",
            "tokens": dict.fromkeys(valid_tokens, invalid_token),
        },
        {"type": "gemini", "content": "Valid usage", "tokens": valid_tokens},
    ]
    (temp_dir / "gemini-cli.trajectory.json").write_text(
        json.dumps({"sessionId": "session-1", "messages": messages})
    )

    context = AgentContext()
    agent.populate_context_post_run(context)

    assert context.n_input_tokens == 12
    assert context.n_output_tokens == 6
    assert context.n_cache_tokens == 4
    assert context.cost_usd == 3.0

    trajectory = json.loads((temp_dir / "trajectory.json").read_text())
    invalid, valid = [step["metrics"] for step in trajectory["steps"]]
    for name in ("prompt_tokens", "completion_tokens", "cached_tokens"):
        assert type(invalid[name]) is int and invalid[name] == 0
    assert invalid["extra"] == {"thoughts_tokens": 0, "tool_tokens": 0}
    assert all(type(value) is int for value in invalid["extra"].values())
    assert valid["prompt_tokens"] == 12
    assert valid["completion_tokens"] == 6
    assert valid["cached_tokens"] == 4
    assert valid["extra"] == {"thoughts_tokens": 2, "tool_tokens": 1}
    final = trajectory["final_metrics"]
    assert final["total_prompt_tokens"] == 12
    assert final["total_completion_tokens"] == 6
    assert final["total_cached_tokens"] == 4


def test_jsonl_preserves_unidentified_messages_and_rewinds(temp_dir):
    agent = GeminiCli(logs_dir=temp_dir)
    records = [
        {"sessionId": "session-1"},
        {"type": "user", "content": "First"},
        {"type": "message_update", "id": "keep", "tokens": {"output": 2}},
        {"type": "gemini", "id": "keep", "content": "Draft", "tokens": {"input": 12}},
        {"type": "user", "id": "", "content": "Empty ID 1"},
        {"type": "gemini", "id": "", "content": "Empty ID 2"},
        {"type": "user", "id": None, "content": "Null ID"},
        {"type": "gemini", "id": 42, "content": "Numeric ID"},
        {"type": "user", "id": 42, "content": "Repeated numeric ID"},
        {"type": "user", "id": [], "content": "List ID"},
        {"type": "message_update", "id": "", "content": "Ignore this"},
        {"type": "message_update", "id": 42, "content": "Ignore this"},
        {
            "type": "message_update",
            "id": "keep",
            "content": "Updated",
            "tokens": {"cached": 3},
        },
        {"type": "gemini", "id": "later", "content": "Discarded"},
        {"type": "user", "content": "Discarded anonymous message"},
        {"$rewindTo": "later"},
        {"type": "gemini", "id": "later", "content": "Resumed"},
        {"type": "message_update", "id": "later", "tokens": {"output": 1}},
        {"type": "user", "content": "Last"},
    ]
    path = temp_dir / "gemini-cli.trajectory.jsonl"
    path.write_text("\n".join(json.dumps(record) for record in records))

    session = agent._load_gemini_session(path)

    assert session is not None
    assert session["sessionId"] == "session-1"
    messages = session["messages"]
    assert [message["content"] for message in messages] == [
        "First",
        "Updated",
        "Empty ID 1",
        "Empty ID 2",
        "Null ID",
        "Numeric ID",
        "Repeated numeric ID",
        "List ID",
        "Resumed",
        "Last",
    ]
    assert messages[1]["tokens"] == {"input": 12, "output": 2, "cached": 3}
    assert messages[-2]["tokens"] == {"output": 1}


def test_jsonl_with_no_metadata_or_identified_messages(temp_dir):
    messages = [
        {"type": "user", "content": "Hi"},
        {"type": "gemini", "content": "Hello"},
    ]
    path = temp_dir / "gemini-cli.trajectory.jsonl"
    path.write_text("\n".join(json.dumps(message) for message in messages))

    session = GeminiCli(logs_dir=temp_dir)._load_gemini_session(path)

    assert session is not None
    assert session["messages"] == messages


@pytest.mark.parametrize(
    ("model_name", "expected_cost"),
    [
        (None, 1.5),
        ("gemini-3-pro", 6.0),
        ("vertex_ai/gemini-3-pro", 2.5),
        ("gemini-3-flash", 0.5),
        ("vertex_ai/gemini-3-flash", 0.5),
        ("vertex_ai/gemini-3.1-flash-lite", 0.5),
    ],
)
def test_pricing_lookup_and_zero_rates(
    temp_dir, gemini_pricing, model_name, expected_cost
):
    agent = GeminiCli(logs_dir=temp_dir, model_name="google/gemini-3-pro")

    assert (
        agent._compute_cost_from_pricing(8, 2, 4, model_name=model_name)
        == expected_cost
    )


@pytest.mark.parametrize(
    ("unknown_tokens", "expected_total"),
    [
        ({"input": 0}, 8.0),
        ({"input": 1}, None),
        ({"output": 1}, None),
        ({"cached": 1}, None),
    ],
)
def test_atif_step_costs_and_total(
    temp_dir, gemini_pricing, unknown_tokens, expected_total
):
    agent = GeminiCli(logs_dir=temp_dir, model_name="google/gemini-3-pro")
    tokens = {"input": 8, "output": 2, "cached": 4}
    messages = [
        {"type": "gemini", "model": "gemini-3-pro", "tokens": tokens},
        {"type": "gemini", "model": "gemini-3-flash", "tokens": tokens},
        {"type": "gemini", "tokens": tokens},
        {"type": "gemini", "model": "unknown-model", "tokens": unknown_tokens},
    ]
    (temp_dir / "gemini-cli.trajectory.json").write_text(
        json.dumps({"sessionId": "session-1", "messages": messages})
    )
    context = AgentContext()
    agent.populate_context_post_run(context)

    trajectory = json.loads((temp_dir / "trajectory.json").read_text())
    assert [step["metrics"].get("cost_usd") for step in trajectory["steps"]] == [
        6.0,
        0.5,
        1.5,
        None,
    ]
    assert trajectory["final_metrics"].get("total_cost_usd") == expected_total
    assert context.cost_usd == (
        (24 + unknown_tokens.get("input", 0)) * 0.125
        + (6 + unknown_tokens.get("output", 0)) * 0.25
    )
