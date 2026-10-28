"""F44 Part A: session fork. Copy one settled checkpoint to a new thread id.

A fork point is an agent reply that closes a turn. The copy is the newest
checkpoint of the source whose messages end on that reply; nothing is re-run
and the source is never modified."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage

from ziro.graph.state import MONITOR_WAKE, is_synthetic_human
from ziro.state.threads_index import title_from_content

NOTHING_TO_FORK = "Nothing to fork yet: this thread has no agent reply."
OUT_OF_RANGE = "No agent reply {n}: pick 1-{k}."
NOT_ELIGIBLE = "That message is not an agent reply that ends a turn. Fork from replies 1-{k} (/fork pick lists them)."
NO_CHECKPOINT = "No saved checkpoint ends on that reply (its history was cleared)."
UNKNOWN_THREAD = "No saved conversation for thread {thread_id}."
RUNNING = "Wait for the current turn to finish, then run /fork."


@dataclass(frozen=True)
class ForkPoint:
    n: int
    message_id: str
    preview: str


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
    # a Stop-hook continuation or nudge keeps the turn going; a monitor wake starts a new one
    return nxt.type == "human" and (not is_synthetic_human(nxt) or bool(ak.get(MONITOR_WAKE)))


def fork_points(messages: Sequence[BaseMessage]) -> list[ForkPoint]:
    """Agent replies that close a turn, numbered 1.. oldest first."""
    ids = [i for i in range(len(messages)) if _closes_turn(messages, i)]
    return [ForkPoint(n, str(messages[i].id), title_from_content(messages[i].content)) for n, i in enumerate(ids, 1)]


def resolve_fork_target(points: Sequence[ForkPoint], n: int | None) -> str:
    """The message id of reply ``n`` (1-based), or of the latest when ``n`` is None."""
    if not points:
        raise ForkRefused(NOTHING_TO_FORK)
    if n is None:
        return points[-1].message_id
    if not 1 <= n <= len(points):
        raise ForkRefused(OUT_OF_RANGE.format(n=n, k=len(points)))
    return points[n - 1].message_id


def fork_notice(source: str, new: str) -> str:
    return f"Forked {source} to {new}. Return to the original with /thread {source}."
