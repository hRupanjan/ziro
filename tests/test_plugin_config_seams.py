"""TurnRunner threads the plugin gate (plugin-config Task 5)."""
import asyncio

import pytest

from ziro.spec import PluginConfig
from ziro.core.agent_models import ToolPolicy
from ziro.tools.mcp_models import McpSelector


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

    fs_cfg: object = None

    def load_fs_config(self):
        return self.fs_cfg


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


def test_resolve_plugin_gate_fails_closed_on_a_raising_loader():
    """A raising loader disables plugins; it must never open the gate."""
    from ziro.runtime import runner as R

    class _Broken:
        def load_plugin_config(self):
            raise RuntimeError("boom")

    assert R._resolve_plugin_gate(_Broken()) == PluginConfig(enabled=False)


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
    r._extra_callbacks = []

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


def test_switch_agent_reloads_fs_policy(monkeypatch):
    from ziro.runtime.runner import TurnRunner

    gate = PluginConfig(enabled=False)
    old_profile, new_profile = _FakeProfile(gate), _FakeProfile(gate)
    old_profile.agent_id, new_profile.agent_id = "old-agent", "new-agent"
    old_fs, new_fs = object(), object()
    old_profile.fs_cfg, new_profile.fs_cfg = old_fs, new_fs
    monkeypatch.setattr(
        "ziro.core.agent_profiles.get_agent_profile", lambda agent_id: new_profile
    )
    r = object.__new__(TurnRunner)
    r.profile, r.plugin_gate, r.flavour, r.fs_cfg = old_profile, gate, None, old_fs
    r.thread_id, r.model_override, r.provider_override = "t1", None, None
    r.active_provider, r.active_model = "openrouter", "some-model"

    async def _no_rebuild() -> None:
        return None

    r._rebuild = _no_rebuild  # type: ignore[method-assign]
    asyncio.run(r.switch_agent("new-agent"))
    assert r.fs_cfg is new_fs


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
    from ziro_cli.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=True, allow=("cc/x",))

    class _S:
        pass

    s = _S()
    s.runner = type("R", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_prefers_a_direct_attribute():
    from ziro_cli.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=False)
    s = type("S", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_is_none_when_absent():
    from ziro_cli.commands.prompt_macros import _session_gate

    assert _session_gate(type("S", (), {})()) is None


def test_plugin_gate_denies():
    from ziro_cli.commands.prompt_macros import plugin_gate_denies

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

    assert disc._REGISTRY is not None
    disc._REGISTRY.add(Plugin(id=plugin_id, name=plugin_id.rsplit("/", 1)[-1]))


def test_macro_declines_when_gate_denies(monkeypatch, capsys):
    """Non-vacuous version: ``cc/x`` is genuinely ACTIVE (installed, no thread
    override, default-on global state) — so this decline can only be coming
    from the gate itself, not from the plugin being unknown/inactive."""
    from rich.console import Console

    import ziro.plugins.discovery as disc
    from ziro_cli.commands.prompt_macros import make_prompt_command

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})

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
    from ziro_cli.commands.prompt_macros import make_prompt_command

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})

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
# The REPL surface (ziro_cli/commands/builtins.py's /plugins enable, and the macro
# seam above via _session_gate) previously read a `plugin_gate` attribute that
# ChatSession never had, so `_session_gate` fell through to permissive `None`
# for every REPL dispatch. These tests exercise a REAL ChatSession (not a
# hand-built fake with a `plugin_gate` attribute bolted on) so a regression that
# removes the resolution can't hide behind a too-generous test double.

def test_chat_session_post_init_resolves_plugin_gate():
    """Focused check (constraint 5): the real __post_init__, given a real
    ChatSession construction, populates `plugin_gate` from the profile — not a
    stand-in double's own attribute."""
    from ziro_cli.commands.session import ChatSession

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
    from ziro_cli.commands.session import ChatSession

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
    import ziro_cli.commands.builtins as b
    import ziro.plugins.discovery as disc
    import ziro.state.threads_index as ti
    from ziro_cli.commands.session import ChatSession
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
    import ziro_cli.commands.builtins as b
    import ziro.plugins.discovery as disc
    import ziro.state.threads_index as ti
    from ziro_cli.commands.session import ChatSession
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

    import ziro_cli.tui.app as app_mod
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

    import ziro_cli.tui.app as app_mod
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


