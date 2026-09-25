"""Tests for the PLAN_APPROVAL interrupt + exit_plan_mode tool (Task 4 of Modes).

exit_plan_mode is the plan-gate escape hatch: while a thread is in a
plan_gate mode (e.g. "plan"), the LLM calls exit_plan_mode(plan) to present its
plan for human approval before switching to the mode's exec_mode. Registered
only for agents whose ModesConfig has a plan-gate mode (ziro/tools/bootstrap.py).
"""

from __future__ import annotations

from ziro.modes.models import ModeSpec, ModesConfig


# --------------------------------------------------------------------------- #
# InterruptKind / request_plan_approval
# --------------------------------------------------------------------------- #
def test_plan_approval_kind():
    from ziro.graph.interrupts import InterruptKind, request_plan_approval

    assert InterruptKind.PLAN_APPROVAL.value == "plan_approval"
    assert callable(request_plan_approval)


def test_request_plan_approval_raises_expected_payload(monkeypatch):
    captured = {}

    def fake_interrupt(payload):
        captured.update(payload)
        return {"action": "approve", "source": "human"}

    monkeypatch.setattr("ziro.graph.interrupts.interrupt", fake_interrupt)
    from ziro.graph.interrupts import request_plan_approval

    resp = request_plan_approval("do the thing")
    assert captured["kind"] == "plan_approval"
    assert captured["payload"]["plan"] == "do the thing"
    assert captured["options"] == ["approve", "reject"]
    assert captured["default_action"] == "reject"
    assert resp.action == "approve"


def test_render_non_interactive_fails_closed_to_reject():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, render_non_interactive

    req = InterruptRequest(
        kind=InterruptKind.PLAN_APPROVAL,
        reason="Approve plan",
        payload={"plan": "p"},
        options=["approve", "reject"],
        default_action="reject",
    )
    resp = render_non_interactive(req)
    assert resp.action == "reject"


# --------------------------------------------------------------------------- #
# make_mode_tools / exit_plan_mode — unit
# --------------------------------------------------------------------------- #
def test_exit_plan_mode_noop_when_not_plan_gate(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    from ziro.modes.tools import make_mode_tools

    tool = {t.name: t for t in make_mode_tools()}["exit_plan_mode"]
    out = tool.invoke({"plan": "p"}, config={"configurable": {"thread_id": "t1"}})
    assert "Plan mode" in str(out)  # guard message (t1 has no plan-gate mode active)


def test_exit_plan_mode_approve_switches_thread_mode(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "approve", "source": "human"},
    )

    from ziro.modes.tools import make_mode_tools

    mc = ModesConfig(
        enabled=True,
        modes=[
            ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="auto"),
            ModeSpec(name="auto", preset="auto"),
        ],
    )
    tool = {t.name: t for t in make_mode_tools(mc)}["exit_plan_mode"]
    out = tool.invoke({"plan": "do X"}, config={"configurable": {"thread_id": "t1"}})
    assert "approved" in str(out).lower()
    assert "do X" in str(out)
    assert ti.thread_mode("t1") == "auto"


def test_exit_plan_mode_persists_approved_plan(monkeypatch, tmp_path):
    """Approved plans land under ~/.ziro/projects/<key>/plans/ as
    <timestamp>-<slug(title)>.md; the title comes from the first heading."""
    import ziro.state.threads_index as ti

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "approve", "source": "human"},
    )

    from ziro.modes.tools import make_mode_tools

    mc = ModesConfig(
        enabled=True,
        modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="auto")],
    )
    tool = {t.name: t for t in make_mode_tools(mc)}["exit_plan_mode"]
    plan = "# Ship the thing\n\n1. do X\n2. do Y\n"
    out = str(tool.invoke({"plan": plan}, config={"configurable": {"thread_id": "t1"}}))

    from ziro.core.paths import resolve_project_dir

    files = list((resolve_project_dir() / "plans").glob("*.md"))
    assert len(files) == 1
    assert files[0].name.endswith("-ship-the-thing.md")
    assert files[0].read_text("utf-8") == plan
    assert str(files[0]) in out


