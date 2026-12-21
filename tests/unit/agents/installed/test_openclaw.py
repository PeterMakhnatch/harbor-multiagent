"""Unit tests for OpenClaw installed agent ATIF mapping."""

import json
from pathlib import Path

import pytest

from harbor.agents.agent_auth_resolution import resolved_agent_model_config
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.openclaw import (
    OPENCLAW_AGENT_SETUP_TIMEOUT_SEC,
    OpenClaw,
    openclaw_session_jsonl_to_atif_steps,
)
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.trial.config import AgentConfig


@pytest.fixture
def agent(tmp_path: Path) -> OpenClaw:
    return OpenClaw(
        logs_dir=tmp_path,
        model_name="anthropic/claude-sonnet-4-20250514",
    )


def test_name(agent: OpenClaw) -> None:
    assert agent.name() == AgentName.OPENCLAW.value


def test_setup_cli_is_non_interactive() -> None:
    """Newer OpenClaw requires a TTY for bare setup; Harbor trials are headless."""
    assert "--baseline" in OpenClaw._SETUP_CLI
    assert "--workspace" in OpenClaw._SETUP_CLI


@pytest.mark.parametrize("option", ["reasoning_effort", "thinking"])
def test_reasoning_effort_compiles_native_thinking_flag(tmp_path, option):
    agent = OpenClaw(logs_dir=tmp_path, **{option: "high"})
    assert "--thinking high" in agent.build_cli_flags()


def test_load_json_object_trailing_noise(agent: OpenClaw) -> None:
    raw = 'prefix noise\n{"payloads": [], "meta": {}}\n'
    parsed = agent._load_json_object(raw)
    assert parsed == {"payloads": [], "meta": {}}


def test_load_json_object_stale_brace_before_envelope(agent: OpenClaw) -> None:
    """A ``{`` inside log lines must not hide the trailing CLI envelope."""
    raw = (
        '[tools] raw_params={"path": "/x"}\n'
        '{"payloads": [{"text": "ok"}], "meta": {"agentMeta": {"sessionId": "s"}}}\n'
    )
    parsed = agent._load_json_object(raw)
    assert parsed is not None
    assert parsed["meta"]["agentMeta"]["sessionId"] == "s"


def test_convert_envelope_basic(agent: OpenClaw) -> None:
    envelope = {
        "payloads": [
            {"text": "hello", "isReasoning": False},
            {"text": "think", "isReasoning": True},
        ],
        "meta": {
            "agentMeta": {
                "sessionId": "sess-abc",
                "usage": {"input": 10, "output": 5, "cacheRead": 2},
            },
        },
    }
    traj = agent._convert_envelope_to_trajectory(envelope, "do the thing")
    assert traj is not None
    assert traj.session_id == "sess-abc"
    assert len(traj.steps) == 2
    assert traj.steps[0].source == "user"
    assert traj.steps[0].message == "do the thing"
    assert traj.steps[1].source == "agent"
    assert traj.steps[1].message == "hello"
    assert traj.steps[1].reasoning_content == "think"
    assert traj.final_metrics is not None
    assert traj.final_metrics.total_prompt_tokens == 12
    assert traj.final_metrics.total_completion_tokens == 5
    assert traj.final_metrics.total_cached_tokens == 2


def test_populate_context_writes_trajectory(agent: OpenClaw) -> None:
    payload = {
        "payloads": [{"text": "ok"}],
        "meta": {"agentMeta": {"sessionId": "s1", "usage": {}}},
    }
    (agent.logs_dir / "openclaw.txt").write_text(json.dumps(payload, indent=2))
    (agent.logs_dir / "instruction.txt").write_text("task text")

    ctx = AgentContext()
    agent.populate_context_post_run(ctx)

    traj_path = agent.logs_dir / "trajectory.json"
    assert traj_path.is_file()
    out = json.loads(traj_path.read_text())
    assert out["session_id"] == "s1"
    assert len(out["steps"]) == 2
    assert out["steps"][0]["message"] == "task text"


