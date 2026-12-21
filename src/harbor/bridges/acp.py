import json
import os
import shlex
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast, override

from pydantic import BaseModel, ConfigDict

from harbor.agents.protocols import ACPAgentMixin
from harbor.bridges.base import BaseBridge
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.bridge import BridgeConfig
from harbor.utils.scripts import (
    ensure_acp_node_command,
    pinned_bin_wrapper_command,
    safe_bin_symlink_command,
)

ACPX_NPM_VERSION = "0.11.2"
ACPX_CONFIG_FILENAME = ".acpxrc.json"
ACP_TARGET_AGENT_KEY = "target"
DEFAULT_ACPX_TURN_TIMEOUT_SEC = 3600
RESERVED_ACPX_CONFIG_KEYS = frozenset({"agents", "defaultAgent"})
MAX_BRIDGE_FILE_BYTES = 16 * 1024 * 1024
MAX_USAGE_NODES = 100_000
MAX_USAGE_DEPTH = 64

DEFAULT_ACP_PROMPT = """\
## How to talk to the coding agent

A coding agent is connected to this workspace. You talk to it by running the
`acpx` command-line tool in your shell:

- Send it a message with: `acpx prompt "<your message>"`
- `acpx prompt` is the only channel to the coding agent. Your first action must
  send an opening message with that command.
- The command blocks until the coding agent finishes its turn; long waits are normal.
- Run it again to continue the same session, sending exactly one message each time.
- Do not edit files or complete the task yourself. You may inspect the workspace
  read-only to review the coding agent's work.
- When you are satisfied, stop sending messages and end your session."""


class ACPBridgeKwargs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    acpx_config_path: Path | None = None


def validate_acpx_config(config: dict[str, Any] | None) -> None:
    reserved = RESERVED_ACPX_CONFIG_KEYS & (config or {}).keys()
    if reserved:
        raise ValueError(f"Reserved ACPX config keys: {sorted(reserved)}")


