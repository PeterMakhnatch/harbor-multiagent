#!/usr/bin/env python3
"""Wrapper to run an nvidia-nat workflow and print the raw text result to stdout.

The nvidia-nat `nat run` CLI uses Rich console formatting which loses text content
when stdout is redirected. This wrapper calls the workflow API directly
and prints the plain text response.

When --trajectory-output <path> is provided, intermediate steps are collected
during workflow execution and converted to an ATIF trajectory JSON file using
NAT's built-in IntermediateStepToATIFConverter.

Usage:
    python3 nemo-agent-run-wrapper.py <config_file> <instruction>
    python3 nemo-agent-run-wrapper.py <config_file> <instruction> --trajectory-output /logs/agent/trajectory.json
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from unicodedata import category
from uuid import uuid4

_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _configure_logging() -> None:
    log_level = os.environ.get("NVIDIA_NAT_LOG_LEVEL", "WARNING").upper()
    log_level = log_level if log_level in _LOG_LEVELS else "WARNING"
    logging.basicConfig(level=getattr(logging, log_level))
    nat_log_level = os.environ.get("NAT_LOG_LEVEL", log_level).upper()
    os.environ["NAT_LOG_LEVEL"] = (
        nat_log_level if nat_log_level in _LOG_LEVELS else log_level
    )


class _InputError(ValueError):
    pass


def _validate_text(value: str, label: str, *, multiline: bool = False) -> None:
    if not value.strip():
        raise _InputError(f"{label} must not be blank")
    allowed = "\t\n\r" if multiline else ""
    if any(category(c) == "Cc" and c not in allowed for c in value):
        raise _InputError(f"{label} contains unsupported control characters")


def _file_path(value: str, label: str, *, output: bool = False) -> Path:
    _validate_text(value, label)
    path = Path(value)
    if ".." in path.parts:
        raise _InputError(f"{label} must not contain parent traversal")
    if output and path.is_symlink():
        raise _InputError(f"{label} must be a regular file and not a symlink")
    if path.exists() and not path.is_file():
        raise _InputError(f"{label} must be a regular file when it exists")
    if output and not path.parent.is_dir():
        raise _InputError("Trajectory parent directory must exist")
    return path


def _write_trajectory(
    intermediate_steps_dicts: list[dict[str, object]], output_path: str
) -> None:
    """Convert intermediate steps to ATIF trajectory and write to JSON file."""
    from nat.plugins.eval.utils.intermediate_step_adapter import IntermediateStepAdapter  # ty: ignore[unresolved-import]
    from nat.utils.atif_converter import IntermediateStepToATIFConverter  # ty: ignore[unresolved-import]

    adapter = IntermediateStepAdapter()
    steps = adapter.validate_intermediate_steps(intermediate_steps_dicts)

    converter = IntermediateStepToATIFConverter()
    atif_trajectory = converter.convert(
        steps,
        session_id=str(uuid4()),
        agent_name="nemo-agent",
    )

    trajectory_dict = atif_trajectory.to_json_dict(exclude_none=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".nemo-trajectory-", dir=Path(output_path).parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            json.dump(trajectory_dict, f, indent=2, ensure_ascii=False)
        os.replace(temporary_path, output_path)
    finally:
        Path(temporary_path).unlink(missing_ok=True)


async def main(
    config_path: str, instruction: str, trajectory_path: str | None = None
) -> None:
    _configure_logging()
    config_file = _file_path(config_path, "Configuration path")
    _validate_text(instruction, "Instruction", multiline=True)
    if trajectory_path is not None:
        trajectory_file = _file_path(trajectory_path, "Trajectory path", output=True)
        if trajectory_file.resolve() == config_file.resolve():
            raise _InputError("Trajectory path must differ from the configuration path")

    from nat.utils.io.yaml_tools import yaml_load  # ty: ignore[unresolved-import]
    from nat.data_models.config import Config  # ty: ignore[unresolved-import]
    from nat.runtime.loader import PluginTypes, discover_and_register_plugins  # ty: ignore[unresolved-import]
    from nat.builder.workflow_builder import WorkflowBuilder  # ty: ignore[unresolved-import]
    from nat.runtime.session import SessionManager  # ty: ignore[unresolved-import]

    # Discover plugins (registers workflow types, LLM providers, etc.)
    discover_and_register_plugins(PluginTypes.COMPONENT)

    # Load and parse config
    config_dict = yaml_load(config_path)
    config = Config(**config_dict)

    async with WorkflowBuilder.from_config(config) as builder:
        session_manager = await SessionManager.create(
            config=config, shared_builder=builder
        )
        async with session_manager.session(user_id="user") as session:
            async with session.run(instruction) as runner:
                # Collect intermediate steps in parallel with execution
                intermediate_task = None
                if trajectory_path:
                    try:
                        from nat.builder.runtime_event_subscriber import (  # ty: ignore[unresolved-import]
                            pull_intermediate,
                        )

                        intermediate_task = asyncio.ensure_future(pull_intermediate())
                    except Exception:
                        print(
                            "[nemo-agent-wrapper] Failed to start trajectory collection:",
                            file=sys.stderr,
                        )

                result = await runner.result()
                # Print raw text result to stdout — no Rich formatting
                print(str(result))

                # Convert intermediate steps to ATIF and write trajectory
                if intermediate_task is not None and trajectory_path is not None:
                    try:
                        intermediate_steps_dicts = await intermediate_task
                        _write_trajectory(intermediate_steps_dicts, trajectory_path)
                    except Exception:
                        print(
                            "[nemo-agent-wrapper] Failed to write trajectory:",
                            file=sys.stderr,
                        )

        await session_manager.shutdown()


if __name__ == "__main__":
    # Parse --trajectory-output flag before joining remaining args as instruction
    trajectory_path = None
    args = sys.argv[1:]
    option_args = args[2:]
    if option_args.count("--trajectory-output") > 1:
        print("--trajectory-output may only be provided once", file=sys.stderr)
        sys.exit(1)
    if "--trajectory-output" in option_args:
        idx = args.index("--trajectory-output", 2)
        if idx + 1 < len(args):
            trajectory_path = args[idx + 1]
            args = args[:idx] + args[idx + 2 :]
        else:
            print("--trajectory-output requires a path argument", file=sys.stderr)
            sys.exit(1)

    if len(args) < 2:
        print(
            f"Usage: {sys.argv[0]} <config_file> <instruction> [--trajectory-output <path>]",
            file=sys.stderr,
        )
        sys.exit(1)

    config_path = args[0]
    instruction = " ".join(args[1:])
    try:
        asyncio.run(main(config_path, instruction, trajectory_path))
    except Exception as exc:
        detail = (
            str(exc)
            if isinstance(exc, _InputError)
            else f"NAT workflow failed ({type(exc).__name__})"
        )
        print(f"[nemo-agent-wrapper] {detail}", file=sys.stderr)
        sys.exit(1)
