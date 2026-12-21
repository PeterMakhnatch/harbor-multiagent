"""
Harbor agent that wraps dspy.RLM (Recursive Language Model).

RLM lets an LLM programmatically explore large contexts through a sandboxed Python
REPL. This agent bridges RLM's tools to a harbor environment so the LLM can
exec commands, read/write files, and navigate the codebase inside the container.
"""

from __future__ import annotations

import asyncio
import functools
import json
import math
import re
import shlex
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, override
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from harbor.agents.agent_auth_resolution import (
    ModelConnectionSpec,
    ProviderAccess,
    require_api_key_for_default_endpoint,
)
from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.options import AgentOptions
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.llms.litellm_config import (
    LITELLM_BASE_URL_OVERRIDES,
    litellm_api_base,
    litellm_credential_kwargs,
    litellm_model_name,
)
from harbor.models.agent.context import AgentContext
from harbor.models.agent.name import AgentName
from harbor.models.model_api_format import ModelApiFormat
from harbor.utils.env import (
    is_sensitive_env_key,
    resolve_env_vars,
    sensitive_header_secrets,
)

_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|(?:access|auth)[_-]?token|token|password)\b"
    r"\s*[\"']?\s*[=:]\s*)(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;}&]+)"
)
_AUTHORIZATION_BEARER_RE = re.compile(
    r"(?i)(\bAuthorization\s*:\s*Bearer\s+)([^\s,;]+)"
)


def _validate_text(value: Any, name: str, *, allow_controls: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")  # noqa: TRY004
    if "\0" in value:
        raise ValueError(f"{name} must not contain NUL")
    if not allow_controls and any(
        ord(character) < 32 or 127 <= ord(character) <= 159 for character in value
    ):
        raise ValueError(f"{name} must not contain control characters")
    return value


def _validate_model_name(value: Any, name: str) -> str | None:
    if value is None:
        return None
    value = _validate_text(value, name, allow_controls=False)
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty and have no surrounding whitespace")
    return value


def _validate_base_url(value: Any) -> str | None:
    if value is None:
        return None
    value = _validate_text(value, "base_url", allow_controls=False)
    error = ValueError(
        "base_url must be an absolute HTTP(S) URL with a valid host and port"
    )
    if any(character.isspace() for character in value):
        raise ValueError("base_url must not contain whitespace")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise error from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or (port is not None and port <= 0)
    ):
        raise error
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must not contain embedded credentials")
    return value


def _positive_integer(value: Any, name: str) -> int:
    if isinstance(value, bool):
        value = None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a positive finite integer") from None
    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        raise ValueError(f"{name} must be a positive finite integer")
    return int(number)


def _result_text(result: Any, field: str) -> str | None:
    value = getattr(result, field, None)
    if value is None or isinstance(value, str):
        return value
    return str(value)


def _usage_number(value: Any, *, integer: bool = False) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        if not math.isfinite(value) or value < 0:
            return None
        if integer:
            return int(value) if int(value) == value else None
    except (OverflowError, ValueError):
        return None
    return value


def _json_safe(value: Any, ancestors: tuple[int, ...] = ()) -> Any:
    if id(value) in ancestors:
        return "<circular reference>"
    if isinstance(value, dict):
        nested = (*ancestors, id(value))
        return {str(key): _json_safe(item, nested) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, (*ancestors, id(value))) for item in value]
    return json.loads(json.dumps(value, default=str))