def test_compose_config_patch_mcp(agent: OpenClaw, tmp_path: Path) -> None:
    from harbor.models.task.config import MCPServerConfig

    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        mcp_servers=[
            MCPServerConfig(
                name="demo",
                transport="stdio",
                command="mcp",
                args=["--stdio"],
            ),
        ],
        openclaw_config={"agents": {"defaults": {"verboseDefault": "off"}}},
    )
    cfg = a._build_full_openclaw_config()
    assert cfg["agents"]["defaults"]["verboseDefault"] == "off"
    assert cfg["mcp"]["servers"]["demo"]["command"] == "mcp"
    assert cfg["mcp"]["servers"]["demo"]["args"] == ["--stdio"]


def test_provider_base_url_from_env_in_uploaded_config(tmp_path: Path) -> None:
    """``<PROVIDER>_BASE_URL`` env var is merged into ``models.providers.<provider>``."""
    inference = "https://proxy.example.com/v1"
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        extra_env={"OPENAI_BASE_URL": inference},
    )
    cfg = a._build_full_openclaw_config()
    assert cfg["models"]["providers"]["openai"]["baseUrl"] == inference
    openai_models = cfg["models"]["providers"]["openai"]["models"]
    assert isinstance(openai_models, list)
    assert len(openai_models) == 1
    assert openai_models[0]["id"] == "gpt-4.1"


@pytest.mark.parametrize(
    ("model_api_format", "api"),
    [
        (None, None),
        ("openai_responses", "openai-responses"),
        ("openai_chat_completions", "openai-completions"),
    ],
)
def test_api_format_selects_the_openclaw_provider_api(
    tmp_path: Path, model_api_format: str | None, api: str | None
) -> None:
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        model_api_format=model_api_format,
        extra_env={
            "OPENAI_API_KEY": "key",
            "OPENAI_BASE_URL": "https://proxy.example.com/v1",
        },
    )
    provider = a._build_full_openclaw_config()["models"]["providers"]["openai"]
    assert provider.get("api") == api


@pytest.mark.parametrize(
    ("skip_model_parsing", "error"),
    [(False, "with a base URL"), (True, "provider/model route")],
)
def test_api_format_that_openclaw_cannot_apply_is_rejected(
    tmp_path: Path, skip_model_parsing: bool, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        OpenClaw(
            logs_dir=tmp_path,
            model_name="openai/gpt-4.1",
            skip_model_parsing=skip_model_parsing,
            model_api_format="openai_responses",
            extra_env={"OPENAI_API_KEY": "key"},
        ).model_connection


@pytest.mark.parametrize(
    ("model_api_format", "api"),
    [(None, "anthropic-messages"), ("openai_responses", "openai-responses")],
)
def test_explicit_api_format_overrides_openclaw_config_api(
    tmp_path: Path, model_api_format: str | None, api: str
) -> None:
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        model_api_format=model_api_format,
        openclaw_config={
            "models": {"providers": {"openai": {"api": "anthropic-messages"}}}
        },
        extra_env={
            "OPENAI_API_KEY": "key",
            "OPENAI_BASE_URL": "https://proxy.example.com/v1",
        },
    )
    provider = a._build_full_openclaw_config()["models"]["providers"]["openai"]
    assert provider["api"] == api


def test_provider_baseurl_only_gets_models_array(tmp_path: Path) -> None:
    """User YAML may set only ``baseUrl``; OpenClaw requires a ``models`` array."""
    custom = "https://example.com/v1"
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        openclaw_config={
            "models": {"providers": {"openai": {"baseUrl": custom}}},
        },
    )
    cfg = a._build_full_openclaw_config()
    assert cfg["models"]["providers"]["openai"]["baseUrl"] == custom
    assert isinstance(cfg["models"]["providers"]["openai"]["models"], list)
    assert len(cfg["models"]["providers"]["openai"]["models"]) == 1
    assert cfg["models"]["providers"]["openai"]["models"][0]["id"] == "gpt-4.1"


