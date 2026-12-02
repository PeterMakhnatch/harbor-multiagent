"""Convert a Cline CLI session `messages.json` into an ATIF Trajectory.

Cline persists each run to `~/.cline/data/sessions/<sessionId>/<sessionId>.messages.json`.
Harbor copies that directory into `/logs/agent/sessions/` after the run, and this
module converts the native format into Harbor's ATIF representation.

Native Cline message shape (relevant subset):
  {
    "sessionId": str,
    "messages": [
      {
        "role": "user" | "assistant",
        "content": str | [ content_block, ... ],
        "id": str?,
        "ts": int?,                          # unix millis
        "modelInfo": {"id": str, ...}?,      # assistant only
        "metrics": {                         # assistant only
          "inputTokens": int, "outputTokens": int,
          "cacheReadTokens": int, "cacheWriteTokens": int,
          "cost": float,
        }?,
      },
      ...
    ],
  }

Content block types: "text", "tool_use", "tool_result", "thinking", "image".
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from typing import Any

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


def _nonneg_int(v: Any) -> int | None:
    return v if type(v) is int and v >= 0 else None


def _nonneg_finite_float(v: Any) -> float | None:
    if type(v) in (int, float) and 0 <= v <= sys.float_info.max:
        return float(v)
    return None


def _iso_from_ms(ts: Any) -> str | None:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    if isinstance(ts, float) and not math.isfinite(ts):
        return None
    try:
        return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _split_blocks(
    content: Any,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], str]:
    """Return (text_parts, tool_use_blocks, tool_result_blocks, reasoning_text)."""
    if isinstance(content, str):
        return ([content] if content else [], [], [], "")
    if not isinstance(content, list):
        return ([], [], [], "")

    text_parts: list[str] = []
    tool_uses: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    reasoning_parts: list[str] = []

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                text_parts.append(text)
        elif btype == "thinking":
            text = block.get("text") or block.get("thinking")
            if isinstance(text, str) and text:
                reasoning_parts.append(text)
        elif btype == "tool_use":
            tool_uses.append(block)
        elif btype == "tool_result":
            tool_results.append(block)
        elif btype == "image":
            media_type = block.get("mediaType") or block.get("media_type") or "image"
            text_parts.append(f"[image: {media_type}]")

    return text_parts, tool_uses, tool_results, "\n".join(reasoning_parts).strip()


def _normalize_tool_result_content(content: Any) -> str | None:
    if content is None:
        return None
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


class SessionMetrics(Metrics):
    def add(self, raw: dict[str, Any]) -> Metrics | None:
        metrics = _build_metrics(raw)
        if metrics is None:
            return None
        for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd"):
            if (value := getattr(metrics, key)) is not None:
                setattr(self, key, (getattr(self, key) or 0) + value)
        return metrics

    def totals(self) -> tuple[int | None, int | None, int | None, float | None]:
        cost = _nonneg_finite_float(self.cost_usd)
        return self.prompt_tokens, self.completion_tokens, self.cached_tokens, cost


def _build_metrics(raw: dict[str, Any]) -> Metrics | None:
    if not raw:
        return None
    input_tokens = raw.get("inputTokens")
    output_tokens = raw.get("outputTokens")
    cache_read = raw.get("cacheReadTokens")
    cache_write = raw.get("cacheWriteTokens")
    cost = raw.get("cost")
    extra: dict[str, Any] = {}
    if (cache_write := _nonneg_int(cache_write)) is not None:
        extra["cache_write_tokens"] = cache_write

    metrics = Metrics(
        prompt_tokens=_nonneg_int(input_tokens),
        completion_tokens=_nonneg_int(output_tokens),
        cached_tokens=_nonneg_int(cache_read),
        cost_usd=_nonneg_finite_float(cost),
        extra=extra or None,
    )
    return metrics if any(v is not None for _, v in metrics) else None


def _attach_tool_results(
    steps: list[Step], tool_results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach tool_results to the agent step that issued the matching tool_use.

    Returns any results that could not be matched to a tool_call.
    """
    orphans: list[dict[str, Any]] = []
    for result in tool_results:
        tool_use_id = result.get("tool_use_id")
        target: Step | None = None
        if isinstance(tool_use_id, str):
            for step in reversed(steps):
                if step.source != "agent" or not step.tool_calls:
                    continue
                if any(tc.tool_call_id == tool_use_id for tc in step.tool_calls):
                    target = step
                    break
        if target is None:
            orphans.append(result)
            continue
        obs_result = ObservationResult(
            source_call_id=tool_use_id,
            content=_normalize_tool_result_content(result.get("content")),
        )
        if target.observation is None:
            target.observation = Observation(results=[obs_result])
        else:
            target.observation.results.append(obs_result)
    return orphans


