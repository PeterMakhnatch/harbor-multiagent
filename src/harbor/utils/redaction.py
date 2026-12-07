import json
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

REDACTED = "[REDACTED]"
MAX_REDACTION_PASSES = 8

# Possessive repeats keep scanning linear, including truncated string tokens.
_JSON_STRING_RE = re.compile(r'"((?:[^"\\\r\n]++|\\[^\r\n])*+\\?)(?:"|(?=[\r\n]|\Z))')
_GAP_LINE_RE = re.compile(r"[^\r\n]+")
_JSON_GAP_RE = re.compile(
    r"(?:[ \t\r\n,:{}\[\]]++|"
    r"(?:true|false|null|-?(?:0|[1-9][0-9]*+)(?:\.[0-9]++)?"
    r"(?:[eE][+-]?[0-9]++)?)(?=[ \t\r\n,:{}\[\]]|\Z))*+"
)
_ESCAPE_RE = re.compile(
    r"\\(?:u[dD][89aAbB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
    r'|u[0-9a-fA-F]{4}|["\\/bfnrt])'
)
# A match can include a complete marker, but cannot start or end inside one.
_MARKER_BOUNDARY = "".join(
    rf"(?!(?<={re.escape(REDACTED[:i])}){re.escape(REDACTED[i:])})"
    for i in range(1, len(REDACTED))
)


def _normalize(secrets: Sequence[str]) -> list[str]:
    return sorted(set(secrets) - {"", REDACTED}, key=lambda s: (-len(s), s))


def _pattern(secrets: Sequence[str]) -> re.Pattern[str]:
    alternatives = "|".join(map(re.escape, secrets))
    if not alternatives:
        return re.compile(r"(?!)")
    return re.compile(f"{_MARKER_BOUNDARY}(?:{alternatives}){_MARKER_BOUNDARY}")


def _gap_segments(text: str, start: int, stop: int) -> Iterator[tuple[int, int, bool]]:
    first = last = start
    for line in _GAP_LINE_RE.finditer(text, start, stop):
        if _JSON_GAP_RE.fullmatch(text, *line.span()):
            if first < last:
                yield first, last, False
            first = last = line.end()
        else:
            if first == last:
                first = line.start()
            last = line.end()
    if first < last:
        yield first, last, False


def _segments(text: str, json_file: bool) -> Iterator[tuple[int, int, bool]]:
    if not json_file:
        yield 0, len(text), False
        return
    end = 0
    for token in _JSON_STRING_RE.finditer(text):
        yield from _gap_segments(text, end, token.start())
        yield *token.span(1), True
        end = token.end()
    yield from _gap_segments(text, end, len(text))


def _decode(raw: str) -> str:
    if "\\" not in raw:
        return raw
    try:
        return json.loads(f'"{raw}"')
    except json.JSONDecodeError:
        # A partial log may end mid-escape; decode the intact escapes in it.
        return _ESCAPE_RE.sub(lambda m: json.loads(f'"{m[0]}"'), raw)


def _match_spans(
    pattern: re.Pattern[str], raw: str, value: str
) -> Iterator[tuple[int, int]]:
    matches = pattern.finditer(value)
    if value is raw:
        yield from (match.span() for match in matches)
        return
    escapes = _ESCAPE_RE.finditer(raw)
    escape = next(escapes, None)
    shift = 0

    def raw_offset(index: int) -> int:
        nonlocal shift, escape
        while escape is not None and escape.start() < index + shift:
            shift += escape.end() - escape.start() - 1
            escape = next(escapes, None)
        return index + shift

    for match in matches:
        yield raw_offset(match.start()), raw_offset(match.end())


def scrub_file_text(path: Path, text: str, secrets: Sequence[str]) -> str:
    """Replace secrets without changing JSON delimiters or digit-only numbers."""
    ordered = _normalize(secrets)
    if not ordered:
        return text
    json_file = path.suffix.lower() in (".json", ".jsonl")
    token_pattern = _pattern(ordered)
    outside = [s for s in ordered if not s.isdigit()] if json_file else ordered
    gap_pattern = _pattern(outside) if outside != ordered else token_pattern
    for _ in range(MAX_REDACTION_PASSES):
        parts = []
        end = 0
        for start, stop, quoted in _segments(text, json_file):
            raw = text[start:stop]
            value = _decode(raw) if quoted else raw
            pattern = token_pattern if quoted else gap_pattern
            for left, right in _match_spans(pattern, raw, value):
                parts.extend((text[end : start + left], REDACTED))
                end = start + right
        if not parts:
            break
        parts.append(text[end:])
        text = "".join(parts)
    return text


def find_leaked_secrets(path: Path, text: str, secrets: Sequence[str]) -> list[str]:
    """Return all original secrets that match under the same redaction rules."""
    remaining = {secret: _pattern([secret]) for secret in _normalize(secrets)}
    if not remaining:
        return []
    json_file = path.suffix.lower() in (".json", ".jsonl")
    leaked: set[str] = set()
    for start, stop, quoted in _segments(text, json_file):
        raw = text[start:stop]
        value = _decode(raw) if quoted else raw
        found = [
            secret
            for secret, pattern in remaining.items()
            if (quoted or not json_file or not secret.isdigit())
            and pattern.search(value)
        ]
        for secret in found:
            leaked.add(secret)
            del remaining[secret]
        if not remaining:
            break
    return sorted(leaked)
