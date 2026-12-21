"""Unit tests for the Antigravity SDK agent."""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from harbor.agents.installed import antigravity_sdk_runner
from harbor.agents.installed.antigravity_sdk import AntigravitySDK
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext


@pytest.fixture
def temp_dir(tmp_path):
    return tmp_path


@pytest.fixture
def sdk_agent(tmp_path):
    return AntigravitySDK(logs_dir=tmp_path, model_name="gemini/gemini-2.5-flash")


@pytest.fixture
def sdk_context():
    return AgentContext(
        n_input_tokens=101, n_output_tokens=102, n_cache_tokens=103, cost_usd=9.5
    )


def _write_sdk_trajectory(logs_dir, payload):
    (logs_dir / "trajectory.json").write_text(json.dumps(payload), encoding="utf-8")


PROMPT = "total_prompt_tokens"
COMPLETION = "total_completion_tokens"
CACHED = "total_cached_tokens"
COST = "total_cost_usd"
BASE = {PROMPT: 100, COMPLETION: 20, CACHED: 40}
NAN, INF = float("nan"), float("inf")


class TestAntigravitySDKBaseUrlForwarding:
    """run() builds the runner env from scratch, so the base URL must be added.

    The SDK's Go harness reads GOOGLE_GEMINI_BASE_URL itself; if run() omits it
    the agent silently talks to Google instead of the configured host.
    """

    def _agent(self, temp_dir):
        return AntigravitySDK(logs_dir=temp_dir, model_name="google/gemini-3.5-flash")

    async def _run_env(self, agent):
        environment = AsyncMock()
        environment.default_user = "agent"
        with patch.object(agent, "exec_as_agent", AsyncMock()) as exec_as_agent:
            await agent.run("do the task", environment, AgentContext())
        assert exec_as_agent.call_args_list, "run() never launched the runner"
        return exec_as_agent.call_args_list[-1].kwargs["env"]

    @pytest.mark.asyncio
    async def test_base_url_reaches_the_runner(self, temp_dir, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://proxy.test/genai")

        env = await self._run_env(self._agent(temp_dir))

        assert env["GOOGLE_GEMINI_BASE_URL"] == "https://proxy.test/genai"

    @pytest.mark.asyncio
    async def test_extra_env_base_url_reaches_the_runner(self, temp_dir, monkeypatch):
        # _get_env also reads --ae, which os.environ alone would miss.
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.delenv("GOOGLE_GEMINI_BASE_URL", raising=False)
        agent = self._agent(temp_dir)
        agent._extra_env = {"GOOGLE_GEMINI_BASE_URL": "https://via-ae.test/genai"}

        env = await self._run_env(agent)

        assert env["GOOGLE_GEMINI_BASE_URL"] == "https://via-ae.test/genai"

    @pytest.mark.asyncio
    async def test_default_is_left_to_sdk(self, temp_dir, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.delenv("GOOGLE_GEMINI_BASE_URL", raising=False)

        env = await self._run_env(self._agent(temp_dir))

        assert "GOOGLE_GEMINI_BASE_URL" not in env

    @pytest.mark.asyncio
    async def test_absent_when_exported_empty(self, temp_dir, monkeypatch):
        # An exported-but-empty value means unset; forwarding "" would point
        # the harness at nothing.
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "")

        env = await self._run_env(self._agent(temp_dir))

        assert "GOOGLE_GEMINI_BASE_URL" not in env


class TestAntigravitySDKBaseUrlValidation:
    """The API key travels to this host, so the SDK applies the CLI's policy."""

    def _agent(self, temp_dir):
        return AntigravitySDK(logs_dir=temp_dir, model_name="google/gemini-3.5-flash")

    async def _run(self, agent):
        environment = AsyncMock()
        environment.default_user = "agent"
        with patch.object(agent, "exec_as_agent", AsyncMock()):
            await agent.run("do the task", environment, AgentContext())

    @pytest.mark.asyncio
    async def test_invalid_base_url_raises_without_echoing_it(
        self, temp_dir, monkeypatch
    ):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "not-a-url-secret")

        with pytest.raises(ValueError, match="GOOGLE_GEMINI_BASE_URL") as exc:
            await self._run(self._agent(temp_dir))

        assert "not-a-url-secret" not in str(exc.value)

    @pytest.mark.asyncio
    async def test_base_url_with_userinfo_raises(self, temp_dir, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv(
            "GOOGLE_GEMINI_BASE_URL", "https://user:pass@proxy.test/genai"
        )

        with pytest.raises(ValueError, match="GOOGLE_GEMINI_BASE_URL"):
            await self._run(self._agent(temp_dir))

    @pytest.mark.asyncio
    async def test_plain_http_rejected_by_default(self, temp_dir, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://host.docker.internal:8080")
        monkeypatch.delenv("HARBOR_ALLOW_INSECURE_MODEL_BASE_URL", raising=False)

        with pytest.raises(ValueError, match="HARBOR_ALLOW_INSECURE_MODEL_BASE_URL"):
            await self._run(self._agent(temp_dir))

    @pytest.mark.asyncio
    async def test_plain_http_allowed_with_optout(self, temp_dir, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://host.docker.internal:8080")
        monkeypatch.setenv("HARBOR_ALLOW_INSECURE_MODEL_BASE_URL", "true")

        environment = AsyncMock()
        environment.default_user = "agent"
        agent = self._agent(temp_dir)
        with patch.object(agent, "exec_as_agent", AsyncMock()) as exec_as_agent:
            await agent.run("do the task", environment, AgentContext())

        env = exec_as_agent.call_args_list[-1].kwargs["env"]
        assert env["GOOGLE_GEMINI_BASE_URL"] == "http://host.docker.internal:8080"


class TestAntigravitySDKConfigure:
    @pytest.mark.skipif(
        os.name == "nt" or shutil.which("bash") is None or shutil.which("uv") is None,
        reason="Runs the POSIX installer with uv",
    )
    @pytest.mark.parametrize("no_cache", [False, True])
    async def test_setup_preserves_python_for_later_skip_install(
        self, temp_dir, no_cache
    ):
        installed = temp_dir / "installed-agent"
        wheel = temp_dir / "google_antigravity-1.2.3-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr(
                "google_antigravity-1.2.3.dist-info/METADATA",
                "Metadata-Version: 2.1\nName: google-antigravity\nVersion: 1.2.3\n",
            )
            archive.writestr(
                "google_antigravity-1.2.3.dist-info/WHEEL",
                "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            archive.writestr("google_antigravity-1.2.3.dist-info/RECORD", "")
        # Exercise the real installer and runner offline with a tiny SDK wheel.
        env = {
            key: value for key, value in os.environ.items() if not key.startswith("UV_")
        }
        env.update(
            UV_CACHE_DIR=str(temp_dir / "uv cache"),
            UV_PYTHON=sys.executable,
            UV_OFFLINE="1",
            UV_NO_CONFIG="1",
            UV_NO_CACHE="1" if no_cache else "0",
        )
        environment = AsyncMock()
        environment.default_user = None

        async def upload(source_path, target_path):
            target = installed / Path(target_path).name
            if target.suffix == ".py":
                target.write_text(
                    re.sub(
                        r"# dependencies = \[.*?# \]",
                        '# dependencies = ["google-antigravity @ '
                        + (installed / wheel.name).as_uri()
                        + '"]',
                        Path(source_path).read_text(),
                        flags=re.DOTALL,
                    )
                )
            else:
                shutil.copyfile(source_path, target)

        async def execute(command, **kwargs):
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    command.replace("/installed-agent", shlex.quote(str(installed))),
                ],
                cwd=temp_dir,
                env={**env, **(kwargs.get("env") or {})},
                capture_output=True,
                text=True,
            )
            return ExecResult(
                return_code=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            )

        environment.upload_file.side_effect = upload
        environment.exec.side_effect = execute
        interpreter = None
        for attempt in range(2):
            agent = AntigravitySDK(
                logs_dir=temp_dir / f"logs-{attempt}",
                extra_env={"ANTIGRAVITY_SDK_WHEEL_PATH": str(wheel)},
            )
            await agent.setup(environment)
            recorded = (installed / "run_agent.python").read_text().strip()
            assert Path(recorded).is_file()
            if interpreter is not None:
                assert Path(recorded).samefile(interpreter)
                assert Path(recorded).parent.samefile(Path(interpreter).parent)
                assert (Path(recorded).parent / "preserved").read_text() == "keep"
            interpreter = recorded
            (Path(recorded).parent / "preserved").write_text("keep")
            result = subprocess.run(
                [recorded, "-c", "import sys; print(sys.version)"],
                capture_output=True,
                text=True,
                check=True,
            )
            assert result.stdout.strip() == sys.version
            assert agent.version() == "1.2.3"
            assert (
                agent.get_version_command()
                == "uv run --script /installed-agent/run_agent.py --version"
            )

        # A separate skip-install setup must work without resolving through uv,
        # even when the image disables caching or selects an unavailable Python.
        env["UV_PYTHON"] = str(temp_dir / "unavailable-python")
        baked_agent = AntigravitySDK(
            logs_dir=temp_dir / "baked-logs",
            skip_install=True,
            extra_env={"ANTIGRAVITY_SDK_WHEEL_PATH": ""},
        )
        await baked_agent.setup(environment)
        assert baked_agent.version() == "1.2.3"

    @pytest.mark.asyncio
    async def test_configure_leaves_the_installed_runner_alone(self, temp_dir):
        agent = AntigravitySDK(logs_dir=temp_dir)
        environment = AsyncMock()

        await agent.configure(environment)

        environment.upload_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_configure_uploads_without_installing_when_install_was_skipped(
        self, temp_dir
    ):
        agent = AntigravitySDK(logs_dir=temp_dir, skip_install=True)
        environment = AsyncMock()
        environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")

        await agent.configure(environment)

        targets = [
            call.kwargs["target_path"]
            for call in environment.upload_file.await_args_list
        ]
        assert targets == [
            "/installed-agent/run_agent.py",
        ]
        commands = [call.kwargs["command"] for call in environment.exec.await_args_list]
        assert commands == [
            "chmod -R 777 /installed-agent && chmod +x /installed-agent/run_agent.py"
        ]

    @pytest.mark.asyncio
    async def test_configure_uploads_the_wheel_the_runner_points_at(
        self, temp_dir, monkeypatch
    ):
        wheel = temp_dir / "google_antigravity-1.0-py3-none-any.whl"
        wheel.write_bytes(b"")
        monkeypatch.setenv("ANTIGRAVITY_SDK_WHEEL_PATH", str(wheel))
        agent = AntigravitySDK(logs_dir=temp_dir, skip_install=True)
        environment = AsyncMock()
        environment.exec.return_value = AsyncMock(return_code=0, stdout="", stderr="")

        await agent.configure(environment)

        targets = [
            call.kwargs["target_path"]
            for call in environment.upload_file.await_args_list
        ]
        assert targets == [
            f"/installed-agent/{wheel.name}",
            "/installed-agent/run_agent.py",
        ]
        runner = (temp_dir / "run_agent.py").read_text()
        assert f"google-antigravity @ file:///installed-agent/{wheel.name}" in runner


@pytest.mark.skipif(os.name == "nt", reason="Executes the POSIX runner command")
def test_baked_version_probe_uses_recorded_python_without_uv(temp_dir):
    agent = AntigravitySDK(logs_dir=temp_dir, skip_install=True)
    (temp_dir / "run_agent.py").write_text(
        Path(antigravity_sdk_runner.__file__).read_text()
    )
    metadata = temp_dir / "google_antigravity-1.2.3.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: google-antigravity\nVersion: 1.2.3\n"
    )
    env = {**os.environ, "PATH": "", "PYTHONPATH": str(temp_dir)}
    subprocess.run(
        [
            sys.executable,
            str(temp_dir / "run_agent.py"),
            "--version",
            "--record-python",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert (temp_dir / "run_agent.python").read_text().strip() == sys.executable
    result = subprocess.run(
        [
            "/bin/sh",
            "-c",
            agent.get_version_command().replace(
                "/installed-agent", shlex.quote(str(temp_dir))
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert agent.parse_version(result.stdout) == "1.2.3"


@pytest.mark.parametrize("skip_install", [False, True])
async def test_run_uses_uv_by_default_and_recorded_python_when_install_is_skipped(
    temp_dir, skip_install
):
    agent = AntigravitySDK(
        logs_dir=temp_dir,
        model_name="google/gemini-3.5-flash",
        skip_install=skip_install,
        extra_env={"GEMINI_API_KEY": "test-key"},
    )
    environment = AsyncMock()
    with patch.object(agent, "exec_as_agent", AsyncMock()) as execute:
        await agent.run("test", environment, AgentContext())
    command = execute.await_args.kwargs["command"]
    if skip_install:
        assert command.startswith(
            "IFS= read -r agent_python < /installed-agent/run_agent.python && "
            '"$agent_python" /installed-agent/run_agent.py'
        )
    else:
        assert command.startswith("uv run --script /installed-agent/run_agent.py ")


def test_parse_version_skips_the_uv_install_report(temp_dir):
    agent = AntigravitySDK(logs_dir=temp_dir)

    assert agent.parse_version("Installed 45 packages in 3.96s\n0.1.20\n") == "0.1.20"


@pytest.mark.parametrize(
    ("metrics", "expected"),
    [
        (
            {PROMPT: 2**80, COMPLETION: 2**81, CACHED: 2**79, COST: 2**100},
            (2**80, 2**81, 2**79, float(2**100)),
        ),
        (BASE, (100, 20, 40, 0.0000692)),
        ({PROMPT: 20}, (20, 102, 103, 0.000006)),
        ({COMPLETION: 7}, (101, 7, 103, 0.0000175)),
        ({CACHED: 3}, (101, 102, 3, 0.00000009)),
        ({PROMPT: 0, COMPLETION: 0, CACHED: 0}, (0, 0, 0, 0.0)),
        ({PROMPT: 10**400}, (10**400, 102, 103, 9.5)),
        ({COST: 0}, (101, 102, 103, 0.0)),
        ({}, (101, 102, 103, 9.5)),
        ({**BASE, COST: 0}, (100, 20, 40, 0.0000692)),
        ({**BASE, PROMPT: False}, (101, 20, 40, 0.0000512)),
        *[
            ({**BASE, field: bad, COST: 1.25}, expected)
            for field, expected in (
                (PROMPT, (101, 20, 40, 1.25)),
                (COMPLETION, (100, 102, 40, 1.25)),
                (CACHED, (100, 20, 103, 1.25)),
            )
            for bad in (True, False, -1, 1.0, 1.5, None, "12", NAN, INF, -INF)
        ],
        *[
            ({**BASE, COST: bad}, (100, 20, 40, 9.5))
            for bad in (None, True, False, -0.01, NAN, INF, -INF, "1.25", 10**400)
        ],
    ],
)
def test_sdk_metrics_validation_and_pricing(
    sdk_agent, sdk_context, tmp_path, metrics, expected
):
    _write_sdk_trajectory(tmp_path, {"final_metrics": metrics})

    sdk_agent.populate_context_post_run(sdk_context)

    assert (
        sdk_context.n_input_tokens,
        sdk_context.n_output_tokens,
        sdk_context.n_cache_tokens,
        sdk_context.cost_usd,
    ) == (*expected[:3], pytest.approx(expected[3]))
    assert isinstance(sdk_context.cost_usd, float)


def test_sdk_zero_cost_survives_unavailable_pricing(tmp_path, sdk_context):
    agent = AntigravitySDK(logs_dir=tmp_path, model_name="google/unpriced")
    _write_sdk_trajectory(tmp_path, {"final_metrics": {**BASE, COST: 0}})

    agent.populate_context_post_run(sdk_context)

    assert sdk_context.cost_usd == 0.0


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        *map(json.dumps, (None, [], "text", 1, True)),
        *[
            '{"final_metrics":' + json.dumps(value) + "}"
            for value in (None, [], "text", 1, True)
        ],
        '{"final_metrics":' + "[" * 2_000 + "0" + "]" * 2_000 + "}",
    ],
)
def test_sdk_bad_json_preserves_context(sdk_agent, sdk_context, tmp_path, raw):
    (tmp_path / "trajectory.json").write_text(raw, encoding="utf-8")
    before = sdk_context.model_dump()

    sdk_agent.populate_context_post_run(sdk_context)

    assert sdk_context.model_dump() == before


@pytest.mark.skipif(os.name == "nt", reason="Uses POSIX symlinks")
def test_sdk_contained_symlink_and_invalid_utf8(sdk_agent, sdk_context, tmp_path):
    actual = tmp_path / "nested" / "actual.json"
    actual.parent.mkdir()
    actual.write_bytes(
        b'{"note":"\xff","final_metrics":{"total_prompt_tokens":12,'
        b'"total_completion_tokens":4,"total_cached_tokens":2,'
        b'"total_cost_usd":0.25}}'
    )
    (tmp_path / "trajectory.json").symlink_to(actual.relative_to(tmp_path))

    sdk_agent.populate_context_post_run(sdk_context)

    assert (
        sdk_context.n_input_tokens,
        sdk_context.n_output_tokens,
        sdk_context.n_cache_tokens,
        sdk_context.cost_usd,
    ) == (12, 4, 2, 0.25)


@pytest.mark.skipif(os.name == "nt", reason="Uses POSIX paths")
@pytest.mark.parametrize("kind", ["relative", "absolute", "dangling", "directory"])
def test_sdk_rejects_unsafe_trajectory_paths(tmp_path, sdk_context, kind):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    trajectory = logs_dir / "trajectory.json"
    if kind == "directory":
        trajectory.mkdir()
    else:
        target = "missing.json"
        if kind != "dangling":
            outside = tmp_path / "trajectory.json"
            _write_sdk_trajectory(tmp_path, {"final_metrics": {PROMPT: 12, COST: 0.25}})
            target = outside if kind == "absolute" else "../trajectory.json"
        trajectory.symlink_to(target)
    before = sdk_context.model_dump()

    AntigravitySDK(logs_dir=logs_dir).populate_context_post_run(sdk_context)

    assert sdk_context.model_dump() == before


@pytest.mark.skipif(os.name == "nt", reason="Uses POSIX FIFOs and alarms")
def test_sdk_fifo_does_not_block(sdk_agent, sdk_context, tmp_path):
    os.mkfifo(tmp_path / "trajectory.json")

    def fail_on_blocking_read(signum, frame):
        raise AssertionError("FIFO trajectory blocked post-run processing")

    previous = signal.signal(signal.SIGALRM, fail_on_blocking_read)
    signal.alarm(2)
    before = sdk_context.model_dump()
    try:
        sdk_agent.populate_context_post_run(sdk_context)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)

    assert sdk_context.model_dump() == before


@pytest.mark.skipif(os.name == "nt", reason="Uses POSIX symlinks")
@pytest.mark.parametrize("contained", [False, True])
async def test_sdk_upload_runner_replaces_symlink(tmp_path, contained):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    old_target = (logs_dir if contained else tmp_path) / "old.py"
    old_target.write_bytes(b"keep original")
    local_copy = logs_dir / "run_agent.py"
    local_copy.symlink_to(old_target)
    environment = AsyncMock()
    uploaded = []

    async def upload(source_path, target_path):
        assert target_path == "/installed-agent/run_agent.py"
        uploaded.append(Path(source_path).read_bytes())

    environment.upload_file.side_effect = upload
    agent = AntigravitySDK(logs_dir=logs_dir)

    await agent._upload_runner(environment, None)

    expected = Path(antigravity_sdk_runner.__file__).read_bytes()
    assert uploaded == [expected]
    assert local_copy.read_bytes() == expected
    assert not local_copy.is_symlink()
    assert old_target.read_bytes() == b"keep original"
