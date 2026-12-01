#!/usr/bin/env python
"""Unit tests for the trajectory validator API and CLI."""

import json
from pathlib import Path

import pytest

from harbor.utils.trajectory_validator import TrajectoryValidator, validate_trajectory
from tests.conftest import run_validator_cli


class TestTrajectoryValidatorInputs:
    @pytest.fixture
    def trajectory(self):
        return {
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [{"step_id": 1, "source": "user", "message": "a" * 1024}],
        }

    @pytest.mark.parametrize("use_helper", [False, True])
    def test_accepts_long_json_string(self, trajectory, use_helper):
        validate = validate_trajectory if use_helper else TrajectoryValidator().validate

        assert validate(json.dumps(trajectory))

    def test_accepts_golden_trajectory_json_string(self):
        path = Path(__file__).parents[1] / (
            "golden/terminus_2/"
            "hello-world-context-summarization-linear-history.trajectory.json"
        )

        assert validate_trajectory(path.read_text())

    @pytest.mark.parametrize("input_type", ["dict", "path", "string_path"])
    def test_preserves_supported_inputs(self, trajectory, tmp_path, input_type):
        path = tmp_path / "trajectory.json"
        path.write_text(json.dumps(trajectory))
        inputs = {"dict": trajectory, "path": path, "string_path": str(path)}

        assert TrajectoryValidator().validate(inputs[input_type])

    def test_existing_file_takes_precedence_over_json(
        self, trajectory, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        Path("null").write_text(json.dumps(trajectory))

        assert TrajectoryValidator().validate("null")

    @pytest.mark.parametrize("raw", ["{ invalid json }", "{" + " " * 1024])
    def test_reports_invalid_json(self, raw):
        validator = TrajectoryValidator()

        assert not validator.validate(raw)
        assert "not valid JSON" in validator.get_errors()[0]

    def test_reports_schema_errors_in_long_json_string(self, trajectory):
        trajectory["steps"][0]["source"] = "invalid_source"
        validator = TrajectoryValidator()

        assert not validator.validate(json.dumps(trajectory))
        assert any("steps.0.source" in error for error in validator.get_errors())

    def test_rejects_non_object_json(self):
        validator = TrajectoryValidator()

        assert not validator.validate(json.dumps(["a" * 1024]))
        assert validator.get_errors() == ["Trajectory must be a JSON object/dict"]

    @pytest.mark.parametrize("as_string", [False, True])
    def test_reports_missing_file(self, tmp_path, as_string):
        path = tmp_path / "missing.json"
        validator = TrajectoryValidator()

        assert not validator.validate(str(path) if as_string else path)
        if as_string:
            assert "not a valid file path" in validator.get_errors()[0]
        else:
            assert validator.get_errors() == [f"File not found: {path}"]

    def test_preserves_media_directory_and_resets_between_inputs(
        self, trajectory, tmp_path
    ):
        image = tmp_path / "image.png"
        image.write_bytes(b"image")
        trajectory["steps"][0]["message"] = [
            {
                "type": "image",
                "source": {"media_type": "image/png", "path": "image.png"},
            }
        ]
        raw = json.dumps(trajectory)
        path = tmp_path / "trajectory.json"
        path.write_text(raw)
        validator = TrajectoryValidator()

        assert validator.validate(path)
        image.unlink()
        assert not validator.validate(str(path))
        assert "referenced image file does not exist" in validator.get_errors()[0]
        assert validator.validate(raw)
        assert validator.get_errors() == []


class TestTrajectoryValidatorBasics:
    """Basic unit tests for the trajectory validator CLI."""

    def test_validator_rejects_invalid_json(self, tmp_path):
        """Test that validator rejects invalid JSON."""
        invalid_file = tmp_path / "invalid.json"
        invalid_file.write_text("{ invalid json }")

        returncode, stdout, stderr = run_validator_cli(invalid_file)
        assert returncode != 0
        assert "Invalid JSON" in stderr

    def test_validator_rejects_empty_dict(self, tmp_path):
        """Test that validator rejects empty trajectory."""
        empty_file = tmp_path / "empty.json"
        empty_file.write_text(json.dumps({}))

        returncode, stdout, stderr = run_validator_cli(empty_file)
        assert returncode != 0
        # Check that required root fields without defaults are mentioned.
        # Note: schema_version has a default; session_id and trajectory_id
        # are Optional (as of ATIF-v1.7, session_id relaxed from Required
        # to Optional so embedded subagents can inherit the parent's run
        # identity). The remaining Required root fields are `agent` and
        # `steps`.
        assert "agent" in stderr
        assert "steps" in stderr
        # Should show detailed error count
        assert "error(s)" in stderr

    def test_validator_rejects_missing_required_fields(self, tmp_path):
        """Test that validator rejects trajectories missing required fields."""
        incomplete_trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            # Missing agent and steps
        }
        incomplete_file = tmp_path / "incomplete.json"
        incomplete_file.write_text(json.dumps(incomplete_trajectory))

        returncode, stdout, stderr = run_validator_cli(incomplete_file)
        assert returncode != 0
        assert "agent" in stderr
        assert "steps" in stderr

    def test_validator_rejects_invalid_source(self, tmp_path):
        """Test that validator rejects invalid source values."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "invalid_source",  # Invalid source
                    "message": "test",
                }
            ],
        }
        invalid_source_file = tmp_path / "invalid_source.json"
        invalid_source_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(invalid_source_file)
        assert returncode != 0
        assert "source" in stderr
        assert "invalid_source" in stderr

    def test_validator_rejects_wrong_step_id_sequence(self, tmp_path):
        """Test that validator rejects non-sequential step_ids."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test", "version": "1.0"},
            "steps": [
                {"step_id": 1, "source": "user", "message": "test"},
                {"step_id": 3, "source": "agent", "message": "test"},  # Should be 2
            ],
        }
        wrong_seq_file = tmp_path / "wrong_seq.json"
        wrong_seq_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(wrong_seq_file)
        assert returncode != 0
        assert "step_id" in stderr
        assert "expected 2" in stderr

    def test_validator_accepts_valid_minimal_trajectory(self, tmp_path):
        """Test that validator accepts a valid minimal trajectory."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {"step_id": 1, "source": "user", "message": "Hello"},
                {"step_id": 2, "source": "agent", "message": "Hi"},
            ],
        }
        valid_file = tmp_path / "valid.json"
        valid_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(valid_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_accepts_trajectory_with_optional_fields(self, tmp_path):
        """Test that validator accepts trajectory with optional fields."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {
                "name": "test-agent",
                "version": "1.0",
                "model_name": "gpt-4",
                "extra": {"temperature": 0.7},
            },
            "steps": [
                {
                    "step_id": 1,
                    "source": "user",
                    "message": "Hello",
                    "timestamp": "2024-01-01T00:00:00Z",
                },
                {
                    "step_id": 2,
                    "source": "agent",
                    "message": "Hi",
                    "model_name": "gpt-4",
                    "metrics": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                    },
                    "observation": {"results": [{"content": "test output"}]},
                },
            ],
            "final_metrics": {
                "total_prompt_tokens": 10,
                "total_completion_tokens": 5,
                "total_steps": 2,
            },
            "notes": "Test trajectory",
        }
        complex_file = tmp_path / "complex.json"
        complex_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(complex_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_always_collects_all_errors(self, tmp_path):
        """Test that validator always collects all errors, not just the first one."""
        # Create a trajectory with multiple errors
        trajectory = {
            "schema_version": "INVALID-VERSION",  # Error 1
            "session_id": 123,  # Error 2: wrong type
            "agent": {"name": "test"},  # Error 3: missing version
            "steps": [
                {
                    "step_id": 1,
                    "source": "invalid_source",  # Error 4
                    "message": "test",
                },
                {
                    "step_id": 3,  # Would be error 5 (wrong sequence), but Pydantic doesn't
                    # run model-level validators when field-level errors exist
                    "source": "agent",
                    "message": "test",
                },
            ],
        }
        multi_error_file = tmp_path / "multi_error.json"
        multi_error_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(multi_error_file)
        assert returncode != 0
        # Verify multiple errors are reported
        assert "INVALID-VERSION" in stderr  # Error 1
        assert "session_id" in stderr  # Error 2
        assert "version" in stderr  # Error 3
        assert "invalid_source" in stderr  # Error 4
        # Note: step_id sequence error is not checked when there are field-level errors
        # in the steps array (this is expected Pydantic behavior)
        # Should show error count
        assert "error(s)" in stderr

    def test_validator_accepts_valid_tool_calls(self, tmp_path):
        """Test that validator accepts valid tool_calls."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "user",
                    "message": "Please search for weather",
                },
                {
                    "step_id": 2,
                    "source": "agent",
                    "message": "I'll search for weather",
                    "tool_calls": [
                        {
                            "tool_call_id": "call_123",
                            "function_name": "search_weather",
                            "arguments": {"location": "San Francisco"},
                        }
                    ],
                },
            ],
        }
        valid_file = tmp_path / "valid_tool_calls.json"
        valid_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(valid_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_rejects_missing_tool_call_fields(self, tmp_path):
        """Test that validator rejects tool_calls missing required fields."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "test",
                    "tool_calls": [
                        {
                            "function_name": "search",
                            # Missing tool_call_id and arguments
                        }
                    ],
                },
            ],
        }
        invalid_file = tmp_path / "invalid_tool_calls.json"
        invalid_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(invalid_file)
        assert returncode != 0
        assert "tool_call_id" in stderr
        assert "arguments" in stderr

    def test_validator_rejects_invalid_tool_call_types(self, tmp_path):
        """Test that validator rejects tool_calls with invalid field types."""
        trajectory = {
            "schema_version": "ATIF-v1.0",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "test",
                    "tool_calls": [
                        {
                            "tool_call_id": 123,  # Should be string
                            "function_name": "search",
                            "arguments": "not-a-dict",  # Should be dict
                        }
                    ],
                },
            ],
        }
        invalid_file = tmp_path / "invalid_tool_call_types.json"
        invalid_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(invalid_file)
        assert returncode != 0
        assert "tool_call_id" in stderr
        assert "arguments" in stderr


