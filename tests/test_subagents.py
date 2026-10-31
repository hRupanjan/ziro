"""Tests for the F09 Subagents feature.

Strict-TDD, fully offline. A subagent is a *child agent profile* run behind the
``spawn_subagent`` tool: a fresh ``build_graph`` invocation on a namespaced
thread, with tool rights INTERSECTED against the parent's current rights
(inherit-never-widen), bounded by a hard depth limit and a per-thread spawn cap.

The child graph + child LLM are stubbed (no live calls): ``run_subagent`` /
``get_child_graph`` are exercised against a fake compiled graph whose ``ainvoke``
returns a canned final message. This proves the orchestration contract
deterministically (the plan's "fake registry + fake LLM" strategy).
"""

from __future__ import annotations

import asyncio
import re

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from ziro.core.agent_models import ToolPolicy


# ---------------------------------------------------------------------------
# Helpers / fakes
# ---------------------------------------------------------------------------

def _run(coro):
    return asyncio.run(coro)


class _FakeChildGraph:
    """Stand-in for a compiled child graph: records the config it was run with
    and returns a canned final state."""

    def __init__(self, reply: str = "Paris.", *, raise_recursion: bool = False):
        self.reply = reply
        self.raise_recursion = raise_recursion
        self.calls: list = []

    async def ainvoke(self, state, config, **_kw):
        self.calls.append((state, config))
        if self.raise_recursion:
            raise GraphRecursionError("step limit")
        return {
            "messages": [
                HumanMessage(content=state["messages"][0].content),
                AIMessage(content=self.reply),
            ]
        }


def _spawn_ctx(store=None):
    from ziro.subagents.orchestrator import SpawnContext
    from ziro.tools.registry import ToolRegistry

    return SpawnContext(
        llm=object(),
        store=store or InMemoryStore(),
        checkpointer=None,
        registry=ToolRegistry(),
    )


def _policy(**over):
    from ziro.subagents.models import SpawnPolicy

    base = dict(max_depth=1, max_spawns_per_thread=8, enabled=True)
    base.update(over)
    return SpawnPolicy(**base)


def _config(thread_id="parent-1", depth=0, **extra):
    cfg = {"thread_id": thread_id, "user_id": "u1", "agent_id": "default", "subagent_depth": depth}
    cfg.update(extra)
    return {"configurable": cfg}


def _fake_profile(agent_id: str):
    """A minimal stand-in for a ``.subagents/<id>.agent.md`` profile: enabled, no
    skill scope, empty tool policy. Children are resolved via ``get_subagent_profile``
    now, so the orchestrator tests stub that lookup rather than touch the filesystem.

    ``get_child_graph`` also reads ``load_compaction_config``/``load_retry_config``
    (to size the child LLM's output budget + retry policy) — stubbed here with
    library defaults so tests that exercise the real ``get_child_graph`` don't hit
    the filesystem."""
    from ziro.compaction.models import CompactionConfig
    from ziro.core.retry import RetryConfig

    return type(
        "P", (),
        {
            "agent_id": agent_id, "name": agent_id, "description": "", "model": None,
            "enabled": True, "skills": [],
            "load_tool_policy": lambda self: ToolPolicy(),
            "load_compaction_config": lambda self: CompactionConfig(),
            "load_retry_config": lambda self: RetryConfig(),
        },
    )()


@pytest.fixture(autouse=True)
def _stub_subagent_profile(monkeypatch):
    """Resolve any spawned child id to an enabled, unscoped fake profile.

    Deny/allowlist gating runs *before* this lookup, so a permissive stub leaves
    those paths intact; tests that need a different profile override it locally.
    """
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile, raising=False)


# ---------------------------------------------------------------------------
# State reducer: _append_runs / _ReplaceRuns
# ---------------------------------------------------------------------------

def test_append_runs_appends_and_dedupes_by_run_id():
    from ziro.graph.state import _append_runs

    old = [{"run_id": "a", "agent_id": "x", "status": "completed", "summary": "1"}]
    new = [{"run_id": "b", "agent_id": "y", "status": "completed", "summary": "2"}]
    out = _append_runs(old, new)
    assert [r["run_id"] for r in out] == ["a", "b"]


