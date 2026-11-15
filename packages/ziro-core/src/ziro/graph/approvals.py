"""The approval queue: prompts wait in place until the one consumer answers them.

Every host (the TUI runner, the REPL, a queue-worker job, the SDK agent) owns one
``ApprovalQueue`` and puts its push side in ``configurable["ask_human"]``. A prompt
never becomes a LangGraph interrupt: it is a ``concurrent.futures.Future`` the asking
code waits on, so the turn is not paused in the graph and a re-run cannot shift an
answer.

Two waiters, by design: the async tool node awaits the future through
``asyncio.wrap_future`` (cancelling that await cancels the future, which removes the
item), and the root-only prompt tools are sync functions LangGraph runs in an
executor thread, where they block on ``future.result()``.

The front-end is the only consumer: it shows one item at a time (a new push never
replaces the shown one, it joins the queue), and the root's own requests go first,
then everyone else's in arrival order. Every item carries a scope, which decides how
it is cancelled: ``turn:<id>`` at turn end, ``run:<id>`` when that exact child run is
killed, ``session`` only when the session closes.

Nothing here writes to stdout or stderr: the graph thread may call any method
(AGENTS.md), so the failure path logs through the package's file logger.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass
from typing import Protocol, cast

from loguru import logger

from ziro.graph.interrupts import (
    InterruptKind,
    InterruptRequest,
    InterruptResponse,
    render_non_interactive,
)

Scope = str
"""``"turn:<id>"``, ``"run:<id>"`` or ``"session"`` (spec 4.1)."""

ASK_HUMAN_KEY = "ask_human"
"""The ``configurable`` key carrying the queue's push side (``AskHuman``)."""

CHILD_TOOL_RAN_KEY = "child_tool_ran"
OWNS_KEY = "lease_owns"
LIVE_KEYS = frozenset({"lsp_manager", "skill_library", "event_channel", ASK_HUMAN_KEY,
                       CHILD_TOOL_RAN_KEY, "_wait_clock", OWNS_KEY, "plugin_gate", "registry"})
"""``configurable`` keys that are live objects: never checkpointed, never stored with a spawn record."""

AUTO_NOTE_KEY = "auto_note"
"""Set on a response that no person gave, so the caller can say it was answered automatically."""

CHILD_KINDS = frozenset({InterruptKind.TOOL_PERMISSION})
"""A child (``run:`` scope) raises permission prompts only; any other kind is refused."""


@dataclass(frozen=True)
class Pending:
    """One request waiting for the consumer."""

    req: InterruptRequest
    depth: int
    lineage: tuple[str, ...]
    scope: Scope
    seq: int
    created_at: float  # UTC epoch seconds
    future: Future[InterruptResponse]


@dataclass(frozen=True)
class PendingRequest:
    """A frozen public view of one queued request, for hosts that poll the queue.

    The SDK ``Agent.requests()`` surface: a poller answers by ``seq`` and labels the
    request by ``depth``/``lineage``. It deliberately omits the ``Future`` and
    ``scope``, so nothing outside the queue can resolve or cancel the item."""

    seq: int
    req: InterruptRequest
    depth: int
    lineage: tuple[str, ...]


class _AskParent(Protocol):
    @property
    def _queue(self) -> ApprovalQueue: ...

    @property
    def _lineage(self) -> tuple[str, ...]: ...


class ApprovalWaitClock(Protocol):
    def open(self) -> None: ...

    def close(self) -> None: ...


def _key(pending: Pending) -> tuple[bool, int]:
    """The root's own requests first, then arrival order."""
    return (pending.depth != 0, pending.seq)


def _with_note(resp: InterruptResponse) -> InterruptResponse:
    return resp.model_copy(update={"payload": {**resp.payload, AUTO_NOTE_KEY: True}})


def _check_scope(scope: Scope, depth: int) -> None:
    if scope.startswith("run:"):
        if len(scope) == len("run:"):
            raise ValueError("a run scope needs a run id")
        if depth <= 0:
            raise ValueError("a run scope is a child's: depth must be above 0")
        return
    if scope.startswith("turn:"):
        if len(scope) == len("turn:"):
            raise ValueError("a turn scope needs a turn id")
        if depth != 0:
            raise ValueError("a turn scope is the root's: depth must be 0")
        return
    if scope == "session":
        if depth != 0:
            raise ValueError("a session scope is the root's: depth must be 0")
        return
    raise ValueError(f"unknown approval scope: {scope!r}")


