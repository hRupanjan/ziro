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
