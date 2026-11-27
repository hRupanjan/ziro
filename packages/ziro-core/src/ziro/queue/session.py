"""F58: the one session queue.

Everything a turn boundary can run lives here, in one ordered queue, so a
front-end has a single place to put work and a single rule for the order it
runs in:

- ``steer``: a correction the running turn takes at its next safe point,
- ``message``: a line the user typed, capped so a flood cannot grow it,
- ``reinvoke``: a background subagent finishing, which asks the session for one
  more turn,
- ``wake``: a plugin monitor line that may start a turn.

A steer goes first whatever its age, then a typed line, then a re-invoke, then
a wake, and within a class the arrival order (``up`` rewrites that order).

The instance is owned by the front-end and guarded by ONE ``threading.Lock``
because the graph thread takes steers from it while the UI thread mutates it.
No method blocks, and a change callback never runs under the lock: the graph
thread must never call into the UI, so the front-end's redraw (or its
``asyncio.Event.set``) always runs on the thread that made the change.

Nothing here is persisted. The queue is per session, and a thread switch drops
the kinds that belonged to the old thread (``clear``).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from langchain_core.messages import HumanMessage
from loguru import logger

from ziro.graph.steer import Steer

Kind = Literal["steer", "message", "reinvoke", "wake"]

#: The pop order of the four kinds: a steer first, a wake last.
CLASS_ORDER: tuple[Kind, ...] = ("steer", "message", "reinvoke", "wake")


@dataclass
class QueueItem:
    """One queued unit of work.

    ``payload`` is the typed text of a ``steer`` or a ``message``, or the
    prepared ``HumanMessage`` of a ``reinvoke``/``wake``. ``token`` is the uuid4
    hex ``put`` gives a steer (empty for the other kinds) and is what
    confirmation matches. ``order`` is the explicit order key ``up`` rewrites;
    it starts equal to ``id``. ``hold_exempt`` marks a ``message`` typed while no
    turn was running: it is delivered at once even under ``hold_messages``.
    """

    id: int
    kind: Kind
    payload: str | HumanMessage
    created_at: float
    in_flight: bool = False
    token: str = ""
    order: int = 0
    hold_exempt: bool = False


def _key(item: QueueItem) -> tuple[int, int, int]:
    """Pop order: class, then the explicit order key, then the id."""
    return (CLASS_ORDER.index(item.kind), item.order, item.id)


def _steer_text(item: QueueItem) -> str:
    payload = item.payload
    return payload if isinstance(payload, str) else str(payload)


class TurnSteers:
    """The steer handle of ONE turn: it is the graph's ``SteerSource``.

    A steer a handle takes is in flight for it until ``SessionQueue.settle``
    reads the delivered tokens: delivered ones are removed, the rest go back to
    waiting with their original id and order, so a step that never committed
    loses nothing. Neither ``take`` nor ``drop`` fires a change callback (they
    run on the graph thread).
    """

    def __init__(self, queue: SessionQueue) -> None:
        self._queue = queue
        self._ids: list[int] = []  # this handle's in-flight steers, in take order
        self._closed = False

    def take(self) -> list[Steer]:
        """The steers waiting for this turn, oldest first; empty once closed."""
        return self._queue._take_for(self)

    def drop(self, steer_id: int) -> None:
        """Discard one of this handle's in-flight steers (the guard blocked it)."""
        self._queue._drop_for(self, steer_id)


