import json
from types import SimpleNamespace

import pytest

from harbor.agents.agent_auth_resolution import ResolvedModelConnection
from harbor.agents.computer_1.computer_1 import Computer1
from harbor.agents.computer_1.providers.generic import (
    GenericJsonProvider,
    parse_computer_1_response,
    validate_provider_config,
)
from harbor.llms.base import LLMResponse


@pytest.mark.parametrize(
    "kwargs,field",
    [
        ({"model_name": ""}, "model_name"),
        ({"model_name": "provider/model\nprivate-token"}, "model_name"),
        ({"model_name": "openai/"}, "model_name"),
        ({"model_name": "https://private-token"}, "model_name"),
        ({"base_url": "ftp://private-token.example"}, "base_url"),
        ({"base_url": "https:///v1"}, "base_url"),
        ({"base_url": "https://user:private-token@example.com"}, "base_url"),
        ({"base_url": "https://example.com/v1?token=private-token"}, "base_url"),
        ({"base_url": "https://example.com\n/v1"}, "base_url"),
        ({"base_url": "https://example.com:99999"}, "base_url"),
        ({"base_url": "https://[::1]extra/v1"}, "base_url"),
        ({"base_url": "https://example.com\\private-token"}, "base_url"),
        ({"api_key": ""}, "api_key"),
        ({"api_key": "Bearer private-token"}, "api_key"),
        ({"api_key": "private-token\r\n"}, "api_key"),
        ({"api_key": 123}, "api_key"),
    ],
)
def test_provider_validation_rejects_malformed_strings_without_values(kwargs, field):
    config = {"model_name": "openrouter/team/model:free", **kwargs}
    with pytest.raises(ValueError, match=field) as exc:
        validate_provider_config(**config)
    assert "private-token" not in str(exc.value)


@pytest.mark.parametrize("field", ["timeout", "max_tokens"])
@pytest.mark.parametrize(
    "value", [True, False, -1, 0, float("nan"), float("inf"), 10**100, "1"]
)
def test_provider_validation_rejects_invalid_numeric_options(field, value):
    with pytest.raises(ValueError, match=field):
        validate_provider_config(model_name="model", **{field: value})


@pytest.mark.parametrize("url", ["http://localhost:8000/v1", "https://[::1]:443/v1"])
def test_provider_validation_allows_valid_connection_options(url):
    validate_provider_config(
        model_name="openrouter/team/model:free",
        base_url=url,
        api_key="opaque-key",
        timeout=0.25,
        max_tokens=2048,
    )
    with pytest.raises(ValueError, match="max_tokens"):
        validate_provider_config(model_name="model", max_tokens=1.5)


def _agent(connection, *, llm_kwargs=None, llm_call_kwargs=None):
    return SimpleNamespace(
        _model_name="openai/custom-model",
        model_connection=connection,
        options=SimpleNamespace(
            llm_kwargs=llm_kwargs,
            llm_call_kwargs=llm_call_kwargs,
        ),
        _desktop_geometry=SimpleNamespace(desktop_width=1024, desktop_height=900),
        _enable_images=False,
    )


def test_generic_factory_uses_resolved_credentials_and_accepts_keyless_routes():
    custom = ResolvedModelConnection(
        provider="openai", api_key="", user_supplied_base_url="http://localhost:8000/v1"
    )
    assert (
        GenericJsonProvider.from_agent(
            _agent(custom, llm_kwargs={"api_key": "unused invalid key"})
        ).model_name
        == "openai/custom-model"
    )
    keyless = ResolvedModelConnection(provider="vertex_ai")
    assert (
        GenericJsonProvider.from_agent(_agent(keyless)).model_name
        == "openai/custom-model"
    )
    default = ResolvedModelConnection(
        provider="openai", candidate_base_url="https://api.openai.com/v1"
    )
    with pytest.raises(ValueError, match="model API key"):
        GenericJsonProvider.from_agent(_agent(default))
    GenericJsonProvider.from_agent(
        _agent(default, llm_kwargs={"api_key": "inline-key"})
    )


@pytest.mark.parametrize(
    "override,error",
    [
        ({"timeout": float("nan")}, "timeout"),
        ({"max_tokens": False}, "max_tokens"),
        ({"max_output_tokens": 10**100}, "max_tokens"),
        ({"api_base": "https://user:private-token@example.com"}, "base_url"),
        ({"api_key": "private-token\n"}, "api_key"),
    ],
)
def test_real_generic_factory_validates_request_overrides(
    tmp_path, monkeypatch, override, error
):
    monkeypatch.setattr(
        "harbor.agents.computer_1.computer_1.LiteLLM", lambda **kwargs: object()
    )
    agent = Computer1(
        logs_dir=tmp_path,
        model_name="openai/custom-model",
        provider="litellm",
        enable_images=False,
        base_url="https://custom.example/v1",
        llm_call_kwargs=override,
    )
    with pytest.raises(ValueError, match=error) as exc:
        agent._build_provider()
    assert "private-token" not in str(exc.value)


def test_generic_factory_rejects_invalid_constructor_options():
    connection = ResolvedModelConnection(
        user_supplied_base_url="http://localhost:8000/v1"
    )
    with pytest.raises(ValueError, match="timeout"):
        GenericJsonProvider.from_agent(
            _agent(connection, llm_kwargs={"timeout": False})
        )


@pytest.mark.parametrize(
    "content",
    [
        None,
        {"action": {"type": "done"}},
        '{"analysis": "private-token" "action": {"type": "done"}}',
        '{"action": {"type": "private-token"}}',
        '{"action": {"type": "navigate", "url": {"secret": "private-token"}}}',
        '{"action": ' + "[" * 5000 + "0" + "]" * 5000 + "}",
    ],
)
def test_generic_invalid_response_requests_retry_without_content_preview(content):
    provider = GenericJsonProvider(
        model_name="model", desktop_width=1024, desktop_height=900
    )
    step = provider.parse(LLMResponse(content=content))
    assert step.needs_retry
    assert step.action is None
    assert "private-token" not in step.feedback


def test_generic_parser_handles_nonfinite_numbers_and_preserves_numeric_strings():
    parsed = parse_computer_1_response(
        json.dumps(
            {
                "action": {
                    "type": "click",
                    "x": float("inf"),
                    "y": "20",
                    "duration": "NaN",
                    "timeout_sec": 10**400,
                    "zoom_region": [0, 0, float("nan"), 10],
                }
            }
        )
    )
    assert not parsed.error
    assert parsed.action is not None
    assert parsed.action.x is None
    assert parsed.action.y == 20
    assert parsed.action.duration is None
    assert parsed.action.timeout_sec is None
    assert parsed.action.zoom_region is None
