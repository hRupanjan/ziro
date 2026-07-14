"""TurnRunner threads the plugin gate (plugin-config Task 5)."""
import asyncio

from ziro.spec import PluginConfig


class _FakeProfile:
    agent_id = "fake"
    name = "fake"
    description = ""
    provider = None
    model = None
    reasoning_effort = None
    enabled = True
    config_dir = None
    agent_md_path = None
    skills: list = []

    def __init__(self, gate):
        self._gate = gate

    def load_plugin_config(self):
        return self._gate

    def load_attachment_config(self):
        # switch_agent() stores this; a fake profile has no real attachment
        # policy to load, so any sentinel value that isn't a real config works.
        return None


def test_runner_resolves_the_gate_once_at_build(monkeypatch):
    from ziro.runtime import runner as R

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    prof = _FakeProfile(gate)
    calls = []
    orig = prof.load_plugin_config
    prof.load_plugin_config = lambda: (calls.append(1), orig())[1]  # type: ignore[method-assign]

    resolved = R._resolve_plugin_gate(prof)
    assert resolved == gate
    assert len(calls) == 1


def test_resolve_plugin_gate_tolerates_a_profile_without_the_method():
    """A third-party duck-typed profile predating this feature must not crash."""
    from ziro.runtime import runner as R

    class _Old:
        pass

    assert R._resolve_plugin_gate(_Old()) is None


def test_resolve_plugin_gate_fails_soft_on_a_raising_loader():
    from ziro.runtime import runner as R

    class _Broken:
        def load_plugin_config(self):
            raise RuntimeError("boom")

    assert R._resolve_plugin_gate(_Broken()) is None


def test_build_config_carries_the_gate(monkeypatch):
    from ziro.runtime.runner import TurnRunner

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    r = object.__new__(TurnRunner)  # bypass __init__ (no LLM/store needed)
    r.thread_id = "t1"
    r.user_id = "u"
    r.profile = _FakeProfile(gate)
    r.flavour = None
    r.active_provider = "openrouter"
    r.plugin_gate = gate

    cfg = TurnRunner._build_config(r)
    assert cfg["configurable"]["plugin_gate"] == gate
    # Existing keys untouched
    assert cfg["configurable"]["thread_id"] == "t1"
    assert cfg["configurable"]["flavour"] is None


def test_switch_agent_reresolves_the_gate(monkeypatch):
    """switch_agent() must re-resolve plugin_gate for the NEW profile, not keep
    the OLD agent's gate around. If the re-resolution line were ever deleted,
    this would silently retain the previous agent's policy — a cross-agent
    plugin-policy leak with no crash and no other failing test."""
    from ziro.runtime.runner import TurnRunner

    old_gate = PluginConfig(enabled=True, allow=("cc/a",))
    new_gate = PluginConfig(enabled=False)
    old_profile = _FakeProfile(old_gate)
    old_profile.agent_id = "old-agent"
    new_profile = _FakeProfile(new_gate)
    new_profile.agent_id = "new-agent"

    monkeypatch.setattr(
        "ziro.core.agent_profiles.get_agent_profile", lambda agent_id: new_profile
    )

    r = object.__new__(TurnRunner)  # bypass __init__ (no LLM/store/graph needed)
    r.profile = old_profile
    r.plugin_gate = old_gate
    r.flavour = None  # no flavour ⇒ _flavour_safe_agent_id is a no-op
    r.thread_id = "t1"
    r.model_override = None
    r.provider_override = None
    r.active_provider = "openrouter"
    r.active_model = "some-model"

    async def _no_rebuild() -> None:
        # Stub out the heavy real build (llm/registry/MCP/graph) — this test
        # isolates gate re-resolution, not the rebuild itself.
        return None

    r._rebuild = _no_rebuild  # type: ignore[method-assign]

    asyncio.run(r.switch_agent("new-agent"))

    assert r.profile is new_profile
    assert r.plugin_gate == new_gate
    assert r.plugin_gate != old_gate


