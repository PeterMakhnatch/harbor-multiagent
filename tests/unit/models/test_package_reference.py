import pytest
from pydantic import ValidationError

from harbor.models.package.reference import PackageReference


@pytest.mark.parametrize(
    "name",
    [
        "org/name\n",
        "org/name\r",
        "org /name",
        "org/\tname",
        "org/name\x00",
        "org/name\x7f",
    ],
)
def test_rejects_whitespace_and_control_characters_in_name(name: str) -> None:
    with pytest.raises(ValidationError):
        PackageReference(name=name)


@pytest.mark.parametrize("name", ["org/name\n", "org/name\r\n", "org/\tname"])
def test_parse_rejects_whitespace_and_control_characters_in_name(name: str) -> None:
    with pytest.raises(ValidationError):
        PackageReference.parse(name)


@pytest.mark.parametrize(
    "ref",
    [
        "",
        " ",
        "\t",
        "\n",
        "\r",
        "\v",
        "\f",
        "\x00",
        "\x1f",
        "\x7f",
        "\u00a0",
        "\u2003",
        "\u2029",
        "latest\n",
        "lat est",
        "latest\x00",
        "latest\x7f",
    ],
)
def test_rejects_empty_whitespace_and_control_character_refs(ref: str) -> None:
    with pytest.raises(ValidationError):
        PackageReference(name="org/name", ref=ref)


@pytest.mark.parametrize(
    "ref",
    [
        "",
        " ",
        "\t",
        "\n",
        "\r",
        "\x00",
        "\x1f",
        "\x7f",
        "\u00a0",
        "latest\n",
    ],
)
def test_parse_rejects_empty_whitespace_and_control_character_refs(ref: str) -> None:
    with pytest.raises(ValidationError):
        PackageReference.parse(f"org/name@{ref}")


@pytest.mark.parametrize(
    "name",
    [
        "org/name",
        "org-1/name_2",
        "org.name/name.with.dots",
        "0org/9name",
        "a/b",
        "Org/Name",
    ],
)
def test_accepts_valid_names(name: str) -> None:
    package = PackageReference(name=name)

    assert package.name == name
    assert package.ref == "latest"


@pytest.mark.parametrize(
    "ref",
    [
        "latest",
        "v1.2.3",
        "42",
        "sha256:0123abcdefABCDEF",
        "feature/foo",
        "release@candidate",
        "révision",
    ],
)
def test_accepts_valid_refs(ref: str) -> None:
    package = PackageReference(name="org/name", ref=ref)

    assert package.ref == ref


def test_parse_defaults_to_latest_without_at() -> None:
    assert PackageReference.parse("org/name") == PackageReference(name="org/name")


def test_parse_preserves_valid_ref() -> None:
    assert PackageReference.parse("org/name@v1.2.3") == PackageReference(
        name="org/name", ref="v1.2.3"
    )
