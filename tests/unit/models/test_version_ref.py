import pytest
from pydantic import ValidationError

from harbor.models.package.version_ref import (
    RefType,
    VersionRef,
    format_content_hash,
    normalize_content_hash,
    validate_tag,
)

_ASCII_CONTROLS = [chr(code) for code in (*range(32), 127)]
_MALFORMED_DIGESTS = [
    "sha256:",
    "sha256: ",
    "sha256:xyz",
    "sha256:12xz",
    "sha256:１２",
    "sha256:abc:def",
    "sha256:-abc",
    "sha256:0x12",
]


@pytest.mark.parametrize(
    ("raw", "expected_type", "expected_value"),
    [
        (None, RefType.TAG, "latest"),
        ("", RefType.TAG, "latest"),
        ("latest", RefType.TAG, "latest"),
        ("stable", RefType.TAG, "stable"),
        ("v1.2", RefType.TAG, "v1.2"),
        ("release-candidate", RefType.TAG, "release-candidate"),
        ("Stable", RefType.TAG, "Stable"),
        ("-leading", RefType.TAG, "-leading"),
        ("name_with_underscore", RefType.TAG, "name_with_underscore"),
        ("release-β", RefType.TAG, "release-β"),
        ("²", RefType.TAG, "²"),
        ("１２", RefType.TAG, "１２"),
        ("١", RefType.TAG, "١"),
        ("SHA256:ABC", RefType.TAG, "SHA256:ABC"),
        ("0", RefType.REVISION, "0"),
        ("3", RefType.REVISION, "3"),
        ("007", RefType.REVISION, "007"),
        ("sha256:a", RefType.DIGEST, "sha256:a"),
        ("sha256:F", RefType.DIGEST, "sha256:F"),
        (
            "sha256:0123456789abcdefABCDEF",
            RefType.DIGEST,
            "sha256:0123456789abcdefABCDEF",
        ),
    ],
)
def test_parse_valid_compatibility(raw, expected_type, expected_value):
    parsed = VersionRef.parse(raw)

    assert parsed.type == expected_type
    assert parsed.value == expected_value


@pytest.mark.parametrize(
    ("ref_type", "value"),
    [
        (RefType.TAG, "latest"),
        (RefType.TAG, "Stable"),
        (RefType.TAG, "²"),
        (RefType.TAG, "１２"),
        (RefType.TAG, "SHA256:ABC"),
        (RefType.REVISION, "0"),
        (RefType.REVISION, "007"),
        (RefType.DIGEST, "sha256:a"),
        (RefType.DIGEST, "sha256:ABCDEF"),
    ],
)
def test_direct_valid_models(ref_type, value):
    parsed = VersionRef(type=ref_type, value=value)

    assert parsed.type == ref_type
    assert parsed.value == value


@pytest.mark.parametrize(
    "raw",
    [
        "stable tag",
        " stable",
        "stable ",
        "stable\ttag",
        "stable\ntag",
        "\u00a0stable",
        "stable\u2003",
        "release\u202ftag",
    ],
)
def test_parse_rejects_whitespace(raw):
    with pytest.raises(ValueError):
        VersionRef.parse(raw)


@pytest.mark.parametrize("control", _ASCII_CONTROLS)
def test_parse_rejects_ascii_controls(control):
    with pytest.raises(ValueError):
        VersionRef.parse(f"stable{control}tag")


@pytest.mark.parametrize("raw", _MALFORMED_DIGESTS)
def test_parse_rejects_malformed_digests(raw):
    with pytest.raises(ValueError):
        VersionRef.parse(raw)


@pytest.mark.parametrize("raw", _MALFORMED_DIGESTS)
def test_direct_digest_rejects_malformed_payloads(raw):
    with pytest.raises(ValidationError):
        VersionRef(type=RefType.DIGEST, value=raw)


@pytest.mark.parametrize(
    ("ref_type", "value"),
    [
        (RefType.TAG, "3"),
        (RefType.TAG, "sha256:abc"),
        (RefType.TAG, "sha256:"),
        (RefType.TAG, "sha256:xyz"),
        (RefType.REVISION, "latest"),
        (RefType.REVISION, "²"),
        (RefType.REVISION, "１２"),
        (RefType.REVISION, "sha256:abc"),
        (RefType.DIGEST, "latest"),
        (RefType.DIGEST, "3"),
    ],
)
def test_direct_model_rejects_inconsistent_type_and_value(ref_type, value):
    with pytest.raises(ValidationError):
        VersionRef(type=ref_type, value=value)


@pytest.mark.parametrize("ref_type", list(RefType))
def test_direct_model_rejects_empty_values(ref_type):
    with pytest.raises(ValidationError):
        VersionRef(type=ref_type, value="")


@pytest.mark.parametrize("ref_type", list(RefType))
@pytest.mark.parametrize(
    "value",
    ["bad value", "bad\nvalue", "bad\u2003value", "bad\x00value", "bad\x7fvalue"],
)
def test_direct_model_rejects_whitespace_and_controls(ref_type, value):
    with pytest.raises(ValidationError):
        VersionRef(type=ref_type, value=value)


@pytest.mark.parametrize(
    "tag",
    ["latest", "stable", "v1.2", "release-candidate", "0abc", "a", "a..--", "sha256"],
)
def test_validate_tag_accepts_valid_tags(tag):
    assert validate_tag(tag) == tag


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "0",
        "123",
        "Stable",
        "-stable",
        ".stable",
        "stable_name",
        "sha256:abc",
        "stable tag",
        "²",
        "１２",
    ],
)
def test_validate_tag_preserves_existing_rejections(tag):
    with pytest.raises(ValueError):
        validate_tag(tag)


@pytest.mark.parametrize("tag", ["stable\n", "stable\r\n", "stable\n\n", "\n"])
def test_validate_tag_rejects_newline_bypass(tag):
    with pytest.raises(ValueError):
        validate_tag(tag)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("abc", "abc"),
        ("AbC123", "abc123"),
        (" sha256:AbC123 ", "abc123"),
        ("\u2003SHA256:ABC\u2003", "abc"),
        ("NOT-HEX", "not-hex"),
        ("abc def", "abc def"),
        ("sha256:sha256:Ab", "sha256:ab"),
    ],
)
def test_normalize_content_hash_valid_compatibility(raw, expected):
    assert normalize_content_hash(raw) == expected


@pytest.mark.parametrize("raw", ["", " ", "\u2003", "sha256:", " SHA256: "])
def test_normalize_content_hash_rejects_empty_normalized_values(raw):
    with pytest.raises(ValueError):
        normalize_content_hash(raw)


@pytest.mark.parametrize("control", _ASCII_CONTROLS)
def test_normalize_content_hash_rejects_ascii_controls(control):
    with pytest.raises(ValueError):
        normalize_content_hash(f"ab{control}cd")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" AbC ", "sha256:abc"),
        ("SHA256:AbC", "sha256:abc"),
        ("not-hex", "sha256:not-hex"),
    ],
)
def test_format_content_hash_valid_compatibility(raw, expected):
    assert format_content_hash(raw) == expected


@pytest.mark.parametrize("raw", ["", "sha256:", "abc\n", "\x7fabc"])
def test_format_content_hash_inherits_rejections(raw):
    with pytest.raises(ValueError):
        format_content_hash(raw)
