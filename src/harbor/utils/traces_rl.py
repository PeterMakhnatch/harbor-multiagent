"""Export Harbor trial trajectories as observation-masked RL training rows.

One JSONL row is written per ``(trial, seat, episode)``. A seat's ATIF steps
become chat turns, and only turns that seat's policy sampled are trainable:

- LLM-sampled ``agent`` steps -> ``assistant`` turns, loss mask ``1``.
- ``system``/``user`` steps, tool results, and teammate/world messages that
  reach the seat as observations -> loss mask ``0`` (``tool`` role when linked
  to a tool call, else ``user``).
- Copied-context and deterministic (``llm_call_count == 0``) agent steps stay
  in the transcript with loss mask ``0``.

Every row has ``format``, ``trial_name``, ``task_name``, ``seat``, ``episode``,
``reward``, ``team_reward``, ``valid``, ``n_prompt_turns`` (turns before the
first agent step), ``loss_mask_by_turn`` (prompt turns included) and
``has_token_ids``; rows with token IDs add aligned ``token_ids`` /
``completion_mask`` / ``logprobs``.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

RL_FORMATS = ("verifiers", "prime-rl", "skyrl", "verl", "c3")
SKIP_REASONS = ("exception", "missing_reward", "missing_trajectory", "empty_steps")


def _load_dict(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def iter_rl_trial_dirs(root: Path, recursive: bool = True) -> Iterator[Path]:
    """Yield trial dirs (``result.json`` beside ``agent/`` or ``seats/``), sorted.

    Trial dirs are never descended into; without ``recursive`` only ``root``
    and its direct children are considered.
    """
    for current, dirnames, filenames in os.walk(root):
        dirnames.sort()
        if "result.json" in filenames and {"agent", "seats"} & set(dirnames):
            dirnames.clear()
            yield Path(current)
        elif not recursive and Path(current) != Path(root):
            dirnames.clear()


def _trajectory_files(directory: Path) -> list[Path]:
    """``trajectory.json`` then ``trajectory.cont-N.json``; no subagent summaries."""
    return sorted(
        (
            p
            for p in directory.glob("trajectory*.json")
            if ".summarization" not in p.name
        ),
        key=lambda p: ([int(n) for n in re.findall(r"\d+", p.name)], p.name),
    )


def discover_seat_trajectories(trial_dir: Path) -> dict[str, list[Path]]:
    """Map each seat to its ordered trajectory files (one file per episode).

    Multi-seat trials are read from ``seats/<seat>/`` and ``agent/seats/<seat>/``
    (each with or without a nested ``agent/``); a trial without seat
    trajectories falls back to ``agent/`` as the single seat ``"agent"``.
    """
    seats: dict[str, list[Path]] = {}
    for seat_root in ("seats", "agent/seats"):
        for seat_dir in sorted((trial_dir / seat_root).glob("*")):
            files = _trajectory_files(seat_dir / "agent") + _trajectory_files(seat_dir)
            if files:
                seats.setdefault(seat_dir.name, []).extend(files)
    if not seats and (files := _trajectory_files(trial_dir / "agent")):
        seats["agent"] = files
    return seats


def _text(content: Any) -> str:
    """Flatten string or ContentPart-list content; media parts become ``[type]``."""
    if not isinstance(content, list):
        return content if isinstance(content, str) else ""
    return "\n".join(
        str(part.get("text") or "")
        if part.get("type") == "text"
        else f"[{part.get('type')}]"
        for part in content
    )


def _is_sampled(step: dict[str, Any]) -> bool:
    """True for agent steps the policy sampled in this episode."""
    return (
        step.get("source") == "agent"
        and not step.get("is_copied_context")
        and step.get("llm_call_count") != 0
    )


def _tool_call(call: dict[str, Any]) -> dict[str, Any]:
    arguments = json.dumps(call.get("arguments") or {}, ensure_ascii=False)
    function = {"name": call.get("function_name"), "arguments": arguments}
    return {"id": call.get("tool_call_id"), "type": "function", "function": function}


def _turns(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert ATIF steps into chat turns tagged with ``role`` and ``trainable``."""
    turns: list[dict[str, Any]] = []
    for step in steps:
        is_agent = step.get("source") == "agent"
        turn: dict[str, Any] = {
            "role": "assistant" if is_agent else step.get("source") or "user",
            "content": _text(step.get("message")),
            "trainable": _is_sampled(step),
        }
        if step.get("reasoning_content"):
            turn["reasoning_content"] = step["reasoning_content"]
        if step.get("tool_calls"):
            turn["tool_calls"] = [_tool_call(call) for call in step["tool_calls"]]
        turns.append(turn)
        for result in (step.get("observation") or {}).get("results") or []:
            call_id = result.get("source_call_id")
            observed: dict[str, Any] = {
                "role": "tool" if call_id else "user",
                "content": _text(result.get("content")),
                "trainable": False,
            }
            if call_id:
                observed["tool_call_id"] = call_id
            turns.append(observed)
    return turns


