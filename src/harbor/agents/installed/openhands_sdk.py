"""OpenHands SDK agent adapter for Harbor.

This adapter allows running the OpenHands Software Agent SDK inside
Harbor-managed containers for benchmarking and evaluation.
"""

import json
import math
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any, override

from pydantic import Field, field_validator

from harbor.agents.agent_auth_resolution import (
    ModelConnectionSpec,
    ProviderAccess,
)
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.options import InstalledAgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.llms.litellm_config import (
    LITELLM_BASE_URL_OVERRIDES,
    litellm_api_base,
    litellm_model_name,
    require_litellm_credentials,
    with_litellm_api_base,
)
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.model_api_format import ModelApiFormat
from harbor.models.trial.paths import EnvironmentPaths


def _token_count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _cost_usd(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        cost = float(value)
    except OverflowError:
        return None
    return cost if math.isfinite(cost) and cost >= 0 else None


def _load_llm_config(
    source: Path | str | dict[str, Any] | None,
    *,
    model_api_format: ModelApiFormat | str | None = None,
) -> dict[str, Any]:
    """Load SDK LLM settings while keeping connection ownership in Harbor."""
    if isinstance(source, (str, Path)):
        config = json.loads(Path(source).read_text())
    else:
        config = source if source is not None else {}
    if not isinstance(config, dict):
        raise ValueError("OpenHands SDK config must be a JSON object")
    settings = dict(config)
    protected = {
        "model",
        "api_key",
        "base_url",
        "api_base",
        "model_name",
        "model_api_key",
        "model_base_url",
        "provider_connection_id",
        "auth_type",
        "subscription_vendor",
        "extra_headers",
        "ollama_base_url",
    }
    for name in settings:
        if name in protected or name.startswith("aws_"):
            raise ValueError(
                f"config field {name!r} must use Harbor connection configuration"
            )
    # SDK chat mode uses LiteLLM's provider-aware completion path, including
    # Anthropic Messages. It does not imply an OpenAI-compatible endpoint.
    api_mode = {
        ModelApiFormat.OPENAI_CHAT_COMPLETIONS: "chat",
        ModelApiFormat.OPENAI_RESPONSES: "responses",
        ModelApiFormat.ANTHROPIC_MESSAGES: "chat",
    }.get(model_api_format)
    if api_mode is not None:
        if settings.get("api_mode", "auto") not in ("auto", api_mode):
            raise ValueError("config api_mode conflicts with model_api_format")
        settings["api_mode"] = api_mode
    return settings


class OpenHandsSDKOptions(InstalledAgentOptions):
    load_skills: bool = Field(default=True, description="Load skills from skill paths.")
    skill_paths: list[str] | None = Field(
        default=None, description="Custom skill paths to load."
    )
    collect_token_ids: bool = Field(
        default=False, description="Request token IDs from the LLM backend."
    )
    max_iterations: int | None = Field(
        default=None, description="Maximum agent iterations per run."
    )
    temperature: float | None = Field(
        default=None, description="LLM sampling temperature."
    )
    config: Path | str | dict[str, Any] | None = Field(
        default=None,
        description="Native SDK LLM settings as a JSON file path or inline object. Connection and credential fields must use Harbor authentication instead.",
    )

    @field_validator("config")
    @classmethod
    def validate_config(
        cls, value: Path | str | dict[str, Any] | None
    ) -> Path | str | dict[str, Any] | None:
        _load_llm_config(value)
        return value

    python_version: str = Field(
        default="3.12", description="Python version for the SDK venv."
    )


class OpenHandsSDK(BaseInstalledAgent):
    """
    The OpenHands SDK agent uses the OpenHands Software Agent SDK to solve tasks.

    Unlike the full OpenHands (openhands-ai) which includes a Docker runtime,
    this adapter uses the lightweight SDK that runs directly in the container.
    """

    capabilities = AgentCapabilities(
        base_url=True,
        reasoning_effort=True,
        atif=True,
        skills=True,
        mcp_servers=True,
        native_config=True,
    )
    options_model = OpenHandsSDKOptions
    options: OpenHandsSDKOptions

    @classmethod
    @override
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None):
        require_litellm_credentials(connection, cls.name())

    MODEL_CONNECTION = ModelConnectionSpec(
        base_url_overrides=LITELLM_BASE_URL_OVERRIDES,
        default_api_format_by_provider={
            "gemini": ModelApiFormat.GOOGLE_GENERATE_CONTENT,
            "amazon-bedrock": ModelApiFormat.BEDROCK_CONVERSE,
        },
        supported_api_formats=[
            ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
            ModelApiFormat.OPENAI_RESPONSES,
            ModelApiFormat.ANTHROPIC_MESSAGES,
        ],
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=["LLM_API_KEY"],
            base_url_candidate_names=["LLM_BASE_URL"],
        ),
        api_key_destination_names={"default": "LLM_API_KEY"},
        base_url_destination_names={"default": "LLM_BASE_URL"},
    )

    _OUTPUT_FILENAME = "openhands_sdk.txt"

    @classmethod
    @override
    def resolve_model_connection_config(
        cls, model_name, resolve_env, **connection_kwargs
    ):
        _load_llm_config(
            (connection_kwargs.get("kwargs") or {}).get("config"),
            model_api_format=connection_kwargs.get("model_api_format"),
        )
        access = super().resolve_model_connection_config(
            model_name, resolve_env, **connection_kwargs
        )
        return with_litellm_api_base(access)

    _REMOTE_INSTRUCTION_PATH = "/installed-agent/instruction.txt"
    _TRAJECTORY_FILENAME = "trajectory.json"

    DEFAULT_SKILL_PATHS = [
        "~/.openhands-sdk/skills",
        "~/.claude/skills",
        "~/.codex/skills",
        "~/.agents/skills",
        "~/.goose/skills",
        "~/.gemini/skills",
        "~/.factory/skills",
        "~/.opencode/skill",
    ]

    def __init__(
        self,
        reasoning_effort: str | None = None,
        load_skills: bool = True,
        skill_paths: list[str] | None = None,
        collect_token_ids: bool = False,
        max_iterations: int | None = None,
        temperature: float | None = None,
        python_version: str = "3.12",
        config: Path | str | dict[str, Any] | None = None,
        *args,
        **kwargs,
    ):
        """
        Initialize OpenHands SDK agent.

        Args:
            reasoning_effort: Reasoning effort level (low, medium, high).
            load_skills: Whether to load skills from skill paths.
            skill_paths: Custom skill paths to load from. If None, uses default paths.
            collect_token_ids: When True, request token IDs from the LLM backend
                (requires SGLang/vLLM; third-party APIs will ignore this).
            max_iterations: Maximum number of agent iterations per run.
                Maps to the SDK's max_iteration_per_run parameter.
            temperature: LLM sampling temperature. None uses the SDK default.
            config: Native SDK LLM settings as a JSON file or inline object,
                excluding connection and credentials.
                Overlapping legacy options must agree. Use temperature=null here
                to explicitly disable sampling temperature.
            python_version: Python version for the SDK venv (openhands-sdk
                requires >=3.12). Installed via uv regardless of the system
                Python in the base image.
        """
        super().__init__(
            *args,
            reasoning_effort=reasoning_effort,
            load_skills=load_skills,
            skill_paths=skill_paths,
            collect_token_ids=collect_token_ids,
            max_iterations=max_iterations,
            temperature=temperature,
            config=config,
            python_version=python_version,
            **kwargs,
        )

    @staticmethod
    @override
    def name() -> str:
        return AgentName.OPENHANDS_SDK.value

    @override
    def get_version_command(self) -> str | None:
        return "/opt/openhands-sdk-venv/bin/python -c 'import openhands.sdk; print(openhands.sdk.__version__)' 2>/dev/null"

    @override
    def parse_version(self, stdout: str) -> str:
        return stdout.strip()

    @property
    def _trajectory_path(self) -> PurePosixPath:
        return PurePosixPath(EnvironmentPaths.agent_dir / self._TRAJECTORY_FILENAME)

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        # Check if already installed
        check_result = await environment.exec(
            command='[ -f /opt/openhands-sdk-venv/bin/python ] && /opt/openhands-sdk-venv/bin/python -c "import openhands.sdk" 2>/dev/null',
        )
        already_installed = check_result.return_code == 0

        # Required by run()'s `stdbuf -oL` pipe regardless of whether the SDK
        # venv itself still needs installing (e.g. a pre-baked image).
        await self.ensure_system_dependencies(environment, ("curl", "coreutils"))

        if not already_installed:
            # Create venv dir owned by default user (uv creates the venv
            # as the agent user, so /opt/openhands-sdk-venv must be writable
            # by them; /opt itself is typically root-owned).
            agent_user = environment.default_user or "root"
            await self.exec_as_root(
                environment,
                command=f"mkdir -p /opt/openhands-sdk-venv && chown {agent_user}:{agent_user} /opt/openhands-sdk-venv",
            )
            # Install SDK via uv with an explicit Python version so the venv
            # does not depend on the (possibly too old) system Python.
            version_spec = f"=={self._version}" if self._version else ""
            await self.exec_as_agent(
                environment,
                command=(
                    "set -euo pipefail; "
                    "curl -LsSf https://astral.sh/uv/install.sh | sh && "
                    'if [ -f "$HOME/.local/bin/env" ]; then source "$HOME/.local/bin/env"; fi && '
                    f"uv python install {self.options.python_version!s} && "
                    f"uv venv /opt/openhands-sdk-venv --python {self.options.python_version!s} --clear && "
                    "source /opt/openhands-sdk-venv/bin/activate && "
                    f"uv pip install openhands-sdk{version_spec} openhands-tools{version_spec} fastapi"
                ),
            )

    @override
    async def configure(self, environment: BaseEnvironment) -> None:
        runner_script_path = Path(__file__).parent / "openhands_sdk_runner.py"
        local_copy = self.logs_dir / "run_agent.py"
        local_copy.write_text(runner_script_path.read_text())
        await environment.upload_file(
            source_path=local_copy,
            target_path="/installed-agent/run_agent.py",
        )
        await environment.exec(
            command="chmod +x /installed-agent/run_agent.py",
            user="root",
        )

    def _contained_file(self, path: Path) -> Path | None:
        try:
            if self.logs_dir.is_symlink():
                return None
            root = self.logs_dir.resolve(strict=False)
            resolved = path.resolve(strict=True)
            if resolved.is_relative_to(root) and resolved.is_file():
                return resolved
        except (OSError, RuntimeError):
            return None
        return None

    def _contained_parent(self, path: Path) -> bool:
        try:
            if not stat.S_ISDIR(self.logs_dir.lstat().st_mode):
                return False
            parent = path.parent
            return parent == self.logs_dir or (
                stat.S_ISDIR(parent.lstat().st_mode)
                and parent.resolve(strict=True).is_relative_to(
                    self.logs_dir.resolve(strict=False)
                )
            )
        except (OSError, RuntimeError):
            return False

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """
        Populate context with results from agent trajectory.
        """
        trajectory_file = self._contained_file(
            self.logs_dir / self._TRAJECTORY_FILENAME
        )
        if trajectory_file is None:
            self.logger.debug("No contained trajectory file found in %s", self.logs_dir)
            return

        try:
            with trajectory_file.open(encoding="utf-8", errors="replace") as f:
                trajectory_data = json.load(f)

        except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as e:
            self.logger.error(f"Failed to parse trajectory file: {e}")
            return

        if not isinstance(trajectory_data, dict):
            return
        final_metrics = trajectory_data.get("final_metrics", {})
        if not isinstance(final_metrics, dict):
            return
        context.cost_usd = _cost_usd(final_metrics.get("total_cost_usd"))
        context.n_input_tokens = _token_count(final_metrics.get("total_prompt_tokens"))
        context.n_output_tokens = _token_count(
            final_metrics.get("total_completion_tokens")
        )
        context.n_cache_tokens = _token_count(final_metrics.get("total_cached_tokens"))

    @with_prompt_template
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        """Run the OpenHands SDK agent."""
        # A single argv string is capped at 128 KiB on Linux (#3019).
        instruction_path = self.logs_dir / "instruction.txt"
        if not self._contained_parent(instruction_path):
            raise ValueError(f"Unsafe instruction directory: {instruction_path.parent}")
        try:
            if instruction_path.is_symlink() or instruction_path.is_file():
                instruction_path.unlink(missing_ok=True)
        except OSError as exc:
            exc.add_note(f"Cannot replace instruction file: {instruction_path}")
            raise
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(instruction_path, flags, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(instruction)
        await self._upload_agent_owned_file(
            environment, instruction_path, self._REMOTE_INSTRUCTION_PATH
        )

        access = self.model_connection
        env = dict(access.env)

        llm_api_key = access.api_key
        require_litellm_credentials(access, self.name())
        if llm_api_key is not None:
            env["LLM_API_KEY"] = llm_api_key

        llm_base_url = litellm_api_base(access, model_api_format=self._model_api_format)
        if llm_base_url is not None:
            env["LLM_BASE_URL"] = llm_base_url

        # Set model name
        if self.model_name:
            env["LLM_MODEL"] = self.model_name
        elif (llm_model := self._get_env("LLM_MODEL")) is not None:
            env["LLM_MODEL"] = llm_model
        else:
            raise ValueError("No LLM model specified")

        env["LLM_MODEL"] = litellm_model_name(
            env["LLM_MODEL"],
            model_api_format=self._model_api_format,
            skip_model_parsing=self.skip_model_parsing,
        )

        # Set up paths
        env["AGENT_LOGS_DIR"] = "/logs/agent"
        env["TRAJECTORY_PATH"] = f"/logs/agent/{self._TRAJECTORY_FILENAME}"
        env["LOAD_SKILLS"] = "1" if self.options.load_skills else "0"
        skill_paths = list(self.options.skill_paths or self.DEFAULT_SKILL_PATHS)
        if self.skills_dir:
            # Explicitly supplied skills take precedence over native discoveries.
            skill_paths = list(dict.fromkeys([self.skills_dir, *skill_paths]))
        env["SKILL_PATHS"] = ":".join(skill_paths)

        # Pass MCP server config so run_agent.py can register them with the SDK
        if self.mcp_servers:
            mcp_list: list[dict[str, str | list[str]]] = []
            for server in self.mcp_servers:
                entry: dict[str, str | list[str]] = {
                    "name": server.name,
                    "transport": server.transport,
                }
                if server.transport == "stdio":
                    if server.command:
                        entry["command"] = server.command
                    if server.args:
                        entry["args"] = server.args
                else:
                    if server.url:
                        entry["url"] = server.url
                mcp_list.append(entry)
            env["MCP_SERVERS_JSON"] = json.dumps(mcp_list)

        # Let the SDK pass reasoning effort as LiteLLM's provider-aware
        # top-level parameter. Keep extra_body for provider-specific fields.
        if self.options.reasoning_effort is not None:
            env["LLM_REASONING_EFFORT"] = self.options.reasoning_effort
        if self.options.collect_token_ids:
            env["LITELLM_EXTRA_BODY"] = json.dumps({"return_token_ids": True})

        llm_config = _load_llm_config(
            self.config_source, model_api_format=self._model_api_format
        )
        env["LLM_CONFIG"] = json.dumps(llm_config)

        if self.options.max_iterations is not None:
            env["MAX_ITERATIONS"] = str(self.options.max_iterations)

        if self.options.temperature is not None:
            env["LLM_TEMPERATURE"] = json.dumps(self.options.temperature)

        # Build the command that runs our agent script
        command = f"""
/opt/openhands-sdk-venv/bin/python /installed-agent/run_agent.py \
    --instruction-file={self._REMOTE_INSTRUCTION_PATH} \
    --logs-dir="$AGENT_LOGS_DIR" \
    --trajectory-path="$TRAJECTORY_PATH" \
    2>&1 | stdbuf -oL tee /logs/agent/{self._OUTPUT_FILENAME}
"""

        await self.exec_as_agent(environment, command=command.strip(), env=env)
