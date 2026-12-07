import copy
import json
import math
import os
import shlex
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, override

from pydantic import Field

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.opencode import (
    build_opencode_provider_config,
    resolve_opencode_provider_connection,
)
from harbor.agents.installed.base import (
    BaseInstalledAgent,
    NonZeroAgentExitCodeError,
    with_prompt_template,
)
from harbor.agents.agent_auth_resolution import ModelConnectionSpec, ProviderAccess
from harbor.agents.options import Cli, InstalledAgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.model_api_format import ModelApiFormat
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.trajectories import (
    Agent,
    FinalMetrics,
    Metrics,
    Observation,
    ObservationResult,
    Step,
    ToolCall,
    Trajectory,
)
from harbor.utils.trajectory_utils import format_trajectory_json

_WEB_TOOLS = ("websearch", "webfetch")


def _as_dict(value: object) -> dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _token_count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _cost_usd(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        cost = float(value)
    except OverflowError:
        return 0.0
    return cost if math.isfinite(cost) and cost >= 0 else 0.0


class MiMoOptions(InstalledAgentOptions):
    variant: Annotated[str | None, Cli("--variant")] = Field(
        default=None, description="Model variant."
    )
    mimo_config: dict[str, Any] | None = Field(
        default=None, description="MiMo config overlay."
    )


class MiMo(BaseInstalledAgent):
    """
    The MiMo agent uses the mimo tool to solve tasks.

    Parses the JSON lines emitted by ``mimo run --format=json`` (captured
    to ``mimo.txt``) into an ATIF trajectory.

    Stdout JSON line types:
        text          - agent text output (part.type == "text")
        reasoning     - optional explicit reasoning text (part.type == "reasoning")
        tool_use      - tool call with input/output (part.type == "tool")
        step_start    - marks the beginning of an agent turn
        step_finish   - marks the end of a turn, carries cost & token data
        error         - error event
    """

    capabilities = AgentCapabilities(
        base_url=True,
        native_web_tools=True,
        atif=True,
        resume=True,
        skills=True,
        mcp_servers=True,
    )
    MODEL_CONNECTION = ModelConnectionSpec(
        base_url_destination_names={"default": None},
        base_url_overrides={
            (
                "minimax",
                ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
            ): "https://api.minimax.io/v1",
            ("anthropic", None): "https://api.anthropic.com/v1",
            (
                "openrouter",
                ModelApiFormat.ANTHROPIC_MESSAGES,
            ): "https://openrouter.ai/api/v1",
            ("gemini", None): "https://generativelanguage.googleapis.com/v1beta",
            ("minimax", None): "https://api.minimax.io/anthropic/v1",
        },
        default_api_format_by_provider={
            "gemini": ModelApiFormat.GOOGLE_GENERATE_CONTENT,
            "amazon-bedrock": ModelApiFormat.BEDROCK_CONVERSE,
        },
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=["OPENAI_API_KEY"],
            base_url_candidate_names=["OPENAI_BASE_URL", "OPENAI_API_BASE"],
        ),
        supported_api_formats=[
            ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
            ModelApiFormat.ANTHROPIC_MESSAGES,
        ],
    )

    @classmethod
    @override
    def resolve_model_connection_config(
        cls, model_name, resolve_env, **connection_kwargs
    ):
        return resolve_opencode_provider_connection(
            model_name,
            resolve_env,
            native_config=(connection_kwargs.get("kwargs") or {}).get("mimo_config"),
            spec=cls.MODEL_CONNECTION,
            resolve_connection=super().resolve_model_connection_config,
            connection_kwargs=connection_kwargs,
        )

    _OUTPUT_FILENAME = "mimo.txt"

    options_model = MiMoOptions
    options: MiMoOptions

    # Base config written to mimocode.json before each run.
    # Extend per-job via ``mimo_config`` in agents[].kwargs, e.g.:
    #
    #   mimo_config:
    #     experimental:
    #       continue_loop_on_deny: true
    _DEFAULT_CONFIG: dict[str, Any] = {}

    def __init__(self, *args, mimo_config: dict[str, Any] | None = None, **kwargs):
        super().__init__(*args, mimo_config=mimo_config, **kwargs)
        self._mimo_config: dict[str, Any] = mimo_config or {}
        self._web_tool_config_generated = False

    @staticmethod
    def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        """Merge *override* into *base* in place, recursing into nested dicts."""
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                MiMo._deep_merge(base[key], value)
            else:
                base[key] = value
        return base

    @staticmethod
    @override
    def name() -> str:
        return AgentName.MIMO.value

    def _execution_model_name(self) -> str:
        if self.skip_model_parsing and self.model_name:
            return self.model_name
        provider, model_id = self._parse_model_name(self.model_name or "")
        provider = {"bedrock": "amazon-bedrock", "gemini": "google"}.get(
            provider, provider
        )
        if provider is None:
            return model_id
        return f"{provider}/{model_id}"

    @override
    def get_version_command(self) -> str | None:
        return 'export PATH="$HOME/.mimocode/bin:$PATH" && mimo --version'

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        await self.ensure_system_dependencies(environment, ("curl",))
        await self.exec_as_agent(
            environment,
            command=(
                "set -euo pipefail; "
                "curl -fsSL https://mimo.xiaomi.com/install | bash && "
                'export PATH="$HOME/.mimocode/bin:$PATH" && '
                "mimo --version"
            ),
        )

    @staticmethod
    def _millis_to_iso(timestamp_ms: int | float | None) -> str | None:
        """Convert a millisecond Unix timestamp to ISO 8601 string."""
        if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, (int, float)):
            return None
        try:
            if not math.isfinite(timestamp_ms):
                return None
            return datetime.fromtimestamp(
                timestamp_ms / 1000, tz=timezone.utc
            ).isoformat()
        except (OSError, ValueError, OverflowError, TypeError):
            return None

    def _contained_file(self, path: Path) -> Path | None:
        try:
            root = self.logs_dir.resolve(strict=False)
            path = path.resolve(strict=True)
            return path if path.is_relative_to(root) and path.is_file() else None
        except (OSError, RuntimeError):
            return None

    def _parse_stdout(self) -> list[dict[str, Any]]:
        """Read and parse JSON lines from the mimo stdout file."""
        output_path = self._contained_file(self.logs_dir / self._OUTPUT_FILENAME)
        if output_path is None:
            return []

        events: list[dict[str, Any]] = []
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(output_path, flags | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, encoding="utf-8", errors="replace") as stdout:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return []
                for line in stdout:
                    try:
                        obj = json.loads(line)
                    except (json.JSONDecodeError, RecursionError):
                        continue
                    if isinstance(obj, dict):
                        events.append(obj)
        except (OSError, UnicodeError):
            return []
        return events

    def _error_messages(self) -> list[str]:
        """Return messages from MiMo error events in stdout."""
        messages: list[str] = []
        for event in self._parse_stdout():
            if event.get("type") != "error":
                continue
            error = event.get("error")
            if isinstance(error, dict):
                data = error.get("data")
                message = data.get("message") if isinstance(data, dict) else None
                messages.append(str(message or error.get("name") or error))
            else:
                messages.append(str(error))
        return messages

    def _convert_events_to_trajectory(
        self, events: list[dict[str, Any]]
    ) -> Trajectory | None:
        """Convert mimo stdout JSON events into an ATIF trajectory.

        Events are grouped into agent steps by ``step_start`` / ``step_finish``
        boundaries.  Each group of events between a ``step_start`` and
        ``step_finish`` becomes one ATIF Step with source="agent".  A user Step
        is synthesised at the beginning (the instruction is in mimo.txt only
        as a CLI arg, not as an event, so we use a placeholder).
        """
        if not events:
            return None

        session_id: str | None = None
        for event in events:
            sid = event.get("sessionID")
            if isinstance(sid, str) and sid:
                session_id = sid
                break

        # Group events into turns delimited by step_start / step_finish
        turns: list[dict[str, Any]] = []
        current_turn: dict[str, Any] | None = None

        for event in events:
            etype = event.get("type")

            if etype == "step_start":
                current_turn = {
                    "parts": [],
                    "finish": None,
                    "timestamp": event.get("timestamp"),
                }
                continue

            if etype == "step_finish":
                if current_turn is not None:
                    current_turn["finish"] = event.get("part", {})
                    turns.append(current_turn)
                    current_turn = None
                continue

            if current_turn is not None and etype in ("text", "reasoning", "tool_use"):
                current_turn["parts"].append(event.get("part", {}))

        steps: list[Step] = []
        step_id = 1
        total_cost = 0.0
        total_input_tokens = 0
        total_output_tokens = 0
        total_cache_read = 0

        for turn in turns:
            text_parts: list[str] = []
            reasoning_parts: list[str] = []
            tool_calls_list: list[ToolCall] = []
            observation_results: list[ObservationResult] = []
            timestamp = self._millis_to_iso(turn.get("timestamp"))

            for part in turn["parts"]:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")

                if ptype == "text":
                    text = part.get("text", "")
                    if isinstance(text, str) and text:
                        text_parts.append(text)

                elif ptype == "reasoning":
                    reasoning = part.get("text", "")
                    if isinstance(reasoning, str) and reasoning:
                        reasoning_parts.append(reasoning)

                elif ptype == "tool":
                    state = _as_dict(part.get("state"))
                    tool_name = part.get("tool", "")
                    tool_input = state.get("input", {})
                    tool_output = state.get("output")
                    call_id = part.get("callID", part.get("id", ""))
                    if not isinstance(tool_name, str) or not isinstance(call_id, str):
                        continue

                    if not isinstance(tool_input, dict):
                        tool_input = {"value": tool_input} if tool_input else {}

                    tool_calls_list.append(
                        ToolCall(
                            tool_call_id=call_id,
                            function_name=tool_name,
                            arguments=tool_input,
                        )
                    )

                    if tool_output is not None:
                        observation_results.append(
                            ObservationResult(
                                source_call_id=call_id or None,
                                content=str(tool_output),
                            )
                        )

            # Extract metrics from step_finish
            finish = _as_dict(turn.get("finish"))
            tokens = _as_dict(finish.get("tokens"))
            cost = _cost_usd(finish.get("cost"))
            input_tok = _token_count(tokens.get("input"))
            output_tok = _token_count(tokens.get("output"))
            reasoning_tok = _token_count(tokens.get("reasoning"))
            cache = _as_dict(tokens.get("cache"))
            cache_read = _token_count(cache.get("read"))
            cache_write = _token_count(cache.get("write"))

            total_cost += cost
            total_input_tokens += input_tok + cache_read
            total_output_tokens += output_tok
            total_cache_read += cache_read

            metrics: Metrics | None = None
            if input_tok or output_tok or cache_read:
                metrics = Metrics(
                    prompt_tokens=input_tok + cache_read,
                    completion_tokens=output_tok,
                    cached_tokens=cache_read if cache_read else None,
                    cost_usd=cost if cost else None,
                    extra={
                        k: v
                        for k, v in {
                            "reasoning_tokens": reasoning_tok,
                            "cache_write_tokens": cache_write,
                        }.items()
                        if v
                    }
                    or None,
                )

            message_text = "\n".join(text_parts) if text_parts else ""
            observation = (
                Observation(results=observation_results)
                if observation_results
                else None
            )

            step_kwargs: dict[str, Any] = {
                "step_id": step_id,
                "timestamp": timestamp,
                "source": "agent",
                "message": message_text or "(tool use)",
                "model_name": self.model_name,
            }
            if reasoning_parts:
                step_kwargs["reasoning_content"] = "\n\n".join(reasoning_parts)
            if tool_calls_list:
                step_kwargs["tool_calls"] = tool_calls_list
            if observation:
                step_kwargs["observation"] = observation
            if metrics:
                step_kwargs["metrics"] = metrics

            steps.append(Step(**step_kwargs))
            step_id += 1

        if not steps:
            return None

        final_metrics = FinalMetrics(
            total_prompt_tokens=total_input_tokens or None,
            total_completion_tokens=total_output_tokens or None,
            total_cached_tokens=total_cache_read or None,
            total_cost_usd=(total_cost or None) if math.isfinite(total_cost) else None,
            total_steps=len(steps),
        )

        return Trajectory(
            schema_version="ATIF-v1.6",
            session_id=session_id or "unknown",
            agent=Agent(
                name="mimo",
                version=self.version() or "unknown",
                model_name=self.model_name,
            ),
            steps=steps,
            final_metrics=final_metrics,
        )

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """Parse mimo stdout and convert to ATIF trajectory."""
        events = self._parse_stdout()
        try:
            trajectory = self._convert_events_to_trajectory(events)
        except Exception:
            self.logger.exception("Failed to convert mimo events to trajectory")
            trajectory = None

        if trajectory and trajectory.final_metrics:
            fm = trajectory.final_metrics
            context.cost_usd = fm.total_cost_usd
            context.n_input_tokens = fm.total_prompt_tokens or 0
            context.n_output_tokens = fm.total_completion_tokens or 0
            context.n_cache_tokens = fm.total_cached_tokens or 0

        try:
            # Join the fixed filename to the resolved parent, never resolve the leaf.
            trajectory_path = self.logs_dir.resolve(strict=True) / "trajectory.json"
            if trajectory_path.is_symlink() or trajectory_path.is_file():
                trajectory_path.unlink()
            if trajectory is None:
                return
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(trajectory_path, flags, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(format_trajectory_json(trajectory.to_json_dict()))
            self.logger.debug(f"Wrote mimo trajectory to {trajectory_path}")
        except (OSError, RuntimeError) as exc:
            self.logger.debug(f"Failed to write mimo trajectory: {exc}")

    def _build_register_skills_command(self) -> str | None:
        """Return a shell command that copies skills to MiMoCode's skills directory."""
        if not self.skills_dir:
            return None
        return (
            f"mkdir -p ~/.config/mimocode/skills && "
            f"cp -r {shlex.quote(self.skills_dir)}/* "
            f"~/.config/mimocode/skills/ 2>/dev/null || true"
        )

    def _build_register_config_command(self) -> str | None:
        """Return a shell command that writes the mimo config to ~/.config/mimocode/mimocode.json.

        The config may include MCP server definitions and/or a provider model
        registration so mimo recognises models not in its built-in registry.
        """
        config: dict[str, Any] = {}

        if self.mcp_servers:
            mcp: dict[str, dict[str, Any]] = {}
            for server in self.mcp_servers:
                if server.transport == "stdio":
                    cmd_list = [server.command] + server.args if server.command else []
                    mcp[server.name] = {"type": "local", "command": cmd_list}
                else:  # sse or streamable-http
                    mcp[server.name] = {"type": "remote", "url": server.url}
            config["mcp"] = mcp

        providers = build_opencode_provider_config(
            self._execution_model_name() if self.model_name else None,
            self.model_connection,
            native_config=self._mimo_config,
            explicit_env=self._extra_env,
            skip_model_parsing=self.skip_model_parsing,
            base_url=self._execution_base_url,
            model_api_key_name=self._model_api_key_name,
            model_api_format=self._model_api_format,
            default_provider="mimo",
        )
        config = self._deep_merge(copy.deepcopy(self._DEFAULT_CONFIG), config)
        config = self._deep_merge(config, self._mimo_config)
        if providers:
            config["provider"] = providers
        if self.options.disable_web_search:
            permission = config.get("permission")
            if not isinstance(permission, dict):
                permission = {"*": permission} if permission else {}
            # Later rules win, so the denies must come after any user rule.
            config["permission"] = {
                **{k: v for k, v in permission.items() if k not in _WEB_TOOLS},
                **{tool: "deny" for tool in _WEB_TOOLS},
            }

        if not config and not self._web_tool_config_generated:
            return None

        # Clear our previous denial even when the restored config is empty.
        if self.options.disable_web_search:
            self._web_tool_config_generated = True

        config_json = json.dumps(config, indent=2)
        escaped = shlex.quote(config_json)
        return f"mkdir -p ~/.config/mimocode && echo {escaped} > ~/.config/mimocode/mimocode.json"

    @override
    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        escaped_instruction = shlex.quote(instruction)

        if not self.model_name:
            raise ValueError("Model name must be in the format provider/model_name")

        env = dict(self.model_connection.env)

        # Enable fake VCS for MiMoCode
        env["MIMOCODE_FAKE_VCS"] = "git"
        env["XDG_DATA_HOME"] = "/logs/agent/mimo/xdg-data"
        env["XDG_STATE_HOME"] = "/logs/agent/mimo/xdg-state"

        skills_command = self._build_register_skills_command()
        if skills_command:
            await self.exec_as_agent(environment, command=skills_command, env=env)

        mcp_command = self._build_register_config_command()
        if mcp_command:
            await self.exec_as_agent(environment, command=mcp_command, env=env)

        cli_flags = self.build_cli_flags()
        cli_flags_arg = (cli_flags + " ") if cli_flags else ""
        resume_flag = "--continue " if self._resume else ""

        await self.exec_as_agent(
            environment,
            # Note that the --thinking flag just means thinking blocks will be included in the json formatted output
            command=(
                'export PATH="$HOME/.mimocode/bin:$PATH"; '
                f"mimo --model={shlex.quote(self._execution_model_name())} run --format=json "
                f"{resume_flag}{cli_flags_arg}--thinking "
                f"--dangerously-skip-permissions -- {escaped_instruction} "
                f"2>&1 </dev/null | stdbuf -oL tee /logs/agent/mimo.txt"
            ),
            env=env,
        )

        if messages := self._error_messages():
            raise NonZeroAgentExitCodeError(
                "MiMo emitted error event(s): " + "; ".join(messages[:3])
            )