def _step_list(step: dict[str, Any], *keys: str) -> list[Any] | None:
    """Find a list under ``keys`` in step metrics, metrics extra, or step extra."""
    metrics = step.get("metrics") or {}
    for source in (metrics, metrics.get("extra") or {}, step.get("extra") or {}):
        for key in keys:
            if isinstance(source.get(key), list):
                return source[key]
    return None


def _token_stream(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Rebuild one token sequence with a per-token ``completion_mask``.

    Sampled completion tokens get mask ``1``. A step's prompt token IDs must
    extend the sequence so far; the new prompt tail (tool results, teammate and
    world messages, template tokens) gets mask ``0``. Returns ``{}`` when a
    sampled step lacks completion IDs or the prompt history was rewritten,
    because the masks cannot be aligned then.
    """
    token_ids: list[Any] = []
    mask: list[int] = []
    logprobs: list[Any] = []
    has_logprobs = True
    for step in steps:
        if step.get("source") != "agent":
            continue
        completion = _step_list(step, "completion_token_ids", "token_ids")
        if completion is None:
            if _is_sampled(step):
                return {}
            continue
        prompt = _step_list(step, "prompt_token_ids")
        if prompt is not None:
            if prompt[: len(token_ids)] != token_ids:
                return {}
            tail = prompt[len(token_ids) :]
            token_ids += tail
            mask += [0] * len(tail)
            logprobs += [0.0] * len(tail)
        step_logprobs = _step_list(step, "logprobs")
        if step_logprobs is None or len(step_logprobs) != len(completion):
            has_logprobs = False
            step_logprobs = [0.0] * len(completion)
        token_ids += completion
        mask += [int(_is_sampled(step))] * len(completion)
        logprobs += step_logprobs
    if 1 not in mask:
        return {}
    return {
        "token_ids": token_ids,
        "completion_mask": mask,
        "logprobs": logprobs if has_logprobs else None,
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _team_reward(rewards: dict[str, Any], reward_key: str) -> float | None:
    """``rewards[reward_key]`` when numeric, else the mean of the numeric rewards."""
    if (reward := _number(rewards.get(reward_key))) is not None:
        return reward
    numeric = [n for key in sorted(rewards) if (n := _number(rewards[key])) is not None]
    return sum(numeric) / len(numeric) if numeric else None


def _shape(row: dict[str, Any], turns: list[dict[str, Any]]) -> dict[str, Any]:
    """Add the keys of the row's trainer schema (``row["format"]``)."""
    format, seat, trial_name = row["format"], row["seat"], row["trial_name"]
    split, mask = row["n_prompt_turns"], row["loss_mask_by_turn"]
    rollout = f"{trial_name}:{seat}:{row['episode']}"
    info = {key: row[key] for key in ("trial_name", "task_name", "seat", "episode")}
    if format == "verifiers":
        row["messages"] = turns
        row["loss_mask"] = mask
        row["info"] = info
    elif format == "prime-rl":
        row["prompt"] = turns[:split]
        row["completion"] = turns[split:]
        row["completion_mask_by_turn"] = mask[split:]
        row["rollout_id"] = rollout
    elif format == "skyrl":
        row["messages"] = turns
        row["trainable_masks"] = mask
        row["trajectory_id"] = rollout
        row["agent_name"] = seat
    elif format == "verl":
        row["prompt"] = turns[:split]
        row["response"] = turns[split:]
        row["reward_model"] = {"ground_truth_reward": row["reward"]}
        row["response_mask_by_turn"] = mask[split:]
        row["extra_info"] = info | {"uid": trial_name, "traj_uid": rollout}
    else:
        row["episode_id"] = trial_name
        row["agent_role"] = seat
        row["local_messages"] = turns
        row["trainable_turns"] = [index for index, bit in enumerate(mask) if bit]
        row["seat_reward"] = row["reward"]
    return row


def _trial_rows(
    trial_dir: Path, format: str, seat: str | None, reward_key: str
) -> list[dict[str, Any]] | None:
    """Rows for each seat episode of one trial, or ``None`` without a trajectory.

    ``invalid_reason`` is the first failing ``SKIP_REASONS`` entry: the trial,
    one of its steps or one of its seats recorded an exception; no numeric
    reward; an unreadable trajectory; or no sampled agent step. ``reward`` is
    ``rewards[<seat>]`` when the verifier scored the seat, else the team reward.
    """
    result = _load_dict(trial_dir / "result.json") or {}
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    team_reward = _team_reward(rewards, reward_key)
    nested = [*(result.get("step_results") or []), *(result.get("seat_results") or [])]
    if any(part.get("exception_info") for part in (result, *nested)):
        trial_reason = "exception"
    else:
        trial_reason = "missing_reward" if team_reward is None else None
    seats = discover_seat_trajectories(trial_dir)
    if not seats:
        return None
    rows: list[dict[str, Any]] = []
    for seat_name, files in seats.items():
        if seat not in (None, seat_name):
            continue
        seat_reward = _number(rewards.get(seat_name))
        for episode, path in enumerate(files):
            raw_steps = (_load_dict(path) or {}).get("steps")
            readable = isinstance(raw_steps, list)
            turns = _turns(raw_steps if readable else [])
            mask = [int(turn["trainable"]) for turn in turns]
            roles = [turn["role"] for turn in turns]
            if not readable:
                reason = trial_reason or "missing_trajectory"
            else:
                reason = trial_reason or (None if 1 in mask else "empty_steps")
            tokens = _token_stream(raw_steps if readable else [])
            row = {
                "format": format,
                "trial_name": result.get("trial_name") or trial_dir.name,
                "task_name": result.get("task_name") or "",
                "seat": seat_name,
                "episode": episode,
                "reward": team_reward if seat_reward is None else seat_reward,
                "team_reward": team_reward,
                "valid": reason is None,
                "invalid_reason": reason,
                "n_prompt_turns": (roles + ["assistant"]).index("assistant"),
                "loss_mask_by_turn": mask,
                "has_token_ids": bool(tokens),
                **tokens,
            }
            rows.append(_shape(row, turns))
    return rows


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def export_rl_traces(
    root: Path,
    output: Path,
    *,
    format: str = "verifiers",
    recursive: bool = True,
    valid_only: bool = True,
    seat: str | None = None,
    reward_key: str = "reward",
) -> dict[str, Any]:
    """Write observation-masked RL rows for the trials under ``root`` to ``output``.

    Rows are sorted by ``(trial_name, seat, episode)``. With ``valid_only``,
    rows that fail validity gating are skipped and counted in
    ``skipped_reasons``; otherwise they are written with ``valid=False``.
    Trials without any trajectory file are always skipped.
    """
    root, output = Path(root), Path(output)
    if format not in RL_FORMATS:
        raise ValueError(f"format must be one of: {', '.join(RL_FORMATS)}")
    if output.suffix != ".jsonl":
        raise ValueError(f"output must be a .jsonl file: {output}")
    if not root.is_dir():
        raise FileNotFoundError(f"No such directory: {root}")
    reasons = dict.fromkeys(SKIP_REASONS, 0)
    rows: list[dict[str, Any]] = []
    for trial_dir in iter_rl_trial_dirs(root, recursive):
        trial_rows = _trial_rows(trial_dir, format, seat, reward_key)
        if trial_rows is None:
            reasons["missing_trajectory"] += 1
            continue
        for row in trial_rows:
            if valid_only and not row["valid"]:
                reasons[row["invalid_reason"]] += 1
            else:
                rows.append(row)
    rows.sort(key=lambda row: (row["trial_name"], row["seat"], row["episode"]))
    lines = (json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _write_atomic(output, "".join(lines))
    return {
        "exported_rows": len(rows),
        "invalid_rows": sum(not row["valid"] for row in rows),
        "skipped_rows": sum(reasons.values()),
        "skipped_reasons": reasons,
        "seats": sorted({row["seat"] for row in rows}),
        "format": format,
        "output_path": str(output),
    }
