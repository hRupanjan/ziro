"""Tests for F13 Chat Queue — offline, deterministic.

A ``FakeStore`` (in-memory dict-of-dicts BaseStore-like) backs the ``JobRegistry``
round-trips; a fake graph (a stub whose ``ainvoke`` returns a canned reply after an
optional ``asyncio.sleep``) drives the ``WorkerPool`` concurrency / failure tests
without any real LLM or network. Coroutine tests run via the conftest hook.
"""

from __future__ import annotations

import asyncio

import pytest

from ziro.queue.inflight import InflightBuffer
from ziro.queue.models import JobStatus, QueueConfig, QueuedJob
from ziro.queue.worker import JobRegistry, WorkerPool
from ziro.tools.mcp_models import McpSelector


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
class _Item:
    """Minimal stand-in for a LangGraph store Item (only ``.value`` is used)."""

    def __init__(self, value: dict):
        self.value = value


class FakeStore:
    """In-memory dict-of-dicts BaseStore-like. Sync put/get/search, matching the
    synchronous LangGraph store surface JobRegistry relies on."""

    def __init__(self) -> None:
        self._data: dict[tuple, dict[str, dict]] = {}

    def put(self, namespace: tuple, key: str, value: dict) -> None:
        self._data.setdefault(namespace, {})[key] = dict(value)

    def get(self, namespace: tuple, key: str) -> _Item | None:
        bucket = self._data.get(namespace, {})
        return _Item(bucket[key]) if key in bucket else None

    def search(self, namespace: tuple) -> list[_Item]:
        return [_Item(v) for v in self._data.get(namespace, {}).values()]


def _mk_job(job_id: str = "j1", user_id: str = "u1", status: JobStatus = JobStatus.QUEUED) -> QueuedJob:
    return QueuedJob(
        job_id=job_id,
        user_id=user_id,
        agent_id="researcher",
        thread_id=f"job::{user_id}::{job_id}",
        message="hello",
        status=status,
        created_at="2026-01-01T00:00:00+00:00",
    )


# --------------------------------------------------------------------------- #
# QueueConfig / QueuedJob
# --------------------------------------------------------------------------- #
def test_queue_config_defaults_off():
    cfg = QueueConfig()
    assert cfg.enabled is False
    assert cfg.workers == 2
    assert cfg.max_depth == 32
    assert cfg.inflight_max_depth == 16
    assert cfg.job_recursion_limit == 50
    assert cfg.requeue_running_on_start is True
    assert cfg.result_ttl_days == 7


def test_queued_job_round_trip_serialization():
    job = _mk_job()
    value = job.to_value()
    assert value["job_id"] == "j1"
    assert value["status"] == "queued"
    restored = QueuedJob.from_item(_Item(value))
    assert restored == job


def test_load_queue_config_missing_file_yields_disabled():
    from ziro.core.config import load_queue_config

    cfg = load_queue_config("definitely_missing_queue_policy.yaml")
    assert cfg.enabled is False
    assert cfg.inflight_max_depth == 16


def test_queued_job_flavour_field_defaults_none_and_round_trips():
    """flavour-core: QueuedJob carries a flavour (default None). A legacy stored
    value lacking the key still loads (None), and a set flavour round-trips."""
    legacy = _mk_job().to_value()
    legacy.pop("flavour", None)  # simulate a pre-flavour stored job
    assert QueuedJob.from_item(_Item(legacy)).flavour is None

    job = QueuedJob(job_id="jf", user_id="u1", agent_id="researcher",
                    thread_id="t", message="x", created_at="2026-01-01T00:00:00+00:00",
                    flavour="research")
    assert QueuedJob.from_item(_Item(job.to_value())).flavour == "research"