def test_append_runs_last_write_wins_on_same_id():
    from ziro.graph.state import _append_runs

    old = [{"run_id": "a", "agent_id": "x", "status": "error", "summary": "old"}]
    new = [{"run_id": "a", "agent_id": "x", "status": "completed", "summary": "new"}]
    out = _append_runs(old, new)
    assert len(out) == 1
    assert out[0]["status"] == "completed"
    assert out[0]["summary"] == "new"


def test_replace_runs_resets():
    from ziro.graph.state import _ReplaceRuns, _append_runs

    old = [{"run_id": "a", "agent_id": "x", "status": "completed", "summary": "1"}]
    out = _append_runs(old, _ReplaceRuns([{"run_id": "z", "agent_id": "q", "status": "completed", "summary": "z"}]))
    assert [r["run_id"] for r in out] == ["z"]


def test_agentstate_has_subagent_runs_channel():
    from ziro.graph.state import AgentState

    assert "subagent_runs" in AgentState.__annotations__


# ---------------------------------------------------------------------------
# Policy load / defaults
# ---------------------------------------------------------------------------

def test_spawn_policy_defaults():
    from ziro.subagents.models import SpawnPolicy

    p = SpawnPolicy()
    assert p.enabled is True
    assert p.max_depth == 1
    assert p.max_spawns_per_thread == 8
    assert p.enable_parallel is False
    assert p.inherit_permissions is True


def test_load_subagent_policy_missing_file_defaults(tmp_path):
    from ziro.core.config import load_subagent_policy

    p = load_subagent_policy(tmp_path / "nope.yaml")
    assert p.enabled is True
    assert p.max_depth == 1


def test_load_subagent_policy_reads_yaml(tmp_path):
    from ziro.core.config import load_subagent_policy

    f = tmp_path / "subagent_policy.yaml"
    f.write_text("enabled: false\nmax_depth: 3\nmax_spawns_per_thread: 2\n")
    p = load_subagent_policy(f)
    assert p.enabled is False
    assert p.max_depth == 3
    assert p.max_spawns_per_thread == 2


def test_agent_profile_load_subagent_policy_falls_back_to_defaults():
    from ziro.core.agent_profiles import get_agent_profile

    prof = get_agent_profile("researcher")
    pol = prof.load_subagent_policy()
    # researcher ships no subagent_policy.yaml override beyond what we add; load must
    # return a valid SpawnPolicy either way.
    assert pol.max_depth >= 0


# ---------------------------------------------------------------------------
# Permission inheritance: registry.view + allow predicate
# ---------------------------------------------------------------------------

class _T(BaseTool):
    name: str = "t"
    description: str = "d"

    def _run(self, *a, **k):  # pragma: no cover - never invoked
        return "ok"


def _registry_with(*qnames):
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    for q in qnames:
        ns, nm = q.split(":", 1)
        reg.register(_T(name=nm, description=f"tool {nm}"), ns)
    return reg


def test_registry_view_intersects_parent_rights_and_child_policy():
    from ziro.subagents.orchestrator import resolve_child_allowed

    reg = _registry_with("rag:search_rag", "rag:search_skills", "playwright:browser")
    # parent currently holds search_rag + browser; child policy wants search_rag + search_skills.
    parent_rights = {"rag:search_rag", "playwright:browser"}
    child_policy = ToolPolicy(core_tools=["rag:search_rag", "rag:search_skills"])
    allowed = resolve_child_allowed(reg, child_policy, parent_rights)
    # intersection: only search_rag is in BOTH parent rights and child policy.
    assert allowed == {"rag:search_rag"}


def test_registry_view_child_cannot_widen_beyond_parent():
    """A tool in the child profile but NOT in the parent's rights is excluded."""
    from ziro.subagents.orchestrator import resolve_child_allowed

    reg = _registry_with("rag:search_rag", "playwright:browser")
    parent_rights = {"rag:search_rag"}  # parent does NOT hold playwright:browser
    child_policy = ToolPolicy(core_tools=["rag:search_rag", "playwright:browser"])
    allowed = resolve_child_allowed(reg, child_policy, parent_rights)
    assert "playwright:browser" not in allowed
    assert allowed == {"rag:search_rag"}


def test_view_facade_only_exposes_allowed_descriptors():
    reg = _registry_with("rag:search_rag", "playwright:browser")
    view = reg.view({"rag:search_rag"})
    qnames = {d.qualified_name for d in view.all_descriptors()}
    assert qnames == {"rag:search_rag"}
    assert view._allow("rag:search_rag") is True
    assert view._allow("playwright:browser") is False


