from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from rich.console import Console

from harbor.cli import package_access
from harbor.cli.utils import (
    fmt_timestamp,
    format_duration,
    parse_env_vars,
    parse_kwargs,
)
from harbor_client.types import PackageAccess, UpdatePackageAccessResponse

pytestmark = pytest.mark.unit


def _access(
    *,
    owner: str = "acme",
    source: str = "source",
    recipient: str = "recipient",
    creator: str = "creator",
) -> PackageAccess:
    organization = {
        "id": "00000000-0000-0000-0000-000000000003",
        "name": owner,
        "display_name": owner,
        "kind": "team",
    }
    public_grant = {
        "source_package_id": "00000000-0000-0000-0000-000000000002",
        "source_package_name": source,
        "source_package_type": "dataset",
        "is_direct": False,
        "created_by": "00000000-0000-0000-0000-000000000005",
        "created_by_user": {
            "id": "00000000-0000-0000-0000-000000000005",
            "username": creator,
            "avatar_url": None,
        },
        "created_at": "2026-08-15T00:00:00Z",
    }
    organization_grant = {
        **public_grant,
        "recipient_organization": {
            **organization,
            "id": "00000000-0000-0000-0000-000000000004",
            "name": recipient,
            "display_name": recipient,
        },
    }
    return PackageAccess.model_validate(
        {
            "package_id": "00000000-0000-0000-0000-000000000001",
            "package_type": "task",
            "visibility": "public",
            "owner_organization": organization,
            "can_manage_access": True,
            "direct_public": False,
            "public_grants": [public_grant],
            "organization_grants": [organization_grant],
        }
    )


def _preview(*, dry_run: bool = True) -> UpdatePackageAccessResponse:
    return UpdatePackageAccessResponse.model_validate(
        {
            **_access().model_dump(),
            "dry_run": dry_run,
            "confirmation_required": False,
            "newly_shared_task_count": 0,
            "newly_unshared_task_count": 0,
            "potentially_unavailable_third_party_task_count": 0,
        }
    )


def _patch_client(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[MagicMock, MagicMock]:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.packages.get_access = AsyncMock()
    client.packages.update_organization_access = AsyncMock()
    client.organizations.get_by_name = AsyncMock(
        side_effect=lambda *, name: SimpleNamespace(id=name)
    )
    factory = MagicMock(return_value=client)
    monkeypatch.setattr("harbor.api.client.create_client", factory)
    return client, factory


def _capture_console(monkeypatch: pytest.MonkeyPatch) -> StringIO:
    output = StringIO()
    console = Console(file=output, width=400, no_color=True, force_terminal=False)
    monkeypatch.setattr(package_access, "console", console)
    return output


async def _raise(error: Exception) -> None:
    raise error


def test_normalize_orgs_trims_dedupes_case_insensitively_and_preserves_order() -> None:
    assert package_access._normalize_orgs(
        [" Acme ", "acme", " Straße ", "STRASSE", "Other"]
    ) == ["Acme", "Straße", "Other"]


@pytest.mark.parametrize("values", [None, []])
def test_normalize_orgs_requires_a_value(values: list[str] | None) -> None:
    with pytest.raises(ValueError, match="specify at least one non-empty --org"):
        package_access._normalize_orgs(values)


@pytest.mark.parametrize("values", [[" "], ["valid-org", "  "]])
def test_normalize_orgs_rejects_empty_values(values: list[str]) -> None:
    with pytest.raises(ValueError, match="--org cannot be empty"):
        package_access._normalize_orgs(values)


@pytest.mark.parametrize(
    ("parser", "message"),
    [
        (parse_kwargs, "Invalid kwarg format"),
        (parse_env_vars, "Invalid env var format"),
    ],
)
def test_assignment_rejects_missing_equals(
    parser: Callable[[list[str]], dict[str, object]], message: str
) -> None:
    with pytest.raises(ValueError, match=message) as caught:
        parser(["missing"])

    assert "'missing'" in str(caught.value)


@pytest.mark.parametrize("parser", [parse_kwargs, parse_env_vars])
@pytest.mark.parametrize("item", ["=value", "   =value"])
def test_assignment_rejects_empty_keys(
    parser: Callable[[list[str]], dict[str, object]], item: str
) -> None:
    with pytest.raises(ValueError, match="Key must not be empty") as caught:
        parser([item])

    assert repr(item) in str(caught.value)


@pytest.mark.parametrize("parser", [parse_kwargs, parse_env_vars])
@pytest.mark.parametrize("raw_key", ["bad key", "bad\tkey", "bad\u2003key"])
def test_assignment_rejects_internal_whitespace(
    parser: Callable[[list[str]], dict[str, object]], raw_key: str
) -> None:
    with pytest.raises(ValueError, match="must not contain whitespace") as caught:
        parser([f"{raw_key}=value"])

    assert repr(raw_key) in str(caught.value)


@pytest.mark.parametrize("parser", [parse_kwargs, parse_env_vars])
@pytest.mark.parametrize(
    "raw_key",
    ["bad\x00key", "\nkey", "key\r", "bad\x1bkey", "bad\x7fkey", "bad\x85key"],
)
def test_assignment_rejects_control_characters_without_echoing_them(
    parser: Callable[[list[str]], dict[str, object]], raw_key: str
) -> None:
    control = next(char for char in raw_key if not char.isalnum())
    with pytest.raises(ValueError, match="control characters") as caught:
        parser([f"{raw_key}=value"])

    message = str(caught.value)
    assert repr(raw_key) in message
    assert control not in message


@pytest.mark.parametrize("parser", [parse_kwargs, parse_env_vars])
def test_assignment_preserves_outer_space_trimming(
    parser: Callable[[list[str]], dict[str, object]],
) -> None:
    assert parser(["  key  =  value  "]) == {"key": "value"}


@pytest.mark.parametrize("parser", [parse_kwargs, parse_env_vars])
def test_assignment_preserves_equals_and_strips_value_whitespace(
    parser: Callable[[list[str]], dict[str, object]],
) -> None:
    assert parser([" key =  left=middle=right  "]) == {"key": "left=middle=right"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("123", 123),
        ("3.14", 3.14),
        ("true", True),
        ("false", False),
        ("null", None),
        ("[1,2,3]", [1, 2, 3]),
        ('{"a":1}', {"a": 1}),
        ("True", True),
        ("False", False),
        ("None", None),
    ],
)
def test_parse_kwargs_preserves_json_and_python_literal_coercion(
    value: str, expected: object
) -> None:
    assert parse_kwargs([f"key={value}"]) == {"key": expected}


