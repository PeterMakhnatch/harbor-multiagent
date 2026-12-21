from pathlib import Path
from types import SimpleNamespace

import pytest

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.nop import NopAgent
from harbor.bridges import ACPBridge
from harbor.bridges import base as bridge_base
from harbor.bridges.base import (
    BaseBridge,
    bridge_class_for_kind,
    bridge_input_files,
    register_bridge,
)
from harbor.environments.base import BaseEnvironment
from harbor.models.bridge import BridgeConfig, BridgeKind

pytestmark = pytest.mark.unit


class _ConcreteBridge(BaseBridge):
    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    def prompt(self) -> str:
        return "Prompt"

    def env(self) -> dict[str, str]:
        return {}

    async def export_trajectory(
        self, environment: BaseEnvironment, output_path: Path
    ) -> None:
        pass

    async def teardown(self, environment: BaseEnvironment) -> None:
        pass


class _FileBridge(_ConcreteBridge):
    @classmethod
    def input_files(cls, config: BridgeConfig) -> dict[str, Path]:
        path = config.prompt_path
        return {"prompt": path} if path is not None else {}


class _SupportingAgent(NopAgent):
    capabilities = AgentCapabilities(bridges={BridgeKind.ACP})


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_base, "_BRIDGE_CLASSES", {})


@pytest.fixture
def config() -> BridgeConfig:
    return BridgeConfig(kind=BridgeKind.ACP)


@pytest.mark.parametrize("kind", ["acp", "synthetic-secret", []])
def test_invalid_kind_does_not_replace_registration(kind):
    register_bridge(BridgeKind.ACP, _ConcreteBridge)
    with pytest.raises(TypeError, match="BridgeKind") as exc:
        register_bridge(kind, _FileBridge)
    assert "synthetic-secret" not in str(exc.value)
    assert bridge_class_for_kind(BridgeKind.ACP) is _ConcreteBridge
    with pytest.raises(TypeError, match="BridgeKind") as exc:
        bridge_class_for_kind(kind)
    assert "synthetic-secret" not in str(exc.value)


@pytest.mark.parametrize("bridge_class", ["synthetic-secret", object, BaseBridge])
def test_invalid_bridge_class_does_not_replace_registration(bridge_class):
    register_bridge(BridgeKind.ACP, _ConcreteBridge)
    with pytest.raises(TypeError, match="concrete subclass") as exc:
        register_bridge(BridgeKind.ACP, bridge_class)
    assert "synthetic-secret" not in str(exc.value)
    assert bridge_class_for_kind(BridgeKind.ACP) is _ConcreteBridge


def test_unregistered_kind():
    with pytest.raises(ValueError, match="Unsupported bridge kind: acp"):
        bridge_class_for_kind(BridgeKind.ACP)


@pytest.mark.parametrize(
    "invalid_config,field",
    [
        (SimpleNamespace(kind=BridgeKind.ACP), "BridgeConfig"),
        ({"kind": "synthetic-secret"}, "BridgeConfig"),
        (BridgeConfig.model_construct(kind="acp"), "BridgeKind"),
        (BridgeConfig.model_construct(kind=["synthetic-secret"]), "BridgeKind"),
    ],
)
async def test_invalid_config_is_rejected_before_dispatch(
    tmp_path, invalid_config, field
):
    agent = _SupportingAgent(logs_dir=tmp_path)
    with pytest.raises(TypeError, match=field) as exc:
        bridge_input_files(invalid_config)
    assert "synthetic-secret" not in str(exc.value)
    with pytest.raises(TypeError, match=field) as exc:
        await BaseBridge.create(invalid_config, agent)
    assert "synthetic-secret" not in str(exc.value)


async def test_create_rejects_non_agent(config):
    agent = SimpleNamespace(
        capabilities=_SupportingAgent.capabilities, name="synthetic-secret"
    )
    with pytest.raises(TypeError, match="BaseAgent") as exc:
        await BaseBridge.create(config, agent)
    assert "synthetic-secret" not in str(exc.value)


async def test_create_rejects_unsupported_agent_without_echoing_name(
    config, tmp_path, monkeypatch
):
    register_bridge(BridgeKind.ACP, _ConcreteBridge)
    agent = NopAgent(logs_dir=tmp_path)
    monkeypatch.setattr(agent, "name", lambda: "synthetic-secret")
    with pytest.raises(ValueError, match="does not support") as exc:
        await BaseBridge.create(config, agent)
    assert "synthetic-secret" not in str(exc.value)


async def test_registration_and_replacement_use_config_and_agent(tmp_path):
    prompt_path = tmp_path / "prompt.md"
    config = BridgeConfig.model_validate({"kind": "acp", "prompt_path": prompt_path})
    agent = _SupportingAgent(logs_dir=tmp_path)

    register_bridge(BridgeKind.ACP, ACPBridge)
    assert bridge_input_files(config) == {}

    register_bridge(BridgeKind.ACP, _FileBridge)
    assert bridge_class_for_kind(BridgeKind.ACP) is _FileBridge
    assert bridge_input_files(config) == {"prompt": prompt_path}
    bridge = await BaseBridge.create(config, agent)
    assert type(bridge) is _FileBridge
    assert bridge._config is config
    assert bridge._agent is agent
