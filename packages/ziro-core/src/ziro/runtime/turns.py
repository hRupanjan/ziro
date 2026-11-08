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
from typing import TYPE_CHECKING, Literal, Protocol

from loguru import logger

from ziro.graph.approvals import ApprovalQueue
from ziro.state.threads_index import TurnMarker, close_turn, open_turn
from ziro.tools.procinfo import is_alive, proc_identity

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore


class MarkerStore(Protocol):
    """Where a turn's open marker lives."""

    def open(self, marker: TurnMarker) -> None:
        """Record ``marker`` as the open turn."""

    def close(self, turn_id: str) -> None:
        """Clear the marker while it is still ``turn_id``'s."""


class IndexMarker:
    """Root threads: the marker lives in the threads index (``threads.json``) under its file lock."""

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id

    def open(self, marker: TurnMarker) -> None:
        open_turn(self.thread_id, marker)

    def close(self, turn_id: str) -> None:
        close_turn(self.thread_id, turn_id)


class JobMarker:
    """Queue jobs: the job's ``RUNNING`` status is the marker, set and cleared by the worker as today.

    So both methods are no-ops: the worker marks the job ``RUNNING`` before the turn
    starts and ``DONE``/``ERROR`` after it ends, and recovery reads that status."""

    def open(self, marker: TurnMarker) -> None:
        """No-op: the worker has already marked the job ``RUNNING``."""

    def close(self, turn_id: str) -> None:
        """No-op: the worker marks the job terminal after the turn."""


def owner_is_dead(marker: TurnMarker) -> bool:
    """Whether a still-set marker belongs to a process that is gone (4.5).

    ``access_denied_alive``: a process we may not inspect counts as alive, so a live
    owner we cannot look at never reads as a crash."""
    return not is_alive(
        marker.pid, {"create_time": marker.create_time}, access_denied_alive=True
    )


def _this_process_marker(turn_id: str) -> TurnMarker:
    identity = proc_identity(os.getpid())
    # 0.0 only when the OS denied our own identity: the owner check then reads the
    # start time as unknown rather than pretending to know it.
    create_time = float(identity["create_time"]) if identity is not None else 0.0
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


async def offer_cut_off(
    queue: ApprovalQueue, graph: "CompiledStateGraph", config: "RunnableConfig",
    store: "BaseStore | None", thread_id: str,
) -> Literal["none", "left", "continue"]:
    """Offer a dead owner's cut-off turn (4.5): the one copy of detection, takeover, prompt and leave.

    The marker is taken over before asking, so of two processes opening the thread only one offers.
    ``continue`` keeps the takeover marker for the caller's ``TurnScope`` to replace; ``left`` has
    closed the round and the marker."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro.graph.journal import close_round, finished_calls
    from ziro.state.threads_index import take_over, turn_marker

    marker = turn_marker(thread_id)
    if marker is None or not owner_is_dead(marker):
        return "none"
    claimed = _this_process_marker(uuid.uuid4().hex)
    if not take_over(thread_id, marker.turn_id, claimed):
        return "none"
    proceed = False
    try:
        request = InterruptRequest(
            kind=InterruptKind.RESUME_TURN,
            reason="The last turn on this thread was cut off. Continue it?",
            payload={"finished_calls": await finished_calls(graph, config, store)},
            options=["continue", "leave"], default_action="leave",
        )
        response = await asyncio.wrap_future(queue.push(request, scope="session"))
        if response.action == "continue":
            proceed = True
            return "continue"
        await close_round(graph, config, store)
        return "left"
    finally:
        if not proceed:
            close_turn(thread_id, claimed.turn_id)