class SessionQueue:
    """One session's ordered queue. All methods are non-blocking (see the module docstring)."""

    def __init__(self, max_messages: int = 16) -> None:
        self.max_messages = max_messages
        self._lock = threading.Lock()
        self._items: list[QueueItem] = []
        self._next_id = 1
        self._subscribers: list[Callable[[], None]] = []

    # ---- putting work in ----

    def put(
        self, kind: Kind, payload: str | HumanMessage, *, hold_exempt: bool = False
    ) -> QueueItem | None:
        """Queue one item. ``None`` only when a ``message`` would pass ``max_messages``.

        A ``steer`` payload is the user's plain text: anything else would reach
        the model as its ``repr``, so it is refused outright (a ``TypeError``,
        never a silently mangled correction).

        ``hold_exempt`` marks a line typed while no turn was running, so
        ``hold_messages`` never holds it: the hold is for lines the user typed
        DURING a turn, not for everything the queue happens to still hold.
        """
        if kind == "steer" and not isinstance(payload, str):
            raise TypeError(
                f"a steer payload is the user's text (str), not {type(payload).__name__}"
            )
        with self._lock:
            if kind == "message" and sum(1 for i in self._items if i.kind == "message") >= self.max_messages:
                return None
            item = QueueItem(
                id=self._next_id,
                kind=kind,
                payload=payload,
                created_at=time.time(),
                token=uuid.uuid4().hex if kind == "steer" else "",
                order=self._next_id,
                hold_exempt=hold_exempt and kind == "message",
            )
            self._next_id += 1
            self._items.append(item)
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return item

    # ---- the drain ----

    def begin_drain(self) -> int:
        """The newest id, so a drain runs only what was waiting when it began."""
        with self._lock:
            return max((item.id for item in self._items), default=0)

    def pop_next(self, upto: int, *, hold_messages: bool = False) -> QueueItem | None:
        """The next item to run, removed from the queue, or ``None``.

        A waiting steer answers whatever its id: a correction never waits behind
        a drain in progress. Otherwise it is the first item with ``id <= upto``
        in pop order. In-flight items are skipped, and so are ``message`` items
        when ``hold_messages`` is set (a session waiting for its children) unless
        the line was typed while no turn ran (``hold_exempt``).
        """
        with self._lock:
            item = self._next_locked(upto, hold_messages)
            if item is None:
                return None
            self._items.remove(item)
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return item

    def has_ready(self, *, hold_messages: bool = False) -> bool:
        """Whether ``pop_next`` would return an item right now."""
        with self._lock:
            upto = max((item.id for item in self._items), default=0)
            return self._next_locked(upto, hold_messages) is not None

    def has_held_messages(self) -> bool:
        """Whether a typed line that ``hold_messages`` would hold is waiting.

        A line typed while no turn runs is sent at once only when this is
        ``False``: otherwise it queues behind the waiting line (and is held with
        it), so the user's lines always reach the model in the order typed.
        """
        with self._lock:
            return any(
                i.kind == "message" and not i.in_flight and not i.hold_exempt
                for i in self._items
            )

    # ---- per-turn steers ----

    def begin_turn(self) -> TurnSteers:
        """A fresh steer handle for one turn."""
        return TurnSteers(self)

    def close_turn(self, handle: TurnSteers) -> None:
        """Close a handle: a step outliving a stop can take no steer afterwards."""
        with self._lock:
            handle._closed = True

    def settle(self, handle: TurnSteers, delivered: set[str]) -> None:
        """Close the handle and settle its steers by the tokens that reached state.

        A delivered steer is removed; an undelivered one goes back to waiting
        with its id and order, so a step that never committed loses nothing.
        """
        with self._lock:
            handle._closed = True
            ids = list(handle._ids)
            handle._ids.clear()
            for steer_id in ids:
                item = next((i for i in self._items if i.id == steer_id), None)
                if item is None:  # dropped or cleared meanwhile
                    continue
                if item.token in delivered:
                    self._items.remove(item)
                else:
                    item.in_flight = False
            subscribers = list(self._subscribers)
        self._notify(subscribers)

    # ---- /queue ----

    def clear(self, kinds: set[Kind]) -> int:
        """Remove the waiting and in-flight items of those kinds; count the steers."""
        with self._lock:
            removed = [i for i in self._items if i.kind in kinds]
            if removed:
                self._items = [i for i in self._items if i.kind not in kinds]
                subscribers = list(self._subscribers)
            else:
                subscribers = []
        self._notify(subscribers)
        return sum(1 for item in removed if item.kind == "steer")

    def items(self) -> list[QueueItem]:
        """Every item, in pop order (in-flight steers included)."""
        with self._lock:
            return sorted(self._items, key=_key)

    def drop_item(self, item_id: int) -> bool:
        """Remove one WAITING item by id.

        An in-flight steer is refused (like ``edit``/``up``): it belongs to the
        running turn, which may still commit it, so dropping it here would lose
        the user's correction. ``False`` means nothing was removed.
        """
        with self._lock:
            item = next((i for i in self._items if i.id == item_id), None)
            if item is None or item.in_flight:
                return False
            self._items.remove(item)
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return True

    def edit(self, item_id: int, text: str) -> bool:
        """Replace the text of a waiting ``steer`` or ``message`` item."""
        with self._lock:
            item = self._editable_locked(item_id)
            if item is None:
                return False
            item.payload = text
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return True

    def up(self, item_id: int) -> bool:
        """Move a waiting ``steer`` or ``message`` item to the front of its class."""
        with self._lock:
            item = self._editable_locked(item_id)
            if item is None:
                return False
            item.order = min(i.order for i in self._items if i.kind == item.kind) - 1
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return True

    def count(self, kind: Kind | None = None) -> int:
        """How many items are held, in flight included, or only those of ``kind``."""
        with self._lock:
            if kind is None:
                return len(self._items)
            return sum(1 for item in self._items if item.kind == kind)

    def __len__(self) -> int:
        return self.count()

    # ---- change callbacks ----

    def on_change(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Subscribe a change callback; returns the (idempotent) unsubscribe.

        ``cb`` runs on the thread that changed the queue, after the lock is
        released, from ``put`` (when it queued something), ``pop_next`` (when it
        returned an item), ``settle``, ``clear``, ``drop_item``, ``edit`` and
        ``up``. It never runs from ``take`` or ``drop``. It must not block.
        """
        with self._lock:
            self._subscribers.append(cb)
        guard = threading.Lock()
        unsubscribed = False

        def unsubscribe() -> None:
            nonlocal unsubscribed
            with guard:
                if unsubscribed:
                    return
                unsubscribed = True
            with self._lock:
                if cb in self._subscribers:
                    self._subscribers.remove(cb)

        return unsubscribe

    # ---- internals (callers hold the lock) ----

    def _next_locked(self, upto: int, hold_messages: bool) -> QueueItem | None:
        best: QueueItem | None = None
        for item in self._items:
            if item.in_flight:
                continue
            if hold_messages and item.kind == "message" and not item.hold_exempt:
                continue
            if item.kind != "steer" and item.id > upto:
                continue
            if best is None or _key(item) < _key(best):
                best = item
        return best

    def _editable_locked(self, item_id: int) -> QueueItem | None:
        item = next((i for i in self._items if i.id == item_id), None)
        if item is None or item.in_flight or item.kind not in ("steer", "message"):
            return None
        return item

    def _take_for(self, handle: TurnSteers) -> list[Steer]:
        with self._lock:
            if handle._closed:
                return []
            waiting = sorted(
                (i for i in self._items if i.kind == "steer" and not i.in_flight), key=_key
            )
            taken: list[Steer] = []
            for item in waiting:
                item.in_flight = True
                handle._ids.append(item.id)
                taken.append(Steer(id=item.id, token=item.token, text=_steer_text(item)))
            return taken

    def _drop_for(self, handle: TurnSteers, steer_id: int) -> None:
        with self._lock:
            if steer_id not in handle._ids:
                return
            handle._ids.remove(steer_id)
            self._items = [i for i in self._items if i.id != steer_id]

    def _notify(self, subscribers: list[Callable[[], None]]) -> None:
        for cb in subscribers:
            try:
                cb()
            except Exception as exc:  # noqa: BLE001 - a broken subscriber must not break the queue
                logger.opt(exception=exc).warning("session queue subscriber failed")
