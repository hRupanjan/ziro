"""F13 level (b): the store-mirrored job registry + bounded worker pool.

``JobRegistry`` is a single-writer status registry mirrored to the store under
``("jobs", user_id)`` (precedent: ``("memory", uid, aid)`` /
``("subagent_runs", thread)``). ``WorkerPool`` drives the UNCHANGED ``build_graph``
exactly as ``chat_once.run`` does — a background job is the existing headless turn,
run on a worker thread.

Store API note: the LangGraph ``BaseStore`` (``SqliteStore`` dev /
``PostgresStore`` prod) exposes ``put`` / ``get`` / ``search`` SYNCHRONOUSLY (see
``ziro/memory/store.py``). ``JobRegistry`` wraps every mutation in one
``asyncio.Lock``-guarded path (so concurrent workers can't interleave a write), but
the put/get/search calls themselves are sync.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.store.base import BaseStore
from loguru import logger

from ziro.core.resources import job_setting
from ziro.queue.host_jobs import drop_host_job, get_host_job
from ziro.queue.models import JobStatus, QueueConfig, QueuedJob


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _days_since(stamp: str, now: datetime) -> float:
    """Days since an ISO time. One that cannot be read counts as now: what it dates is kept."""
    try:
        return (now - datetime.fromisoformat(stamp)).total_seconds() / 86400
    except (TypeError, ValueError):
        return 0.0


def _last_human_job(messages: list | None) -> str | None:
    """The job id the newest human message was tagged with, if any."""
    for m in reversed(messages or []):
        if getattr(m, "type", None) == "human":
            return m.additional_kwargs.get("queue_job_id")
    return None


class JobRegistry:
    """Single-writer status registry mirrored to the store ``("jobs", user_id)``.

    Every mutation goes through one ``asyncio.Lock``-guarded path, so concurrent
    workers can never interleave a put → no registry race. The store mirror is the
    SOURCE OF TRUTH on restart; the in-memory dict is a hot cache for fast polls.
    """

    def __init__(self, store: BaseStore):
        self._store = store
        self._lock = asyncio.Lock()
        self._cache: dict[str, QueuedJob] = {}

    @staticmethod
    def _ns(user_id: str) -> tuple[str, str]:
        return ("jobs", user_id)  # precedent: ("memory", uid, aid) / ("subagent_runs", thread)

    async def create(self, job: QueuedJob) -> None:
        async with self._lock:
            self._cache[job.job_id] = job
            self._store.put(self._ns(job.user_id), job.job_id, job.to_value())

    async def mark(self, job: QueuedJob, status: JobStatus, **fields: Any) -> QueuedJob:
        async with self._lock:
            job.status = status
            if status is JobStatus.RUNNING:
                job.started_at = _now()
            if status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.REJECTED):
                job.finished_at = _now()
            for k, v in fields.items():
                setattr(job, k, v)
            self._cache[job.job_id] = job
            self._store.put(self._ns(job.user_id), job.job_id, job.to_value())
            # Host jobs (3.2): every terminal path drops its binding here, so the
            # strong reference cannot outlive the job (queue-full rejection and
            # restart recovery included: both go through mark).
            if status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.REJECTED) and job.host_handle:
                drop_host_job(job.host_handle)
            return job

    def get(self, user_id: str, job_id: str) -> QueuedJob | None:
        if job_id in self._cache:
            return self._cache[job_id]
        item = self._store.get(self._ns(user_id), job_id)
        return QueuedJob.from_item(item) if item else None

    def list(self, user_id: str) -> List[QueuedJob]:
        """Every job of the user, oldest first. Paged: the store's ``search`` stops at 10 by default, newest
        first, so a restart missed queued jobs (#239)."""
        jobs: dict[str, QueuedJob] = {}  # keyed: another process's write can shift a row into the next page
        offset = 0
        while page := self._store.search(self._ns(user_id), limit=100, offset=offset):
            offset += len(page)
            for item in page:
                job = QueuedJob.from_item(item)
                jobs[job.job_id] = job
        return sorted(jobs.values(), key=lambda j: j.created_at)

    async def reap(
        self, cfg: QueueConfig, user_id: str, *, checkpointer: BaseCheckpointSaver, keep_thread: str | None = None,
    ) -> int:
        """Delete the user's finished jobs of this workspace that are older than ``result_ttl_days``, with the
        chat and media of a job's own thread. Returns the number of rows removed. 0 or less, or a value that
        is no number, keeps everything. ``keep_thread`` is one the caller is about to use."""
        ttl = job_setting(cfg, "result_ttl_days")
        if isinstance(ttl, bool) or not isinstance(ttl, int | float) or not ttl > 0:
            return 0
        from ziro.core.paths import resolve_workspace_root
        from ziro.memory.checkpointer import delete_thread
        from ziro.state.snapshot import thread_config

        # checkpoints and media are per workspace: a row of another one (or of none) is left alone
        workspace, now = resolve_workspace_root(), datetime.now(timezone.utc)
        jobs = self.list(user_id)
        old = [j for j in jobs
               if j.status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.REJECTED)
               and j.workspace and Path(j.workspace).resolve() == workspace
               and _days_since(j.finished_at or j.created_at, now) > ttl]
        gone = {j.job_id for j in old}
        kept = {j.thread_id for j in jobs if j.job_id not in gone}  # ``submit`` can reuse a job's thread
        kept |= {keep_thread} if keep_thread else set()
        removed = 0
        for job in old:
            try:
                # only the thread made for this user's jobs: any other one is the caller's own
                if job.thread_id.startswith(f"job::{user_id}::") and job.thread_id not in kept:
                    last = await checkpointer.aget_tuple(thread_config(job.thread_id))
                    ended = _days_since(job.finished_at or job.created_at, now)
                    # saved after the job ended: the user went on in it, so it is their chat now and stays
                    if last is None or _days_since(last.checkpoint["ts"], now) >= ended:
                        await delete_thread(job.thread_id, checkpointer=checkpointer, store=self._store)
                async with self._lock:
                    self._store.delete(self._ns(user_id), job.job_id)
                    self._cache.pop(job.job_id, None)
                removed += 1
            except Exception as exc:  # noqa: BLE001 - one bad row never stops the others
                logger.warning("could not delete the finished job {}: {}", job.job_id, type(exc).__name__)
        return removed

    async def recover(self, cfg: QueueConfig, user_id: str) -> List[QueuedJob]:
        """After a (re)start: QUEUED → re-enqueue; RUNNING orphans → requeue or ERROR."""
        to_requeue: List[QueuedJob] = []
        for job in self.list(user_id):
            if job.status is JobStatus.QUEUED:
                to_requeue.append(job)
            elif job.status is JobStatus.RUNNING:
                if cfg.requeue_running_on_start:
                    to_requeue.append(await self.mark(job, JobStatus.QUEUED))
                else:
                    await self.mark(
                        job,
                        JobStatus.ERROR,
                        error="orphaned: process restarted mid-run",
                    )
        return to_requeue


