"""Headless DeerFlow runner used by the DeerFlow installed agent.

The stock ``deerflow --json`` CLI hardcodes ``DeerFlowClient`` defaults, so this
runner constructs the client with the runtime flags. It writes the original
NDJSON event stream to stdout and a compact result summary to the path in
``DEERFLOW_SUMMARY_PATH``. Provider failures that DeerFlow converts into fallback
messages are restored to non-zero exits so the host can classify and retry them.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

_SUMMARY_SCHEMA_VERSION = 1
_DEFAULT_SUMMARY_PATH = "/logs/agent/deerflow_summary.json"
_TERMINAL_TASK_EVENTS = {
    "task_completed",
    "task_failed",
    "task_cancelled",
    "task_timed_out",
}


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name, str(default)).lower()
    if value not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
        raise ValueError(f"{name} must be a boolean value")
    return value in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, str(default))
    if not re.fullmatch(r"[0-9]{1,19}", value):
        raise ValueError(f"{name} must be a bounded decimal integer")
    parsed = int(value)
    if not 0 < parsed <= sys.maxsize:
        raise ValueError(f"{name} must fit in a positive platform integer")
    return parsed


def _model_name() -> str:
    value = os.environ.get("DEERFLOW_MODEL_NAME", "harbor-model")
    if not all(re.fullmatch(r"[^\W_][\w.:@+-]*", part) for part in value.split("/")):
        raise ValueError("DEERFLOW_MODEL_NAME must be a valid model identifier")
    return value


def _summary_path() -> Path:
    value = os.environ.get("DEERFLOW_SUMMARY_PATH", _DEFAULT_SUMMARY_PATH)
    if not value.isprintable():
        raise ValueError("invalid DEERFLOW_SUMMARY_PATH")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or not path.name or path.is_dir():
        raise ValueError("invalid DEERFLOW_SUMMARY_PATH")
    return path


def _zero_usage() -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def _normalize_usage(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None

    normalized: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens"):
        token_count = value.get(key, 0)
        if isinstance(token_count, bool) or not isinstance(token_count, int):
            return None
        if token_count < 0:
            return None
        normalized[key] = token_count

    total_tokens = value.get(
        "total_tokens",
        normalized["input_tokens"] + normalized["output_tokens"],
    )
    if isinstance(total_tokens, bool) or not isinstance(total_tokens, int):
        return None
    if total_tokens < 0:
        return None
    normalized["total_tokens"] = total_tokens
    return normalized


def _add_usage(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
    return {
        key: left[key] + right[key]
        for key in ("input_tokens", "output_tokens", "total_tokens")
    }


def _clean_error_field(value: object, *, fallback: str, limit: int) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return fallback


def _find_llm_error(value: Any) -> dict[str, str] | None:
    if isinstance(value, dict):
        additional_kwargs = value.get("additional_kwargs")
        if isinstance(additional_kwargs, dict) and additional_kwargs.get(
            "deerflow_error_fallback"
        ):
            content = value.get("content")
            return {
                "type": _clean_error_field(
                    additional_kwargs.get("error_type"),
                    fallback="LLMError",
                    limit=200,
                ),
                "reason": _clean_error_field(
                    additional_kwargs.get("error_reason"),
                    fallback="generic",
                    limit=200,
                ),
                "detail": _clean_error_field(
                    additional_kwargs.get("error_detail"),
                    fallback=_clean_error_field(
                        content,
                        fallback="LLM provider failed after retries",
                        limit=2_000,
                    ),
                    limit=2_000,
                ),
            }
        for item in value.values():
            found = _find_llm_error(item)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _find_llm_error(item)
            if found is not None:
                return found
    return None


def _record_event_usage(
    event_type: str,
    data: Any,
    *,
    message_usage: dict[str, dict[str, int]],
    anonymous_usage: list[dict[str, int]],
    task_usage: dict[str, dict[str, int]],
) -> dict[str, int] | None:
    if not isinstance(data, dict):
        return None

    if event_type == "end":
        return _normalize_usage(data.get("usage"))

    if event_type == "messages-tuple":
        usage = _normalize_usage(data.get("usage_metadata"))
        if usage is not None:
            message_id = data.get("id")
            if isinstance(message_id, str) and message_id:
                message_usage.setdefault(message_id, usage)
            else:
                anonymous_usage.append(usage)

    if event_type == "custom" and data.get("type") in _TERMINAL_TASK_EVENTS:
        task_id = data.get("task_id")
        usage = _normalize_usage(data.get("usage"))
        if isinstance(task_id, str) and task_id and usage is not None:
            task_usage.setdefault(task_id, usage)
    return None


def _sum_usage(usages: Any) -> dict[str, int]:
    total = _zero_usage()
    for usage in usages:
        total = _add_usage(total, usage)
    return total


def _write_summary(
    *,
    path: Path,
    status: str,
    usage: dict[str, int],
    error: dict[str, str] | None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(
            {
                "schema_version": _SUMMARY_SCHEMA_VERSION,
                "status": status,
                "usage": usage,
                "error": error,
            },
            separators=(",", ":"),
        )
        + "\n"
    )
    descriptor, filename = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _print_llm_error(error: dict[str, str]) -> None:
    if error["reason"] == "quota":
        print(
            "deerflow_runner: specified API usage limits were reached: "
            f"{error['detail']}",
            file=sys.stderr,
        )
        return
    print(
        f"deerflow_runner: LLM provider failure ({error['reason']}): {error['detail']}",
        file=sys.stderr,
    )


def main() -> int:
    # Imported lazily so module-level tests and help/errors do not require the
    # heavyweight harness installation.
    from deerflow.client import DeerFlowClient  # ty: ignore[unresolved-import]
    from langgraph.errors import GraphRecursionError  # ty: ignore[unresolved-import]

    try:
        path = _summary_path()
    except ValueError as exc:
        print(f"deerflow_runner: {exc}", file=sys.stderr)
        return 2
    try:
        message = sys.stdin.read()
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", message):
            raise ValueError("unsafe control characters in instruction on stdin")
        message = message.strip()
        if not message:
            raise ValueError("empty instruction on stdin")
        model = _model_name()
        subagent = _flag("DEERFLOW_SUBAGENT_ENABLED")
        thinking = _flag("DEERFLOW_THINKING_ENABLED", True)
        plan = _flag("DEERFLOW_PLAN_MODE")
        recursion_limit = _int("DEERFLOW_RECURSION_LIMIT", 1000)
    except ValueError as exc:
        error = {
            "type": "ValueError",
            "reason": "runner_error",
            "detail": str(exc),
        }
        _write_summary(
            path=path, status="runner_error", usage=_zero_usage(), error=error
        )
        print(f"deerflow_runner: {error['detail']}", file=sys.stderr)
        return 2

    client = DeerFlowClient(
        model_name=model,
        subagent_enabled=subagent,
        thinking_enabled=thinking,
        plan_mode=plan,
    )

    message_usage: dict[str, dict[str, int]] = {}
    anonymous_usage: list[dict[str, int]] = []
    task_usage: dict[str, dict[str, int]] = {}
    end_usage: dict[str, int] | None = None
    llm_error: dict[str, str] | None = None
    status = "completed"
    runner_error: dict[str, str] | None = None
    return_code = 0

    try:
        for event in client.stream(message, recursion_limit=recursion_limit):
            event_type = str(event.type)
            data = event.data
            sys.stdout.write(
                json.dumps({"type": event_type, "data": data}, default=str)
            )
            sys.stdout.write("\n")
            sys.stdout.flush()

            recorded_end = _record_event_usage(
                event_type,
                data,
                message_usage=message_usage,
                anonymous_usage=anonymous_usage,
                task_usage=task_usage,
            )
            if recorded_end is not None:
                end_usage = recorded_end
            if llm_error is None:
                llm_error = _find_llm_error(data)
    except GraphRecursionError as exc:
        status = "recursion_limit"
        print(
            f"deerflow_runner: recursion limit reached, stopping: {exc}",
            file=sys.stderr,
        )
    except Exception as exc:  # noqa: BLE001 - convert runner crashes to its protocol
        status = "runner_error"
        return_code = 1
        runner_error = {
            "type": type(exc).__name__,
            "reason": "runner_error",
            "detail": str(exc)[:2_000] or type(exc).__name__,
        }
        print(
            f"deerflow_runner: {runner_error['detail']}",
            file=sys.stderr,
        )

    fallback_usage = _sum_usage([*message_usage.values(), *anonymous_usage])
    usage = end_usage if end_usage is not None else fallback_usage
    usage = _add_usage(usage, _sum_usage(task_usage.values()))

    error = runner_error
    if status != "runner_error" and llm_error is not None:
        status = "llm_error"
        return_code = 1
        error = llm_error
        _print_llm_error(llm_error)

    _write_summary(path=path, status=status, usage=usage, error=error)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