def test_view_search_respects_allow_predicate():
    reg = _registry_with("rag:search_rag", "playwright:browser")
    view = reg.view({"rag:search_rag"})
    hits = view.search("browser", k=5)
    assert all(d.qualified_name != "playwright:browser" for d in hits)


def test_meta_tools_load_blocked_outside_allow():
    """A child's load_tools cannot activate a tool outside its intersected rights."""
    from ziro.tools.meta_tools import make_meta_tools

    reg = _registry_with("rag:search_rag", "playwright:browser")
    allow = lambda q: q == "rag:search_rag"
    tools = make_meta_tools(reg, allow=allow)
    load = next(t for t in tools if t.name == "load_tools")
    cmd = load.invoke({
        "name": "load_tools",
        "type": "tool_call",
        "id": "c1",
        "args": {"names": ["playwright:browser"], "state": {"active_tools": []}},
    })
    assert isinstance(cmd, Command)
    # browser must NOT end up in active_tools
    update = cmd.update
    activated = update.get("active_tools", [])
    activated = activated.tools if hasattr(activated, "tools") else activated
    assert "playwright:browser" not in activated
    msg = update["messages"][0].content.lower()
    assert "block" in msg or "not found" in msg or "not allowed" in msg


# ---------------------------------------------------------------------------
# resolve_parent_rights: the ceiling
# ---------------------------------------------------------------------------

def test_resolve_parent_rights_is_bound_plus_active():
    from ziro.subagents.orchestrator import resolve_parent_rights

    reg = _registry_with("rag:search_rag", "memory:save_memory", "playwright:browser")
    state = {"active_tools": ["playwright:browser"], "tool_permissions": []}
    config = _config()
    # parent profile core_tools come from its tool policy; we pass them explicitly.
    rights = resolve_parent_rights(
        state, config, parent_core=["rag:search_rag", "memory:save_memory"], registry=reg
    )
    assert "rag:search_rag" in rights
    assert "memory:save_memory" in rights
    assert "playwright:browser" in rights  # active gets included


# ---------------------------------------------------------------------------
# Orchestrator: run_subagent — depth, cap, denylist, namespacing, round-trip
# ---------------------------------------------------------------------------

async def test_run_subagent_returns_child_summary(monkeypatch):
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph(reply="The capital of France is Paris.")
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    result = await orchestrator.run_subagent(
        "researcher", "What is the capital of France?",
        state={"subagent_runs": []}, config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert result.status == "completed"
    assert "Paris" in result.summary
    assert result.agent_id == "researcher"


async def test_a_finished_child_runs_on_exit_durability_and_its_thread_is_deleted(monkeypatch):
    """#241: nothing reads a child's checkpoints once its transcript is saved."""
    import dataclasses

    from ziro.subagents import orchestrator

    class _Graph(_FakeChildGraph):
        async def ainvoke(self, state, config, **kw):
            self.kw = kw
            return await super().ainvoke(state, config)

    class _Saver:
        deleted: list[str] = []

        async def adelete_thread(self, thread_id):
            self.deleted.append(thread_id)

    fake, saver = _Graph(), _Saver()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    result = await orchestrator.run_subagent(
        "researcher", "q", state={"subagent_runs": []}, config=_config(),
        spawn_ctx=dataclasses.replace(_spawn_ctx(), checkpointer=saver), policy=_policy(),
    )
    assert result.status == "completed"
    assert fake.kw == {"durability": "exit"}
    assert saver.deleted == [fake.calls[0][1]["configurable"]["thread_id"]]


async def test_run_subagent_thread_is_namespaced(monkeypatch):
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(thread_id="parent-XYZ"), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert re.fullmatch(r"parent-XYZ::sub::researcher::1-[0-9a-f]{12}", result.run_id)
    # the child was invoked on a per-attempt namespaced thread, depth+1, child agent_id
    _, child_cfg = fake.calls[0]
    assert child_cfg["configurable"]["thread_id"] == f"{result.run_id}::m0"
    assert child_cfg["configurable"]["subagent_depth"] == 1
    assert child_cfg["configurable"]["agent_id"] == "researcher"
    assert "workspace" not in child_cfg["configurable"]


async def test_two_runs_from_one_ledger_get_distinct_run_ids(monkeypatch):
    """A background spawn never writes the ledger, so two runs could share a run id: the later one
    overwrote the earlier transcript and reused its child checkpoint thread (#223)."""
    from ziro.subagents import orchestrator

    store = InMemoryStore()
    replies = iter(["first answer", "second answer"])
    graphs: list = []

    def _graph(*a, **k):
        graphs.append(_FakeChildGraph(reply=next(replies)))
        return graphs[-1]

    monkeypatch.setattr(orchestrator, "get_child_graph", _graph)
    runs = [
        await orchestrator.run_subagent(
            "researcher", "q", state={"subagent_runs": []},
            config=_config(thread_id="P"), spawn_ctx=_spawn_ctx(store=store), policy=_policy(),
        )
        for _ in range(2)
    ]
    assert runs[0].run_id != runs[1].run_id
    threads = [g.calls[0][1]["configurable"]["thread_id"] for g in graphs]
    assert threads[0] != threads[1]
    assert "first answer" in str(store.get(("subagent_runs", "P"), runs[0].run_id).value)
    assert "second answer" in str(store.get(("subagent_runs", "P"), runs[1].run_id).value)


async def test_run_subagent_inherits_parent_workspace(monkeypatch, tmp_path):
    from ziro.subagents import orchestrator
    from ziro.memory.scopes import agent_scope

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    config = _config(thread_id="parent")
    config["configurable"]["workspace"] = str(tmp_path)
    await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []}, config=config,
        spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    child = fake.calls[0][1]["configurable"]
    assert child["workspace"] == str(tmp_path)
    assert agent_scope(child).workspace == str(tmp_path)