class DspyImportError(ImportError):
    """Raised when dspy is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "dspy is required for the dspy-rlm agent. "
            "Install it with: pip install 'harbor[dspy]'"
        )


@functools.lru_cache(maxsize=1)
def _require_dspy():
    """Lazy-import dspy and raise a clear error if missing."""
    try:
        import dspy

        return dspy
    except ImportError:
        raise DspyImportError()


def _format_exec_result(result: ExecResult, empty_msg: str = "(no output)") -> str:
    """Format an ExecResult into a human-readable string for RLM tools."""
    parts = []
    stdout = _result_text(result, "stdout")
    stderr = _result_text(result, "stderr")
    return_code = getattr(result, "return_code", None)
    if stdout:
        parts.append(stdout)
    if stderr:
        parts.append(f"[stderr] {stderr}")
    if return_code != 0:
        parts.append(f"[exit code {return_code}]")
    return "\n".join(parts) if parts else empty_msg


class EnvironmentToolBridge:
    """
    Bridges synchronous dspy.RLM tool calls to the async harbor environment.

    RLM tools are synchronous callables invoked inside a sandboxed interpreter.
    Harbor environments are fully async. This bridge captures the running event
    loop before RLM execution begins, then uses ``run_coroutine_threadsafe``
    from the executor thread to call back into the async environment.
    """

    def __init__(
        self,
        environment: BaseEnvironment,
        loop: asyncio.AbstractEventLoop,
        cwd: str = "/",
        timeout_sec: int = 30,
    ) -> None:
        self._env = environment
        self._loop = loop
        self._cwd = _validate_text(cwd, "cwd", allow_controls=False)
        self._timeout_sec = _positive_integer(timeout_sec, "timeout_sec")

    def _run_async(self, coro) -> Any:
        """Schedule an async coroutine on the captured loop and block for result.

        Adds a 10-second grace period so the future doesn't time out before the
        command's own timeout is enforced inside the environment.
        """
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=self._timeout_sec + 10)

    def _exec(self, command: str, cwd: str | None = None) -> ExecResult:
        return self._run_async(
            self._env.exec(
                command=command,
                cwd=cwd or self._cwd,
                timeout_sec=self._timeout_sec,
            )
        )

    # ------------------------------------------------------------------
    # Tools exposed to dspy.RLM
    # ------------------------------------------------------------------

    def exec_command(self, command: str, cwd: str | None = None) -> str:
        """Execute a shell command in the environment. Returns stdout+stderr."""
        _validate_text(command, "command")
        if cwd is not None:
            _validate_text(cwd, "cwd", allow_controls=False)
        return _format_exec_result(self._exec(command, cwd))

    def read_file(self, path: str) -> str:
        """Read a file from the environment. Returns file contents."""
        _validate_text(path, "path", allow_controls=False)
        result = self._exec(f"cat {shlex.quote(path)}")
        if getattr(result, "return_code", None) != 0:
            return f"[error] {_result_text(result, 'stderr') or 'file not found'}"
        return _result_text(result, "stdout") or ""

    def write_file(self, path: str, content: str) -> str:
        """Write content to a file in the environment."""
        _validate_text(path, "path", allow_controls=False)
        _validate_text(content, "content")
        # Only single quotes need escaping for single-quoted shell strings.
        # Backslashes are literal inside single quotes, so no doubling needed.
        escaped = content.replace("'", "'\\''")
        # Double-quote the $(dirname ...) substitution so paths containing
        # whitespace survive word-splitting; shlex.quote handles the inner arg.
        result = self._exec(
            f'mkdir -p "$(dirname {shlex.quote(path)})" && '
            f"printf '%s' '{escaped}' > {shlex.quote(path)}"
        )
        if getattr(result, "return_code", None) != 0:
            return f"[error] {_result_text(result, 'stderr') or 'write failed'}"
        return "ok"

    def list_directory(self, path: str = ".") -> str:
        """List files and directories. Returns ls -la output."""
        _validate_text(path, "path", allow_controls=False)
        result = self._exec(f"ls -la {shlex.quote(path)}")
        if getattr(result, "return_code", None) != 0:
            return f"[error] {_result_text(result, 'stderr') or 'directory not found'}"
        return _result_text(result, "stdout") or ""

    def find_files(self, pattern: str, path: str = ".") -> str:
        """Find files matching a glob pattern."""
        _validate_text(pattern, "pattern")
        _validate_text(path, "path", allow_controls=False)
        result = self._exec(
            f"find {shlex.quote(path)} -name {shlex.quote(pattern)} -type f 2>/dev/null | head -50"
        )
        if getattr(result, "return_code", None) != 0:
            return f"[error] {_result_text(result, 'stderr') or 'find failed'}"
        return _result_text(result, "stdout") or "(no matches)"

    def search_content(self, pattern: str, path: str = ".", file_glob: str = "") -> str:
        """Search file contents with grep. Returns matching lines."""
        _validate_text(pattern, "pattern")
        _validate_text(path, "path", allow_controls=False)
        _validate_text(file_glob, "file_glob")
        glob_flag = f"--include={shlex.quote(file_glob)}" if file_glob else ""
        result = self._exec(
            f"grep -rn {glob_flag} {shlex.quote(pattern)} {shlex.quote(path)} 2>/dev/null | head -100"
        )
        if getattr(result, "return_code", None) != 0:
            return "(no matches)"
        return _result_text(result, "stdout") or "(no matches)"

    def apply_patch(self, patch: str) -> str:
        """Apply a unified diff patch. The patch should be in unified diff format."""
        _validate_text(patch, "patch")
        escaped = patch.replace("'", "'\\''")
        return _format_exec_result(
            self._exec(f"printf '%s' '{escaped}' | patch -p1 --no-backup-if-mismatch"),
            empty_msg="patch applied successfully",
        )

    def get_tools(self) -> list[Callable[..., str]]:
        """Return the list of tool callables for dspy.RLM."""
        return [
            self.exec_command,
            self.read_file,
            self.write_file,
            self.list_directory,
            self.find_files,
            self.search_content,
            self.apply_patch,
        ]


class DspyRlmOptions(AgentOptions):
    signature: str = Field(
        default="instruction, file_tree -> solution",
        description="dspy signature. Must define exactly two input fields.",
    )
    max_iterations: int = Field(
        default=20,
        description="Maximum RLM iterations.",
    )
    max_llm_calls: int = Field(
        default=50,
        description="Maximum LLM calls.",
    )
    max_output_chars: int = Field(
        default=10_000,
        description="Maximum tool/output characters.",
    )
    verbose: bool = Field(
        default=False,
        description="Enable verbose RLM logging.",
    )
    tool_timeout_sec: int = Field(
        default=30,
        description="Timeout for environment tool calls.",
    )
    working_dir: str = Field(
        default="/",
        description="Working directory inside the environment.",
    )
    extra_tools: list[Any] | None = Field(
        default=None,
        description="Extra tool callables appended to the RLM tool list.",
    )
    sub_model_name: str | None = Field(
        default=None,
        description="Model name for the RLM sub-LM.",
    )

    @field_validator(
        "max_iterations",
        "max_llm_calls",
        "max_output_chars",
        "tool_timeout_sec",
        mode="before",
    )
    @classmethod
    def validate_positive_integer(cls, value: Any) -> int:
        return _positive_integer(value, "option")

    @field_validator("sub_model_name", mode="before")
    @classmethod
    def validate_sub_model_name(cls, value: Any) -> str | None:
        return _validate_model_name(value, "sub_model_name")

    @field_validator("base_url", mode="before")
    @classmethod
    def validate_base_url(cls, value: Any) -> str | None:
        return _validate_base_url(value)


class DspyRlmAgent(BaseAgent):
    MODEL_CONNECTION = ModelConnectionSpec(
        base_url_destination_names={"default": None},
        base_url_overrides=LITELLM_BASE_URL_OVERRIDES,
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
    """
    Harbor agent backed by dspy.RLM.

    The RLM explores and modifies the codebase inside the harbor environment
    through bridged tool calls (exec_command, read_file, write_file, etc.).
    It runs host-side in an executor thread while tools call back into the
    async environment.

    Requirements:
        - Python: ``pip install 'harbor[dspy]'``
        - System: `Deno <https://docs.deno.com/runtime/getting_started/installation/>`_
          (required by dspy's PythonInterpreter sandbox)
    """

    capabilities = AgentCapabilities(base_url=True, mcp_servers=True)

    options_model = DspyRlmOptions
    options: DspyRlmOptions

    @classmethod
    @override
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None):
        require_api_key_for_default_endpoint(connection, cls.name())

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        signature: str = "instruction, file_tree -> solution",
        max_iterations: int = 20,
        max_llm_calls: int = 50,
        max_output_chars: int = 10_000,
        verbose: bool = False,
        tool_timeout_sec: int = 30,
        working_dir: str = "/",
        extra_tools: list[Callable[..., Any]] | None = None,
        sub_model_name: str | None = None,
        **kwargs,
    ):
        _validate_model_name(model_name, "model_name")
        _validate_text(working_dir, "working_dir", allow_controls=False)
        _validate_text(signature, "signature", allow_controls=False)
        super().__init__(
            logs_dir=logs_dir,
            model_name=model_name,
            signature=signature,
            max_iterations=max_iterations,
            max_llm_calls=max_llm_calls,
            max_output_chars=max_output_chars,
            verbose=verbose,
            tool_timeout_sec=tool_timeout_sec,
            working_dir=working_dir,
            extra_tools=extra_tools,
            sub_model_name=sub_model_name,
            **kwargs,
        )

    @staticmethod
    @override
    def name() -> str:
        return AgentName.DSPY_RLM.value

    @override
    def version(self) -> str | None:
        try:
            dspy = _require_dspy()
            return dspy.__version__
        except (DspyImportError, AttributeError):
            return None

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        """No container-side setup needed — RLM runs host-side."""

    def _augment_instruction(self, instruction: str) -> str:
        """Append MCP server info to the instruction, matching terminus_2 pattern."""
        if not self.mcp_servers:
            return instruction
        mcp_info = (
            "\n\nMCP Servers:\nThe following MCP servers are available for this task.\n"
        )
        for s in self.mcp_servers:
            if s.transport == "stdio":
                args_str = " ".join(s.args)
                mcp_info += (
                    f"- {s.name}: stdio transport, command: {s.command} {args_str}\n"
                )
            else:
                mcp_info += f"- {s.name}: {s.transport} transport, url: {s.url}\n"
        return instruction + mcp_info

    def _build_rlm_input_kwargs(
        self, instruction: str, file_tree: str
    ) -> dict[str, str]:
        """Map Harbor runtime inputs onto the configured dspy signature."""
        # Take the bare field name, dropping any dspy ``name: type``/``name:
        # description`` annotation, so kwargs match the parsed input fields.
        input_fields = [
            field.strip().split(":", maxsplit=1)[0].strip()
            for field in self.options.signature.split("->", maxsplit=1)[0].split(",")
            if field.strip()
        ]
        if len(input_fields) != 2:
            raise ValueError(
                "dspy-rlm signature must define exactly two input fields "
                "(instruction + file_tree semantics), got: "
                f"{self.options.signature!r}"
            )
        return {
            input_fields[0]: instruction,
            input_fields[1]: file_tree,
        }

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        dspy = _require_dspy()

        loop = asyncio.get_running_loop()

        bridge = EnvironmentToolBridge(
            environment=environment,
            loop=loop,
            cwd=self.options.working_dir,
            timeout_sec=self.options.tool_timeout_sec,
        )

        tree_result = await environment.exec(
            command="find . -maxdepth 3 -type f | head -200",
            cwd=self.options.working_dir,
            timeout_sec=15,
        )
        file_tree = _result_text(tree_result, "stdout") or "(empty)"

        lm = self._create_lm(
            dspy,
            litellm_model_name(
                self.model_name,
                model_api_format=self._model_api_format,
                skip_model_parsing=self.skip_model_parsing,
            )
            if self.model_name
            else None,
            **litellm_credential_kwargs(
                self.model_connection, explicit_env=self._extra_env
            ),
            api_base=litellm_api_base(
                self.model_connection, model_api_format=self._model_api_format
            ),
            max_tokens=16_000,
        )
        sub_lm = (
            self._create_lm(dspy, self.options.sub_model_name, max_tokens=8_000)
            if self.options.sub_model_name
            else None
        )

        tools = bridge.get_tools() + (self.options.extra_tools or [])
        rlm = dspy.RLM(
            signature=self.options.signature,
            max_iterations=self.options.max_iterations,
            max_llm_calls=self.options.max_llm_calls,
            max_output_chars=self.options.max_output_chars,
            verbose=self.options.verbose,
            tools=tools,
            sub_lm=sub_lm,
        )

        augmented_instruction = self._augment_instruction(instruction)
        input_kwargs = self._build_rlm_input_kwargs(augmented_instruction, file_tree)

        run_rlm = functools.partial(
            self._execute_rlm,
            dspy_module=dspy,
            rlm=rlm,
            lm=lm,
            input_kwargs=input_kwargs,
        )

        prediction = None
        try:
            prediction = await loop.run_in_executor(None, run_rlm)
            self._save_logs(prediction)
        finally:
            self._populate_context(context, prediction, lm)

    def _create_lm(self, dspy_module, *args, **kwargs):
        try:
            return dspy_module.LM(*args, **kwargs)
        except Exception as error:
            self._redact_exception(error)
            raise

    def _redact_exception(self, error: Exception) -> None:
        error.args = tuple(
            self._redact_text(argument) if isinstance(argument, str) else argument
            for argument in error.args
        )

    def _redact_text(self, text: str) -> str:
        secrets: set[str] = set()
        for name, value in self._extra_env.items():
            if not (is_sensitive_env_key(name) or name == self._model_api_key_name):
                continue
            try:
                resolved = resolve_env_vars({name: value})[name]
            except (TypeError, ValueError):
                continue
            if isinstance(resolved, str) and resolved:
                secrets.add(resolved)
                secrets.update(sensitive_header_secrets(resolved))
        for secret in sorted(secrets, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        text = _AUTHORIZATION_BEARER_RE.sub(r"\1[REDACTED]", text)
        return _CREDENTIAL_ASSIGNMENT_RE.sub(r"\1[REDACTED]", text)

    def _execute_rlm(
        self,
        dspy_module,
        rlm,
        lm,
        input_kwargs: dict[str, str],
    ):
        """Run the RLM forward pass (called from executor thread)."""
        try:
            dspy_module.configure(lm=lm, track_usage=True)
            return rlm(**input_kwargs)
        except Exception as error:
            self._redact_exception(error)
            raise

    def _save_logs(self, prediction) -> None:
        """Save RLM trajectory and solution to the logs directory."""
        logs_dir = self.logs_dir / "rlm"
        logs_dir.mkdir(parents=True, exist_ok=True)

        solution = self._extract_solution(prediction)
        (logs_dir / "solution.txt").write_text(solution, encoding="utf-8")

        trajectory = getattr(prediction, "trajectory", None)
        if trajectory:
            try:
                serialized = json.dumps(trajectory, indent=2, default=str)
            except (TypeError, ValueError):
                serialized = json.dumps(_json_safe(trajectory), indent=2)
            (logs_dir / "trajectory.json").write_text(serialized, encoding="utf-8")

        final_reasoning = getattr(prediction, "final_reasoning", None)
        if final_reasoning:
            (logs_dir / "final_reasoning.txt").write_text(
                str(final_reasoning), encoding="utf-8"
            )

    def _extract_solution(self, prediction) -> str:
        """Extract the solution string from the prediction."""
        try:
            output_fields = list(prediction.keys())
            return (
                str(prediction[output_fields[0]]) if output_fields else str(prediction)
            )
        except (AttributeError, IndexError, KeyError, TypeError):
            return str(prediction)

    def _populate_context(
        self,
        context: AgentContext,
        prediction,
        lm,
    ) -> None:
        """Populate AgentContext with token usage from the RLM run.

        Called in a finally block so it runs even on timeout/crash.
        ``prediction`` may be None if RLM raised before returning.
        """
        if prediction is None:
            return
        try:
            usage = prediction.get_lm_usage()
            if usage:
                total_input = 0
                total_output = 0
                for lm_usage in usage.values():
                    if not isinstance(lm_usage, dict):
                        continue
                    input_tokens = _usage_number(
                        lm_usage.get("input_tokens", 0), integer=True
                    )
                    output_tokens = _usage_number(
                        lm_usage.get("output_tokens", 0), integer=True
                    )
                    total_input += input_tokens or 0
                    total_output += output_tokens or 0
                context.n_input_tokens = int(total_input)
                context.n_output_tokens = int(total_output)
        except (AttributeError, TypeError):
            pass

        try:
            costs = [
                _usage_number(entry.get("cost", 0))
                for entry in lm.history
                if isinstance(entry, dict)
            ]
            cost = sum(value for value in costs if value is not None)
            if cost > 0 and math.isfinite(cost):
                context.cost_usd = cost
        except (AttributeError, TypeError):
            pass

        try:
            trajectory = getattr(prediction, "trajectory", None)
            if trajectory:
                context.metadata = context.metadata or {}
                context.metadata["rlm_trajectory_steps"] = len(trajectory)
        except (AttributeError, TypeError, ValueError):
            pass
