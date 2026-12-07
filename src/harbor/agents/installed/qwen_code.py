import json
import os
import shlex
import sys
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Any, override

from pydantic import Field

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import (
    BaseInstalledAgent,
    with_prompt_template,
)
from harbor.agents.installed.node_install import nvm_node_install_snippet
from harbor.agents.agent_auth_resolution import (
    SKIP_MODEL_PARSING_PROVIDER,
    require_api_key_for_default_endpoint,
    ModelConnectionSpec,
    ResolvedModelConnection,
    parse_model_name,
    ProviderAccess,
)
from harbor.agents.options import Env, InstalledAgentOptions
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
    SubagentTrajectoryRef,
    ToolCall,
    Trajectory,
)
from harbor.utils.trajectory_utils import format_trajectory_json


_MAX_SUBAGENT_DEPTH = 32
_MAX_SUBAGENT_NODES = 10_000


def _nonneg_int(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _call_args(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            parsed = None
        return parsed if isinstance(parsed, dict) else {"raw": value}
    return value if isinstance(value, dict) else {}


class QwenCodeOptions(InstalledAgentOptions):
    api_key: Annotated[
        str | None,
        Env("OPENAI_API_KEY", fallback="OPENAI_API_KEY"),
    ] = Field(default=None, description="OpenAI-compatible API key.")
    base_url: Annotated[
        str | None,
        Env("OPENAI_BASE_URL", fallback="OPENAI_BASE_URL"),
    ] = Field(default=None, description="OpenAI-compatible base URL.")


class QwenCode(BaseInstalledAgent):
    """
    The QWen Code agent uses Alibaba's QWen Code tool to solve tasks.
    """

    capabilities = AgentCapabilities(
        base_url=True,
        atif=True,
        resume=True,
        skills=True,
        mcp_servers=True,
        native_config=True,
    )
    MODEL_CONNECTION = ModelConnectionSpec(
        inject_default_base_url=True,
        default_provider="openai",
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=["OPENAI_API_KEY"],
            base_url_candidate_names=["OPENAI_BASE_URL"],
        ),
        api_key_destination_names={"default": "OPENAI_API_KEY"},
        base_url_destination_names={"default": "OPENAI_BASE_URL"},
        supported_api_formats=[ModelApiFormat.OPENAI_CHAT_COMPLETIONS],
        default_api_format_by_provider={
            "default": ModelApiFormat.OPENAI_CHAT_COMPLETIONS
        },
    )

    options_model = QwenCodeOptions

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._base_settings = self._load_base_settings()

    def _load_base_settings(self) -> dict[str, Any]:
        """Load Qwen Code settings from an inline object or a local JSON file."""
        source = self.config_source
        if source is None:
            return {}
        if isinstance(source, dict):
            return source
        try:
            settings = json.loads(source.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"Invalid Qwen Code settings file {source}: {exc}"
            ) from exc
        if not isinstance(settings, dict):
            raise ValueError(
                f"Invalid Qwen Code settings file {source}: expected a JSON object"
            )
        return settings

    @classmethod
    @override
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None):
        if connection.provider not in (
            None,
            "openai",
            "qwen",
            SKIP_MODEL_PARSING_PROVIDER,
        ):
            require_api_key_for_default_endpoint(connection, cls.name())

    @classmethod
    @override
    def resolve_model_connection_config(
        cls,
        model_name,
        resolve_env,
        *,
        skip_model_parsing=False,
        explicit_env=None,
        base_url=None,
        model_api_key_name=None,
        model_api_format: ModelApiFormat | str | None = None,
        kwargs=None,
        spec=None,
        model_api_key_from_kwargs=None,
        base_url_from_kwargs=None,
    ) -> ResolvedModelConnection:
        if (
            model_name
            and parse_model_name(model_name, skip_model_parsing=skip_model_parsing)[0]
            == "qwen"
        ):
            # Historical publisher spelling uses Qwen Code's OpenAI route.
            model_name = (
                "openai/"
                + parse_model_name(model_name, skip_model_parsing=skip_model_parsing)[1]
            )
        native = kwargs or {}
        return super().resolve_model_connection_config(
            model_name,
            resolve_env,
            skip_model_parsing=skip_model_parsing,
            explicit_env=explicit_env,
            base_url=base_url,
            model_api_key_name=model_api_key_name,
            model_api_format=model_api_format,
            kwargs=kwargs,
            spec=spec,
            model_api_key_from_kwargs=native.get("api_key", model_api_key_from_kwargs),
            base_url_from_kwargs=native.get("base_url", base_url_from_kwargs),
        )

    @staticmethod
    @override
    def name() -> str:
        return AgentName.QWEN_CODE.value

    @override
    def get_version_command(self) -> str | None:
        return ". ~/.nvm/nvm.sh; qwen --version"

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        await self.ensure_system_dependencies(environment, ("curl",))
        version_spec = f"@{self._version}" if self._version else "@latest"
        await self.exec_as_agent(
            environment,
            command=(
                "set -euo pipefail; "
                f"{nvm_node_install_snippet()} && "
                f"npm install -g @qwen-code/qwen-code{version_spec} && "
                "qwen --version"
            ),
        )

    def _contained_path(self, path: Path, check: Callable[[Path], bool]) -> Path | None:
        try:
            logs_root, target = self.logs_dir.resolve(), path.resolve()
            if target.is_relative_to(logs_root) and check(target):
                return self.logs_dir / target.relative_to(logs_root)
        except (OSError, RuntimeError):
            pass
        return None

    def _contained_file(self, path: Path) -> Path | None:
        return self._contained_path(path, Path.is_file)

    def _contained_dir(self, path: Path) -> Path | None:
        return self._contained_path(path, Path.is_dir)

    def _find_session_jsonl(self) -> Path | None:
        sessions_dir = self._contained_dir(self.logs_dir / "qwen-sessions")
        if sessions_dir is None:
            return None
        chat_files = (
            target
            for path in sessions_dir.glob("**/chats/*.jsonl")
            if (target := self._contained_file(path)) is not None
        )

        def latest_event_key(path: Path) -> tuple[str, float]:
            events = self._parse_jsonl_file(path)
            latest_timestamp = max(
                (
                    timestamp
                    for event in events
                    if isinstance((timestamp := event.get("timestamp")), str)
                ),
                default="",
            )
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = -1.0
            return latest_timestamp, mtime

        return max(chat_files, key=latest_event_key, default=None)

    @staticmethod
    def _parse_jsonl_file(path: Path) -> list[dict[str, Any]]:
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeError):
            return []

        events: list[dict[str, Any]] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    def _convert_events_to_trajectory(
        self,
        events: list[dict[str, Any]],
        *,
        trajectory_id: str | None = None,
        agent_extra: dict[str, Any] | None = None,
    ) -> Trajectory | None:
        session_id = "unknown"
        agent_version = "unknown"
        model_name = self.model_name

        for event in events:
            if sid := _string(event.get("sessionId")):
                session_id = sid
            if ver := _string(event.get("version")):
                agent_version = ver
            if m := _string(event.get("model")):
                model_name = m

        steps: list[Step] = []
        step_id = 1
        total_input = 0
        total_output = 0
        total_cache = 0

        for event in events:
            event_type = event.get("type")
            timestamp = ts if isinstance(ts := event.get("timestamp"), str) else None
            message = event.get("message")
            if not isinstance(message, dict):
                continue
            if not isinstance(raw_parts := message.get("parts"), list):
                continue
            parts = (p for p in raw_parts if isinstance(p, dict))

            if event_type == "user":
                text = "\n".join(t for p in parts if (t := _string(p.get("text"))))
                if not text:
                    continue
                steps.append(
                    Step(
                        step_id=step_id,
                        timestamp=timestamp,
                        source="user",
                        message=text,
                    )
                )
                step_id += 1

            elif event_type == "assistant":
                text_parts: list[str] = []
                reasoning_parts: list[str] = []
                tool_calls: list[ToolCall] = []

                for part in parts:
                    text = part.get("text")
                    if isinstance(text, str) and text:
                        if part.get("thought") is True:
                            reasoning_parts.append(text)
                        else:
                            text_parts.append(text)
                    fc = part.get("functionCall")
                    if isinstance(fc, dict):
                        tc = ToolCall(
                            tool_call_id=_string(fc.get("id")),
                            function_name=_string(fc.get("name")),
                            arguments=_call_args(fc.get("args")),
                        )
                        tool_calls.append(tc)

                usage = event.get("usageMetadata")
                if not isinstance(usage, dict):
                    usage = {}
                prompt_tok = _nonneg_int(usage.get("promptTokenCount"))
                completion_tok = _nonneg_int(usage.get("candidatesTokenCount"))
                cached_tok = _nonneg_int(usage.get("cachedContentTokenCount"))
                thoughts_tok = _nonneg_int(usage.get("thoughtsTokenCount"))

                total_input += prompt_tok
                total_output += completion_tok
                total_cache += cached_tok

                metrics: Metrics | None = None
                if prompt_tok or completion_tok:
                    extra = {"thoughts_tokens": thoughts_tok} if thoughts_tok else None
                    metrics = Metrics(
                        prompt_tokens=prompt_tok,
                        completion_tokens=completion_tok,
                        cached_tokens=cached_tok if cached_tok else None,
                        cost_usd=None,
                        extra=extra,
                    )

                step_kwargs: dict[str, Any] = {
                    "step_id": step_id,
                    "timestamp": timestamp,
                    "source": "agent",
                    "message": "\n".join(text_parts),
                    "model_name": model_name,
                }
                if reasoning_parts:
                    step_kwargs["reasoning_content"] = "\n".join(reasoning_parts)
                if tool_calls:
                    step_kwargs["tool_calls"] = tool_calls
                if metrics:
                    step_kwargs["metrics"] = metrics

                steps.append(Step(**step_kwargs))
                step_id += 1

            elif event_type == "tool_result":
                for part in parts:
                    fr = part.get("functionResponse")
                    if not isinstance(fr, dict) or not isinstance(fr.get("id"), str):
                        continue
                    call_id = fr["id"]
                    response = fr.get("response")
                    output = (
                        response.get("output", "") if isinstance(response, dict) else ""
                    )

                    # Attach observation to the previous assistant step
                    for step in reversed(steps):
                        if step.source != "agent" or not step.tool_calls:
                            continue
                        if any(tc.tool_call_id == call_id for tc in step.tool_calls):
                            result = ObservationResult(
                                source_call_id=call_id, content=str(output)
                            )
                            if step.observation is None:
                                step.observation = Observation(results=[result])
                            else:
                                step.observation.results.append(result)
                            break

        if not steps:
            return None

        return Trajectory(
            schema_version="ATIF-v1.7",
            session_id=session_id,
            trajectory_id=trajectory_id,
            agent=Agent(
                name="qwen-code",
                version=agent_version,
                model_name=model_name,
                extra=agent_extra,
            ),
            steps=steps,
            final_metrics=FinalMetrics(
                total_prompt_tokens=total_input or None,
                total_completion_tokens=total_output or None,
                total_cached_tokens=total_cache or None,
                total_cost_usd=None,
                total_steps=len(steps),
            ),
        )

    @staticmethod
    def _subagent_call_id(trajectory: Trajectory) -> str | None:
        extra = trajectory.agent.extra
        if not isinstance(extra, dict):
            return None
        agent_id = extra.get("subagent_id")
        if not isinstance(agent_id, str):
            return None
        call_id = agent_id.rsplit("-", 1)[-1]
        return call_id if call_id.startswith("call_") else None

    @staticmethod
    def _attach_subagent_refs(
        trajectory: Trajectory, subagent_trajectories: list[Trajectory]
    ) -> None:
        for subagent in subagent_trajectories:
            call_id = QwenCode._subagent_call_id(subagent)
            if call_id is None or subagent.trajectory_id is None:
                continue

            for step in trajectory.steps:
                if not step.tool_calls or not any(
                    call.tool_call_id == call_id for call in step.tool_calls
                ):
                    continue

                if step.observation is None:
                    step.observation = Observation(results=[])
                result = next(
                    (
                        item
                        for item in step.observation.results
                        if item.source_call_id == call_id
                    ),
                    None,
                )
                if result is None:
                    result = ObservationResult(source_call_id=call_id)
                    step.observation.results.append(result)

                refs = result.subagent_trajectory_ref or []
                refs.append(
                    SubagentTrajectoryRef(
                        trajectory_id=subagent.trajectory_id,
                        session_id=subagent.session_id,
                        extra={
                            "agent_name": (subagent.agent.extra or {}).get(
                                "subagent_name"
                            )
                        },
                    )
                )
                result.subagent_trajectory_ref = refs
                break

    def _collect_subagent_transcript(
        self,
        transcript_path: Path,
        trajectories: dict[str, Trajectory],
        parent_ids: dict[str, str | None],
    ) -> None:
        events = self._parse_jsonl_file(transcript_path)
        if not events:
            return

        metadata: dict[str, Any] = {}
        metadata_path = self._contained_file(transcript_path.with_suffix(".meta.json"))
        try:
            loaded_metadata = (
                json.loads(metadata_path.read_text()) if metadata_path else None
            )
            if isinstance(loaded_metadata, dict):
                metadata = loaded_metadata
        except (OSError, ValueError, RecursionError):
            pass

        agent_id = metadata.get("agentId")
        if not isinstance(agent_id, str):
            agent_id = next(
                (
                    value
                    for event in events
                    if isinstance((value := event.get("agentId")), str)
                ),
                None,
            )
        if not agent_id or agent_id in trajectories:
            return

        agent_name = metadata.get("agentType") or metadata.get("subagentName")
        if not isinstance(agent_name, str):
            agent_name = next(
                (
                    value
                    for event in events
                    if isinstance((value := event.get("agentName")), str)
                ),
                None,
            )

        parent_agent_id = metadata.get("parentAgentId")
        if not isinstance(parent_agent_id, str):
            parent_agent_id = None

        trajectory = self._convert_events_to_trajectory(
            events,
            trajectory_id=agent_id,
            agent_extra={
                "subagent_id": agent_id,
                "subagent_name": agent_name,
                "parent_agent_id": parent_agent_id,
            },
        )
        if trajectory is None:
            return
        trajectories[agent_id] = trajectory
        parent_ids[agent_id] = parent_agent_id

    def _load_subagent_trajectories(self, session_path: Path) -> list[Trajectory]:
        session_id = session_path.stem
        project_dir = session_path.parent.parent
        subagents_dir = self._contained_dir(project_dir / "subagents" / session_id)
        if subagents_dir is None:
            return []

        trajectories: dict[str, Trajectory] = {}
        parent_ids: dict[str, str | None] = {}

        for path in sorted(subagents_dir.glob("agent-*.jsonl")):
            if (transcript_path := self._contained_file(path)) is None:
                continue
            # Skip failures per file: one malformed transcript must not
            # discard its valid siblings.
            try:
                self._collect_subagent_transcript(
                    transcript_path, trajectories, parent_ids
                )
            except Exception:
                self.logger.debug(
                    "Skipping malformed Qwen Code subagent transcript "
                    f"{transcript_path.name}"
                )

        built: dict[str, Trajectory] = {}
        building: set[str] = set()
        children_by_parent: dict[str | None, list[str]] = {}
        for child_id, parent_id in parent_ids.items():
            children_by_parent.setdefault(parent_id, []).append(child_id)

        def build_tree(agent_id: str, depth: int = 1) -> Trajectory | None:
            if agent_id in built:
                return built[agent_id]
            if depth > _MAX_SUBAGENT_DEPTH or agent_id in building:
                return None
            building.add(agent_id)

            children = [
                child
                for child_id in children_by_parent.get(agent_id, ())
                if (child := build_tree(child_id, depth + 1)) is not None
            ]
            trajectory = trajectories[agent_id]
            self._attach_subagent_refs(trajectory, children)
            payload = trajectory.to_json_dict()
            if children:
                payload["subagent_trajectories"] = [
                    child.to_json_dict() for child in children
                ]
            built[agent_id] = Trajectory.model_validate(payload)
            building.remove(agent_id)
            return built[agent_id]

        roots = [
            root
            for agent_id, parent_id in parent_ids.items()
            if parent_id not in trajectories
            and (root := build_tree(agent_id)) is not None
        ]
        return roots

    def _embed_subagent_trajectories(
        self, trajectory: Trajectory, session_path: Path
    ) -> Trajectory:
        subagents = self._load_subagent_trajectories(session_path)
        if not subagents:
            return trajectory

        self._attach_subagent_refs(trajectory, subagents)
        payload = trajectory.to_json_dict()
        payload["subagent_trajectories"] = [
            subagent.to_json_dict() for subagent in subagents
        ]
        self._fold_subagent_metrics(payload, subagents)
        return Trajectory.model_validate(payload)

    @staticmethod
    def _sum_subagent_usage(
        subagents: list[Trajectory],
    ) -> tuple[int, int, int, float]:
        """Total prompt/completion/cached tokens and cost over a subagent tree."""
        prompt = completion = cached = 0
        cost = 0.0
        stack = [iter(subagents)]
        visited: set[int] = set()
        while stack and len(visited) < _MAX_SUBAGENT_NODES:
            subagent = next(stack[-1], None)
            if subagent is None:
                stack.pop()
                continue
            if id(subagent) in visited:
                continue
            visited.add(id(subagent))
            if subagent.subagent_trajectories:
                stack.append(iter(subagent.subagent_trajectories))
            fm = subagent.final_metrics
            if fm is not None:
                prompt += _nonneg_int(fm.total_prompt_tokens)
                completion += _nonneg_int(fm.total_completion_tokens)
                cached += _nonneg_int(fm.total_cached_tokens)
                value = fm.total_cost_usd
                if (
                    type(value) is float or type(value) is int
                ) and 0 <= value <= sys.float_info.max - cost:
                    cost += value
        return prompt, completion, cached, cost

    @staticmethod
    def _fold_subagent_metrics(
        payload: dict[str, Any], subagents: list[Trajectory]
    ) -> None:
        """Fold subagent token usage into the root totals.

        `populate_context_post_run()` copies only the root `final_metrics` into
        `AgentContext`, so without this any run that delegates work reports just
        the parent chat's tokens and under-counts the trial.
        """
        prompt, completion, cached, cost = QwenCode._sum_subagent_usage(subagents)
        if not any((prompt, completion, cached, cost)):
            return

        metrics: dict[str, Any] = payload.get("final_metrics") or {}
        for key, value in (
            ("total_prompt_tokens", prompt),
            ("total_completion_tokens", completion),
            ("total_cached_tokens", cached),
            ("total_cost_usd", cost),
        ):
            if value:
                metrics[key] = (metrics.get(key) or 0) + value
        payload["final_metrics"] = metrics

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        trajectory_path = self.logs_dir / "trajectory.json"
        try:
            if trajectory_path.is_symlink() or trajectory_path.is_file():
                trajectory_path.unlink()
        except OSError as exc:
            self.logger.debug(
                f"Failed to remove stale trajectory {trajectory_path}: {exc}"
            )
        session_path = self._find_session_jsonl()
        if session_path is None:
            return
        events = self._parse_jsonl_file(session_path)
        if not events:
            return

        try:
            trajectory = self._convert_events_to_trajectory(events)
        except Exception:
            self.logger.debug("Failed to convert Qwen Code events to trajectory")
            return

        if not trajectory:
            return

        # Embed subagent trajectories separately so that a single malformed
        # subagent transcript falls back to the valid main-session recording
        # instead of discarding it entirely.
        try:
            trajectory = self._embed_subagent_trajectories(trajectory, session_path)
        except Exception:
            self.logger.debug("Failed to embed Qwen Code subagent trajectories")

        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(trajectory_path, flags, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(format_trajectory_json(trajectory.to_json_dict()))
        except OSError as exc:
            self.logger.debug(
                f"Failed to write trajectory file {trajectory_path}: {exc}"
            )

        if trajectory.final_metrics:
            fm = trajectory.final_metrics
            context.cost_usd = fm.total_cost_usd
            context.n_input_tokens = fm.total_prompt_tokens or 0
            context.n_output_tokens = fm.total_completion_tokens or 0
            context.n_cache_tokens = fm.total_cached_tokens or 0

    def _build_register_skills_command(self) -> str | None:
        """Return a shell command that copies skills to Qwen Code's skills directory."""
        if not self.skills_dir:
            return None
        return (
            f"mkdir -p ~/.qwen/skills && "
            f"cp -r {shlex.quote(self.skills_dir)}/* "
            f"~/.qwen/skills/ 2>/dev/null || true"
        )

    def _build_effective_settings(self) -> dict[str, Any]:
        """Merge task MCP servers into the supplied native settings."""
        settings = deepcopy(self._base_settings)
        if not self.mcp_servers:
            return settings
        servers = settings.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError("Qwen Code settings 'mcpServers' must be a JSON object")
        for server in self.mcp_servers:
            if server.transport == "stdio":
                servers[server.name] = {"command": server.command, "args": server.args}
            elif server.transport == "streamable-http":
                servers[server.name] = {"httpUrl": server.url}
            else:  # sse
                servers[server.name] = {"url": server.url}
        return settings

    async def _upload_settings(self, environment: BaseEnvironment) -> None:
        if self.config_source is None and not self.mcp_servers:
            return
        settings = self._build_effective_settings()
        remote_path = "/tmp/qwen-code-settings.json"
        try:
            await self._upload_config_text(
                environment,
                content=json.dumps(settings, indent=2),
                remote_path=remote_path,
                filename="settings.json",
            )
            await self.exec_as_agent(
                environment,
                command=(
                    "mkdir -p ~/.qwen && "
                    f"cp {remote_path} ~/.qwen/settings.json && "
                    "chmod 600 ~/.qwen/settings.json"
                ),
            )
        finally:
            await self.exec_as_root(environment, command=f"rm -f {remote_path}")

    @override
    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        escaped_instruction = shlex.quote(instruction)

        # Start with declarative env vars (api_key → OPENAI_API_KEY, base_url → OPENAI_BASE_URL)
        access = self.model_connection
        env = dict(access.env)

        # Model - use model_name parameter or fallback (matching terminal-bench)
        if self.model_name:
            provider, model = self._parse_model_name(self.model_name)
            if (
                not self.skip_model_parsing
                and provider not in (None, "openai", "qwen")
                and not access.candidate_base_url
            ):
                raise ValueError(
                    f"Qwen Code backend {provider!r} requires an OpenAI-compatible base URL"
                )
            env["OPENAI_MODEL"] = model
        elif "OPENAI_MODEL" in os.environ:
            env["OPENAI_MODEL"] = os.environ["OPENAI_MODEL"]
        else:
            env["OPENAI_MODEL"] = "qwen3-coder-plus"

        skills_command = self._build_register_skills_command()
        if skills_command:
            await self.exec_as_agent(environment, command=skills_command, env=env)

        await self._upload_settings(environment)

        resume_flag = "--continue " if self._resume else ""
        try:
            await self.exec_as_agent(
                environment,
                command=(
                    ". ~/.nvm/nvm.sh; "
                    "qwen --yolo --auth-type openai "
                    '--model "$OPENAI_MODEL" '
                    '--openai-api-key "$OPENAI_API_KEY" '
                    '--openai-base-url "${OPENAI_BASE_URL:-https://api.openai.com/v1}" '
                    f"--chat-recording {resume_flag}"
                    f"--prompt={escaped_instruction} "
                    f"2>&1 | stdbuf -oL tee /logs/agent/qwen-code.txt"
                ),
                env=env,
            )
        finally:
            try:
                await self.exec_as_agent(
                    environment,
                    command="cp -r ~/.qwen/projects/ /logs/agent/qwen-sessions/ 2>/dev/null || true",
                )
            except Exception:
                pass