async def test_run_subagent_child_state_is_empty(monkeypatch):
    """The child starts with ONLY the task as a HumanMessage — no parent history."""
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    await orchestrator.run_subagent(
        "researcher", "isolated task",
        state={"subagent_runs": [], "messages": [HumanMessage(content="parent secret")]},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    child_state, _ = fake.calls[0]
    assert len(child_state["messages"]) == 1
    assert child_state["messages"][0].content == "isolated task"


async def test_depth_limit_blocks_too_deep_spawn(monkeypatch):
    """At depth == max_depth, no child graph is compiled and status is depth_blocked."""
    from ziro.subagents import orchestrator

    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        return _FakeChildGraph()

    monkeypatch.setattr(orchestrator, "get_child_graph", _boom)

    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(depth=1), spawn_ctx=_spawn_ctx(), policy=_policy(max_depth=1),
    )
    assert result.status == "depth_blocked"
    assert called["n"] == 0  # no compile/invoke happened


async def test_spawn_cap_rejects_when_budget_exhausted(monkeypatch):
    from ziro.subagents import orchestrator

    called = {"n": 0}
    monkeypatch.setattr(
        orchestrator, "get_child_graph",
        lambda *a, **k: (called.__setitem__("n", called["n"] + 1), _FakeChildGraph())[1],
    )

    runs = [{"run_id": f"r{i}", "agent_id": "researcher", "status": "completed", "summary": "x"}
            for i in range(2)]
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": runs},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(max_spawns_per_thread=2),
    )
    assert result.status == "cap"
    assert called["n"] == 0


async def test_disabled_policy_refuses(monkeypatch):
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _FakeChildGraph())
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(enabled=False),
    )
    assert result.status == "depth_blocked"


async def test_denylisted_child_denied(monkeypatch):
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _FakeChildGraph())
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(denylist=["researcher"]),
    )
    assert result.status == "denied"


async def test_allowed_children_allowlist_enforced(monkeypatch):
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _FakeChildGraph())
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(allowed_children=["someone_else"]),
    )
    assert result.status == "denied"


async def test_denied_child_names_the_children_that_are_allowed(monkeypatch):
    # Live eval: the parent guessed 'solver' (a top-level agent, not an allowed
    # child), got a bare denial, and did the work itself instead of re-delegating.
    from ziro.subagents import orchestrator

    result = await orchestrator.run_subagent(
        "solver", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(allowed_children=["scout", "summarizer"]),
    )
    assert result.status == "denied"
    assert "Children you can spawn: scout, summarizer" in result.summary


async def test_recursion_error_surfaces_as_status(monkeypatch):
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph(raise_recursion=True)
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert result.status == "recursion"


