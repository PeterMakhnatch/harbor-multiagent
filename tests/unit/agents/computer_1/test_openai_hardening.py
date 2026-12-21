from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from harbor.agents.computer_1.providers import openai

_SECRET = "sk-test-sensitive-value"
_CLICK = {"type": "click", "x": 10, "y": 20}


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    client = Mock()
    client.responses.create = AsyncMock()
    constructor = Mock(return_value=client)
    monkeypatch.setattr(openai, "AsyncOpenAI", constructor)
    return constructor


def _provider(**overrides):
    return openai.OpenAIComputerUseProvider(
        **{
            "model_name": "openai/gpt-5.4",
            "desktop_width": 1024,
            "desktop_height": 768,
            "api_key": _SECRET,
            **overrides,
        }
    )


def _response(*output, **overrides):
    return {"id": "resp-1", "output": list(output), **overrides}


def _call(**overrides):
    return {
        "type": "computer_call",
        "call_id": "call-1",
        "actions": [_CLICK],
        **overrides,
    }


@pytest.fixture
def agent(tmp_path):
    return SimpleNamespace(
        _session=SimpleNamespace(
            is_session_alive=AsyncMock(return_value=True),
            execute=AsyncMock(),
            latest_png_data_url=AsyncMock(return_value="data:image/png;base64,AAAA"),
        ),
        _session_id="trial-1",
        _recorder=Mock(),
        _context=None,
        _early_termination_reason=None,
        _env_io_dir=tmp_path,
        _screenshot_suffix="webp",
        _capture_screenshot=AsyncMock(return_value="shot.webp"),
        _write_final_answer=AsyncMock(),
        options=SimpleNamespace(max_turns=2),
        logger=Mock(),
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"model_name": ""},
        {"base_url": "ftp://example.com"},
        {"base_url": f"https://{_SECRET}@example.com"},
        {"api_key": ""},
        {"api_key": f"Bearer {_SECRET}"},
        {"timeout": False},
        {"timeout": float("inf")},
        {"max_tokens": True},
        {"max_tokens": 0},
    ],
)
def test_invalid_config_does_not_initialize_client(sdk, overrides):
    with pytest.raises(ValueError) as exc:
        _provider(**overrides)
    assert _SECRET not in str(exc.value)
    sdk.assert_not_called()


def test_effective_env_defaults_are_validated(sdk, monkeypatch):
    with pytest.raises(ValueError):
        _provider(api_key=None)
    monkeypatch.setenv("OPENAI_API_KEY", f"Bearer {_SECRET}")
    with pytest.raises(ValueError) as exc:
        _provider(api_key=None)
    assert _SECRET not in str(exc.value)
    monkeypatch.setenv("OPENAI_API_KEY", _SECRET)
    monkeypatch.setenv("OPENAI_BASE_URL", f"https://{_SECRET}@example.com")
    with pytest.raises(ValueError) as exc:
        _provider(api_key=None)
    assert _SECRET not in str(exc.value)
    sdk.assert_not_called()
    _provider(api_key=None, base_url="https://example.com/v1")
    sdk.assert_called_once_with(api_key=_SECRET, base_url="https://example.com/v1")