def _turn_of(scope: Scope) -> str | None:
    return scope[len("turn:"):] if scope.startswith("turn:") else None


class ApprovalQueue:
    """The one place a prompt waits. All state is guarded by ``_lock``; no method blocks on the UI."""

    def __init__(self, default: Callable[[InterruptRequest], InterruptResponse] = render_non_interactive) -> None:
        self.default = default
        self._lock = threading.Lock()
        self._items: list[Pending] = []
        self._current: Pending | None = None
        self._seq = 0
        self._consumers = 0
        self._closed = False
        self._subscribers: list[Callable[[], None]] = []
        self._turn_logs: dict[str, list[tuple[InterruptRequest, InterruptResponse]]] = {}

    # ---- push side ----

    def push(
        self,
        req: InterruptRequest,
        *,
        scope: Scope,
        depth: int = 0,
        lineage: tuple[str, ...] = (),
    ) -> Future[InterruptResponse]:
        """Queue one request, or answer it at once when nothing can show it."""
        _check_scope(scope, depth)
        if scope.startswith("run:") and req.kind not in CHILD_KINDS:
            raise ValueError(f"a child may not raise {req.kind.value} requests")

        with self._lock:
            self._seq += 1
            seq = self._seq
            closed = self._closed
            immediate = not closed and self._consumers == 0
            future: Future[InterruptResponse] = Future()
            if not closed and not immediate:
                pending = Pending(
                    req=req, depth=depth, lineage=tuple(lineage), scope=scope, seq=seq,
                    created_at=time.time(), future=future,
                )
                self._items.append(pending)
                future.add_done_callback(self._on_future_done)
                subscribers = list(self._subscribers)

        if closed:
            future.cancel()
            return future
        if immediate:
            resp = _with_note(self.default(req))
            future.set_result(resp)
            turn_id = _turn_of(scope)
            if turn_id is not None:
                with self._lock:
                    self._turn_logs.setdefault(turn_id, []).append((req, resp))
            return future
        self._notify(subscribers)
        return future

    def attach_consumer(self) -> Callable[[], None]:
        """Attach a consumer; the returned ``detach`` is idempotent. The last one answers what is left."""
        with self._lock:
            self._consumers += 1
        guard = threading.Lock()
        detached = False

        def detach() -> None:
            nonlocal detached
            with guard:
                if detached:
                    return
                detached = True
            with self._lock:
                self._consumers -= 1
                leftovers = self._take_all_locked() if self._consumers == 0 else []
                subscribers = list(self._subscribers) if leftovers else []
            for pending in leftovers:
                self._resolve_default(pending)
            if leftovers:
                self._notify(subscribers)

        return detach

    # ---- consumer side ----

    @property
    def consumers(self) -> int:
        with self._lock:
            return self._consumers

    def current(self) -> Pending | None:
        """The item being shown. It stays until answered or cancelled; a push never replaces it."""
        with self._lock:
            return self._current

    def next(self) -> Pending | None:
        """The current item, or the lowest :func:`_key` one made current; ``None`` when the queue is empty."""
        with self._lock:
            if self._current is not None:
                return self._current
            if not self._items:
                return None
            pending = min(self._items, key=_key)
            self._current = pending
            subscribers = list(self._subscribers)
        self._notify(subscribers)
        return pending

    def answer(self, seq: int, resp: InterruptResponse) -> bool:
        """Resolve an item's future under the lock. ``False`` when the item is gone (cancelled or answered)."""
        with self._lock:
            pending = self._pop_seq_locked(seq)
            if pending is None:
                return False
            subscribers = list(self._subscribers)
            answered = True
            try:
                pending.future.set_result(resp)
            except InvalidStateError:  # cancelled meanwhile: the done callback dropped the item
                answered = False
            else:
                self._log_turn_locked(pending, resp)
        self._notify(subscribers)
        return answered

    def fail(self, seq: int, exc: BaseException) -> bool:
        """The consumer's render raised: deny with the note, so a turn never hangs on a broken front-end."""
        with self._lock:
            pending = self._pop_seq_locked(seq)
            if pending is None:
                logger.opt(exception=exc).warning("approval render failed for a request that was gone")
                return False
            resp = _with_note(InterruptResponse(action="deny", source="policy"))
            subscribers = list(self._subscribers)
            answered = True
            try:
                pending.future.set_result(resp)
            except InvalidStateError:  # cancelled meanwhile: the done callback dropped the item
                answered = False
            else:
                self._log_turn_locked(pending, resp)
        logger.opt(exception=exc).warning("approval render failed: answered deny")
        self._notify(subscribers)
        return answered

    # ---- cancellation ----

    def cancel_scope(self, scope: Scope) -> int:
        """Cancel every item with that scope (``turn:<id>`` at turn end)."""
        with self._lock:
            items = [p for p in self._items if p.scope == scope]
            for pending in items:
                self._drop_locked(pending)
            subscribers = list(self._subscribers) if items else []
        self._cancel_all(items)
        if items:
            self._notify(subscribers)
        return len(items)

    def cancel_runs(self, run_ids: set[str]) -> int:
        """Cancel the ``run:`` items of exactly those runs; a grandchild's ``r1/r2`` is not ``r1``."""
        scopes = {f"run:{run_id}" for run_id in run_ids}
        with self._lock:
            items = [p for p in self._items if p.scope in scopes]
            for pending in items:
                self._drop_locked(pending)
            subscribers = list(self._subscribers) if items else []
        self._cancel_all(items)
        if items:
            self._notify(subscribers)
        return len(items)

    def close(self) -> None:
        """Cancel everything; later pushes come back cancelled, never answered by a default."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            items = self._take_all_locked()
            subscribers = list(self._subscribers)
        self._cancel_all(items)
        self._notify(subscribers)

    # ---- turn log ----

    def turn_log(self, turn_id: str) -> list[tuple[InterruptRequest, InterruptResponse]]:
        with self._lock:
            return list(self._turn_logs.get(turn_id, ()))

    def drop_turn_log(self, turn_id: str) -> None:
        with self._lock:
            self._turn_logs.pop(turn_id, None)

    # ---- notifications ----

    def subscribe(self, cb: Callable[[], None]) -> Callable[[], None]:
        """``cb`` runs on the thread that changed the queue, after the lock is released. It must not block."""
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

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def items(self) -> list[Pending]:
        """A snapshot of the queued items (the shown one included), in consume order."""
        with self._lock:
            return sorted(self._items, key=_key)

    # ---- internals (the caller holds the lock) ----

    def _pop_seq_locked(self, seq: int) -> Pending | None:
        for pending in self._items:
            if pending.seq == seq:
                self._drop_locked(pending)
                return pending
        return None

    def _drop_locked(self, pending: Pending) -> None:
        self._items.remove(pending)
        if self._current is pending:
            self._current = None

    def _take_all_locked(self) -> list[Pending]:
        items, self._items = self._items, []
        self._current = None
        return items

    def _resolve_default(self, pending: Pending) -> None:
        try:
            pending.future.set_result(_with_note(self.default(pending.req)))
        except InvalidStateError:  # the waiter cancelled it first
            pass

    def _cancel_all(self, items: list[Pending]) -> None:
        # Outside the lock: Future.cancel runs its done callbacks in this thread, and ours takes the lock.
        for pending in items:
            pending.future.cancel()

    def _log_turn_locked(self, pending: Pending, resp: InterruptResponse) -> None:
        turn_id = _turn_of(pending.scope)
        if turn_id is None:
            return
        self._turn_logs.setdefault(turn_id, []).append((pending.req, resp))

    def _notify(self, subscribers: list[Callable[[], None]]) -> None:
        for cb in subscribers:
            try:
                cb()
            except Exception as exc:  # noqa: BLE001 - a broken subscriber must not break a push
                logger.opt(exception=exc).warning("approval queue subscriber failed")

    def _on_future_done(self, future: Future[InterruptResponse]) -> None:
        if not future.cancelled():
            return
        with self._lock:
            pending = next((p for p in self._items if p.future is future), None)
            if pending is None:
                return
            self._drop_locked(pending)
            subscribers = list(self._subscribers)
        self._notify(subscribers)


@dataclass(frozen=True)
class AskHuman:
    """The push side of the queue. No read or answer access: only ``push``."""

    _queue: ApprovalQueue
    _scope: Scope
    _depth: int
    _lineage: tuple[str, ...]

    def push(self, req: InterruptRequest) -> Future[InterruptResponse]:
        return self._queue.push(req, scope=self._scope, depth=self._depth, lineage=self._lineage)

    def child(self, agent_id: str, run_id: str, depth: int, *, max_requests: int = 50,
              clock: ApprovalWaitClock | None = None) -> "LabelledAskHuman":
        return LabelledAskHuman(self, agent_id, run_id, depth, max_requests, clock)


def label_request(req: InterruptRequest, agent_id: str, run_id: str, depth: int) -> InterruptRequest:
    """Label a child's prompt while preserving the innermost existing child label."""
    payload = dict(req.payload)
    payload.setdefault("child", {"agent_id": agent_id, "run_id": run_id, "depth": depth})
    return req.model_copy(update={"reason": f"[{agent_id}, depth {depth}] {req.reason}", "payload": payload})


