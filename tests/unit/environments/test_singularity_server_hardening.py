import shlex
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from harbor.environments.singularity import server

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX container server"
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SINGULARITY_WORKDIR", str(tmp_path))
    test_client = TestClient(server.app)
    try:
        yield test_client
    finally:
        test_client.close()


@pytest.mark.parametrize(
    "fields",
    [
        {"command": ""},
        {"command": " \n\t"},
        {"command": "echo hello\0"},
        {"command": "echo hello\x1b"},
        {"command": 42},
        {"cwd": ""},
        {"cwd": "some\npath"},
        {"cwd": "/path/that/does/not/exist"},
        {"timeout_sec": 0},
        {"timeout_sec": -1},
        {"timeout_sec": True},
        {"timeout_sec": 1.5},
        {"timeout_sec": 2147484},
        {"env": {"BAD=NAME": "value"}},
        {"env": {"NAME": "bad\0value"}},
        {"env": {"NAME": "bad\x1bvalue"}},
    ],
)
def test_invalid_command_request(client: TestClient, fields: dict):
    response = client.post("/exec", json={"command": "true", **fields})
    assert response.status_code == 422


def test_multiline_command_preserves_output_and_environment(
    client: TestClient, tmp_path: Path
):
    workdir = tmp_path / "path with spaces"
    workdir.mkdir()
    response = client.post(
        "/exec",
        json={
            "command": (
                'printf "%s\\n" "$PAYLOAD"\n'
                '\tprintf "%s\\n" "${PWD##*/}"\n'
                'printf "stderr" >&2\nexit 7'
            ),
            "cwd": str(workdir),
            "env": {"PAYLOAD": "first\nsecond"},
            "timeout_sec": 4,
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "stdout": "first\nsecond\npath with spaces\nstderr",
        "stderr": None,
        "return_code": 7,
    }


def test_timeout_preserves_output_and_terminates_process_group(client: TestClient):
    start = time.monotonic()
    response = client.post(
        "/exec",
        json={
            "command": "trap '' TERM\nprintf before\nsleep 30 & wait",
            "timeout_sec": 1,
        },
    )
    assert time.monotonic() - start < 8
    assert response.status_code == 200
    assert response.json() == {"stdout": "before", "stderr": None, "return_code": 124}


def test_timeout_cleans_background_child_after_shell_exits(
    client: TestClient, tmp_path: Path
):
    response = client.post(
        "/exec",
        json={
            "command": (
                "trap 'exit 0' TERM\n"
                "(trap '' TERM; touch ready; sleep 2; touch survived) "
                "</dev/null >/dev/null 2>&1 & wait"
            ),
            "timeout_sec": 1,
        },
    )
    assert response.status_code == 200
    assert response.json()["return_code"] == 124
    assert (tmp_path / "ready").exists()
    time.sleep(2)
    assert not (tmp_path / "survived").exists()


def test_timeout_is_bounded_when_background_process_keeps_pipe_open(client: TestClient):
    script = (
        "import subprocess; "
        "subprocess.Popen(['sleep', '5'], start_new_session=True); "
        "print('before', flush=True)"
    )
    start = time.monotonic()
    response = client.post(
        "/exec",
        json={
            "command": f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}",
            "timeout_sec": 1,
        },
    )
    assert time.monotonic() - start < 4.5
    assert response.status_code == 200
    assert response.json() == {"stdout": "before", "stderr": None, "return_code": 124}


def test_successful_background_command_survives_return(
    client: TestClient, tmp_path: Path
):
    marker = tmp_path / "completed"
    response = client.post(
        "/exec",
        json={
            "command": (
                "(sleep 1; echo done >completed) </dev/null >/dev/null 2>&1 "
                "& printf started"
            ),
            "timeout_sec": 4,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"stdout": "started", "stderr": None, "return_code": 0}
    deadline = time.monotonic() + 3
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.read_text().strip() == "done"


@pytest.mark.asyncio
async def test_lifespan_cleans_up_tmux_on_exception(monkeypatch: pytest.MonkeyPatch):
    stop_tmux = Mock()
    monkeypatch.setattr(server, "_warm_tmux_server", lambda: None)
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(server.subprocess, "run", stop_tmux)
    with pytest.raises(RuntimeError, match="shutdown"):
        async with server.lifespan(server.app):
            raise RuntimeError("shutdown")
    stop_tmux.assert_called_once_with(
        ["/usr/bin/tmux", "kill-server"], capture_output=True, timeout=5
    )


@pytest.mark.parametrize("symlink", [False, True])
def test_workdir_probe_preserves_existing_files(tmp_path: Path, symlink: bool):
    probe = tmp_path / ".write_test"
    original = tmp_path / "original" if symlink else probe
    original.write_text("keep")
    if symlink:
        probe.symlink_to(original)
    before = set(tmp_path.iterdir())
    server.setup_workdir(str(tmp_path))
    assert original.read_text() == "keep"
    assert probe.is_symlink() == symlink
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize(
    "args",
    [
        ["--port", "0"],
        ["--port", "65536"],
        ["--port", "-1"],
        ["--port", "8000\n"],
        ["--port", "8000", "--workdir", ""],
        ["--port", "8000", "--workdir", "bad\npath"],
    ],
)
def test_cli_rejects_invalid_inputs_before_setup(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
):
    setup = Mock()
    monkeypatch.setattr(server, "setup_singularity_environment", setup)
    monkeypatch.setattr(sys, "argv", ["server.py", *args])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 2
    setup.assert_not_called()


def test_cli_supports_older_uvicorn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    setup = Mock()
    run = Mock()
    monkeypatch.setattr(server, "setup_singularity_environment", setup)
    monkeypatch.setattr(server, "setup_logging", lambda: None)

    def old_run(app, *, host, port, access_log, server_header, timeout_keep_alive):
        run(app, host, port, access_log, server_header, timeout_keep_alive)

    monkeypatch.setattr(server.uvicorn, "run", old_run)
    monkeypatch.setattr(
        sys, "argv", ["server.py", "--port", "65535", "--workdir", str(tmp_path)]
    )
    server.main()
    setup.assert_called_once_with(str(tmp_path))
    run.assert_called_once_with(server.app, "127.0.0.1", 65535, False, False, 120)
