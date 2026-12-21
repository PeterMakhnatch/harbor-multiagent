import math
import sys
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from harbor.cli import view


def _console(monkeypatch):
    console = Console(record=True, file=StringIO(), width=300)
    monkeypatch.setattr(view, "console", console)
    return console


def _build(monkeypatch, tmp_path, run):
    source = tmp_path / "viewer"
    source.mkdir()
    monkeypatch.setattr(view, "VIEWER_DIR", source)
    monkeypatch.setattr(view, "STATIC_DIR", tmp_path / "static")
    monkeypatch.setattr(view, "_has_bun", lambda: True)
    monkeypatch.setattr(view.subprocess, "run", run)
    copy = Mock()
    monkeypatch.setattr("shutil.copytree", copy)
    return SimpleNamespace(source=source, copy=copy)


def _dev(monkeypatch, tmp_path, run=None, process=None, port=5173):
    source = tmp_path / "viewer"
    source.mkdir()
    monkeypatch.setattr(view, "VIEWER_DIR", source)
    monkeypatch.setattr(view, "_has_bun", lambda: True)
    monkeypatch.setattr(view, "_find_available_port", Mock(return_value=port))
    run = run or Mock(return_value=SimpleNamespace(returncode=0, stderr=""))
    popen = Mock(return_value=process or Mock())
    uvicorn = Mock()
    monkeypatch.setattr(view.subprocess, "run", run)
    monkeypatch.setattr(view.subprocess, "Popen", popen)
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=uvicorn))
    monkeypatch.setattr(view.os, "environ", view.os.environ.copy())
    return SimpleNamespace(run=run, popen=popen, uvicorn=uvicorn)


def _timeout(run, index=0):
    value = run.call_args_list[index].kwargs["timeout"]
    assert isinstance(value, (int, float)) and not isinstance(value, bool)
    assert math.isfinite(value) and value > 0


def test_build_commands_have_timeouts_and_copy_output(monkeypatch, tmp_path):
    run = Mock(return_value=SimpleNamespace(returncode=0, stderr=""))
    runtime = _build(monkeypatch, tmp_path, run)
    output = runtime.source / "build" / "client"
    output.mkdir(parents=True)
    assert view._build_viewer() is True
    assert [c.args[0] for c in run.call_args_list] == [
        ["bun", "install"],
        ["bun", "run", "build"],
    ]
    _timeout(run)
    _timeout(run, 1)
    runtime.copy.assert_called_once_with(output, view.STATIC_DIR)


@pytest.mark.parametrize("step", [0, 1])
def test_build_timeout_is_clean_and_does_not_copy_stale_output(
    monkeypatch, tmp_path, step
):
    results = [SimpleNamespace(returncode=0, stderr="") for _ in range(2)]
    results[step] = view.subprocess.TimeoutExpired(["bun"], 1)
    run = Mock(side_effect=results)
    runtime = _build(monkeypatch, tmp_path, run)
    (runtime.source / "build" / "client").mkdir(parents=True)
    assert view._build_viewer() is False
    assert run.call_count == step + 1
    runtime.copy.assert_not_called()


def test_dev_timeout_display_and_downstream_arguments(monkeypatch, tmp_path):
    folder = tmp_path / "[bold]jobs"
    folder.mkdir()
    host = "::1"
    console = _console(monkeypatch)
    runtime = _dev(monkeypatch, tmp_path)
    view._run_dev_mode(folder, host, 8080)
    _timeout(runtime.run)
    rendered = console.export_text()
    assert str(folder) in rendered and "http://[::1]:8080" in rendered
    assert runtime.popen.call_args.kwargs["env"]["VITE_API_URL"] == "http://[::1]:8080"
    assert runtime.uvicorn.call_args.kwargs["host"] == host


def test_dev_install_timeout_never_launches(monkeypatch, tmp_path):
    run = Mock(side_effect=view.subprocess.TimeoutExpired(["bun"], 1))
    runtime = _dev(monkeypatch, tmp_path, run=run)
    with pytest.raises(SystemExit) as caught:
        view._run_dev_mode(tmp_path, "127.0.0.1", 8080)
    assert caught.value.code == 1
    runtime.popen.assert_not_called()
    runtime.uvicorn.assert_not_called()


@pytest.mark.parametrize("during_kill", [False, True])
@pytest.mark.parametrize("error_type", [ProcessLookupError, OSError])
def test_dev_cleanup_ignores_exited_frontend(
    monkeypatch, tmp_path, during_kill, error_type
):
    process = Mock()
    if during_kill:
        process.wait.side_effect = view.subprocess.TimeoutExpired(["bun"], 1)
        process.kill.side_effect = error_type()
    else:
        process.terminate.side_effect = error_type()
    _dev(monkeypatch, tmp_path, process=process)
    view._run_dev_mode(tmp_path, "127.0.0.1", 8080)
    process.terminate.assert_called_once_with()
    if during_kill:
        _timeout(process.wait)
        process.kill.assert_called_once_with()


def test_dev_port_exhaustion_aborts_before_install_or_launch(monkeypatch, tmp_path):
    runtime = _dev(monkeypatch, tmp_path, port=None)
    with pytest.raises(SystemExit) as caught:
        view._run_dev_mode(tmp_path, "127.0.0.1", 8080)
    assert caught.value.code == 1
    runtime.run.assert_not_called()
    runtime.popen.assert_not_called()
    runtime.uvicorn.assert_not_called()


@pytest.mark.parametrize("dev_mode", [False, True])
def test_failure_stderr_markup_is_literal(monkeypatch, tmp_path, dev_mode):
    stderr = "failed: [red]not a style[/red]"
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr=stderr))
    console = _console(monkeypatch)
    if dev_mode:
        runtime = _dev(monkeypatch, tmp_path, run=run)
        with pytest.raises(SystemExit):
            view._run_dev_mode(tmp_path, "127.0.0.1", 8080)
        runtime.popen.assert_not_called()
    else:
        _build(monkeypatch, tmp_path, run)
        assert view._build_viewer() is False
    assert stderr in console.export_text()


def test_production_display_preserves_arguments(monkeypatch, tmp_path):
    folder = tmp_path / "[bold]jobs"
    folder.mkdir()
    host = "127.0.0.1"
    console = _console(monkeypatch)
    monkeypatch.setattr(view, "STATIC_DIR", tmp_path / "missing")
    create_app, config, server = Mock(return_value=object()), Mock(), Mock()
    monkeypatch.setattr("harbor.viewer.create_app", create_app)
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(Config=config, Server=Mock(return_value=server)),
    )
    view._run_production_mode(folder, host, 8080, no_build=True)
    rendered = console.export_text()
    assert str(folder) in rendered and f"http://{host}:8080" in rendered
    create_app.assert_called_once_with(folder, mode="jobs", static_dir=None)
    config.assert_called_once_with(
        create_app.return_value, host=host, port=8080, log_level="info"
    )