def _join_text(parts: list[str]) -> str:
    return "\n".join(p for p in parts if p).strip()


def convert_messages_to_trajectory(
    messages_doc: Any,
    *,
    agent_name: str,
    agent_version: str,
) -> Trajectory:
    """Convert a parsed Cline `*.messages.json` document into an ATIF Trajectory."""
    if not isinstance(messages_doc, dict):
        raise ValueError("messages.json must contain an object")
    session_id = str(messages_doc.get("sessionId") or "unknown")
    messages = messages_doc.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages.json contains no messages")

    default_model: str | None = None
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            mi = msg.get("modelInfo")
            if isinstance(mi, dict) and isinstance(mi.get("id"), str) and mi["id"]:
                default_model = mi["id"]
                break

    steps: list[Step] = []
    usage = SessionMetrics()

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        ts_iso = _iso_from_ms(msg.get("ts"))

        text_parts, tool_uses, tool_results, reasoning = _split_blocks(content)

        if role == "user":
            if tool_results:
                orphans = _attach_tool_results(steps, tool_results)
                if orphans:
                    # Unmatched tool_results get folded into the message text so
                    # no data is silently dropped.
                    text_parts.append(
                        json.dumps(
                            [
                                {
                                    "tool_use_id": o.get("tool_use_id"),
                                    "content": o.get("content"),
                                }
                                for o in orphans
                            ],
                            ensure_ascii=False,
                        )
                    )
            message_text = _join_text(text_parts)
            if not message_text:
                continue
            steps.append(
                Step(
                    step_id=len(steps) + 1,
                    timestamp=ts_iso,
                    source="user",
                    message=message_text,
                )
            )
        elif role == "assistant":
            metrics_raw = (
                msg.get("metrics") if isinstance(msg.get("metrics"), dict) else {}
            )
            metrics = usage.add(metrics_raw or {})

            model_info = (
                msg.get("modelInfo") if isinstance(msg.get("modelInfo"), dict) else {}
            )
            if model_info and not isinstance(model_info.get("id"), str):
                model_info = None

            tool_calls_list: list[ToolCall] | None = None
            if tool_uses:
                tool_calls_list = []
                for i, tu in enumerate(tool_uses):
                    raw_id = tu.get("id")
                    tool_call_id = (
                        raw_id
                        if isinstance(raw_id, str) and raw_id
                        else f"tc_{len(steps) + 1}_{i}"
                    )
                    arguments = (
                        tu.get("input") if isinstance(tu.get("input"), dict) else {}
                    )
                    tool_calls_list.append(
                        ToolCall(
                            tool_call_id=tool_call_id,
                            function_name=str(tu.get("name") or "unknown"),
                            arguments=arguments,  # ty: ignore[invalid-argument-type]
                        )
                    )

            steps.append(
                Step(
                    step_id=len(steps) + 1,
                    timestamp=ts_iso,
                    source="agent",
                    model_name=(model_info.get("id") if model_info else None)
                    or default_model,
                    message=_join_text(text_parts),
                    reasoning_content=reasoning or None,
                    tool_calls=tool_calls_list,
                )
            )
            # Attach metrics after construction to keep field ordering tidy.
            steps[-1].metrics = metrics

    if not steps:
        raise ValueError("No convertible messages found")

    prompt, completion, cached, cost = usage.totals()
    final_metrics = FinalMetrics(
        total_prompt_tokens=prompt,
        total_completion_tokens=completion,
        total_cached_tokens=cached,
        total_cost_usd=cost,
        total_steps=len(steps),
    )

    return Trajectory(
        schema_version="ATIF-v1.6",
        session_id=session_id,
        agent=Agent(
            name=agent_name,
            version=agent_version,
            model_name=default_model,
        ),
        steps=steps,
        final_metrics=final_metrics,
    )
