import pytest

from harbor.agents.terminus_2.terminus_xml_plain_parser import TerminusXMLPlainParser


def make_response(commands: str) -> str:
    return (
        "<response><analysis>test</analysis><plan>test</plan>"
        f"<commands>{commands}</commands></response>"
    )


VALID_RESPONSE = make_response('<keystrokes duration="2.5">pwd\n</keystrokes>')


@pytest.mark.parametrize(
    "duration", ["NaN", "inf", "-inf", "1e1000", "-0.5", "invalid"]
)
def test_invalid_duration_uses_default(duration: str):
    response = make_response(
        '<keystrokes duration="2.5">pwd\n</keystrokes>'
        f'<keystrokes duration="{duration}">ls\n</keystrokes>'
    )
    result = TerminusXMLPlainParser().parse_response(response)

    assert result.error == ""
    assert [(cmd.keystrokes, cmd.duration) for cmd in result.commands] == [
        ("pwd\n", 2.5),
        ("ls\n", 1.0),
    ]
    assert result.warning == (
        f"- Command 2: Invalid duration value '{duration}', using default 1.0"
    )


@pytest.mark.parametrize("duration", ["0", "0.0", "-0.0", "2.5"])
def test_valid_duration_is_preserved(duration: str):
    response = make_response(f'<keystrokes duration="{duration}">pwd\n</keystrokes>')
    result = TerminusXMLPlainParser().parse_response(response)

    assert result.error == ""
    assert result.warning == ""
    assert len(result.commands) == 1
    assert result.commands[0].duration == float(duration)


@pytest.mark.parametrize("suffix", ["", "\nTrailing text"])
def test_leading_response_close_tag_keeps_extra_text_warnings_accurate(suffix: str):
    result = TerminusXMLPlainParser().parse_response(
        "</response>\n" + VALID_RESPONSE + suffix
    )

    assert result.error == ""
    assert len(result.commands) == 1
    expected_warning = "- Extra text detected before <response> tag"
    if suffix:
        expected_warning += "\n- Extra text detected after </response> tag"
    assert result.warning == expected_warning


@pytest.mark.parametrize("prefix", ["</commands>", "</commands></response>"])
def test_salvage_ignores_leading_close_tags_and_preserves_prefix(prefix: str):
    complete_response = prefix + VALID_RESPONSE
    truncated_response = complete_response + "\n<response><analysis>truncated"

    assert TerminusXMLPlainParser().salvage_truncated_response(truncated_response) == (
        complete_response,
        False,
    )


@pytest.mark.parametrize(
    "truncated_response",
    [
        "</commands></response>",
        (
            "</commands><response><analysis>test</analysis><plan>test</plan>"
            "<commands/><task_complete>true</task_complete></response>"
        ),
        "</response>" + VALID_RESPONSE.removesuffix("</response>"),
        (
            "<response><analysis>test</analysis><plan>test</plan>"
            "<commands/></response></commands>"
        ),
        VALID_RESPONSE.removesuffix("</commands></response>"),
    ],
)
def test_salvage_requires_ordered_response_and_close_tags(truncated_response: str):
    assert TerminusXMLPlainParser().salvage_truncated_response(truncated_response) == (
        None,
        False,
    )