# --- Task 7b: the five remaining gate-less sites (ChatSession + builtins + TUI) ----
# TurnRunner threads `plugin_gate` into every `RunnableConfig`
# (`runner.py:_build_config`) and every MCP-merge call site
# (`_rebuild`/`_resync_plugin_mcp`). `ChatSession` (the REPL's parallel engine
# driver) mirrored some of that wiring in an earlier wave (giving itself a real
# `plugin_gate` attribute) but NOT all of it — `_make_config` built a
# `configurable` dict with no `plugin_gate` key at all, so the skills seam
# (`ziro.rag.retriever`) and the subagents seam (`ziro.subagents.tool`), both of
# which read the gate via `active_ids_from_configurable`, were silently
# ungated for every REPL turn. These tests close that gap end-to-end.

def test_make_config_carries_the_plugin_gate():
    """CRITICAL fix, site 1: `_make_config()`'s configurable dict must carry the
    KEY `plugin_gate` (not just a falsy/absent value) equal to the session's
    resolved gate — every REPL graph turn runs under this config."""
    from ziro_cli.commands.session import ChatSession

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )
    cfg = session._make_config()
    assert "plugin_gate" in cfg["configurable"]
    assert cfg["configurable"]["plugin_gate"] == gate == session.plugin_gate


def test_repl_config_gate_master_off_blocks_skills_and_subagents_seam(monkeypatch):
    """The assertion that would have caught the whole class of bug: feed a REAL
    ChatSession's `_make_config()` output straight into
    `active_ids_from_configurable` — the exact function the skills seam
    (`ziro.rag.retriever`) and the subagents seam (`ziro.subagents.tool`) call
    with their `RunnableConfig["configurable"]` — and confirm a master-off gate
    empties the active set, even though the plugin is genuinely active
    (installed, no thread override, default-on global state)."""
    import ziro.plugins.discovery as disc
    from ziro_cli.commands.session import ChatSession

    _seed_active_plugin("cc/x")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})

    # Sanity: with no gate this thread genuinely sees cc/x as active.
    assert disc.effective_active_ids("t1") == {"cc/x"}

    gate = PluginConfig(enabled=False)  # master-off: nothing permitted
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )
    cfg = session._make_config()

    active = disc.active_ids_from_configurable(cfg["configurable"])
    assert active == set()  # without the fix this would be {"cc/x"}


