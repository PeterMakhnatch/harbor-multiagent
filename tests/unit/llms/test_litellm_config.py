import json

import httpx
import litellm
import pytest

from harbor.agents.agent_auth_resolution import (
    ResolvedModelConnection,
    parse_model_name,
)
from harbor.llms.litellm_config import (
    configure_litellm_debug,
    litellm_api_base,
    litellm_credential_kwargs,
    litellm_model_name,
    require_litellm_credentials,
    with_litellm_api_base,
    with_litellm_credentials,
)


def test_configure_litellm_debug_suppresses_by_default():
    configure_litellm_debug(debug=False)
    assert litellm.suppress_debug_info is True


def test_configure_litellm_debug_enables_when_debug():
    configure_litellm_debug(debug=True)
    assert litellm.suppress_debug_info is False

    configure_litellm_debug(debug=False)


@pytest.mark.parametrize("skip", [False, True])
@pytest.mark.parametrize("requested", ["openrouter/vendor/team/model:tag", "haiku"])
def test_no_override_keeps_original_litellm_slug(requested, skip, monkeypatch):
    def unexpected_parse(*args, **kwargs):
        raise AssertionError("no override must not parse or rebuild the slug")

    monkeypatch.setattr(
        "harbor.agents.agent_auth_resolution.parse_model_name", unexpected_parse
    )
    assert litellm_model_name(requested, skip_model_parsing=skip) == requested


@pytest.mark.parametrize("skip", [False, True])
@pytest.mark.parametrize(
    "requested",
    [
        "openai/gpt-6",
        "openrouter/anthropic/claude-sonnet-4-6",
        "azure/mistral-large-latest",
        "cohere/command-r-plus",
        "unknown/publisher/team/model:tag",
        "haiku",
    ],
)
@pytest.mark.parametrize(
    "model_api_format,path",
    [
        ("openai_chat_completions", "/v1/chat/completions"),
        ("openai_responses", "/v1/responses"),
        ("anthropic_messages", "/v1/messages"),
    ],
)
def test_explicit_format_selects_actual_wire_protocol(
    requested, skip, model_api_format, path, monkeypatch
):
    captured = []

    def send(client, request, *args, **kwargs):
        captured.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            400,
            request=request,
            json={"error": {"type": "invalid_request_error", "message": "captured"}},
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    model = litellm_model_name(
        requested, model_api_format=model_api_format, skip_model_parsing=skip
    )
    base_url = "http://wire.invalid" + (
        "" if model_api_format == "anthropic_messages" else "/v1"
    )
    with pytest.raises(litellm.BadRequestError):
        if model_api_format == "openai_responses":
            litellm.responses(
                model=model,
                input="test",
                api_base=base_url,
                api_key="dummy-selected-key",
                max_retries=0,
            )
        else:
            litellm.completion(
                model=model,
                messages=[{"role": "user", "content": "test"}],
                api_base=base_url,
                api_key="dummy-selected-key",
                max_tokens=16,
                num_retries=0,
            )
    expected_id = requested if skip else parse_model_name(requested)[1]
    assert captured
    assert all(observed_path == path for observed_path, _ in captured)
    assert all(body["model"] == expected_id for _, body in captured)


@pytest.mark.parametrize("configured", [False, True])
def test_protocol_override_delivers_only_configured_endpoint(configured):
    url = "https://openrouter.ai/api/v1"
    connection = ResolvedModelConnection(
        candidate_base_url=url,
        user_supplied_base_url=url if configured else None,
    )
    assert litellm_api_base(connection, model_api_format="anthropic_messages") == (
        url if configured else None
    )
    assert litellm_api_base(connection, model_api_format="openai_chat_completions") == (
        url if configured else None
    )
    assert litellm_api_base(connection) == (url if configured else None)