class LabelledAskHuman:
    """A child's queue push; children can request approval but cannot answer it."""

    def __init__(self, parent: _AskParent, agent_id: str, run_id: str, depth: int,
                 max_requests: int, clock: ApprovalWaitClock | None) -> None:
        self.parent, self.agent_id, self.run_id, self.depth = parent, agent_id, run_id, depth
        self.max_requests, self.clock = max_requests, clock
        self._count = 0
        self._lock = threading.Lock()
        self._automatic: set[str] = set()

    @property
    def _queue(self) -> ApprovalQueue:
        return self.parent._queue

    @property
    def _lineage(self) -> tuple[str, ...]:
        return (*self.parent._lineage, self.run_id)

    def child(self, agent_id: str, run_id: str, depth: int, *, max_requests: int = 50,
              clock: ApprovalWaitClock | None = None) -> "LabelledAskHuman":
        return LabelledAskHuman(self, agent_id, run_id, depth, max_requests, clock)

    def push(self, req: InterruptRequest) -> Future[InterruptResponse]:
        from ziro.graph.interrupts import InterruptResponse

        with self._lock:
            self._count += 1
            limited = self._count > self.max_requests
        labelled = label_request(req, self.agent_id, self.run_id, self.depth)
        if limited:
            future: Future[InterruptResponse] = Future()
            future.set_result(_with_note(InterruptResponse(action="deny", source="policy")))
        else:
            future = self.parent._queue.push(
                labelled, scope=f"run:{self.run_id}", depth=self.depth,
                lineage=self._lineage,
            )
            if self.clock is not None:
                self.clock.open()
        def finished(done: Future[InterruptResponse]) -> None:
            if self.clock is not None and not limited:
                self.clock.close()
            if done.done() and not done.cancelled():
                try:
                    response = done.result()
                except Exception:
                    return
                if response.source != "human":
                    with self._lock:
                        self._automatic.add(response.action)
        future.add_done_callback(finished)
        return future

    @property
    def automatic_note(self) -> str:
        with self._lock:
            actions = sorted(self._automatic)
        if not actions:
            return ""
        return "\n" + "\n".join(
            f"[An approval request from this subagent was answered automatically with '{action}'; no one was asked.]"
            for action in actions
        )

    @property
    def requested(self) -> bool:
        with self._lock:
            return self._count > 0


