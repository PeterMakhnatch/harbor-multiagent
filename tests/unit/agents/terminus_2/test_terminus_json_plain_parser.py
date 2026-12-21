import json

import pytest

from harbor.agents.terminus_2.terminus_json_plain_parser import (
    TerminusJSONPlainParser,
)


class TestTrailingNewlineValidation:
    """Tests for trailing newline validation in _parse_commands."""

    def setup_method(self):
        self.parser = TerminusJSONPlainParser()

    def _make_response(self, commands: list[dict]) -> str:
        return json.dumps(
            {
                "analysis": "test",
                "plan": "test",
                "commands": commands,
            }
        )

    def test_empty_keystrokes_no_warning(self):
        """Empty keystrokes (wait-only entries) should not trigger newline warning."""
        response = self._make_response(
            [
                {"keystrokes": "", "duration": 10.0},
                {"keystrokes": "ls\n", "duration": 1.0},
            ]
        )
        result = self.parser.parse_response(response)
        assert result.error == ""
        assert "should end with newline" not in result.warning

    def test_non_empty_keystrokes_without_newline_warns(self):
        """Non-empty keystrokes missing trailing newline should still warn."""
        response = self._make_response(
            [
                {"keystrokes": "ls", "duration": 1.0},
                {"keystrokes": "pwd\n", "duration": 1.0},
            ]
        )
        result = self.parser.parse_response(response)
        assert "should end with newline" in result.warning

    def test_non_empty_keystrokes_with_newline_no_warning(self):
        """Non-empty keystrokes with trailing newline should not warn."""
        response = self._make_response(
            [
                {"keystrokes": "ls\n", "duration": 1.0},
                {"keystrokes": "pwd\n", "duration": 1.0},
            ]
        )
        result = self.parser.parse_response(response)
        assert "should end with newline" not in result.warning

    def test_last_command_empty_keystrokes_no_warning(self):
        """Last command with empty keystrokes should not trigger warning."""
        response = self._make_response(
            [
                {"keystrokes": "ls\n", "duration": 1.0},
                {"keystrokes": "", "duration": 5.0},
            ]
        )
        result = self.parser.parse_response(response)
        assert "should end with newline" not in result.warning

    def test_multiple_empty_keystrokes_between_commands(self):
        """Multiple consecutive empty keystrokes entries should not warn."""
        response = self._make_response(
            [
                {"keystrokes": "ls\n", "duration": 1.0},
                {"keystrokes": "", "duration": 2.0},
                {"keystrokes": "", "duration": 3.0},
                {"keystrokes": "pwd\n", "duration": 1.0},
            ]
        )
        result = self.parser.parse_response(response)
        assert "should end with newline" not in result.warning


@pytest.fixture
def parser():
    return TerminusJSONPlainParser()


def make_response(**fields):
    return {"analysis": "test", "plan": "test", "commands": [], **fields}


@pytest.mark.parametrize(
    "duration",
    [
        float("nan"),
        float("inf"),
        -float("inf"),
        -0.5,
        True,
        False,
        pytest.param(10**400, id="overflowing-integer"),
    ],
)
def test_invalid_duration_defaults_to_one(parser, duration):
    response = make_response(commands=[{"keystrokes": "", "duration": duration}])
    result = parser.parse_response(json.dumps(response))

    assert result.error == ""
    assert len(result.commands) == 1
    assert result.commands[0].duration == 1.0
    assert "Command 1: Invalid duration value, using default 1.0" in result.warning


@pytest.mark.parametrize("duration", [0, 0.0, 2.5])
def test_valid_duration_is_preserved(parser, duration):
    response = make_response(commands=[{"keystrokes": "", "duration": duration}])
    result = parser.parse_response(json.dumps(response))

    assert result.error == ""
    assert len(result.commands) == 1
    assert result.commands[0].duration == duration
    assert "Invalid duration value" not in result.warning


@pytest.mark.parametrize(
    "prefix", ['Notes: "', "Notes: \\", "Notes: \\\\", 'Notes: "\\']
)
def test_leading_prose_does_not_affect_json_boundaries(parser, prefix):
    data = make_response(commands=[{"keystrokes": "pwd\n", "duration": 1.0}])
    result = parser.parse_response(prefix + json.dumps(data) + " end of response")

    assert result.error == ""
    assert [command.keystrokes for command in result.commands] == ["pwd\n"]
    assert "Extra text detected before JSON object" in result.warning
    assert "Extra text detected after JSON object" in result.warning
    assert "AUTO-CORRECTED" not in result.warning


@pytest.mark.parametrize(
    "prefix", ["Metadata: {name}", 'Metadata: {"summary": "not a response"}']
)
def test_mixed_content_prefers_response_with_required_fields(parser, prefix):
    data = make_response(
        analysis='The output contains braces { and } and a quoted "word".',
        commands=[{"keystrokes": "pwd\n", "duration": 0.0}],
        metadata={"details": {"note": "nested {value}"}},
    )
    response = f"{prefix}\nResponse: {json.dumps(data)}"
    result = parser.parse_response(response)

    assert result.error == ""
    assert result.analysis == data["analysis"]
    assert len(result.commands) == 1
    assert result.commands[0].keystrokes == "pwd\n"
    assert result.commands[0].duration == 0.0
    assert "AUTO-CORRECTED: Extracted JSON from mixed content" in result.warning


@pytest.mark.parametrize("separator", ["\n", " "], ids=["newline", "space"])
def test_recovers_response_after_unterminated_metadata_string(parser, separator):
    prefix = 'Metadata: {"summary": "unfinished note'
    data = make_response(commands=[{"keystrokes": "pwd\n", "duration": 2.0}])
    response = f"{prefix}{separator}Response: {json.dumps(data)}"
    result = parser.parse_response(response)

    assert result.error == ""
    assert len(result.commands) == 1
    assert result.commands[0].keystrokes == "pwd\n"
    assert result.commands[0].duration == 2.0