def build_acpx_config(
    acp_command: list[str], overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    if not acp_command:
        raise ValueError("acp_command cannot be empty")
    validate_acpx_config(overrides)
    config: dict[str, Any] = {
        "agents": {
            ACP_TARGET_AGENT_KEY: {
                "command": acp_command[0],
                "args": list(acp_command[1:]),
            }
        },
        "defaultAgent": ACP_TARGET_AGENT_KEY,
        "defaultPermissions": "approve-all",
        "ttl": 0,
        "timeout": DEFAULT_ACPX_TURN_TIMEOUT_SEC,
        "format": "quiet",
    }
    config.update(overrides or {})
    return config


def _read_bridge_file(path: Path, *, follow_symlinks: bool = True) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not follow_symlinks:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if not nofollow and path.is_symlink():
            raise ValueError(f"Symlink is not allowed: {path}")
        flags |= nofollow
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        try:
            mode = path.stat(follow_symlinks=follow_symlinks).st_mode
        except OSError:
            raise exc from None
        if not stat.S_ISREG(mode):
            raise ValueError(f"Not a regular file: {path}") from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Not a regular file: {path}")
        with os.fdopen(fd, "rb", closefd=False) as file:
            data = file.read(MAX_BRIDGE_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_BRIDGE_FILE_BYTES:
        raise ValueError(f"File exceeds {MAX_BRIDGE_FILE_BYTES} bytes: {path}")
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def extract_target_usage(session_export: Any) -> dict[str, Any] | None:
    """Return the last token-usage mapping found in an ACP session export."""
    usage_keys = (
        "inputTokens",
        "outputTokens",
        "totalTokens",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cachedTokens",
        "cached_tokens",
    )
    last_usage: dict[str, Any] | None = None

    active: set[int] = set()
    stack: list[tuple[int | None, Iterator[Any]]] = [(None, iter((session_export,)))]
    visited = 0
    while stack and visited < MAX_USAGE_NODES:
        parent_id, children = stack[-1]
        try:
            node = next(children)
        except StopIteration:
            stack.pop()
            if parent_id is not None:
                active.remove(parent_id)
            continue
        visited += 1
        if not isinstance(node, (dict, list)):
            continue
        node_id = id(node)
        if node_id in active:
            continue
        if isinstance(node, dict) and any(key in node for key in usage_keys):
            last_usage = node
        if len(stack) - 1 < MAX_USAGE_DEPTH:
            active.add(node_id)
            stack.append(
                (node_id, iter(node.values() if isinstance(node, dict) else node))
            )

    return last_usage


async def install_acpx(environment: BaseEnvironment) -> None:
    # Install the prerequisites used by the nvm bootstrap. Check them
    # independently because Alpine images may provide curl without bash.
    prep_result = await environment.exec(
        command=(
            '_hb_missing=""; '
            "for _hb_prerequisite in curl bash; do "
            'if ! command -v "$_hb_prerequisite" >/dev/null 2>&1; then '
            '_hb_missing="$_hb_missing $_hb_prerequisite"; '
            "fi; "
            "done; "
            'if [ -n "$_hb_missing" ]; then '
            "set -- $_hb_missing; "
            "if command -v apt-get >/dev/null 2>&1; then "
            'apt-get update && apt-get install -y "$@"; '
            "elif command -v apk >/dev/null 2>&1; then "
            'apk add --no-cache "$@"; '
            "elif command -v dnf >/dev/null 2>&1; then "
            'dnf install -y "$@"; '
            "fi; "
            "fi; "
            "for _hb_prerequisite in curl bash; do "
            'if ! command -v "$_hb_prerequisite" >/dev/null 2>&1; then '
            'echo "Missing ACPX prerequisite: $_hb_prerequisite" >&2; '
            "exit 1; "
            "fi; "
            "done"
        ),
        user="root",
        env={"DEBIAN_FRONTEND": "noninteractive"},
    )
    if prep_result.return_code != 0:
        raise RuntimeError(
            f"Failed to prepare container for ACPX install: {prep_result.stderr}"
        )

    # Install Node 22 if needed and install the pinned ACPX package.
    install_result = await environment.exec(
        command=(
            "set -euo pipefail; "
            '_hb_system_node="$(command -v node 2>/dev/null || true)"; '
            + ensure_acp_node_command()
            + " && "
            f"npm install -g acpx@{ACPX_NPM_VERSION} && "
            'echo "${_hb_system_node:-none}:$(command -v node):$(command -v acpx)"'
        )
    )
    if install_result.return_code != 0:
        raise RuntimeError(f"Failed to install ACPX: {install_result.stderr}")

    lines = (install_result.stdout or "").strip().splitlines()
    binary_paths = lines[-1] if lines else ""
    system_node, node_path, acpx_path = (
        binary_paths.split(":") if binary_paths.count(":") == 2 else ("", "", "")
    )
    if not node_path or not acpx_path:
        raise RuntimeError(
            f"Could not locate node/ACPX binaries after install: {binary_paths!r}"
        )

    # Pin ACPX to its Node version. Only expose Node if none existed before.
    link_command = pinned_bin_wrapper_command(
        node_path, acpx_path, "/usr/local/bin/acpx"
    )
    if system_node == "none":
        link_command += " && " + safe_bin_symlink_command(
            node_path, "/usr/local/bin/node"
        )
    link_result = await environment.exec(command=link_command, user="root")
    if link_result.return_code != 0:
        raise RuntimeError(f"Failed to surface ACPX: {link_result.stderr}")


async def write_acpx_config(
    environment: BaseEnvironment, config: dict[str, Any]
) -> Path:
    content = json.dumps(config, indent=2)
    quoted_content = shlex.quote(content)
    result = await environment.exec(
        command=(
            f"printf '%s' {quoted_content} > \"$(pwd)/{ACPX_CONFIG_FILENAME}\" && "
            f'echo "$(pwd)/{ACPX_CONFIG_FILENAME}"'
        )
    )
    if result.return_code != 0:
        raise RuntimeError(f"Failed to write {ACPX_CONFIG_FILENAME}: {result.stderr}")
    return Path((result.stdout or "").strip())


class ACPBridge(BaseBridge):
    def __init__(self, config: BridgeConfig, agent) -> None:
        super().__init__(config, agent)
        if not isinstance(agent, ACPAgentMixin):
            raise TypeError(f"Agent '{agent.name()}' does not implement ACPAgentMixin")
        self._acp_agent = cast(ACPAgentMixin, agent)
        self._kwargs = ACPBridgeKwargs.model_validate(config.kwargs)
        self._prompt = (
            _read_bridge_file(config.prompt_path)
            if config.prompt_path is not None
            else DEFAULT_ACP_PROMPT
        )
        self._acpx_overrides = self._load_acpx_config()

    @classmethod
    @override
    def input_files(cls, config: BridgeConfig) -> dict[str, Path]:
        path = ACPBridgeKwargs.model_validate(config.kwargs).acpx_config_path
        return {"acpx_config_path": path} if path is not None else {}

    def _load_acpx_config(self) -> dict[str, Any]:
        path = self._kwargs.acpx_config_path
        if path is None:
            return {}
        try:
            value = json.loads(_read_bridge_file(path))
        except OSError as exc:
            raise FileNotFoundError(
                f"ACPX config path given but file not found: {path}"
            ) from exc
        except RecursionError as exc:
            raise ValueError(f"ACPX config nesting too deep: {path}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"ACPX config must contain a JSON object: {path}")
        validate_acpx_config(value)
        return value

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        await install_acpx(environment)
        await self._acp_agent.acp_install(environment)
        config = build_acpx_config(self._acp_agent.acp_command(), self._acpx_overrides)
        await write_acpx_config(environment, config)
        result = await environment.exec("acpx sessions ensure")
        if result.return_code != 0:
            raise RuntimeError(
                f"Failed to start the ACP session for the target agent: {result.stderr}"
            )

    @override
    def prompt(self) -> str:
        return self._prompt

    @override
    def env(self) -> dict[str, str]:
        return self._acp_agent.acp_env()

    @override
    async def export_trajectory(
        self, environment: BaseEnvironment, output_path: Path
    ) -> None:
        close_result = await environment.exec("acpx sessions close")
        if close_result.return_code != 0:
            self._agent.logger.debug(
                "ACPX session close failed before export: %s", close_result.stderr
            )

        container_path = (
            self._agent.environment_logs_dir / output_path.name
        ).as_posix()
        result = await environment.exec(
            f"acpx sessions export --output {shlex.quote(container_path)}"
        )
        if result.return_code != 0:
            raise RuntimeError(f"ACPX session export failed: {result.stderr}")
        if not environment.is_path_mounted(container_path, output_path):
            await environment.download_file(container_path, output_path)

    @override
    def enrich_context(self, context: AgentContext, trajectory_path: Path) -> None:
        try:
            value = json.loads(_read_bridge_file(trajectory_path, follow_symlinks=False))
            if not isinstance(value, dict):
                return
            usage = extract_target_usage(value)
        except (OSError, ValueError, RecursionError):
            return
        if usage is not None:
            metadata = context.metadata or {}
            metadata.setdefault("acp_target_usage", usage)
            context.metadata = metadata

    @override
    async def teardown(self, environment: BaseEnvironment) -> None:
        await self._acp_agent.acp_teardown(environment)