@pytest.mark.parametrize(
    "api_format,hostname",
    [
        ("openai_chat_completions", "api.openai.com"),
        ("anthropic_messages", "api.anthropic.com"),
    ],
)
def test_protocol_only_override_leaves_actual_host_to_litellm(
    api_format, hostname, monkeypatch
):
    from harbor.agents.agent_auth_resolution import resolve_agent_model_connection
    from harbor.models.trial.config import AgentConfig

    monkeypatch.setattr("os.environ", {"LITELLM_LOCAL_MODEL_COST_MAP": "True"})
    config = AgentConfig(
        name="mini-swe-agent",
        model_name="openrouter/anthropic/claude-sonnet-4",
        model_api_format=api_format,
        env={"OPENROUTER_API_KEY": "synthetic-key"},
    )
    connection = resolve_agent_model_connection(config)
    captured = []

    def send(client, request, *args, **kwargs):
        captured.append(request.url.host)
        return httpx.Response(
            400,
            request=request,
            json={"error": {"type": "invalid_request_error", "message": "captured"}},
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    with pytest.raises(litellm.BadRequestError):
        litellm.completion(
            model=litellm_model_name(config.model_name, model_api_format=api_format),
            messages=[{"role": "user", "content": "test"}],
            api_base=litellm_api_base(connection, model_api_format=api_format),
            api_key=connection.api_key,
            max_tokens=16,
            num_retries=0,
        )
    assert captured == [hostname]
    assert connection.inference_base_url is None


@pytest.mark.parametrize(
    "requested,skip", [("anthropic/claude-2", False), ("claude-2", True)]
)
def test_legacy_text_model_does_not_silently_ignore_messages_override(requested, skip):
    with pytest.raises(ValueError, match="legacy Anthropic text API"):
        litellm_model_name(
            requested, model_api_format="anthropic_messages", skip_model_parsing=skip
        )


ASCII_CONTROLS = ["\x00", "\n", "\t", "\x1f", "\x7f"]


def assert_control_rejected(deliver, field_name, value):
    with pytest.raises(ValueError) as error:
        deliver()
    message = str(error.value)
    assert field_name in message
    assert value not in message
    assert repr(value) not in message
    assert "private-marker" not in message


@pytest.mark.parametrize("control", ASCII_CONTROLS)
@pytest.mark.parametrize(
    "deliver",
    [litellm_api_base, with_litellm_api_base, with_litellm_credentials],
)
@pytest.mark.parametrize("url_field", ["resolved_base_url", "user_supplied_base_url"])
def test_execution_base_url_rejects_ascii_controls(deliver, control, url_field):
    value = f"https://example.invalid/{control}private-marker"
    connection = ResolvedModelConnection(
        provider="openai",
        base_url_source_name="OPENAI_BASE_URL",
        **{url_field: value},
    )
    assert_control_rejected(lambda: deliver(connection), "OPENAI_BASE_URL", value)


@pytest.mark.parametrize("control", ASCII_CONTROLS)
@pytest.mark.parametrize("delivery", ["require", "kwargs", "env"])
def test_api_key_rejects_ascii_controls_without_secret_disclosure(delivery, control):
    value = f"api-key-{control}private-marker"
    connection = ResolvedModelConnection(
        provider="openai",
        api_key=value,
        api_key_source_name="PRIVATE_API_KEY",
    )

    def deliver():
        if delivery == "require":
            require_litellm_credentials(connection, "test-agent")
        elif delivery == "kwargs":
            litellm_credential_kwargs(connection)
        else:
            with_litellm_credentials(connection)

    assert_control_rejected(deliver, "PRIVATE_API_KEY", value)


@pytest.mark.parametrize("control", ASCII_CONTROLS)
@pytest.mark.parametrize("source", ["explicit_env", "model_kwargs", "connection_env"])
@pytest.mark.parametrize(
    "parameter,env_name",
    [
        ("aws_access_key_id", "AWS_ACCESS_KEY_ID"),
        ("aws_secret_access_key", "AWS_SECRET_ACCESS_KEY"),
        ("aws_session_token", "AWS_SESSION_TOKEN"),
        ("aws_region_name", "AWS_REGION_NAME"),
        ("aws_profile_name", "AWS_PROFILE_NAME"),
    ],
)
def test_selected_aws_value_rejects_ascii_controls(
    source, parameter, env_name, control
):
    value = f"aws-{control}private-marker"
    explicit_env = {env_name: value} if source == "explicit_env" else {}
    model_kwargs = (
        {parameter: "model-valid"}
        if source == "explicit_env"
        else {parameter: value}
        if source == "model_kwargs"
        else {}
    )
    connection = ResolvedModelConnection(
        provider="amazon-bedrock",
        env={env_name: value if source == "connection_env" else "connection-valid"},
    )
    field_name = parameter if source == "model_kwargs" else env_name
    assert_control_rejected(
        lambda: litellm_credential_kwargs(
            connection, explicit_env=explicit_env, model_kwargs=model_kwargs
        ),
        field_name,
        value,
    )


def test_none_empty_and_unselected_aws_values_keep_existing_behavior():
    connection = ResolvedModelConnection(
        provider="openai", api_key="", resolved_base_url=""
    )
    assert litellm_api_base(connection) == ""
    assert with_litellm_api_base(connection) is connection
    assert with_litellm_credentials(connection).env["OPENAI_API_KEY"] == ""
    require_litellm_credentials(connection, "test-agent")
    assert litellm_credential_kwargs(connection) == {"api_key": ""}

    aws_connection = ResolvedModelConnection(provider="amazon-bedrock")
    assert litellm_api_base(aws_connection) is None
    assert litellm_credential_kwargs(aws_connection) == {}
    require_litellm_credentials(aws_connection, "test-agent")

    aws_connection = ResolvedModelConnection(
        provider="amazon-bedrock",
        env={
            "AWS_SECRET_ACCESS_KEY": "connection\nprivate-marker",
            "AWS_SESSION_TOKEN": "connection\x7fprivate-marker",
        },
    )
    kwargs = litellm_credential_kwargs(
        aws_connection,
        explicit_env={"AWS_SECRET_ACCESS_KEY": ""},
        model_kwargs={
            "aws_secret_access_key": "model\tprivate-marker",
            "aws_session_token": None,
        },
    )
    assert kwargs == {"aws_secret_access_key": "", "aws_session_token": None}
