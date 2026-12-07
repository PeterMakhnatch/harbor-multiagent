import json
from io import StringIO

import pytest
from rich.console import Console

from harbor.agents.agent_auth_resolution import MissingModelCredentialError
from harbor.cli.agent_auth_resolution import (
    AgentAuthResolutionError,
    job_agent_auth_resolution,
    print_job_agent_auth_resolution,
)
from harbor.models.job.config import JobConfig
from harbor.models.trial.config import AgentConfig

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    monkeypatch.setattr("os.environ", {})


def _job(**kwargs):
    return JobConfig(
        agents=[AgentConfig(name="codex", model_name="openai/gpt-6", **kwargs)]
    )


@pytest.mark.parametrize(
    "value",
    [
        " ",
        " secret-token-1234",
        "secret-token-1234 ",
        "secret\n-token-1234",
        "secret-\x1b[2J",
        "secret-\u202e1234",
    ],
)
@pytest.mark.parametrize("source", ["scoped", "ambient", "template"])
def test_rejects_malformed_credentials_before_rendering(monkeypatch, source, value):
    env = {}
    if source == "scoped":
        env["OPENAI_API_KEY"] = value
    elif source == "ambient":
        monkeypatch.setenv("OPENAI_API_KEY", value)
    else:
        monkeypatch.setenv("OUTSIDE_KEY", value)
        env["OPENAI_API_KEY"] = "${OUTSIDE_KEY}"
    config = _job(env=env)
    with pytest.raises(AgentAuthResolutionError, match="API key contains") as caught:
        job_agent_auth_resolution(config)
    assert "secret" not in str(caught.value)
    stream = StringIO()
    with pytest.raises(AgentAuthResolutionError):
        print_job_agent_auth_resolution(config, Console(file=stream))
    assert stream.getvalue() == ""


@pytest.mark.parametrize(
    "options",
    [
        {"model_api_key_name": "secret-value\n"},
        {"model_api_key_name": " SECRET_VALUE "},
        {"kwargs": {"model_api_format": "secret-value\n"}},
        {"kwargs": {"model_api_format": " openai_responses "}},
        {
            "kwargs": {
                "config": {
                    "model_provider": "custom",
                    "model_providers": {"custom": {"env_key": "secret-value\n"}},
                }
            }
        },
        {"env": {"OPENAI_API_KEY ": "secret-value"}},
        {"env": {"secret-value\x1b_NAME": "opaque"}},
        {"env": {"OPENAI_BASE_URL": "secret-value://example.test"}},
        {"env": {"OPENAI_BASE_URL": "secret-value:password@example.test"}},
        {"env": {"OPENAI_BASE_URL": "https://example.test/secret-value\n"}},
    ],
)
def test_invalid_auth_names_formats_and_endpoints_have_safe_failures(options):
    with pytest.raises(AgentAuthResolutionError) as caught:
        job_agent_auth_resolution(_job(**options))
    assert "secret-value" not in str(caught.value)
    assert "SECRET_VALUE" not in str(caught.value)


@pytest.mark.parametrize("method", ["", " key", "secret-value\nmethod", "oauth\u202e"])
def test_acp_authentication_method_id_is_validated_without_echoing_it(method):
    agent = AgentConfig(name="acp", kwargs={"authenticate_method_id": method})
    with pytest.raises(
        AgentAuthResolutionError, match="^Invalid ACP authentication method ID$"
    ):
        job_agent_auth_resolution(JobConfig(agents=[agent]))


def test_resolver_error_does_not_echo_native_auth_input():
    config = _job(env={"CODEX_FORCE_AUTH_JSON": "private-token-234567"})
    with pytest.raises(
        AgentAuthResolutionError, match="authentication configuration"
    ) as caught:
        job_agent_auth_resolution(config)
    assert "private-token-234567" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_missing_explicit_key_preserves_typed_failure_and_selector():
    with pytest.raises(MissingModelCredentialError, match="CUSTOM_KEY"):
        job_agent_auth_resolution(_job(model_api_key_name="CUSTOM_KEY"))


def test_json_and_rich_preserve_previews_but_not_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-secret-4321")
    config = _job(
        env={
            "OPENAI_API_KEY": "opaque credential = value-1234",
            "UNRELATED_MULTILINE": "hello\nworld",
            "OPENAI_BASE_URL": "https://user:password@example.test/v1?key=query-secret",
        }
    )
    details = job_agent_auth_resolution(config)[0]
    stream = StringIO()
    print_job_agent_auth_resolution(config, Console(file=stream, width=120))
    assert details["api_key_preview"] == "********1234"
    for output in (json.dumps(details), stream.getvalue()):
        assert "********1234" in output
        assert "********4321" in output
        assert "example.test/v1" in output
        assert "opaque credential" not in output
        assert "ambient-secret" not in output
        assert "password" not in output
        assert "query-secret" not in output


def test_keeps_explicit_empty_key_selection(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-key-1234")
    details = job_agent_auth_resolution(_job(env={"OPENAI_API_KEY": ""}))[0]
    assert details["api_key_status"] == "empty"
    assert details["api_key_preview"] == ""
