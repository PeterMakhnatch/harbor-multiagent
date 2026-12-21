import builtins
import io
import os
import socket
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from rich.console import Console

from harbor.cli import hosted_jobs
from harbor.hosted.config import HostedAgentConfig, HostedJobConfig, HostedRegradeSource
from harbor.hosted.preflight import PreflightWarnings
from harbor.hosted.submit import HostedSubmitResult
from harbor.models.trial.config import TaskConfig


ENV_FILE_LIMIT = 4 * 1024 * 1024
SECRET_PREFIX = "secret-start-marker"
SECRET_SUFFIX = "secret-end-marker"
NUL_SECRET = f"{SECRET_PREFIX}\x00{SECRET_SUFFIX}"


def _console() -> Console:
    return Console(record=True, width=300)


def _assert_no_secret(output: str) -> None:
    assert SECRET_PREFIX not in output
    assert SECRET_SUFFIX not in output


def _fail_file_open(monkeypatch, path, error):
    target = os.path.realpath(path)

    def guarded(opener):
        def open_file(file, *args, **kwargs):
            if (
                isinstance(file, (str, bytes, os.PathLike))
                and os.path.realpath(os.fsdecode(file)) == target
            ):
                raise error
            return opener(file, *args, **kwargs)

        return open_file

    for module in (builtins, io, os):
        monkeypatch.setattr(module, "open", guarded(module.open))


@pytest.mark.parametrize(
    "kind", ["missing", "directory", "fifo", "socket", "device", "oversized"]
)
def test_unsafe_env_file_is_rejected_before_parsing(tmp_path, monkeypatch, kind):
    path = tmp_path / "[red]credentials.env"
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are not supported")
        os.mkfifo(path)
    elif kind == "socket":
        if not hasattr(socket, "AF_UNIX") or os.name == "nt":
            pytest.skip("Unix socket files are not supported")
        monkeypatch.chdir(tmp_path)
        with socket.socket(socket.AF_UNIX) as endpoint:
            endpoint.bind(path.name)
    elif kind == "device":
        path = Path("/dev/null")
        if not path.exists():
            pytest.skip("No null device file")
    elif kind == "oversized":
        with path.open("wb") as stream:
            stream.truncate(ENV_FILE_LIMIT + 1)

    _fail_file_open(monkeypatch, path, AssertionError("unsafe file was opened"))

    parser = Mock(side_effect=AssertionError("unsafe file reached dotenv parser"))
    monkeypatch.setattr(hosted_jobs, "dotenv_values", parser)
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._collect_launch_job_secrets(path, console)
    assert exc.value.code == 1
    assert str(path) in console.export_text()
    parser.assert_not_called()


def test_exact_env_file_size_limit_is_accepted(tmp_path):
    path = tmp_path / "secrets.env"
    content = b"TOKEN=valid-value\n#"
    path.write_bytes(content + b"x" * (ENV_FILE_LIMIT - len(content)))

    assert hosted_jobs._collect_launch_job_secrets(path, _console()) == {
        "TOKEN": "valid-value"
    }


def test_unreadable_env_file_reports_clean_error(tmp_path, monkeypatch):
    path = tmp_path / "[red]credentials.env"
    path.write_text("TOKEN=valid-value\n")
    _fail_file_open(monkeypatch, path, PermissionError("denied"))
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._collect_launch_job_secrets(path, console)
    assert exc.value.code == 1
    assert str(path) in console.export_text()


def test_env_file_invalid_utf8_reports_clean_error(tmp_path):
    path = tmp_path / "[red]credentials.env"
    path.write_bytes(f"TOKEN={SECRET_PREFIX}".encode() + b"\xff")
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._collect_launch_job_secrets(path, console)
    assert exc.value.code == 1
    output = console.export_text()
    assert str(path) in output
    _assert_no_secret(output)


def test_empty_env_file_warning_preserves_literal_path(tmp_path):
    path = tmp_path / "[red]credentials.env"
    path.write_text("# no credentials\n")
    console = _console()
    assert hosted_jobs._collect_launch_job_secrets(path, console) is None
    assert str(path) in console.export_text()


@pytest.mark.parametrize("name", ["TOKEN\n", "TOKEN\x00", "[red]TOKEN", "BAD NAME"])
@pytest.mark.parametrize("value", [SECRET_PREFIX, ""])
def test_env_file_rejects_invalid_parsed_names(tmp_path, name, value):
    path = tmp_path / "credentials.env"
    path.write_text(f"'{name}'={value}\n")
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._collect_launch_job_secrets(path, console)
    assert exc.value.code == 1
    output = console.export_text()
    if name == "[red]TOKEN":
        assert name in output
    _assert_no_secret(output)


_CONTROL_CHARS = ["\n", "\r", "\t", "\x00", "\x1b", "\x7f", "\x85"]