def test_factory_openclaw_default_install_timeout_when_override_unset(
    tmp_path: Path,
) -> None:
    cfg = AgentConfig(name=AgentName.OPENCLAW.value, model_name="openai/gpt-4.1")
    assert cfg.override_setup_timeout_sec is None
    agent = AgentFactory.create_agent_from_config(cfg, logs_dir=tmp_path)
    assert isinstance(agent, OpenClaw)
    assert cfg.override_setup_timeout_sec is None
    assert agent._install_exec_timeout_sec == int(OPENCLAW_AGENT_SETUP_TIMEOUT_SEC)


def test_factory_leaves_explicit_setup_timeout_unchanged(tmp_path: Path) -> None:
    cfg = AgentConfig(
        name=AgentName.OPENCLAW.value,
        model_name="openai/gpt-4.1",
        override_setup_timeout_sec=123.0,
    )
    AgentFactory.create_agent_from_config(cfg, logs_dir=tmp_path)
    assert cfg.override_setup_timeout_sec == 123.0


def test_supported_providers(tmp_path: Path) -> None:
    a = OpenClaw(logs_dir=tmp_path, model_name="openai/gpt-4.1")
    assert a._SUPPORTED_PROVIDERS == frozenset(
        {"anthropic", "google", "nvidia", "openai", "openrouter"}
    )


@pytest.mark.parametrize(
    ("model_name", "expected"),
    [
        ("gpt-4.1", ("openai", "gpt-4.1")),
        ("openai/gpt-4.1", ("openai", "gpt-4.1")),
        (
            "anthropic/claude-sonnet-4-20250514",
            ("anthropic", "claude-sonnet-4-20250514"),
        ),
        (
            "openrouter/anthropic/claude-sonnet-4",
            ("openrouter", "anthropic/claude-sonnet-4"),
        ),
        ("gemini/gemini-2.5-pro", ("google", "gemini-2.5-pro")),
        ("google/gemini-3.8-flash", ("google", "gemini-3.8-flash")),
    ],
)
def test_parse_model_name_prefers_litellm_then_falls_back_to_supported_prefix(
    model_name: str, expected: tuple[str | None, str]
) -> None:
    assert OpenClaw._parse_model_name_for_connection(model_name) == expected
    assert OpenClaw._parse_model_name_for_connection(
        model_name, skip_model_parsing=True
    ) == ("harbor-skip-parsing", model_name)


@pytest.mark.parametrize(
    "model_name",
    [
        "gemini/gemini-2.5-pro",
        "google/gemini-3-flash-preview",
        "google/gemini-3.1-pro-preview",
    ],
)
def test_gemini_models_use_the_google_provider_with_the_base_url_as_given(
    tmp_path: Path, model_name: str
) -> None:
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name=model_name,
        extra_env={
            "GOOGLE_API_KEY": "key",
            "GOOGLE_BASE_URL": "https://proxy.example.com/gemini",
        },
    )
    cfg = a._build_full_openclaw_config()
    google_prov = cfg["models"]["providers"]["google"]
    assert a._model_provider() == "google"
    assert google_prov["baseUrl"] == "https://proxy.example.com/gemini"
    assert "api" not in google_prov
    assert google_prov["models"] == [
        {"id": model_name.split("/", 1)[1], "name": model_name.split("/", 1)[1]}
    ]


@pytest.mark.parametrize(
    ("key_var", "url_var"),
    [
        ("GEMINI_API_KEY", "GOOGLE_BASE_URL"),
        ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_BASE"),
        ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL"),
    ],
)
def test_google_provider_accepts_gemini_env_aliases(
    tmp_path: Path, key_var: str, url_var: str
) -> None:
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="google/gemini-3-flash-preview",
        extra_env={
            key_var: "proxy-token",
            url_var: "https://proxy.example.com/genai",
        },
    )
    assert dict(a.model_connection.env) == {"GOOGLE_API_KEY": "proxy-token"}
    google_prov = a._build_full_openclaw_config()["models"]["providers"]["google"]
    assert google_prov["baseUrl"] == "https://proxy.example.com/genai"
    assert "api" not in google_prov
    assert google_prov["apiKey"] == "${GOOGLE_API_KEY}"


