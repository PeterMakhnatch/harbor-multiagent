import json
import os
import shlex
from unittest.mock import AsyncMock, patch

import pytest

from harbor.agents.installed.aider import Aider
from harbor.models.agent.context import AgentContext


async def _launch(agent: Aider, instruction: str = "Solve the task") -> dict:
    agent.exec_as_agent = AsyncMock()
    await agent.run(instruction, AsyncMock(), AgentContext())
    return agent.exec_as_agent.call_args.kwargs


@pytest.mark.parametrize(
    "model_name",
    [
        "",
        " ",
        "openai/gpt 4",
        "openai/gpt\n4",
        "openai/gpt\0",
        "\x1bmodel",
        "openai//model",
        "/model",
        "openai/",
        "openai/./model",
        "openai/../model",
        "-openai/model",
        "openai/-model",
    ],
)
def test_model_names_reject_malformed_identifiers(tmp_path, model_name):
    agent = Aider(logs_dir=tmp_path, model_name=model_name, skip_model_parsing=True)
    with pytest.raises(ValueError, match="model name"):
        _ = agent.model_connection


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///tmp/model",
        "https:///missing-host",
        "https://user:secret@example.com/v1",
        "https://example.com:bad/v1",
        "https://example.com:0/v1",
        "https://example.com/v1#fragment",
        "https://example.com/v1\n",
        "https://example.com/\0",
        "https://example.com\\@other.example/v1",
        "https://user:secret@[::1/v1",
        "https://user:secret@example\uff1acom/v1",
        "https://exa mple.com/v1",
    ],
)
def test_resolved_endpoints_reject_unsafe_urls_without_echoing_secrets(
    tmp_path, endpoint
):
    agent = Aider(logs_dir=tmp_path, model_name="openai/test", base_url=endpoint)
    with pytest.raises(ValueError) as error:
        _ = agent.model_connection
    assert endpoint not in str(error.value)
    assert "secret" not in str(error.value)


def test_winning_environment_endpoint_is_validated_without_leaks(tmp_path):
    endpoint = "https://user:environment-secret@example.com/v1"
    agent = Aider(
        logs_dir=tmp_path,
        model_name="openai/test",
        extra_env={"OPENAI_BASE_URL": endpoint},
    )
    with pytest.raises(ValueError) as error:
        _ = agent.model_connection
    assert endpoint not in str(error.value)
    assert "environment-secret" not in str(error.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://gateway.example:8443/v1?api-version=2026-01-01",
        "http://localhost:8080/v1",
        "http://[::1]:8080/v1",
    ],
)
async def test_valid_custom_endpoints_reach_private_model_settings(tmp_path, endpoint):
    with patch.dict(os.environ, {}, clear=True):
        agent = Aider(
            logs_dir=tmp_path,
            model_name="private/team/model:tag",
            skip_model_parsing=True,
            base_url=endpoint,
        )
        launch = await _launch(agent)
    settings = json.loads(launch["env"]["AIDER_API_KEY_SETTINGS"])
    assert settings[0]["extra_params"] == {"api_base": endpoint}
    assert endpoint not in launch["command"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"thinking_tokens": True},
        {"thinking_tokens": -1},
        {"thinking_tokens": 1.5},
        {"map_tokens": False},
        {"map_tokens": -1},
        {"map_tokens": 1.5},
        {"reasoning_effort": ""},
        {"reasoning_effort": "high\n"},
        {"test_cmd": ""},
        {"test_cmd": "pytest\n"},
    ],
)
def test_options_reject_boolean_budgets_and_invalid_values(tmp_path, kwargs):
    with pytest.raises(ValueError):
        Aider(logs_dir=tmp_path, **kwargs)


def test_options_preserve_numeric_strings_zero_and_boolean_forms(tmp_path):
    agent = Aider(
        logs_dir=tmp_path,
        version=1,
        thinking_tokens="128",
        map_tokens="0",
        cache_prompts="true",
        auto_lint="false",
        auto_test=1,
        stream=0,
    )
    assert agent.options.version == "1"
    assert agent.options.thinking_tokens == 128
    assert agent.options.map_tokens == 0
    flags = agent.build_cli_flags()
    assert "--thinking-tokens 128" in flags
    assert "--map-tokens 0" in flags
    assert "--cache-prompts" in flags
    assert "--auto-test" in flags
    assert "--auto-lint" not in flags
    assert "--stream" not in flags