async def test_worker_pool_submit_records_flavour():
    """flavour-core: --flavour reaching chat_once --submit must be persisted on
    the QueuedJob (so the worker can scope its build to it)."""
    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    job = await pool.submit(user_id="u1", agent_id="researcher", message="m",
                            flavour="research")
    assert job.flavour == "research"
    # Persisted (a fresh registry reads it from the store, not the cache).
    reg2 = JobRegistry(store)
    assert reg2.get("u1", job.job_id).flavour == "research"


def test_job_config_carries_flavour_and_scopes_out_of_flavour_agent():
    """The worker's per-job RunnableConfig carries the flavour and — defense in
    depth — an out-of-flavour job.agent_id is corrected to the flavour default
    (so the worker never runs an out-of-flavour agent under the overlay)."""
    store = FakeStore()
    cfg = QueueConfig(enabled=True, job_recursion_limit=42)
    pool = WorkerPool(cfg, JobRegistry(store), store=store, checkpointer=None)

    # chat's members are [default]; a job asking for researcher must be corrected.
    job = QueuedJob(job_id="j", user_id="u1", agent_id="researcher", thread_id="t",
                    message="x", created_at="2026-01-01T00:00:00+00:00", flavour="chat")
    agent_id, rcfg = pool._job_config(job)
    assert agent_id == "default"  # corrected to chat's default_agent
    assert rcfg["configurable"]["flavour"] == "chat"
    assert rcfg["configurable"]["agent_id"] == "default"
    assert rcfg["configurable"]["thread_id"] == "t"
    assert rcfg["recursion_limit"] == 42

    # No flavour → agent_id untouched, flavour carried as None.
    plain = QueuedJob(job_id="j2", user_id="u1", agent_id="researcher", thread_id="t2",
                      message="x", created_at="2026-01-01T00:00:00+00:00")
    agent_id2, rcfg2 = pool._job_config(plain)
    assert agent_id2 == "researcher"
    assert rcfg2["configurable"]["flavour"] is None


async def test_worker_pool_serializes_flavour_build_window(monkeypatch):
    """flavour-core: with workers:2, two different-flavour jobs must each BUILD
    under their OWN flavour. The build reads the process-global active flavour via
    the policy loaders (build_local_registry overlays + build_graph's guardrails),
    and there's an ``await`` (MCP connect) inside that window — so without a lock a
    concurrent job's ``_activate_flavour`` would stomp the global mid-build.

    Deterministic (not a real race): the fake MCP connect sleeps, forcing the two
    workers to interleave AT the await point. WITHOUT the build lock, job A's
    build_graph would read job B's flavour (the assertion below would fail);
    WITH it, each build sees its own. We capture the flavour active at each job's
    build_graph, keyed by the (corrected) agent id, and assert the mapping."""
    import ziro.core.agent_profiles as ap_mod
    import ziro.core.config as config_mod
    import ziro.graph.graph as graph_mod
    import ziro.io.attachments as attach_mod
    import ziro.tools.bootstrap as bootstrap_mod
    import ziro.tools.mcp_manager as mcp_mod
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro.core.flavour_runtime import active_flavour

    captured: dict[str, str | None] = {}

    class _FakeProfile:
        def __init__(self, agent_id):
            self.agent_id = agent_id
            self.model = None
            self.provider = None

        def load_mcp_config(self):
            return McpSelector()

        def load_attachment_config(self):
            return object()

        def load_fs_config(self):
            return object()

    class _FakeMcp:
        def __init__(self, *a, **k):
            pass

        async def connect_all(self):
            await asyncio.sleep(0.03)  # the await INSIDE the flavour build window

        async def aclose(self):
            pass

    class _FakeGraph:
        def __init__(self, agent_id):
            self._agent_id = agent_id

        async def ainvoke(self, invoke_input, cfg, durability=None):
            return {"messages": [AIMessage(content="ok")]}

    def fake_build_graph(llm, store, cp, *, registry, profile, **kw):
        # Snapshot the flavour active at THIS job's build → the whole point of the lock.
        man = active_flavour()
        captured[profile.agent_id] = man.name if man is not None else None
        return _FakeGraph(profile.agent_id)

    monkeypatch.setattr(ap_mod, "get_agent_profile", lambda aid: _FakeProfile(aid))
    monkeypatch.setattr(config_mod, "get_agent_llm", lambda profile: object())
    monkeypatch.setattr(bootstrap_mod, "build_local_registry",
                        lambda store, profile=None: object())
    monkeypatch.setattr(mcp_mod, "McpManager", _FakeMcp)
    monkeypatch.setattr(graph_mod, "build_graph", fake_build_graph)
    monkeypatch.setattr(attach_mod, "build_turn",
                        lambda m, a, c, f, t: (HumanMessage(content=m), []))

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    # chat's default_agent is "default"; research's is "researcher" — both jobs use
    # an in-flavour agent so _job_config keeps it (no correction), giving distinct
    # capture keys.
    await pool.submit(user_id="u1", agent_id="default", message="a", flavour="chat")
    await pool.submit(user_id="u1", agent_id="researcher", message="b", flavour="research")
    await pool.drain()

    # Each job built under its OWN flavour — no cross-stomp across the connect await.
    assert captured == {"default": "chat", "researcher": "research"}


