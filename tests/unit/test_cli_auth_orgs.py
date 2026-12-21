"""Tests for `harbor auth org list`."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from typer import Exit

from harbor.auth.errors import NotAuthenticatedError
from harbor.auth.orgs import Organization
from harbor.cli.auth import list_orgs

ROW = Organization(
    name="harbor",
    display_name="Harbor",
    role="member",
    created_at="2026-07-03T10:00:00+00:00",
)


class TestOrgsList:
    @pytest.mark.parametrize("option", ["search", "columns"])
    @pytest.mark.parametrize(
        "value",
        ["", "  ", "name\x00", "name\n", "name\x7f", "name\x85", "name\x9f"],
    )
    def test_invalid_text_options_rejected_before_resolution(
        self, option, value, capsys
    ) -> None:
        with (
            patch("harbor.cli.hub._resolve_columns") as resolve,
            patch("harbor.auth.orgs.list_organizations", AsyncMock()) as load,
            pytest.raises(Exit) as exc_info,
        ):
            list_orgs(**{option: value})

        resolve.assert_not_called()
        load.assert_not_called()
        assert exc_info.value.exit_code == 1
        assert f"--{option}" in capsys.readouterr().err

    def test_unknown_column_error_is_literal(self, capsys, monkeypatch) -> None:
        monkeypatch.setenv("COLUMNS", "200")
        with (
            patch("harbor.auth.orgs.list_organizations", AsyncMock()) as load,
            pytest.raises(SystemExit) as exc_info,
        ):
            list_orgs(columns="name,[bold]unknown[/bold]")

        load.assert_not_called()
        assert exc_info.value.code == 1
        output = capsys.readouterr().out
        assert "[bold]unknown[/bold]" in output
        assert "Valid columns: name, display_name, role, joined" in output

    @pytest.mark.parametrize("mode", ["rich", "tsv", "json", "quiet"])
    def test_markup_in_server_fields_stays_literal(
        self, mode, capsys, monkeypatch
    ) -> None:
        monkeypatch.setenv("COLUMNS", "200")
        monkeypatch.setattr("sys.stdout.isatty", lambda: mode == "rich")
        row = ROW.model_copy(
            update={
                "name": "[bold]name[/bold]",
                "display_name": "[bold]display[/bold]",
                "created_at": "[bold]joined[/bold]",
            }
        )
        with patch(
            "harbor.auth.orgs.list_organizations", AsyncMock(return_value=[row])
        ):
            list_orgs(as_json=mode == "json", quiet=mode == "quiet")

        output = capsys.readouterr().out
        if mode == "json":
            assert json.loads(output) == [row.model_dump(mode="json")]
        elif mode == "quiet":
            assert output == f"{row.name}\n"
        elif mode == "tsv":
            assert output.splitlines()[1].split("\t") == [
                row.name,
                row.display_name,
                row.role,
                row.created_at,
            ]
        else:
            for field in ("name", "display", "joined"):
                assert f"[bold]{field}[/bold]" in output

    def test_not_authenticated_exits_nonzero(self, capsys) -> None:
        with (
            patch(
                "harbor.auth.orgs.list_organizations",
                AsyncMock(side_effect=NotAuthenticatedError()),
            ),
            pytest.raises(Exit),
        ):
            list_orgs()

        assert "Not authenticated" in capsys.readouterr().out

    @pytest.mark.parametrize("status_code", [401, 503])
    def test_api_errors_exit_nonzero(self, status_code) -> None:
        from harbor_client.core.api_error import ApiError

        with (
            patch(
                "harbor.auth.orgs.list_organizations",
                AsyncMock(side_effect=ApiError(status_code=status_code)),
            ),
            patch(
                "harbor.auth.credentials.resolve_api_key",
                return_value=("bogus", "env"),
            ),
            pytest.raises(Exit) as exc_info,
        ):
            list_orgs()

        assert exc_info.value.exit_code == 1

    def test_quiet_prints_names(self, capsys) -> None:
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[ROW, ROW.model_copy(update={"name": "alex"})]),
        ):
            list_orgs(quiet=True)

        assert capsys.readouterr().out.splitlines() == ["harbor", "alex"]

    def test_quiet_empty(self, capsys) -> None:
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[]),
        ):
            list_orgs(quiet=True)

        assert capsys.readouterr().out == ""

    def test_json_prints_all_rows(self, capsys) -> None:
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[ROW, ROW.model_copy(update={"name": "alex"})]),
        ):
            list_orgs(as_json=True)

        payload = json.loads(capsys.readouterr().out)
        assert [row["name"] for row in payload] == ["harbor", "alex"]

    def test_search_filters_rows(self, capsys) -> None:
        rows = [
            ROW,
            Organization(
                name="alex",
                display_name="Alex Shaw",
                role="owner",
                created_at="2026-01-01T00:00:00+00:00",
            ),
        ]
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=rows),
        ):
            list_orgs(search="alex", quiet=True)

        assert capsys.readouterr().out.splitlines() == ["alex"]

    def test_piped_tsv_output(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr("sys.stdout.isatty", lambda: False)
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[ROW]),
        ):
            list_orgs()

        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("Name\t")
        assert "harbor" in lines[1]

    def test_no_headers(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr("sys.stdout.isatty", lambda: False)
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[ROW]),
        ):
            list_orgs(no_headers=True)

        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("harbor\t")

    def test_empty_message(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr("sys.stdout.isatty", lambda: False)
        with patch(
            "harbor.auth.orgs.list_organizations",
            AsyncMock(return_value=[]),
        ):
            list_orgs()

        captured = capsys.readouterr().out
        assert "No organizations found." in captured
        assert "profile" in captured

    def test_columns_help_exits(self, capsys) -> None:
        with pytest.raises(SystemExit) as exc:
            list_orgs(columns="help")

        assert exc.value.code == 0
        assert "Available columns" in capsys.readouterr().out
