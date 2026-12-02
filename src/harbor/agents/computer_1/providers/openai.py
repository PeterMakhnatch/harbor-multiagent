"""OpenAI computer-use provider for computer-1.

Drives OpenAI's GA ``computer`` tool through the first-party ``openai`` SDK's
Responses API: the model returns ``computer_call`` items with a batched
``actions[]`` array, the harness executes them and replies with a
``computer_call_output`` carrying the next screenshot, chaining turns via
``previous_response_id``. This is a different surface than chat completions,
so this provider owns its own episode loop (``SelfDrivingProvider``).

Opt in with ``provider='openai'`` and a computer-use-capable model (gpt-5.4+).
This module is imported lazily by the provider registry; a missing ``openai``
dependency surfaces as a friendly ``harbor[computer-1]`` hint.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, cast, override

from openai import AsyncOpenAI

from harbor.agents.computer_1.providers.base import (
    SelfDrivingProvider,
    accumulate_usage,
    get_any,
    metrics_from_llm_response,
    prompt_cache_key,
    usage_from_any,
)
from harbor.agents.computer_1.providers.generic import validate_provider_config
from harbor.agents.computer_1.runtime import ComputerAction
from harbor.llms.base import LLMResponse

if TYPE_CHECKING:
    from harbor.agents.computer_1.computer_1 import Computer1


_BUTTON_TO_ACTION = {
    "left": ("click", None),
    "right": ("right_click", None),
    "middle": ("click", "middle"),
    "wheel": ("click", "middle"),
    "back": ("click", "left"),
    "forward": ("click", "left"),
}

_MODIFIER_KEYS = {"shift", "ctrl", "control", "alt", "option", "super", "cmd", "meta"}
_OUTPUT_TYPES = ("message", "reasoning", "computer_call")


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and value.isprintable() and value.split() == [value]


def _coordinate(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("Invalid OpenAI action coordinate")
    return value


def _valid_keys(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(k, str) and k for k in value)


def translate_openai_action(action: Any) -> ComputerAction | None:
    """Translate one OpenAI computer-tool action into a ``ComputerAction``.

    OpenAI returns coordinates in the pixel space of the screenshot we send
    (the desktop resolution), so they are already desktop pixels
    (``native_prescaled``) and need no rescaling.
    """
    action_type = get_any(action, "type")

    def coord(key: str) -> int:
        return _coordinate(get_any(action, key))

    def modifier() -> str | None:
        keys = get_any(action, "keys", None)
        if keys is not None and not _valid_keys(keys):
            raise ValueError("Invalid OpenAI action keys")
        if isinstance(keys, list):
            for k in keys:
                if str(k).lower() in _MODIFIER_KEYS:
                    return str(k).lower()
        return None

    if action_type == "screenshot":
        return None
    if action_type == "wait":
        return ComputerAction(type="wait")
    if action_type == "click":
        button = get_any(action, "button", "left")
        if not isinstance(button, str) or button.lower() not in _BUTTON_TO_ACTION:
            raise ValueError("Invalid OpenAI action button")
        kind, btn = _BUTTON_TO_ACTION[button.lower()]
        return ComputerAction(
            type=kind, x=coord("x"), y=coord("y"), button=btn, modifier=modifier()
        )
    if action_type == "double_click":
        return ComputerAction(
            type="double_click", x=coord("x"), y=coord("y"), modifier=modifier()
        )
    if action_type == "move":
        return ComputerAction(type="mouse_move", x=coord("x"), y=coord("y"))
    if action_type == "scroll":
        scroll_x = get_any(action, "scroll_x", None)
        if scroll_x is None:
            scroll_x = get_any(action, "scrollX", 0)
        scroll_y = get_any(action, "scroll_y", None)
        if scroll_y is None:
            scroll_y = get_any(action, "scrollY", 0)
        return ComputerAction(
            type="scroll",
            x=coord("x"),
            y=coord("y"),
            scroll_x=_coordinate(scroll_x),
            scroll_y=_coordinate(scroll_y),
            modifier=modifier(),
        )
    if action_type == "type":
        text = get_any(action, "text")
        if not isinstance(text, str):
            raise ValueError("Invalid OpenAI action text")
        return ComputerAction(type="type", text=text)
    if action_type == "keypress":
        keys = get_any(action, "keys", None) or []
        if not keys or not _valid_keys(keys):
            raise ValueError("Invalid OpenAI action keys")
        return ComputerAction(type="keypress", keys=keys)
    if action_type == "drag":
        path = get_any(action, "path", None) or []
        if not isinstance(path, list):
            raise ValueError("Invalid OpenAI drag path")
        points: list[tuple[int, int]] = []
        for p in path:
            px = get_any(p, "x", None)
            py = get_any(p, "y", None)
            if px is None and isinstance(p, (list, tuple)) and len(p) == 2:
                px, py = p[0], p[1]
            points.append((_coordinate(px), _coordinate(py)))
        if len(points) < 2:
            raise ValueError("Invalid OpenAI drag path")
        return ComputerAction(
            type="drag",
            x=points[0][0],
            y=points[0][1],
            end_x=points[-1][0],
            end_y=points[-1][1],
        )
    raise ValueError("Unknown OpenAI computer action")


class OpenAIComputerUseProvider(SelfDrivingProvider):
    """OpenAI GA ``computer`` tool via the SDK Responses API (own loop)."""

    screenshot_format = "webp"
    model_prefixes = ("openai/",)

    def __init__(
        self,
        *,
        model_name: str,
        desktop_width: int,
        desktop_height: int,
        api_key: str | None = None,
        base_url: str | None = None,
        skip_model_parsing: bool = False,
        timeout: float | None = None,
        max_tokens: int | None = None,
    ) -> None:
        api_key = os.environ.get("OPENAI_API_KEY", "") if api_key is None else api_key
        base_url = os.environ.get("OPENAI_BASE_URL") if base_url is None else base_url
        limits = {"timeout": timeout, "max_output_tokens": max_tokens}
        validate_provider_config(
            model_name=model_name, api_key=api_key, base_url=base_url, **limits
        )
        try:
            super().__init__(
                model_name=model_name,
                desktop_width=desktop_width,
                desktop_height=desktop_height,
                skip_model_parsing=skip_model_parsing,
            )
        except ValueError:
            raise ValueError("Invalid OpenAI model route") from None
        validate_provider_config(model_name=self.model_name)
        self._request_options = {
            key: value for key, value in limits.items() if value is not None
        }
        try:
            self._client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        except Exception:
            raise RuntimeError("Could not initialize OpenAI client") from None

    @classmethod
    @override
    def from_agent(cls, agent: "Computer1") -> "OpenAIComputerUseProvider":
        options = getattr(agent, "options", None)
        kwargs = (getattr(options, "llm_kwargs", None) or {}) | (
            getattr(options, "llm_call_kwargs", None) or {}
        )
        return cls(
            model_name=agent._model_name,
            desktop_width=agent._desktop_geometry.desktop_width,
            desktop_height=agent._desktop_geometry.desktop_height,
            api_key=agent.model_connection.api_key,
            base_url=agent.model_connection.execution_base_url,
            skip_model_parsing=agent.skip_model_parsing,
            timeout=kwargs.get("timeout"),
            max_tokens=kwargs.get("max_tokens"),
        )

    def _tools(self) -> list[Any]:
        return [{"type": "computer"}]

    def _cache_key(self, agent: "Computer1") -> str:
        """The trial-scoped ``prompt_cache_key``; see ``base.prompt_cache_key``."""
        return prompt_cache_key(agent._session_id)

    async def _create(self, **kwargs: Any) -> Any:
        kwargs.update(self._request_options)
        try:
            return await self._client.responses.create(**kwargs)
        except Exception:
            raise RuntimeError("OpenAI Responses API request failed") from None

    @override
    async def run_episodes(
        self, agent: "Computer1", instruction: str, initial_screenshot_path: str
    ) -> None:
        session = agent._session
        if session is None:
            raise RuntimeError("Session is not set. Call setup() first.")

        agent._recorder.record_initial_prompt(instruction)
        agent._recorder.publish_snapshot(None, agent._early_termination_reason)

        response = await self._create(
            model=self.model_name,
            tools=self._tools(),
            input=instruction,
            truncation="auto",
            prompt_cache_key=self._cache_key(agent),
        )

        for episode in range(
            agent.options.max_turns
            if agent.options.max_turns is not None
            else 1_000_000
        ):
            agent._n_episodes = episode + 1
            if not await session.is_session_alive():
                agent._early_termination_reason = "runtime_session_dead"
                return

            self._accumulate_usage(agent, response)
            output = get_any(response, "output")
            response_id = get_any(response, "id")
            if (
                not _valid_id(response_id)
                or not isinstance(output, list)
                or get_any(response, "status") not in (None, "completed")
                or get_any(response, "error") is not None
                or any(get_any(i, "type") not in _OUTPUT_TYPES for i in output)
            ):
                raise ValueError("Invalid OpenAI response")
            calls = [i for i in output if get_any(i, "type") == "computer_call"]
            if len(calls) > 1:
                raise ValueError("Invalid OpenAI computer call count")
            computer_call = calls[0] if calls else None
            message_text = self._message_text(output)

            if computer_call is None:
                # No further actions -> final answer.
                self._record_step(agent, episode, message_text, None, response)
                await agent._write_final_answer(message_text)
                agent._early_termination_reason = "task_complete"
                return

            call_id = get_any(computer_call, "call_id")
            actions = get_any(computer_call, "actions")
            pending = get_any(computer_call, "pending_safety_checks")
            if not _valid_id(call_id) or not isinstance(actions, list) or not actions:
                raise ValueError("Invalid OpenAI computer call")
            if pending is not None and not (
                isinstance(pending, list)
                and all(_valid_id(get_any(c, "id")) for c in pending)
            ):
                raise ValueError("Invalid OpenAI safety checks")
            last_action: ComputerAction | None = None
            for action in [translate_openai_action(raw) for raw in actions]:
                if action is None:
                    continue
                try:
                    await session.execute(action)
                except Exception:
                    agent.logger.warning("OpenAI action %s failed", action.type)
                last_action = action

            screenshot_path = await agent._capture_screenshot(
                agent._env_io_dir / f"screenshot_ep{episode}.{agent._screenshot_suffix}"
            )
            self._record_step(
                agent, episode, message_text, last_action, response, [screenshot_path]
            )

            # OpenAI recommends full-resolution PNG screenshots for the
            # computer tool; the recorded artifact stays WebP.
            screenshot_ref = await session.latest_png_data_url()
            call_output: dict[str, Any] = {
                "type": "computer_call_output",
                "call_id": call_id,
                "output": {
                    "type": "computer_screenshot",
                    "image_url": screenshot_ref,
                    "detail": "original",
                },
            }
            if pending:
                call_output["acknowledged_safety_checks"] = pending

            next_input = cast("Any", [call_output])
            response = await self._create(
                model=self.model_name,
                tools=self._tools(),
                previous_response_id=response_id,
                input=next_input,
                truncation="auto",
                prompt_cache_key=self._cache_key(agent),
            )

        agent._early_termination_reason = "max_turns_reached"

    @staticmethod
    def _message_text(output: list[Any]) -> str:
        parts: list[str] = []
        for item in output:
            if get_any(item, "type") != "message":
                continue
            if not isinstance(get_any(item, "content"), list):
                raise ValueError("Invalid OpenAI message content")
            for block in get_any(item, "content", []) or []:
                kind = get_any(block, "type")
                if kind not in ("output_text", "refusal"):
                    raise ValueError("Invalid OpenAI message block")
                text = get_any(block, "text" if kind == "output_text" else "refusal")
                if not isinstance(text, str):
                    raise ValueError("Invalid OpenAI message text")
                if text:
                    parts.append(str(text))
        return "\n".join(parts).strip()

    def _accumulate_usage(self, agent: "Computer1", response: Any) -> None:
        usage = get_any(response, "usage")
        try:
            parsed = usage_from_any(usage)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid OpenAI response usage") from None
        if usage is not None and parsed is None:
            raise ValueError("Invalid OpenAI response usage")
        accumulate_usage(agent._context, parsed)

    def _record_step(
        self,
        agent: "Computer1",
        episode: int,
        message_text: str,
        action: ComputerAction | None,
        response: Any,
        screenshot_paths: list[str] | None = None,
    ) -> None:
        llm_response = LLMResponse(
            content=message_text,
            model_name=self.model_name,
            usage=usage_from_any(get_any(response, "usage", None)),
        )
        agent._recorder.record_agent_step(
            episode,
            llm_response,
            message_text,
            "",
            action,
            action is None,
            message_text,
            screenshot_paths or [],
            metrics_from_llm_response(llm_response),
        )
        agent._recorder.publish_snapshot(None, agent._early_termination_reason)
