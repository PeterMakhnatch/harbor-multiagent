import json
from pathlib import Path

import pytest

from harbor.utils.redaction import find_leaked_secrets, scrub_file_text

MARKER = "[REDACTED]"


@pytest.mark.parametrize(
    ("filename", "text", "expected"),
    [
        (
            "session.log",
            "tok-secret-long tok tok-secret-long",
            f"{MARKER} {MARKER} {MARKER}",
        ),
        (
            "session.json",
            r'["t\u006fk-secret-long", "tok", "tok-secret-long"]',
            f'["{MARKER}", "{MARKER}", "{MARKER}"]',
        ),
    ],
)
def test_unsorted_and_overlapping_secrets(filename: str, text: str, expected: str):
    path = Path(filename)
    secrets = ["tok", "", "tok-secret-long", "secret-long", "ok-secret", "tok"]

    assert find_leaked_secrets(path, text, secrets) == [
        "ok-secret",
        "secret-long",
        "tok",
        "tok-secret-long",
    ]
    assert scrub_file_text(path, text, secrets) == expected
    assert find_leaked_secrets(path, expected, secrets) == []


@pytest.mark.parametrize("secrets", [[], ["", ""]])
@pytest.mark.parametrize("filename", ["session.log", "session.json"])
def test_empty_secrets_leave_text_intact(filename: str, secrets: list[str]):
    path = Path(filename)
    text = '  {"v": "untouched"}\n'

    assert scrub_file_text(path, text, secrets) == text
    assert find_leaked_secrets(path, text, secrets) == []


def test_plain_text_matches_literal_secrets():
    path = Path("session.log")
    text = "sample\ntext 12345 " + r"sample\ntext \u0031\u0032\u0033\u0034\u0035"
    secrets = ["sample\ntext", "12345"]
    expected = f"{MARKER} {MARKER} " + r"sample\ntext \u0031\u0032\u0033\u0034\u0035"

    assert find_leaked_secrets(path, text, secrets) == ["12345", "sample\ntext"]
    assert scrub_file_text(path, text, secrets) == expected
    assert find_leaked_secrets(path, expected, secrets) == []


@pytest.mark.parametrize("ensure_ascii", [True, False])
@pytest.mark.parametrize(
    "secret",
    [
        'sample"',
        "sample\\",
        "sample\ntext",
        "sample\ttext",
        "sample\r\b\f\x00\x1f",
        "sample/é雪😀",
    ],
)
def test_json_escaped_secrets_in_keys_and_values(secret: str, ensure_ascii: bool):
    path = Path("session.json")
    text = json.dumps({secret: [secret, secret + "!"]}, ensure_ascii=ensure_ascii)
    expected = {MARKER: [MARKER, MARKER + "!"]}

    assert find_leaked_secrets(path, text, [secret]) == [secret]
    scrubbed = scrub_file_text(path, text, [secret])
    assert scrubbed == json.dumps(expected, ensure_ascii=ensure_ascii)
    assert json.loads(scrubbed) == expected
    assert find_leaked_secrets(path, scrubbed, [secret]) == []


@pytest.mark.parametrize(
    "escaped",
    [
        r"demo\/\u96ea/end",
        r"demo/\u96EA\/end",
        r"demo\/雪\/end",
        r"\u0064emo/\u96ea/end",
        "demo/雪/end",
    ],
)
def test_mixed_escape_spellings_and_repeated_jsonl_records(escaped: str):
    path = Path("session.JSONL")
    secret = "demo/雪/end"
    row = f' ["{escaped}", "{escaped}"] \n'
    text = row * 2
    expected = f' ["{MARKER}", "{MARKER}"] \n' * 2

    assert find_leaked_secrets(path, text, [secret]) == [secret]
    scrubbed = scrub_file_text(path, text, [secret])
    assert scrubbed == expected
    assert [json.loads(line) for line in scrubbed.splitlines()] == [
        [MARKER, MARKER],
        [MARKER, MARKER],
    ]
    assert find_leaked_secrets(path, scrubbed, [secret]) == []


def test_untouched_escapes_keep_original_spelling_within_changed_token():
    path = Path("session.json")
    text = r'{ "v": "\u0061\/\ud800\t|to\u006b|\u00e9\uD83D\uDE00\\\"\/" }'
    expected = text.replace(r"to\u006b", MARKER)

    assert find_leaked_secrets(path, text, ["tok"]) == ["tok"]
    scrubbed = scrub_file_text(path, text, ["tok"])
    assert scrubbed == expected
    assert json.loads(scrubbed) == {"v": json.loads(text)["v"].replace("tok", MARKER)}
    assert find_leaked_secrets(path, scrubbed, ["tok"]) == []


@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        ("\\", [f'before{MARKER}"after', 'only"quote', f"only{MARKER}backslash"]),
        ('"', [f"before\\{MARKER}after", f"only{MARKER}quote", r"only\backslash"]),
    ],
)
def test_backslashes_adjacent_to_quotes(secret: str, expected: list[str]):
    path = Path("session.json")
    text = json.dumps(['before\\"after', 'only"quote', r"only\backslash"])

    assert find_leaked_secrets(path, text, [secret]) == [secret]
    scrubbed = scrub_file_text(path, text, [secret])
    assert scrubbed == json.dumps(expected)
    assert json.loads(scrubbed) == expected
    assert find_leaked_secrets(path, scrubbed, [secret]) == []


