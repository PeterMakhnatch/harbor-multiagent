from __future__ import annotations

import asyncio
import os
import traceback
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from harbor.environments.vercel import scope


_ASYNC_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def isolated_scope(monkeypatch):
    for key in (
        "VERCEL_TOKEN",
        "VERCEL_OIDC_TOKEN",
        "VERCEL_ORG_ID",
        "VERCEL_TEAM_ID",
        "VERCEL_PROJECT_ID",
    ):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(scope, "_lock", asyncio.Lock())
    monkeypatch.setattr(scope, "_harbor_resolved_scope", None)
    monkeypatch.setattr(scope, "_warned_ignored_project_name", False)
    monkeypatch.setattr(
        scope.httpx,
        "AsyncClient",
        Mock(side_effect=AssertionError("Unexpected REST call")),
    )


@pytest.fixture
def projects(monkeypatch):
    sdk = SimpleNamespace(
        get_projects=Mock(return_value={"projects": []}),
        create_project=Mock(return_value={"id": "prj_created"}),
    )
    monkeypatch.setattr(scope, "_vercel_projects", sdk)
    return sdk


def _rest(monkeypatch, handler):
    client = _ASYNC_CLIENT
    monkeypatch.setattr(
        scope.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.parametrize(
    "name", ["", ".", "..", "UPPERCASE", "with spaces", "a---b", "a" * 101]
)
def test_invalid_name_rejected_even_with_ambient_scope(monkeypatch, projects, name):
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_ambient")
    monkeypatch.setenv("VERCEL_PROJECT_ID", "prj_ambient")
    with pytest.raises(scope.VercelScopeError, match="Invalid Vercel project name"):
        asyncio.run(scope.ensure_scope(name))
    projects.get_projects.assert_not_called()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("VERCEL_ORG_ID", "org invalid"),
        ("VERCEL_TEAM_ID", "team invalid"),
        ("VERCEL_PROJECT_ID", "a" * 129),
        ("VERCEL_TOKEN", "token invalid"),
        ("VERCEL_OIDC_TOKEN", "a" * 8195),
    ],
)
def test_invalid_env_rejected_without_calls(monkeypatch, projects, key, value):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
    monkeypatch.setenv(key, value)
    with pytest.raises(scope.VercelScopeError, match=key) as error:
        asyncio.run(scope.ensure_scope())
    assert value not in str(error.value)
    projects.get_projects.assert_not_called()
    projects.create_project.assert_not_called()


def test_org_ambient_scope_normalizes_team_without_lookup(
    monkeypatch, projects, caplog
):
    monkeypatch.setenv("VERCEL_ORG_ID", "team_org")
    monkeypatch.setenv("VERCEL_PROJECT_ID", "prj_ambient")
    asyncio.run(scope.ensure_scope("custom-name"))
    asyncio.run(scope.ensure_scope("other-name"))
    assert os.environ["VERCEL_TEAM_ID"] == "team_org"
    assert caplog.text.count("IGNORED") == 1
    assert "prj_ambient" not in caplog.text
    assert "custom-name" not in caplog.text
    projects.get_projects.assert_not_called()


def test_org_team_conflict_rejected(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_ORG_ID", "team_org")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_other")
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    with pytest.raises(scope.VercelScopeError, match="disagree"):
        asyncio.run(scope.ensure_scope())
    projects.get_projects.assert_not_called()


