import pytest

from harbor.agents.session_id_headers import validate_session_id_headers


def test_none_is_preserved():
    assert validate_session_id_headers(None) is None


@pytest.mark.parametrize(
    "headers",
    [
        [],
        ["X"],
        ["Modal-Session-ID", "X-Session-ID", "x-Custom-01"],
        [
            "!#$%&'*+-.^_`|~",
            "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
        ],
    ],
)
def test_valid_headers_are_copied_in_order(headers):
    result = validate_session_id_headers(headers)

    assert result == headers
    assert result is not headers
    result.append("Another-Header")
    assert "Another-Header" not in headers


def test_maximum_header_count_and_name_length():
    headers = [f"X-Header-{index}" for index in range(31)] + ["X" * 256]

    assert validate_session_id_headers(headers) == headers


def test_too_many_header_names_does_not_expose_input():
    headers = [f"Secret-Header-{index}" for index in range(33)]

    with pytest.raises(ValueError, match="at most 32") as exc:
        validate_session_id_headers(headers)

    assert "secret" not in str(exc.value).lower()


@pytest.mark.parametrize(
    "headers",
    ["secret-token", ("secret-token",), {"secret-token": "secret-value"}, 42],
)
def test_non_list_input_does_not_expose_input(headers):
    with pytest.raises(ValueError, match="list") as exc:
        validate_session_id_headers(headers)

    assert "secret" not in str(exc.value).lower()


@pytest.mark.parametrize(
    "name",
    [
        "",
        "secret token",
        "secret:token",
        "secret\r\ntoken",
        "secret\n",
        "secret\t",
        "secret\x00token",
        "secreté",
        "secret-" + "X" * 250,
        b"secret-token",
        {"secret-token": "secret-value"},
        42,
        None,
    ],
)
def test_invalid_header_name_does_not_expose_input(name):
    with pytest.raises(ValueError, match="Invalid HTTP header name") as exc:
        validate_session_id_headers([name])

    assert "secret" not in str(exc.value).lower()


@pytest.mark.parametrize(
    "name",
    [
        "Authorization",
        "Proxy-Authorization",
        "Cookie",
        "Set-Cookie",
        "Host",
        "Content-Length",
        "Transfer-Encoding",
        "Connection",
    ],
)
@pytest.mark.parametrize("case", [str.lower, str.upper, str.swapcase])
def test_reserved_header_names_are_rejected_without_exposing_input(name, case):
    with pytest.raises(ValueError, match="Reserved") as exc:
        validate_session_id_headers(["X-Secret-Token", case(name)])

    assert "secret" not in str(exc.value).lower()


@pytest.mark.parametrize(
    "duplicate", ["X-Secret-Token", "x-secret-token", "X-SECRET-TOKEN"]
)
def test_duplicate_header_names_are_rejected_without_exposing_input(duplicate):
    with pytest.raises(ValueError, match="Duplicate") as exc:
        validate_session_id_headers(["X-Secret-Token", "X-Other", duplicate])

    assert "secret" not in str(exc.value).lower()


def test_custom_names_similar_to_reserved_headers_are_accepted():
    headers = ["X-Authorization", "X-Cookie", "Host-ID", "Connection-Session"]

    assert validate_session_id_headers(headers) == headers