async def test_worker_pool_build_lock_serializes_the_window(monkeypatch):
    """A tighter lock check: while one job holds the build lock (inside its build
    window), a second job cannot enter its own window — proving the activate→build
    span is mutually exclusive even though the RUN stays concurrent."""
    import ziro.core.agent_profiles as ap_mod
    import ziro.core.config as config_mod
    import ziro.graph.graph as graph_mod
    import ziro.io.attachments as attach_mod
    import ziro.tools.bootstrap as bootstrap_mod
    import ziro.tools.mcp_manager as mcp_mod
    from langchain_core.messages import AIMessage, HumanMessage

    in_window = {"count": 0, "max": 0}

    class _FakeProfile:
        def __init__(self, agent_id):
            self.agent_id = agent_id
            self.model = None
            self.provider = None

        def load_mcp_config(self):
            return McpSelector()

        def load_attachment_config(self):
            return object()

        def load_fs_config(self):
            return object()

    class _FakeMcp:
        def __init__(self, *a, **k):
            pass

        async def connect_all(self):
            in_window["count"] += 1
            in_window["max"] = max(in_window["max"], in_window["count"])
            await asyncio.sleep(0.03)
            in_window["count"] -= 1

        async def aclose(self):
            pass

    class _FakeGraph:
        async def ainvoke(self, invoke_input, cfg, durability=None):
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(ap_mod, "get_agent_profile", lambda aid: _FakeProfile(aid))
    monkeypatch.setattr(config_mod, "get_agent_llm", lambda profile: object())
    monkeypatch.setattr(bootstrap_mod, "build_local_registry",
                        lambda store, profile=None: object())
    monkeypatch.setattr(mcp_mod, "McpManager", _FakeMcp)
    monkeypatch.setattr(graph_mod, "build_graph",
                        lambda llm, store, cp, *, registry, profile, **kw: _FakeGraph())
    monkeypatch.setattr(attach_mod, "build_turn",
                        lambda m, a, c, f, t: (HumanMessage(content=m), []))

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    await pool.submit(user_id="u1", agent_id="default", message="a", flavour="chat")
    await pool.submit(user_id="u1", agent_id="researcher", message="b", flavour="research")
    await pool.drain()

    # Only ONE job is ever inside the build window at a time → the lock serializes it.
    assert in_window["max"] == 1


# --------------------------------------------------------------------------- #
# InflightBuffer — FIFO + depth + backpressure
# --------------------------------------------------------------------------- #
async def test_inflight_fifo_and_depth():
    buf = InflightBuffer(max_depth=8)
    tid = "t1"
    assert buf.depth(tid) == 0
    await buf.put(tid, "m1")
    await buf.put(tid, "m2")
    await buf.put(tid, "m3")
    assert buf.depth(tid) == 3
    assert await buf.get(tid) == "m1"
    assert await buf.get(tid) == "m2"
    assert await buf.get(tid) == "m3"
    assert buf.depth(tid) == 0