def test_token_org_alias_and_cached_scope(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_ORG_ID", "team_org")
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    asyncio.run(scope.ensure_scope("test-project"))
    projects.get_projects.assert_called_once_with(
        token="token",
        team_id="team_org",
        query={"search": "test-project", "limit": 100},
    )
    projects.create_project.assert_called_once_with(
        body={"name": "test-project"}, token="token", team_id="team_org"
    )
    assert os.environ["VERCEL_TEAM_ID"] == "team_org"
    assert os.environ["VERCEL_PROJECT_ID"] == "prj_created"
    monkeypatch.delenv("VERCEL_TEAM_ID")
    monkeypatch.delenv("VERCEL_PROJECT_ID")
    asyncio.run(scope.ensure_scope("test-project"))
    assert os.environ["VERCEL_TEAM_ID"] == "team_org"
    assert os.environ["VERCEL_PROJECT_ID"] == "prj_created"
    with pytest.raises(scope.VercelScopeError, match="different Vercel project_name"):
        asyncio.run(scope.ensure_scope("other-name"))
    assert projects.get_projects.call_count == 1


def test_cached_scope_rejects_contradictory_org(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_original")
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    asyncio.run(scope.ensure_scope())
    monkeypatch.delenv("VERCEL_TEAM_ID")
    monkeypatch.setenv("VERCEL_ORG_ID", "team_other")
    with pytest.raises(scope.VercelScopeError, match="disagrees with cached"):
        asyncio.run(scope.ensure_scope())
    assert "VERCEL_TEAM_ID" not in os.environ
    assert projects.get_projects.call_count == 1


def test_concurrent_different_names_do_not_share_cached_scope(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
    monkeypatch.setenv("VERCEL_TOKEN", "token")

    async def resolve():
        return await asyncio.gather(
            scope.ensure_scope("first-project"),
            scope.ensure_scope("second-project"),
            return_exceptions=True,
        )

    first, second = asyncio.run(resolve())
    assert first is None
    assert isinstance(second, scope.VercelScopeError)
    assert "different Vercel project_name" in str(second)
    assert projects.get_projects.call_count == 1


def test_oidc_scope_remains_delegated(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_OIDC_TOKEN", "opaque-sdk-token")
    asyncio.run(scope.ensure_scope())
    assert "VERCEL_PROJECT_ID" not in os.environ
    assert "VERCEL_TEAM_ID" not in os.environ
    projects.get_projects.assert_not_called()


def test_single_team_and_exact_project_lookup(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    _rest(
        monkeypatch, lambda _: httpx.Response(200, json={"teams": [{"id": "team_one"}]})
    )
    projects.get_projects.return_value = {
        "projects": [
            {"name": "harbor-sandbox-other", "id": "prj_other"},
            {"name": scope.DEFAULT_PROJECT_NAME, "id": "prj_existing"},
        ]
    }
    asyncio.run(scope.ensure_scope())
    assert os.environ["VERCEL_TEAM_ID"] == "team_one"
    assert os.environ["VERCEL_PROJECT_ID"] == "prj_existing"
    projects.create_project.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"teams": [{"id": 1}]},
        {"teams": [{"id": "with spaces"}]},
        {"teams": [{"id": "team_one"}] * 101},
        {"teams": [{"id": "team_one"}], "pagination": {"next": 100}},
        {"teams": [{"id": "team_one", "slug": "private-slug"}, {"id": "team_two"}]},
    ],
)
def test_invalid_or_ambiguous_team_response(monkeypatch, projects, payload):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    _rest(monkeypatch, lambda _: httpx.Response(200, json=payload))
    with pytest.raises(scope.VercelScopeError) as error:
        asyncio.run(scope.ensure_scope())
    assert "private-slug" not in str(error.value)
    assert "team_one" not in str(error.value)
    assert "VERCEL_TEAM_ID" not in os.environ
    projects.get_projects.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"projects": None},
        {"projects": [{"name": scope.DEFAULT_PROJECT_NAME}]},
        {"projects": [{"name": scope.DEFAULT_PROJECT_NAME, "id": False}]},
        {"projects": [{"name": "unrelated", "id": "prj_example"}] * 101},
        {"projects": [], "pagination": {"next": 100}},
        {"projects": [{"name": scope.DEFAULT_PROJECT_NAME, "id": "prj_one"}] * 2},
    ],
)
def test_invalid_project_lookup_does_not_create(monkeypatch, projects, payload):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
    projects.get_projects.return_value = payload
    with pytest.raises(scope.VercelScopeError):
        asyncio.run(scope.ensure_scope())
    projects.create_project.assert_not_called()
    assert "VERCEL_PROJECT_ID" not in os.environ


@pytest.mark.parametrize("payload", [{"id": 123}, {"id": "prj_ok", "name": "other"}])
def test_invalid_creation_response_not_cached(monkeypatch, projects, payload):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
    projects.create_project.return_value = payload
    with pytest.raises(scope.VercelScopeError):
        asyncio.run(scope.ensure_scope())
    assert scope._harbor_resolved_scope is None
    assert "VERCEL_PROJECT_ID" not in os.environ


def test_creation_race_rechecks_lookup(monkeypatch, projects):
    monkeypatch.setenv("VERCEL_TOKEN", "token")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
    projects.get_projects.side_effect = [
        {"projects": []},
        {"projects": [{"name": scope.DEFAULT_PROJECT_NAME, "id": "prj_race"}]},
    ]
    projects.create_project.side_effect = RuntimeError("sample-race-detail")
    asyncio.run(scope.ensure_scope())
    assert os.environ["VERCEL_PROJECT_ID"] == "prj_race"
    assert projects.get_projects.call_count == 2


@pytest.mark.parametrize("boundary", ["rest", "lookup", "creation"])
def test_remote_errors_do_not_expose_sensitive_details(
    monkeypatch, projects, caplog, boundary
):
    secret = "synthetic-auth-detail"
    monkeypatch.setenv("VERCEL_TOKEN", secret)
    if boundary == "rest":

        def handler(request):
            raise httpx.RequestError(secret, request=request)

        _rest(monkeypatch, handler)
    else:
        monkeypatch.setenv("VERCEL_TEAM_ID", "team_example")
        if boundary == "lookup":
            projects.get_projects.side_effect = RuntimeError(secret)
        else:
            projects.create_project.side_effect = RuntimeError(secret)
    with pytest.raises(scope.VercelScopeError) as error:
        asyncio.run(scope.ensure_scope())
    rendered = "".join(traceback.format_exception(error.value))
    assert secret not in rendered
    assert secret not in caplog.text
    assert scope._harbor_resolved_scope is None
