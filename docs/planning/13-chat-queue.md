# Chat Queue Plan

> ## STATUS: SCHEDULED — no hard deps
>
> F13 has **no hard dependencies**. It is a **driver-loop + background-runner**
> feature: no graph topology change, no new `AgentState` field (see *State changes*).
> Soft deps are **F5 HITL** (ordering must cooperate with an open approval) and
> **F12 CLI Revamp** (a future TUI renders queue depth / job status). Both are
> *soft*: F13 ships and is correct without either.
>
> **Design intent (locked with the user):** TWO levels of queuing, **both in
> scope**:
> 1. **Inflight buffering** — messages typed while the agent is mid-turn are queued
>    (a per-thread `asyncio.Queue`) and drained **FIFO** when the turn finishes. No
>    dropped, no interleaved input. It MUST cooperate with HITL: a queued message
>    never jumps an open approval.
> 2. **Cross-thread worker queue** — submit a `(profile, thread, message)` job to
>    run in the background via a bounded `asyncio` worker pool; record status
>    (`queued`→`running`→`done`/`error`) in a registry; expose submit/poll. The
>    registry **and results are mirrored to the store** (`get_store()` — Sqlite dev
>    / Postgres prod) so background jobs **survive a restart** and carry unchanged
>    to Prod.

---

## Context

DeepAgent's interactive driver loop is **strictly blocking**: it reads one line,
runs the whole turn (including the F02 interrupt resume sub-loop), prints the
reply, then reads the next line. Nothing the user types during a turn is captured
— `console.input` is not even called until `graph.ainvoke` has fully returned.
Here is the loop verbatim ([`app/main.py:86-132`](../../app/main.py)):

```python
while True:
    try:
        user_input = console.input("[bold green]You:[/bold green] ").strip()   # :88  — blocks for input
    except (EOFError, KeyboardInterrupt):
        print("\nGoodbye.")
        break
    ...
    invoke_input: "dict | Command" = {"messages": [human]}
    while True:                                                                  # :117 — F02 interrupt resume sub-loop
        result = await graph.ainvoke(invoke_input, config=config)               # :118 — BLOCKS the whole loop
        interrupts = result.get("__interrupt__")
        if not interrupts:
            break
        resume_map = {}
        for intr in interrupts:
            req = InterruptRequest(**intr.value)
            resp = render_interactive(req, console)
            resume_map[intr.id] = resp.model_dump()
        invoke_input = Command(resume=resume_map)
    last_message = result["messages"][-1]                                        # :129 — render tail
    console.print(Markdown(extract_text(last_message.content)))
```

Between `console.input` returning at `:88` and the same call on the *next*
iteration, the loop is parked inside `graph.ainvoke` (`:118`). The terminal echoes
keystrokes but the program never reads them until the turn returns — and any
multi-line paste typed during the turn arrives as a single jumbled line on the
next prompt. **There is no inflight buffer.** There is also no way at all to run a
*second* conversation in the background: a turn on thread A monopolizes the single
`graph` + `config` for its whole duration.

### The enabling observation (exactly like Subagents F09)

A background job is **nothing more than an ordinary `build_graph` invocation on a
different `thread_id`**. F09 already proved this: a subagent is "a second
`build_graph` invocation on a different profile, a different checkpoint thread, and
a restricted registry view — composed, not invented"
([`09-subagents.md`](09-subagents.md) §Context). The same three already-isolated
pieces make a *background job* trivial:

| Need | Already provided by | Note |
|------|---------------------|------|
| A complete, compacting, guardrailed loop | [`build_graph(llm, store, checkpointer, registry, profile)`](../../app/graph/graph.py) | Reused verbatim, no fork. |
| Per-conversation isolation | `thread_id` in `config["configurable"]` ([`main.py:35`](../../app/main.py)) | A background job just uses its own thread id. |
| Durable conversation state | `AsyncSqliteSaver` (dev) / `AsyncPostgresSaver` (prod) ([`checkpointer.py:8`](../../app/memory/checkpointer.py)) | A job's messages persist + resume by `thread_id`. |
| Durable cross-cutting records | `SqliteStore` (dev) / `PostgresStore` (prod), namespaced put/search ([`store.py:39-72`](../../app/memory/store.py)) | The **job registry** lives here, namespaced `("jobs", user_id)`. |
| Async dispatch with no new plumbing | every node + tool is already `async` (`ainvoke`) | A worker is just an `asyncio.Task` calling `graph.ainvoke`. |

So F13 invents **no new execution path**. It adds (a) a thin async input buffer
around the *existing* turn loop and (b) a worker pool that drives the *existing*
`graph.ainvoke` on its own threads, with a *store-mirrored* status registry built
on the *existing* `get_store()` namespacing precedent
(`("memory", user_id, agent_id)` → `("subagent_runs", parent_thread)` →
**`("jobs", user_id)`**).

### Two queue levels, distinguished (locked)

| | (a) Inflight buffer | (b) Cross-thread worker queue |
|---|---|---|
| **Scope** | One interactive session, one thread | Many threads, headless or background |
| **Lifetime** | **In-memory only** — intra-session; lost on exit (by design) | **Store-backed** — survives restart, carries to Prod |
| **Mechanism** | Per-thread `asyncio.Queue`, drained FIFO at turn boundary | Bounded `asyncio` worker pool + `("jobs", user_id)` registry |
| **Surface** | `app/main.py` interactive loop | `app/cli/chat_once.py` `--submit` / `--status` |
| **HITL rule** | A buffered message never jumps an open approval | Headless jobs auto-resolve interrupts fail-closed (existing F02 path) |

The asymmetry is deliberate and stated up front: **the inflight buffer is always
in-memory** (it is a within-session keystroke convenience — there is nothing to
recover after the process exits); **only the worker-queue registry is persisted**,
because a background job is a durable unit of work whose result must outlive the
submitting process.

---

## Goals / Non-Goals

### Goals

1. **Inflight buffering (level a).** While a turn runs on the active thread,
   capture every line the user submits into a per-thread `asyncio.Queue`; drain it
   **FIFO** at the next clean turn boundary so each message is processed in order,
   none dropped, none interleaved.
2. **HITL cooperation (level a).** A buffered message must **never** jump an open
   approval. While the F02 interrupt resume sub-loop ([`main.py:117-127`](../../app/main.py))
   is active, the prompt the human sees is the *interrupt* prompt — buffered chat
   lines wait until the interrupt is fully resolved *and* the originating turn has
   produced its reply.