@pytest.mark.parametrize("control", _CONTROL_CHARS)
def test_one_off_secret_rejects_control_in_raw_name(control):
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._parse_launch_secrets([f"TOKEN{control}={SECRET_PREFIX}"], console)
    assert exc.value.code == 1
    _assert_no_secret(console.export_text())


def test_one_off_secret_error_preserves_literal_name():
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._parse_launch_secrets([f"[red]TOKEN={SECRET_PREFIX}"], console)
    assert exc.value.code == 1
    output = console.export_text()
    assert "[red]TOKEN" in output
    _assert_no_secret(output)


@pytest.mark.parametrize("source", ["flag", "environment", "file"])
def test_nul_secret_is_rejected_without_echoing_value(tmp_path, monkeypatch, source):
    console = _console()
    with pytest.raises(SystemExit) as exc:
        if source == "flag":
            hosted_jobs._parse_launch_secrets([f"TOKEN={NUL_SECRET}"], console)
        elif source == "environment":
            monkeypatch.setattr(hosted_jobs.os, "environ", {"TOKEN": NUL_SECRET})
            hosted_jobs._parse_launch_secrets(["TOKEN"], console)
        else:
            path = tmp_path / "credentials.env"
            path.write_text(f"TOKEN={NUL_SECRET}\n")
            hosted_jobs._collect_launch_job_secrets(path, console)
    assert exc.value.code == 1
    _assert_no_secret(console.export_text())
    _assert_no_secret(str(exc.value))


def test_non_nul_multiline_secret_is_preserved():
    values = hosted_jobs._parse_launch_secrets([" TOKEN =first\nsecond="], _console())
    assert values == {"TOKEN": "first\nsecond="}


@pytest.mark.parametrize("control", _CONTROL_CHARS)
def test_stored_secret_rejects_controls_before_trimming(control):
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._parse_stored_secret_names(
            [f"TOKEN@prod=OTHER_TOKEN{control}"], console
        )
    assert exc.value.code == 1


def test_valid_stored_secret_selectors_are_preserved():
    selections = hosted_jobs._parse_stored_secret_names(
        ["TOKEN", " OTHER@prod-1=ALIAS_TOKEN "], _console()
    )
    assert [(item.name, item.tag, item.output_name) for item in selections] == [
        ("TOKEN", "default", "TOKEN"),
        ("OTHER", "prod-1", "ALIAS_TOKEN"),
    ]


@pytest.mark.parametrize("control", _CONTROL_CHARS)
@pytest.mark.parametrize("field", ["host", "selector"])
def test_registry_secret_rejects_controls_before_trimming(control, field):
    host = "us-east1-docker.pkg.dev"
    selector = "my-puller"
    if field == "host":
        host += control
    else:
        selector += control
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._parse_registry_credential_selections(
            [f"{host}={selector}"], console
        )
    assert exc.value.code == 1


def test_registry_secret_preserves_valid_display_name():
    assert hosted_jobs._parse_registry_credential_selections(
        [" us-east1-docker.pkg.dev = [red]name with spaces=part "], _console()
    ) == {"us-east1-docker.pkg.dev": "[red]name with spaces=part"}


def test_registry_error_preserves_literal_host():
    console = _console()
    with pytest.raises(SystemExit) as exc:
        hosted_jobs._parse_registry_credential_selections(
            ["[red]docker.io=valid"], console
        )
    assert exc.value.code == 1
    assert "[red]docker.io" in console.export_text()


def _launch(config, console, *, dry_run=False):
    hosted_jobs.run_hosted_launch(
        config=config,
        credential_mode=None,
        org=None,
        stored_secret=None,
        env_file=None,
        one_off_secret=None,
        registry_credential=None,
        no_secrets=False,
        yes=True,
        dry_run=dry_run,
        console=console,
    )


@pytest.mark.parametrize("source", ["config-reference", "config-name", "routed-env"])
def test_launch_rejects_invalid_secret_from_config(monkeypatch, source):
    if source in {"config-reference", "config-name"}:
        source_name = "SOURCE_TOKEN\n" if source == "config-name" else "SOURCE_TOKEN"
        value = SECRET_PREFIX if source == "config-name" else NUL_SECRET
        config = HostedJobConfig(
            job_secrets={"TOKEN": {"from_env": source_name}},
            agents=[
                {
                    "name": "oracle",
                    "secrets": [{"name": "TOKEN", "tag": "default", "as": "TOKEN"}],
                }
            ],
        )
        monkeypatch.setattr(hosted_jobs.os, "environ", {source_name: value})
    else:
        config = HostedJobConfig(
            agents=[
                HostedAgentConfig(name="oracle", env={"OPENAI_API_KEY": NUL_SECRET})
            ]
        )
    preflight = AsyncMock(return_value=None)
    submit = AsyncMock()
    monkeypatch.setattr(hosted_jobs, "_gather_preflight_warnings", preflight)
    monkeypatch.setattr("harbor.hosted.submit.submit_hosted_job", submit)
    console = _console()
    with pytest.raises(SystemExit) as exc:
        _launch(config, console)
    assert exc.value.code == 1
    _assert_no_secret(console.export_text())
    preflight.assert_not_awaited()
    submit.assert_not_awaited()