def test_exit_plan_mode_saves_under_turn_workspace(monkeypatch, tmp_path):
    """A turn's ``configurable.workspace`` picks the project, not the process cwd."""
    import ziro.state.threads_index as ti

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "approve", "source": "human"},
    )

    from ziro.modes.tools import make_mode_tools

    mc = ModesConfig(
        enabled=True,
        modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="auto")],
    )
    tool = {t.name: t for t in make_mode_tools(mc)}["exit_plan_mode"]
    other = tmp_path / "other"
    other.mkdir()
    cfg = {"configurable": {"thread_id": "t1", "workspace": str(other)}}
    tool.invoke({"plan": "# P\n"}, config=cfg)

    from ziro.core.paths import resolve_project_dir

    assert len(list((resolve_project_dir(other) / "plans").glob("*.md"))) == 1
    assert not (resolve_project_dir() / "plans").exists()


def test_exit_plan_mode_rejected_plan_not_persisted(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "reject", "source": "human"},
    )

    from ziro.modes.tools import make_mode_tools

    mc = ModesConfig(
        enabled=True,
        modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="auto")],
    )
    tool = {t.name: t for t in make_mode_tools(mc)}["exit_plan_mode"]
    tool.invoke({"plan": "# nope\n"}, config={"configurable": {"thread_id": "t1"}})

    from ziro.core.paths import resolve_project_dir

    assert not (resolve_project_dir() / "plans").exists()


def test_exit_plan_mode_reject_keeps_plan_mode(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "reject", "source": "human"},
    )

    from ziro.modes.tools import make_mode_tools

    mc = ModesConfig(
        enabled=True,
        modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="auto")],
    )
    tool = {t.name: t for t in make_mode_tools(mc)}["exit_plan_mode"]
    out = tool.invoke({"plan": "do X"}, config={"configurable": {"thread_id": "t1"}})
    assert "reject" in str(out).lower()
    assert ti.thread_mode("t1") == "plan"  # unchanged


# --------------------------------------------------------------------------- #
# bootstrap registration — gated by ModesConfig.has_plan_gate()
# --------------------------------------------------------------------------- #
def test_bootstrap_registers_exit_plan_mode_for_plan_gate_agent(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap
    from ziro.core.agent_profiles import get_agent_profile

    registry = bootstrap.build_local_registry(InMemoryStore(), profile=get_agent_profile("default"))
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "mode:exit_plan_mode" in names


def test_bootstrap_skips_exit_plan_mode_without_plan_gate(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(bootstrap, "load_modes_config", lambda: ModesConfig(enabled=False))
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "mode:exit_plan_mode" not in names


def test_bootstrap_skips_exit_plan_mode_when_disabled_even_with_plan_gate_entry(monkeypatch):
    """Defense in depth: a plan_gate mode entry in a *disabled* ModesConfig must
    not register the tool (resolve_spec already returns passthrough when
    disabled, so the tool would be a dead escape hatch)."""
    from langgraph.store.memory import InMemoryStore

    from ziro.core.agent_profiles import get_agent_profile
    from ziro.tools.bootstrap import build_local_registry

    profile = get_agent_profile("default")
    monkeypatch.setattr(
        profile,
        "load_modes_config",
        lambda: ModesConfig(
            enabled=False,
            modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True)],
        ),
    )
    registry = build_local_registry(InMemoryStore(), profile=profile)
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "mode:exit_plan_mode" not in names


# --------------------------------------------------------------------------- #
# graph.py — exit_plan_mode must be CORE (always bound), not deferred: it is
# the only escape hatch out of a plan-gate mode, where all mutating tools
# (including load_tools' discovery cousins) may be gated/denied.
# --------------------------------------------------------------------------- #
async def test_exit_plan_mode_is_bound_as_core_tool_for_default_agent(monkeypatch):
    from unittest.mock import MagicMock

    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    import ziro.graph.graph as graph_mod
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    monkeypatch.setattr(graph_mod, "_schedule_skills_reindex", lambda: None)

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")

    profile = get_agent_profile("default")  # ships a "plan" mode with plan_gate=True
    store = InMemoryStore()
    registry = build_local_registry(store, profile=profile)
    graph = graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)

    cfg = {"configurable": {"thread_id": "t-core", "user_id": "u", "agent_id": "default"}}
    await graph.ainvoke({"messages": [HumanMessage(content="hi")]}, cfg)

    bound = llm.bind_tools.call_args[0][0]
    assert any(getattr(t, "name", "") == "exit_plan_mode" for t in bound), (
        "exit_plan_mode must be bound every turn (core), not deferred behind "
        "search_tools/load_tools"
    )
