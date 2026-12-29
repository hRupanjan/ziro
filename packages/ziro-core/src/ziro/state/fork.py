"""F44 Part A: session fork. Copy one settled checkpoint to a new thread id.

A fork point is an agent reply that closes a turn. The copy is the newest
checkpoint of the source whose messages end on that reply; nothing is re-run
and the source is never modified."""
from __future__ import annotations

import copy
import dataclasses
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointMetadata, CheckpointTuple

from ziro.graph.state import MONITOR_WAKE, is_turn_boundary_human
from ziro.state.snapshot import latest_values, thread_config
from ziro.state.threads_index import fork_ancestors, fork_entry, fork_lineage, load_index, title_from_content

NOTHING_TO_FORK = "Nothing to fork yet: this thread has no agent reply."
OUT_OF_RANGE = "No agent reply {n}: pick 1-{k}."
NOT_ELIGIBLE = "That message is not an agent reply that ends a turn. Fork from replies 1-{k} (/fork pick lists them)."
NO_CHECKPOINT = "No saved checkpoint ends on that reply (its history was cleared)."
SOURCE_GONE = ("That reply is from before this thread was forked, and the thread it was copied from is no longer "
               "saved. Fork from a later reply.")
UNKNOWN_THREAD = "No saved conversation for thread {thread_id}."
RUNNING = "Wait for the current turn to finish, then run /fork."
UNSETTLED = ("That reply's turn did not settle (it is still running or stopped before its final checks). "
             "Fork from an earlier reply.")
ORIGIN_DELETED_NOTE = "Some fork points are unavailable because the original chat was deleted."
NONE_AVAILABLE = ("No reply here can be forked: each one is from before this thread was forked, "
                  "and the original chat was deleted.")
SUBAGENT_THREAD = "Thread {thread_id} is a subagent run: only a top-level conversation can be forked."


@dataclass(frozen=True)
class ForkPoint:
    n: int
    message_id: str
    preview: str
    available: bool = True  # False: from before the fork, and the chat it was copied from is deleted


class ForkRefused(ValueError):
    """A fork that cannot happen; the message is shown to the user as is."""


def _closes_turn(messages: Sequence[BaseMessage], i: int) -> bool:
    m = messages[i]
    if not isinstance(m, AIMessage) or m.tool_calls or not m.id:
        return False
    nxt = messages[i + 1] if i + 1 < len(messages) else None
    if nxt is None:
        return True
    ak = getattr(nxt, "additional_kwargs", None) or {}
    # a Stop-hook continuation, nudge or steer keeps the turn going; a monitor wake starts a new one
    return nxt.type == "human" and (is_turn_boundary_human(nxt) or bool(ak.get(MONITOR_WAKE)))


def fork_points(messages: Sequence[BaseMessage]) -> list[ForkPoint]:
    """Agent replies that close a turn, numbered 1.. oldest first."""
    ids = [i for i in range(len(messages)) if _closes_turn(messages, i)]
    return [ForkPoint(n, str(messages[i].id), title_from_content(messages[i].content)) for n, i in enumerate(ids, 1)]


def resolve_fork_target(points: Sequence[ForkPoint], n: int | None) -> str:
    """The message id of reply ``n`` (1-based), or of the latest when ``n`` is None."""
    if not points:
        raise ForkRefused(NOTHING_TO_FORK)
    if n is None:
        for p in reversed(points):
            if p.available:
                return p.message_id
        raise ForkRefused(NONE_AVAILABLE)
    if not 1 <= n <= len(points):
        raise ForkRefused(OUT_OF_RANGE.format(n=n, k=len(points)))
    if not points[n - 1].available:
        raise ForkRefused(SOURCE_GONE)
    return points[n - 1].message_id


async def mark_unavailable(
    points: Sequence[ForkPoint], thread_id: str, *, checkpointer: BaseCheckpointSaver,
    messages: Sequence[BaseMessage],
) -> list[ForkPoint]:
    """``points`` (of ``messages``) with ``available=False`` on each reply ``fork_thread`` refuses as
    SOURCE_GONE: no checkpoint of this thread or of a still-saved ancestor ends on it, and an ancestor
    is deleted. Read from the fork's indexed lineage; a fork indexed without one scans checkpoints."""
    ancestors = fork_ancestors(thread_id)
    live = [a for a in ancestors if await checkpointer.aget_tuple(thread_config(a)) is not None]
    if len(live) == len(ancestors):  # not a fork, or every chat it came from is still saved
        return list(points)
    chain = fork_lineage(thread_id)
    if chain:
        pos = {m.id: i for i, m in enumerate(messages)}
        # compaction drops the oldest messages first, so a reply no longer listed precedes every listed one
        bounds = [pos.get(m, -1) for _, m in chain] + [-1]

        def held(i: int) -> bool:  # by this fork, or by a still-saved thread that saved it
            return i >= bounds[0] or any(t in live and bounds[j + 1] <= i <= bounds[j]
                                         for j, (t, _) in enumerate(chain))

        return [p if held(pos[p.message_id]) else dataclasses.replace(p, available=False) for p in points]
    reachable: set[str | None] = set()
    for tid in (thread_id, *live):  # one pass over each thread's checkpoints, not one per point
        async for tup in checkpointer.alist(thread_config(tid)):
            msgs = tup.checkpoint["channel_values"].get("messages") or []
            if msgs and (tup.metadata or {}).get("source") != "input":
                reachable.add(msgs[-1].id)
    return [p if p.message_id in reachable else dataclasses.replace(p, available=False) for p in points]