async def test_child_exception_surfaces_as_error(monkeypatch):
    from ziro.subagents import orchestrator

    class _Boom(_FakeChildGraph):
        async def ainvoke(self, state, config, **_kw):
            raise RuntimeError("kaboom")

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _Boom())
    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert result.status == "error"
    assert "kaboom" in (result.error or "")


# ---------------------------------------------------------------------------
# Graph cache
# ---------------------------------------------------------------------------

def test_graph_cache_reuses_compiled_graph(monkeypatch):
    from ziro.subagents import orchestrator

    orchestrator.reset_subagent_cache()
    build_calls = {"n": 0}

    def _fake_build(*a, **k):
        build_calls["n"] += 1
        return _FakeChildGraph()

    monkeypatch.setattr(orchestrator, "build_graph", _fake_build)
    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())

    ctx = _spawn_ctx()
    rights = {"rag:search_rag"}
    g1 = orchestrator.get_child_graph("researcher", rights, store=ctx.store,
                                      checkpointer=ctx.checkpointer, registry=ctx.registry,
                                      provider="openrouter", model="test/model")
    g2 = orchestrator.get_child_graph("researcher", rights, store=ctx.store,
                                      checkpointer=ctx.checkpointer, registry=ctx.registry,
                                      provider="openrouter", model="test/model")
    assert g1 is g2
    assert build_calls["n"] == 1


def test_graph_cache_distinct_for_different_rights(monkeypatch):
    from ziro.subagents import orchestrator

    orchestrator.reset_subagent_cache()
    build_calls = {"n": 0}
    monkeypatch.setattr(
        orchestrator, "build_graph",
        lambda *a, **k: (build_calls.__setitem__("n", build_calls["n"] + 1), _FakeChildGraph())[1],
    )
    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())

    ctx = _spawn_ctx()
    orchestrator.get_child_graph("researcher", {"rag:search_rag"}, store=ctx.store,
                                 checkpointer=ctx.checkpointer, registry=ctx.registry,
                                 provider="openrouter", model="test/model")
    orchestrator.get_child_graph("researcher", {"rag:search_rag", "memory:save_memory"}, store=ctx.store,
                                 checkpointer=ctx.checkpointer, registry=ctx.registry,
                                 provider="openrouter", model="test/model")
    assert build_calls["n"] == 2


def test_graph_cache_distinct_for_different_model(monkeypatch):
    """A different failover candidate (same rights, different model) must NOT
    reuse a cached compile — cache key includes (provider, model)."""
    from ziro.subagents import orchestrator

    orchestrator.reset_subagent_cache()
    build_calls = {"n": 0}
    monkeypatch.setattr(
        orchestrator, "build_graph",
        lambda *a, **k: (build_calls.__setitem__("n", build_calls["n"] + 1), _FakeChildGraph())[1],
    )
    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())

    ctx = _spawn_ctx()
    rights = {"rag:search_rag"}
    orchestrator.get_child_graph("researcher", rights, store=ctx.store,
                                 checkpointer=ctx.checkpointer, registry=ctx.registry,
                                 provider="openrouter", model="model/a")
    orchestrator.get_child_graph("researcher", rights, store=ctx.store,
                                 checkpointer=ctx.checkpointer, registry=ctx.registry,
                                 provider="openrouter", model="model/b")
    assert build_calls["n"] == 2


# ---------------------------------------------------------------------------
# Transcript persistence + on-demand read
# ---------------------------------------------------------------------------

async def test_transcript_persisted_and_not_auto_injected(monkeypatch):
    from ziro.subagents import orchestrator

    store = InMemoryStore()
    fake = _FakeChildGraph(reply="the answer")
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    result = await orchestrator.run_subagent(
        "researcher", "q", state={"subagent_runs": []},
        config=_config(thread_id="P"), spawn_ctx=_spawn_ctx(store=store), policy=_policy(),
    )
    # transcript lives in the store, keyed by run_id
    item = store.get(("subagent_runs", "P"), result.run_id)
    assert item is not None
    assert "the answer" in str(item.value)


def test_load_transcript_respects_cap():
    from ziro.subagents.orchestrator import load_transcript

    store = InMemoryStore()
    long_text = "x" * 5000
    store.put(("subagent_runs", "P"), "P::sub::researcher::1", {"transcript": long_text})
    out = load_transcript(store, _config(thread_id="P"), "P::sub::researcher::1", max_chars=100)
    assert len(out) <= 200  # cap applied (+ small overhead allowed)


