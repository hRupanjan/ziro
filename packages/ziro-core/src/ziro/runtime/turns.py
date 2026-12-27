"""F45 phase 0: one scope per turn, and the turn-open marker.

``TurnScope`` is entered by every host's turn loop (``run_turn``, the REPL's
``_process`` and the queue worker's job loop). It creates the turn id, records that
a turn is open, and on the way out cancels the turn's ``turn:`` approval items,
closes the round when the turn was stopped or errored, and clears the marker, in
that order and each step on its own.

The marker is what tells a cut-off turn from one the user stopped, one that errored
and a step-limited one (4.5): it is still set **and** its owner process is dead.
Root threads keep it in the threads index (``IndexMarker``); a queue job's
``RUNNING`` status is its marker (``JobMarker``).

Nothing here writes to stdout or stderr: the graph thread enters and leaves this
scope (AGENTS.md), so a failure is logged through loguru.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import TYPE_CHECKING, Literal, Protocol, cast

from loguru import logger

from ziro.graph.approvals import ApprovalQueue
from ziro.state.threads_index import TurnMarker, close_turn, open_turn
from ziro.tools.procinfo import is_alive, proc_identity

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore

    from ziro.subagents.records import SpawnRecordStore


TURN_BUSY_MESSAGE = (
    "This thread has a turn running in another ziro process. Wait for it to finish, or open another thread."
)


class TurnBusy(Exception):
    """Another live process holds this thread's root lease: this turn does not start.

    Raised by ``TurnScope`` before the turn's marker is touched. The TUI, the REPL and ``ziro -p`` catch it and
    say ``TURN_BUSY_MESSAGE``; the SDK (``Agent.turn``/``aturn``) lets it propagate."""

    def __init__(self, message: str = TURN_BUSY_MESSAGE) -> None:
        super().__init__(message)


class MarkerStore(Protocol):
    """Where a turn's open marker lives."""

    def open(self, marker: TurnMarker) -> None:
        """Record ``marker`` as the open turn."""

    def close(self, turn_id: str) -> None:
        """Clear the marker while it is still ``turn_id``'s."""


class IndexMarker:
    """Root threads: the marker lives in the threads index (``threads.json``) under its file lock.

    With a spawn-record store the open turn also holds the root thread's lease (6.2): the marker says a
    turn was open, the lease says whether its owner is still there."""

    def __init__(self, thread_id: str, records: "SpawnRecordStore | None" = None, user_id: str = "default") -> None:
        self.thread_id, self.records, self.user_id = thread_id, records, user_id

    def open(self, marker: TurnMarker) -> None:
        if self.records is not None:
            self._claim()
        open_turn(self.thread_id, marker)

    def _claim(self) -> None:
        """Take the root lease or raise ``TurnBusy``, before the marker is touched: a live owner's marker stays."""
        from ziro.core.paths import data_identity
        from ziro.subagents.leases import OwnerId, keeper_for

        records = cast("SpawnRecordStore", self.records)
        keeper = keeper_for(records)
        root = {"data_dir": data_identity(), "user_id": self.user_id, "session_id": self.thread_id}
        if not records.claim_root(self.thread_id, keeper.owner_key, root):
            # not expired, but its owner may be provably gone (a crash a moment ago): take it from the dead one
            held_by = records.owner_of(self.thread_id)
            try:
                previous = OwnerId.decode(held_by) if held_by else None
            except (TypeError, ValueError):
                previous = None
            if previous is None or not keeper.try_take(self.thread_id, previous):
                raise TurnBusy()
            return
        keeper.hold(self.thread_id)
    def close(self, turn_id: str) -> None:
        close_turn(self.thread_id, turn_id)
        _release_root(self.records, self.thread_id)


def _release_root(records: "SpawnRecordStore | None", thread_id: str) -> None:
    """The turn is over: the root lease is finished, so no later open reads it as a crash."""
    if records is None:
        return
    from ziro.subagents.leases import keeper_for

    keeper = keeper_for(records)
    records.finish_root(thread_id, keeper.owner_key)
    keeper.release(thread_id)