def test_google_provider_leaves_api_to_openclaw_unless_explicitly_set(
    tmp_path: Path,
) -> None:
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    report = resolved_agent_model_config(
        AgentConfig(
            name="openclaw",
            model_name="google/gemini-3.8-flash",
            base_url=base_url,
            env={"GOOGLE_API_KEY": "test-key"},
        )
    )
    default_agent = OpenClaw(
        logs_dir=tmp_path,
        model_name="google/gemini-3.8-flash",
        base_url=base_url,
        extra_env={"GOOGLE_API_KEY": "test-key"},
    )
    default_prov = default_agent._build_full_openclaw_config()["models"]["providers"][
        "google"
    ]
    assert report["resolved_base_url"] == base_url
    assert report["model_api_format"] is None
    assert report["api_format_source"] == "unknown"
    assert default_prov["baseUrl"] == base_url
    assert "api" not in default_prov

    native = OpenClaw(
        logs_dir=tmp_path,
        model_name="google/gemini-3.8-flash",
        openclaw_config={
            "models": {"providers": {"google": {"api": "google-interactions"}}}
        },
        extra_env={
            "GOOGLE_API_KEY": "key",
            "GOOGLE_BASE_URL": "https://proxy.example.com/genai",
        },
    )
    assert (
        native._build_full_openclaw_config()["models"]["providers"]["google"]["api"]
        == "google-interactions"
    )

    compat = OpenClaw(
        logs_dir=tmp_path,
        model_name="google/gemini-3-flash-preview",
        model_api_format="openai_chat_completions",
        extra_env={
            "GOOGLE_API_KEY": "key",
            "GOOGLE_BASE_URL": "https://proxy.example.com/v1",
        },
    )
    assert (
        compat._build_full_openclaw_config()["models"]["providers"]["google"]["api"]
        == "openai-completions"
    )


def test_provider_env_keys_convention(tmp_path: Path) -> None:
    """Supported providers derive env vars from the ``<PROVIDER>_*`` convention."""
    a = OpenClaw(logs_dir=tmp_path, model_name="openai/gpt-4.1")
    assert a._provider_env_keys("openai") == ("OPENAI_API_KEY", "OPENAI_BASE_URL")
    assert a._provider_env_keys("anthropic") == (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
    )
    assert a._provider_env_keys("google") == ("GOOGLE_API_KEY", "GOOGLE_BASE_URL")
    assert a._provider_env_keys("nvidia") == ("NVIDIA_API_KEY", "NVIDIA_BASE_URL")


def test_validate_provider_accepts_supported(tmp_path: Path) -> None:
    a = OpenClaw(logs_dir=tmp_path, model_name="openai/gpt-4.1")
    for provider in ("anthropic", "google", "nvidia", "openai", "openrouter"):
        a._validate_provider(provider)


def test_validate_provider_rejects_unsupported(tmp_path: Path) -> None:
    a = OpenClaw(logs_dir=tmp_path, model_name="openai/gpt-4.1")
    with pytest.raises(ValueError, match="Unsupported provider 'xai'"):
        a._validate_provider("xai")
    with pytest.raises(ValueError, match="Unsupported provider 'openai-typo'"):
        a._validate_provider("openai-typo")


def test_subclass_can_add_supported_provider(tmp_path: Path) -> None:
    """Adding a new provider is a one-line subclass override."""

    class CustomOpenClaw(OpenClaw):
        _SUPPORTED_PROVIDERS = OpenClaw._SUPPORTED_PROVIDERS | {"deepseek"}

    a = CustomOpenClaw(logs_dir=tmp_path, model_name="deepseek/deepseek-chat")
    a._validate_provider("deepseek")
    assert a._provider_env_keys("deepseek") == (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
    )