# ---------------------------------------------------------------------------
# spawn_subagent tool: returns child result as a ToolMessage via Command
# ---------------------------------------------------------------------------

async def test_spawn_subagent_tool_returns_toolmessage(monkeypatch):
    from ziro.subagents import orchestrator, tool as subtool
    from ziro.subagents.models import SubagentRunResult

    async def _fake_run(agent_id, task, **k):
        return SubagentRunResult(run_id="P::sub::researcher::1", agent_id=agent_id,
                                 status="completed", summary="Paris.")

    # spawn_subagent now routes every child through start_background_subagent,
    # which resolves run_subagent from the orchestrator module at call time
    # (not from tool.py's own namespace, which no longer imports it).
    monkeypatch.setattr(orchestrator, "run_subagent", _fake_run)

    tools = subtool.make_subagent_tools(_spawn_ctx(), _policy())
    spawn = next(t for t in tools if t.name == "spawn_subagent")
    cmd = await spawn.ainvoke({
        "name": "spawn_subagent",
        "type": "tool_call",
        "id": "call-1",
        "args": {
            "agent_id": "researcher",
            "task": "what is the capital of France?",
            "state": {"subagent_runs": []},
            "config": _config(),
        },
    })
    assert isinstance(cmd, Command)
    msgs = cmd.update["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], ToolMessage)
    assert "Paris" in msgs[0].content
    # subagent_runs ref recorded for the cap/dedup channel
    refs = cmd.update["subagent_runs"]
    assert refs[0]["run_id"] == "P::sub::researcher::1"


# ---------------------------------------------------------------------------
# Parallel fan-out (flagged)
# ---------------------------------------------------------------------------

async def test_dispatch_refuses_when_parallel_disabled(monkeypatch):
    from ziro.subagents import tool as subtool

    tools = subtool.make_subagent_tools(_spawn_ctx(), _policy(enable_parallel=False))
    dispatch = next(t for t in tools if t.name == "dispatch_subagents")
    cmd = await dispatch.ainvoke({
        "name": "dispatch_subagents",
        "type": "tool_call",
        "id": "c1",
        "args": {
            "tasks": [{"agent_id": "researcher", "task": "a"}],
            "state": {"subagent_runs": []},
            "config": _config(),
        },
    })
    assert isinstance(cmd, Command)
    assert "disabled" in cmd.update["messages"][0].content.lower()


async def test_run_subagents_parallel_gather(monkeypatch):
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph(reply="ok")
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    results = await orchestrator.run_subagents(
        [{"agent_id": "researcher", "task": "a"}, {"agent_id": "researcher", "task": "b"}],
        state={"subagent_runs": []}, config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(enable_parallel=True, max_parallel=2),
    )
    assert len(results) == 2
    assert all(r.status == "completed" for r in results)


async def test_run_subagents_executes_concurrently(monkeypatch):
    """Children genuinely OVERLAP in time (not run one-after-another).

    Tracks live concurrency: each stubbed child holds its slot briefly while
    siblings start. Peak observed concurrency >= 2 proves real fan-out — this
    assertion would fail (peak == 1) if run_subagents awaited children serially.
    """
    from ziro.subagents import orchestrator
    from ziro.subagents.models import SubagentRunResult

    active = 0
    peak = 0

    async def _tracked(agent_id, task, *, state, config, spawn_ctx, policy):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.05)  # hold the slot so siblings overlap
        finally:
            active -= 1
        return SubagentRunResult(
            run_id=f"r-{task}", agent_id=agent_id, status="completed", summary="ok"
        )

    monkeypatch.setattr(orchestrator, "run_subagent", _tracked)

    results = await orchestrator.run_subagents(
        [{"agent_id": "researcher", "task": t} for t in ("a", "b", "c")],
        state={"subagent_runs": []}, config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(enable_parallel=True, max_parallel=3),
    )
    assert len(results) == 3
    assert peak >= 2


