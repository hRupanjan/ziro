"""``/side`` (F44 Part C): one tool-less model call over the settled conversation.

Reads the latest checkpoint read-only and writes nothing: no checkpoint, index,
memory or queue. The request reuses the agent node's system prompt and history
builders, so its prefix matches the turn's and the provider's prompt cache applies."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from ziro.code.config import usable_mode
from ziro.graph.nodes import model_input, render_system_prompt
from ziro.graph.state import extract_text
from ziro.state.snapshot import latest_values
from ziro.usage import background_call

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel
    from langgraph.checkpoint.base import BaseCheckpointSaver

    from ziro.sources import ProfileLike
    from ziro.tools.registry import ToolRegistry

SIDE_PREAMBLE = "[Side question. Answer from the conversation so far. No tools are available.]"
NOTHING_YET = "Nothing to ask about yet: this thread has no messages."
THREAD_MOVED = "The conversation switched before the side question ran, so it was not asked. Ask it again."


def drop_dangling(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Drop a tail the provider would reject: an AI tool call still waiting on its
    results (a turn in progress) and any orphan trailing tool results."""
    out = list(messages)
    while out:
        i = len(out)
        while i > 0 and isinstance(out[i - 1], ToolMessage):
            i -= 1
        head = out[i - 1] if i > 0 else None
        calls = (head.tool_calls or []) if isinstance(head, AIMessage) else []
        if not calls:
            return out[:i]  # orphan trailing tool results go too
        answered = {getattr(m, "tool_call_id", None) for m in out[i:]}
        # an id-less call cannot be matched by id: any result after it answers it
        if all(c.get("id") in answered if c.get("id") else i < len(out) for c in calls):
            return out
        out = out[: i - 1]  # drop the dangling AI and its partial results, re-check
    return out


def side_request(system_prompt: str, messages: Sequence[BaseMessage], prior: Sequence[tuple[str, str]],
                 question: str, *, model: str | None, provider: str | None,
                 thread_id: str | None) -> list[BaseMessage]:
    history = model_input(drop_dangling(messages), model=model, provider=provider, thread_id=thread_id).messages
    earlier: list[BaseMessage] = []
    for q, a in prior:
        earlier += [HumanMessage(f"{SIDE_PREAMBLE}\n{q}"), AIMessage(a)]
    return [SystemMessage(system_prompt), *history, *earlier, HumanMessage(f"{SIDE_PREAMBLE}\n{question}")]


async def side_question(thread_id: str, question: str, *, prior: Sequence[tuple[str, str]],
                        checkpointer: BaseCheckpointSaver, llm: BaseChatModel, profile: ProfileLike,
                        registry: ToolRegistry, config: RunnableConfig, model: str | None,
                        provider: str | None) -> str:
    """Answer ``question`` from the thread's latest checkpoint with no tools bound.
    Raises ``ValueError(NOTHING_YET)`` on a thread with no messages."""
    values = await latest_values(checkpointer, thread_id)
    messages = cast("list[BaseMessage]", (values or {}).get("messages") or [])
    if not values or not messages:
        raise ValueError(NOTHING_YET)
    # Sent by the front-ends only, whose turns all have the approval queue that code needs.
    system = render_system_prompt(profile, registry, config.get("configurable") or {}, values, usable_mode(profile)[0])
    request = side_request(system, messages, prior, question, model=model, provider=provider, thread_id=thread_id)
    cfg = RunnableConfig({**config, "run_name": "ziro-side", "tags": [*(config.get("tags") or []), "side"]})
    # The checkpointer is bound to the graph loop; the blocking model call runs off it.
    with background_call(thread_id):
        resp = await asyncio.to_thread(llm.invoke, request, cfg)
    return extract_text(resp.content)