def test_parse_env_vars_preserves_literal_string_values() -> None:
    assert parse_env_vars(["NUMBER=123", "ENABLED=true", "EMPTY=None"]) == {
        "NUMBER": "123",
        "ENABLED": "true",
        "EMPTY": "None",
    }


def test_format_duration_preserves_normal_formatting() -> None:
    started_at = datetime(2026, 1, 1, 12, 0, 0)
    finished_at = started_at + timedelta(hours=1, minutes=2, seconds=3)

    assert format_duration(started_at, finished_at) == "1h 2m 3s"


def test_format_duration_clamps_negative_duration_to_zero() -> None:
    started_at = datetime(2026, 1, 1, 12, 0, 0)

    assert format_duration(started_at, started_at - timedelta(seconds=1)) == "0s"


class _FixedDelta:
    def __init__(self, seconds: float):
        self._seconds = seconds

    def total_seconds(self) -> float:
        return self._seconds


class _FixedDateTime:
    def __init__(self, elapsed_seconds: float):
        self._elapsed_seconds = elapsed_seconds

    def __sub__(self, other: object) -> _FixedDelta:
        return _FixedDelta(self._elapsed_seconds)


@pytest.mark.parametrize("elapsed_seconds", [float("nan"), float("inf"), float("-inf")])
def test_format_duration_returns_unknown_for_non_finite_duration(
    elapsed_seconds: float,
) -> None:
    finished_at = cast(datetime, _FixedDateTime(elapsed_seconds))

    assert format_duration(datetime(2026, 1, 1), finished_at) == "unknown"


@pytest.mark.parametrize("value", ["not-a-timestamp", "2026-13-02T25:61:61"])
def test_fmt_timestamp_passes_through_malformed_values(value: str) -> None:
    assert fmt_timestamp(value) == value


@pytest.mark.parametrize("value", [None, ""])
def test_fmt_timestamp_renders_empty_values_as_placeholder(value: str | None) -> None:
    assert fmt_timestamp(value) == "—"


def test_fmt_timestamp_formats_naive_timestamp() -> None:
    assert fmt_timestamp("2026-12-02T13:04:05") == "2026-12-02 13:04"