async def test_run_subagents_respects_max_parallel_cap(monkeypatch):
    """The semaphore bounds live concurrency at ``max_parallel``.

    Four children, ``max_parallel=2`` → peak concurrency is exactly 2, never 4.
    """
    from ziro.subagents import orchestrator
    from ziro.subagents.models import SubagentRunResult

    active = 0
    peak = 0

    async def _tracked(agent_id, task, *, state, config, spawn_ctx, policy):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.02)
        finally:
            active -= 1
        return SubagentRunResult(
            run_id=f"r-{task}", agent_id=agent_id, status="completed", summary="ok"
        )

    monkeypatch.setattr(orchestrator, "run_subagent", _tracked)

    results = await orchestrator.run_subagents(
        [{"agent_id": "researcher", "task": t} for t in ("a", "b", "c", "d")],
        state={"subagent_runs": []}, config=_config(), spawn_ctx=_spawn_ctx(),
        policy=_policy(enable_parallel=True, max_parallel=2),
    )
    assert len(results) == 4
    assert peak == 2


# ---------------------------------------------------------------------------
# Handoff extraction
# ---------------------------------------------------------------------------

def test_extract_handoff_prefers_handoff_block():
    from ziro.subagents.orchestrator import _extract_handoff

    msg = AIMessage(content="thinking...\nHANDOFF: The capital is Paris.")
    summary, _ = _extract_handoff([HumanMessage(content="task"), msg])
    assert summary == "The capital is Paris."


def test_extract_handoff_falls_back_to_text():
    from ziro.subagents.orchestrator import _extract_handoff

    msg = AIMessage(content="Just the plain final answer.")
    summary, _ = _extract_handoff([HumanMessage(content="task"), msg])
    assert summary == "Just the plain final answer."


def test_extract_handoff_never_empty():
    from ziro.subagents.orchestrator import _extract_handoff

    msg = AIMessage(content="")
    summary, _ = _extract_handoff([HumanMessage(content="task"), msg])
    assert summary.strip() != ""
    assert _extract_handoff([])[0].strip() != ""


def test_persist_transcript_records_model_fallback_reason():
    # A background child whose model returned nothing got a canned reply and no
    # visible cause; the transcript must carry the provider's reason.
    from ziro.subagents.orchestrator import _persist_transcript

    class Store:
        def put(self, ns, key, value):
            self.value = value

    store = Store()
    msgs = [
        HumanMessage(content="Summarize notes.md"),
        AIMessage(content="I encountered an error processing your request.",
                  response_metadata={"ziro_fallback": {"finish_reason": "error", "error": "upstream 502"}}),
    ]
    _persist_transcript(store, "parent", "parent::sub::summarizer::1", "summarizer", msgs)
    assert "[model fallback: {'finish_reason': 'error', 'error': 'upstream 502'}]" in store.value["transcript"]


def test_persist_transcript_omits_context_messages():
    from ziro.context.render import context_message
    from ziro.subagents.orchestrator import _persist_transcript

    class Store:
        def put(self, ns, key, value):
            self.value = value

    store = Store()
    _persist_transcript(store, "parent", "run", "child", [
        HumanMessage("question"), context_message("## Memory\nSECRET", "full"), AIMessage("answer"),
    ])
    transcript = store.value["transcript"]
    assert "SECRET" not in transcript
    assert "[human] question" in transcript and "[ai] answer" in transcript


def test_extract_handoff_keeps_answer_written_before_closer():
    # Live eval regression: the child put its summary beside a tool call, then
    # closed with a line that only points back at it. The parent must get the
    # summary, not just the closer.
    from ziro.subagents.orchestrator import _extract_handoff

    msgs = [
        HumanMessage(content="Summarize notes.md"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "notes.md"}, "id": "c1"}]),
        ToolMessage(content="...codename BLUEHERON...", tool_call_id="c1"),
        AIMessage(content="Summary: launch in November, codename BLUEHERON.",
                  tool_calls=[{"name": "update_todo", "args": {}, "id": "c2"}]),
        ToolMessage(content="ok", tool_call_id="c2"),
        AIMessage(content="The summary above covers the main points."),
    ]
    summary, _ = _extract_handoff(msgs)
    assert "BLUEHERON" in summary


# ---------------------------------------------------------------------------
# Bootstrap registration (late-bound SpawnContext)
# ---------------------------------------------------------------------------