class WorkerPool:
    """Bounded asyncio worker pool. ``workers`` tasks pull ``QueuedJob``s off an
    ``asyncio.Queue(maxsize=max_depth)`` and drive ``build_graph(...).ainvoke`` on
    each job's own thread. No graph topology change — a worker is just a loop around
    the SAME ``ainvoke`` ``chat_once`` already calls.
    """

    def __init__(
        self,
        cfg: QueueConfig,
        registry: JobRegistry,
        *,
        store: BaseStore,
        checkpointer: BaseCheckpointSaver,
    ):
        self._cfg = cfg
        self._reg = registry
        self._store = store
        self._cp = checkpointer
        self._queue: asyncio.Queue[QueuedJob] = asyncio.Queue(
            maxsize=job_setting(cfg, "max_depth")
        )
        self._workers: list[asyncio.Task] = []
        # flavour-core: serializes the per-job flavour-sensitive BUILD window (see
        # _run_one). The active flavour is a process-global; with workers > 1, two
        # different-flavour jobs would race on it across the build's MCP-connect
        # await. Only the builds serialize — the RUN stays concurrent (the overlay
        # is baked into the built graph, so the turn never re-reads the global).
        self._build_lock = asyncio.Lock()

    async def submit(
        self,
        *,
        user_id: str,
        agent_id: str,
        message: str,
        thread_id: str | None = None,
        flavour: str | None = None,
        workspace: str | None = None,
        host_handle: str | None = None,
    ) -> QueuedJob:
        job = QueuedJob(
            job_id=uuid.uuid4().hex,
            user_id=user_id,
            agent_id=agent_id,
            thread_id=thread_id or f"job::{user_id}::{uuid.uuid4().hex[:8]}",
            message=message,
            flavour=flavour,
            workspace=workspace,
            host_handle=host_handle,
            created_at=_now(),
        )
        await self._reg.create(job)  # persisted BEFORE enqueue → survives a crash here
        try:
            self._queue.put_nowait(job)  # backpressure: full queue → REJECTED
        except asyncio.QueueFull:
            return await self._reg.mark(
                job, JobStatus.REJECTED, error="queue full (max_depth reached)"
            )
        return job

    def _job_config(self, job: QueuedJob):
        """The corrected agent id + the per-job RunnableConfig, threaded with the
        job's flavour. Returns ``(agent_id, config)``.

        Defense-in-depth (flavour-core invariant): an out-of-flavour ``job.agent_id``
        is corrected to the flavour's default_agent, so the worker never runs an
        out-of-flavour agent under the flavour's policy overlay. Extracted so it is
        unit-testable without a real graph build."""
        from langchain_core.runnables import RunnableConfig

        from ziro.runtime.runner import _flavour_safe_agent_id

        agent_id = _flavour_safe_agent_id(job.flavour, job.agent_id)
        cfg: RunnableConfig = {
            "configurable": {
                "thread_id": job.thread_id,
                "user_id": job.user_id,
                "agent_id": agent_id,
                # flavour-core: carried so graph nodes can key memory/threads by
                # flavour (Phase C), matching the TurnRunner/ChatSession config.
                "flavour": job.flavour,
                **({"workspace": job.workspace} if job.workspace is not None else {}),
            },
            "recursion_limit": job_setting(self._cfg, "job_recursion_limit"),
        }
        return agent_id, cfg

    async def _run_one(self, job: QueuedJob) -> None:
        from langgraph.types import Command

        from ziro.runtime.runner import _activate_flavour
        from ziro.core.agent_profiles import get_agent_profile
        from ziro.core.config import get_agent_llm
        from ziro.graph.graph import build_graph
        from ziro.graph.interrupts import (
            MAX_INTERRUPT_ROUNDS,
            InterruptRequest,
            render_non_interactive,
            resume_value,
        )
        from ziro.graph.approvals import ApprovalQueue, make_ask_human
        from ziro.runtime.turns import JobMarker, TurnScope
        from ziro.graph.state import collect_turn_reply
        from ziro.io.attachments import build_turn
        from ziro.tools.bootstrap import build_local_registry
        from ziro.tools.mcp_manager import McpManager

        # Host jobs (3.2): a job whose binding is gone (process restart) fails
        # explicitly BEFORE any build: it never falls back to config resolution.
        binding = get_host_job(job.host_handle) if job.host_handle else None
        if job.host_handle and binding is None:
            await self._reg.mark(
                job, JobStatus.ERROR, error="host sources unavailable after restart"
            )
            return
        recovered = job.started_at is not None
        await self._reg.mark(job, JobStatus.RUNNING)
        mcp_manager: McpManager | None = None
        try:
            # flavour-core: the flavour-sensitive BUILD window. The active flavour is
            # a process-global that the policy loaders read — build_local_registry
            # (shell/webfetch/voice/fs overlays) AND build_graph (guardrails via
            # load_policies) — and there's an ``await`` (MCP connect) between them.
            # With workers > 1, a concurrent job's _activate_flavour would stomp the
            # global mid-build, so serialize the whole activate→build span under the
            # pool's build lock. Once built, the overlay is BAKED into the graph's
            # config; the RUN below re-reads nothing, so it stays OUTSIDE the lock
            # and jobs run concurrently — only the builds serialize.
            async with self._build_lock:
                _activate_flavour(job.flavour)
                agent_id, cfg = self._job_config(job)
                if binding is not None:
                    # Host job (3.2): run on the binding's own profile/llm/libraries.
                    profile = binding.profile
                    cfg["configurable"]["skill_library"] = binding.skill_library
                else:
                    profile = get_agent_profile(agent_id)
                # plugin-config: THIS job's policy ceiling, resolved once per job
                # build from its own profile (mirrors TurnRunner.__init__ /
                # ChatSession.__post_init__) and threaded into the job's
                # configurable so the skills seam (ziro.rag.retriever) and the
                # subagents seam (ziro.subagents.tool) — both read via
                # active_ids_from_configurable — gate for background jobs too.
                from ziro.plugins.discovery import (
                    _resolve_plugin_gate,
                    effective_active_ids,
                    merge_plugin_mcp_servers,
                )

                plugin_gate = _resolve_plugin_gate(profile)
                cfg["configurable"]["plugin_gate"] = plugin_gate
                # plugin-config: deliberately NOT calling `register_preapproved`
                # here, unlike TurnRunner.__init__ / ChatSession.__post_init__ —
                # a background job never installs plugins, so there is nothing
                # for a registered marketplace fetch origin to serve. Omission
                # by decision, not an oversight.
                llm = binding.llm if binding is not None else get_agent_llm(profile)
                registry = build_local_registry(self._store, profile=profile)
                if binding is not None:
                    # Host jobs spawn the agent's declared children like an
                    # interactive turn, under the same spawn permission ceiling and
                    # write scopes (config jobs have never registered spawn tools).
                    from ziro.memory.write_scopes import profile_write_kinds
                    from ziro.subagents.ceiling import build_spawn_ceiling
                    from ziro.subagents.orchestrator import SpawnContext
                    from ziro.tools.bootstrap import register_subagent_tools

                    register_subagent_tools(
                        registry,
                        SpawnContext(
                            llm=llm, store=self._store, checkpointer=self._cp,
                            registry=registry,
                            parent_core=list(profile.load_tool_policy().core_tools),
                            subagents=binding.subagent_library,
                            skills=binding.skill_library,
                            memory_write_kinds=profile_write_kinds(profile),
                            ceiling=build_spawn_ceiling(profile),
                            secret_store=binding.secret_store,
                            on_usage=binding.on_usage,
                        ),
                        profile,
                    )
                # F18: a per-job McpManager owns sessions and (re)ingests tools
                # idempotently; connect_all is non-fatal. Torn down in finally so a
                # long-running worker never leaks stdio subprocesses / sockets.
                # F33.4: background jobs are headless — plugin stdio/subprocess MCP
                # servers stay inert (fail-closed); http/sse plugin servers surface.
                # plugin-config: active_ids scopes the merge to this job's
                # thread-effective, gate-filtered plugin set (previously omitted
                # entirely — a pre-existing gap from the earlier thread-scoped-
                # plugins feature, not this one: per-thread plugin scoping never
                # reached queued jobs' MCP merge until now).
                from ziro.tools.mcp_catalog import resolve_agent_mcp

                mcp_cfg = merge_plugin_mcp_servers(
                    resolve_agent_mcp(profile), headless=True,
                    active_ids=effective_active_ids(job.thread_id, gate=plugin_gate),
                )
                mcp_manager = McpManager(registry, mcp_cfg)
                await mcp_manager.connect_all()
                graph = build_graph(
                    llm, self._store, self._cp, registry=registry, profile=profile,
                    headless=True,  # F33.5: background jobs keep plugin shell hooks inert
                    secret_store=binding.secret_store if binding is not None else None,
                    on_usage=binding.on_usage if binding is not None else None,
                )

            checkpoint = await graph.aget_state(cfg) if recovered else None
            recovering = bool(checkpoint and checkpoint.next and checkpoint.values.get("messages"))
            human = None
            # A turn that reached its terminal checkpoint before the crash is finalized, never run again.
            finished = bool(
                checkpoint and not checkpoint.next and _last_human_job(checkpoint.values.get("messages")) == job.job_id
            )
            if not recovering and not finished:
                human, _ = build_turn(
                    job.message, None, profile.load_attachment_config(),
                    profile.load_fs_config(), job.thread_id,
                )
                human.additional_kwargs["queue_job_id"] = job.job_id  # recovery tells its own finished turn apart

            # Headless interrupt resume — fail-closed, exactly like chat_once.run.
            invoke_input: "dict | Command | None" = None if human is None else {"messages": [human], "turn_notices": [], "steers_delivered": []}
            log: list[dict] = []
            result: dict = dict(checkpoint.values) if finished and checkpoint else {}
            approval_queue = ApprovalQueue()
            from ziro.graph.journal import close_round

            async def _close_job_round(_thread_id: str) -> None:
                await close_round(graph, cfg, self._store)

            async with TurnScope(
                approval_queue, job.thread_id, marker=JobMarker(), on_close=_close_job_round
            ) as turn:
                cfg["configurable"].update({
                    "ask_human": make_ask_human(approval_queue, scope=turn.scope, depth=0, lineage=()),
                    "session_id": job.thread_id,
                    "turn_id": turn.turn_id,
                })
                for _ in range(0 if finished else MAX_INTERRUPT_ROUNDS):
                    result = await graph.ainvoke(invoke_input, cfg, durability="sync")
                    interrupts = result.get("__interrupt__")
                    if not interrupts:
                        break
                    resume = {}
                    for intr in interrupts:
                        req = InterruptRequest(**intr.value)
                        fut = approval_queue.push(req, scope=turn.scope)
                        resp = await asyncio.wrap_future(fut)
                        log.append({"kind": req.kind.value, "action": resp.action})
                        resume[intr.id] = resume_value(req, resp)
                    invoke_input = Command(resume=resume)
                log = [{"kind": req.kind.value, "action": resp.action}
                       for req, resp in approval_queue.turn_log(turn.turn_id)]

            await self._reg.mark(
                job,
                JobStatus.DONE,
                result=collect_turn_reply(result["messages"]),
                interrupts=log,
                notices=list(result.get("turn_notices") or []),
            )
        except Exception as exc:  # noqa: BLE001 — never crash a worker
            logger.exception("job {} failed", job.job_id)
            await self._reg.mark(job, JobStatus.ERROR, error=str(exc))
        finally:
            from ziro.memory.extract import drain_extractions

            await drain_extractions(job.thread_id)  # only this job's tasks; others share the loop
            if mcp_manager is not None:
                await mcp_manager.aclose()

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._run_one(job)
            finally:
                self._queue.task_done()

    async def start(self, user_id: str, *, reserve: int = 0, keep_thread: str | None = None) -> None:
        """Recover the user's unfinished jobs, delete the old finished ones and start the workers. ``reserve``
        queue slots stay free for jobs the caller is about to submit: no worker has taken one yet when it
        does. ``keep_thread`` is the thread such a job continues, so it is not deleted first."""
        for job in await self._reg.recover(self._cfg, user_id):  # restart recovery, oldest first
            if 0 < self._queue.maxsize <= self._queue.qsize() + reserve:
                await self._reg.mark(
                    job, JobStatus.REJECTED, error="queue full on recovery"
                )
            else:
                self._queue.put_nowait(job)
        try:
            await self._reg.reap(self._cfg, user_id, checkpointer=self._cp, keep_thread=keep_thread)
        except Exception as exc:  # noqa: BLE001 - cleanup never stops the pool from starting
            logger.warning("finished jobs were not cleaned up: {}", type(exc).__name__)
        self._workers = [
            asyncio.create_task(self._worker()) for _ in range(job_setting(self._cfg, "workers"))
        ]

    async def drain(self) -> None:
        await self._queue.join()
        for w in self._workers:
            w.cancel()
        from ziro.code.runtime import close_pool

        await close_pool()  # F60: no script's process outlives the jobs

    async def stop(self) -> None:
        """Cancel every worker task and AWAIT the cancellations, so nothing is
        left pending at loop close (an unjoined cancel can print "Task was
        destroyed" to stderr). Idempotent."""
        workers, self._workers = self._workers, []
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        from ziro.code.runtime import close_pool

        await close_pool()