def test_rebuild_for_agent_forwards_the_new_profiles_gate_to_mcp_merge(monkeypatch):
    """Site 2: `rebuild_for_agent` must (a) re-resolve `plugin_gate` for the NEW
    profile and (b) thread THAT gate into the MCP merge's `effective_active_ids`
    call — and the re-resolution must happen BEFORE the merge call runs (ordering).
    Uses a gate that DIFFERS from the old agent's, so a stale-gate regression
    (keeping the previous agent's policy, or calling gate-less) is caught."""
    import ziro_cli.commands.session as sess_mod
    from ziro_cli.commands.session import ChatSession

    old_gate = PluginConfig(enabled=True, allow=("cc/old",))
    old_profile = _FakeProfile(old_gate)
    old_profile.agent_id = "old-agent"

    new_gate = PluginConfig(enabled=False)
    new_profile = _FakeProfile(new_gate)
    new_profile.agent_id = "researcher"
    new_profile.load_mcp_config = lambda: McpSelector()
    new_profile.load_tool_policy = lambda: ToolPolicy()
    new_profile.load_attachment_config = lambda: None

    monkeypatch.setattr("ziro.core.agent_profiles.get_agent_profile", lambda aid: new_profile)
    monkeypatch.setattr("ziro.core.config.get_agent_llm", lambda p, reasoning_effort=None: object())
    monkeypatch.setattr("ziro.tools.bootstrap.build_local_registry", lambda store, profile: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.subagents.orchestrator.SpawnContext", lambda **kw: object())
    monkeypatch.setattr(sess_mod, "build_graph", lambda *a, **k: object())

    class _FakeMcpManager:
        def __init__(self, registry, cfg):
            pass

        async def connect_all(self):
            return None

    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager", _FakeMcpManager)

    calls: dict = {}

    def _spy_active_ids(tid, *, gate=None):
        calls["active_ids_gate"] = gate
        return set()

    def _spy_merge(cfg, *, headless=False, active_ids=None):
        calls["merge_active_ids"] = active_ids
        return cfg

    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", _spy_active_ids)
    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _spy_merge)

    session = ChatSession(
        user_id="u1", profile=old_profile, thread_id="t1",
        store=object(), checkpointer=object(),
    )
    assert session.plugin_gate == old_gate  # sanity: pre-switch gate

    asyncio.run(session.rebuild_for_agent("researcher"))

    # Re-resolved for the NEW profile (not stale, not None).
    assert session.plugin_gate == new_gate
    # Threaded into effective_active_ids BEFORE the merge call reads it — the
    # ordering the brief calls out.
    assert calls["active_ids_gate"] == new_gate
    # And the merge call received exactly what effective_active_ids returned.
    assert calls["merge_active_ids"] == set()


def test_resync_plugin_mcp_forwards_the_session_gate(monkeypatch):
    """Site 3: `ChatSession._resync_plugin_mcp` (the REPL's per-thread MCP
    reconcile) must forward `self.plugin_gate` to `effective_active_ids`, not
    call it gate-less — a gate-less call would silently re-admit a
    gate-denied plugin's MCP servers on every thread switch."""
    import types

    import ziro_cli.commands.session as sess_mod

    calls: dict = {}

    def _spy(tid, *, gate=None):
        calls["tid"] = tid
        calls["gate"] = gate
        return set()

    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", _spy)
    monkeypatch.setattr(
        "ziro.plugins.discovery.merge_plugin_mcp_servers",
        lambda cfg, *, headless=False, active_ids=None: {"servers": {}},
    )

    class _Mgr:
        async def sync_servers(self, cfg):
            return ([], [])

    gate = PluginConfig(enabled=False)
    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _Mgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector())
    s.thread_id = "u_default_abcd1234"
    s.plugin_gate = gate

    asyncio.run(s._resync_plugin_mcp())

    assert calls["tid"] == "u_default_abcd1234"
    assert calls["gate"] == gate


def test_plugin_hotload_coro_forwards_the_repl_sessions_gate(monkeypatch):
    """Site 4, REPL surface: `builtins._plugin_hotload_coro` reuses
    `_session_gate(session)` (reads `session.plugin_gate` directly for a
    ChatSession), so a gate-denied plugin's MCP servers are never re-added by
    a `/plugins` hot-load reconcile."""
    import types

    import ziro_cli.commands.builtins as b
    import ziro.skills.loader as loader

    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: {"status": "noop"})

    calls: dict = {}

    def _spy(tid, *, gate=None):
        calls["gate"] = gate
        return set()

    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", _spy)
    monkeypatch.setattr(
        "ziro.plugins.discovery.merge_plugin_mcp_servers",
        lambda cfg, *, headless=False, active_ids=None: {"servers": {}},
    )

    class _Mgr:
        async def sync_servers(self, cfg):
            return ([], [])

    gate = PluginConfig(enabled=False)
    session = types.SimpleNamespace(
        mcp_manager=_Mgr(), profile=types.SimpleNamespace(load_mcp_config=lambda: McpSelector()),
        thread_id="t1", interactive=True, commands=None, plugin_gate=gate,
    )

    class _MuteConsole:
        def print(self, *a, **k):
            pass

    asyncio.run(b._plugin_hotload_coro(session, _MuteConsole()))

    assert calls["gate"] == gate