def test_mixed_content_falls_back_to_first_decodable_object(parser):
    first = {"summary": {"note": "ordinary metadata {value}"}}
    second = {"other": "metadata"}
    response = f"List: [1, 2]\nNotes: {json.dumps(first)}\nOther: {json.dumps(second)}"
    corrected, was_fixed = parser._fix_mixed_content(
        response, "Missing required fields: analysis, plan, commands"
    )

    assert was_fixed
    assert json.loads(corrected) == first


def test_mixed_content_decoding_has_bounded_candidate_work(parser, monkeypatch):
    notes = []
    for i in range(4):
        note = {"number": i, "text": "A note about {sets}."}
        for _ in range(12):
            note = {"section": note}
        notes.append(note)
    data = make_response(analysis="Final response")
    response = "\n".join(json.dumps(value) for value in [*notes, data])
    original_decode = json.JSONDecoder.raw_decode
    decoded_span = 0

    def count_decode(decoder, text, idx=0):
        nonlocal decoded_span
        value, end = original_decode(decoder, text, idx)
        decoded_span += end - idx
        return value, end

    monkeypatch.setattr(json.JSONDecoder, "raw_decode", count_decode)
    result = parser.parse_response(response)

    assert result.error == ""
    assert result.analysis == "Final response"
    assert "AUTO-CORRECTED: Extracted JSON from mixed content" in result.warning
    assert 0 < decoded_span <= 3 * len(response)


def test_incomplete_json_repairs_only_structural_braces(parser):
    data = make_response(
        analysis='Quoted "text" containing }}} and {, with a backslash \\',
        plan="Use the literal } character",
        commands=[{"keystrokes": 'echo "}"\n', "duration": 1.0}],
    )
    result = parser.parse_response(json.dumps(data)[:-1])

    assert result.error == ""
    assert result.analysis == data["analysis"]
    assert result.plan == data["plan"]
    assert [command.keystrokes for command in result.commands] == ['echo "}"\n']
    assert "AUTO-CORRECTED: Fixed incomplete JSON" in result.warning


@pytest.mark.parametrize("missing_braces", [64, 65])
def test_incomplete_json_repair_respects_brace_cap(parser, missing_braces):
    metadata = {}
    for _ in range(missing_braces - 2):
        metadata = {"details": metadata}
    response = json.dumps(make_response(metadata=metadata))[:-missing_braces]
    result = parser.parse_response(response)

    if missing_braces == 64:
        assert result.error == ""
        assert "AUTO-CORRECTED: Fixed incomplete JSON" in result.warning
    else:
        assert result.error
        assert not result.commands
        assert "AUTO-CORRECTED" not in result.warning


@pytest.mark.parametrize("value", [None, False, 7, [], {"description": "test"}])
def test_non_string_reasoning_normalizes_to_empty_strings(parser, value):
    result = parser.parse_response(
        json.dumps(make_response(analysis=value, plan=value))
    )

    assert result.error == ""
    assert result.analysis == ""
    assert result.plan == ""
    assert "Field 'analysis' should be a string" in result.warning
    assert "Field 'plan' should be a string" in result.warning


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        ("TrUe", True),
        ("1", True),
        ("YES", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("unknown", False),
    ],
)
def test_boolean_and_string_completion(parser, value, expected):
    result = parser.parse_response(json.dumps(make_response(task_complete=value)))

    assert result.error == ""
    assert result.is_task_complete is expected
    assert "Field 'task_complete' should be a boolean or string" not in result.warning


@pytest.mark.parametrize("value", [True, "yes"])
def test_completed_task_can_downgrade_command_error_to_warning(parser, value):
    response = make_response(task_complete=value, commands=[{}])
    result = parser.parse_response(json.dumps(response))

    assert result.error == ""
    assert result.is_task_complete is True
    assert "Command 1 missing required 'keystrokes' field" in result.warning


@pytest.mark.parametrize("value", [None, 0, 1, [], ["yes"], {}, {"done": True}])
def test_non_boolean_completion_is_false_and_preserves_command_errors(parser, value):
    response = make_response(task_complete=value)
    success = parser.parse_response(json.dumps(response))
    assert success.error == ""
    assert success.is_task_complete is False

    response["commands"] = [{}]
    failure = parser.parse_response(json.dumps(response))
    assert failure.is_task_complete is False
    assert failure.error == "Command 1 missing required 'keystrokes' field"
    if value is not None:
        warning = "Field 'task_complete' should be a boolean or string"
        assert warning in success.warning
        assert warning in failure.warning


def test_field_order_ignores_mentions_and_nested_keys(parser):
    data = {
        "analysis": 'Consider the "commands": field.',
        "metadata": {"commands": [], "plan": "nested plan"},
        "plan": "top-level plan",
        "commands": [],
    }
    result = parser.parse_response(json.dumps(data))

    assert result.error == ""
    assert result.plan == "top-level plan"
    assert "Fields appear in wrong order" not in result.warning


def test_field_order_reports_real_top_level_reordering(parser):
    data = {
        "analysis": 'Consider the "plan": field.',
        "metadata": {"plan": "nested plan", "commands": []},
        "commands": [],
        "plan": "top-level plan",
    }
    result = parser.parse_response(json.dumps(data))

    assert result.error == ""
    assert (
        "Fields appear in wrong order. Found: analysis → commands → plan, "
        "expected: analysis → plan → commands" in result.warning
    )
