from types import MappingProxyType
from typing import Literal
from unittest.mock import Mock

import pytest
from pydantic import field_validator
from pydantic_core import PydanticCustomError

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.agents.nop import NopAgent
from harbor.agents.options import AgentOptions, InstalledAgentOptions


class LegacyInstalledAgent(BaseInstalledAgent):
    @staticmethod
    def name() -> str:
        return "legacy-input-test"

    async def install(self, environment):
        pass

    async def run(self, instruction, environment, context):
        pass


class SchemaInstalledAgent(LegacyInstalledAgent):
    options_model = InstalledAgentOptions


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("logs_dir", None, TypeError),
        ("logs_dir", 0, TypeError),
        ("logs_dir", "", ValueError),
        ("logs_dir", "/sentinel-secret\0/logs", ValueError),
        ("model_name", False, TypeError),
        ("model_name", ["sentinel-secret"], TypeError),
        ("model_name", " ", ValueError),
        ("model_name", "sentinel-secret\nmodel", ValueError),
        ("skip_model_parsing", "false", TypeError),
        ("load_trajectory", False, TypeError),
        ("load_trajectory", [], TypeError),
        ("load_trajectory", "sentinel-secret\0.json", ValueError),
        ("prompt_template_path", False, TypeError),
        ("prompt_template_path", "sentinel-secret\0.j2", ValueError),
        ("extra_env", [], TypeError),
        ("extra_env", {"KEY": 0}, TypeError),
        ("extra_env", {1: "sentinel-secret"}, TypeError),
        ("extra_env", {"sentinel-secret=": "value"}, ValueError),
        ("extra_env", {"KEY": "sentinel-secret\0"}, ValueError),
        ("model_api_format", "sentinel-secret", ValueError),
    ],
)
def test_base_rejects_malformed_inputs_without_echoing_values(
    tmp_path, field, value, error
):
    kwargs = {"logs_dir": tmp_path, field: value}
    with pytest.raises(error, match=field) as exc:
        NopAgent(**kwargs)
    assert "sentinel-secret" not in str(exc.value)


def test_valid_base_inputs_preserve_paths_model_and_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    logs = tmp_path / "not-created"
    env = {"KEY": "line one\nline two", "EMPTY": ""}
    agent = NopAgent(
        logs_dir=str(logs),
        model_name=" provider/team/model:tag ",
        skip_model_parsing=True,
        load_trajectory="~/not-created.jsonl",
        extra_env=MappingProxyType(env),
        arbitrary_subclass_option=object(),
    )
    env["KEY"] = "changed"
    assert agent.logs_dir == logs
    assert not logs.exists()
    assert agent.load_trajectory == tmp_path / "not-created.jsonl"
    assert not agent.load_trajectory.exists()
    assert agent.model_name == " provider/team/model:tag "
    assert agent.to_agent_info().model_info.name == agent.model_name
    assert agent.extra_env == {"KEY": "line one\nline two", "EMPTY": ""}
    assert agent.options is None


@pytest.mark.asyncio
async def test_nop_still_ignores_undeclared_options_and_does_not_use_environment(
    tmp_path,
):
    agent = NopAgent(logs_dir=tmp_path, arbitrary_option=object())
    environment = Mock()
    context = Mock()
    await agent.setup(environment)
    await agent.run("instruction", environment, context)
    assert environment.mock_calls == []
    assert context.mock_calls == []
    assert agent.options is None


async def test_invalid_nop_web_search_option_does_not_leak(tmp_path):
    agent = NopAgent(logs_dir=tmp_path, disable_web_search="sentinel-secret")
    with pytest.raises(ValueError, match="disable_web_search") as exc:
        await agent.set_web_tools_disabled(True, Mock())
    assert "sentinel-secret" not in str(exc.value)


@pytest.mark.parametrize("agent_type", [LegacyInstalledAgent, SchemaInstalledAgent])
@pytest.mark.parametrize("use_path", [True, False])
def test_installed_prompt_path_accepts_declared_path_types_without_io(
    tmp_path, agent_type, use_path
):
    path = tmp_path / "uncreated template.j2"
    agent = agent_type(
        logs_dir=tmp_path, prompt_template_path=path if use_path else str(path)
    )
    assert agent._prompt_template_path == path
    assert not path.exists()


@pytest.mark.parametrize("agent_type", [LegacyInstalledAgent, SchemaInstalledAgent])
@pytest.mark.parametrize(
    ("value", "error"),
    [(False, TypeError), (12, TypeError), ("sentinel-secret\0", ValueError)],
)
def test_installed_prompt_path_rejects_malformed_path(
    tmp_path, agent_type, value, error
):
    with pytest.raises(error, match="prompt_template_path") as exc:
        agent_type(logs_dir=tmp_path, prompt_template_path=value)
    assert "sentinel-secret" not in str(exc.value)


@pytest.mark.parametrize("kwargs", [[], False, {1: "value"}])
def test_preflight_rejects_non_mapping_or_non_string_options(kwargs):
    with pytest.raises(TypeError, match="kwargs"):
        NopAgent.preflight(kwargs)


def test_preflight_rejects_malformed_env_even_without_options_model():
    with pytest.raises(TypeError, match="env"):
        NopAgent.preflight(env={"KEY": 123})


class DiagnosticOptions(AgentOptions):
    choice: Literal["low", "high"] = "low"
    nested: dict[str, int] | None = None
    custom: str | None = None
    ordinary: str | None = None

    @field_validator("custom")
    @classmethod
    def reject_custom(cls, value):
        raise PydanticCustomError(
            "custom_error", "credential: {value}", {"value": value}
        )

    @field_validator("ordinary")
    @classmethod
    def reject_ordinary(cls, value):
        raise ValueError(f"credential: {value}")


class DiagnosticAgent(NopAgent):
    options_model = DiagnosticOptions


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("custom", "sentinel-secret"),
        ("ordinary", "sentinel-secret"),
        ("nested", {"sentinel-secret": []}),
        ("choice", "sentinel-secret"),
    ],
)
def test_option_errors_preserve_field_but_not_input_or_custom_message(field, value):
    with pytest.raises(ValueError, match=field) as exc:
        DiagnosticAgent.preflight({field: value})
    message = str(exc.value)
    assert "sentinel-secret" not in message
    assert exc.value.__suppress_context__
    if field == "choice":
        assert "Input should be" in message
        assert "'high'" in message


def test_unknown_option_does_not_echo_token():
    with pytest.raises(ValueError, match="Unknown option") as exc:
        DiagnosticAgent.preflight({"sk-sentinel-secret": "unused"})
    assert "sentinel-secret" not in str(exc.value)


def test_builtin_validator_keeps_reason_but_redacts_path(tmp_path):
    from harbor.agents.installed.cline.cline import ClineCli

    path = str(tmp_path / "sentinel-secret.tgz")
    with pytest.raises(ValueError, match="Cline plugin tarball not found") as exc:
        ClineCli.parse_options({"plugin_tarball_path": path})
    assert path not in str(exc.value)
    assert "sentinel-secret" not in str(exc.value)


def test_builtin_validator_redacts_key_in_nested_diagnostic():
    from harbor.agents.installed.strands import Strands

    with pytest.raises(ValueError, match="must contain only JSON values") as exc:
        Strands.parse_options({"factory_kwargs": {"sentinel-secret": object()}})
    assert "sentinel-secret" not in str(exc.value)
