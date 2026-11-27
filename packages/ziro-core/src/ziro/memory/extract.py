"""Background memory extraction (C4, spec 3.8).

An LLM proposes ``MemoryDraft``s from completed turns and from a span about to
be compacted away; each passes save validation before the provider sees it. The
work runs off the turn's critical path, so its tasks live in a module-level
registry keyed by thread id (the ``tools/bg_shell_store`` precedent: there is
no ``Agent`` instance on the CLI paths) and ``drain_extractions`` runs wherever
a graph loop ends. Failures go to ``logger.warning`` only; nothing is written
to stdout or stderr from the graph thread.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import json
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Protocol

from langchain_core.messages import AIMessage, BaseMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger
from pydantic import BaseModel, TypeAdapter, ValidationError

from ziro.compaction.summarizer import _render_transcript
from ziro.core.aio import call
from ziro.graph.state import AgentState, extract_text, is_synthetic_human
from ziro.llm.adapter import LLMAdapter
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import (
    Accepted,
    MemoryDraft,
    MemoryIndex,
    MemoryProvider,
    Merged,
    Scope,
    render_entry,
)
from ziro.memory.reflection import _strip_fence
from ziro.memory.scopes import resolve_scopes
from ziro.memory.validation import validate_draft
from ziro.memory.write_scopes import write_kinds
from ziro.sources import ProfileLike

EXTRACT_TIMEOUT_S: float = 60.0

_TASKS: dict[str, set[asyncio.Task[None]]] = {}

# The run config an extraction's LLM call is traced under, set per scheduled task.
_TRACE: contextvars.ContextVar[RunnableConfig | None] = contextvars.ContextVar("extract_trace", default=None)


def trace_config(config: RunnableConfig) -> RunnableConfig | None:
    """A root-run config for a background extraction, from the turn's ``config``.

    Takes the turn's callback handlers (not its manager, whose parent run is the
    turn's closed trace) and its Langfuse session and user ids, so the call shows up
    as its own trace in the same session. ``None`` when the turn was not traced.
    """
    raw = config.get("callbacks")
    handlers = list(raw) if isinstance(raw, list) else list(getattr(raw, "inheritable_handlers", None) or [])
    if not handlers:
        return None
    meta = {k: v for k, v in (config.get("metadata") or {}).items() if k.startswith("langfuse_")}
    return RunnableConfig(callbacks=handlers, metadata=meta, run_name="memory_extraction")


async def _guarded(coro: Coroutine[object, object, object], timeout: float) -> None:
    try:
        await asyncio.wait_for(coro, timeout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - extraction must never fail a turn
        logger.warning("memory extraction failed: {!r}", exc)


def schedule_extraction(
    thread_id: str,
    coro: Coroutine[object, object, object],
    *,
    timeout: float = EXTRACT_TIMEOUT_S,
    trace: RunnableConfig | None = None,
) -> asyncio.Task[None]:
    """Run ``coro`` in the background on the running loop, tracked by ``thread_id``.

    ``trace`` (see ``trace_config``) is what the default extractor's LLM call runs under.
    """
    ctx = contextvars.copy_context()
    ctx.run(_TRACE.set, trace)
    task = asyncio.get_running_loop().create_task(_guarded(coro, timeout), context=ctx)
    tasks = _TASKS.setdefault(thread_id, set())
    tasks.add(task)

    def _forget(done: asyncio.Task[None]) -> None:
        tasks.discard(done)
        if not tasks and _TASKS.get(thread_id) is tasks:
            del _TASKS[thread_id]

    task.add_done_callback(_forget)
    return task


def pending_extractions(thread_id: str | None = None) -> int:
    """Number of not-yet-finished extraction tasks (of one thread, or all)."""
    return sum(
        1
        for key, tasks in list(_TASKS.items())
        if thread_id is None or key == thread_id
        for task in list(tasks)
        if not task.done()
    )


async def drain_extractions(thread_id: str | None = None, timeout: float = 10.0) -> None:
    """Await this loop's pending extractions, cancelling the rest quietly. Never raises."""
    try:
        loop = asyncio.get_running_loop()
        tasks = [
            task
            for key, owned in list(_TASKS.items())
            if thread_id is None or key == thread_id
            for task in list(owned)
            if not task.done() and task.get_loop() is loop
        ]
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as exc:  # noqa: BLE001 - draining is best effort
        logger.warning("memory extraction drain failed: {!r}", exc)


ExtractFn = Callable[[list[BaseMessage], MemoryIndex], Awaitable[list[MemoryDraft]] | list[MemoryDraft]]

