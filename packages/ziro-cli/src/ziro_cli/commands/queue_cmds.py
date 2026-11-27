"""F58: ``/steer`` and ``/queue`` — the pure helpers both front-ends share.

Both commands are front-end branches, not registry handlers: the TUI and the
REPL each own a ``SessionQueue`` and know whether a turn is running, while a
registry handler is handed the session only. The registry still carries them so
``/help`` and the suggestion list show them, and every rule they share lives
here, so the two front-ends cannot drift:

- parsing an ``@handle`` off a steer,
- the ``id  kind  first 60 characters`` listing,
- the ``drop``/``edit``/``up`` answers and the ``drop all`` rule.

Nothing here prints or touches a widget: each helper returns the line(s) to
show, and the caller writes them to its own transcript.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ziro.queue.session import QueueItem, SessionQueue

#: What an empty ``/steer`` answers.
STEER_USAGE = "usage: /steer <message>"

#: F47 (child steering) replaces this branch; today an address only refuses.
SUBAGENT_STEER_REFUSED = "steering a subagent is not supported yet"

#: What ``/queue`` answers when nothing is waiting.
QUEUE_EMPTY = "queue empty"

#: What an unknown ``/queue`` form answers.
QUEUE_USAGE = "usage: /queue [drop <id|all> | edit <id> <text> | up <id>]"

#: How much of an item's text the listing shows.
PREVIEW_CHARS = 60


def parse_steer(arg: str) -> tuple[str | None, str]:
    """Split a leading ``@handle`` address off the steer text.

    Returns ``(address, text)``: the address without its ``@`` when the argument
    starts with one, else ``None`` and the stripped text. A steer is addressed
    to a subagent only with an explicit leading ``@`` (an ``@`` later in the
    sentence is part of the text).
    """
    text = arg.strip()
    if not text.startswith("@"):
        return None, text
    handle, _, rest = text[1:].partition(" ")
    if not handle:
        return None, text
    return handle, rest.strip()


def steer_queued(text: str) -> str:
    """The transcript line a queued steer answers with."""
    return f"steer queued: {text}"


def queue_steer(queue: SessionQueue, text: str) -> str:
    """Queue one steer for the running turn; returns the line to show."""
    queue.put("steer", text)
    return steer_queued(text)


def dropped_steers_notice(count: int) -> str:
    """The line a thread/agent switch answers with when it dropped steers."""
    return f"dropped {count} queued steer(s)"


def preview(item: QueueItem) -> str:
    """An item's text, collapsed to one line and cut to ``PREVIEW_CHARS``."""
    payload = item.payload
    raw = payload if isinstance(payload, str) else str(getattr(payload, "content", "") or "")
    return " ".join(raw.split())[:PREVIEW_CHARS]


def format_items(items: Sequence[QueueItem]) -> list[str]:
    """One ``id  kind  text`` row per item, in the order given."""
    return [f"{item.id}  {item.kind}  {preview(item)}" for item in items]


def format_queue(queue: SessionQueue) -> list[str]:
    """The ``/queue`` listing in pop order, or the one-line empty answer."""
    items = queue.items()
    if not items:
        return [QUEUE_EMPTY]
    return format_items(items)


def drop_all(queue: SessionQueue) -> int:
    """Drop every WAITING item of every kind; return how many were dropped.

    An in-flight steer is the running turn's, so it stays (``drop_item``
    refuses it): ``all`` means every item that is still waiting.
    """
    waiting = [item.id for item in queue.items() if not item.in_flight]
    return sum(1 for item_id in waiting if queue.drop_item(item_id))


def _as_id(token: str) -> int | None:
    try:
        return int(token)
    except ValueError:
        return None


def apply_queue(queue: SessionQueue, arg: str) -> list[str]:
    """Run one ``/queue`` argument against ``queue``; return the lines to show.

    ``""`` lists the queue; ``drop <id|all>``, ``edit <id> <text>`` and
    ``up <id>`` mutate a WAITING item. An id that cannot be mutated (unknown,
    or an in-flight steer of the running turn) answers ``no queued item <id>``
    for all three verbs.
    """
    text = arg.strip()
    if not text:
        return format_queue(queue)
    verb, _, rest = text.partition(" ")
    verb = verb.lower()
    rest = rest.strip()

    if verb == "drop":
        if not rest:
            return [QUEUE_USAGE]
        if rest.lower() == "all":
            return [f"dropped {drop_all(queue)}"]
        item_id = _as_id(rest)
        if item_id is None or not queue.drop_item(item_id):
            return [f"no queued item {rest}"]
        return [f"dropped {item_id}"]

    if verb == "edit":
        if not rest:
            return [QUEUE_USAGE]
        token, _, new_text = rest.partition(" ")
        new_text = new_text.strip()
        item_id = _as_id(token)
        if item_id is None:
            return [f"no queued item {token}"]
        if not new_text:
            return [QUEUE_USAGE]
        if not queue.edit(item_id, new_text):
            return [f"no queued item {item_id}"]
        return [f"edited {item_id}"]

    if verb == "up":
        if not rest:
            return [QUEUE_USAGE]
        item_id = _as_id(rest)
        if item_id is None:
            return [f"no queued item {rest}"]
        if not queue.up(item_id):
            return [f"no queued item {item_id}"]
        return [f"moved {item_id} up"]

    return [QUEUE_USAGE]
