"""Serve discovery uses the same typed kwargs schemas as local providers."""

import importlib
from traceback import format_exception
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import Field

from harbor.agents.factory import AgentFactory
from harbor.agents.installed.codex import Codex
from harbor.agents.nop import NopAgent
from harbor.environments.docker.docker import DockerEnvironment
from harbor.environments.factory import EnvironmentFactory
from harbor.environments.options import EnvironmentOptions
from harbor.server.app import create_app
from harbor.server.models import APIError
from harbor.server.options import options_schema
from tests.unit.test_server import API_HEADERS

pytestmark = pytest.mark.unit


@pytest.fixture
def client(tmp_path):
    # Discovery does not need a running scheduler or MCP server.
    with TestClient(
        create_app(data_dir=tmp_path, api_key="test-key"), raise_server_exceptions=False
    ) as client:
        client.headers.update(API_HEADERS)
        yield client


@pytest.mark.parametrize(
    ("path", "factory"), [("agents", AgentFactory), ("sandboxes", EnvironmentFactory)]
)
def test_list_names_without_loading_providers(client, monkeypatch, path, factory):
    names = factory.registered_names()
    loader = Mock(side_effect=AssertionError("Discovery must not import providers"))
    monkeypatch.setattr(
        factory,
        "get_agent_class" if path == "agents" else "get_environment_class",
        loader,
    )
    response = client.get(f"/{path}")
    assert response.status_code == 200
    assert response.json() == {path: names}
    loader.assert_not_called()


@pytest.mark.parametrize(
    ("path", "provider"),
    [("agents/codex", Codex), ("sandboxes/docker", DockerEnvironment)],
)
def test_schema_matches_provider_without_construction_or_preflight(
    client, monkeypatch, path, provider
):
    expected = provider.options_schema()
    forbidden = Mock(
        side_effect=AssertionError("Schema discovery must be side-effect free")
    )
    monkeypatch.setattr(provider, "__init__", forbidden)
    monkeypatch.setattr(provider, "preflight", forbidden)
    response = client.get(f"/{path}/options")
    assert response.status_code == 200
    assert response.json() == expected
    forbidden.assert_not_called()


def test_nested_schema_constraints_and_defaults_are_preserved(client, monkeypatch):
    class Nested(EnvironmentOptions):
        count: int = Field(default=2, gt=0)

    class Options(EnvironmentOptions):
        nested: Nested = Field(default_factory=Nested)

    monkeypatch.setattr(DockerEnvironment, "options_model", Options)
    schema = client.get("/sandboxes/docker/options").json()
    assert schema == Options.model_json_schema()
    assert schema["$defs"]["Nested"]["properties"]["count"]["exclusiveMinimum"] == 0


@pytest.mark.parametrize("path", ["agents", "sandboxes"])
@pytest.mark.parametrize("name", ["unknown", "os:system", "acp:custom"])
def test_unknown_names_do_not_load_classes(client, monkeypatch, path, name):
    loader = Mock(side_effect=AssertionError("Unknown names must not be imported"))
    factory, method = (
        (AgentFactory, "get_agent_class")
        if path == "agents"
        else (EnvironmentFactory, "get_environment_class")
    )
    monkeypatch.setattr(factory, method, loader)
    response = client.get(f"/{path}/{name}/options")
    assert response.status_code == 404
    assert response.json()["_tag"] == "NotFound"
    loader.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "factory", "load_method"),
    [
        ("agent", AgentFactory, "get_agent_class"),
        ("sandbox", EnvironmentFactory, "get_environment_class"),
    ],
)
@pytest.mark.parametrize(
    "name",
    ["", " ", "\u2003", "name\x00", "name\r\n", "name\x7f", "name\x85"],
)
def test_invalid_names_are_rejected_before_lookup(
    monkeypatch, kind, factory, load_method, name
):
    forbidden = Mock(side_effect=AssertionError("Invalid names must not be looked up"))
    monkeypatch.setattr(factory, "registered_names", forbidden)
    monkeypatch.setattr(factory, load_method, forbidden)
    with pytest.raises(APIError) as caught:
        options_schema(kind, name)
    assert caught.value.status_code == 404
    assert caught.value.code == "NotFound"
    assert caught.value.message == "Unknown option name."
    forbidden.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "name", "module"),
    [
        ("agent", "codex", "harbor.agents.installed.codex"),
        ("sandbox", "docker", "harbor.environments.docker.docker"),
    ],
)
@pytest.mark.parametrize("error_type", [ImportError, ModuleNotFoundError, ValueError])
def test_provider_import_failures(client, monkeypatch, kind, name, module, error_type):
    import_module = importlib.import_module

    def fail_provider_import(name, package=None):
        if name == module:
            raise error_type("private details")
        return import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", fail_provider_import)
    if issubclass(error_type, ImportError):
        status, code = 503, "ServiceUnavailable"
        message = (
            f"The {kind} '{name}' requires dependencies unavailable on this server."
        )
    else:
        status, code = 500, "InternalServerError"
        message = "An unexpected error occurred"
    with pytest.raises(APIError) as caught:
        options_schema(kind, name)
    assert caught.value.status_code == status
    assert caught.value.code == code
    assert caught.value.message == message
    assert "private details" not in "".join(format_exception(caught.value))

    path = "agents" if kind == "agent" else "sandboxes"
    response = client.get(f"/{path}/{name}/options")
    assert response.status_code == status
    assert response.json()["_tag"] == code
    assert response.json()["detail"] == message
    assert "private details" not in response.text


@pytest.mark.parametrize(
    ("target", "method", "error"),
    [
        (EnvironmentFactory, "registered_names", RuntimeError("private details")),
        (EnvironmentFactory, "get_environment_class", TypeError("private details")),
        (DockerEnvironment, "options_schema", ImportError("private details")),
        (
            DockerEnvironment,
            "options_schema",
            APIError("BadRequest", "private details"),
        ),
    ],
)
def test_unexpected_discovery_failures_are_sanitized(
    monkeypatch, target, method, error
):
    failure = Mock(side_effect=error)
    monkeypatch.setattr(target, method, failure)
    with pytest.raises(APIError) as caught:
        options_schema("sandbox", "docker")
    assert caught.value.status_code == 500
    assert caught.value.code == "InternalServerError"
    assert caught.value.message == "An unexpected error occurred"
    assert caught.value.details == {}
    assert "private details" not in "".join(format_exception(caught.value))
    failure.assert_called_once()


@pytest.mark.parametrize(
    ("path", "provider"),
    [("agents/nop", NopAgent), ("sandboxes/docker", DockerEnvironment)],
)
def test_undeclared_schema_is_explicit(client, monkeypatch, path, provider):
    monkeypatch.setattr(provider, "options_model", None)
    response = client.get(f"/{path}/options")
    assert response.status_code == 404
    assert response.json()["_tag"] == "NotFound"


@pytest.mark.parametrize(
    "path",
    ["/agents", "/agents/codex/options", "/sandboxes", "/sandboxes/docker/options"],
)
def test_discovery_auth_and_version(client, path):
    assert (
        client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    )
    response = client.get(path, headers={"Harbor-API-Version": "unsupported"})
    assert response.status_code == 400
    assert response.json()["_tag"] == "BadRequest"
