from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from pydantic import ValidationError

from harbor.hub import agent_catalog
from harbor.hub import copy as copy_module
from harbor.hub.agent_catalog import (
    HarborHubAgentCatalogError,
    fetch_harbor_hub_agent_catalog,
)
from harbor.hub.copy import CopyFailure, CopyJobResult

pytestmark = pytest.mark.unit

_COUNTERS = (
    "n_copied",
    "n_failed",
    "n_remaining",
    "n_objects",
    "n_trials",
    "n_trials_skipped",
)


def _round_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "job_id": "source-job",
        "job_name": "source-job",
        "n_trials": 1,
        "n_trials_skipped": 0,
        "n_objects": 3,
        "n_copied": 0,
        "n_failed": 0,
        "n_remaining": 0,
        "complete": False,
        "failures": [],
    }
    payload.update(overrides)
    return payload


def _async_client() -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


def _patch_rounds(
    monkeypatch: pytest.MonkeyPatch, payloads: list[dict[str, Any]]
) -> tuple[MagicMock, AsyncMock]:
    credential = MagicMock()
    post = AsyncMock(side_effect=payloads)
    monkeypatch.setattr(copy_module, "require_api_credential", credential)
    monkeypatch.setattr(copy_module, "_post_round", post)
    return credential, post


def _install_catalog_client(
    monkeypatch: pytest.MonkeyPatch, names: Any, options: Any = None
) -> MagicMock:
    client = _async_client()
    client.agents.list = AsyncMock(return_value=SimpleNamespace(agents=names))
    client.agents.get_options = AsyncMock(return_value=options)
    monkeypatch.setattr(
        agent_catalog, "create_client", MagicMock(return_value=client)
    )
    return client


@pytest.mark.asyncio
async def test_copy_job_closes_every_round_client(monkeypatch: pytest.MonkeyPatch):
    payloads = [
        _round_payload(n_copied=2, n_remaining=1, complete=False),
        _round_payload(n_copied=1, complete=True),
    ]
    clients = [_async_client(), _async_client()]
    for client, payload in zip(clients, payloads, strict=True):
        response = MagicMock()
        response.model_dump.return_value = payload
        client.transfers.copy = AsyncMock(return_value=response)
    create_client = MagicMock(side_effect=clients)
    credential = MagicMock()
    monkeypatch.setattr(copy_module, "create_client", create_client)
    monkeypatch.setattr(copy_module, "require_api_credential", credential)

    result = await copy_module.copy_job("source-job")

    assert result.complete is True
    assert result.n_copied == 3
    assert result.n_rounds == 2
    credential.assert_called_once_with()
    assert create_client.call_args_list == [
        call(require_auth=True),
        call(require_auth=True),
    ]
    for client in clients:
        client.__aenter__.assert_awaited_once_with()
        client.__aexit__.assert_awaited_once()
        client.transfers.copy.assert_awaited_once_with(
            kind="job", source_id="source-job", max_passes=1
        )


@pytest.mark.asyncio
async def test_post_round_closes_client_when_transfer_raises(
    monkeypatch: pytest.MonkeyPatch,
):
    client = _async_client()
    client.transfers.copy = AsyncMock(side_effect=RuntimeError("transfer failed"))
    create_client = MagicMock(return_value=client)
    monkeypatch.setattr(copy_module, "create_client", create_client)

    with pytest.raises(RuntimeError):
        await copy_module._post_round(
            "job-copy", {"job_id": "source-job"}, noun="Job"
        )

    create_client.assert_called_once_with(require_auth=True)
    client.__aenter__.assert_awaited_once_with()
    client.__aexit__.assert_awaited_once()


def test_copy_job_result_mutable_defaults_are_independent():
    first = CopyJobResult(job_id="first")
    second = CopyJobResult(job_id="second")

    first.failures.append(CopyFailure(from_path="from", to_path="to"))
    first.raw["n_copied"] = 1

    assert first.failures is not second.failures
    assert first.raw is not second.raw
    assert second.failures == []
    assert second.raw == {}


@pytest.mark.parametrize("counter", _COUNTERS)
@pytest.mark.parametrize("value", [-1, True, False, 1.0, 1.5, "1", None])
def test_copy_job_result_rejects_invalid_counters(counter: str, value: Any):
    payload = _round_payload(**{counter: value})

    with pytest.raises(ValidationError):
        CopyJobResult.model_validate(payload)