def test_hooks_fold_honors_the_gate(monkeypatch):
    """A gate-denied plugin's hooks are never folded into HooksConfig."""
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [
        HookSpec(name="alpha:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/alpha"),
        HookSpec(name="beta:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/beta"),
    ]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)

    base = HooksConfig(hooks=[])
    out = _fold_plugin_hooks(base, PluginConfig(enabled=True, allow=("cc/alpha",)),
                             headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/alpha"]


def test_hooks_fold_master_off_folds_nothing(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: [
        HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")])
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), PluginConfig(enabled=False),
                             headless=False)
    assert out.hooks == []


def test_hooks_fold_no_gate_is_todays_behavior(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), None, headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/a"]


def test_hooks_fold_never_raises(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HooksConfig

    def _boom(**kw):
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", _boom)
    base = HooksConfig(hooks=[])
    assert _fold_plugin_hooks(base, None, headless=False) is base


def test_session_gate_reads_the_runner(monkeypatch):
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=True, allow=("cc/x",))

    class _S:
        pass

    s = _S()
    s.runner = type("R", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_prefers_a_direct_attribute():
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=False)
    s = type("S", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_is_none_when_absent():
    from app.commands.prompt_macros import _session_gate

    assert _session_gate(type("S", (), {})()) is None


def test_plugin_gate_denies():
    from app.commands.prompt_macros import plugin_gate_denies

    assert plugin_gate_denies("cc/x", PluginConfig(enabled=False)) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/y",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, deny=("cc/x",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/*",))) is False
    assert plugin_gate_denies("cc/x", None) is False


def _seed_active_plugin(plugin_id: str) -> None:
    """Install ``plugin_id`` into the (autouse-fixture-seeded, empty) plugin
    registry, with no thread override / no global-state entry — the default
    "installed → active" path ``effective_active_ids`` walks. Used so a
    gate-decline test proves the decline comes from the GATE, not from the
    plugin being absent/inactive (an absent plugin declines regardless of the
    gate, which is exactly the vacuous shape that let Finding 1 through)."""
    import ziro.plugins.discovery as disc
    from ziro.plugins.models import Plugin

    disc._REGISTRY.add(Plugin(id=plugin_id, name=plugin_id.rsplit("/", 1)[-1]))


def test_macro_declines_when_gate_denies(monkeypatch, capsys):
    """Non-vacuous version: ``cc/x`` is genuinely ACTIVE (installed, no thread
    override, default-on global state) — so this decline can only be coming
    from the gate itself, not from the plugin being unknown/inactive."""
    from rich.console import Console

    import ziro.plugins.discovery as disc
    from app.commands.prompt_macros import make_prompt_command

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda: {})

    cmd = make_prompt_command("x:go", "do $ARGUMENTS", "d", "cc/x")

    class _S:
        thread_id = "t1"
        plugin_gate = PluginConfig(enabled=False)
        pending_human = None

    s = _S()
    console = Console(record=True, width=100)
    cmd.handler(s, "args", console)
    assert s.pending_human is None  # no turn queued
    assert "not active" in console.export_text()


def test_macro_does_not_decline_when_gate_permits(monkeypatch):
    """Complementary case (same active-plugin setup as the test above, only the
    gate differs): a permissive gate must NOT decline — the macro queues its
    expanded turn. Together, these two prove the decline hinges on the gate,
    not on plugin-activation state — a test shaped this way would have caught
    Finding 1 (the REPL's silent-no-op gate)."""
    from rich.console import Console

    import ziro.plugins.discovery as disc
    from app.commands.prompt_macros import make_prompt_command

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda: {})

    cmd = make_prompt_command("x:go", "do $ARGUMENTS", "d", "cc/x")

    class _S:
        thread_id = "t1"
        plugin_gate = PluginConfig(enabled=True, allow=("cc/*",))
        pending_human = None

    s = _S()
    console = Console(record=True, width=100)
    cmd.handler(s, "args", console)
    assert s.pending_human is not None  # turn WAS queued
    assert s.pending_human.content == "do args"


# --- Finding 1 fix: ChatSession.plugin_gate ----------------------------------
# The REPL surface (app/commands/builtins.py's /plugins enable, and the macro
# seam above via _session_gate) previously read a `plugin_gate` attribute that
# ChatSession never had, so `_session_gate` fell through to permissive `None`
# for every REPL dispatch. These tests exercise a REAL ChatSession (not a
# hand-built fake with a `plugin_gate` attribute bolted on) so a regression that
# removes the resolution can't hide behind a too-generous test double.

def test_chat_session_post_init_resolves_plugin_gate():
    """Focused check (constraint 5): the real __post_init__, given a real
    ChatSession construction, populates `plugin_gate` from the profile — not a
    stand-in double's own attribute."""
    from app.commands.session import ChatSession

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )
    assert session.plugin_gate == gate


def test_chat_session_post_init_plugin_gate_none_when_profile_lacks_loader():
    """A profile predating plugin-config (no `load_plugin_config`) must not
    crash construction — `_resolve_plugin_gate` degrades to None (permissive,
    today's behavior)."""
    from app.commands.session import ChatSession

    class _OldProfile:
        agent_id = "old"

    session = ChatSession(
        user_id="u1", profile=_OldProfile(), thread_id="t1",
        store=None, checkpointer=None,
    )
    assert session.plugin_gate is None