def test_bootstrap_registers_spawn_subagent():
    from ziro.tools.bootstrap import build_local_registry, register_subagent_tools
    from ziro.core.agent_profiles import get_agent_profile

    store = InMemoryStore()
    profile = get_agent_profile("default")
    registry = build_local_registry(store, profile=profile)
    ctx = _spawn_ctx(store)
    register_subagent_tools(registry, ctx, profile)
    qnames = {d.qualified_name for d in registry.all_descriptors()}
    assert "subagent:spawn_subagent" in qnames
async def test_run_subagent_copies_plugins_headless(monkeypatch):
    from ziro.subagents import orchestrator

    for parent, expected in ((False, False), (None, True)):
        fake = _FakeChildGraph()
        monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
        config = _config(thread_id="parent")
        if parent is not None:
            config["configurable"]["plugins_headless"] = parent
        await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []}, config=config,
                                        spawn_ctx=_spawn_ctx(), policy=_policy())
        assert fake.calls[0][1]["configurable"]["plugins_headless"] is expected


async def test_turn_exclude_tools_narrow_child_rights_and_descend(monkeypatch):
    """D87: a `#` run's disallowed-tools cannot be bypassed by spawning: the child
    never holds the excluded tool, carries the exclusion, and so do its descendants."""
    from ziro.subagents import orchestrator

    seen: list = []
    fake = _FakeChildGraph()

    def _spy(agent_id, rights, *a, **k):
        seen.append(set(rights))
        return fake

    monkeypatch.setattr(orchestrator, "get_child_graph", _spy)
    ctx = _spawn_ctx()
    ctx.registry = _registry_with("rag:search_skills", "rag:search_rag")
    state = {"subagent_runs": [], "active_tools": ["rag:search_skills", "rag:search_rag"]}
    cfg = _config(thread_id="parent", turn_exclude_tools=["rag:search_skills"])
    await orchestrator.run_subagent("researcher", "t", state=state, config=cfg, spawn_ctx=ctx, policy=_policy(max_depth=2))
    assert seen[0] == {"rag:search_rag"}
    child_cfg = fake.calls[0][1]
    assert child_cfg["configurable"]["turn_exclude_tools"] == ["rag:search_skills"]
    # grandchild: spawned from the child's own config, still excluded
    await orchestrator.run_subagent(
        "researcher", "t", state=state, config=child_cfg, spawn_ctx=ctx, policy=_policy(max_depth=2)
    )
    assert seen[1] == {"rag:search_rag"}
    assert fake.calls[1][1]["configurable"]["turn_exclude_tools"] == ["rag:search_skills"]


async def test_no_turn_exclusion_leaves_child_rights_and_config_alone(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda agent_id, rights, *a, **k: (seen.append(set(rights)), fake)[1])
    ctx = _spawn_ctx()
    ctx.registry = _registry_with("rag:search_skills", "rag:search_rag")
    state = {"subagent_runs": [], "active_tools": ["rag:search_skills", "rag:search_rag"]}
    await orchestrator.run_subagent("researcher", "t", state=state, config=_config(thread_id="p"), spawn_ctx=ctx, policy=_policy())
    assert seen[0] == {"rag:search_skills", "rag:search_rag"}
    assert "turn_exclude_tools" not in fake.calls[0][1]["configurable"]


_switch_seen: list = []


def _switch_hook(ctx):
    from ziro.hooks.models import HookDecision

    _switch_seen.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context="failed over")


async def test_failover_fires_post_model_switch_with_source_auto(monkeypatch):
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec
    from ziro.hooks.registry import pop_pending_context
    from ziro.subagents import orchestrator

    class _FailFirst(_FakeChildGraph):
        n = 0

        async def ainvoke(self, state, config, **_kw):
            type(self).n += 1
            if type(self).n == 1:
                raise RuntimeError("first model down")
            return await super().ainvoke(state, config)

    _switch_seen.clear()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _FailFirst())
    monkeypatch.setattr(orchestrator, "resolve_subagent_run_config", lambda *a, **k: (["m/a", "m/b"], None))
    ctx = _spawn_ctx()
    ctx.runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="s", event=HookEvent.post_model_switch, python=f"{__name__}:_switch_hook")])))
    res = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []}, config=_config(), spawn_ctx=ctx, policy=_policy())
    assert res.status == "completed"
    assert [(e, d["source"], d["from_model"], d["to_model"]) for e, d in _switch_seen] == [
        ("post_model_switch", "auto", "m/a", "m/b")]
    assert pop_pending_context("parent-1") == "failed over"
