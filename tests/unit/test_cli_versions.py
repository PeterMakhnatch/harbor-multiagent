"""Version CLI behavior against the generated SDK's real HTTP boundary."""

import json
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from harbor.cli.versions import versions_app
from tests.unit.api_fixtures import (
    API_FIXTURE_ID,
    api_response,
    api_request,
    api_not_found,
)

runner = CliRunner()
pytestmark = pytest.mark.unit


def _package(kind="task"):
    return {
        "id": API_FIXTURE_ID,
        "org": "acme",
        "name": "demo",
        "type": kind,
        "visibility": "public",
    }


def _version(**overrides: Any):
    return {
        "id": "22222222-2222-4222-8222-222222222222",
        "revision": 12,
        "content_hash": "a" * 64,
        "published_at": "2026-07-20T12:00:00Z",
        "published_by": None,
        "yanked_at": None,
        "yanked_by": None,
        "yanked_reason": None,
        "tags": ["stable"],
        **overrides,
    }


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.setattr(
        "harbor.api.client.resolve_api_key", lambda: ("test-key", "env")
    )

    def install(
        kind="task",
        *,
        version=None,
        tag_revision=11,
        tag_name="stable",
        missing=False,
        empty=False,
        next_cursor="opaque-next",
        files=None,
        tasks=None,
    ):
        requests = []
        row = _version(**(version or {}))

        def handler(request):
            requests.append(request)
            operation, _parameters = api_request(request)
            if kind == "dataset":
                operation = {
                    "resolve_task_version": "get_dataset_version_page",
                    "list_task_tags": "list_dataset_tags",
                    "tag_task_version": "tag_dataset_version",
                }.get(operation, operation)
            if operation == "packages_versions_list":
                payload = {
                    "items": [] if empty else [row],
                    "next_cursor": next_cursor,
                    "prev_cursor": None,
                }
            elif operation == "packages_get":
                payload = None if missing else _package(kind)
            elif operation in {"resolve_task_version", "get_dataset_version_page"}:
                payload = None if missing else row
            elif operation == f"list_{kind}_tags":
                payload = {
                    "items": [{"tag": tag_name, "revision": tag_revision}],
                    "next_cursor": None,
                    "prev_cursor": None,
                }
            elif operation == f"tag_{kind}_version":
                payload = {"tag": tag_name, "revision": 12}
            elif operation == "resolve_dataset_version":
                payload = {
                    **row,
                    "type": kind,
                    "files": files
                    if files is not None
                    else [
                        {
                            "path": "task.toml",
                            "content_hash": "d" * 64,
                            "storage_path": "packages/task.toml",
                            "size_bytes": 1,
                        }
                    ],
                    "tasks": tasks
                    if tasks is not None
                    else [
                        {
                            "task_version_id": "visible-version-id",
                            "available": True,
                            "content_hash": "c" * 64,
                            "org_name": "acme",
                            "task_name": "visible-task",
                        },
                        {"task_version_id": "hidden-version-id", "available": False},
                    ],
                }
            else:
                pytest.fail(f"Unexpected SDK operation: {operation}")
            if payload is None:
                return api_not_found()
            return httpx.Response(200, json=api_response(operation, payload))

        monkeypatch.setattr(
            httpx, "HTTPTransport", lambda **_: httpx.MockTransport(handler)
        )
        return requests

    return install


@pytest.fixture
def client_lifetimes(monkeypatch):
    from harbor.api import client as api_client

    create_client = api_client.create_client
    lifetimes = []

    @asynccontextmanager
    async def tracked_create_client(*args, **kwargs):
        async with create_client(*args, **kwargs) as client:
            lifetime = {"entered": True, "exited": False}
            lifetimes.append(lifetime)
            try:
                yield client
            finally:
                lifetime["exited"] = True

    monkeypatch.setattr(api_client, "create_client", tracked_create_client)
    return lifetimes


