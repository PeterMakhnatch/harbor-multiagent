"""Hardening tests for the public dspy.RLM agent contract."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from harbor.agents.dspy_rlm import DspyRlmAgent, EnvironmentToolBridge
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext

pytestmark = pytest.mark.unit


@pytest.fixture
def logs_dir(temp_dir):
    directory = temp_dir / "logs"
    directory.mkdir()
    return directory


@pytest.fixture
def mock_env():
    environment = AsyncMock()
    environment.exec.return_value = ExecResult(return_code=0, stdout="", stderr=None)
    environment.is_mounted = False
    return environment


@pytest.fixture
def bridge(mock_env):
    instance = EnvironmentToolBridge.__new__(EnvironmentToolBridge)
    instance._env = mock_env
    instance._loop = None
    instance._cwd = "/testbed"
    instance._timeout_sec = 10
    return instance


def _exec_result(stdout="", stderr=None, return_code=0):
    return ExecResult(stdout=stdout, stderr=stderr, return_code=return_code)


def _patch_exec(bridge, result=None):
    bridge._exec = MagicMock(return_value=result or _exec_result())


def _make_mock_prediction(solution="fixed the bug", trajectory=None):
    prediction = MagicMock()
    prediction.keys.return_value = ["solution"]
    prediction.__getitem__ = lambda self, key: solution if key == "solution" else None
    prediction.trajectory = trajectory or [
        {"reasoning": "analyzing", "code": "read_file('main.py')", "output": "..."},
        {"reasoning": "fixing", "code": "write_file('main.py', '...')", "output": "ok"},
    ]
    prediction.final_reasoning = "Bug was in line 42"
    prediction.get_lm_usage.return_value = {
        "openai/gpt-4o-mini": {"input_tokens": 1500, "output_tokens": 300}
    }
    return prediction


def _make_mock_dspy():
    mock_dspy = MagicMock()
    mock_dspy.__version__ = "2.6.0"
    mock_lm = MagicMock()
    mock_lm.history = [{"cost": 0.005}, {"cost": 0.003}]
    mock_dspy.LM.return_value = mock_lm
    mock_rlm = MagicMock()
    mock_rlm.return_value = _make_mock_prediction()
    mock_dspy.RLM.return_value = mock_rlm
    mock_dspy.configure = MagicMock()
    return mock_dspy


async def _run_agent(agent, mock_env, mock_dspy=None, instruction="Fix"):
    mock_dspy = mock_dspy or _make_mock_dspy()
    mock_env.exec.return_value = _exec_result(stdout="./main.py")
    context = AgentContext()
    with patch("harbor.agents.dspy_rlm._require_dspy", return_value=mock_dspy):
        await agent.run(instruction, mock_env, context)
    return context, mock_dspy


@pytest.mark.parametrize("field", ["model_name", "sub_model_name"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        " openai/gpt-4o-mini",
        "openai/gpt-4o-mini ",
        "\topenai/gpt-4o-mini",
        "openai/gpt-4o-mini\n",
        "openai/gpt\x00-4o-mini",
        "openai/gpt\x1b-4o-mini",
        "openai/gpt\x7f-4o-mini",
        42,
    ],
)
def test_model_names_reject_empty_non_text_whitespace_and_controls(
    logs_dir, field, value
):
    with pytest.raises(ValueError):
        DspyRlmAgent(logs_dir=logs_dir, **{field: value})


def test_none_model_names_remain_valid(logs_dir):
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name=None, sub_model_name=None)
    assert agent.model_name is None
    assert agent.options.sub_model_name is None


@pytest.mark.parametrize("field", ["model_name", "sub_model_name"])
@pytest.mark.parametrize(
    "slug",
    [
        "azure/mistral-large-latest",
        "openrouter/anthropic/claude-sonnet-4:free",
        "gemini/gemini-2.5-pro",
        "bedrock/anthropic/claude-v2:0",
        "hosted_vllm/mistralai/Mistral-7B-Instruct-v0.3",
        "custom/model_with.version:tag",
    ],
)
def test_valid_model_slugs_are_preserved_verbatim(logs_dir, field, slug):
    agent = DspyRlmAgent(logs_dir=logs_dir, **{field: slug})
    actual = agent.model_name if field == "model_name" else agent.options.sub_model_name
    assert actual == slug


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        " ",
        "example.com/v1",
        "/relative/v1",
        "ftp://example.com/v1",
        "https://",
        "https:///v1",
        "https://example.com:invalid/v1",
        "https://example.com:65536/v1",
        "https://exa mple.com/v1",
        " https://example.com/v1",
        "https://example.com/v1 ",
        "https://example.com/\npath",
        "https://example.com/\x00path",
        "https://user@example.com/v1",
        "https://user:password@example.com/v1",
        42,
    ],
)
def test_base_url_rejects_malformed_values_without_echoing_raw_url(logs_dir, base_url):
    with pytest.raises(ValueError) as exc_info:
        DspyRlmAgent(logs_dir=logs_dir, base_url=base_url)
    if isinstance(base_url, str) and base_url.strip():
        assert base_url not in str(exc_info.value)


def test_base_url_credentials_never_appear_in_validation_error(logs_dir):
    base_url = "https://user:base-url-secret@example.com/v1"
    with pytest.raises(ValueError) as exc_info:
        DspyRlmAgent(logs_dir=logs_dir, base_url=base_url)
    message = str(exc_info.value)
    assert base_url not in message
    assert "base-url-secret" not in message
    assert "user:base-url-secret" not in message


@pytest.mark.parametrize(
    "base_url",
    [
        None,
        "http://localhost:8080/v1",
        "https://api.example.com/v1",
        "https://api.example.com:65535/v1?api_version=1",
        "https://[::1]:8443/v1",
    ],
)
def test_valid_base_urls_remain_compatible(logs_dir, base_url):
    agent = DspyRlmAgent(logs_dir=logs_dir, base_url=base_url)
    assert agent.options.base_url == base_url


@pytest.mark.parametrize(
    "option",
    ["max_iterations", "max_llm_calls", "max_output_chars", "tool_timeout_sec"],
)
@pytest.mark.parametrize("value", [True, False, 0, -1, float("nan"), float("inf"), 1.5])
def test_numeric_options_reject_bool_non_finite_and_non_positive_values(
    logs_dir, option, value
):
    with pytest.raises(ValueError):
        DspyRlmAgent(logs_dir=logs_dir, model_name=None, **{option: value})


def test_positive_integer_strings_follow_pydantic_option_conventions(logs_dir):
    options = [
        "max_iterations",
        "max_llm_calls",
        "max_output_chars",
        "tool_timeout_sec",
    ]
    agent = DspyRlmAgent(
        logs_dir=logs_dir,
        model_name=None,
        **{option: "7" for option in options},
    )
    assert [getattr(agent.options, option) for option in options] == [7, 7, 7, 7]


@pytest.mark.parametrize("value", [True, False, 0, -1, float("nan"), float("inf"), 1.5])
def test_direct_bridge_timeout_uses_the_same_numeric_contract(mock_env, value):
    with pytest.raises(ValueError):
        EnvironmentToolBridge(
            environment=mock_env,
            loop=MagicMock(),
            timeout_sec=value,
        )


def test_direct_bridge_accepts_a_positive_integer_timeout(mock_env):
    bridge = EnvironmentToolBridge(
        environment=mock_env, loop=MagicMock(), timeout_sec=7
    )
    assert bridge._timeout_sec == 7


@pytest.mark.parametrize(
    "working_dir", ["/work\x00dir", "/work\ndir", "/work\rdir", "/work\tdir"]
)
def test_working_dir_rejects_nul_and_line_controls(logs_dir, working_dir):
    with pytest.raises(ValueError):
        DspyRlmAgent(logs_dir=logs_dir, working_dir=working_dir)


@pytest.mark.parametrize(
    "signature",
    [
        "instruction,\x00 file_tree -> solution",
        "instruction,\n file_tree -> solution",
        "instruction,\r file_tree -> solution",
        "instruction,\t file_tree -> solution",
        "instruction,\x1b file_tree -> solution",
    ],
)
def test_signature_rejects_nul_and_line_controls(logs_dir, signature):
    with pytest.raises(ValueError):
        DspyRlmAgent(logs_dir=logs_dir, signature=signature)


def test_signature_preserves_normal_whitespace(logs_dir):
    signature = "  context ,  question  ->  answer  "
    agent = DspyRlmAgent(logs_dir=logs_dir, signature=signature)
    assert agent.options.signature == signature
    assert agent._build_rlm_input_kwargs("Solve", "./main.py") == {
        "context": "Solve",
        "question": "./main.py",
    }


@pytest.mark.parametrize(
    "tool_name,args",
    [
        ("exec_command", ("echo \x00bad",)),
        ("exec_command", ("true", "/tmp/\x00bad")),
        ("read_file", ("/tmp/\x00bad",)),
        ("write_file", ("/tmp/\x00bad", "content")),
        ("write_file", ("/tmp/file", "content\x00bad")),
        ("list_directory", ("/tmp/\x00bad",)),
        ("find_files", ("*.py\x00bad", ".")),
        ("find_files", ("*.py", "/tmp/\x00bad")),
        ("search_content", ("needle\x00bad", ".", "*.py")),
        ("search_content", ("needle", "/tmp/\x00bad", "*.py")),
        ("search_content", ("needle", ".", "*.py\x00bad")),
        ("apply_patch", ("--- a/file\n+++ b/file\n\x00bad",)),
    ],
)
def test_every_environment_tool_string_input_rejects_nul(bridge, tool_name, args):
    _patch_exec(bridge)
    with pytest.raises(ValueError):
        getattr(bridge, tool_name)(*args)
    bridge._exec.assert_not_called()


@pytest.mark.parametrize("control", ["\n", "\r", "\t", "\x1b"])
@pytest.mark.parametrize(
    "tool_name,args",
    [
        ("exec_command", ("true", "/tmp/{control}bad")),
        ("read_file", ("/tmp/{control}bad",)),
        ("write_file", ("/tmp/{control}bad", "content")),
        ("list_directory", ("/tmp/{control}bad",)),
        ("find_files", ("*.py", "/tmp/{control}bad")),
        ("search_content", ("needle", "/tmp/{control}bad", "*.py")),
    ],
)
def test_path_and_cwd_inputs_reject_unsafe_controls(bridge, tool_name, args, control):
    _patch_exec(bridge)
    resolved_args = tuple(arg.replace("{control}", control) for arg in args)
    with pytest.raises(ValueError):
        getattr(bridge, tool_name)(*resolved_args)
    bridge._exec.assert_not_called()


def test_multiline_shell_commands_are_forwarded_unchanged(bridge):
    _patch_exec(bridge, _exec_result(stdout="ok"))
    command = "printf 'first\\nsecond\\n'\nprintf '\\tlast\\n'"
    assert bridge.exec_command(command) == "ok"
    bridge._exec.assert_called_once_with(command, None)


def test_multiline_file_content_is_forwarded_unchanged(bridge):
    _patch_exec(bridge)
    content = "first line\n\tsecond line\r\nthird line\n"
    assert bridge.write_file("/tmp/multiline.txt", content) == "ok"
    command = bridge._exec.call_args.args[0]
    assert content in command
    assert "/tmp/multiline.txt" in command


def test_multiline_patch_is_forwarded_unchanged(bridge):
    _patch_exec(bridge, _exec_result(stdout="patched"))
    patch_text = "--- a/main.py\n+++ b/main.py\n@@ -1 +1 @@\n-old\n+new\n\t\n"
    assert bridge.apply_patch(patch_text) == "patched"
    command = bridge._exec.call_args.args[0]
    assert patch_text in command
    assert "patch -p1 --no-backup-if-mismatch" in command


class _LlmFailure(RuntimeError):
    pass


@pytest.mark.parametrize("failure_stage", ["lm", "rlm"])
async def test_llm_and_rlm_errors_redact_secrets_and_preserve_type(
    logs_dir, mock_env, failure_stage
):
    env_secret = "resolved-env-secret"
    secrets = [
        env_secret,
        "sk-live-example",
        "tok-live-example",
        "pw-live-example",
        "bearer-live-example",
    ]
    message = (
        "upstream request failed; api_key=sk-live-example "
        "token=tok-live-example password=pw-live-example "
        "Authorization: Bearer bearer-live-example resolved-env-secret"
    )
    mock_dspy = _make_mock_dspy()
    if failure_stage == "lm":
        mock_dspy.LM.side_effect = _LlmFailure(message)
    else:
        mock_dspy.RLM.return_value.side_effect = _LlmFailure(message)
    agent = DspyRlmAgent(
        logs_dir=logs_dir,
        model_name="openai/gpt-4o-mini",
        extra_env={"OPENAI_API_KEY": env_secret},
    )
    mock_env.exec.return_value = _exec_result(stdout="./main.py")

    with (
        patch("harbor.agents.dspy_rlm._require_dspy", return_value=mock_dspy),
        pytest.raises(_LlmFailure) as exc_info,
    ):
        await agent.run("Fix", mock_env, AgentContext())

    assert type(exc_info.value) is _LlmFailure
    sanitized = str(exc_info.value)
    assert "upstream request failed" in sanitized
    for secret in secrets:
        assert secret not in sanitized


async def test_rlm_cancellation_is_not_wrapped_or_suppressed(logs_dir, mock_env):
    mock_dspy = _make_mock_dspy()
    mock_dspy.RLM.return_value.side_effect = asyncio.CancelledError("stop")
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")
    mock_env.exec.return_value = _exec_result(stdout="./main.py")

    with (
        patch("harbor.agents.dspy_rlm._require_dspy", return_value=mock_dspy),
        pytest.raises(asyncio.CancelledError, match="stop"),
    ):
        await agent.run("Fix", mock_env, AgentContext())


async def test_malformed_prediction_fields_fall_back_to_text_logs(logs_dir, mock_env):
    class MalformedPrediction:
        trajectory = None
        final_reasoning = None

        def keys(self):
            return None

        def get_lm_usage(self):
            return {}

        def __str__(self):
            return "malformed prediction fallback"

    mock_dspy = _make_mock_dspy()
    mock_dspy.RLM.return_value.return_value = MalformedPrediction()
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")
    await _run_agent(agent, mock_env, mock_dspy)
    solution = (logs_dir / "rlm" / "solution.txt").read_text(encoding="utf-8")
    assert solution == "malformed prediction fallback"


async def test_malformed_trajectory_does_not_break_context_cleanup(logs_dir, mock_env):
    mock_dspy = _make_mock_dspy()
    mock_dspy.RLM.return_value.return_value = _make_mock_prediction(trajectory=42)
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")
    context, _ = await _run_agent(agent, mock_env, mock_dspy)

    assert context.n_input_tokens == 1500
    assert context.n_output_tokens == 300
    assert not context.metadata or "rlm_trajectory_steps" not in context.metadata
    assert (logs_dir / "rlm" / "solution.txt").is_file()
    trajectory_path = logs_dir / "rlm" / "trajectory.json"
    if trajectory_path.exists():
        assert json.loads(trajectory_path.read_text(encoding="utf-8")) == 42


async def test_malformed_environment_tree_result_uses_empty_placeholder(
    logs_dir, mock_env
):
    mock_dspy = _make_mock_dspy()
    mock_env.exec.return_value = None
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")

    with patch("harbor.agents.dspy_rlm._require_dspy", return_value=mock_dspy):
        await agent.run("Fix", mock_env, AgentContext())

    call_kwargs = mock_dspy.RLM.return_value.call_args.kwargs
    assert call_kwargs["file_tree"] == "(empty)"
    assert (logs_dir / "rlm" / "solution.txt").is_file()


async def test_invalid_usage_values_are_ignored_without_losing_valid_totals(
    logs_dir, mock_env
):
    mock_dspy = _make_mock_dspy()
    prediction = _make_mock_prediction()
    prediction.get_lm_usage.return_value = {
        "main": {"input_tokens": 100, "output_tokens": 40},
        "sub": {"input_tokens": 25, "output_tokens": 10},
        "bool": {"input_tokens": True, "output_tokens": False},
        "negative": {"input_tokens": -500, "output_tokens": -20},
        "nan": {"input_tokens": float("nan"), "output_tokens": float("nan")},
        "infinite": {
            "input_tokens": float("inf"),
            "output_tokens": float("-inf"),
        },
        "text": {"input_tokens": "bad", "output_tokens": object()},
        "missing": None,
    }
    mock_dspy.RLM.return_value.return_value = prediction
    mock_dspy.LM.return_value.history = [
        {"cost": 0.005},
        {"cost": 0.003},
        {"cost": True},
        {"cost": -100},
        {"cost": float("nan")},
        {"cost": float("inf")},
        {"cost": "bad"},
        {"cost": object()},
        {"cost": None},
        {},
        None,
    ]
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")

    context, _ = await _run_agent(agent, mock_env, mock_dspy)

    assert context.n_input_tokens == 125
    assert context.n_output_tokens == 50
    assert context.cost_usd == pytest.approx(0.008)


async def test_cyclic_non_native_trajectory_and_utf8_logs_remain_valid_json(
    logs_dir, mock_env
):
    trajectory = [
        {
            "step": 1,
            "reasoning": "analyse café",
            "payload": Path("/tmp/naïve.py"),
        }
    ]
    trajectory[0]["cycle"] = trajectory
    prediction = _make_mock_prediction(solution="réparé 🐍", trajectory=trajectory)
    prediction.final_reasoning = "terminé — café"
    mock_dspy = _make_mock_dspy()
    mock_dspy.RLM.return_value.return_value = prediction
    agent = DspyRlmAgent(logs_dir=logs_dir, model_name="openai/gpt-4o-mini")

    await _run_agent(agent, mock_env, mock_dspy)

    rlm_dir = logs_dir / "rlm"
    assert (rlm_dir / "solution.txt").read_bytes().decode("utf-8") == "réparé 🐍"
    assert (rlm_dir / "final_reasoning.txt").read_bytes().decode(
        "utf-8"
    ) == "terminé — café"
    raw_trajectory = (rlm_dir / "trajectory.json").read_bytes().decode("utf-8")
    saved = json.loads(raw_trajectory)
    assert isinstance(saved, list)
    assert saved[0]["step"] == 1
    assert saved[0]["reasoning"] == "analyse café"
    assert saved[0]["payload"] == "/tmp/naïve.py"
    assert "cycle" in saved[0]