class JobMarker:
    """Queue jobs: the job's ``RUNNING`` status is the marker, set and cleared by the worker as today.

    So both methods are no-ops: the worker marks the job ``RUNNING`` before the turn
    starts and ``DONE``/``ERROR`` after it ends, and recovery reads that status."""

    def open(self, marker: TurnMarker) -> None:
        """No-op: the worker has already marked the job ``RUNNING``."""

    def close(self, turn_id: str) -> None:
        """No-op: the worker marks the job terminal after the turn."""


def release_own_turn(thread_id: str, records: "SpawnRecordStore | None" = None) -> bool:
    """Clear the open-turn marker of ``thread_id`` only when this process owns it; True when cleared.

    The one release for a session end, a thread switch and the REPL's exit: a marker another live process
    wrote (we got ``TurnBusy``, or only opened the thread), or one a dead process left for the resume offer,
    stays. Ours is cleared with its root lease."""
    from ziro.state.threads_index import turn_marker

    marker = turn_marker(thread_id)
    if marker is None:
        return False
    if not _owns(marker):
        return False
    cleared = close_turn(thread_id, marker.turn_id)
    if cleared:
        _release_root(records, thread_id)
    return cleared


def _owns(marker: TurnMarker) -> bool:
    """Whether ``marker`` was written by this very process (pid and start time; the pid alone when the OS hid ours)."""
    mine = _this_process_marker("")
    if marker.pid != mine.pid:
        return False
    return marker.create_time is None or mine.create_time is None or abs(marker.create_time - mine.create_time) <= 1.0


def owner_is_dead(marker: TurnMarker) -> bool:
    """Whether a still-set marker belongs to a process that is gone (4.5).

    ``access_denied_alive``: a process we may not inspect counts as alive, so a live
    owner we cannot look at never reads as a crash."""
    return not is_alive(
        marker.pid, {"create_time": marker.create_time}, access_denied_alive=True
    )


def _this_process_marker(turn_id: str) -> TurnMarker:
    identity = proc_identity(os.getpid())
    # None when the OS denied our own identity: the owner check then goes by the pid alone.
    create_time = float(identity["create_time"]) if identity is not None else None
    return TurnMarker(turn_id=turn_id, pid=os.getpid(), create_time=create_time)


