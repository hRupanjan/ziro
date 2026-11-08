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


from ziro.permissions.models import PermissionPolicy
from ziro.permissions.mode import apply_mode, resolve_mode, resolve_spec

MUT = ("fs_write:*", "shell:*")
def _ap(spec, q, pol=None, tg=None, dg=None, source="local"):
    return apply_mode(pol or PermissionPolicy(), spec, q, source, set(tg or []), set(dg or []), MUT)

def test_passthrough_equals_evaluate():
    from ziro.permissions.policy import evaluate
    pol = PermissionPolicy(ask=["webfetch:*"])
    s = ModeSpec(name="normal", preset="passthrough")
    for q in ("fs_write:write_file","shell:run_shell","webfetch:web_fetch","rag:search_rag"):
        assert _ap(s, q, pol).action == evaluate(pol, q, "local", set(), set()).action

def test_readonly_denies_mutating_above_grants():
    s = ModeSpec(name="plan", preset="readonly")
    assert _ap(s, "fs_write:write_file", tg=["fs_write:write_file"]).action == "deny"
    assert _ap(s, "rag:search_rag").action == "allow"

def test_confirm_escalates_allowed_mutating():
    s = ModeSpec(name="ask", preset="confirm")
    assert _ap(s, "shell:run_shell").action == "ask" or _ap(s, "shell:run_shell").action == "deny"
    # shell:* is dangerous_default_deny by default → base deny; use fs_write for the clean allow→ask:
    assert _ap(s, "fs_write:write_file").action == "ask"

def test_auto_allows_mutating_keeps_explicit_deny():
    s = ModeSpec(name="auto", preset="auto")
    assert _ap(s, "shell:run_shell").action == "allow"           # lifts dangerous default-deny
    pol = PermissionPolicy(deny=["fs_write:*"])
    assert _ap(s, "fs_write:write_file", pol).action == "deny"    # explicit deny kept

def test_custom_globs_overlay():
    s = ModeSpec(name="safe", preset="passthrough", ask=["mcp:*"], deny=["shell:*"], allow=["rag:*"])
    assert _ap(s, "mcp:tool", source="mcp").action == "ask"
    assert _ap(s, "shell:run_shell").action == "deny"

def test_resolve_spec_disabled_and_subagent(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    cfg = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])
    assert resolve_spec({"configurable": {"thread_id": "t1"}}, cfg).preset == "readonly"
    # subagent → passthrough regardless
    assert resolve_spec({"configurable": {"thread_id": "t1", "scoped_skills": ["x"]}}, cfg).preset == "passthrough"
    # disabled config → passthrough
    assert resolve_spec({"configurable": {"thread_id": "t1"}}, ModesConfig(enabled=False)).preset == "passthrough"

def test_custom_deny_beats_grants():
    s = ModeSpec(name="safe", preset="passthrough", deny=["shell:*"])
    assert _ap(s, "shell:run_shell", tg=["shell:run_shell"]).action == "deny"

def test_custom_allow_lifts_base_ask():
    s = ModeSpec(name="safe", preset="passthrough", allow=["webfetch:*"])
    pol = PermissionPolicy(ask=["webfetch:*"])
    assert _ap(s, "webfetch:web_fetch", pol).action == "allow"

def test_resolve_mode_explicit_config_wins(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    ti.set_thread_mode("t1", "plan")
    assert resolve_mode({"configurable": {"mode": "auto", "thread_id": "t1"}}) == "auto"


# --------------------------------------------------------------------------- #
# Task 6 — system-prompt mode note (spec §5).
# --------------------------------------------------------------------------- #


def test_shipped_plan_mode_note_mentions_plan_mode():
    from ziro.core.agent_profiles import get_agent_profile

    note = get_agent_profile("default").load_modes_config().by_name("plan").note
    assert "PLAN MODE" in note


def test_resolve_spec_passthrough_and_disabled_have_empty_note():
    assert resolve_spec(None, None).note == ""
    disabled = ModesConfig(enabled=False, modes=[ModeSpec(name="plan", note="PLAN MODE: x")])
    assert resolve_spec({"configurable": {}}, disabled).note == ""


async def test_make_agent_node_injects_active_mode_note():
    from ziro.context.providers import ModeProvider
    from ziro.context.types import TurnContext
    cfg = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly", note="PLAN MODE: read-only.")])
    turn = TurnContext(config={"configurable": {"mode": "plan"}}, profile=object(), user_message="hello", todos=[])
    result = await ModeProvider(cfg).snapshot(turn)
    assert result is not None and "PLAN MODE: read-only." in result.text


async def test_make_agent_node_subagent_config_never_gets_mode_note():
    from ziro.context.providers import ModeProvider
    from ziro.context.types import TurnContext
    cfg = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly", note="PLAN MODE: read-only.")])
    turn = TurnContext(config={"configurable": {"mode": "plan", "subagent_depth": 1}}, profile=object(), user_message="hello", todos=[])
    assert await ModeProvider(cfg).snapshot(turn) is None


def test_unset_thread_resolves_to_the_agents_default_mode(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    cfg = ModesConfig(enabled=True, default="live",
                      modes=[ModeSpec(name="live", preset="readonly"), ModeSpec(name="normal")])
    conf = {"configurable": {"thread_id": "fresh"}}
    assert resolve_spec(conf, cfg).name == "live"
    ti.set_thread_mode("fresh", "normal")  # a stored mode still wins
    assert resolve_spec(conf, cfg).name == "normal"
    # no modes / disabled: still "normal", no behaviour change
    assert resolve_mode({"configurable": {"thread_id": "other"}}) == "normal"
    assert cfg.model_copy(update={"enabled": False}).start_name() == "normal"
