import os
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from harbor.cli import view
from harbor.cli.main import app


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        ("1", (1, 1)),
        ("65535", (65535, 65535)),
        ("1-1025", (1, 1025)),
        ("64511-65535", (64511, 65535)),
        ("000080-000081", (80, 81)),
    ],
)
def test_parse_port_range_accepts_valid_boundaries(port, expected):
    assert view._parse_port_range(port) == expected


@pytest.mark.parametrize(
    "port",
    [
        "",
        " 8080",
        "8080 ",
        "8080\n",
        "+8080",
        "-8080",
        "8080-",
        "8080-8090-9000",
        "1_000",
        "８０８０",
        "١٢٣",
        "0",
        "65536",
        "0-1",
        "2-1",
        "1-1026",
        "65535-65536",
        pytest.param("9" * 5000, id="long-token"),
    ],
)
def test_parse_port_range_rejects_invalid_syntax_bounds_and_width(port):
    with pytest.raises(ValueError):
        view._parse_port_range(port)


@pytest.mark.parametrize(
    ("host", "start", "end"),
    [
        ("", 8000, 8001),
        ("local host", 8000, 8001),
        ("local\x00host", 8000, 8001),
        ("localhost", 0, 1),
        ("localhost", -1, 1),
        ("localhost", 2, 1),
        ("localhost", 1, 65536),
        ("localhost", 65536, 65536),
        ("localhost", 1, 1026),
    ],
)
def test_find_available_port_rejects_invalid_input_before_sockets(
    monkeypatch, host, start, end
):
    getaddrinfo = Mock()
    monkeypatch.setattr(view.socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(ValueError):
        view._find_available_port(host, start, end)
    getaddrinfo.assert_not_called()


@pytest.fixture
def launch_guards(monkeypatch):
    guards = [Mock(return_value=8080), Mock(), Mock()]
    names = ("_find_available_port", "_run_production_mode", "_run_dev_mode")
    for name, guard in zip(names, guards, strict=True):
        monkeypatch.setattr(view, name, guard)
    return guards


@pytest.mark.parametrize(
    "overrides",
    [
        {"host": ""},
        {"host": "local host"},
        {"host": "local\x00host"},
        {"host": "127.0.0.1\x7f"},
        {"host": "\x85localhost"},
        {"server": ""},
        {"server": "example.com/jobs"},
        {"server": "ftp://example.com/jobs"},
        {"server": "http:///jobs"},
        {"server": "https://:443/jobs"},
        {"server": "https://example.com:bad/jobs"},
        {"server": "http://[::1"},
        {"server": "http://example.com:65536"},
        {"server": "http://@example.com"},
        {"server": "https://example.com/two words"},
        {"server": "https://example.com\\other"},
        {"server": "https://user:password@example.com/jobs"},
        {"server": "https://example.com/\x00jobs"},
        {"server": "https://example.com/jobs\x85"},
    ],
)
def test_view_rejects_invalid_host_or_url_before_binding_or_launch(
    tmp_path, launch_guards, overrides
):
    with pytest.raises((ValueError, SystemExit)):
        view.view_command(folder=tmp_path, jobs=True, **overrides)
    for guard in launch_guards:
        guard.assert_not_called()


@pytest.mark.parametrize(
    ("folder_kind", "server"),
    [
        ("missing", None),
        ("file", None),
        ("fifo", None),
        ("missing", "https://example.com/api/v1"),
    ],
)
def test_view_rejects_missing_or_non_directory_folder_before_launch(
    tmp_path, launch_guards, folder_kind, server
):
    folder = tmp_path / folder_kind
    if folder_kind == "file":
        folder.touch()
    elif folder_kind == "fifo":
        mkfifo = getattr(os, "mkfifo", None)
        if mkfifo is None:
            pytest.skip("FIFOs are unavailable")
        mkfifo(folder)
    with pytest.raises((ValueError, SystemExit)):
        view.view_command(folder=folder, jobs=True, server=server)
    for guard in launch_guards:
        guard.assert_not_called()


def test_view_remote_https_uses_dev_launcher_with_path(
    monkeypatch, tmp_path, launch_guards
):
    monkeypatch.chdir(tmp_path)
    url = "https://example.com/api/v1"
    result = CliRunner().invoke(app, ["view", "--server", url, "--dev"])
    assert result.exit_code == 0, result.exception
    _, production, development = launch_guards
    production.assert_not_called()
    development.assert_called_once()
    assert development.call_args.kwargs["server_url"] == url
    assert development.call_args.kwargs["mode"] == "jobs"
