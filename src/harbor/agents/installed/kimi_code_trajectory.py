"""Convert Kimi Code CLI logs to Harbor's ATIF trajectory model.

Reads the CLI's session journal (``.kimi-code/sessions/<ws>/<session>/agents/
main/wire.jsonl``, wire protocol 1.5: prompt, reasoning, tool calls and results,
per-step usage, timestamps) and falls back to the tee'd stream-json stdout
(``kimi-code.txt``: tool calls and text, no usage; also the only place the CLI
version appears). Output follows the ATIF-v1.7 adapters (claude_code, codex,
opencode).
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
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

logger = logging.getLogger(__name__)

STREAM_JSON_FILENAME = "kimi-code.txt"
KIMI_CODE_HOME_DIRNAME = ".kimi-code"
WIRE_GLOB = "sessions/*/session_*/agents/main/wire.jsonl"
_STEP_END_EXTRA = {  # step.end fields kept on Step.extra, as snake_case
    "finishReason": "finish_reason",
    "providerFinishReason": "provider_finish_reason",
    "messageId": "message_id",
    "llmFirstTokenLatencyMs": "llm_first_token_latency_ms",
    "llmStreamDurationMs": "llm_stream_duration_ms",
}


@dataclass
class _WireStep:
    source: str  # "system" | "user" | "agent"
    time_ms: int | None = None
    text: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)  # by call id
    usage: dict[str, Any] | None = None
    model: str | None = None
    effort: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    turn: int = 0  # ordinal of the ``turn.prompt`` this step belongs to


@dataclass
class _ParsedLog:
    steps: list[_WireStep] = field(default_factory=list)
    session_id: str | None = None
    version: str | None = None
    model: str | None = None
    agent_extra: dict[str, Any] = field(default_factory=dict)
    final_extra: dict[str, Any] = field(default_factory=dict)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Objects from a JSONL file; blank and malformed lines are skipped."""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            obj = json.loads(line, strict=False)
        except (json.JSONDecodeError, RecursionError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _tool_arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments as a dict; stream-json ships them JSON-encoded."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw, strict=False)
        except (json.JSONDecodeError, RecursionError):
            return {"_raw": raw}
        return val if isinstance(val, dict) else {"_value": val}
    return {}


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _nonnegative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _texts(parts: Any) -> list[str]:
    """Text of a kimi content-part list."""
    if not isinstance(parts, list):
        return []
    return [s for p in parts if (s := _string(_as_dict(p).get("text")))]


def _iso(ms: int | float | None) -> str | None:
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return None
    try:
        if not math.isfinite(ms):
            return None
        dt = datetime.fromtimestamp(ms / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _contained(root: Path, path: Path, check: Callable[[Path], bool]) -> Path | None:
    try:
        root_resolved = root.resolve()
        target = path.resolve(strict=True)
        return (
            target if target.is_relative_to(root_resolved) and check(target) else None
        )
    except (OSError, RuntimeError):
        return None


def _contained_file(root: Path, path: Path) -> Path | None:
    return _contained(root, path, Path.is_file)


def _contained_dir(root: Path, path: Path) -> Path | None:
    return _contained(root, path, Path.is_dir)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def wire_log_candidates(logs_dir: Path, session_id: str | None = None) -> list[Path]:
    """Every journal under ``.kimi-code``, most likely current first: the
    ``session_id`` one, then ``session_index.jsonl`` entries newest first, then
    unindexed sessions (a run interrupted before indexing) by mtime."""
    home = _contained_dir(logs_dir, logs_dir / KIMI_CODE_HOME_DIRNAME)
    if home is None:
        return []
    by_sid = {
        p.parents[2].name: p
        for p in home.glob(WIRE_GLOB)
        if _contained_file(logs_dir, p)
    }
    index_path = _contained_file(logs_dir, home / "session_index.jsonl")
    index = _read_jsonl(index_path) if index_path else []
    ordered = []
    for sid in [session_id] + [r.get("sessionId") for r in reversed(index)]:
        if isinstance(sid, str) and sid in by_sid:
            ordered.append(by_sid.pop(sid))
    rest = sorted(by_sid.values(), key=_mtime, reverse=True)
    return ordered + rest


def find_wire_log(logs_dir: Path, session_id: str | None = None) -> Path | None:
    """By session_id, else last session_index.jsonl entry, else newest."""
    return next(iter(wire_log_candidates(logs_dir, session_id)), None)


def parse_stream_json(path: Path) -> _ParsedLog:
    """Each ``assistant`` line is a step; ``tool`` lines attach by call id."""
    parsed = _ParsedLog(final_extra={"source": "stream-json"})
    owner: dict[str, _WireStep] = {}
    for obj in _read_jsonl(path):
        role = obj.get("role")
        if role == "meta":
            if obj.get("type") == "system.version":
                parsed.version = _string(obj.get("version")) or parsed.version
            elif obj.get("type") == "session.resume_hint":
                parsed.session_id = _string(obj.get("session_id")) or parsed.session_id
        elif role == "assistant":
            step = _WireStep(source="agent")
            if content := _string(obj.get("content")):
                step.text.append(content)
            calls = obj.get("tool_calls")
            for tc in calls if isinstance(calls, list) else ():
                if not isinstance(tc, dict):
                    continue
                fn = _as_dict(tc.get("function"))
                call = ToolCall(
                    tool_call_id=str(tc.get("id", "")),
                    function_name=str(fn.get("name", "")),
                    arguments=_tool_arguments(fn.get("arguments")),
                )
                step.calls.append(call)
                owner[call.tool_call_id] = step
            parsed.steps.append(step)
        elif role == "tool":
            call_id = str(obj.get("tool_call_id", ""))
            if call_id in owner and isinstance(obj.get("content"), str):
                owner[call_id].results[call_id] = {"output": obj.get("content")}
    return parsed


def parse_wire(path: Path) -> _ParsedLog:
    """Prompt, harness injections, and one step per ``step.begin``/``step.end``."""
    parsed = _ParsedLog(session_id=path.parents[2].name, final_extra={"source": "wire"})
    current: _WireStep | None = None
    turn_ms = 0
    turn = 0

    def close() -> None:
        nonlocal current
        if current is not None:
            current.turn = turn
            parsed.steps.append(current)
            current = None

    for obj in _read_jsonl(path):
        kind = obj.get("type")
        time_ms = obj.get("time")

        if kind == "metadata":
            parsed.agent_extra["wire_protocol_version"] = obj.get("protocol_version")
        elif kind == "profile.bind":
            parsed.agent_extra.update(
                profile=obj.get("profileName"),
                subagents=obj.get("subagents"),
                active_tools=obj.get("activeToolNames"),
                cwd=_as_dict(obj.get("environmentDisclosure")).get("cwd"),
            )
        elif kind == "permission.set_mode":
            parsed.agent_extra["permission_mode"] = obj.get("mode")
        elif kind == "llm.request":
            model = _string(obj.get("model"))
            parsed.model = model or parsed.model
            if current is not None:
                current.model = model
                current.effort = _string(obj.get("thinkingEffort"))
        elif kind == "turn.prompt":
            close()
            turn += 1
            step = _WireStep("user", time_ms, text=_texts(obj.get("input")), turn=turn)
            step.extra["turn_id"] = obj.get("turnId")
            parsed.steps.append(step)
        elif kind == "usage.record":
            # Written before step.end; keeps the tokens if the run dies in between.
            if current is not None and current.usage is None:
                usage = obj.get("usage")
                if isinstance(usage, dict):
                    current.usage = usage
        elif kind == "context.append_message":
            # Only harness injections; the prompt itself came via turn.prompt.
            msg = _as_dict(obj.get("message"))
            origin = _as_dict(msg.get("origin"))
            if origin.get("kind") == "injection":
                close()
                step = _WireStep(
                    "system", time_ms, text=_texts(msg.get("content")), turn=turn
                )
                step.extra["origin"] = {
                    "kind": "injection",
                    "variant": origin.get("variant"),
                }
                parsed.steps.append(step)
        elif kind == "turn.ended":
            close()
            turn_ms += _nonnegative_int(obj.get("durationMs")) or 0
        elif kind == "context.append_loop_event":
            ev = obj.get("event")
            if not isinstance(ev, dict):
                continue
            et = ev.get("type")
            if et == "step.begin":
                close()
                current = _WireStep(
                    "agent",
                    time_ms,
                    extra={"turn_id": ev.get("turnId"), "step": ev.get("step")},
                )
                continue
            # Local alias: ``close()`` rebinds ``current``, which defeats narrowing.
            step = current if current is not None else _WireStep("agent", time_ms)
            current = step
            if et == "content.part":
                part = _as_dict(ev.get("part"))
                if part.get("type") == "think" and (
                    think := _string(part.get("think"))
                ):
                    step.reasoning.append(think)
                elif text := _string(part.get("text")):
                    step.text.append(text)
            elif et == "tool.call":
                step.calls.append(
                    ToolCall(
                        tool_call_id=str(ev.get("toolCallId", "")),
                        function_name=str(ev.get("name", "")),
                        arguments=_tool_arguments(ev.get("args")),
                    )
                )
            elif et == "tool.result":
                res = ev.get("result")
                step.results[str(ev.get("toolCallId", ""))] = (
                    res if isinstance(res, dict) else {"output": res}
                )
            elif et == "step.end":
                step.usage = _as_dict(ev.get("usage")) or step.usage
                step.extra.update(
                    {dst: ev[src] for src, dst in _STEP_END_EXTRA.items() if src in ev}
                )
                close()
    close()

    parsed.agent_extra = {k: v for k, v in parsed.agent_extra.items() if v is not None}
    if turn_ms:
        parsed.final_extra["total_turn_duration_ms"] = turn_ms
    return parsed


def _build_observation(step: _WireStep) -> Observation | None:
    results = []
    for call in step.calls:
        res = step.results.get(call.tool_call_id)
        if res is None:
            continue
        output = res.get("output")
        if output is not None and not isinstance(output, str):
            output = json.dumps(output, ensure_ascii=False)
        extra = {}
        if (duration := _nonnegative_int(res.get("durationMs"))) is not None:
            extra["duration_ms"] = duration
        if res.get("isError") is True:
            extra["is_error"] = True
        results.append(
            ObservationResult(
                source_call_id=call.tool_call_id, content=output, extra=extra or None
            )
        )
    return Observation(results=results) if results else None


def _build_metrics(usage: dict[str, Any] | None) -> Metrics | None:
    """prompt_tokens is all input (as kimi_cli); cache counts also go in extra."""
    if not isinstance(usage, dict):
        return None
    usage = {
        key: count
        for key in ("inputOther", "inputCacheRead", "inputCacheCreation", "output")
        if (count := _nonnegative_int(usage.get(key))) is not None
    }
    if not usage:
        return None
    cache_read = usage.get("inputCacheRead") or 0
    cache_creation = usage.get("inputCacheCreation") or 0
    extra = {
        k: v
        for k, v in {
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_creation,
        }.items()
        if v
    }
    return Metrics(
        prompt_tokens=(usage.get("inputOther") or 0) + cache_read + cache_creation,
        completion_tokens=usage.get("output") or 0,
        cached_tokens=cache_read or None,
        extra=extra or None,
    )


def _pricing_key(model: str) -> str | None:
    """LiteLLM key for ``model``. ``moonshotai/x`` (the vendor's own slug) and
    bare ``x`` are priced as ``moonshot/x``; other prefixes must match as-is."""
    import litellm

    provider, _, bare = model.rpartition("/")
    keys = [model]
    if provider in ("", "moonshot", "moonshotai"):
        keys += [bare, f"moonshot/{bare}"]
    return next((k for k in keys if litellm.model_cost.get(k)), None)


def estimate_cost_usd(steps: list[Step]) -> float | None:
    """LiteLLM estimate (the CLI reports no cost), stamped per step too.
    All-or-nothing: None if any step is unpriceable."""
    try:
        import litellm
    except ImportError:
        return None

    priced: list[tuple[Metrics, float]] = []
    for step in steps:
        m = step.metrics
        if (
            m is None
            or not step.model_name
            or not (m.prompt_tokens or m.completion_tokens)
        ):
            continue
        key = _pricing_key(step.model_name)
        if key is None:
            logger.debug("No LiteLLM pricing for %r", step.model_name)
            return None
        extra = m.extra or {}
        try:
            prompt_cost, completion_cost = litellm.cost_per_token(
                model=key,
                prompt_tokens=m.prompt_tokens or 0,
                completion_tokens=m.completion_tokens or 0,
                cache_read_input_tokens=extra.get("cache_read_input_tokens", 0),
                cache_creation_input_tokens=extra.get("cache_creation_input_tokens", 0),
            )
            cost = float(prompt_cost + completion_cost)
        except Exception as exc:  # noqa: BLE001 - pricing is best-effort
            logger.debug("LiteLLM could not price %r: %s", key, exc)
            return None
        if not math.isfinite(cost) or cost < 0:
            return None
        priced.append((m, cost))

    total = sum(cost for _, cost in priced)
    if not priced or not math.isfinite(total) or total < 0:
        return None
    for m, cost in priced:
        m.cost_usd = cost
    return total


def to_trajectory(
    parsed: _ParsedLog,
    *,
    agent_name: str,
    agent_version: str | None,
    model_name: str | None,
) -> Trajectory | None:
    if not parsed.steps:
        return None

    # One ``--prompt`` invocation is one turn; earlier turns in a ``--continue``d
    # session are context carried over from previous steps (as in pi.py).
    last_turn = max(s.turn for s in parsed.steps)
    steps: list[Step] = []
    totals = {"prompt": 0, "completion": 0, "cache_read": 0, "cache_creation": 0}
    for i, s in enumerate(parsed.steps, start=1):
        copied = s.turn < last_turn
        kwargs: dict[str, Any] = {
            "step_id": i,
            "timestamp": _iso(s.time_ms),
            "source": s.source,
            "message": "".join(s.text),
            "extra": s.extra or None,
            "is_copied_context": True if copied else None,
        }
        if s.source == "agent":
            kwargs.update(
                model_name=s.model or parsed.model or model_name,
                reasoning_effort=s.effort,
                reasoning_content="".join(s.reasoning) or None,
                tool_calls=s.calls or None,
                observation=_build_observation(s),
                llm_call_count=1,
            )
            if (m := _build_metrics(s.usage)) is not None:
                kwargs["metrics"] = m
                if not copied:
                    totals["prompt"] += m.prompt_tokens or 0
                    totals["completion"] += m.completion_tokens or 0
                    totals["cache_read"] += m.cached_tokens or 0
                    totals["cache_creation"] += (m.extra or {}).get(
                        "cache_creation_input_tokens", 0
                    )
        steps.append(Step(**kwargs))

    current = [st for st in steps if not st.is_copied_context]
    usage_seen = any(st.metrics for st in current)
    final_extra = dict(parsed.final_extra)
    if usage_seen:
        final_extra["total_cache_read_input_tokens"] = totals["cache_read"]
        final_extra["total_cache_creation_input_tokens"] = totals["cache_creation"]
    cost = estimate_cost_usd(current)
    if cost is not None:
        final_extra["cost_source"] = "litellm_estimate"

    return Trajectory(
        schema_version="ATIF-v1.7",
        session_id=parsed.session_id or "unknown",
        agent=Agent(
            name=agent_name,
            version=parsed.version or agent_version or "unknown",
            model_name=parsed.model or model_name,
            extra=parsed.agent_extra or None,
        ),
        steps=steps,
        notes=(
            "final_metrics excludes steps marked is_copied_context; copied "
            "steps remain serialized to preserve resumed-session context."
            if len(current) < len(steps)
            else None
        ),
        final_metrics=FinalMetrics(
            total_prompt_tokens=totals["prompt"] if usage_seen else None,
            total_completion_tokens=totals["completion"] if usage_seen else None,
            total_cached_tokens=totals["cache_read"] if usage_seen else None,
            total_cost_usd=cost,
            total_steps=len(current),
            extra=final_extra,
        ),
    )


def _same_invocation(wire: _ParsedLog, stream: _ParsedLog) -> bool:
    """Does the journal's current turn contain what this run's stdout shows?
    Matched on tool-call ids, else on the final assistant text. An absent
    stream has nothing to contradict the journal with."""
    if not stream.steps:
        return True
    last_turn = max(s.turn for s in wire.steps)
    cur = [s for s in wire.steps if s.turn == last_turn and s.source == "agent"]
    stream_ids = {c.tool_call_id for s in stream.steps for c in s.calls}
    wire_ids = {c.tool_call_id for s in cur for c in s.calls}
    if stream_ids or wire_ids:
        return bool(stream_ids & wire_ids)
    return bool(cur) and "".join(cur[-1].text) == "".join(stream.steps[-1].text)


def build_trajectory(
    logs_dir: Path,
    *,
    agent_name: str = "kimi-code",
    agent_version: str | None = None,
    model_name: str | None = None,
) -> Trajectory | None:
    """Journal first, stream-json fallback; ``None`` if neither has a step.
    A journal is only trusted when it is this invocation's: named by the
    stream's ``session.resume_hint``, or shown to contain the stream's output
    (the hint is written last, so an interrupted run has none and may not be
    in ``session_index.jsonl`` yet while an older session is). The stream is
    rewritten per invocation, so when it exists but shows no output nothing
    can be attributed to this run; only a missing stream falls back to the
    most likely journal."""
    logs_dir = Path(logs_dir)
    stream_path = _contained_file(logs_dir, logs_dir / STREAM_JSON_FILENAME)
    stream = parse_stream_json(stream_path) if stream_path else _ParsedLog()
    candidates = wire_log_candidates(logs_dir, stream.session_id)
    if stream.session_id:
        candidates = [p for p in candidates if p.parents[2].name == stream.session_id]
    elif stream_path and not stream.steps:
        candidates = []
    parsed = stream
    for wire_path in candidates:
        wire = parse_wire(wire_path)
        if wire.steps and (
            wire.session_id == stream.session_id or _same_invocation(wire, stream)
        ):
            parsed = wire
            break
    parsed.version = parsed.version or stream.version  # only stdout has it
    return to_trajectory(
        parsed,
        agent_name=agent_name,
        agent_version=agent_version,
        model_name=model_name,
    )
