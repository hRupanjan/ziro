import asyncio

from langchain_core.messages import AIMessage

from tests.test_permissions import _Registry, _spy_tool


def test_gate_denies_write_in_plan(monkeypatch, tmp_path):
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    from ziro.permissions.mode import apply_mode, resolve_spec
    from ziro.permissions.models import PermissionPolicy
    from ziro.modes.models import ModeSpec, ModesConfig
    mc = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])
    spec = resolve_spec({"configurable": {"thread_id": "t1"}}, mc)
    assert apply_mode(PermissionPolicy(), spec, "fs_write:write_file", "local",
                      set(), set(), mc.mutating_globs).action == "deny"


def test_subagent_stays_passthrough_even_with_empty_scoped_skills(monkeypatch, tmp_path):
    """An UNSCOPED subagent sets configurable['scoped_skills'] = [] (falsy but
    present). resolve_spec must key on presence of the field, not truthiness —
    otherwise an empty-list child slips the subagent guard and inherits the
    thread's real mode (here 'plan', which would deny a mutating call)."""
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    from ziro.permissions.mode import resolve_spec
    from ziro.modes.models import ModeSpec, ModesConfig
    mc = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])
    spec = resolve_spec({"configurable": {"thread_id": "t1", "scoped_skills": []}}, mc)
    assert spec.preset == "passthrough"


def test_node_gate_denies_fs_write_in_plan_mode(monkeypatch, tmp_path):
    """Smallest real drive of make_dynamic_tool_node with modes_config wired in:
    a thread in 'plan' (readonly) mode must deny a fs_write call end to end,
    reusing test_permissions.py's node harness (_Registry/_spy_tool)."""
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")

    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    from ziro.modes.models import ModeSpec, ModesConfig

    rec: dict = {}
    tool = _spy_tool("write_file", rec)
    reg = _Registry("fs_write:write_file", tool, source="local")
    mc = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])
    node = make_dynamic_tool_node(
        [], [], reg, permission_policy=PermissionPolicy(), modes_config=mc,
    )

    ai = AIMessage(content="", tool_calls=[{"name": "fs_write:write_file", "args": {}, "id": "1"}])
    out = asyncio.run(node(
        {"messages": [ai], "active_tools": ["fs_write:write_file"]},
        {"configurable": {"user_id": "u", "agent_id": "researcher", "thread_id": "t1"}},
    ))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert "ran" not in rec
    assert msgs[0].status == "error"