EXTRACT_PROMPT = """\
You maintain long-term memory for an assistant. Read the conversation below and propose durable facts worth remembering in future sessions.

Rules:
- Keep only durable facts the user stated: their preferences, project conventions, constraints, decisions.
- Never include anything that can be read again from files, code or tool output, or the assistant's own analysis of them.
- Never include secrets, credentials, tokens or personal identifiers.
- Never include temporary task state (what is being done right now, todo items, partial results).
- Skip anything already in the saved memory index below.
- Each fact: title (at most 80 characters), description (one line, at most 200 characters), body (the fact itself), type (one of convention, constraint, goal, reference, preference).

Saved memory index:
{index}

Conversation:
{transcript}

Reply with only a JSON array of objects with keys "title", "description", "body", "type". Reply with [] when nothing qualifies."""


class _DraftIn(BaseModel):
    title: str
    description: str
    body: str
    type: str | None = None


_DRAFTS = TypeAdapter(list[_DraftIn])


def extraction_messages(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """The messages the extractor may see: everything but our own synthetic injections.

    A steer (F58) stays: the user said it, so it is memory material like any
    other user line."""
    return [m for m in messages if not is_synthetic_human(m)]


def unseen_messages(messages: Sequence[BaseMessage], cursor: str | None) -> list[BaseMessage]:
    """Non-synthetic messages after the one whose id is ``cursor``.

    A falsy or compacted-away cursor means every non-synthetic message is unseen.
    """
    start = 0
    if cursor:
        for i, message in enumerate(messages):
            if message.id == cursor:
                start = i + 1
                break
    return extraction_messages(messages[start:])


def _conversation(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """User and assistant text only: tool results and tool calls are re-derivable, and
    showing them made the extractor save file contents as memories."""
    out: list[BaseMessage] = []
    for m in messages:
        if m.type == "human":
            out.append(m)
        elif m.type == "ai" and extract_text(m.content).strip():
            out.append(AIMessage(content=extract_text(m.content), id=m.id))
    return out


def make_llm_extractor(llm: LLMAdapter) -> ExtractFn:
    """The default extractor: one JSON-array prompt on a clean, tool-free ``llm``."""

    async def extract(messages: list[BaseMessage], index: MemoryIndex) -> list[MemoryDraft]:
        rendered = "\n".join(render_entry(e) for e in index.entries) or "(none)"
        prompt = EXTRACT_PROMPT.format(index=rendered, transcript=_render_transcript(_conversation(messages)))
        resp = await llm.ainvoke(prompt, config=_TRACE.get())
        usage = getattr(resp, "usage_metadata", None)
        if usage:
            logger.info("memory extraction usage: {}", usage)
        reply = extract_text(resp.content).strip()
        if not reply:
            raise ValueError("extractor reply is empty (a reasoning model may have spent the output cap thinking)")
        try:
            parsed = _DRAFTS.validate_python(json.loads(_strip_fence(reply)))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise ValueError(f"extractor reply is not a JSON array of drafts: {exc}") from exc
        return [MemoryDraft(d.title, d.description, d.body, d.type) for d in parsed]

    return extract


async def _call(fn: Callable[..., object], *args: object) -> object:
    """``call`` with the result left unchecked: host providers and extractors are untrusted."""
    return await call(fn, *args)


async def extract_and_save(
    extractor: ExtractFn,
    provider: MemoryProvider,
    scopes: list[Scope],
    messages: list[BaseMessage],
    cfg: MemoryConfig,
) -> int:
    """Extract drafts from ``messages`` and save the valid ones to the agent scope.

    Returns the number saved or merged. Never raises: a failure drops the batch.
    """
    try:
        msgs = [m for m in messages if not is_synthetic_human(m)]
        agent_scope = next((s for s in scopes if s.kind == "agent"), None)
        if not msgs or agent_scope is None:
            return 0
        index = await _call(provider.index, scopes, cfg.max_index_tokens)
        if not isinstance(index, MemoryIndex):
            raise TypeError("memory provider returned the wrong type for index")
        drafts = await _call(extractor, msgs, index)
        if not isinstance(drafts, list) or not all(isinstance(d, MemoryDraft) for d in drafts):
            raise TypeError("extractor must return a list of MemoryDraft")
        saved = 0
        for draft in drafts:
            reason = validate_draft(draft, max_body_chars=cfg.max_body_chars)
            if reason is not None:
                logger.warning("memory extraction skipped a draft: {}", reason)
                continue
            result = await _call(functools.partial(provider.save, origin="extractor"), agent_scope, draft)
            saved += isinstance(result, (Accepted, Merged))
        return saved
    except Exception as exc:  # noqa: BLE001 - extraction must never fail a turn
        logger.warning("memory extraction dropped: {}", exc)
        return 0


class GraphNode(Protocol):
    """An async graph node. A Protocol (not a ``Callable``) so the parameter names match
    LangGraph's own node protocol and ``add_node`` type-checks."""

    def __call__(self, state: AgentState, config: RunnableConfig) -> Awaitable[dict[str, object]]: ...


def _may_extract(config: RunnableConfig, cfg: MemoryConfig) -> bool:
    """Children never extract (spec 3.9), and extraction writes the agent scope, so the
    write ceiling must allow it."""
    configurable = config.get("configurable") or {}
    if configurable.get("subagent_depth"):
        return False
    return "agent" in write_kinds(config, cfg)


def make_memory_post_node(
    reflect: GraphNode,
    *,
    provider: MemoryProvider,
    cfg: MemoryConfig,
    profile: ProfileLike,
    extractor: ExtractFn | None,
) -> GraphNode:
    """The post-turn node: C1's reflect node, then (every K turns) a background extraction."""

    async def memory_post(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        out = dict(await reflect(state, config))
        if extractor is None or not cfg.extract or not _may_extract(config, cfg):
            return out
        try:
            count = out.get("reflect_turn_count")
            if not isinstance(count, int):
                count = (state.get("reflect_turn_count") or 0) + 1
            if count % cfg.extract_every_k:
                return out
            messages = state.get("messages") or []
            span = unseen_messages(messages, state.get("extract_cursor"))
            if not span or messages[-1].id is None:
                return out
            thread_id = str((config.get("configurable") or {}).get("thread_id") or "")
            scopes = resolve_scopes(config, profile, cfg)
            schedule_extraction(
                thread_id, extract_and_save(extractor, provider, scopes, span, cfg), trace=trace_config(config)
            )
            out["extract_cursor"] = str(messages[-1].id)
        except Exception as exc:  # noqa: BLE001 - extraction must never fail a turn
            logger.warning("memory extraction not scheduled: {}", exc)
        return out

    return memory_post


CompactionNode = Callable[[AgentState, RunnableConfig], dict[str, object]]
DropHandler = Callable[[list[BaseMessage], RunnableConfig], None]


def wrap_compaction(
    node: CompactionNode, on_drop: DropHandler
) -> GraphNode:
    """Run the sync compaction ``node`` off the loop and hand the dropped span to ``on_drop``.

    The span is the non-synthetic messages the node removed, so the extractor never sees
    a dropped context message (old summary, memory index). The node's output is
    returned unchanged.
    """

    async def compaction(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        out = await asyncio.to_thread(node, state, config)
        try:
            raw = out.get("messages")
            removed = {m.id for m in raw if isinstance(m, RemoveMessage)} if isinstance(raw, list) else set()
            dropped = [m for m in state["messages"] if m.id in removed and not is_synthetic_human(m)]
            if dropped:
                on_drop(dropped, config)
        except Exception as exc:  # noqa: BLE001 - extraction must never fail compaction
            logger.warning("memory extraction not scheduled before compaction: {}", exc)
        return out

    setattr(compaction, "needs_compaction", getattr(node, "needs_compaction", None))
    return compaction


def make_drop_handler(
    *, extractor: ExtractFn, provider: MemoryProvider, cfg: MemoryConfig, profile: ProfileLike
) -> DropHandler:
    """Schedule extraction over a span compaction is about to drop (never for children)."""

    def on_drop(dropped: list[BaseMessage], config: RunnableConfig) -> None:
        if not cfg.extract or not _may_extract(config, cfg):
            return
        thread_id = str((config.get("configurable") or {}).get("thread_id") or "")
        scopes = resolve_scopes(config, profile, cfg)
        schedule_extraction(
            thread_id, extract_and_save(extractor, provider, scopes, dropped, cfg), trace=trace_config(config)
        )

    return on_drop


__all__ = [
    "EXTRACT_PROMPT",
    "EXTRACT_TIMEOUT_S",
    "ExtractFn",
    "GraphNode",
    "drain_extractions",
    "extract_and_save",
    "extraction_messages",
    "make_drop_handler",
    "make_llm_extractor",
    "make_memory_post_node",
    "pending_extractions",
    "schedule_extraction",
    "trace_config",
    "unseen_messages",
    "wrap_compaction",
]