async def test_inflight_backpressure_blocks_then_unblocks():
    buf = InflightBuffer(max_depth=2)
    tid = "t1"
    await buf.put(tid, "m1")
    await buf.put(tid, "m2")  # now full

    put3 = asyncio.create_task(buf.put(tid, "m3"))
    await asyncio.sleep(0.02)
    assert not put3.done()  # blocked on a full buffer (backpressure)

    assert await buf.get(tid) == "m1"  # drain one
    await asyncio.wait_for(put3, timeout=1.0)  # producer unblocks
    assert buf.depth(tid) == 2


async def test_inflight_per_thread_isolation():
    buf = InflightBuffer(max_depth=4)
    await buf.put("a", "a1")
    await buf.put("b", "b1")
    assert buf.depth("a") == 1
    assert buf.depth("b") == 1
    assert await buf.get("a") == "a1"
    assert await buf.get("b") == "b1"


# --------------------------------------------------------------------------- #
# JobRegistry — round-trip + single-writer
# --------------------------------------------------------------------------- #
async def test_registry_round_trip_through_store():
    store = FakeStore()
    reg = JobRegistry(store)
    job = _mk_job()
    await reg.create(job)
    await reg.mark(job, JobStatus.RUNNING)
    await reg.mark(job, JobStatus.DONE, result="the reply")

    # Read back via a FRESH registry (cache empty) → store is the source of truth.
    reg2 = JobRegistry(store)
    got = reg2.get("u1", "j1")
    assert got is not None
    assert got.status is JobStatus.DONE
    assert got.result == "the reply"
    assert got.started_at is not None
    assert got.finished_at is not None

    listed = reg2.list("u1")
    assert len(listed) == 1
    assert listed[0].job_id == "j1"


async def test_registry_single_writer_no_lost_update():
    store = FakeStore()
    reg = JobRegistry(store)
    jobs = [_mk_job(job_id=f"j{i}") for i in range(20)]
    for j in jobs:
        await reg.create(j)

    # Fire many concurrent marks; the single-writer lock must serialize them.
    await asyncio.gather(*(reg.mark(j, JobStatus.DONE, result=j.job_id) for j in jobs))

    reg2 = JobRegistry(store)
    listed = {j.job_id: j for j in reg2.list("u1")}
    assert len(listed) == 20
    for i in range(20):
        assert listed[f"j{i}"].status is JobStatus.DONE
        assert listed[f"j{i}"].result == f"j{i}"


# --------------------------------------------------------------------------- #
# WorkerPool — concurrency bound, backpressure, recovery, failure isolation
# --------------------------------------------------------------------------- #
def _patch_run_one(monkeypatch, *, sleep: float = 0.05, fail_ids: set | None = None,
                   counter: dict | None = None):
    """Monkeypatch WorkerPool._run_one with a fake that marks RUNNING/DONE/ERROR
    using the real registry, simulating a graph with an async sleep."""
    fail_ids = fail_ids or set()
    counter = counter if counter is not None else {"now": 0, "max": 0}

    async def fake_run_one(self, job):
        await self._reg.mark(job, JobStatus.RUNNING)
        counter["now"] += 1
        counter["max"] = max(counter["max"], counter["now"])
        try:
            await asyncio.sleep(sleep)
            if job.job_id in fail_ids:
                raise RuntimeError("boom")
            await self._reg.mark(job, JobStatus.DONE, result=f"reply::{job.job_id}")
        except Exception as exc:  # noqa: BLE001
            await self._reg.mark(job, JobStatus.ERROR, error=str(exc))
        finally:
            counter["now"] -= 1

    monkeypatch.setattr(WorkerPool, "_run_one", fake_run_one)
    return counter