@pytest.mark.asyncio
async def test_request_options_apply_to_initial_and_followup_turns(sdk, agent):
    agent._model_name = "openai/gpt-5.4"
    agent._desktop_geometry = SimpleNamespace(desktop_width=1024, desktop_height=768)
    agent.model_connection = SimpleNamespace(api_key=_SECRET, execution_base_url=None)
    agent.skip_model_parsing = True
    agent.options.llm_kwargs = {"timeout": 15.0, "max_tokens": 1200}
    agent.options.llm_call_kwargs = {"timeout": 25.0}
    provider = openai.OpenAIComputerUseProvider.from_agent(agent)
    create = sdk.return_value.responses.create
    create.side_effect = [_response(_call()), _response(id="resp-2")]

    await provider.run_episodes(agent, "task", "initial.webp")

    assert create.await_count == 2
    for call in create.await_args_list:
        assert call.kwargs["timeout"] == 25.0
        assert call.kwargs["max_output_tokens"] == 1200
        assert "max_tokens" not in call.kwargs
    assert create.await_args_list[1].kwargs["previous_response_id"] == "resp-1"
    assert create.await_args_list[1].kwargs["input"][0]["call_id"] == "call-1"
    agent._session.execute.assert_awaited_once()
    assert agent._early_termination_reason == "task_complete"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        None,
        _response(id=None),
        _response(id="resp\n1"),
        _response(output={}),
        _response(None),
        _response({"type": "typo"}),
        _response({"type": "message", "content": [42]}),
        _response(status="failed"),
        _response(_call(), _call(call_id="call-2")),
        _response(_call(call_id="")),
        _response(_call(actions="screenshot")),
        _response(_call(actions=[])),
        _response(_call(actions=[_CLICK, {"type": _SECRET}])),
        _response(_call(actions=[_CLICK, {"type": "click", "x": False, "y": 20}])),
        _response(_call(actions=[_CLICK, {"type": "move", "x": float("inf"), "y": 0}])),
        _response(_call(actions=[_CLICK, {"type": "keypress", "keys": "Enter"}])),
        _response(_call(actions=[_CLICK, {"type": "drag", "path": [{"x": 1}]}])),
        _response(_call(pending_safety_checks=[{}])),
        _response(_call(pending_safety_checks=[{"id": ""}])),
        _response(usage=_SECRET),
        _response(_call(), usage={"input_tokens": _SECRET}),
        _response(
            _call(),
            {"type": "message", "content": [{"type": "output_text", "text": 123}]},
        ),
    ],
)
async def test_malformed_turn_fails_before_actions(sdk, agent, response):
    provider = _provider()
    sdk.return_value.responses.create.return_value = response
    with pytest.raises(ValueError) as exc:
        await provider.run_episodes(agent, "task", "initial.webp")
    assert _SECRET not in str(exc.value)
    agent._session.execute.assert_not_awaited()
    agent._capture_screenshot.assert_not_awaited()
    agent._write_final_answer.assert_not_awaited()
    sdk.return_value.responses.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_optional_safety_check_fields(sdk, agent):
    pending = [{"id": "safety-1"}]
    create = sdk.return_value.responses.create
    create.side_effect = [_response(_call(pending_safety_checks=pending)), _response()]
    await _provider().run_episodes(agent, "task", "initial.webp")
    assert create.await_args.kwargs["input"][0]["acknowledged_safety_checks"] == pending


@pytest.mark.asyncio
async def test_terminal_message_accepts_text_and_refusal(sdk, agent):
    provider = _provider()
    sdk.return_value.responses.create.return_value = _response(
        {"type": "reasoning"},
        {
            "type": "message",
            "content": [
                {"type": "output_text", "text": "Result"},
                {"type": "refusal", "refusal": "Refusal"},
            ],
        },
    )
    await provider.run_episodes(agent, "task", "initial.webp")
    agent._write_final_answer.assert_awaited_once_with("Result\nRefusal")
    agent._session.execute.assert_not_awaited()


def test_invalid_native_model_route_does_not_echo_prefix(sdk, monkeypatch):
    monkeypatch.setattr(
        "harbor.agents.computer_1.providers.base.parse_model_name",
        lambda model_name: (_SECRET, "model"),
    )
    with pytest.raises(ValueError) as exc:
        _provider(model_name=f"{_SECRET}/model")
    assert _SECRET not in str(exc.value)
    assert exc.value.__suppress_context__
    sdk.assert_not_called()


def test_sdk_initialization_error_is_sanitized(sdk):
    sdk.side_effect = RuntimeError(f"Authorization: Bearer {_SECRET}")
    with pytest.raises(RuntimeError) as exc:
        _provider()
    assert _SECRET not in str(exc.value)
    assert exc.value.__suppress_context__


@pytest.mark.asyncio
async def test_sdk_request_error_is_sanitized(sdk, agent):
    provider = _provider()
    sdk.return_value.responses.create.side_effect = RuntimeError(
        f"Authorization: Bearer {_SECRET}"
    )
    with pytest.raises(RuntimeError) as exc:
        await provider.run_episodes(agent, "task", "initial.webp")
    assert _SECRET not in str(exc.value)
    assert exc.value.__suppress_context__


@pytest.mark.asyncio
async def test_action_error_log_does_not_expose_secret(sdk, agent):
    provider = _provider()
    sdk.return_value.responses.create.side_effect = [_response(_call()), _response()]
    agent._session.execute.side_effect = RuntimeError(f"Bearer {_SECRET}")

    await provider.run_episodes(agent, "task", "initial.webp")

    agent.logger.warning.assert_called_once()
    assert _SECRET not in repr(agent.logger.warning.call_args)
    assert agent._early_termination_reason == "task_complete"