def test_fmt_timestamp_formats_aware_timestamp() -> None:
    assert fmt_timestamp("2026-12-02T13:04:05Z") == "2026-12-02 13:04"


@pytest.mark.parametrize("value", ["bad\x00org", "bad\norg", "bad\rorg", "bad\x7forg"])
def test_normalize_orgs_rejects_raw_controls_without_echoing_them(value: str) -> None:
    with pytest.raises(ValueError, match="control character") as caught:
        package_access._normalize_orgs([value])

    message = str(caught.value)
    assert repr(value) in message
    assert value not in message


@pytest.mark.parametrize("value", ["two words", "two\u00a0words", "two\u2003words"])
def test_normalize_orgs_rejects_internal_whitespace(value: str) -> None:
    with pytest.raises(ValueError, match="whitespace") as caught:
        package_access._normalize_orgs([value])

    assert repr(value) in str(caught.value)


def test_server_error_markup_is_literal_at_rich_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = _capture_console(monkeypatch)
    message = "server [red]failure[/red]"

    with pytest.raises(SystemExit):
        package_access._run_access(_raise(RuntimeError(message)), as_json=False)

    assert f"Error: {message}" in output.getvalue()


def test_server_error_markup_remains_raw_in_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    message = "server [red]failure[/red]"

    with pytest.raises(SystemExit):
        package_access._run_access(_raise(RuntimeError(message)), as_json=True)

    assert json.loads(capsys.readouterr().out) == {"error": message}


def test_access_grant_markup_is_literal(monkeypatch: pytest.MonkeyPatch) -> None:
    output = _capture_console(monkeypatch)
    values = {
        "owner": "[red]owner[/red]",
        "source": "[blue]source[/blue]",
        "recipient": "[green]recipient[/green]",
        "creator": "[yellow]creator[/yellow]",
    }

    package_access._render_access(_access(**values))

    rendered = output.getvalue()
    for value in values.values():
        assert value in rendered


def test_preview_and_unshare_markup_is_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = _capture_console(monkeypatch)
    package = "acme/[red]package[/red]"
    target = "[blue]target[/blue]"
    previews = [(target, _preview())]

    package_access._render_share_previews(package, previews)
    package_access._render_unshare_preview(package, 1, previews, dry_run=True)
    package_access._render_unshare_access(previews, dry_run=False)

    assert package in output.getvalue()
    assert target in output.getvalue()


def test_show_enters_and_closes_client_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory = _patch_client(monkeypatch)
    client.packages.get_access.return_value = _access()

    asyncio.run(package_access._show("acme/demo", "task", as_json=True))

    factory.assert_called_once_with()
    client.__aenter__.assert_awaited_once_with()
    client.__aexit__.assert_awaited_once_with(None, None, None)


def test_show_closes_client_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _patch_client(monkeypatch)
    client.packages.get_access.side_effect = RuntimeError("show failed")

    with pytest.raises(RuntimeError, match="show failed"):
        asyncio.run(package_access._show("acme/demo", "task", as_json=True))

    client.__aexit__.assert_awaited_once()
    assert client.__aexit__.await_args.args[0] is RuntimeError


@pytest.mark.parametrize("operation", [package_access._grant, package_access._revoke])
@pytest.mark.parametrize("stage", ["preview", "apply"])
def test_update_closes_client_on_preview_and_apply_failures(
    monkeypatch: pytest.MonkeyPatch,
    operation: Callable[..., Awaitable[None]],
    stage: str,
) -> None:
    client, factory = _patch_client(monkeypatch)

    async def update(**kwargs: object) -> UpdatePackageAccessResponse:
        dry_run = kwargs["dry_run"]
        if (stage == "preview") == dry_run:
            raise RuntimeError(f"{stage} failed")
        return _preview(dry_run=bool(dry_run))

    client.packages.update_organization_access.side_effect = update

    with pytest.raises(package_access._BatchUpdateError, match=f"{stage} failed"):
        asyncio.run(
            operation(
                "acme/demo",
                "task",
                ["recipient"],
                dry_run=False,
                yes=True,
                as_json=True,
            )
        )

    factory.assert_called_once_with()
    client.__aenter__.assert_awaited_once_with()
    client.__aexit__.assert_awaited_once()
    exit_args = client.__aexit__.await_args.args
    assert exit_args[0] is package_access._BatchUpdateError
    assert isinstance(exit_args[1], package_access._BatchUpdateError)