class TestTrajectoryValidatorImagePaths:
    """Tests for image path validation in multimodal trajectories."""

    def test_validator_accepts_multimodal_trajectory_with_existing_images(
        self, tmp_path
    ):
        """Test that validator accepts multimodal trajectory when images exist."""
        # Create images directory and image file
        images_dir = tmp_path / "images"
        images_dir.mkdir()
        (images_dir / "step_1_obs_0.png").write_bytes(b"fake png data")

        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "Here's a screenshot",
                    "observation": {
                        "results": [
                            {
                                "content": [
                                    {"type": "text", "text": "Screenshot captured"},
                                    {
                                        "type": "image",
                                        "source": {
                                            "media_type": "image/png",
                                            "path": "images/step_1_obs_0.png",
                                        },
                                    },
                                ]
                            }
                        ]
                    },
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_rejects_multimodal_trajectory_with_missing_images(
        self, tmp_path
    ):
        """Test that validator rejects multimodal trajectory when images are missing."""
        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "Here's a screenshot",
                    "observation": {
                        "results": [
                            {
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {
                                            "media_type": "image/png",
                                            "path": "images/nonexistent.png",
                                        },
                                    },
                                ]
                            }
                        ]
                    },
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        assert returncode != 0
        assert "nonexistent.png" in stderr
        assert "does not exist" in stderr

    def test_validator_skips_image_validation_with_flag(self, tmp_path):
        """Test that --no-validate-images flag skips image path validation."""
        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": [
                        {"type": "text", "text": "Here's an image"},
                        {
                            "type": "image",
                            "source": {
                                "media_type": "image/png",
                                "path": "images/nonexistent.png",
                            },
                        },
                    ],
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(
            trajectory_file, extra_args=["--no-validate-images"]
        )
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_skips_validation_for_urls(self, tmp_path):
        """Test that validator skips file existence check for URLs."""
        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "Here's a remote image",
                    "observation": {
                        "results": [
                            {
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {
                                            "media_type": "image/png",
                                            "path": "https://example.com/images/screenshot.png",
                                        },
                                    },
                                ]
                            }
                        ]
                    },
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_skips_validation_for_various_url_schemes(self, tmp_path):
        """Test that validator skips file existence check for various URL schemes."""
        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": [
                        {
                            "type": "image",
                            "source": {
                                "media_type": "image/jpeg",
                                "path": "s3://my-bucket/images/step_1.jpg",
                            },
                        },
                        {
                            "type": "image",
                            "source": {
                                "media_type": "image/png",
                                "path": "gs://my-bucket/images/step_2.png",
                            },
                        },
                    ],
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_accepts_absolute_file_paths(self, tmp_path):
        """Test that validator correctly validates absolute file paths."""
        # Create an image file at an absolute path
        image_file = tmp_path / "absolute_image.png"
        image_file.write_bytes(b"fake png data")

        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": [
                        {
                            "type": "image",
                            "source": {
                                "media_type": "image/png",
                                "path": str(image_file),  # Absolute path
                            },
                        },
                    ],
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        if returncode != 0:
            print("stderr:", stderr)
        assert returncode == 0
        assert "✓" in stdout or "[OK]" in stdout

    def test_validator_rejects_missing_absolute_file_paths(self, tmp_path):
        """Test that validator rejects absolute paths to non-existent files."""
        trajectory = {
            "schema_version": "ATIF-v1.6",
            "session_id": "test-123",
            "agent": {"name": "test-agent", "version": "1.0"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": [
                        {
                            "type": "image",
                            "source": {
                                "media_type": "image/png",
                                "path": "/nonexistent/absolute/path/image.png",
                            },
                        },
                    ],
                },
            ],
        }
        trajectory_file = tmp_path / "trajectory.json"
        trajectory_file.write_text(json.dumps(trajectory))

        returncode, stdout, stderr = run_validator_cli(trajectory_file)
        assert returncode != 0
        assert "/nonexistent/absolute/path/image.png" in stderr
        assert "does not exist" in stderr