def test_scoped_provider_base_url_overrides_native_config(tmp_path: Path) -> None:
    """Scoped provider URL precedes the native config URL."""
    custom = "https://example.com/v1"
    a = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        extra_env={"OPENAI_BASE_URL": "https://proxy.example.com/v1"},
        openclaw_config={
            "models": {"providers": {"openai": {"baseUrl": custom}}},
        },
    )
    cfg = a._build_full_openclaw_config()
    assert (
        cfg["models"]["providers"]["openai"]["baseUrl"]
        == "https://proxy.example.com/v1"
    )
    openai_models = cfg["models"]["providers"]["openai"]["models"]
    assert isinstance(openai_models, list)
    assert len(openai_models) == 1
    assert openai_models[0]["id"] == "gpt-4.1"


def test_openclaw_session_jsonl_to_atif_steps_minimal(tmp_path: Path) -> None:
    session = tmp_path / "openclaw.session.jsonl"
    session.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": "hi"}],
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": "2026-01-01T00:00:01Z",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "text", "text": "hello "},
                                {
                                    "type": "toolCall",
                                    "id": "c1",
                                    "name": "exec",
                                    "arguments": {"command": "x"},
                                },
                            ],
                            "usage": {"input": 1, "output": 2, "cacheRead": 0},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": "2026-01-01T00:00:02Z",
                        "message": {
                            "role": "toolResult",
                            "toolCallId": "c1",
                            "toolName": "exec",
                            "content": [{"type": "text", "text": "out"}],
                            "details": {"aggregated": "out"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": "2026-01-01T00:00:03Z",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "done"}],
                            "usage": {"input": 3, "output": 4, "cacheRead": 0},
                        },
                    }
                ),
            ]
        )
        + "\n"
    )
    steps = openclaw_session_jsonl_to_atif_steps(
        session,
        instruction="task from instruction",
        model_name="anthropic/claude-sonnet-4-20250514",
    )
    assert steps is not None
    assert len(steps) == 3
    assert steps[0].message == "task from instruction"
    assert steps[1].tool_calls is not None
    assert steps[1].observation is not None


def test_populate_context_optional_session_jsonl(tmp_path: Path) -> None:
    session = tmp_path / "openclaw.session.jsonl"
    session.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": "u"}],
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "a"}],
                            "usage": {"input": 1, "output": 1, "cacheRead": 0},
                        },
                    }
                ),
            ]
        )
        + "\n"
    )
    payload = {
        "payloads": [{"text": "summary"}],
        "meta": {"agentMeta": {"sessionId": "s1", "usage": {"input": 9, "output": 9}}},
    }
    agent = OpenClaw(
        logs_dir=tmp_path,
        model_name="openai/gpt-4.1",
        session_to_trajectory=True,
    )
    (tmp_path / "openclaw.txt").write_text(json.dumps(payload))
    (tmp_path / "instruction.txt").write_text("instr")
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    out = json.loads((tmp_path / "trajectory.json").read_text())
    assert len(out["steps"]) == 2
    assert out["steps"][1]["message"] == "a"


def _session_text(usage=None, calls=()):
    messages = [
        {"role": "user", "content": "session question"},
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "session answer"}, *calls],
            "usage": usage,
        },
    ]
    return "\n".join(json.dumps({"type": "message", "message": m}) for m in messages)


