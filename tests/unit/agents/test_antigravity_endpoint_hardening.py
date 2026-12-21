import logging

import pytest

from harbor.agents.installed.antigravity_base_url import (
    http_endpoint_scheme,
    validate_base_url,
)


def _validate(base_url: str, allow_http: str | None = None) -> None:
    env = {"HARBOR_ALLOW_INSECURE_MODEL_BASE_URL": allow_http}
    validate_base_url(base_url, env.get, logging.getLogger(__name__))


@pytest.mark.parametrize(
    "base_url",
    [
        "https://example.com",
        "HTTPS://example.com:443/v1beta/models?alt=json",
        "https://[::1]:8443/v1beta",
        "https://[2001:DB8::1]:00443/v1beta",
        "https://example.com/a%20path?next=%2Fv1",
        "https://host.docker.internal:8080/genai",
    ],
)
def test_accepts_unambiguous_https_endpoints(base_url):
    _validate(base_url)


def test_shared_scheme_helper_has_no_gemini_transport_policy():
    assert http_endpoint_scheme("HTTP://example.com:80/v1", name="AIDER_URL") == "http"

    with pytest.raises(ValueError, match="AIDER_URL") as exc_info:
        http_endpoint_scheme(
            "https://example.com:/credential-sentinel", name="AIDER_URL"
        )

    message = str(exc_info.value)
    assert "must be an absolute http(s) URL" in message
    assert "GOOGLE_GEMINI_BASE_URL" not in message
    assert "credential-sentinel" not in message


@pytest.mark.parametrize("allow_http", ["true", "1", "yes", " TRUE "])
def test_preserves_explicit_http_opt_out(allow_http):
    _validate("http://host.docker.internal:8080/genai", allow_http)


@pytest.mark.parametrize("allow_http", [None, "", "false", "0", "no"])
def test_http_still_requires_an_explicit_true_opt_out(allow_http):
    with pytest.raises(ValueError, match="uses plain HTTP"):
        _validate("http://host.docker.internal:8080/genai", allow_http)


@pytest.mark.parametrize(
    "base_url",
    [
        "credential-sentinel",
        "ftp://credential-sentinel",
        "https:///credential-sentinel",
        "https://[credential-sentinel",
        "https://credential-sentinel:bad",
        "https://credential-sentinel:0",
        "https://credential-sentinel:-1",
        "https://credential-sentinel:65536",
        "https://credential-sentinel:",
        "https://credential-sentinel:/path",
        "https://[::1]credential-sentinel/path",
        "https://[::1]:443credential-sentinel/path",
        "https://[::1]credential-sentinel:443/path",
        "https://[::1]:/credential-sentinel",
        "https://credential-sentinel／path",
        "https://credential-sentinel\\evil.test/path",
        "https://credential-sentinel/#fragment",
        "https://credential-sentinel/#",
    ],
)
def test_rejects_malformed_or_ambiguous_endpoints_without_disclosure(base_url):
    with pytest.raises(ValueError, match="GOOGLE_GEMINI_BASE_URL") as exc_info:
        _validate(base_url)

    assert "credential-sentinel" not in str(exc_info.value)


@pytest.mark.parametrize("control", ["\x00", "\x1f", "\x7f", "\u009f"])
def test_rejects_non_whitespace_controls_without_disclosure(control):
    base_url = f"https://example.com/credential-sentinel{control}"

    with pytest.raises(ValueError, match="GOOGLE_GEMINI_BASE_URL") as exc_info:
        _validate(base_url)

    assert "credential-sentinel" not in str(exc_info.value)


def test_preserves_whitespace_diagnostic_without_disclosure():
    with pytest.raises(ValueError, match="contains whitespace") as exc_info:
        _validate("https://example.com/credential-sentinel\n")

    assert "credential-sentinel" not in str(exc_info.value)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://@example.com",
        "https://user@example.com",
        "https://:credential-sentinel@example.com",
        "https://user:credential-sentinel@example.com",
    ],
)
def test_rejects_all_userinfo_without_disclosure(base_url):
    with pytest.raises(ValueError, match="must not embed credentials") as exc_info:
        _validate(base_url)

    assert "credential-sentinel" not in str(exc_info.value)


def test_sanitizes_malformed_http_opt_out_diagnostic():
    with pytest.raises(ValueError, match="cannot parse value as bool") as exc_info:
        _validate("http://example.com", "credential-sentinel")

    message = str(exc_info.value)
    assert "Invalid value for 'HARBOR_ALLOW_INSECURE_MODEL_BASE_URL'" in message
    assert "expected true/false/1/0/yes/no" in message
    assert "credential-sentinel" not in message
