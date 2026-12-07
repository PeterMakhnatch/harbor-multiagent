import pytest

from harbor.utils.optional_import import MissingExtraError


@pytest.mark.parametrize(
    ("package", "extra"),
    [
        ("azure-containerapps-sandbox", "aca-sandbox"),
        ("python-multipart", "sbx"),
        ("example_sdk.core-2", "example_extra.v2"),
        ("A", "0"),
    ],
)
def test_valid_distribution_names_preserve_install_commands(package, extra):
    error = MissingExtraError(package=package, extra=extra, hint="")
    assert error.package == package
    assert error.extra == extra
    assert str(error) == (
        f"The '{package}' package is required but not installed. Install it with:\n"
        f"  pip install 'harbor[{extra}]'\n"
        f"  uv tool install 'harbor[{extra}]'"
    )


@pytest.mark.parametrize(
    "invalid_name",
    [
        "",
        " example",
        "example ",
        "example\nname",
        "example\x00name",
        "example'name",
        "example/name",
        "example[name]",
        "example,name",
        "example>=1",
        "-example",
        "example_",
        "example.é",
        None,
        123,
    ],
)
@pytest.mark.parametrize(
    ("field", "diagnostic"),
    [
        ("package", "Invalid optional dependency package name"),
        ("extra", "Invalid Harbor extra name"),
    ],
)
def test_invalid_names_raise_without_echoing_inputs(invalid_name, field, diagnostic):
    names = {"package": "example", "extra": "example"}
    names[field] = invalid_name
    with pytest.raises(ValueError) as error:
        MissingExtraError(**names, hint="Do not include this hint")
    assert str(error.value) == diagnostic