def _atif_trajectory(
    *, trajectory_id=None, refs=(), children=(), message="Done", content=None
):
    step = {"step_id": 1, "source": "agent", "message": message}
    result = {}
    if refs:
        result["subagent_trajectory_ref"] = list(refs)
    if content is not None:
        result["content"] = content
    if result:
        step["observation"] = {"results": [result]}
    trajectory = {"agent": {"name": "agent", "version": "1.0"}, "steps": [step]}
    if trajectory_id is not None:
        trajectory["trajectory_id"] = trajectory_id
    if children:
        trajectory["subagent_trajectories"] = list(children)
    return trajectory


def _media_part(kind, path):
    mime = {"image": "image/png", "audio": "audio/wav"}[kind]
    return {"type": kind, "source": {"media_type": mime, "path": path}}


def _write_trajectory(path, trajectory):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trajectory))
    return path


class TestTrajectoryValidatorSubagents:
    @pytest.mark.parametrize("kind", ["image", "audio"])
    @pytest.mark.parametrize("field", ["message", "observation"])
    def test_embedded_media(self, tmp_path, kind, field):
        parts = [_media_part(kind, "missing")]
        child = _atif_trajectory(
            trajectory_id="child",
            message=parts if field == "message" else "Done",
            content=parts if field == "observation" else None,
        )
        trajectory = _atif_trajectory(children=[child])
        root = _write_trajectory(tmp_path / "root.json", trajectory)
        validator = TrajectoryValidator()
        assert validator.validate(trajectory)
        assert validator.validate(json.dumps(trajectory))
        assert validator.validate(root, validate_images=False)
        assert not validator.validate(root)
        assert any(
            "subagent_trajectories[0]" in error
            and field in error
            and f"referenced {kind} file does not exist" in error
            for error in validator.get_errors()
        )
        (tmp_path / "missing").touch()
        assert validator.validate(root)

    @pytest.mark.parametrize("kind", ["media", "ref"])
    @pytest.mark.parametrize(
        ("unsafe", "reason"),
        [
            ("absolute", "absolute"),
            ("nested/../target.json", "traversal"),
            ("link.json", "escape"),
            ("nested\\target.json", "backslash"),
            ("target\x00.json", "nul"),
            ("C:/target.json", "absolute"),
            ("C:target.json", "absolute"),
            ("https://example.invalid/child.json", "url"),
        ],
    )
    def test_strict_local_paths(self, tmp_path, kind, unsafe, reason):
        directory = tmp_path / "trajectories"
        target = _write_trajectory(directory / "target.json", _atif_trajectory())
        if unsafe == "absolute":
            unsafe = str(target)
        elif reason == "traversal":
            (directory / "nested").mkdir()
        elif reason == "escape":
            outside = _write_trajectory(tmp_path / "outside.json", _atif_trajectory())
            try:
                (directory / "link.json").symlink_to(outside)
            except OSError:
                pytest.skip("symlinks unavailable")
        trajectory = (
            _atif_trajectory(refs=[{"trajectory_path": unsafe}])
            if kind == "ref"
            else _atif_trajectory(message=[_media_part("image", unsafe)])
        )
        root = _write_trajectory(directory / "root.json", trajectory)
        validator = TrajectoryValidator()
        if kind == "media" and reason == "url":
            assert validator.validate(root, strict_paths=True)
            return
        if kind == "ref" or reason in {"traversal", "escape"}:
            assert validator.validate(root)
        assert not validator.validate(
            root, validate_subagent_refs=True, strict_paths=True
        )
        location = "subagent_trajectory_ref" if kind == "ref" else "message"
        assert any(
            location in error and reason in error.lower()
            for error in validator.get_errors()
        )
        if kind == "ref" and reason == "escape":
            assert not validator.validate(root, validate_subagent_refs=True)

    @pytest.mark.parametrize(
        ("root_id", "child_id", "valid"),
        [("child", "leaf", True), ("leaf", "leaf", False), ("child", "sibling", False)],
    )
    def test_embedded_id_scope(self, root_id, child_id, valid):
        child = _atif_trajectory(
            trajectory_id="child",
            refs=[{"trajectory_id": child_id}],
            children=[_atif_trajectory(trajectory_id="leaf")],
        )
        root = _atif_trajectory(
            refs=[{"trajectory_id": root_id}],
            children=[child, _atif_trajectory(trajectory_id="sibling")],
        )
        validator = TrajectoryValidator()
        assert validator.validate(root)
        assert validator.validate(root, validate_subagent_refs=True) is valid
        if not valid:
            assert any("dangling" in error for error in validator.get_errors())

    @pytest.mark.parametrize(
        ("contents", "reason"),
        [
            (json.dumps(_atif_trajectory()), None),
            (None, "does not exist"),
            ("{invalid JSON", "cannot read"),
            ('{"steps": []}', "required field"),
            ("[]", "JSON object"),
        ],
    )
    def test_reference_file_and_path_precedence(self, tmp_path, contents, reason):
        if contents is not None:
            (tmp_path / "child.json").write_text(contents)
        ref = {
            "trajectory_path": "child.json",
            "trajectory_id": "missing" if reason is None else "embedded",
        }
        root = _write_trajectory(
            tmp_path / "root.json",
            _atif_trajectory(
                refs=[ref], children=[_atif_trajectory(trajectory_id="embedded")]
            ),
        )
        validator = TrajectoryValidator()
        assert validator.validate(root)
        assert validator.validate(root, validate_subagent_refs=True) is (reason is None)
        if reason:
            assert any(
                "subagent_trajectory_ref" in error and reason in error
                for error in validator.get_errors()
            )

    def test_referenced_media_and_public_flags(self, tmp_path):
        embedded = _atif_trajectory(
            trajectory_id="embedded", refs=[{"trajectory_path": "nested/child.json"}]
        )
        root = _write_trajectory(
            tmp_path / "root.json", _atif_trajectory(children=[embedded])
        )
        child = _atif_trajectory(
            refs=[{"trajectory_path": "leaf.json"}],
            message=[_media_part("audio", "audio.wav")],
        )
        child_path = _write_trajectory(tmp_path / "nested" / "child.json", child)
        _write_trajectory(child_path.parent / "leaf.json", _atif_trajectory())
        media = child_path.parent / "audio.wav"
        media.touch()
        options = {"validate_subagent_refs": True, "strict_paths": True}
        assert validate_trajectory(root, **options)
        media.unlink()
        (tmp_path / media.name).touch()
        assert not validate_trajectory(root, **options)
        assert validate_trajectory(root, False, **options)
        child["steps"][0]["message"] = [
            _media_part("audio", str(tmp_path / media.name))
        ]
        _write_trajectory(child_path, child)
        assert validate_trajectory(root, validate_subagent_refs=True)
        assert validate_trajectory(root, strict_paths=True)
        assert not validate_trajectory(root, **options)
        flags = ["--validate-subagents", "--strict-paths"]
        assert run_validator_cli(root, extra_args=flags)[0] != 0
        assert (
            run_validator_cli(root, extra_args=[*flags, "--no-validate-images"])[0] == 0
        )

    def test_shared_reference_is_not_a_cycle(self, tmp_path):
        root = _write_trajectory(
            tmp_path / "root.json",
            _atif_trajectory(
                refs=[{"trajectory_path": "a.json"}, {"trajectory_path": "shared.json"}]
            ),
        )
        _write_trajectory(
            tmp_path / "a.json",
            _atif_trajectory(refs=[{"trajectory_path": "shared.json"}]),
        )
        shared = _write_trajectory(tmp_path / "shared.json", _atif_trajectory())
        validator = TrajectoryValidator()
        assert validator.validate(root, validate_subagent_refs=True)
        _write_trajectory(
            shared, _atif_trajectory(refs=[{"trajectory_path": "./root.json"}])
        )
        assert not validator.validate(root, validate_subagent_refs=True)
        assert any("cycle" in error.lower() for error in validator.get_errors())

    def test_embedded_object_cycle(self):
        root = _atif_trajectory(trajectory_id="root")
        root["subagent_trajectories"] = [root]
        validator = TrajectoryValidator()

        assert not validator.validate(root, validate_subagent_refs=True)
        assert any("cycle" in error.lower() for error in validator.get_errors())

    @pytest.mark.parametrize("depth", [16, 17])
    @pytest.mark.parametrize("embedded", [True, False])
    def test_subagent_depth_boundary(self, tmp_path, depth, embedded):
        if embedded:
            root = _atif_trajectory(trajectory_id=f"child-{depth}")
            for index in reversed(range(depth)):
                root = _atif_trajectory(trajectory_id=f"child-{index}", children=[root])
        else:
            for index in range(depth + 1):
                refs = (
                    [{"trajectory_path": f"{index + 1}.json"}] if index < depth else []
                )
                if index == 0:
                    refs.insert(0, {"trajectory_path": f"{depth - 1}.json"})
                _write_trajectory(
                    tmp_path / f"{index}.json", _atif_trajectory(refs=refs)
                )
            root = tmp_path / "0.json"
        validator = TrajectoryValidator()
        assert validator.validate(root, validate_subagent_refs=True) is (depth == 16)
        if depth == 17:
            assert any("depth" in error.lower() for error in validator.get_errors())