async def test_worker_pool_concurrency_bound(monkeypatch):
    counter = _patch_run_one(monkeypatch, sleep=0.05)
    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, max_depth=32)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    for i in range(6):
        await pool.submit(user_id="u1", agent_id="researcher", message=f"m{i}")
    await pool.drain()

    assert counter["max"] <= 2  # workers:2 ⇒ never more than 2 concurrent
    done = [j for j in reg.list("u1") if j.status is JobStatus.DONE]
    assert len(done) == 6


async def test_worker_pool_backpressure_rejects_over_cap(monkeypatch):
    # No workers consuming yet — fill the queue and prove the (N+1)th is rejected.
    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=2)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    # Don't start() (no workers draining), so the asyncio.Queue fills.
    j1 = await pool.submit(user_id="u1", agent_id="researcher", message="m1")
    j2 = await pool.submit(user_id="u1", agent_id="researcher", message="m2")
    j3 = await pool.submit(user_id="u1", agent_id="researcher", message="m3")
    assert j1.status is JobStatus.QUEUED
    assert j2.status is JobStatus.QUEUED
    assert j3.status is JobStatus.REJECTED
    assert "queue full" in (j3.error or "")


async def test_worker_pool_failure_isolation(monkeypatch):
    counter = _patch_run_one(monkeypatch, sleep=0.01, fail_ids={"willfail"})
    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, max_depth=32)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")

    # One job that raises, plus several healthy ones submitted around it.
    bad = QueuedJob(job_id="willfail", user_id="u1", agent_id="researcher",
                    thread_id="t", message="x", created_at="2026-01-01T00:00:00+00:00")
    await reg.create(bad)
    pool._queue.put_nowait(bad)  # type: ignore[attr-defined]
    for i in range(4):
        await pool.submit(user_id="u1", agent_id="researcher", message=f"ok{i}")
    await pool.drain()

    jobs = {j.job_id: j for j in reg.list("u1")}
    assert jobs["willfail"].status is JobStatus.ERROR
    assert "boom" in (jobs["willfail"].error or "")
    # Worker survived: the healthy jobs still completed.
    done = [j for j in jobs.values() if j.status is JobStatus.DONE]
    assert len(done) == 4


async def test_worker_pool_recovery_requeues_queued_and_running_true(monkeypatch):
    counter = _patch_run_one(monkeypatch, sleep=0.01)
    store = FakeStore()
    # Pre-seed a QUEUED and a RUNNING (orphan) row directly in the store.
    store.put(("jobs", "u1"), "q1", _mk_job("q1", status=JobStatus.QUEUED).to_value())
    store.put(("jobs", "u1"), "r1", _mk_job("r1", status=JobStatus.RUNNING).to_value())

    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, requeue_running_on_start=True)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")  # recover() re-enqueues both
    await pool.drain()

    jobs = {j.job_id: j for j in reg.list("u1")}
    assert jobs["q1"].status is JobStatus.DONE
    assert jobs["r1"].status is JobStatus.DONE  # requeued orphan completed


async def test_worker_pool_recovery_running_to_error_when_flag_false(monkeypatch):
    _patch_run_one(monkeypatch, sleep=0.01)
    store = FakeStore()
    store.put(("jobs", "u1"), "q1", _mk_job("q1", status=JobStatus.QUEUED).to_value())
    store.put(("jobs", "u1"), "r1", _mk_job("r1", status=JobStatus.RUNNING).to_value())

    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, requeue_running_on_start=False)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    await pool.drain()

    jobs = {j.job_id: j for j in reg.list("u1")}
    assert jobs["q1"].status is JobStatus.DONE  # QUEUED always re-enqueued
    assert jobs["r1"].status is JobStatus.ERROR  # orphan → ERROR
    assert "orphaned" in (jobs["r1"].error or "")