@pytest.mark.parametrize("model_name", ["gpt-4o-mini", "private/team/model:tag"])
async def test_native_and_opaque_model_names_remain_unchanged(tmp_path, model_name):
    with patch.dict(os.environ, {}, clear=True):
        agent = Aider(
            logs_dir=tmp_path,
            model_name=model_name,
            skip_model_parsing=model_name.startswith("private/"),
        )
        launch = await _launch(agent)
    assert f"--model={model_name}" in shlex.split(launch["command"])


async def test_multiline_prompt_options_and_credentials_keep_shell_boundaries(tmp_path):
    instruction = "First line\r\n\tSecond 'quoted' line $(touch /tmp/not-run)"
    test_cmd = "pytest -k 'two words'; printf \"$HOME\""
    secret = "selected-secret\nsecond-line"
    with patch.dict(os.environ, {}, clear=True):
        agent = Aider(
            logs_dir=tmp_path,
            model_name="private/team/model:tag",
            skip_model_parsing=True,
            base_url="https://gateway.example/v1",
            model_api_key_name="MY_KEY",
            extra_env={"MY_KEY": secret},
            reasoning_effort="high",
            thinking_tokens=128,
            map_tokens=256,
            cache_prompts=True,
            auto_lint=False,
            auto_test=True,
            test_cmd=test_cmd,
            stream=False,
        )
        launch = await _launch(agent, instruction)
    tokens = shlex.split(launch["command"])
    assert f"--message={instruction}" in tokens
    assert tokens[tokens.index("--test-cmd") + 1] == test_cmd
    assert tokens[tokens.index("--thinking-tokens") + 1] == "128"
    assert tokens[tokens.index("--map-tokens") + 1] == "256"
    assert secret not in launch["command"]
    settings = json.loads(launch["env"]["AIDER_API_KEY_SETTINGS"])
    assert settings[0]["extra_params"]["api_key"] == secret


@pytest.mark.parametrize("instruction", ["bad\0prompt", "bad\x1bprompt", "bad\x7f"])
async def test_prompt_rejects_non_text_controls_before_launch(tmp_path, instruction):
    agent = Aider(logs_dir=tmp_path, model_name="gpt-4o-mini")
    agent.exec_as_agent = AsyncMock()
    with pytest.raises(ValueError, match="control"):
        await agent.run(instruction, AsyncMock(), AgentContext())
    agent.exec_as_agent.assert_not_called()


@pytest.mark.parametrize(
    "extra_env",
    [
        {"": "value"},
        {"BAD=NAME": "value"},
        {"BAD\nNAME": "value"},
        {"1BAD": "value"},
        {"BAD-NAME": "value"},
        {"BAD NAME": "value"},
        {"BÄD": "value"},
    ],
)
async def test_environment_names_are_validated_before_launch(tmp_path, extra_env):
    agent = Aider(logs_dir=tmp_path, model_name="gpt-4o-mini", extra_env=extra_env)
    agent.exec_as_agent = AsyncMock()
    with pytest.raises(ValueError, match="environment name"):
        await agent.run("task", AsyncMock(), AgentContext())
    agent.exec_as_agent.assert_not_called()


async def test_environment_nul_is_rejected_without_echoing_credential(tmp_path):
    secret = "sensitive-value\0with-nul"
    agent = Aider(
        logs_dir=tmp_path,
        model_name="private/team/model",
        skip_model_parsing=True,
        model_api_key_name="MY_KEY",
        extra_env={"MY_KEY": secret},
    )
    agent.exec_as_agent = AsyncMock()
    with pytest.raises(ValueError, match="NUL") as error:
        await agent.run("task", AsyncMock(), AgentContext())
    assert secret not in str(error.value)
    agent.exec_as_agent.assert_not_called()