def test_escape_sequence_fragments_are_not_secrets():
    path = Path("session.json")
    secrets = ["u0041", "0041", "n", "t"]
    escaped = r'["\u0041", "\n", "\t"]'
    mixed = r'["\u0041", "\\u0041", "\n", "n", "\t", "t"]'
    expected = r'["\u0041", "\\[REDACTED]", "\n", "[REDACTED]", "\t", "[REDACTED]"]'

    assert find_leaked_secrets(path, escaped, secrets) == []
    assert scrub_file_text(path, escaped, secrets) == escaped
    assert find_leaked_secrets(path, mixed, secrets) == sorted(secrets)
    scrubbed = scrub_file_text(path, mixed, secrets)
    assert scrubbed == expected
    assert json.loads(scrubbed) == ["A", "\\" + MARKER, "\n", MARKER, "\t", MARKER]
    assert find_leaked_secrets(path, scrubbed, secrets) == []


def test_digit_secrets_only_match_json_strings():
    path = Path("session.json")
    numbers = "[12345, 0.12345, -12345, 12345e1]"
    text = '{"values": ' + numbers + r', "tokens": ["12345", "\u00312345"]}'
    expected = f'{{"values": {numbers}, "tokens": ["{MARKER}", "{MARKER}"]}}'

    assert find_leaked_secrets(path, numbers, ["12345"]) == []
    assert scrub_file_text(path, numbers, ["12345"]) == numbers
    assert find_leaked_secrets(path, text, ["12345"]) == ["12345"]
    scrubbed = scrub_file_text(path, text, ["12345"])
    assert scrubbed == expected
    assert json.loads(scrubbed) == {
        "values": json.loads(numbers),
        "tokens": [MARKER, MARKER],
    }
    assert find_leaked_secrets(path, scrubbed, ["12345"]) == []


@pytest.mark.parametrize("filename", ["session.json", "session.jsonl"])
def test_whitespace_secrets_preserve_json_syntax(filename: str):
    path = Path(filename)
    if path.suffix == ".json":
        text = json.dumps({"v": "\n\t"}, indent="\t") + "\n"
        expected = json.dumps({"v": MARKER * 2}, indent="\t") + "\n"
    else:
        row = '{\t"v": "\\n\\t"}\n'
        text = row * 2
        expected = f'{{\t"v": "{MARKER * 2}"}}\n' * 2

    secrets = ["\n", "\t"]
    assert find_leaked_secrets(path, text, secrets) == sorted(secrets)
    scrubbed = scrub_file_text(path, text, secrets)
    assert scrubbed == expected
    if path.suffix == ".json":
        assert json.loads(scrubbed) == {"v": MARKER * 2}
    else:
        assert [json.loads(line) for line in scrubbed.splitlines()] == [
            {"v": MARKER * 2},
            {"v": MARKER * 2},
        ]
    assert find_leaked_secrets(path, scrubbed, secrets) == []


def test_truncated_jsonl_and_malformed_gaps():
    path = Path("session.jsonl")
    text = (
        'token-secret 12345 {"v": "\\u0074oken-secret 12345\\\n'
        '{"v": "12345 token-secret", "count": 12345} token-secret 12345\n'
    )
    expected = (
        f'{MARKER} 12345 {{"v": "{MARKER} {MARKER}\\\n'
        f'{{"v": "{MARKER} {MARKER}", "count": 12345}} {MARKER} 12345\n'
    )
    secrets = ["token-secret", "12345"]

    assert find_leaked_secrets(
        path, 'token-secret 12345 {"count": 12345}', secrets
    ) == ["token-secret"]
    assert find_leaked_secrets(path, text, secrets) == sorted(secrets)
    assert scrub_file_text(path, text, secrets) == expected
    assert find_leaked_secrets(path, expected, secrets) == []


def test_multiline_secret_in_a_mislabeled_json_log():
    path = Path("session.json")
    secret = "first line\nsecond line"
    text = f"logged: {secret}\n"

    assert find_leaked_secrets(path, text, [secret]) == [secret]
    assert scrub_file_text(path, text, [secret]) == f"logged: {MARKER}\n"


@pytest.mark.parametrize(
    ("filename", "marker"),
    [("session.log", MARKER), ("session.json", r"\u005bREDACTED\u005d")],
)
def test_marker_substrings_only_match_outside_markers(filename: str, marker: str):
    path = Path(filename)
    text = f"{marker} RED REDACTED"
    expected = f"{marker} {MARKER} {MARKER}"
    if path.suffix == ".json":
        text = f'"{text}"'
        expected = f'"{expected}"'
    secrets = ["RED", "REDACTED", MARKER]

    assert find_leaked_secrets(path, text, secrets) == ["RED", "REDACTED"]
    assert scrub_file_text(path, text, secrets) == expected
    assert find_leaked_secrets(path, expected, secrets) == []
    assert scrub_file_text(path, expected, secrets) == expected


@pytest.mark.parametrize("filename", ["session.log", "session.json"])
@pytest.mark.parametrize("layers", [2, 7, 9])
def test_marker_wrapped_reassembly_and_eight_pass_cap(filename: str, layers: int):
    path = Path(filename)
    seed = "inner-secret"
    wrapper = f"L{MARKER}R"
    secrets = [seed, wrapper, "RED", MARKER]
    text = "L" * layers + seed + "R" * layers
    remaining = max(layers - 7, 0)
    expected = "L" * remaining + MARKER + "R" * remaining
    final = MARKER
    if path.suffix == ".json":
        text = json.dumps(text)
        expected = json.dumps(expected)
        final = json.dumps(final)

    assert find_leaked_secrets(path, text, secrets) == [seed]
    scrubbed = scrub_file_text(path, text, secrets)
    assert scrubbed == expected
    assert find_leaked_secrets(path, scrubbed, secrets) == (
        [wrapper] if remaining else []
    )
    assert scrub_file_text(path, scrubbed, secrets) == final
    assert find_leaked_secrets(path, final, secrets) == []