@pytest.mark.parametrize("kind", ["symlink", "directory"])
@pytest.mark.parametrize(
    "name", ["openclaw.txt", "openclaw.session.jsonl", "instruction.txt"]
)
def test_untrusted_input_artifacts(tmp_path: Path, name: str, kind: str) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    agent = OpenClaw(logs_dir=logs)
    stdout = json.dumps({"payloads": [{"text": "summary"}]})
    artifacts = {
        "openclaw.txt": stdout,
        "openclaw.session.jsonl": _session_text(),
        "instruction.txt": "outside instruction",
    }
    if name != "openclaw.txt":
        (logs / "openclaw.txt").write_text(stdout)
    path = logs / name
    if kind == "directory":
        path.mkdir()
    else:
        outside = tmp_path / name
        outside.write_text(artifacts[name])
        path.symlink_to(outside)

    assert agent._contained_file(path) is None
    agent.populate_context_post_run(AgentContext())
    trajectory = logs / "trajectory.json"
    if name == "openclaw.txt":
        assert not trajectory.exists()
    else:
        steps = json.loads(trajectory.read_text())["steps"]
        assert [s["message"] for s in steps] == ["", "summary"]


def test_session_converter_checks_parent_and_file(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    session = logs / "session"
    session.write_text(_session_text())
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "link-back").symlink_to(session)
    (logs / "outside").symlink_to(outside, target_is_directory=True)
    path = logs / "outside" / "link-back"
    assert (
        openclaw_session_jsonl_to_atif_steps(
            path, logs_dir=logs, instruction="", model_name=""
        )
        is None
    )
    session.unlink()
    session.mkdir()
    assert (
        openclaw_session_jsonl_to_atif_steps(session, instruction="", model_name="")
        is None
    )