def test_list_json_retains_metadata_digest_flags_and_opaque_cursor(wire):
    requests = wire("dataset")
    result = runner.invoke(
        versions_app,
        [
            "list",
            "acme/demo",
            "--include-yanked",
            "--limit",
            "7",
            "--page-token",
            " opaque/+=start ",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["type"] == "dataset"
    assert payload["versions"][0]["content_hash"] == "sha256:" + "a" * 64
    assert payload["versions"][0]["published_by"] is None
    assert payload["next_page_token"] == "opaque-next"
    assert [request.url.path.rsplit("/", 1)[-1] for request in requests] == [
        "demo",
        "versions",
    ]
    assert dict(requests[1].url.params) == {
        "include_yanked": "true",
        "page_size": "7",
        "cursor": " opaque/+=start ",
    }


def test_list_keeps_empty_first_page_and_cursor_without_fetching_next(wire):
    requests = wire(empty=True)
    result = runner.invoke(versions_app, ["list", "acme/demo", "--json"])
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["versions"] == []
    assert payload["next_page_token"] == "opaque-next"
    assert len(requests) == 2


@pytest.mark.parametrize("kind", ["task", "dataset"])
def test_show_uses_version_metadata_without_package_lookup_or_optional_reads(
    wire, kind
):
    requests = wire(kind)
    result = runner.invoke(versions_app, ["show", "acme/demo@12", "--json"])
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["type"] == kind
    assert payload["visibility"] == "public"
    assert "files" not in payload
    assert "tasks" not in payload
    assert len(requests) == 2
    assert all(request.method == "GET" for request in requests)
    assert requests[0].url.path.endswith("/versions/12")
    assert requests[1].url.path.endswith("/tags")


def test_show_json_retains_yank_metadata(wire):
    wire(
        version={
            "yanked_at": "2026-07-20T13:00:00Z",
            "yanked_reason": "broken verifier",
        }
    )
    result = runner.invoke(versions_app, ["show", "acme/demo@12", "--json"])
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["yanked_at"] == "2026-07-20T13:00:00Z"
    assert payload["yanked_reason"] == "broken verifier"


def test_show_json_retains_visible_and_unavailable_dataset_tasks(wire):
    wire("dataset")
    result = runner.invoke(versions_app, ["show", "acme/demo@12", "--tasks", "--json"])
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    assert payload["tasks"][0]["available"] is True
    assert payload["tasks"][0]["task_name"] == "visible-task"
    assert payload["tasks"][0]["organization_name"] == "acme"
    assert "task_version" not in payload["tasks"][0]
    assert payload["tasks"][1] == {
        "task_version_id": "hidden-version-id",
        "available": False,
    }


@pytest.mark.parametrize("kind", ["task", "dataset"])
@pytest.mark.parametrize("force", [False, True])
def test_existing_tag_moves_only_with_force(wire, kind, force):
    requests = wire(kind)
    args = ["tag", "acme/demo@12", "stable"] + (["--force"] if force else [])
    result = runner.invoke(versions_app, args)
    assert result.exit_code == (0 if force else 1), result.exception
    writes = [request for request in requests if request.method == "PUT"]
    assert len(writes) == int(force)
    assert sum(request.url.path.endswith("/tags") for request in requests) == 1
    assert not any(api_request(request)[0] == "packages_get" for request in requests)
    if force:
        assert writes[0].url.path.endswith("/packages/acme/demo/tags/stable")
        assert json.loads(writes[0].content) == {
            "revision": 12,
        }


def test_yanked_version_cannot_be_tagged_even_with_force(wire):
    requests = wire(version={"yanked_at": "2026-07-20T13:00:00Z"})
    result = runner.invoke(versions_app, ["tag", "acme/demo@12", "stable", "--force"])
    assert result.exit_code == 1
    assert not any(request.method == "PUT" for request in requests)


def test_task_listing_guard_rejects_task_package_before_related_lookups(wire):
    requests = wire()
    result = runner.invoke(versions_app, ["show", "acme/demo@12", "--tasks", "--json"])
    assert result.exit_code == 1
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/versions/12/manifest")


def test_missing_version_fails_without_fetching_related_metadata(wire):
    requests = wire(missing=True)
    result = runner.invoke(versions_app, ["show", "acme/demo@missing", "--json"])
    assert result.exit_code == 1
    assert [api_request(request)[0] for request in requests] == [
        "resolve_task_version",
    ]


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize(
    "args",
    [
        ["list", "acme/demo", "--json"],
        ["show", "acme/demo@12", "--json"],
        ["tag", "acme/demo@12", "stable", "--force"],
    ],
)
def test_all_commands_close_sdk_client_on_success_and_failure(
    wire, client_lifetimes, args, missing
):
    wire(missing=missing)
    result = runner.invoke(versions_app, args)
    assert result.exit_code == (1 if missing else 0), result.exception
    assert client_lifetimes == [{"entered": True, "exited": True}]


@pytest.mark.parametrize(
    "page_token", ["", " ", "\t", "\n", "opaque\nnext", "opaque\x00next", "\u0085"]
)
def test_list_rejects_blank_or_control_page_tokens_before_creating_client(
    wire, client_lifetimes, page_token
):
    requests = wire()
    result = runner.invoke(
        versions_app,
        ["list", "acme/demo", "--page-token", page_token, "--json"],
    )
    assert result.exit_code == 1
    assert "--page-token" in result.stdout
    assert requests == []
    assert client_lifetimes == []


@pytest.mark.parametrize(
    ("package_ref", "resolved_ref"),
    [
        ("acme/demo", "latest"),
        ("acme/demo@12", "12"),
        ("acme/demo@sha256:abc123", "sha256:abc123"),
        ("acme/demo@sha256:ABCDEF", "sha256:ABCDEF"),
        (f"acme/demo@sha256:{'a' * 64}", f"sha256:{'a' * 64}"),
    ],
)
def test_show_accepts_bare_revision_and_hex_digest_references(
    wire, package_ref, resolved_ref
):
    requests = wire()
    result = runner.invoke(versions_app, ["show", package_ref, "--json"])
    assert result.exit_code == 0, result.exception
    assert requests[0].url.path.endswith(f"/versions/{resolved_ref}")


@pytest.mark.parametrize(
    "args",
    [
        ["list", "acme/demo\n", "--json"],
        ["show", "acme/demo@", "--json"],
        ["show", "acme/demo@sha256:", "--json"],
        ["show", "acme/demo@sha256:gg", "--json"],
        ["show", f"acme/demo@sha256:{'a' * 65}", "--json"],
        ["show", "acme/demo@²", "--json"],
        ["show", "acme/demo@Not Valid", "--json"],
        ["show", "acme/demo@stable\u0085", "--json"],
        ["tag", "acme/demo@12", "Not Valid"],
        ["tag", "acme/demo@12", "stable\n"],
        ["tag", "acme/demo@12", "123"],
        ["tag", "acme/demo@12", "sha256:abc"],
    ],
)
def test_malformed_references_and_tags_are_rejected_before_api(
    wire, client_lifetimes, args
):
    requests = wire()
    result = runner.invoke(versions_app, args)
    assert result.exit_code == 1
    assert "Error:" in result.stdout
    assert requests == []
    assert client_lifetimes == []


def test_list_renders_server_markup_literally(wire):
    wire(
        version={"tags": ["[red]stable[/red]"]},
        next_cursor="[yellow]next[/yellow]",
    )
    result = runner.invoke(versions_app, ["list", "acme/demo"])
    assert result.exit_code == 0, result.exception
    assert "[red]stable[/red]" in result.stdout
    assert "Continue with --page-token [yellow]next[/yellow]" in result.stdout


def test_show_renders_markup_literally_without_changing_json(wire):
    files = [
        {
            "path": "[blue]task.toml[/blue]",
            "content_hash": "d" * 64,
            "storage_path": "packages/task.toml",
            "size_bytes": 1,
        }
    ]
    tasks = [
        {
            "task_version_id": "visible-version-id",
            "available": True,
            "content_hash": "c" * 64,
            "org_name": "acme",
            "task_name": "[cyan]visible[/cyan]",
        },
        {"task_version_id": "[bold]hidden[/bold]", "available": False},
    ]
    wire(
        "dataset",
        version={"description": "[red]literal[/red]"},
        tag_name="[magenta]stable[/magenta]",
        tag_revision=12,
        files=files,
        tasks=tasks,
    )
    args = ["show", "acme/demo@12", "--files", "--tasks"]

    json_result = runner.invoke(versions_app, [*args, "--json"])
    assert json_result.exit_code == 0, json_result.exception
    payload = json.loads(json_result.stdout)
    assert payload["description"] == "[red]literal[/red]"
    assert payload["tags"] == ["[magenta]stable[/magenta]"]
    assert payload["files"][0]["path"] == "[blue]task.toml[/blue]"
    assert payload["tasks"][1]["task_version_id"] == "[bold]hidden[/bold]"

    text_result = runner.invoke(versions_app, args)
    assert text_result.exit_code == 0, text_result.exception
    assert "[red]literal[/red]" in text_result.stdout
    assert "[magenta]stable[/magenta]" in text_result.stdout
    assert "[blue]task.toml[/blue]" in text_result.stdout
    assert "acme/[cyan]visible[/cyan]" in text_result.stdout
    assert "Unavailable task ([bold]hidden[/bold])" in text_result.stdout
