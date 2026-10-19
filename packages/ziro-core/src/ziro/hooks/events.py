"""The lifecycle events channel: observers and deciding subscribers (D28, D29).

The runner publishes one ``LifecycleEvent`` per event it runs. Observers and streams are fed by one daemon
dispatcher thread through a bounded queue, so publication never blocks and a slow observer only costs drops
(counted). A deciding subscriber is consulted inline in the hook chain, bounded by its own timeout, and a
failure follows its ``on_error``. Nothing here raises into the caller and nothing is printed.
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import queue
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Literal, TypeVar, cast

from loguru import logger

from ziro.hooks.models import (
    NOTIFY_ONLY,
    TOOL_EVENTS,
    HookContext,
    HookDecision,
    HookEvent,
    HookOutcome,
    coerce_decision,
)

T = TypeVar("T")
_PREVIEW_CHARS = 200
_LOOP_RULE = ("a deciding async subscriber cannot run on the loop that drives the agent's turns; "
              "subscribe a sync function or subscribe from another loop")


@dataclass(frozen=True)
class EventDecision:
    verb: str
    reason: str
    decided_by: str


@dataclass(frozen=True)
class LifecycleEvent:
    """What an observer or deciding subscriber sees. ``tool_args`` is redacted; ``result_preview`` is cut to
    200 characters but NOT redacted, so tool output (a ``.env`` read, say) reaches subscribers as plain text."""

    event: HookEvent
    thread_id: str | None
    agent_id: str | None
    depth: int
    parent_id: str | None
    tool_name: str | None
    tool_args: Mapping[str, object] | None
    result_preview: str
    decision: EventDecision | None
    ts: float


def lifecycle_event(event: HookEvent, ctx: HookContext, outcome: HookOutcome | None) -> LifecycleEvent:
    """The read-only view subscribers get: tool args redacted, the result cut to a preview."""
    from ziro.io.turn_stream import _deep_redact, _extract_text

    def text(v: object) -> str | None:
        return v if isinstance(v, str) else None

    depth = ctx.config.get("subagent_depth") or 0
    args = _deep_redact(ctx.tool_args) if ctx.tool_args is not None else None
    decision = None
    if outcome is not None and (outcome.verb != "allow" or outcome.decided_by):
        decision = EventDecision(outcome.verb, outcome.reason, outcome.decided_by)
    return LifecycleEvent(
        event=event, thread_id=text(ctx.config.get("thread_id")), agent_id=text(ctx.config.get("agent_id")),
        depth=depth if isinstance(depth, int) else 0, parent_id=text(ctx.runtime.get("parent_thread_id")),
        tool_name=ctx.qualified_name or ctx.tool_name, tool_args=args,
        result_preview=_extract_text(ctx.tool_result)[:_PREVIEW_CHARS], decision=decision, ts=time.time())


def _in_thread(call: Callable[[], T], timeout: float | None) -> T:
    """Run ``call`` on a one-shot daemon thread and wait at most ``timeout`` (``TimeoutError``). The thread
    cannot be killed, so a wedged call lingers, but the caller is released at the bound."""
    fut: Future[T] = Future()

    def work() -> None:
        if not fut.set_running_or_notify_cancel():
            return
        try:
            fut.set_result(call())
        except Exception as exc:  # noqa: BLE001 - handed to the waiting caller
            fut.set_exception(exc)
        except BaseException as exc:  # noqa: BLE001 - SystemExit and the like must not reach the caller as is
            logger.debug("subscriber raised {}", type(exc).__name__)
            fut.set_exception(RuntimeError(type(exc).__name__))

    threading.Thread(target=work, daemon=True, name="ziro-subscriber").start()
    return fut.result(timeout)


def run_coro_blocking(aw: Awaitable[T], timeout: float | None) -> T:
    """Drive ``aw`` to completion on a fresh loop in a worker thread (``TimeoutError`` at ``timeout``)."""
    async def bounded() -> T:
        return await asyncio.wait_for(aw, timeout)

    return _in_thread(lambda: asyncio.run(bounded()), timeout)


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


@dataclass(eq=False)
class _Sub:
    fn: Callable[[LifecycleEvent], object]
    events: frozenset[HookEvent] | None
    matcher: str
    decide: bool
    timeout_s: float
    on_error: Literal["allow", "deny"]
    is_async: bool
    loop: asyncio.AbstractEventLoop | None  # the loop running at subscribe(), if any

    @property
    def name(self) -> str:
        return f"subscriber:{getattr(self.fn, '__name__', 'fn')}"

    def applies(self, event: HookEvent, tool_name: str | None) -> bool:
        if self.events is not None and event not in self.events:
            return False
        if event not in TOOL_EVENTS or self.matcher == "*":
            return True
        return tool_name is not None and fnmatch.fnmatch(tool_name, self.matcher)


class EventChannel:
    def __init__(self, *, maxsize: int = 1000) -> None:
        self._queue: queue.Queue[LifecycleEvent] = queue.Queue(maxsize)
        self._subs: tuple[_Sub, ...] = ()  # copy-on-write, so readers never lock
        self._lock = threading.Lock()
        self._dropped = 0
        self._dispatcher: threading.Thread | None = None
        self._turn_loop: asyncio.AbstractEventLoop | None = None

    @property
    def dropped(self) -> int:
        return self._dropped

    def _drop(self) -> None:
        with self._lock:
            self._dropped += 1

    # --- subscribing ---

    def subscribe(self, fn: Callable[[LifecycleEvent], object], *, events: Iterable[HookEvent] | None = None,
                  matcher: str = "*", decide: bool = False, timeout_s: float = 5.0,
                  on_error: Literal["allow", "deny"] = "allow") -> Callable[[], None]:
        wanted = frozenset(events) if events is not None else None
        if decide:
            if wanted is None:
                raise ValueError("decide=True needs explicit events")
            if notify := sorted(e.value for e in wanted & NOTIFY_ONLY):
                raise ValueError(f"cannot decide on notify-only events: {', '.join(notify)}")
        is_async = inspect.iscoroutinefunction(fn)
        loop = _running_loop()
        if decide and is_async and loop is not None and loop is self._turn_loop:
            raise RuntimeError(_LOOP_RULE)
        sub = _Sub(fn, wanted, matcher, decide, timeout_s, on_error, is_async, loop)
        with self._lock:
            self._subs = (*self._subs, sub)

        def unsubscribe() -> None:
            with self._lock:
                self._subs = tuple(s for s in self._subs if s is not sub)

        return unsubscribe

    def bind_turn_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Record the loop that drives the agent's turns; a deciding async subscriber on it would deadlock."""
        if any(s.decide and s.is_async and s.loop is loop for s in self._subs):
            raise RuntimeError(_LOOP_RULE)
        self._turn_loop = loop

    async def stream(self, *, events: Iterable[HookEvent] | None = None,
                     maxsize: int = 1000) -> AsyncIterator[LifecycleEvent]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[LifecycleEvent] = asyncio.Queue(maxsize)

        def put(ev: LifecycleEvent) -> None:
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                self._drop()

        unsubscribe = self.subscribe(lambda ev: loop.call_soon_threadsafe(put, ev), events=events)
        try:
            while True:
                yield await q.get()
        finally:
            unsubscribe()

    # --- deciding ---

    def wants(self, event: HookEvent) -> bool:
        """Does any observer or stream want ``event``? (Deciders are consulted separately.)"""
        return any(not s.decide and (s.events is None or event in s.events) for s in self._subs)

    def deciders(self, event: HookEvent, ctx: HookContext) -> list[_Sub]:
        name = ctx.qualified_name or ctx.tool_name
        return [s for s in self._subs if s.decide and s.applies(event, name)]

    def decide(self, sub: _Sub, ev: LifecycleEvent) -> HookDecision:
        """The subscriber's verdict. Never raises: a timeout or error becomes ``sub.on_error``."""
        try:
            return coerce_decision(self._call(sub, ev))
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - a broken decider is not consent
            logger.debug("deciding subscriber {} failed: {}", sub.name, type(exc).__name__)
            return HookDecision(verb=sub.on_error, reason=f"subscriber error: {str(exc) or type(exc).__name__}",
                                failed=True)

    def _call(self, sub: _Sub, ev: LifecycleEvent) -> object:
        if not sub.is_async:
            def sync() -> object:
                ret = sub.fn(ev)
                return run_coro_blocking(ret, sub.timeout_s) if inspect.isawaitable(ret) else ret

            return _in_thread(sync, sub.timeout_s)
        loop = sub.loop
        if loop is None:  # subscribed outside any loop: a private one
            return run_coro_blocking(_coro(sub, ev), sub.timeout_s)
        if _running_loop() is loop:
            raise RuntimeError("deciding subscriber's loop is the calling loop")  # would deadlock
        if loop.is_closed():
            raise RuntimeError("deciding subscriber's loop is closed")
        fut = asyncio.run_coroutine_threadsafe(_coro(sub, ev), loop)
        try:
            return fut.result(sub.timeout_s)
        except BaseException:
            fut.cancel()
            raise

    # --- publishing ---

    def publish(self, ev: LifecycleEvent) -> None:
        """Queue ``ev`` for observers; never blocks. A full queue counts a drop."""
        try:
            self._start_dispatcher()
            self._queue.put_nowait(ev)
        except queue.Full:
            self._drop()
        except Exception as exc:  # noqa: BLE001 - publication never takes a turn down
            logger.debug("event publication failed: {}", type(exc).__name__)

    def _start_dispatcher(self) -> None:
        if self._dispatcher is not None:
            return
        with self._lock:
            if self._dispatcher is None:
                t = threading.Thread(target=self._dispatch_loop, daemon=True, name="ziro-events")
                t.start()
                self._dispatcher = t

    def _dispatch_loop(self) -> None:
        while True:
            ev = self._queue.get()
            for sub in self._subs:
                if not sub.decide and sub.applies(ev.event, ev.tool_name):
                    self._deliver(sub, ev)

    def _deliver(self, sub: _Sub, ev: LifecycleEvent) -> None:
        try:
            if not sub.is_async:
                sub.fn(ev)
            elif sub.loop is None:
                run_coro_blocking(_coro(sub, ev), sub.timeout_s)
            elif not sub.loop.is_closed():
                asyncio.run_coroutine_threadsafe(_coro(sub, ev), sub.loop).add_done_callback(_log_failure)
        except Exception as exc:  # noqa: BLE001 - one bad observer must not stop the others
            logger.warning("event subscriber {} failed: {}", sub.name, type(exc).__name__)


def _coro(sub: _Sub, ev: LifecycleEvent) -> Coroutine[object, object, object]:
    return cast("Coroutine[object, object, object]", sub.fn(ev))


def _log_failure(fut: Future[object]) -> None:
    if not fut.cancelled() and (exc := fut.exception()) is not None:
        logger.warning("event subscriber failed: {}", type(exc).__name__)

