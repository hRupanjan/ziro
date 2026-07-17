from ziro.modes.models import ModeSpec, ModesConfig


def test_modesconfig_helpers():
    c = ModesConfig(enabled=True, default="normal", modes=[
        ModeSpec(name="normal", preset="passthrough"),
        ModeSpec(name="plan", preset="readonly", plan_gate=True),
        ModeSpec(name="auto", preset="auto"),
    ])
    assert c.by_name("plan").preset == "readonly"
    assert c.by_name("nope") is None
    assert c.default_name() == "normal"
    assert c.next_name("normal") == "plan"
    assert c.next_name("auto") == "normal"          # wraps
    assert c.next_name("gone") == "normal"          # unknown → default
    assert c.has_plan_gate() is True


def test_default_name_falls_back_to_first_then_normal():
    assert ModesConfig(enabled=True, modes=[ModeSpec(name="x")]).default_name() == "x"
    assert ModesConfig().default_name() == "normal"  # empty → "normal"


def test_load_modes_config_missing_and_malformed(tmp_path):
    from ziro.core.config import load_modes_config
    assert load_modes_config(tmp_path / "nope.yaml").enabled is False
    bad = tmp_path / "bad.yaml"; bad.write_text("modes: [ this is : not valid", encoding="utf-8")
    assert load_modes_config(bad).enabled is False


def test_shipped_default_agent_has_four_modes():
    from ziro.core.agent_profiles import get_agent_profile
    c = get_agent_profile("default").load_modes_config()
    assert c.enabled is True
    assert [m.name for m in c.modes] == ["normal", "plan", "auto", "ask"]
    assert c.by_name("plan").plan_gate is True


def test_researcher_is_mode_free():
    from ziro.core.agent_profiles import get_agent_profile
    assert get_agent_profile("researcher").load_modes_config().enabled is False


def test_thread_mode_roundtrip(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    assert ti.thread_mode("t1") == "normal"
    ti.set_thread_mode("t1", "plan"); assert ti.thread_mode("t1") == "plan"
    ti.set_thread_mode("sub::x", "auto"); assert ti.thread_mode("sub::x") == "normal"