def test_plugin_hotload_coro_forwards_the_tui_runners_gate(monkeypatch):
    """Site 4, TUI surface: the same coroutine must ALSO work when `session` is
    the TUI's `TurnRunner`-shaped object with no direct `plugin_gate` attribute
    of its own — `_session_gate`'s `session.runner.plugin_gate` fallback."""
    import types

    import ziro_cli.commands.builtins as b
    import ziro.skills.loader as loader

    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: {"status": "noop"})

    calls: dict = {}

    def _spy(tid, *, gate=None):
        calls["gate"] = gate
        return set()

    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", _spy)
    monkeypatch.setattr(
        "ziro.plugins.discovery.merge_plugin_mcp_servers",
        lambda cfg, *, headless=False, active_ids=None: {"servers": {}},
    )

    class _Mgr:
        async def sync_servers(self, cfg):
            return ([], [])

    gate = PluginConfig(enabled=True, deny=("cc/*",))
    session = types.SimpleNamespace(
        mcp_manager=_Mgr(), profile=types.SimpleNamespace(load_mcp_config=lambda: McpSelector()),
        thread_id="t1", interactive=True, commands=None,
        runner=types.SimpleNamespace(plugin_gate=gate),
    )

    class _MuteConsole:
        def print(self, *a, **k):
            pass

    asyncio.run(b._plugin_hotload_coro(session, _MuteConsole()))

    assert calls["gate"] == gate


def test_thread_active_ids_forwards_the_runners_gate(monkeypatch):
    """Site 5 (minor, display coherence): `ZiroTUI._thread_active_ids` feeds
    `PluginPanel`'s `is_active` callback — without the gate it would show a
    gate-denied plugin as ON. Mirrors the already-gated `_refresh_plugin_sidebar`."""
    import types

    import ziro_cli.tui.app as app_mod

    calls: dict = {}

    def _spy(tid, *, gate=None):
        calls["tid"] = tid
        calls["gate"] = gate
        return set()

    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", _spy)

    gate = PluginConfig(enabled=False)
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="t1", plugin_gate=gate)

    result = tui._thread_active_ids()

    assert calls["tid"] == "t1"
    assert calls["gate"] == gate
    assert result == set()


def test_thread_active_ids_none_safe_when_runner_is_none():
    """`self.runner` is None while the engine is still starting — must not
    raise, and must resolve to a gate-less (permissive) call."""
    import ziro_cli.tui.app as app_mod

    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = None

    assert tui._thread_active_ids() == set()


# --- Task 8: preapproved_marketplaces auto-register (discovery-only) --------

def test_register_preapproved_registers_each_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    gate = PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/ziro-marketplace",
        "https://github.com/other/market",
    ))
    assert register_preapproved(gate) == 2
    markets = list_marketplaces()
    assert "ziro-marketplace" in markets
    assert markets["ziro-marketplace"]["source"] == "https://github.com/acme/ziro-marketplace"
    assert "market" in markets


def test_register_preapproved_is_idempotent(tmp_path, monkeypatch, recwarn):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    gate = PluginConfig(preapproved_marketplaces=("https://github.com/acme/m",))
    register_preapproved(gate)
    register_preapproved(gate)
    assert len(list_marketplaces()) == 1
    # Finding 4: re-registering the SAME name→source (the every-build case) must
    # stay a silent no-op — no collision warning fired.
    assert len(recwarn) == 0


def test_register_preapproved_no_gate_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    assert register_preapproved(None) == 0
    assert register_preapproved(PluginConfig()) == 0
    assert list_marketplaces() == {}


def test_register_preapproved_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    import ziro.plugins.marketplace as M

    def _boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(M, "add_marketplace", _boom)
    assert M.register_preapproved(PluginConfig(preapproved_marketplaces=("x",))) == 0