def test_launch_rejects_control_in_job_name_before_preflight(monkeypatch):
    config = HostedJobConfig(
        job_name="job\x1b[31m", agents=[HostedAgentConfig(name="oracle")]
    )
    preflight = AsyncMock(return_value=None)
    submit = AsyncMock()
    monkeypatch.setattr(hosted_jobs, "_gather_preflight_warnings", preflight)
    monkeypatch.setattr("harbor.hosted.submit.submit_hosted_job", submit)
    console = _console()
    with pytest.raises(SystemExit) as exc:
        _launch(config, console)
    assert exc.value.code == 1
    assert "control" in console.export_text().lower()
    preflight.assert_not_awaited()
    submit.assert_not_awaited()


@pytest.mark.parametrize("raw", [f"TOKEN\n={SECRET_PREFIX}", f"TOKEN={NUL_SECRET}"])
def test_regrade_rejects_invalid_verifier_env_before_launch(monkeypatch, raw):
    launch = Mock()
    monkeypatch.setattr(hosted_jobs, "run_hosted_launch", launch)
    source = HostedRegradeSource(
        source_trial_ids=[UUID("11111111-1111-4111-8111-111111111111")]
    )
    with pytest.raises(ValueError) as exc:
        hosted_jobs.run_hosted_regrade(
            source=source,
            tasks=[TaskConfig(name="org/task")],
            org="org",
            stored_secret=None,
            one_off_secret=None,
            registry_credential=None,
            use_static_ip=False,
            verifier_env=[raw],
            job_name=None,
            n_concurrent_trials=None,
            yes=True,
            dry_run=False,
            console=_console(),
        )
    _assert_no_secret(str(exc.value))
    launch.assert_not_called()


def test_summary_preserves_literal_dynamic_fields():
    console = _console()
    config = HostedJobConfig(
        job_name="job[red]name[/red]",
        agents=[
            {
                "name": "agent[red]one[/red]",
                "secrets": [{"name": "TOKEN", "tag": "default", "as": "TOKEN"}],
            },
            {"name": "oracle", "secrets": []},
        ],
    )
    source = "[red]credentials.env"
    organization = "owner[/red]"
    selector = "registry[red]name[/red]"
    lines = ["agent [red]warning", "task [/red]warning", "registry [bold]warning"]
    assert hosted_jobs._print_launch_summary(
        console,
        config,
        {"TOKEN": SECRET_PREFIX},
        [source],
        PreflightWarnings(
            agent_lines=[lines[0]], task_lines=[lines[1]], registry_lines=[lines[2]]
        ),
        {"us-east1-docker.pkg.dev": selector},
        organization,
    )
    output = console.export_text()
    for literal in [
        config.job_name,
        config.agents[0].name,
        source,
        organization,
        selector,
        *lines,
    ]:
        assert literal in output
    _assert_no_secret(output)


@pytest.mark.parametrize("dry_run", [False, True])
def test_launch_result_preserves_literal_dynamic_fields(monkeypatch, dry_run):
    from harbor.cli.config_validation import ValidationReport

    result = HostedSubmitResult(
        job_id=None if dry_run else UUID("11111111-1111-4111-8111-111111111111"),
        job_name="response[red]job[/red]",
        viewer_url="https://example.invalid/[bold]/[/red]",
        n_trials=1,
        owner_org="owner[bold]org[/bold]",
    )
    monkeypatch.setattr(
        hosted_jobs, "_gather_preflight_warnings", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "harbor.hosted.submit.submit_hosted_job", AsyncMock(return_value=result)
    )
    monkeypatch.setattr(
        "harbor.cli.config_validation.validate_job_config",
        AsyncMock(return_value=ValidationReport()),
    )
    config = HostedJobConfig(agents=[HostedAgentConfig(name="oracle")])
    console = _console()
    _launch(config, console, dry_run=dry_run)
    output = console.export_text()
    assert result.job_name in output
    if dry_run:
        assert result.owner_org in output
    else:
        assert result.viewer_url in output


def test_launch_error_preserves_literal_dynamic_fields(monkeypatch):
    detail = "Invalid task [red]task[/red]"
    monkeypatch.setattr(
        hosted_jobs, "_gather_preflight_warnings", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "harbor.hosted.submit.submit_hosted_job",
        AsyncMock(side_effect=RuntimeError(detail)),
    )
    console = _console()
    config = HostedJobConfig(agents=[HostedAgentConfig(name="oracle")])
    with pytest.raises(SystemExit) as exc:
        _launch(config, console)
    assert exc.value.code == 1
    assert detail in console.export_text()
