"""Host jobs via ``Agent.submit`` (embeddable sources 3.2).

A host-built agent's background queue job carries a process-local ``host_handle``
to its libraries, profile and llm; the worker runs it on those instead of config
resolution, drops the binding at every terminal status, and a recovered job whose
handle is gone (process restart) fails explicitly instead of falling back to
``ZiroDefaults``.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from tests.test_queue import FakeStore, _mk_job
from ziro.core.agent_models import ToolPolicy
from ziro.queue.host_jobs import (
    HostJobBinding,
    get_host_job,
    register_host_job,
)
from ziro.queue.models import JobStatus, QueueConfig, QueuedJob
from ziro.queue.worker import JobRegistry, WorkerPool
from ziro.sources import MappingSource, SkillLibrary, SubagentLibrary
from ziro.subagents.models import SpawnPolicy
from ziro.tools.mcp_models import McpSelector

PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"


class _FakeProfile:
    def __init__(self, agent_id="custom"):
        self.agent_id = agent_id
        self.model = None
        self.provider = None

    def load_mcp_config(self):
        return McpSelector()

    def load_tool_policy(self):
        return ToolPolicy()

    def load_subagent_policy(self):
        return SpawnPolicy(enabled=False)

    def load_attachment_config(self):
        return object()

    def load_fs_config(self):
        return object()


class _FakeMcp:
    def __init__(self, *a, **k):
        pass

    async def connect_all(self):
        pass

    async def aclose(self):
        pass


class _FakeGraph:
    def __init__(self, invoked_cfgs, boom=False, reply="pong"):
        self.invoked_cfgs = invoked_cfgs
        self.boom = boom
        self.reply = reply

    async def ainvoke(self, invoke_input, cfg, durability=None):
        self.invoked_cfgs.append(cfg)
        if self.boom:
            raise RuntimeError("boom")
        return {"messages": [AIMessage(content=self.reply)]}


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def _pipeline(monkeypatch, *, built, invoked_cfgs, boom=False, config_profile=False, real_registry=False):
    """The ``_run_one`` monkeypatch set from tests/test_queue.py, plus a fake
    graph that records the llm/profile pair it was built with and the config it
    was invoked under. ``get_agent_profile`` raises unless ``config_profile``:
    a host job must never resolve a config identity."""
    import ziro.core.agent_profiles as ap_mod
    import ziro.core.config as config_mod
    import ziro.graph.graph as graph_mod
    import ziro.io.attachments as attach_mod
    import ziro.tools.bootstrap as bootstrap_mod
    import ziro.tools.mcp_manager as mcp_mod

    # Import the runner BEFORE patching: it binds build_local_registry /
    # build_graph / build_turn at module import (from-import), so a first import
    # happening while a patch is live would freeze the fake into it and leak the
    # fake into later tests.
    import ziro.runtime.runner  # noqa: F401

    def _no_profile(aid):
        raise AssertionError("config profile resolution must not run for a host job")

    def _fake_build_graph(llm, store, cp, registry=None, profile=None, **kw):
        built.append((llm, profile))
        return _FakeGraph(invoked_cfgs, boom=boom)

    monkeypatch.setattr(ap_mod, "get_agent_profile", (lambda aid: _FakeProfile(aid)) if config_profile else _no_profile)
    monkeypatch.setattr(config_mod, "get_agent_llm", lambda profile: object())
    if not real_registry:
        monkeypatch.setattr(bootstrap_mod, "build_local_registry", lambda store, profile=None: object())
    monkeypatch.setattr(mcp_mod, "McpManager", _FakeMcp)
    monkeypatch.setattr(graph_mod, "build_graph", _fake_build_graph)
    monkeypatch.setattr(attach_mod, "build_turn", lambda m, a, c, f, t: (HumanMessage(content=m), []))


def _binding():
    return HostJobBinding(
        skill_library=SkillLibrary([]),
        subagent_library=SubagentLibrary([]),
        profile=_FakeProfile("custom"),
        llm=object(),
    )


def _pool(store=None, reg=None, **cfg_over):
    store = store if store is not None else FakeStore()
    reg = reg if reg is not None else JobRegistry(store)
    cfg = QueueConfig(enabled=True, workers=1, max_depth=8)
    for k, v in cfg_over.items():
        setattr(cfg, k, v)
    return WorkerPool(cfg, reg, store=store, checkpointer=None), reg, store


def test_queued_job_host_handle_round_trips_and_old_records_load():
    j = _mk_job()
    j.host_handle = "host-x"
    assert QueuedJob(**j.to_value()).host_handle == "host-x"
    v = _mk_job().to_value()
    v.pop("host_handle")
    assert QueuedJob(**v).host_handle is None


async def test_host_job_runs_on_bound_profile_and_llm(monkeypatch):
    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs)
    binding = _binding()
    pool, reg, _ = _pool()
    await pool.start("u1")
    h = register_host_job(binding)
    job = await pool.submit(user_id="u1", agent_id="custom", message="m", host_handle=h)
    await pool.drain()
    assert built == [(binding.llm, binding.profile)]
    assert reg.get("u1", job.job_id).status is JobStatus.DONE
    assert invoked_cfgs[0]["configurable"]["skill_library"] is binding.skill_library
    assert get_host_job(h) is None


async def test_handle_dropped_on_error(monkeypatch):
    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs, boom=True)
    binding = _binding()
    pool, reg, _ = _pool()
    await pool.start("u1")
    h = register_host_job(binding)
    job = await pool.submit(user_id="u1", agent_id="custom", message="m", host_handle=h)
    await pool.drain()
    assert reg.get("u1", job.job_id).status is JobStatus.ERROR
    assert get_host_job(h) is None


async def test_handle_dropped_on_queue_full_rejection(monkeypatch):
    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs)
    pool, reg, _ = _pool(max_depth=1)  # no workers started: nothing drains the queue
    h1 = register_host_job(_binding())
    h2 = register_host_job(_binding())
    first = await pool.submit(user_id="u1", agent_id="custom", message="m", host_handle=h1)
    second = await pool.submit(user_id="u1", agent_id="custom", message="m2", host_handle=h2)
    assert first.status is JobStatus.QUEUED
    assert second.status is JobStatus.REJECTED
    assert get_host_job(h2) is None
    assert get_host_job(h1) is not None


async def test_recovered_host_job_without_handle_fails_explicitly(monkeypatch):
    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs)
    pool, reg, store = _pool()
    store.put(
        ("jobs", "u1"), "j1",
        {**_mk_job(status=JobStatus.RUNNING).to_value(), "host_handle": "host-gone"},
    )
    await pool.start("u1")
    await pool.drain()
    j = reg.get("u1", "j1")
    assert j.status is JobStatus.ERROR
    assert j.error == "host sources unavailable after restart"
    assert built == []


async def test_cli_job_recovered_after_restart_still_runs(monkeypatch):
    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs, config_profile=True)
    pool, reg, store = _pool()
    v = _mk_job(status=JobStatus.RUNNING).to_value()
    v.pop("host_handle")
    store.put(("jobs", "u1"), "j1", v)
    await pool.start("u1")
    await pool.drain()
    assert reg.get("u1", "j1").status is JobStatus.DONE


async def test_agent_asubmit_runs_host_job(tmp_path, monkeypatch):
    from ziro import create_agent

    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs, real_registry=True)
    async with create_agent(
        llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice",
        sources=[MappingSource({"skills/pdf/SKILL.md": PDF_MD})],
    ) as agent:
        job_id = await agent.asubmit("hi")
        await agent._pool.drain()
        j = agent.job(job_id)
        assert j.status is JobStatus.DONE
        assert j.result == "pong"
        assert j.host_handle.startswith("host-")
        assert get_host_job(j.host_handle) is None
        assert j.workspace == agent._runner._build_config()["configurable"].get("workspace")


async def test_agent_close_drops_pending_handles(monkeypatch):
    from ziro import create_agent

    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs, real_registry=True)

    async def _no_workers(self, user_id, *, reserve=0, keep_thread=None):
        return None

    monkeypatch.setattr(WorkerPool, "start", _no_workers)
    async with create_agent(
        llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice",
        sources=[MappingSource({"skills/pdf/SKILL.md": PDF_MD})],
    ) as agent:
        h = agent.job(await agent.asubmit("hi")).host_handle
        assert get_host_job(h) is not None
    assert get_host_job(h) is None


async def _host_job_context(monkeypatch, *, permissions=None):
    """Run one real ``create_agent(agents=[...])`` host job and return the
    registry the job's graph was built over plus the ``SpawnContext`` its spawn
    tools were registered with (``None`` when none were)."""
    import ziro.graph.graph as graph_mod
    import ziro.tools.bootstrap as bootstrap_mod
    from ziro import create_agent
    from ziro.spec import AgentSpec

    built: list = []
    invoked_cfgs: list = []
    _pipeline(monkeypatch, built=built, invoked_cfgs=invoked_cfgs, real_registry=True)
    registries: list = []
    contexts: list = []
    fake_build = graph_mod.build_graph

    def _spy_build(llm, store, cp, registry=None, **kw):
        registries.append(registry)
        return fake_build(llm, store, cp, registry=registry, **kw)

    real_register = bootstrap_mod.register_subagent_tools

    def _spy_register(registry, spawn_ctx, profile=None):
        contexts.append((registry, spawn_ctx))
        return real_register(registry, spawn_ctx, profile)

    monkeypatch.setattr(graph_mod, "build_graph", _spy_build)
    monkeypatch.setattr(bootstrap_mod, "register_subagent_tools", _spy_register)
    async with create_agent(
        llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice",
        agents=[AgentSpec(name="helper", description="helps")],
        permissions=permissions,
    ) as agent:
        job_id = await agent.asubmit("hi")
        await agent._pool.drain()
        assert agent.job(job_id).status is JobStatus.DONE
        # The agent's own interactive wiring registers on ITS registry; the job's is distinct.
        job_ctx = next((c for r, c in contexts if r is registries[0]), None)
        return registries[0], job_ctx, agent


async def test_host_job_registers_spawn_tools_for_its_children(monkeypatch):
    registry, ctx, agent = await _host_job_context(monkeypatch)
    names = {d.qualified_name for d in registry.all_descriptors()}
    assert {"subagent:spawn_subagent", "subagent:dispatch_subagents"} <= names
    assert ctx is not None
    assert ctx.subagents is agent._runner.profile.subagent_library
    assert ctx.skills is agent._runner.profile.skill_library


async def test_host_job_spawn_ceiling_withholds_shell_and_writes(monkeypatch):
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.ceiling import ceiling_withheld

    _, ctx, _ = await _host_job_context(
        monkeypatch, permissions=PermissionPolicy(ask=["shell:*", "fs_write:*"])
    )
    assert ctx is not None
    withheld = ceiling_withheld(
        ctx.ceiling,
        ["shell:run_shell", "fs_write:write_file", "fs:read_file"],
        config={"configurable": {"thread_id": "t", "user_id": "alice", "agent_id": "custom"}},
        source_of=lambda q: "local",
        thread_grants=set(),
        durable_grants=set(),
    )
    assert withheld == {"shell:run_shell", "fs_write:write_file"}