def test_register_preapproved_warns_and_skips_on_name_collision(tmp_path, monkeypatch):
    """Finding 4: two distinct origins that derive the same marketplace name
    (``.../acme/market`` and ``.../other/market`` both → ``market``) must not
    silently clobber one another via ``add_marketplace``'s last-write-wins
    upsert. The second is skipped with a loud warning and NOT counted as
    registered — the first origin's mapping survives untouched."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    gate = PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/market",
        "https://github.com/other/market",
    ))
    with pytest.warns(UserWarning, match="market"):
        n = register_preapproved(gate)
    assert n == 1  # only the first (non-colliding) origin counts
    markets = list_marketplaces()
    assert markets["market"]["source"] == "https://github.com/acme/market"  # first wins, not clobbered


def test_register_preapproved_does_not_grant_trust(tmp_path, monkeypatch):
    """Decision 3: preapproved marketplaces are discovery-only. Inspects the
    ACTUAL trust-ledger state (not just a plugin id ``register_preapproved``
    structurally cannot touch — it doesn't even take a plugin_id) so this
    genuinely fails if the function ever started writing trust under any key."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    from ziro.plugins.marketplace import register_preapproved

    register_preapproved(PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/ziro-marketplace",)))
    # The trust ledger file was never even created...
    assert not trust._trust_path().exists()
    # ...and its `plugins` section (the real state register_preapproved could
    # have written into, under ANY key) is empty.
    assert trust._load().get("plugins", {}) == {}
    # Belt-and-suspenders: the original (structurally-vacuous) assertion still
    # holds too.
    assert not trust.is_plugin_trusted("acme/anything", tmp_path)


def test_chat_session_post_init_registers_preapproved_marketplaces(tmp_path, monkeypatch):
    """Finding 3 (driver-mirror convention): ChatSession is the REPL's parallel
    engine to TurnRunner — ``__post_init__`` must ALSO call
    ``register_preapproved`` right after resolving the plugin gate, so a
    REPL-only user (no TurnRunner ever built in this process) gets the same
    preapproved-marketplace benefit."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro_cli.commands.session import ChatSession
    from ziro.plugins.marketplace import list_marketplaces

    gate = PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/repl-market",))
    session = ChatSession(
        user_id="u1", profile=_FakeProfile(gate), thread_id="t1",
        store=None, checkpointer=None,
    )
    assert session.plugin_gate == gate  # sanity: unrelated to this finding
    assert "repl-market" in list_marketplaces()


# --- seam coverage: skills + subagents honor a master-off gate ----------------


def test_skills_seam_honors_master_off(monkeypatch):
    """A gate-denied plugin's skills are dropped from search results."""
    import ziro.plugins.discovery as disc
    from ziro.rag.retriever import _filter_plugin_skills

    monkeypatch.setattr(disc, "plugin_skill_owners", lambda: {"pskill": "cc/x"})
    monkeypatch.setattr(disc, "effective_active_ids",
                        lambda tid, gate=None: set() if gate and gate.enabled is False
                        else {"cc/x"})

    class _Doc:
        def __init__(self, name):
            self.metadata = {"skill_name": name}

    docs = [_Doc("pskill"), _Doc("native")]

    off = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=False)}}
    kept = _filter_plugin_skills(docs, off)
    assert [d.metadata["skill_name"] for d in kept] == ["native"]

    on = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True)}}
    kept = _filter_plugin_skills(docs, on)
    assert [d.metadata["skill_name"] for d in kept] == ["pskill", "native"]


def test_subagents_seam_honors_master_off(monkeypatch):
    """A gate-denied plugin's subagent is refused at spawn."""
    import ziro.plugins.discovery as disc
    from ziro.subagents.tool import _plugin_gate as seam

    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"x:scout": "cc/x"})
    monkeypatch.setattr(disc, "effective_active_ids",
                        lambda tid, gate=None: set() if gate and gate.enabled is False
                        else {"cc/x"})

    off = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=False)}}
    assert "not active" in (seam("x:scout", off) or "")

    on = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True)}}
    assert seam("x:scout", on) is None

    # A native subagent is never gated.
    assert seam("scout", off) is None


# --- regression: no plugin_config.yaml anywhere ⇒ today's behavior ------------