@pytest.mark.parametrize("valid_envelope", [True, False])
def test_stale_trajectory_symlink_is_unlinked(
    tmp_path: Path, valid_envelope: bool
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "other.json"
    outside.write_text("untouched")
    trajectory = logs / "trajectory.json"
    trajectory.symlink_to(outside)
    if valid_envelope:
        (logs / "openclaw.txt").write_text('{"payloads":[{"text":"new"}]}')

    OpenClaw(logs_dir=logs).populate_context_post_run(AgentContext())
    assert outside.read_text() == "untouched"
    assert not trajectory.is_symlink()
    assert trajectory.exists() == valid_envelope
    if valid_envelope:
        assert json.loads(trajectory.read_text())["steps"][1]["message"] == "new"


def test_symlinked_logs_directory_is_ignored(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    real = tmp_path / "other"
    real.mkdir()
    logs.symlink_to(real, target_is_directory=True)
    (real / "openclaw.txt").write_text('{"payloads":[{"text":"other"}]}')
    (real / "trajectory.json").write_text("untouched")
    agent = OpenClaw(logs_dir=logs)
    assert agent._parse_stdout() is None
    agent.populate_context_post_run(AgentContext())
    assert (real / "trajectory.json").read_text() == "untouched"


@pytest.mark.parametrize("with_session", [False, True])
def test_invalid_utf8_artifacts(agent: OpenClaw, with_session: bool) -> None:
    logs = agent.logs_dir
    (logs / "openclaw.txt").write_bytes(b'{"payloads":[{"text":"summary\xff"}]}')
    (logs / "instruction.txt").write_bytes(b"question\xff")
    if with_session:
        (logs / "openclaw.session.jsonl").write_bytes(
            _session_text().encode().replace(b"answer", b"answer\xff")
        )
    agent.populate_context_post_run(AgentContext())
    steps = json.loads((logs / "trajectory.json").read_text())["steps"]
    assert steps[0]["message"] == "question\ufffd"
    assert steps[1]["message"] == (
        "session answer\ufffd" if with_session else "summary\ufffd"
    )


def test_json_depth_and_tool_argument_shapes(agent: OpenClaw) -> None:
    depth = 100_000
    deep = '{"v":' + "[" * depth + "0" + "]" * depth + "}"
    assert agent._load_json_object(deep) is None
    assert agent._load_json_object("log: " + deep) is None
    calls = [
        {"type": "toolCall", "name": "read", "id": str(i), "arguments": raw}
        for i, raw in enumerate([deep, "[1]", "null", '{"value":2}'])
    ]
    summary = agent._convert_envelope_to_trajectory(
        {"meta": {"pendingToolCalls": calls}}, "question"
    )
    assert summary is not None
    session = agent.logs_dir / "openclaw.session.jsonl"
    session.write_text(deep + "\n[]\n" + _session_text(calls=calls))
    steps = openclaw_session_jsonl_to_atif_steps(session, instruction="", model_name="")
    assert steps is not None
    for step in (summary.steps[1], steps[1]):
        assert step.tool_calls is not None
        assert [call.arguments for call in step.tool_calls] == [
            {"raw": deep},
            {},
            {},
            {"value": 2},
        ]


@pytest.mark.parametrize(
    "nested",
    [
        {"result": [1]},
        {"meta": 1},
        {"meta": {"agentMeta": "oops"}},
        {"meta": {"agentMeta": {"usage": ["oops"]}}},
    ],
)
def test_malformed_nested_fields_keep_text(agent: OpenClaw, nested: dict) -> None:
    (agent.logs_dir / "openclaw.txt").write_text(
        json.dumps({"payloads": [{"text": "summary"}], **nested})
    )
    for with_session in (False, True):
        if with_session:
            (agent.logs_dir / "openclaw.session.jsonl").write_text(
                _session_text(["oops"])
            )
        ctx = AgentContext()
        agent.populate_context_post_run(ctx)
        steps = json.loads((agent.logs_dir / "trajectory.json").read_text())["steps"]
        assert steps[1]["message"] == ("session answer" if with_session else "summary")
        assert "metrics" not in steps[1]
        assert (ctx.n_input_tokens, ctx.n_output_tokens, ctx.n_cache_tokens) == (
            0,
            0,
            0,
        )


@pytest.mark.parametrize("bad", [True, -1, "7", 2.5])
@pytest.mark.parametrize("with_session", [False, True])
def test_only_non_negative_integer_usage_counts(
    agent: OpenClaw, bad, with_session: bool
) -> None:
    logs = agent.logs_dir
    fields = ("input", "output", "cacheRead", "cacheWrite", "total")
    for invalid_field in fields:
        usage = dict.fromkeys(fields, 2)
        usage[invalid_field] = bad
        (logs / "openclaw.txt").write_text(
            json.dumps({"meta": {"agentMeta": {"usage": usage}}})
        )
        if with_session:
            (logs / "openclaw.session.jsonl").write_text(_session_text(usage))
        ctx = AgentContext()
        agent.populate_context_post_run(ctx)
        out = json.loads((logs / "trajectory.json").read_text())
        assert out["steps"][1]["message"] == (
            "session answer" if with_session else "(no assistant text in JSON output)"
        )
        m = out["steps"][1]["metrics"]
        cached = 0 if invalid_field == "cacheRead" else 2
        prompt = cached + (0 if invalid_field == "input" else 2)
        completion = 0 if invalid_field == "output" else 2
        assert (ctx.n_input_tokens, ctx.n_output_tokens, ctx.n_cache_tokens) == (
            prompt,
            completion,
            cached,
        )
        assert (
            m["prompt_tokens"],
            m.get("completion_tokens", 0),
            m.get("cached_tokens", 0),
        ) == (prompt, completion, cached)
        assert m["extra"].get("cache_write_tokens", 0) == (
            0 if invalid_field == "cacheWrite" else 2
        )
        total = 0 if invalid_field == "total" else 2
        assert m["extra"].get("total_tokens", 0) == total


def test_write_failure_preserves_context_metrics(agent: OpenClaw) -> None:
    logs = agent.logs_dir
    usage = {"input": 5, "output": 3, "cacheRead": 2}
    (logs / "openclaw.txt").write_text(
        json.dumps({"meta": {"agentMeta": {"usage": usage}}})
    )
    (logs / "trajectory.json").mkdir()
    ctx = AgentContext(cost_usd=1)
    agent.populate_context_post_run(ctx)
    assert (logs / "trajectory.json").is_dir()
    assert (ctx.n_input_tokens, ctx.n_output_tokens, ctx.n_cache_tokens) == (7, 3, 2)
    assert ctx.cost_usd is None
