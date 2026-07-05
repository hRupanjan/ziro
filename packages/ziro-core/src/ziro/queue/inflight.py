"""F13 level (a): the in-memory inflight buffer.

A per-thread FIFO buffer for keystrokes typed while a turn is mid-flight. Nothing
here is persisted — the worker queue (``worker.py``) is the durable surface, not
this. The FIFO + backpressure guarantees come free from ``asyncio.Queue``.
"""

from __future__ import annotations

import asyncio


class InflightBuffer:
    """Per-thread FIFO input buffer. IN-MEMORY ONLY — intra-session; nothing here
    is persisted (the worker queue is the durable surface, not this).

    One ``asyncio.Queue`` per ``thread_id``, created lazily. The producer (input
    reader) puts; the consumer (turn loop) gets at a turn boundary. Depth-capped: a
    full buffer applies backpressure to the producer (``await put`` blocks) so a
    user who floods the prompt during a long turn can't grow it without bound.
    """

    def __init__(self, max_depth: int = 16):
        self._max = max_depth
        self._queues: dict[str, asyncio.Queue[str]] = {}

    def _q(self, thread_id: str) -> asyncio.Queue[str]:
        q = self._queues.get(thread_id)
        if q is None:
            q = asyncio.Queue(maxsize=self._max)
            self._queues[thread_id] = q
        return q

    async def put(self, thread_id: str, message: str) -> None:
        """Append a message. Blocks (backpressure) if the buffer is at ``max_depth`` —
        the producer waits rather than dropping or unbounded-growing."""
        await self._q(thread_id).put(message)

    async def get(self, thread_id: str) -> str:
        """Pop the oldest message (FIFO). Blocks until one is available — the turn
        loop awaits here between turns instead of calling ``console.input`` directly."""
        return await self._q(thread_id).get()

    def depth(self, thread_id: str) -> int:
        q = self._queues.get(thread_id)
        return q.qsize() if q else 0