def _lineage(source: str, messages: Sequence[BaseMessage], target: str) -> list[list[str]] | None:
    """A fork of ``source`` at ``target``'s lineage (``fork_lineage``): ``target``'s holder, then the
    source's holders of the replies before it. ``None`` when the source's own lineage is unknown."""
    chain = fork_lineage(source)
    if chain is None:
        return None
    pos = {m.id: i for i, m in enumerate(messages)}
    later = sum(1 for _, m in chain if pos.get(m, -1) > pos[target])  # holders of replies after target
    return [[chain[later - 1][0] if later else source, target], *(list(p) for p in chain[later:])]


def fork_notice(source: str, new: str) -> str:
    return f"Forked {source} to {new}. Return to the original with /thread {source}."


async def _settled_checkpoint(
    checkpointer: BaseCheckpointSaver, thread_id: str, target: str,
) -> tuple[CheckpointTuple | None, bool]:
    """The newest settled checkpoint of ``thread_id`` ending on ``target``, and whether an
    unsettled one (a turn still running or stopped mid-way) ends on it."""
    pending = False
    async for tup in checkpointer.alist(thread_config(thread_id)):  # newest first
        # the next turn's first checkpoint still ends on the reply but holds its user message in __start__
        if (tup.metadata or {}).get("source") == "input":
            continue
        cv = tup.checkpoint["channel_values"]
        msgs = cv.get("messages") or []
        if not msgs or msgs[-1].id != target:
            continue
        # LangGraph keeps pending tasks as trigger channels (branch:to:<node>, ...): the turn is still
        # running or stopped mid-way, e.g. before output_guard could withhold this reply
        if any(k.startswith("__") or ":" in k for k in cv):
            pending = True
            continue
        return tup, pending
    return None, pending


async def fork_thread(
    thread_id: str, *, at_message_id: str | None = None, name: str | None = None,
    checkpointer: BaseCheckpointSaver,
) -> str:
    """Copy ``thread_id``'s settled state at an agent reply (default: the latest)
    to a new thread and return its id. Raises ``ForkRefused``; writes nothing then."""
    if "::sub::" in thread_id:  # a child's private run, never indexed as a conversation
        raise ForkRefused(SUBAGENT_THREAD.format(thread_id=thread_id))
    indexed = thread_id in load_index()  # read first: a delete drops the checkpoint, then the entry
    values = await latest_values(checkpointer, thread_id)
    if values is None:
        raise ForkRefused(UNKNOWN_THREAD.format(thread_id=thread_id))
    messages = cast("list[BaseMessage]", values.get("messages") or [])
    points = fork_points(messages)
    if at_message_id is None or not points:
        target = resolve_fork_target(points, None)
    elif at_message_id in {p.message_id for p in points}:
        target = at_message_id
    else:
        raise ForkRefused(NOT_ELIGIBLE.format(k=len(points)))
    chosen, pending = await _settled_checkpoint(checkpointer, thread_id, target)
    if chosen is None and not pending:
        # a fork holds only the checkpoint it was copied from: its earlier replies are its ancestors'
        ancestors = fork_ancestors(thread_id)
        for anc in ancestors:
            chosen, pending = await _settled_checkpoint(checkpointer, anc, target)
            if chosen is not None or pending:
                break
        else:
            if any([await checkpointer.aget_tuple(thread_config(a)) is None for a in ancestors]):
                raise ForkRefused(SOURCE_GONE)
    if chosen is None:
        raise ForkRefused(UNSETTLED if pending else NO_CHECKPOINT)
    new_id = uuid.uuid4().hex
    cp = copy.deepcopy(chosen.checkpoint)
    meta = {**(chosen.metadata or {}), "source": "fork", "forked_from": {"thread": thread_id, "message_id": target}}
    # every channel version, so split-blob savers (Postgres) write every channel
    await checkpointer.aput(thread_config(new_id), cp, cast("CheckpointMetadata", meta), dict(cp["channel_versions"]))
    try:
        fork_entry(thread_id, new_id, title=name, message_id=target, lineage=_lineage(thread_id, messages, target),
                   require_source=indexed)
    except Exception as exc:
        await checkpointer.adelete_thread(new_id)  # leave no unlisted copy of the conversation behind
        if isinstance(exc, KeyError):
            raise ForkRefused(UNKNOWN_THREAD.format(thread_id=thread_id)) from None
        raise
    return new_id


async def fork_session(thread_id: str) -> str:
    """Fork ``thread_id`` at its latest reply on the configured checkpointer (``--fork-session``)."""
    from ziro.memory.checkpointer import get_checkpointer

    async with get_checkpointer() as checkpointer:
        return await fork_thread(thread_id, checkpointer=checkpointer)
