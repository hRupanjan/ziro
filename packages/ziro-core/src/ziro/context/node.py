from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Sequence
from typing import Protocol

from langchain_core.messages import AIMessage, BaseMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger

from ziro.context.env import env_change_note
from ziro.context.render import context_message, render_changes, render_full
from ziro.context.types import ContextPin, ContextProvider, ContextSnapshot, TurnBlocked, TurnContext
from ziro.graph.state import HOOK_BLOCK_TAG, AgentState, extract_text, is_turn_boundary_human, is_turn_start
from ziro.sources import ProfileLike

PROVIDER_TIMEOUT_S = 5.0
ENV_KEY = "env"  # frozen per thread: rendered into the system prompt, never into <ziro-context>
ENV_TAIL_KEY = "env@tail"  # last env version announced through a change note
_BAD_PROVIDER_WARNED: set[str] = set()


class ContextNode(Protocol):
    def __call__(self, state: AgentState, config: RunnableConfig) -> Awaitable[dict[str, object]]: ...


def _ordered_pins(pins: dict[str, ContextPin], providers: Sequence[ContextProvider]) -> list[tuple[str, str]]:
    order = {provider.key: provider.order for provider in providers}
    return [(key, pin["text"]) for key, pin in sorted(pins.items(), key=lambda item: (order.get(item[0], float("inf")), item[0]))
            if key not in (ENV_KEY, ENV_TAIL_KEY)]


def _update_env(pins: dict[str, ContextPin], snap: ContextSnapshot, reset: bool) -> str | None:
    """Freeze the first env snapshot; announce each later version once. Returns the note or None."""
    if reset or ENV_KEY not in pins:
        pins[ENV_KEY] = {"version": snap.version, "text": snap.text}
        pins.pop(ENV_TAIL_KEY, None)
        return None
    last = pins.get(ENV_TAIL_KEY) or pins[ENV_KEY]
    if last["version"] == snap.version:
        return None
    pins[ENV_TAIL_KEY] = {"version": snap.version, "text": snap.text}
    return env_change_note(last["text"], snap.text) or None


def make_context_node(providers: Sequence[ContextProvider], profile: ProfileLike) -> ContextNode:
    ordered = sorted(providers, key=lambda provider: (provider.order, provider.key))

    async def context_node(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        configurable = config.get("configurable", {})
        owner = f"{configurable.get('agent_id') or profile.agent_id}:{configurable.get('flavour') or ''}"
        messages = state.get("messages", [])
        pins: dict[str, ContextPin] = dict(state.get("context") or {})
        if is_turn_start(messages) and state.get("context_owner") != owner:
            pins = {}
        reset = bool(state.get("context_reset"))
        summary = state.get("running_summary") or ""
        if not is_turn_start(messages):
            if not reset:
                return {}
            body = render_full(_ordered_pins(pins, ordered), summary)
            out: dict[str, object] = {"context_reset": False}
            if ENV_TAIL_KEY in pins:  # mid-turn compaction may have dropped the change note: the prompt carries it now
                pins[ENV_KEY] = pins.pop(ENV_TAIL_KEY)
                out["context"] = pins
            if body:
                out["messages"] = [context_message(body, "full")]
            return out

        user_message = next((extract_text(m.content) for m in reversed(messages) if m.type == "human" and is_turn_boundary_human(m)), "")
        turn = TurnContext(config=config, profile=profile, user_message=user_message, todos=list(state.get("todos") or []),
                           messages=tuple(messages), reset=reset, state=dict(state))
        results = await asyncio.gather(
            *(asyncio.wait_for(provider.snapshot(turn), timeout=getattr(provider, "timeout_s", PROVIDER_TIMEOUT_S)) for provider in ordered),
            return_exceptions=True,
        )
        notices = {"turn_notices": list(state.get("turn_notices") or []) + turn.notices} if turn.notices else {}
        blocked = next((r for r in results if isinstance(r, TurnBlocked)), None)
        if blocked is not None:  # pins stay as they were: the refused turn changes no context
            refusal = AIMessage(f"Prompt blocked by hook: {blocked.reason}", additional_kwargs={HOOK_BLOCK_TAG: True})
            # the blocked prompt leaves the thread (it may hold a secret); the refusal is UI-only, agent_node filters it from model input
            erased = [RemoveMessage(id=m.id) for m in reversed(messages) if m.type == "human" and is_turn_boundary_human(m) and m.id][:1]
            return {"messages": [*erased, refusal], **notices}
        changes: list[tuple[str, str | None]] = []
        for provider, result in zip(ordered, results):
            key = provider.key
            if isinstance(result, BaseException):
                logger.warning("context provider {} failed: {}", key, result)
                continue
            if result is not None and not isinstance(result, ContextSnapshot):
                if key not in _BAD_PROVIDER_WARNED:
                    _BAD_PROVIDER_WARNED.add(key)
                    logger.warning("context provider {} returned an invalid snapshot", key)
                continue
            if key == ENV_KEY:
                if result is not None and (note := _update_env(pins, result, reset)):
                    changes.append((key, note))
                continue
            if result is None:
                if pins.pop(key, None) is not None:
                    changes.append((key, None))
                continue
            prior = pins.get(key)
            previous = None if prior is None else ContextSnapshot(
                key, prior["version"], prior["text"],
                ids=tuple(prior["ids"]) if "ids" in prior else None,
            )
            pin: ContextPin = {"version": result.version, "text": result.text}
            if result.ids is not None:
                pin["ids"] = list(result.ids)
            pins[key] = pin
            diff = result.diff(previous)
            if diff is not None:
                changes.append((key, diff))

        full = reset or not state.get("context") or state.get("context_owner") != owner
        body = render_full(_ordered_pins(pins, ordered), summary) if full else render_changes(changes)
        out = {"context": pins, "context_owner": owner, "context_reset": False, **notices}
        if body:
            out["messages"] = [context_message(body, "full" if full else "changes")]
        return out

    return context_node
