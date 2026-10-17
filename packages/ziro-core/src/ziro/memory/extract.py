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
from collections.abc import Coroutine

from loguru import logger

EXTRACT_TIMEOUT_S: float = 60.0

_TASKS: dict[str, set[asyncio.Task[None]]] = {}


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
) -> asyncio.Task[None]:
    """Run ``coro`` in the background on the running loop, tracked by ``thread_id``."""
    task = asyncio.get_running_loop().create_task(_guarded(coro, timeout))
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


__all__ = ["EXTRACT_TIMEOUT_S", "drain_extractions", "pending_extractions", "schedule_extraction"]