# --------------------------------------------------------------------------- #
# Task 7c: WorkerPool threads the plugin-config gate (the third missed driver).
# ``_run_one`` builds its own ``RunnableConfig`` per job (``_job_config``) and its
# own MCP merge, independent of ``TurnRunner``/``ChatSession`` — before this fix
# neither carried ``plugin_gate`` at all, so the skills seam (``ziro.rag.retriever``)
# and the subagents seam (``ziro.subagents.tool``), both reading the gate via
# ``active_ids_from_configurable``, were silently ungated for every background job.
# A second, PRE-EXISTING bug (from the earlier thread-scoped-plugins feature, not
# this one) rides along: the worker's MCP merge never passed ``active_ids`` at all,
# so per-thread plugin scoping never reached queued jobs' MCP servers either.
# --------------------------------------------------------------------------- #

def _patch_run_one_pipeline(monkeypatch, profile_factory, *, sleep: float = 0.0):
    """Monkeypatch every heavy dependency ``_run_one`` touches EXCEPT the plugin
    seams under test, and capture the real ``RunnableConfig`` the worker builds
    (via the fake graph's ``ainvoke``) keyed by agent_id. ``profile_factory(agent_id)``
    lets each test control what ``get_agent_profile`` (hence ``load_plugin_config``)
    returns for a given job."""
    import ziro.core.agent_profiles as ap_mod
    import ziro.core.config as config_mod
    import ziro.graph.graph as graph_mod
    import ziro.io.attachments as attach_mod
    import ziro.tools.bootstrap as bootstrap_mod
    import ziro.tools.mcp_manager as mcp_mod
    from langchain_core.messages import AIMessage, HumanMessage

    captured: dict[str, dict] = {}

    class _FakeMcp:
        def __init__(self, *a, **k):
            pass

        async def connect_all(self):
            if sleep:
                await asyncio.sleep(sleep)

        async def aclose(self):
            pass

    class _FakeGraph:
        def __init__(self, agent_id):
            self._agent_id = agent_id

        async def ainvoke(self, invoke_input, cfg, durability=None):
            captured[self._agent_id] = cfg
            return {"messages": [AIMessage(content="ok")]}

    def fake_build_graph(llm, store, cp, *, registry, profile, **kw):
        return _FakeGraph(profile.agent_id)

    monkeypatch.setattr(ap_mod, "get_agent_profile", lambda aid: profile_factory(aid))
    monkeypatch.setattr(config_mod, "get_agent_llm", lambda profile: object())
    monkeypatch.setattr(bootstrap_mod, "build_local_registry",
                        lambda store, profile=None: object())
    monkeypatch.setattr(mcp_mod, "McpManager", _FakeMcp)
    monkeypatch.setattr(graph_mod, "build_graph", fake_build_graph)
    monkeypatch.setattr(attach_mod, "build_turn",
                        lambda m, a, c, f, t: (HumanMessage(content=m), []))
    return captured


def _seed_active_plugin(plugin_id: str) -> None:
    """Install ``plugin_id`` into the (autouse-fixture-seeded, empty) plugin
    registry with no thread override / no global-state entry — the default
    "installed → active" path ``effective_active_ids`` walks. Mirrors
    ``test_plugin_config_seams.py``'s helper of the same name so a decline in the
    tests below can only be coming from the GATE, not from the plugin being
    unknown/inactive."""
    import ziro.plugins.discovery as disc
    from ziro.plugins.models import Plugin

    assert disc._REGISTRY is not None
    disc._REGISTRY.add(Plugin(id=plugin_id, name=plugin_id.rsplit("/", 1)[-1]))


class _GateProfile:
    """A minimal real-shaped profile: enough for ``_run_one`` to build around,
    plus a fixed ``plugin_config.yaml`` result."""

    def __init__(self, agent_id: str, gate):
        self.agent_id = agent_id
        self.model = None
        self.provider = None
        self._gate = gate

    def load_mcp_config(self):
        return McpSelector()

    def load_attachment_config(self):
        return object()

    def load_fs_config(self):
        return object()

    def load_plugin_config(self):
        return self._gate