class _SpyConsole:
    def __init__(self):
        self.lines: list[str] = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def test_repl_plugins_enable_refuses_a_gate_denied_plugin(monkeypatch):
    """Finding 3 (REPL end-to-end): a REAL ChatSession + a genuinely denying
    plugin_gate must make `/plugins enable` refuse — `set_thread_plugin` is
    never called and a refusal is printed. This is also the Finding-1 mutation
    test: without the `__post_init__`/`rebuild_for_agent` resolution, `session`
    has no `plugin_gate`, `_session_gate` falls back to permissive `None`, and
    this assertion fails."""
    import app.commands.builtins as b
    import ziro.plugins.discovery as disc
    import ziro.state.threads_index as ti
    from app.commands.session import ChatSession
    from ziro.plugins.models import Plugin

    disc._REGISTRY.add(Plugin(id="cc/x", name="x"))
    calls: list = []
    monkeypatch.setattr(ti, "set_thread_plugin", lambda *a, **k: calls.append(a))

    gate = PluginConfig(enabled=False)  # denies everything
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )
    assert session.plugin_gate == gate  # sanity: the real field is populated

    console = _SpyConsole()
    b._plugins(session, "enable cc/x", console)

    assert calls == []  # ENABLE refused: no thread override ever written
    assert any("denied" in line for line in console.lines)


def test_repl_plugins_disable_is_never_refused_even_under_a_denying_gate(monkeypatch):
    """Constraint 2 (REPL side): disable must NEVER be refused, even under a
    gate that denies everything — a user must never be stuck unable to turn a
    plugin off."""
    import app.commands.builtins as b
    import ziro.plugins.discovery as disc
    import ziro.state.threads_index as ti
    from app.commands.session import ChatSession
    from ziro.plugins.models import Plugin

    disc._REGISTRY.add(Plugin(id="cc/x", name="x"))
    calls: list = []
    monkeypatch.setattr(ti, "set_thread_plugin", lambda *a, **k: calls.append(a))

    gate = PluginConfig(enabled=False)  # denies everything, including cc/x
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )

    console = _SpyConsole()
    b._plugins(session, "disable cc/x", console)
    if session.pending_coro is not None:
        session.pending_coro.close()  # unit test — skip the queued hot-load

    assert calls and calls[0][:2] == ("t1", "cc/x") and calls[0][2] is False
    assert not any("denied" in line for line in console.lines)


def test_tui_apply_plugin_toggle_refuses_a_gate_denied_plugin(monkeypatch):
    """Finding 3 (TUI end-to-end): `_apply_plugin_toggle(enable=True)` under a
    genuinely denying `runner.plugin_gate` must refuse before any state
    mutation — mirrors the REPL assertion above for the other call site named
    in the brief."""
    import asyncio
    import types

    import app.tui.app as app_mod
    import ziro.state.threads_index as ti

    calls: list = []
    monkeypatch.setattr(ti, "set_thread_plugin", lambda *a, **k: calls.append(a))

    gate = PluginConfig(enabled=False)
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="t1", plugin_gate=gate)
    tui.commands = None
    notified: list = []
    tui.notify = lambda *a, **k: notified.append((a, k))
    tui._refresh_plugin_sidebar = lambda: None

    asyncio.run(tui._apply_plugin_toggle("cc/x", True))

    assert calls == []  # ENABLE refused
    assert notified and notified[0][1].get("severity") == "error"


def test_tui_apply_plugin_toggle_disable_is_never_refused(monkeypatch):
    """Constraint 2 (TUI side): disable must NEVER be refused, even under a
    denying gate."""
    import asyncio
    import types

    import app.tui.app as app_mod
    import ziro.state.threads_index as ti

    calls: list = []
    monkeypatch.setattr(ti, "set_thread_plugin", lambda *a, **k: calls.append(a))

    gate = PluginConfig(enabled=False)  # denies everything, including cc/x
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="t1", plugin_gate=gate)
    tui.commands = None
    notified: list = []
    tui.notify = lambda *a, **k: notified.append((a, k))
    tui._refresh_plugin_sidebar = lambda: None

    asyncio.run(tui._apply_plugin_toggle("cc/x", False))

    assert calls and calls[0][:2] == ("t1", "cc/x") and calls[0][2] is False
    assert notified == []  # disable never triggers the refusal notice
