"""Models for F13 Chat Queue.

``QueuedJob`` is the JSON-serializable record of one unit of background work — one
``build_graph`` invocation on one thread — that round-trips through the store
(Sqlite dev / Postgres prod) unchanged, mirroring the F09 ``SubagentRunRef`` /
``MemoryRecord`` precedent. ``QueueConfig`` is the per-agent ``queue_policy.yaml``
record, fail-safe-off like ``ShellConfig`` / ``WebFetchConfig`` (worker disabled
unless an agent opts in; the session queue is always available in interactive
mode and only reads ``inflight_max_depth``).
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from langgraph.store.base import Item
from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    REJECTED = "rejected"  # enqueue refused (queue full / backpressure)


class QueuedJob(BaseModel):
    """A unit of background work = one ``build_graph`` invocation on one thread.

    JSON-serializable end-to-end so it round-trips through the store
    (Sqlite dev / Postgres prod) unchanged — the F09 ``SubagentRunRef`` precedent.
    """

    job_id: str  # uuid4 hex
    user_id: str  # store namespace key: ("jobs", user_id)
    agent_id: str  # which profile to run (resolved at dequeue)
    thread_id: str  # the conversation thread this job runs on
    message: str  # the user turn to send
    # flavour-core: the flavour to scope this job's build to (None ⇒ no scoping).
    # A legacy stored job lacking the key loads as None (pydantic default), so the
    # store round-trip stays backward-compatible.
    flavour: str | None = None
    workspace: str | None = None
    # Host jobs (3.2): the process-local binding handle minted at submit. A job
    # with one runs on that binding's profile/llm/libraries; a recovered job whose
    # handle is gone (process restart) fails explicitly. Old records lacking the
    # key load as None (config job), so the store round-trip stays compatible.
    host_handle: str | None = None
    status: JobStatus = JobStatus.QUEUED
    created_at: str  # iso8601 utc
    started_at: str | None = None
    finished_at: str | None = None
    result: str | None = None  # the agent reply (extract_text of the tail)
    error: str | None = None
    interrupts: list[dict] = Field(default_factory=list)  # auto-resolved (chat_once parity)
    notices: list[str] = Field(default_factory=list)  # @ref / media notices for the turn

    def to_value(self) -> dict:
        """``store.put`` payload (mirrors ``MemoryRecord.to_value``)."""
        return self.model_dump()

    @classmethod
    def from_item(cls, item: Item) -> "QueuedJob":
        return cls(**item.value)


class QueueConfig(BaseModel):
    """``ziro/agents/<id>/queue_policy.yaml`` — per-agent rails (per-file fallback,
    DEFAULT OFF for the worker, like ``ShellConfig`` / ``WebFetchConfig``).

    Note: the session queue is a session convenience and is ALWAYS available in
    interactive mode; ``enabled`` here gates only the cross-thread WORKER queue.
    """

    enabled: bool = False  # worker queue off unless an agent opts in
    workers: int = 2  # asyncio worker-pool size (concurrency)
    max_depth: int = 32  # bound on QUEUED jobs (backpressure threshold)
    inflight_max_depth: int = 16  # bound on a session queue's typed lines
    # F58: when a typed line is delivered. ``turn_end`` is today's behaviour (at
    # the next turn boundary); ``all_idle`` holds a line typed WHILE a turn ran
    # until the thread's background subagents finish. A line typed while no turn
    # runs is never held, in either front-end.
    deliver_when: Literal["turn_end", "all_idle"] = "turn_end"
    job_recursion_limit: int = 50  # recursion_limit passed to a job's ainvoke
    requeue_running_on_start: bool = True  # recover orphaned RUNNING jobs after a crash
    result_ttl_days: int = 7  # delete finished jobs, their chat and media, after this; 0 or less keeps them
