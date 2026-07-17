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
