"""Utility functions for working with trajectory data."""

import json
import math
import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from harbor.models.agent.context import ModelUsage
from harbor.models.trajectories.step import Step
from harbor.models.trajectories.trajectory import Trajectory

_MAX_TRAJECTORY_NODES = 10_000
_MAX_TRAJECTORY_BYTES = 64 * 1024 * 1024


def _valid_token_count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _valid_cost(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        cost = float(value)
    except OverflowError:
        return None
    return cost if math.isfinite(cost) and cost >= 0 else None


def compute_model_usage(trajectory: Trajectory) -> dict[str, ModelUsage]:
    """Sum per-step token usage by the model that produced each step.

    A step without ``model_name`` is attributed to its trajectory's root
    ``agent.model_name``; steps with neither, or without metrics, are skipped.
    Each embedded trajectory counts once. Invalid token counts count as zero.
    Any token-bearing step without a valid price makes its model's cost unknown.
    Raise ValueError rather than return partial usage if the node limit is exceeded.
    """
    usage: dict[str, ModelUsage] = {}
    unpriced: set[str] = set()
    for step, model_name in _steps_with_model(trajectory):
        metrics = step.metrics
        if model_name is None or metrics is None:
            continue
        total = usage.get(model_name)
        if total is None:
            usage[model_name] = total = ModelUsage()
        prompt = _valid_token_count(metrics.prompt_tokens)
        cached = _valid_token_count(metrics.cached_tokens)
        completion = _valid_token_count(metrics.completion_tokens)
        total.n_input_tokens += prompt
        total.n_cache_tokens += cached
        total.n_output_tokens += completion
        cost = _valid_cost(metrics.cost_usd)
        if cost is not None:
            combined = (total.cost_usd or 0.0) + cost
            if math.isfinite(combined):
                total.cost_usd = combined
            else:
                unpriced.add(model_name)
        elif prompt or cached or completion:
            unpriced.add(model_name)
    for model_name in unpriced:
        usage[model_name].cost_usd = None
    return usage


def _steps_with_model(trajectory: Trajectory) -> Iterator[tuple[Step, str | None]]:
    stack: list[Iterator[Trajectory]] = [iter((trajectory,))]
    visited: set[int] = set()
    while stack:
        current = next(stack[-1], None)
        if current is None:
            stack.pop()
            continue
        if id(current) in visited:
            continue
        if len(visited) >= _MAX_TRAJECTORY_NODES:
            raise ValueError("Trajectory node limit exceeded")
        visited.add(id(current))
        for step in current.steps:
            yield step, step.model_name or current.agent.model_name
        if current.subagent_trajectories:
            stack.append(iter(current.subagent_trajectories))


def _read_trajectory(trajectory_path: Path, root: Path | None) -> str:
    nofollow = getattr(os, "O_NOFOLLOW", None)
    nonblock = getattr(os, "O_NONBLOCK", None)
    if nofollow is None or nonblock is None:
        raise ValueError("Secure trajectory file opening is unavailable")
    parent_fd: int | None = None
    try:
        filename = trajectory_path
        if root is not None:
            root = root.absolute()
            relative = trajectory_path.absolute().relative_to(root)
            if not relative.parts or ".." in relative.parts:
                raise ValueError("Trajectory path must be within root")
            directory = getattr(os, "O_DIRECTORY", None)
            if directory is None:
                raise ValueError("Secure trajectory directory opening is unavailable")
            flags = os.O_RDONLY | directory | nofollow
            parent_fd = os.open(root, flags)
            for part in relative.parts[:-1]:
                child_fd = os.open(part, flags, dir_fd=parent_fd)
                parent_fd, previous_fd = child_fd, parent_fd
                os.close(previous_fd)
            filename = Path(relative.name)

        before = os.lstat(filename, dir_fd=parent_fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_TRAJECTORY_BYTES:
            raise ValueError("Trajectory must be a bounded regular file")
        fd = os.open(filename, os.O_RDONLY | nofollow | nonblock, dir_fd=parent_fd)
        with os.fdopen(fd, "rb") as file:
            opened = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_size > _MAX_TRAJECTORY_BYTES
                or not os.path.samestat(before, opened)
            ):
                raise ValueError("Trajectory file changed or exceeds size limit")
            data = file.read(opened.st_size + 1)
            if len(data) != opened.st_size:
                raise ValueError("Trajectory file changed during read")
        return data.decode("utf-8", errors="replace")
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


def load_model_usage_from_trajectory(
    trajectory_path: Path,
    *,
    root: Path | None = None,
) -> dict[str, ModelUsage] | None:
    """Per-model usage from a bounded ATIF file, or None if invalid or empty.

    If supplied, root confines lookup of the trajectory to its directory tree.
    """
    try:
        trajectory = Trajectory.model_validate_json(
            _read_trajectory(trajectory_path, root), strict=True
        )
        return compute_model_usage(trajectory) or None
    except (
        OSError,
        UnicodeError,
        ValidationError,
        RecursionError,
        ValueError,
        NotImplementedError,
    ):
        return None


def format_trajectory_json(data: dict[str, Any]) -> str:
    """Format trajectory JSON with compact numeric arrays on single lines.

    This formats the JSON with regular indentation but keeps large numeric
    arrays (like prompt_token_ids, completion_token_ids, logprobs) on a single line.

    Args:
        data: Dictionary representation of trajectory data

    Returns:
        Formatted JSON string with compact numeric arrays on single lines
    """
    # First, dump with standard formatting
    json_str = json.dumps(data, indent=2)

    # Compact arrays of numbers: put all elements on a single line
    def compact_numeric_array(match):
        full_match = match.group(0)
        numbers = re.findall(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", full_match)

        if not numbers:
            return full_match

        result = "[" + ", ".join(numbers) + "]"
        return result

    # Match arrays that span multiple lines with numbers (one per line)
    # Pattern: [ followed by whitespace/numbers/commas, ending with ]
    pattern = r"\[\s*\n\s*-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:\s*,\s*\n\s*-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)*\s*\n\s*\]"
    json_str = re.sub(pattern, compact_numeric_array, json_str, flags=re.MULTILINE)

    return json_str