class TurnScope:
    """One turn: its id, its ``turn:`` approval scope and its open marker.

    ``stopped_or_errored`` is set from the body's exception in ``__aexit__`` (any
    exception, ``asyncio.CancelledError`` included). ``on_close`` runs only then; it
    is the round-closing hook (Task 0.6 passes ``close_round``). An exception from
    the body is never swallowed: ``__aexit__`` returns ``False``.
    """

    def __init__(
        self,
        queue: ApprovalQueue,
        thread_id: str,
        *,
        marker: MarkerStore,
        on_close: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.queue = queue
        self.thread_id = thread_id
        self.marker = marker
        self.on_close = on_close
        self.turn_id = uuid.uuid4().hex
        self.stopped_or_errored = False

    @property
    def scope(self) -> str:
        """The approval scope of this turn's own prompts: ``turn:<id>`` (4.1)."""
        return f"turn:{self.turn_id}"

    async def __aenter__(self) -> TurnScope:
        try:
            self.marker.open(_this_process_marker(self.turn_id))
        except TurnBusy:
            raise  # another process owns the thread: starting would run two turns on one checkpoint thread
        except Exception as exc:  # noqa: BLE001 - a marker write must never end a turn
            logger.opt(exception=exc).warning(
                "turn marker not written for thread {}: the turn runs unmarked", self.thread_id
            )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        self.stopped_or_errored = exc_type is not None
        try:
            self.queue.cancel_scope(self.scope)
        except Exception as exc_:  # noqa: BLE001 - the remaining steps must still run
            logger.opt(exception=exc_).warning("cancelling turn {} items failed", self.turn_id)
        if self.stopped_or_errored and self.on_close is not None:
            try:
                await self.on_close(self.thread_id)
            except asyncio.CancelledError:
                logger.warning("closing the round on thread {} was cancelled", self.thread_id)
            except Exception as exc_:  # noqa: BLE001 - never hide the turn's own exception
                logger.opt(exception=exc_).warning(
                    "closing the round on thread {} failed", self.thread_id
                )
        try:
            self.marker.close(self.turn_id)
        except Exception as exc_:  # noqa: BLE001 - the turn's own exception must win
            logger.opt(exception=exc_).warning(
                "turn marker not cleared for thread {}", self.thread_id
            )
        return False


class Children(Protocol):
    """A root thread's orphaned children (``subagents.recovery.ChildRecovery``)."""

    async def pending(self) -> int: ...
    async def recover(self) -> None: ...
    async def abandon(self) -> None: ...


async def _owner_gone(graph: "CompiledStateGraph", thread_id: str, marker: TurnMarker) -> bool:
    """Whether the process that opened ``marker``'s turn is gone, and the thread's lease is now ours.

    The root lease decides when the thread has one (a live owner renews it, so only the owner offers); a
    marker with no lease behind it, such as one an older version wrote, falls back to its pid."""
    records = getattr(getattr(graph, "checkpointer", None), "spawn_records", None)
    row = await records.get(thread_id) if records is not None else None
    if records is None or row is None or row["status"] != "running":
        return owner_is_dead(marker)
    from ziro.subagents.leases import OwnerId, keeper_for

    try:
        previous = OwnerId.decode(str(row["owner"])) if row["owner"] else None
    except (TypeError, ValueError):
        previous = None
    return await asyncio.to_thread(keeper_for(records).try_take, thread_id, previous)


async def offer_cut_off(
    queue: ApprovalQueue, graph: "CompiledStateGraph", config: "RunnableConfig",
    store: "BaseStore | None", thread_id: str, *, children: Children | None = None,
) -> Literal["none", "left", "continue", "recovered"]:
    """Offer what a dead process left on this thread (4.5, 6.4): the one copy of detection, takeover,
    prompt and leave, for a cut-off turn, for orphaned children, or both in one prompt.

    The root lease is taken before asking (the marker too), so of two processes opening the thread only
    one offers. ``continue`` recovers the children first and keeps the takeover marker for the caller's
    ``TurnScope`` to replace; ``recovered`` means only children were offered and are driving. ``left``
    abandons the children, closes the round and the marker."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro.graph.journal import close_round, round_calls
    from ziro.state.threads_index import take_over, turn_marker

    marker = turn_marker(thread_id)
    claimed: TurnMarker | None = None
    if marker is not None and await _owner_gone(graph, thread_id, marker):
        taken = _this_process_marker(uuid.uuid4().hex)
        if take_over(thread_id, marker.turn_id, taken):
            claimed = taken
    orphaned = children is not None and await children.pending() > 0
    if claimed is None and not orphaned:
        return "none"
    proceed = False
    try:
        finished, pending = await round_calls(graph, config, store) if claimed is not None else ([], [])
        request = InterruptRequest(
            kind=InterruptKind.RESUME_TURN,
            reason=("The last turn on this thread was cut off. Continue it?" if claimed is not None
                    else "Subagents were still running when ziro stopped. Continue them?"),
            payload={"finished_calls": finished, "pending_calls": pending},
            options=["continue", "leave"], default_action="leave",
        )
        response = await asyncio.wrap_future(queue.push(request, scope="session"))
        if response.action == "continue":
            if children is not None:
                await children.recover()
            proceed = claimed is not None
            return "continue" if claimed is not None else "recovered"
        if children is not None:
            await children.abandon()
        if claimed is not None:
            await close_round(graph, config, store)
        return "left"
    finally:
        if claimed is not None and not proceed:
            close_turn(thread_id, claimed.turn_id)
            _release_root(getattr(getattr(graph, "checkpointer", None), "spawn_records", None), thread_id)