def make_ask_human(
    queue: ApprovalQueue, *, scope: Scope, depth: int, lineage: tuple[str, ...]
) -> AskHuman:
    """Bind one queue, scope and depth into the object that rides in ``configurable["ask_human"]``."""
    return AskHuman(queue, scope, depth, tuple(lineage))


async def consume(
    queue: ApprovalQueue,
    render: Callable[[InterruptRequest], InterruptResponse]
    | Callable[[InterruptRequest], Awaitable[InterruptResponse]],
) -> None:
    """Answer the queue one item at a time until it closes; a sync ``render`` runs off the loop."""
    loop = asyncio.get_running_loop()
    wake = asyncio.Event()

    def _changed() -> None:
        try:
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:  # the loop is gone: nothing left to wake
            pass

    unsubscribe = queue.subscribe(_changed)
    detach = queue.attach_consumer()
    try:
        while not queue._closed:  # noqa: SLF001 - the module owns both halves of this loop
            pending = queue.next()
            if pending is None:
                wake.clear()
                pending = queue.next()  # a push between the two calls is not lost
                if pending is None:
                    await wake.wait()
                    continue
            try:
                if inspect.iscoroutinefunction(render):
                    async_render = cast("Callable[[InterruptRequest], Awaitable[InterruptResponse]]", render)
                    resp = await async_render(pending.req)
                else:
                    sync_render = cast("Callable[[InterruptRequest], InterruptResponse]", render)
                    resp = await asyncio.to_thread(sync_render, pending.req)
                    if inspect.isawaitable(resp):  # an object whose ``async def __call__`` is the renderer
                        resp = await cast("Awaitable[InterruptResponse]", resp)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the queue records the deny itself
                queue.fail(pending.seq, exc)
                continue
            queue.answer(pending.seq, resp)
    finally:
        detach()
        unsubscribe()