def test_no_config_anywhere_yields_todays_active_set(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.plugins.models import Plugin
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    for pid in ("cc/alpha", "cc/beta"):
        reg.add(Plugin(id=pid, name=pid.split("/")[-1]))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "get_registry", lambda: reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {"cc/beta": False})
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})

    # An AgentProfile with no plugin_config.yaml resolves to all-unset.
    from ziro.spec import PluginConfig as PC

    ungated = disc.effective_active_ids("t1")
    gated_by_unset = disc.effective_active_ids("t1", gate=PC())
    assert ungated == gated_by_unset == {"cc/alpha"}


_CATALOG = {"cat": {"transport": "sse", "url": "u"}}


def test_rebuild_for_agent_includes_catalog_servers(monkeypatch):
    """The REPL agent switch builds its MCP set like TurnRunner: catalog servers
    the agent enables are connected, not only its inline ones."""
    import ziro_cli.commands.session as sess_mod
    from ziro_cli.commands.session import ChatSession

    new_profile = _FakeProfile(PluginConfig(enabled=False))
    new_profile.agent_id = "researcher"
    new_profile.load_mcp_config = lambda: McpSelector(enable=["cat"])
    new_profile.load_tool_policy = lambda: ToolPolicy()
    new_profile.load_attachment_config = lambda: None

    monkeypatch.setattr("ziro.core.agent_profiles.get_agent_profile", lambda aid: new_profile)
    monkeypatch.setattr("ziro.core.config.get_agent_llm", lambda p, reasoning_effort=None: object())
    monkeypatch.setattr("ziro.tools.bootstrap.build_local_registry", lambda store, profile: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.subagents.orchestrator.SpawnContext", lambda **kw: object())
    monkeypatch.setattr(sess_mod, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.mcp_catalog.load_mcp_catalog", lambda: dict(_CATALOG))

    seen: dict = {}

    class _FakeMcpManager:
        def __init__(self, registry, cfg):
            seen["cfg"] = cfg

        async def connect_all(self):
            return None

    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager", _FakeMcpManager)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, *, gate=None: set())
    monkeypatch.setattr(
        "ziro.plugins.discovery.merge_plugin_mcp_servers",
        lambda cfg, *, headless=False, active_ids=None: cfg,
    )

    session = ChatSession(
        user_id="u1", profile=_FakeProfile(PluginConfig(enabled=False)), thread_id="t1",
        store=object(), checkpointer=object(),
    )
    asyncio.run(session.rebuild_for_agent("researcher"))
    assert "cat" in seen["cfg"]["servers"]


def test_plugin_hotload_coro_keeps_catalog_servers(monkeypatch):
    """A /plugins hot-load reconcile must not drop catalog servers: the set it
    syncs to includes them, so sync_servers never disconnects them."""
    import types

    import ziro_cli.commands.builtins as b
    import ziro.skills.loader as loader

    monkeypatch.setattr(loader, "reindex_skills", lambda force=False, **k: {"status": "noop"})
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, *, gate=None: set())
    monkeypatch.setattr(
        "ziro.plugins.discovery.merge_plugin_mcp_servers",
        lambda cfg, *, headless=False, active_ids=None: cfg,
    )
    monkeypatch.setattr("ziro.tools.mcp_catalog.load_mcp_catalog", lambda: dict(_CATALOG))

    synced: dict = {}

    class _Mgr:
        async def sync_servers(self, cfg):
            synced["cfg"] = cfg
            return ([], [])

    session = types.SimpleNamespace(
        mcp_manager=_Mgr(),
        profile=types.SimpleNamespace(load_mcp_config=lambda: McpSelector(enable=["cat"])),
        thread_id="t1", interactive=True, commands=None, plugin_gate=PluginConfig(enabled=False),
    )

    class _MuteConsole:
        def print(self, *a, **k):
            pass

    asyncio.run(b._plugin_hotload_coro(session, _MuteConsole()))
    assert "cat" in synced["cfg"]["servers"]