@pytest.mark.asyncio
async def test_copy_job_stops_on_current_round_without_progress(
    monkeypatch: pytest.MonkeyPatch,
):
    payloads = [
        _round_payload(n_copied=3, n_remaining=2, complete=False),
        _round_payload(n_copied=0, n_failed=2, n_remaining=2, complete=False),
    ]
    _, post = _patch_rounds(monkeypatch, payloads)
    seen: list[int] = []

    result = await copy_module.copy_job(
        "source-job", on_round=lambda round_result: seen.append(round_result.n_copied)
    )

    assert result.complete is False
    assert result.n_copied == 3
    assert result.n_failed == 2
    assert result.n_rounds == 2
    assert seen == [3, 3]
    assert post.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [-1, True, 1.0, 1.5, "1", None])
async def test_copy_job_rejects_invalid_raw_n_copied(
    monkeypatch: pytest.MonkeyPatch, value: Any
):
    _, post = _patch_rounds(monkeypatch, [_round_payload(n_copied=value)])
    on_round = MagicMock()

    with pytest.raises(ValidationError):
        await copy_module.copy_job("source-job", on_round=on_round)

    post.assert_awaited_once()
    on_round.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper_name", ["copy_job", "copy_trial"])
@pytest.mark.parametrize("invalid_id", ["", "bad\x00id", "bad\nid", "bad\u0085id"])
async def test_public_copy_wrappers_reject_invalid_ids_before_external_work(
    monkeypatch: pytest.MonkeyPatch, wrapper_name: str, invalid_id: str
):
    credential, post = _patch_rounds(monkeypatch, [])

    with pytest.raises(ValueError):
        await getattr(copy_module, wrapper_name)(invalid_id)

    credential.assert_not_called()
    post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("function_name", "body"),
    [
        ("job-copy", {"job_id": ""}),
        ("trial-copy", {"trial_id": "bad\x00id"}),
    ],
)
async def test_shared_copy_resource_rejects_invalid_ids_before_external_work(
    monkeypatch: pytest.MonkeyPatch, function_name: str, body: dict[str, str]
):
    credential, post = _patch_rounds(monkeypatch, [])

    with pytest.raises(ValueError):
        await copy_module._copy_resource(
            function_name,
            body,
            noun="Resource",
            name=None,
            overwrite=False,
            on_round=None,
        )

    credential.assert_not_called()
    post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [[""], [42], [None], [True], "codex"])
async def test_catalog_rejects_malformed_names(
    monkeypatch: pytest.MonkeyPatch, names: Any
):
    _install_catalog_client(monkeypatch, names)

    with pytest.raises(HarborHubAgentCatalogError):
        await fetch_harbor_hub_agent_catalog()


@pytest.mark.asyncio
async def test_catalog_deduplicates_names_and_fetches_each_selected_schema_once(
    monkeypatch: pytest.MonkeyPatch,
):
    client = _install_catalog_client(
        monkeypatch, ["oracle", "codex", "oracle", "gpt", "codex"]
    )
    schemas = {
        "oracle": {"type": "object", "title": "Oracle"},
        "codex": {"type": "object", "title": "Codex"},
    }

    async def get_options(name: str) -> dict[str, Any]:
        return schemas[name]

    client.agents.get_options = AsyncMock(side_effect=get_options)

    result = await fetch_harbor_hub_agent_catalog(["codex", "oracle", "codex"])

    assert list(result) == ["oracle", "codex", "gpt"]
    assert result == {
        "oracle": schemas["oracle"],
        "codex": schemas["codex"],
        "gpt": None,
    }
    assert client.agents.get_options.await_count == 2
    fetched_names = [
        await_call.kwargs["name"]
        for await_call in client.agents.get_options.await_args_list
    ]
    assert sorted(fetched_names) == ["codex", "oracle"]


@pytest.mark.asyncio
async def test_catalog_accepts_none_schema(monkeypatch: pytest.MonkeyPatch):
    client = _install_catalog_client(monkeypatch, ["codex"], options=None)

    result = await fetch_harbor_hub_agent_catalog(["codex"])

    assert result == {"codex": None}
    client.agents.get_options.assert_awaited_once_with(name="codex")


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", ["schema", ["schema"], 42, True])
async def test_catalog_rejects_non_dict_schemas(
    monkeypatch: pytest.MonkeyPatch, schema: Any
):
    _install_catalog_client(monkeypatch, ["codex"], options=schema)

    with pytest.raises(HarborHubAgentCatalogError):
        await fetch_harbor_hub_agent_catalog(["codex"])