async def test_run_one_threads_the_plugin_gate_into_configurable(monkeypatch):
    """The job's ``configurable`` RunnableConfig — the ACTUAL one the worker
    builds and hands to ``graph.ainvoke`` — must carry ``plugin_gate`` resolved
    from the job's own profile (mirrors ``TurnRunner``/``ChatSession``)."""
    from ziro.spec import PluginConfig

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    captured = _patch_run_one_pipeline(
        monkeypatch, lambda aid: _GateProfile(aid, gate)
    )

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    await pool.submit(user_id="u1", agent_id="researcher", message="hello")
    await pool.drain()

    assert captured["researcher"]["configurable"]["plugin_gate"] == gate


async def test_run_one_resolves_the_gate_per_job_profile_not_a_shared_one(monkeypatch):
    """Two jobs on different agents must each get THEIR OWN profile's gate, not a
    cached/shared one — the exact regression constraint #4 in the brief guards
    against (e.g. resolving the gate once at pool-construction time)."""
    from ziro.spec import PluginConfig

    gate_a = PluginConfig(enabled=True, allow=("cc/a",))
    gate_b = PluginConfig(enabled=False)
    gates = {"default": gate_a, "researcher": gate_b}
    captured = _patch_run_one_pipeline(
        monkeypatch, lambda aid: _GateProfile(aid, gates[aid]), sleep=0.02
    )

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=2, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    await pool.submit(user_id="u1", agent_id="default", message="a")
    await pool.submit(user_id="u1", agent_id="researcher", message="b")
    await pool.drain()

    assert captured["default"]["configurable"]["plugin_gate"] == gate_a
    assert captured["researcher"]["configurable"]["plugin_gate"] == gate_b


async def test_run_one_config_gate_master_off_blocks_skills_and_subagents_seam(monkeypatch):
    """The real proof: feed the worker-BUILT ``configurable`` dict straight into
    ``active_ids_from_configurable`` — the exact function the skills seam
    (``ziro.rag.retriever``) and the subagents seam (``ziro.subagents.tool``) call
    with their ``RunnableConfig["configurable"]`` — and confirm a master-off gate
    empties the active set, even though the plugin is genuinely active (installed,
    no thread override, default-on global state). Without the fix this dict has no
    ``plugin_gate`` key at all and ``active_ids_from_configurable`` falls back to a
    gate-less (permissive) resolution."""
    import ziro.plugins.discovery as disc
    from ziro.spec import PluginConfig

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})

    gate = PluginConfig(enabled=False)  # master-off: nothing permitted
    captured = _patch_run_one_pipeline(
        monkeypatch, lambda aid: _GateProfile(aid, gate)
    )

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    await pool.submit(user_id="u1", agent_id="researcher", message="hello")
    await pool.drain()

    configurable = captured["researcher"]["configurable"]
    # Sanity: with no gate applied this thread would genuinely see cc/x active.
    assert disc.effective_active_ids(configurable["thread_id"]) == {"cc/x"}
    active = disc.active_ids_from_configurable(configurable)
    assert active == set()  # without the fix this would be {"cc/x"}


