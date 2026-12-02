from collections import UserDict
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from harbor.models.bridge import BridgeConfig, BridgeKind
from harbor.models.job.plugin import BaseJobPlugin


class ExamplePlugin(BaseJobPlugin):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.received_kwargs = kwargs

    async def on_job_start(self, job: Any) -> None:
        pass

    async def on_job_end(self, job_result: Any) -> None:
        pass


@pytest.mark.parametrize(
    "key", ["", " ", "two words", "hyphen-key", "1key", "line\nbreak", "class"]
)
def test_bridge_rejects_malformed_kwarg_identifiers(key: str) -> None:
    with pytest.raises(ValidationError, match="valid Python identifiers"):
        BridgeConfig(kind=BridgeKind.ACP, kwargs={key: object()})


def test_bridge_validates_kwargs_after_mapping_coercion() -> None:
    kwargs = UserDict({"not-an-identifier": object()})

    with pytest.raises(ValidationError, match="valid Python identifiers"):
        BridgeConfig.model_validate({"kind": "acp", "kwargs": kwargs})


@pytest.mark.parametrize(
    "path", ["", " ", "\t", "prompt\n.txt", "prompt\x00.txt", "prompt\u0085.txt"]
)
def test_bridge_rejects_blank_or_control_paths(path: str) -> None:
    with pytest.raises(ValidationError, match="non-blank and control-free"):
        BridgeConfig(kind=BridgeKind.ACP, prompt_path=path)


def test_bridge_rejects_unexpected_top_level_config() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        BridgeConfig.model_validate({"kind": "acp", "unknown": True})


def test_bridge_path_error_does_not_echo_input() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BridgeConfig(kind=BridgeKind.ACP, prompt_path="secret\nprompt.txt")

    assert "secret" not in str(exc_info.value)


@pytest.mark.parametrize("path", [Path(""), Path("/")])
def test_bridge_rejects_paths_that_cannot_name_a_file(path: Path) -> None:
    with pytest.raises(ValidationError, match="must name a file"):
        BridgeConfig(kind=BridgeKind.ACP, prompt_path=path)


@pytest.mark.parametrize(
    "path",
    [
        Path("prompt.txt"),
        Path("directory/prompt file.txt"),
        Path("/tmp/bridge-prompt.txt"),
        " prompt.txt ",
        "prómpt.txt",
    ],
)
def test_bridge_preserves_valid_paths(path: str | Path) -> None:
    config = BridgeConfig(kind=BridgeKind.ACP, prompt_path=path)

    assert config.prompt_path == Path(path)


def test_bridge_preserves_arbitrary_kwarg_values() -> None:
    payload = object()
    config = BridgeConfig(
        kind=BridgeKind.ACP,
        kwargs={"payload": payload, "nested": {"not-an-identifier": payload}},
    )

    assert config.kwargs["payload"] is payload
    assert config.kwargs["nested"]["not-an-identifier"] is payload


@pytest.mark.parametrize(
    "key", ["", " ", "two words", "hyphen-key", "1key", "line\nbreak", "class"]
)
def test_base_job_plugin_rejects_malformed_kwarg_identifiers(key: str) -> None:
    with pytest.raises(
        ValueError, match="^kwargs keys must be valid Python identifiers$"
    ):
        ExamplePlugin(**{key: object()})


def test_base_job_plugin_preserves_arbitrary_kwarg_values() -> None:
    payload = object()
    plugin = ExamplePlugin(payload=payload, nested={"not-an-identifier": payload})

    assert plugin.received_kwargs["payload"] is payload
    assert plugin.received_kwargs["nested"]["not-an-identifier"] is payload
