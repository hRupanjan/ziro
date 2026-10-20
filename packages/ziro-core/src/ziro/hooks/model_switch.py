"""PreModelSwitch / PostModelSwitch (D78): the shared gate behind ``/model``, the picker, resume and
subagent failover. A hook can only refuse or confirm the switch the user asked for; it never picks a
different model or provider (provider and model resolve as one pair)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from langchain_core.messages import AIMessage, BaseMessage
from loguru import logger

from ziro.hooks.models import HookEvent, hook_context
from ziro.hooks.registry import add_pending_context

if TYPE_CHECKING:
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.hooks.runner import HookRunner

Approve = Callable[["InterruptRequest"], Awaitable["InterruptResponse"]]

_REASON_CAP = 300  # a plugin-controlled string shown to the user


class ModelSwitchRefused(ValueError):
    """A PreModelSwitch hook (or the human it asked) refused the switch. A ``ValueError``, so the
    TUI's switch worker already prints it in red."""


def _clean(text: str) -> str:
    from ziro.plugins.text import printable_ascii

    return printable_ascii(text)[:_REASON_CAP]


def model_switch_data(
    from_model: str, to_model: str, requested: str, source: str, messages: Sequence[BaseMessage],
) -> dict[str, object]:
    """The ``event_data`` both events carry. Ziro keeps no prompt-cache price table, so the cache
    fields are the documented defaults."""
    tokens = 0
    for m in reversed(messages):
        if isinstance(m, AIMessage):
            tokens = int(m.usage_metadata["total_tokens"]) if m.usage_metadata else 0
            break
    return {
        "from_model": from_model, "to_model": to_model, "requested_model": requested, "source": source,
        "context_tokens": tokens, "prompt_cache_warm": False, "cache_ttl": "5m",
        "estimated_cache_write_usd": 0, "pricing": "default",
    }


async def gate_model_switch(
    runner: "HookRunner", config: Mapping[str, object], data: dict[str, object],
    approve: Approve | None,
) -> None:
    """Fire PreModelSwitch; raise ``ModelSwitchRefused`` on a deny, or on an ``interrupt`` the human
    (via ``approve``) does not allow. An ``interrupt`` without the ``hitl`` marker is a notice only."""
    pre = await runner.arun(HookEvent.pre_model_switch, hook_context(
        HookEvent.pre_model_switch, config, event_data=data))
    reason = _clean(pre.reason)
    if pre.verb == "deny":
        raise ModelSwitchRefused(reason or "A PreModelSwitch hook refused the switch")
    if pre.verb != "interrupt" or not (pre.payload or {}).get("hitl"):
        return
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    target = _clean(str(data["requested_model"]))
    answer = None
    if approve is not None:
        answer = await approve(InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason=f"A plugin hook asks to confirm the switch to {target}: {reason}",
            payload={"model": target}, options=["allow", "deny"], default_action="deny"))
    if answer is None or answer.action != "allow":
        raise ModelSwitchRefused(reason or "The model switch was not confirmed")


async def post_model_switch(
    runner: "HookRunner", config: Mapping[str, object], thread_id: str, data: dict[str, object],
) -> None:
    """Fire PostModelSwitch; its context is queued for the thread's next turn. Never raises."""
    try:
        post = await runner.arun(HookEvent.post_model_switch, hook_context(
            HookEvent.post_model_switch, config, event_data=data))
        add_pending_context(thread_id, post.context_text)
    except Exception as exc:  # noqa: BLE001 - the switch already happened; a hook cannot undo it
        logger.debug("PostModelSwitch hook failed: {}", type(exc).__name__)


def fire_resume_switch(
    runner: "HookRunner", config: Mapping[str, object], thread_id: str, data: dict[str, object],
) -> None:
    """PostModelSwitch for a restored pair (``switch_thread`` is sync): fire and forget."""
    runner.fire_async(
        HookEvent.post_model_switch,
        hook_context(HookEvent.post_model_switch, config, event_data=data),
        on_done=lambda o: add_pending_context(thread_id, o.context_text))