async def test_run_one_mcp_merge_receives_gate_filtered_active_ids(monkeypatch):
    """Pre-existing bug (thread-scoped-plugins feature, not this one): the
    worker's MCP merge never passed ``active_ids`` at all. This asserts the merge
    now receives exactly what ``effective_active_ids(job.thread_id, gate=...)``
    computes — not ``None`` (today's ungated behavior) and not a stale/global set."""
    import ziro.plugins.discovery as disc_mod
    from ziro.spec import PluginConfig

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    calls: dict = {}

    def _spy_active_ids(tid, *, gate=None):
        calls["active_ids_tid"] = tid
        calls["active_ids_gate"] = gate
        return {"cc/x"}

    def _spy_merge(mcp_config, *, headless=False, active_ids=None):
        calls["merge_headless"] = headless
        calls["merge_active_ids"] = active_ids
        return mcp_config

    monkeypatch.setattr(disc_mod, "effective_active_ids", _spy_active_ids)
    monkeypatch.setattr(disc_mod, "merge_plugin_mcp_servers", _spy_merge)

    captured = _patch_run_one_pipeline(
        monkeypatch, lambda aid: _GateProfile(aid, gate)
    )

    store = FakeStore()
    reg = JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=8)
    pool = WorkerPool(cfg, reg, store=store, checkpointer=None)
    await pool.start("u1")
    job = await pool.submit(user_id="u1", agent_id="researcher", message="hello")
    await pool.drain()

    assert calls["active_ids_tid"] == job.thread_id
    assert calls["active_ids_gate"] == gate
    assert calls["merge_headless"] is True  # F33.5 headless posture preserved
    assert calls["merge_active_ids"] == {"cc/x"}
    # Sanity: the job still ran to completion with the spied merge in place.
    assert "researcher" in captured


class _CatalogProfile(_GateProfile):
    def load_mcp_config(self):
        return McpSelector(enable=["cat"])


async def test_run_one_mcp_includes_catalog_servers(monkeypatch):
    """A background job builds its MCP set like TurnRunner: catalog servers the
    agent enables are included, not only its inline ones."""
    import ziro.plugins.discovery as disc_mod
    from ziro.spec import PluginConfig

    calls: dict = {}

    def _spy_merge(mcp_config, *, headless=False, active_ids=None):
        calls["cfg"] = mcp_config
        return mcp_config

    monkeypatch.setattr(disc_mod, "effective_active_ids", lambda tid, *, gate=None: set())
    monkeypatch.setattr(disc_mod, "merge_plugin_mcp_servers", _spy_merge)
    monkeypatch.setattr(
        "ziro.tools.mcp_catalog.load_mcp_catalog", lambda: {"cat": {"transport": "sse", "url": "u"}}
    )
    _patch_run_one_pipeline(monkeypatch, lambda aid: _CatalogProfile(aid, PluginConfig(enabled=False)))

    store = FakeStore()
    pool = WorkerPool(QueueConfig(enabled=True, workers=1, max_depth=8), JobRegistry(store), store=store, checkpointer=None)
    await pool.start("u1")
    await pool.submit(user_id="u1", agent_id="researcher", message="hello")
    await pool.drain()

    assert "cat" in calls["cfg"]["servers"]


async def test_a_recovered_job_whose_turn_finished_is_finalized_without_running_again(monkeypatch):
    """The turn reached its terminal checkpoint, then the process died before DONE: recovery must not append the message again."""
    import ziro.graph.graph as graph_mod
    from langchain_core.messages import AIMessage

    _patch_run_one_pipeline(monkeypatch, lambda aid: _GateProfile(aid, None))
    state: dict = {"messages": []}
    calls: list[int] = []

    class _Graph:
        async def aget_state(self, cfg):
            return type("S", (), {"next": (), "values": state})()

        async def ainvoke(self, invoke_input, cfg, durability=None):
            calls.append(1)  # stands in for the tool call side effect
            state["messages"] = [*state["messages"], *invoke_input["messages"], AIMessage(content="reply")]
            return state

    monkeypatch.setattr(graph_mod, "build_graph", lambda *a, **k: _Graph())
    store = FakeStore()
    reg = JobRegistry(store)
    pool = WorkerPool(QueueConfig(enabled=True, workers=1), reg, store=store, checkpointer=None)
    job = _mk_job()
    await reg.create(job)
    await pool._run_one(job)
    assert calls == [1] and reg.get("u1", "j1").status is JobStatus.DONE

    await reg.mark(job, JobStatus.RUNNING)  # the crash: terminal checkpoint saved, DONE never written
    await pool._run_one(job)
    assert calls == [1]
    done = reg.get("u1", "j1")
    assert done.status is JobStatus.DONE and done.result == "reply"