3. **Cross-thread worker queue (level b).** A bounded `asyncio` worker pool sized
   by config consumes `QueuedJob`s, each an ordinary `build_graph` invocation on
   its own `thread_id`. Status transitions `queued`→`running`→`done`/`error` are
   recorded.
4. **Store-backed persistence (level b).** The registry **and** each job's final
   result are mirrored to the store under `("jobs", user_id)`, so a submitted job
   and its result **survive a process restart** and carry unchanged Dev→Prod.
5. **Submit / poll surface (level b).** `app/cli/chat_once.py` grows `--submit`
   (enqueue a job, print its `job_id`, exit) and `--status` (poll a job or list a
   user's jobs as JSON).
6. **Bounded growth.** Both queues are depth-capped; over-cap enqueue applies
   **backpressure** (inflight: block the producer / refuse; worker: reject with a
   clear "queue full" status).
7. **Zero graph change, zero regression.** No `AgentState` field, no node, no edge.
   With queuing unused, `main.py` and `chat_once.py` behave byte-for-byte as today.

### Non-Goals

- **No graph topology change.** A job is `build_graph(...).ainvoke(...)`; the
  graph is unaware it is running in a worker.
- **No new `AgentState` field.** Job state is a *driver-loop / store* concern, not
  a checkpoint concern (justified in *State changes*). The job's *conversation*
  state is already persisted by the checkpointer under its `thread_id`.
- **No persisted inflight buffer.** Level (a) is intra-session only; we say so.
- **No interactive multiplexing of background output into the live prompt.** A
  background job's reply is *polled* (`--status`), not streamed into the live
  interactive session. (A future F12 TUI may surface depth/status — soft dep.)
- **No distributed/multi-process worker pool.** The pool is `asyncio` tasks inside
  one process; the *store* gives durability/recovery, not horizontal scale.
- **No new third-party dependency.** stdlib `asyncio` + the existing store /
  checkpointer only.

---

## Key abstractions

```python
# app/queue/models.py

class JobStatus(str, Enum):
    QUEUED  = "queued"
    RUNNING = "running"
    DONE    = "done"
    ERROR   = "error"
    REJECTED = "rejected"   # enqueue refused (queue full / backpressure)


class QueuedJob(BaseModel):
    """A unit of background work = one build_graph invocation on one thread.

    JSON-serializable end-to-end so it round-trips through the store
    (Sqlite dev / Postgres prod) unchanged — the F09 SubagentRunRef precedent."""
    job_id: str                       # uuid4 hex
    user_id: str                      # store namespace key: ("jobs", user_id)
    agent_id: str                     # which profile to run (resolved at dequeue)
    thread_id: str                    # the conversation thread this job runs on
    message: str                      # the user turn to send
    status: JobStatus = JobStatus.QUEUED
    created_at: str                   # iso8601 utc
    started_at: str | None = None
    finished_at: str | None = None
    result: str | None = None         # the agent reply (extract_text of the tail)
    error: str | None = None
    interrupts: list[dict] = []       # auto-resolved interrupts (chat_once parity)

    def to_value(self) -> dict:       # store.put payload (mirrors MemoryRecord.to_value)
        return self.model_dump()

    @classmethod
    def from_item(cls, item) -> "QueuedJob":
        return cls(**item.value)


class QueueConfig(BaseModel):
    """app/agents/<id>/queue_policy.yaml — per-agent rails (per-file fallback,
    DEFAULT OFF for the worker, like ShellConfig/WebFetchConfig).

    Note: the inflight buffer is a session convenience and is ALWAYS available in
    interactive mode; `enabled` here gates only the cross-thread WORKER queue."""
    enabled: bool = False             # worker queue off unless an agent opts in
    workers: int = 2                  # asyncio worker-pool size (concurrency)
    max_depth: int = 32               # bound on QUEUED jobs (backpressure threshold)
    inflight_max_depth: int = 16      # bound on the per-thread inflight buffer
    job_recursion_limit: int = 50     # recursion_limit passed to a job's ainvoke
    requeue_running_on_start: bool = True   # recover orphaned RUNNING jobs after a crash
    result_ttl_days: int = 7          # reap DONE/ERROR job rows older than this
```

Three runtime objects compose these models:

```python
# app/queue/inflight.py
class InflightBuffer:
    """One asyncio.Queue per thread_id; in-memory only. The producer (input
    reader) puts; the driver loop drains FIFO at a turn boundary."""

# app/queue/worker.py
class JobRegistry:
    """Single-writer status registry, MIRRORED to the store ("jobs", user_id).
    All mutations go through one async-locked path → no registry race."""

class WorkerPool:
    """Bounded asyncio worker pool. N workers pull QueuedJobs off an
    asyncio.Queue and drive build_graph(...).ainvoke on the job's thread."""
```

**Why no graph cache (unlike F09).** F09 compiles a child graph *per spawn* and
caches by `(agent_id, fingerprint)` to amortize compile cost on a hot path. F13's
worker compiles **once per job** off the hot path (background), and a job is
typically long-lived relative to compile time; we may still keep a small
process-lifetime `{agent_id: CompiledGraph}` cache in the pool for the common
"many jobs, same agent" case, but it is an optimization, not a correctness
requirement. Stated as an open question below.

---

## Architecture

### Level (a) — inflight buffer around the turn loop

The single blocking `console.input` at [`main.py:88`](../../app/main.py) is split
into a **producer** (an async reader task that never stops) and a **consumer** (the
existing turn loop, which now pulls from the buffer instead of reading the console
directly). The producer runs `console.input` in a thread executor so it never
blocks the event loop, and pushes each line onto the per-thread `asyncio.Queue`.

```
                ┌──────────────── interactive session (one thread) ────────────────┐
                │                                                                    │
  user types ──►│  producer task:  loop { line = await to_thread(console.input) ;   │
  (any time)    │                          await buffer.put(thread_id, line) }       │  ← never blocks; runs
                │                            │                                        │     during a turn too
                │                            ▼                                        │
                │                     InflightBuffer (asyncio.Queue per thread)       │
                │                       [m1] [m2] [m3]  ← FIFO, depth-capped          │
                │                            │                                        │
                │   consumer (turn loop):    ▼  drain ONE at a turn boundary          │
                │     while True:                                                     │
                │        msg = await buffer.get(thread_id)        ← blocks if empty   │
                │        ┌─ build human turn (parse_attachments, build_human_message) │
                │        ├─ invoke_input = {"messages":[human]}                       │
                │        ├─ while True:   # EXISTING F02 interrupt resume sub-loop    │
                │        │     result = await graph.ainvoke(invoke_input, config)     │  ← turn runs;
                │        │     if not result["__interrupt__"]: break                  │     producer keeps
                │        │     ... render_interactive ...  resume = Command(...)      │     buffering m2,m3
                │        └─ render tail                                               │
                │        # ONLY NOW loop back → buffer.get() drains the next message  │  ← FIFO; never jumps
                │                                                                     │     an open approval
                └─────────────────────────────────────────────────────────────────┘
```

The crucial ordering invariant: the consumer only calls `buffer.get()` again
**after** the entire turn — including the F02 interrupt sub-loop — has completed.
A message typed while an approval is open is in the buffer but is *not* dequeued
until the approval is resolved and the originating turn renders its reply. The
interrupt prompt and the buffered chat line can never be confused because they are
read by two different consumers (the interrupt prompt is read inline by
`render_interactive`; chat lines are read by the producer and parked in the
buffer). **A queued message never jumps an open approval.**

### Level (b) — worker pool with store persistence

```
  submit (chat_once --submit / future Telegram / MCP)
        │
        ▼
   JobRegistry.create(job)  ──put──►  STORE  ("jobs", user_id) / job_id  →  {status: queued, ...}
        │  (single-writer, async-locked; mirror is the source of truth on restart)
        ▼
   asyncio.Queue(maxsize = max_depth)   ── over cap? ──► REJECTED (backpressure)
        │
        ├─────────────┬─────────────┐         WorkerPool: `workers` asyncio tasks
        ▼             ▼             ▼
     worker-1      worker-2      worker-3
        │             │             │
        │  job = await queue.get()  │
        │  registry.mark(job, RUNNING)  ──put──► STORE  (status: running, started_at)
        │  graph = build_graph(get_agent_llm(profile), store, checkpointer,
        │                      registry, profile)            ← SAME entry point, job's own thread
        │  result = await graph.ainvoke({"messages":[human]},
        │             {"configurable":{thread_id: job.thread_id, user_id, agent_id},
        │              "recursion_limit": cfg.job_recursion_limit})   ← interrupts auto-resolved
        │  registry.mark(job, DONE, result=extract_text(tail))  ──put──► STORE  (status: done, result)
        ▼
   poll (chat_once --status <job_id>)  ──get──►  STORE  ("jobs", user_id) / job_id  →  JSON
```

The worker pool drives the **unchanged** `build_graph` exactly as `chat_once.run`
does today; the only differences are (1) the thread id comes from the job, (2)
status is mirrored to the store on each transition, and (3) interrupts are
auto-resolved fail-closed via the existing `render_non_interactive` path
([`chat_once.py:98-125`](../../app/cli/chat_once.py)) — no human is attached to a
background job. Thread proliferation is bounded the same way F09 bounds child
threads: **namespaced, deterministic ids** (`job::{user_id}::{job_id}`) plus a
**reap** pass (`result_ttl_days`).

### Restart recovery

On worker-pool start, `JobRegistry.recover()` searches `("jobs", user_id)` for
rows in `QUEUED` or `RUNNING`. `QUEUED` rows are simply re-pushed onto the
in-memory `asyncio.Queue`. `RUNNING` rows are **orphans** (the process that owned
them died mid-flight): with `requeue_running_on_start: true` they are reset to
`QUEUED` and re-enqueued (the checkpointer means the job's conversation thread is
intact, so re-running is idempotent at the turn level — the same human message is
re-sent on the same thread); with it `false` they are marked `ERROR` with reason
`"orphaned: process restarted mid-run"`. This is the F13 analogue of F09's
"checkpointer thread proliferation → namespace + reap" concern.

---

## State changes

**No `AgentState` field is added. This is deliberate and correct.** The
coordination note in [`README.md`](README.md) flags `app/graph/state.py` as the
shared contention point for F05/F06/F08/F09 — F13 stays **out of it**.

Justification:

1. **Job state is a driver/store concern, not a checkpoint concern.** `AgentState`
   is the per-turn graph state checkpointed *under a thread*. A `QueuedJob`'s
   lifecycle (`queued`→`running`→`done`) is *about which threads to run and their
   outcomes* — orthogonal to any single thread's message history. Putting it in
   `AgentState` would scope it to one thread and bloat every checkpoint with a
   queue snapshot.
2. **The job's *conversation* state is already persisted** — by the checkpointer,
   under the job's own `thread_id`, exactly like an interactive thread. We persist
   only the *job registry* (status + result), and the right home for that is the
   **store**, mirroring F09's "transcripts live in the store
   (`('subagent_runs', parent_thread)`), so checkpoints stay small"
   ([`09-subagents.md`](09-subagents.md) §Architecture).
3. **The inflight buffer is in-memory by design** (intra-session) — it is never
   serialized anywhere, so it touches neither state nor store.

The store namespace `("jobs", user_id)` slots directly beside the existing
precedents — `("memory", user_id, agent_id)` ([`store.py:81`](../../app/memory/store.py))
and `("subagent_runs", parent_thread)` ([`09-subagents.md`](09-subagents.md)) —
using the same `BaseStore.put` / `BaseStore.search` API that already carries
unchanged Dev→Prod.

---

## New / changed files

```
app/queue/
  __init__.py
  models.py        # NEW — JobStatus, QueuedJob, QueueConfig (pydantic; ShellConfig pattern)
  inflight.py      # NEW — InflightBuffer (per-thread asyncio.Queue; in-memory only)
  worker.py        # NEW — JobRegistry (store-mirrored, single-writer) + WorkerPool (bounded)

app/agents/<id>/queue_policy.yaml   # NEW per-agent — worker enabled flag + sizes (default: enabled:false)

# Changed
app/core/config.py            # + load_queue_config() loader (mirrors load_shell_config)
app/core/agent_profiles.py    # + AgentProfile.load_queue_config() (per-file root fallback)
app/main.py                   # producer/consumer split: inflight buffer around the turn loop
app/cli/chat_once.py          # + --submit / --status contract (enqueue + poll the worker queue)
tests/test_queue.py           # NEW — buffer FIFO, HITL ordering, registry round-trip, backpressure, recovery
CLAUDE.md                     # document the queue layer (separate edit, not in this plan)
```

### `app/queue/models.py`

Mirrors the `ShellConfig` pydantic pattern ([`app/tools/shell_models.py`](../../app/tools/shell_models.py)):
a config dataclass with sane, **fail-safe-off** defaults plus the JSON-serializable
record type. (`QueuedJob` / `JobStatus` / `QueueConfig` as sketched in *Key
abstractions* above.) `QueuedJob.to_value()` / `from_item()` mirror
`MemoryRecord.to_value()` / `from_item()` ([`store.py:96-123`](../../app/memory/store.py))
so the store round-trip is one line each way.

### `app/queue/inflight.py`

```python
from __future__ import annotations

import asyncio


class InflightBuffer:
    """Per-thread FIFO input buffer. IN-MEMORY ONLY — intra-session; nothing here
    is persisted (the worker queue is the durable surface, not this).

    One asyncio.Queue per thread_id, created lazily. The producer (input reader)
    puts; the consumer (turn loop) gets at a turn boundary. Depth-capped: a full
    buffer applies backpressure to the producer (await put blocks) so a user who
    floods the prompt during a long turn can't grow it without bound."""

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
        """Append a message. Blocks (backpressure) if the buffer is at max_depth —
        the producer waits rather than dropping or unbounded-growing."""
        await self._q(thread_id).put(message)

    async def get(self, thread_id: str) -> str:
        """Pop the oldest message (FIFO). Blocks until one is available — the turn
        loop awaits here between turns instead of calling console.input directly."""
        return await self._q(thread_id).get()

    def depth(self, thread_id: str) -> int:
        q = self._queues.get(thread_id)
        return q.qsize() if q else 0
```

The buffer is intentionally tiny: it is just a depth-capped `asyncio.Queue`
keyed by thread. The FIFO + backpressure guarantees come free from
`asyncio.Queue(maxsize=...)`.

### `app/queue/worker.py`

```python
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from loguru import logger

from app.queue.models import JobStatus, QueueConfig, QueuedJob


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobRegistry:
    """Single-writer status registry mirrored to the store ("jobs", user_id).

    Every mutation goes through one asyncio.Lock-guarded path, so concurrent
    workers can never interleave a put → no registry race. The store mirror is the
    SOURCE OF TRUTH on restart; the in-memory dict is a hot cache for fast polls."""

    def __init__(self, store):
        self._store = store
        self._lock = asyncio.Lock()
        self._cache: dict[str, QueuedJob] = {}

    @staticmethod
    def _ns(user_id: str) -> tuple[str, str]:
        return ("jobs", user_id)            # precedent: ("memory", uid, aid) / ("subagent_runs", thread)

    async def create(self, job: QueuedJob) -> None:
        async with self._lock:
            self._cache[job.job_id] = job
            self._store.put(self._ns(job.user_id), job.job_id, job.to_value())

    async def mark(self, job: QueuedJob, status: JobStatus, **fields) -> QueuedJob:
        async with self._lock:
            job.status = status
            if status is JobStatus.RUNNING:
                job.started_at = _now()
            if status in (JobStatus.DONE, JobStatus.ERROR):
                job.finished_at = _now()
            for k, v in fields.items():
                setattr(job, k, v)
            self._cache[job.job_id] = job
            self._store.put(self._ns(job.user_id), job.job_id, job.to_value())
            return job

    def get(self, user_id: str, job_id: str) -> QueuedJob | None:
        if job_id in self._cache:
            return self._cache[job_id]
        item = self._store.get(self._ns(user_id), job_id)
        return QueuedJob.from_item(item) if item else None

    def list(self, user_id: str) -> list[QueuedJob]:
        return [QueuedJob.from_item(i) for i in self._store.search(self._ns(user_id))]

    async def recover(self, cfg: QueueConfig, user_id: str) -> list[QueuedJob]:
        """After a (re)start: QUEUED → re-enqueue; RUNNING orphans → requeue or ERROR."""
        to_requeue: list[QueuedJob] = []
        for job in self.list(user_id):
            if job.status is JobStatus.QUEUED:
                to_requeue.append(job)
            elif job.status is JobStatus.RUNNING:
                if cfg.requeue_running_on_start:
                    to_requeue.append(await self.mark(job, JobStatus.QUEUED))
                else:
                    await self.mark(job, JobStatus.ERROR,
                                    error="orphaned: process restarted mid-run")
        return to_requeue


class WorkerPool:
    """Bounded asyncio worker pool. `workers` tasks pull QueuedJobs off an
    asyncio.Queue(maxsize=max_depth) and drive build_graph(...).ainvoke on each
    job's own thread. No graph topology change — a worker is just a loop around the
    SAME ainvoke chat_once already calls."""

    def __init__(self, cfg: QueueConfig, registry: JobRegistry, *, store, checkpointer):
        self._cfg = cfg
        self._reg = registry
        self._store = store
        self._cp = checkpointer
        self._queue: asyncio.Queue[QueuedJob] = asyncio.Queue(maxsize=cfg.max_depth)
        self._workers: list[asyncio.Task] = []

    async def submit(self, *, user_id, agent_id, message, thread_id=None) -> QueuedJob:
        job = QueuedJob(
            job_id=uuid.uuid4().hex, user_id=user_id, agent_id=agent_id,
            thread_id=thread_id or f"job::{user_id}::{uuid.uuid4().hex[:8]}",
            message=message, created_at=_now(),
        )
        await self._reg.create(job)         # persisted BEFORE enqueue → survives a crash here
        try:
            self._queue.put_nowait(job)     # backpressure: full queue → REJECTED
        except asyncio.QueueFull:
            return await self._reg.mark(job, JobStatus.REJECTED,
                                        error="queue full (max_depth reached)")
        return job

    async def _run_one(self, job: QueuedJob) -> None:
        from app.core.agent_profiles import get_agent_profile
        from app.core.config import get_agent_llm
        from app.graph.graph import build_graph
        from app.graph.interrupts import MAX_INTERRUPT_ROUNDS, InterruptRequest, render_non_interactive
        from app.graph.state import extract_text
        from app.io.attachments import build_human_message, parse_attachments
        from app.tools.bootstrap import build_local_registry, ingest_mcp_tools
        from app.tools.mcp_client import build_mcp_tools
        from langchain_core.runnables import RunnableConfig
        from langgraph.types import Command

        await self._reg.mark(job, JobStatus.RUNNING)
        try:
            profile = get_agent_profile(job.agent_id)
            llm = get_agent_llm(profile)
            registry = build_local_registry(self._store, profile=profile)
            ingest_mcp_tools(registry, await build_mcp_tools(profile.load_mcp_config()))
            graph = build_graph(llm, self._store, self._cp, registry=registry, profile=profile)

            clean, paths = parse_attachments(job.message)
            human = build_human_message(clean, paths, profile.model, profile.load_attachment_config())
            cfg: RunnableConfig = {"configurable": {
                "thread_id": job.thread_id, "user_id": job.user_id, "agent_id": job.agent_id,
            }, "recursion_limit": self._cfg.job_recursion_limit}

            # Headless interrupt resume — fail-closed, exactly like chat_once.run.
            invoke_input: "dict | Command" = {"messages": [human]}
            log: list[dict] = []
            result: dict = {}
            for _ in range(MAX_INTERRUPT_ROUNDS):
                result = await graph.ainvoke(invoke_input, cfg)
                interrupts = result.get("__interrupt__")
                if not interrupts:
                    break
                resume = {}
                for intr in interrupts:
                    req = InterruptRequest(**intr.value)
                    resp = render_non_interactive(req)
                    log.append({"kind": req.kind.value, "action": resp.action})
                    resume[intr.id] = resp.model_dump()
                invoke_input = Command(resume=resume)

            await self._reg.mark(job, JobStatus.DONE,
                                 result=extract_text(result["messages"][-1].content),
                                 interrupts=log)
        except Exception as exc:                       # noqa: BLE001 — never crash a worker
            logger.exception("job {} failed", job.job_id)
            await self._reg.mark(job, JobStatus.ERROR, error=str(exc))

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._run_one(job)
            finally:
                self._queue.task_done()

    async def start(self, user_id: str) -> None:
        for job in await self._reg.recover(self._cfg, user_id):   # restart recovery
            try:
                self._queue.put_nowait(job)
            except asyncio.QueueFull:
                await self._reg.mark(job, JobStatus.REJECTED, error="queue full on recovery")
        self._workers = [asyncio.create_task(self._worker()) for _ in range(self._cfg.workers)]

    async def drain(self) -> None:
        await self._queue.join()
        for w in self._workers:
            w.cancel()
```

`_run_one` is a near-verbatim copy of `chat_once.run`'s body
([`chat_once.py:71-126`](../../app/cli/chat_once.py)) — same registry build, same
`build_graph`, same fail-closed interrupt loop — re-parameterized by the job's
thread/agent. That is the whole point: **a background job is the existing headless
turn, run on a worker.** (The shared body should be factored into one helper to
avoid drift — see *Risks*.)

### `app/agents/<id>/queue_policy.yaml`

```yaml
# Per-agent queue policy. Per-file fallback to project root, then defaults —
# identical convention to shell_policy.yaml / webfetch_policy.yaml.

# Gates ONLY the cross-thread WORKER queue. The interactive inflight buffer is a
# session convenience and is always available regardless of this flag.
enabled: false            # worker queue off unless an agent opts in (fail-safe)

workers: 2                # asyncio worker-pool size (background concurrency)
max_depth: 32             # bound on QUEUED jobs; over cap → REJECTED (backpressure)
inflight_max_depth: 16    # bound on the per-thread interactive inflight buffer
job_recursion_limit: 50   # recursion_limit for a job's ainvoke (stuck job can't loop forever)
requeue_running_on_start: true   # recover orphaned RUNNING jobs after a crash
result_ttl_days: 7        # reap DONE/ERROR rows older than this
```

A missing `queue_policy.yaml` resolves to `QueueConfig()` — `enabled: false`,
`inflight_max_depth: 16`. So the **inflight buffer is always on** in interactive
mode (it reads `inflight_max_depth` even when the worker is disabled), while the
**worker queue stays off** until an agent opts in — the same fail-safe-off posture
as `ShellConfig` / `WebFetchConfig`.

### `app/core/config.py` — loader (mirror existing pattern)

One function beside `load_shell_config` ([`config.py:172`](../../app/core/config.py)):

```python
def load_queue_config(path: str | Path | None = None):
    """Load queue_policy.yaml → QueueConfig. Missing file → QueueConfig()
    (worker disabled; inflight buffer default-sized). Mirrors load_shell_config."""
    from app.queue.models import QueueConfig

    path = Path(path) if path is not None else Path("queue_policy.yaml")
    if not path.exists():
        return QueueConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return QueueConfig(**data)
```

### `app/core/agent_profiles.py` — `AgentProfile.load_queue_config()`

One-line addition beside `load_shell_config`
([`agent_profiles.py:180-183`](../../app/core/agent_profiles.py)):

```python
def load_queue_config(self) -> "QueueConfig":
    from app.core.config import load_queue_config
    return load_queue_config(self._resolve("queue_policy.yaml"))
```

(and a `from app.queue.models import QueueConfig` under the `TYPE_CHECKING`
block at [`agent_profiles.py:39-50`](../../app/core/agent_profiles.py)).

### `app/main.py` — producer/consumer split (inflight buffer)

The change is contained: replace the single blocking `console.input` at
[`:88`](../../app/main.py) with a producer task + a `buffer.get()` in the consumer.
The existing turn body (parse → build human → interrupt sub-loop → render) is
**unchanged** — it just reads its message from the buffer instead of the console.

```python
from app.queue.inflight import InflightBuffer

# ... after the profile/graph are built, before the `while True:` loop ...
qcfg = profile.load_queue_config()
buffer = InflightBuffer(max_depth=qcfg.inflight_max_depth)
stop = asyncio.Event()

async def _producer():
    """Read lines off the console WITHOUT blocking the event loop, and park each
    in the per-thread buffer. Runs concurrently with turns, so input typed during
    a turn is captured (the inflight-buffering requirement)."""
    while not stop.is_set():
        try:
            line = (await asyncio.to_thread(console.input, "[bold green]You:[/bold green] ")).strip()
        except (EOFError, KeyboardInterrupt):
            stop.set(); break
        if line.lower() in ("exit", "quit"):
            stop.set(); break
        if line:
            await buffer.put(thread_id, line)          # FIFO; backpressure if full

producer = asyncio.create_task(_producer())
try:
    while not stop.is_set():
        # Drain ONE buffered message — blocks here between turns. The consumer only
        # reaches this point AFTER the previous turn (incl. its F02 interrupt
        # sub-loop) fully completed, so a queued message never jumps an approval.
        get_msg = asyncio.create_task(buffer.get(thread_id))
        done, _ = await asyncio.wait({get_msg, asyncio.create_task(stop.wait())},
                                     return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set() and not get_msg.done():
            get_msg.cancel(); break
        user_input = get_msg.result()

        # ── UNCHANGED from here: existing turn body (main.py:97-132) ──
        clean_text, inline_paths = parse_attachments(user_input)
        ...
        invoke_input = {"messages": [human]}
        while True:                                     # F02 interrupt resume sub-loop, verbatim
            result = await graph.ainvoke(invoke_input, config=config)
            ...
        console.print(Markdown(extract_text(result["messages"][-1].content)))
finally:
    stop.set()
    producer.cancel()
```

> The interactive driver does **not** start a `WorkerPool` by default — the
> interactive session is itself the foreground "worker." The `WorkerPool` is for
> the headless `--submit`/`--status` surface (and a future always-on daemon). An
> interactive `/queue` command (F14/F12) could later attach a pool to the same
> session, but that is out of F13's locked scope.

### `app/cli/chat_once.py` — `--submit` / `--status` contract

Two new mutually-exclusive modes alongside the existing single-shot `--message`:

```python
parser.add_argument("--submit", action="store_true",
                    help="Enqueue the --message as a background job; print {job_id} and exit.")
parser.add_argument("--status", default=None,
                    help="Poll a job by id (JSON), or 'all' to list this user's jobs.")
```

```python
async def submit(user_id, message, agent, thread_id) -> dict:
    profile = select_profile(agent, interactive=False)
    qcfg = profile.load_queue_config()
    if not qcfg.enabled:
        return {"error": "worker queue disabled (queue_policy.yaml enabled:false)"}
    async with get_checkpointer() as cp:
        with get_store() as store:
            reg = JobRegistry(store)
            pool = WorkerPool(qcfg, reg, store=store, checkpointer=cp)
            await pool.start(user_id)                       # recovers + spins up workers
            job = await pool.submit(user_id=user_id, agent_id=profile.agent_id,
                                    message=message, thread_id=thread_id)
            await pool.drain()                              # run to completion (single-shot CLI)
            job = reg.get(user_id, job.job_id)              # re-read terminal status from store
    return job.model_dump()

async def status(user_id, job_id) -> dict:
    with get_store() as store:                              # store-only; no graph needed
        reg = JobRegistry(store)
        if job_id == "all":
            return {"jobs": [j.model_dump() for j in reg.list(user_id)]}
        job = reg.get(user_id, job_id)
        return job.model_dump() if job else {"error": f"no such job '{job_id}'"}
```

The contract:

- `python -m app.cli.chat_once --user U --agent A --message "M" --submit` →
  enqueues, runs to completion in this invocation, prints the final job JSON
  (`{job_id, status, result, ...}`). For a *fire-and-forget* daemon variant the
  `drain()` is dropped and a separate long-running pool process consumes the queue
  — but the store-mirrored registry means `--status` works either way.
- `python -m app.cli.chat_once --user U --status <job_id>` → prints the job JSON
  by reading **only the store** (works in a *different* process / after a restart,
  proving persistence).
- `--status all` → lists all of the user's jobs.

Because the registry is store-mirrored, **`--submit` in one process and `--status`
in another (or after a restart) both see the same job** — the persistence
acceptance criterion.

---

## Integration points (exact `file:line` refs)

| What | Where | Change |
|------|-------|--------|
| Blocking input read (inflight buffer point) | [`app/main.py:88`](../../app/main.py) `console.input(...)` | Split into a producer task (`asyncio.to_thread(console.input)`) + `buffer.get(thread_id)` in the consumer. |
| Turn body (unchanged) | [`app/main.py:97-132`](../../app/main.py) | **None.** Reads its message from the buffer; parse/build/interrupt-loop/render are verbatim. |
| F02 interrupt resume sub-loop (ordering invariant) | [`app/main.py:117-127`](../../app/main.py) | **None.** Consumer only calls `buffer.get()` again *after* this sub-loop returns → buffered msg never jumps an approval. |
| Thread id source | [`app/main.py:29,35`](../../app/main.py) / [`chat_once.py:54,60`](../../app/cli/chat_once.py) | Reused as the inflight buffer key (interactive) and the job thread (worker, namespaced `job::…`). |
| Headless turn body to reuse in worker | [`app/cli/chat_once.py:71-126`](../../app/cli/chat_once.py) | Factor into a shared helper; `WorkerPool._run_one` calls it (avoid drift). |
| Fail-closed interrupt resolution (worker) | [`app/cli/chat_once.py:98-125`](../../app/cli/chat_once.py) `render_non_interactive` + `MAX_INTERRUPT_ROUNDS` | Reused verbatim — background jobs have no human, so auto-resolve fail-closed. |
| Single graph entry point | [`app/graph/graph.py`](../../app/graph/graph.py) `build_graph(llm, store, checkpointer, registry, profile)` | **None.** A job calls it as-is on its own thread (the F09 reuse pattern). |
| Store (job registry home) | [`app/memory/store.py:39-72`](../../app/memory/store.py) `get_store()`; namespace precedent [`:81`](../../app/memory/store.py) `("memory", user_id, agent_id)` | **None to store.py.** New namespace `("jobs", user_id)` via the same `put`/`get`/`search` API. |
| Checkpointer (job thread persistence) | [`app/memory/checkpointer.py:8`](../../app/memory/checkpointer.py) `get_checkpointer()` | **None.** A job thread persists/resumes exactly like an interactive thread; only `thread_id` differs. |
| Registry build per job | [`app/tools/bootstrap.py:27`](../../app/tools/bootstrap.py) `build_local_registry(store, profile)` | Reused per job (same call `chat_once` makes). |
| Config loader | [`app/core/config.py:172`](../../app/core/config.py) `load_shell_config` neighborhood | Add `load_queue_config()` beside it. |
| Profile loader | [`app/core/agent_profiles.py:180-183`](../../app/core/agent_profiles.py) `load_shell_config` | Add `load_queue_config()` (per-file fallback); `QueueConfig` in `TYPE_CHECKING` ([`:39-50`](../../app/core/agent_profiles.py)). |
| `AgentState` | [`app/graph/state.py:76-115`](../../app/graph/state.py) | **None** — no field added (see *State changes*). |

---

## Config example

See `app/agents/<id>/queue_policy.yaml` above. The shipped opt-in is a single
agent (e.g. `researcher`) flipping `enabled: true` with `workers: 2`,
`max_depth: 32`. Every other agent keeps the default `QueueConfig()` (worker off,
inflight buffer on with depth 16) with no file at all — the same degrade-to-default
the other policy files use.

---

## Dependencies

| Dep | Type | Why |
|-----|------|-----|
| **F05 — HITL plumbing** | **Soft. SHIPPED.** | Ordering must cooperate with an open approval. The interrupt resume sub-loops already exist ([`main.py:117-127`](../../app/main.py) interactive; [`chat_once.py:98-125`](../../app/cli/chat_once.py) headless); F13 reuses both unchanged. Absent it, the buffer still works — there are simply no interrupts to order against. |
| **F12 — CLI Revamp** | **Soft. Not required.** | A future TUI surfaces queue depth (`buffer.depth(thread_id)`) and job status (`JobRegistry.list`). F13 exposes those today via CLI; the TUI is a presentation layer added later. |
| Python stdlib `asyncio` (`Queue`, `Task`, `Event`, `Lock`, `to_thread`, `gather`) | Library | The entire mechanism — buffer, pool, single-writer lock, non-blocking input. |
| **Store** (`SqliteStore` dev / `PostgresStore` prod) | Reuse. SHIPPED. | The store-mirrored registry. Same `BaseStore` API + namespacing convention as memory / subagent transcripts. Carries Dev→Prod unchanged. |
| **Checkpointer** (`AsyncSqliteSaver` / `AsyncPostgresSaver`) | Reuse. SHIPPED. | A background job's conversation thread persists/resumes like any thread. |
| `build_graph` / `build_local_registry` / `get_agent_llm` / `select_profile` | Reuse. SHIPPED. | A job is an ordinary invocation; no new builder. |

**No new entry in `pyproject.toml`.** Everything composes from stdlib `asyncio`
plus the existing graph / store / checkpointer — consistent with F09's
"Dependencies to add: None."

---

## Risks & mitigations

| Risk | Mitigation |
|------|-----------|
| **Ordering wrong under interrupts** — a buffered chat line jumps an open approval | The consumer calls `buffer.get()` **only at a turn boundary**, after the F02 interrupt sub-loop ([`main.py:117-127`](../../app/main.py)) returns. Interrupt prompts are read inline by `render_interactive`; chat lines by the *producer* into the buffer — two disjoint consumers, so they cannot be confused. Test: open an approval, type a line, approve → the typed line is processed *after* the approved turn's reply. |
| **Ordering wrong across compaction round-trips** | Inflight ordering is a *driver-loop* property (FIFO `asyncio.Queue`) independent of what compaction does inside a turn. Compaction runs *within* `graph.ainvoke`; the buffer is untouched until the call returns. A worker job is one self-contained `ainvoke` — compaction inside it is irrelevant to job ordering. |
| **Unbounded growth (DoS via flooding the prompt or submitting jobs)** | Both queues are `asyncio.Queue(maxsize=...)`. Inflight: `inflight_max_depth` → `put` blocks (backpressure on the producer). Worker: `max_depth` → `put_nowait` raises `QueueFull` → job marked `REJECTED` with a clear reason. Neither can grow without bound. |
| **Checkpointer thread proliferation (background jobs)** | Job threads are **namespaced + deterministic** `job::{user_id}::{job_id}` (the F09 `parent::sub::…` precedent) — greppable, clearly subordinate. A **reap** pass deletes `DONE`/`ERROR` registry rows older than `result_ttl_days`; the corresponding checkpoint threads can be GC'd by the same pass. |
| **Registry race (concurrent workers mutating status)** | The `JobRegistry` is **single-writer**: every `create`/`mark` goes through one `asyncio.Lock`-guarded path that updates the cache and the store atomically (from the event loop's view). No two workers can interleave a put. |
| **Restart loses in-flight `running` jobs** | The registry is **persisted to the store before enqueue** and on every transition. On start, `recover()` re-enqueues `QUEUED` rows and, per `requeue_running_on_start`, requeues or `ERROR`s orphaned `RUNNING` rows. The checkpointer means the job's conversation thread is intact, so re-running re-sends the same human message on the same thread (idempotent at the turn level). |
| **A worker crashes the whole pool** | `_run_one` wraps everything in `try/except` → the job is marked `ERROR`, the worker loop continues. A worker task never dies on a job failure. |
| **Code drift between `chat_once.run` and `WorkerPool._run_one`** | Factor the shared "build registry → build graph → fail-closed interrupt loop → extract reply" into one helper; both the CLI and the worker call it. Tested once. |
| **Producer leaks the input thread on exit** | A `stop` `asyncio.Event` plus producer `cancel()` in a `finally`; the `to_thread(console.input)` resolves on EOF/`exit`. Documented as a known wart (a blocked `console.input` thread is daemonic and dies with the process). |
| **Prod vs Dev parity** | `store`/`checkpointer` are injected (the `get_store()` / `get_checkpointer()` context managers), so the same worker code runs on Sqlite/FAISS (Dev) and Postgres/PGVector (Prod). The `("jobs", user_id)` namespace and `job::…` thread ids are backend-agnostic strings. |

---

## Acceptance criteria

1. **Inflight FIFO.** While a turn is running, three lines typed at the prompt are
   captured and, after the turn completes, processed **in the order typed** — none
   dropped, none merged, none interleaved.
2. **HITL ordering.** With an approval interrupt open, a line typed during the
   approval is processed **only after** the interrupt is resolved and the
   originating turn renders its reply — it never jumps the approval.
3. **Background job round-trip.** `chat_once --submit` enqueues a job, runs it to
   completion, and prints `{job_id, status: "done", result: "<agent reply>"}`.
4. **Persistence / restart survival.** A job submitted in one process is pollable
   via `--status <job_id>` in a **separate** process (and after the store file is
   reopened) — the result is read from `("jobs", user_id)` with no live worker.
5. **Restart recovery.** With `requeue_running_on_start: true`, a `RUNNING` row
   left by a killed process is re-enqueued and completes; with it `false`, it is
   marked `ERROR` "orphaned". A `QUEUED` row is always re-enqueued.
6. **Depth cap + backpressure.** Inflight: the (N+1)th message at
   `inflight_max_depth` blocks the producer until the consumer drains one. Worker:
   the (N+1)th `submit` at `max_depth` returns `status: "rejected"` with a clear
   reason — no unbounded growth.
7. **Concurrency bound.** With `workers: 2`, at most two jobs are `running`
   simultaneously; a third waits `queued`.
8. **No registry race.** Two workers finishing near-simultaneously each persist a
   correct terminal status; no lost update (single-writer lock).
9. **Prod parity.** Criteria 3–6 pass unchanged with `DATABASE_URL` set (Postgres
   store + checkpointer).
10. **No regression / zero overhead.** With the worker queue disabled (default),
    `chat_once --message` behaves byte-for-byte as today; interactive `main.py`
    with the inflight buffer behaves identically for single-message-per-turn use.
    `mypy .` clean.

---

## Testing

Deterministic, offline — a **fake store** (in-memory dict-backed `BaseStore`) and
a **fake graph** (a stub whose `ainvoke` returns a canned `{"messages": [...]}`
after an optional `asyncio.sleep`), matching the existing `tests/` style.

- **Inflight buffer unit** — `put`/`get` FIFO order; `depth()` accounting; `put`
  blocks at `max_depth` and unblocks after a `get` (backpressure).
- **Inflight ordering (core)** — drive the producer/consumer with a slow fake
  graph; enqueue m1, m2, m3 *during* m1's turn; assert m1→m2→m3 processed in
  order; assert the consumer didn't call `buffer.get()` until m1's turn returned.
- **HITL ordering** — fake graph returns an `__interrupt__` on the first turn;
  while it's open, push a chat line; resolve the interrupt; assert the chat line is
  consumed only after the interrupt turn's reply.
- **JobRegistry round-trip** — `create`→`mark(RUNNING)`→`mark(DONE, result=…)`
  each `put`s to the fake store; `get`/`list` read it back; cache and store agree.
- **Single-writer** — fire many concurrent `mark` calls under `asyncio.gather`;
  assert the final stored status is correct and no put was lost.
- **WorkerPool** — submit N jobs to a pool with `workers: 2`, fake graph with a
  sleep; assert ≤2 concurrent `running` (instrument a counter); all reach `done`
  in submission order of completion; `drain()` joins.
- **Backpressure (worker)** — fill the queue to `max_depth`, submit one more →
  `status: rejected`.
- **Restart recovery** — pre-seed the fake store with a `QUEUED` and a `RUNNING`
  row; `pool.start()` re-enqueues both (`requeue_running_on_start: true`); with it
  `false`, the `RUNNING` row becomes `ERROR`.
- **Failure isolation** — fake graph raises on one job; that job → `ERROR`, the
  worker survives and processes the next.
- **CLI contract** — `submit()` returns a terminal job dict; `status(job_id)` and
  `status("all")` read store-only (no graph), incl. a "no such job" path.
- **Config** — missing `queue_policy.yaml` → `QueueConfig()` (worker off, inflight
  on); `enabled:false` → `submit` refuses.
- **Prod fixture** — run the registry round-trip + recovery tests against a
  Postgres store fixture to prove Dev/Prod parity.
- **Verification gate** — `mypy .` clean; full suite green; one manual smoke:
  `python -m app.main` and paste three lines during a long turn (confirm FIFO);
  `chat_once --submit` then `--status` in a second terminal (confirm persistence).

---

## Phased task checklist

**Phase 0 — Models + loaders (offline, no event loop needed).**
- [ ] `app/queue/models.py`: `JobStatus`, `QueuedJob` (`to_value`/`from_item`),
      `QueueConfig` (mirror `ShellConfig`).
- [ ] `app/core/config.py`: `load_queue_config()` (mirror `load_shell_config`).
- [ ] `app/core/agent_profiles.py`: `AgentProfile.load_queue_config()` +
      `TYPE_CHECKING` import.
- [ ] `app/agents/<id>/queue_policy.yaml`: `enabled:false` default for every agent.
- [ ] Tests: config load/defaults, `QueuedJob` round-trip serialization.

**Phase 1 — Inflight buffer (level a; closes the keystroke-loss gap first).**
- [ ] `app/queue/inflight.py`: `InflightBuffer` (per-thread `asyncio.Queue`,
      depth cap, backpressure).
- [ ] `app/main.py`: producer (`asyncio.to_thread(console.input)` → `buffer.put`)
      + consumer (`buffer.get` at the turn boundary); existing turn body verbatim;
      `stop` event + producer cancel in `finally`.
- [ ] Tests: buffer FIFO/backpressure; ordering with a slow fake graph; **HITL
      ordering across an interrupt**.

**Phase 2 — Worker pool + store-mirrored registry (level b core).**
- [ ] `app/queue/worker.py`: `JobRegistry` (single-writer, `("jobs", user_id)`
      mirror) + `WorkerPool` (bounded queue, N workers, `_run_one`).
- [ ] Factor the shared headless-turn body out of `chat_once.run`; `_run_one`
      reuses it (fail-closed interrupts).
- [ ] Tests: registry round-trip, single-writer, pool concurrency bound, failure
      isolation, worker backpressure.

**Phase 3 — CLI submit/poll contract.**
- [ ] `app/cli/chat_once.py`: `--submit` (enqueue→drain→print job JSON) and
      `--status <id>|all` (store-only poll).
- [ ] Tests: submit terminal status, status read in a fresh store handle
      (persistence), "no such job".

**Phase 4 — Recovery, reaping, parity, docs.**
- [ ] `JobRegistry.recover()` wired into `WorkerPool.start()`; `requeue_running_on_start`
      both branches; reap pass for `result_ttl_days` (+ checkpoint GC for reaped threads).
- [ ] Prod (Postgres) parity test pass for registry round-trip + recovery.
- [ ] `CLAUDE.md` queue-layer section; document the inflight-in-memory vs
      worker-persisted asymmetry.
- [ ] Manual smoke: interactive FIFO during a long turn; cross-process
      `--submit`/`--status`.

## Open questions

1. **Job graph cache.** Keep a small process-lifetime `{agent_id: CompiledGraph}`
   cache in `WorkerPool` (cheap win for "many jobs, same agent"), or compile per
   job for simplicity? *Lean:* per-job for Phase 2; add the cache in Phase 4 if a
   profiling run shows compile dominating. (F09 needed the cache because spawning
   is a hot inner-loop path; F13's worker is not.)
2. **Daemon mode.** Should `--submit` always run-to-completion in-process
   (current sketch) or support a detached long-running pool consuming the queue
   across submissions? The store-mirrored registry already supports the daemon
   variant; the only question is whether to ship a `python -m app.queue.daemon`
   entry point in F13 or defer it. *Lean:* ship run-to-completion now; daemon is a
   thin add later.
3. **Interactive `/queue` integration.** Surfacing background jobs *inside* the
   live session (attach a `WorkerPool` to the interactive loop, render depth) is
   natural once F14 (`/queue`) + F12 (TUI) land. *Lean:* keep F13's worker on the
   headless CLI surface; let F12/F14 add the interactive presentation.
4. **Reap ownership.** Should reaping run on `WorkerPool.start()`, on a timer, or
   as a separate `manage_*` CLI? *Lean:* opportunistic on `start()` plus a manual
   CLI; avoid a background timer task for now.
