"""F14 — user slash-command surface. All offline (no LLM, no network)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from ziro_cli.commands.builtins import register_builtins
from ziro_cli.commands.registry import Command, CommandRegistry, CommandResult
from ziro_cli.commands.session import ChatSession
from ziro.core.paths import resolve_workspace_root
from ziro.core.agent_models import ToolPolicy
from ziro.tools.mcp_models import McpSelector


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

class FakeConsole:
    """Records printed lines instead of writing to a terminal."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def print(self, *args: Any, **kwargs: Any) -> None:
        self.lines.append(" ".join(str(a) for a in args))

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@dataclass
class FakeProfile:
    agent_id: str = "researcher"
    description: str = "a research aide"
    model: str | None = None
    # F: provider↔model coupling — rebuild_for_agent/rebuild_for_model now read
    # this (mirroring the real AgentProfile.provider field).
    provider: str | None = None
    enabled: bool = True
    # B4: /voice's lazy-build + guided-setup path reads this.
    voice_enabled: bool = False

    def load_fs_config(self):
        from ziro.fs.models import FsConfig

        return FsConfig()

    def load_voice_config(self):
        from ziro.voice.models import VoiceConfig

        return VoiceConfig(enabled=self.voice_enabled)

    def load_retry_config(self):
        from ziro.core.retry import RetryConfig

        return RetryConfig()


def make_session(**kw: Any) -> ChatSession:
    commands = CommandRegistry()
    register_builtins(commands)
    defaults: dict[str, Any] = dict(
        user_id="u1",
        profile=FakeProfile(),
        thread_id="u1_researcher_abc123",
        store=object(),
        checkpointer=object(),
        commands=commands,
        active_model="some/model",
    )
    defaults.update(kw)
    s = ChatSession(**defaults)
    s.config = s._make_config()
    return s


def _noop(session: ChatSession, arg: str, console: Any) -> CommandResult:
    return CommandResult()


# --------------------------------------------------------------------------- #
# Registry core
# --------------------------------------------------------------------------- #

def test_register_adds_command_and_aliases():
    r = CommandRegistry()
    r.register(Command("quit", "Exit.", _noop, aliases=("exit", "q")))
    assert r.get("quit") is r.get("exit") is r.get("q")
    assert r.get("quit").name == "quit"


def test_get_is_exact_match_and_none_for_unknown():
    r = CommandRegistry()
    r.register(Command("agent", "h", _noop))
    assert r.get("agent") is not None
    assert r.get("agentt") is None
    assert r.get("ag") is None


def test_all_dedups_aliases_and_sorts():
    r = CommandRegistry()
    r.register(Command("quit", "Exit.", _noop, aliases=("exit", "q")))
    r.register(Command("agent", "Switch.", _noop))
    names = [c.name for c in r.all()]
    assert names == ["agent", "quit"]  # sorted, aliases collapsed


def test_last_registration_wins():
    r = CommandRegistry()
    r.register(Command("help", "old", _noop))
    new_help = Command("help", "new", _noop)
    r.register(new_help)
    assert r.get("help") is new_help
    assert r.get("help").help == "new"


# --------------------------------------------------------------------------- #
# dispatch parsing + collision rule
# --------------------------------------------------------------------------- #

def test_dispatch_parses_name_and_arg():
    captured: dict[str, str] = {}

    def handler(session, arg, console):
        captured["arg"] = arg
        return CommandResult()

    r = CommandRegistry()
    r.register(Command("agent", "h", handler))
    s = make_session(commands=r)
    res = r.dispatch("/agent foo bar", s, FakeConsole())
    assert res.handled is True
    assert captured["arg"] == "foo bar"


def test_reload_skills_queues_forced_reindex(monkeypatch):
    """F40: /reload-skills queues a background force-reindex on pending_coro and,
    once drained, reports the counts. No LLM, no torch (reindex is faked)."""
    import ziro.skills.loader as loader

    calls: dict[str, object] = {}

    def fake_reindex(force: bool = False, **kw):
        calls["force"] = force
        return {"status": "rebuilt", "skills": 7, "refs": 2, "roots": 3}

    monkeypatch.setattr(loader, "reindex_skills", fake_reindex)
    s = make_session()
    console = FakeConsole()
    cmd = s.commands.get("reload-skills")
    assert cmd is not None
    cmd.handler(s, "", console)
    assert s.pending_coro is not None
    asyncio.run(s.pending_coro)  # drain the queued apply
    assert calls["force"] is True
    assert "7" in console.text and "3" in console.text


def test_reload_skills_reports_unchanged_on_skip(monkeypatch):
    import ziro.skills.loader as loader

    monkeypatch.setattr(
        loader, "reindex_skills",
        lambda force=False, **kw: {"status": "skipped", "skills": 0, "refs": 0, "roots": 2},
    )
    s = make_session()
    console = FakeConsole()
    s.commands.get("reload-skills").handler(s, "", console)
    asyncio.run(s.pending_coro)
    assert "unchanged" in console.text.lower()


def test_reload_skills_not_safe_while_busy():
    """A rebuild invalidates an index a live turn may read → boundary only."""
    from ziro_cli.commands.builtins import SAFE_WHILE_BUSY_COMMANDS

    assert "reload-skills" not in SAFE_WHILE_BUSY_COMMANDS


def _fake_plugin_registry(plugins):
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    return reg


def test_plugins_lists_installed(monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Grant, Plugin, PluginComponent

    p = Plugin(
        id="mp/foo", name="Foo", version="1.2.0", enabled=False,
        components=[
            PluginComponent(kind="skill", name="s", path="x"),
            PluginComponent(kind="hook", name="h", path="y",
                            grants=[Grant(kind="shell_exec")]),
        ],
    )
    monkeypatch.setattr(discovery, "get_registry", lambda: _fake_plugin_registry([p]))
    s = make_session()
    console = FakeConsole()
    s.commands.get("plugins").handler(s, "", console)
    t = console.text
    assert "mp/foo" in t and "1.2.0" in t
    assert "skill" in t and "hook" in t and "shell_exec" in t


def test_plugins_empty_message(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "get_registry", lambda: _fake_plugin_registry([]))
    s = make_session()
    console = FakeConsole()
    s.commands.get("plugins").handler(s, "", console)
    assert "no plugins" in console.text.lower()


def test_plugins_disable_toggles_thread_override_not_global(monkeypatch, tmp_path):
    """Thread-scoped (Task C1): enable/disable now write a per-thread override
    (``ziro.state.threads_index.set_thread_plugin``) instead of the global
    ``discovery.set_plugin_enabled``. The global toggle must NOT be called."""
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin
    from ziro.state import threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    p = Plugin(id="mp/foo", name="Foo", version="1.2.0", enabled=True)
    monkeypatch.setattr(discovery, "get_registry", lambda: _fake_plugin_registry([p]))
    called_global: list[Any] = []
    monkeypatch.setattr(
        discovery, "set_plugin_enabled",
        lambda *a, **k: called_global.append(a))
    s = make_session()
    console = FakeConsole()
    s.commands.get("plugins").handler(s, "disable mp/foo", console)
    assert ti.thread_plugin_overrides(s.thread_id) == {"mp/foo": False}
    assert called_global == []  # global plugins_state.json untouched
    assert "disable" in console.text.lower()
    if s.pending_coro is not None:
        s.pending_coro.close()  # F34.3 queues a live hot-load; skip it here


def test_plugins_enable_unknown_id(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "get_registry", lambda: _fake_plugin_registry([]))
    s = make_session()
    console = FakeConsole()
    s.commands.get("plugins").handler(s, "enable nope/x", console)
    assert "no such plugin" in console.text.lower()


def _drain(s):
    """Run what the handler queued on ``pending_coro`` (the REPL awaits it; the TUI submits it)."""
    import asyncio

    coro, s.pending_coro = s.pending_coro, None
    if coro is not None:
        asyncio.run(coro)


def _local_plugin_src(root, name="mp", *, dangerous=False):
    import json as _json

    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{name}"}}', encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / "c.md").write_text("---\ndescription: d\n---\nhi\n", encoding="utf-8")
    if dangerous:
        (d / ".mcp.json").write_text(
            _json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}), encoding="utf-8")
    return d


def test_plugins_install_stage_then_confirm(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins import discovery, installer

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    src = _local_plugin_src(tmp_path / "src")

    s = make_session()
    c1 = FakeConsole()
    s.commands.get("plugins").handler(s, f"install {src}", c1)
    _drain(s)  # the fetch runs in a worker thread behind pending_coro
    assert s.pending_plugin_install is not None
    assert "Plugin:" in c1.text  # consent manifest rendered
    assert "confirm" in c1.text.lower()

    c2 = FakeConsole()
    s.commands.get("plugin").handler(s, "confirm", c2)  # /plugin alias resolves
    _drain(s)  # the commit runs in a worker thread behind pending_coro
    assert s.pending_plugin_install is None
    assert "installed" in c2.text.lower()
    assert "local/mp" in installer.list_installed()
    if s.pending_coro is not None:
        s.pending_coro.close()  # skip the heavy live hot-load in the test


def test_plugins_install_cancel_discards(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins import discovery, installer

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    src = _local_plugin_src(tmp_path / "src", dangerous=True)

    s = make_session()
    s.commands.get("plugins").handler(s, f"install {src}", FakeConsole())
    _drain(s)
    assert s.pending_plugin_install is not None
    c = FakeConsole()
    s.commands.get("plugins").handler(s, "cancel", c)
    assert s.pending_plugin_install is None
    assert "cancel" in c.text.lower()
    assert installer.list_installed() == {}


def test_plugin_is_alias_of_plugins(monkeypatch):
    s = make_session()
    assert s.commands.get("plugin") is s.commands.get("plugins")


def test_plugins_marketplace_add_list_search(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    import json as _json

    # a local marketplace listing one local plugin
    mkt = tmp_path / "mkt"
    (mkt / ".claude-plugin").mkdir(parents=True)
    (mkt / ".claude-plugin" / "marketplace.json").write_text(_json.dumps(
        {"name": "acme", "plugins": [
            {"name": "git-tools", "description": "git helpers",
             "source": {"source": "local", "path": "./p/git-tools"}}]}), encoding="utf-8")
    pg = mkt / "p" / "git-tools" / ".claude-plugin"
    pg.mkdir(parents=True)
    (pg / "plugin.json").write_text('{"name":"git-tools"}', encoding="utf-8")

    s = make_session()
    s.commands.get("plugins").handler(s, f"marketplace add acme {mkt}", FakeConsole())
    c = FakeConsole()
    s.commands.get("plugins").handler(s, "marketplace list", c)
    assert "acme" in c.text

    c2 = FakeConsole()
    s.commands.get("plugins").handler(s, "marketplace search git", c2)
    _drain(s)
    assert "acme:git-tools" in c2.text


def test_reload_plugins_reports_counts(monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin

    reg = _fake_plugin_registry([
        Plugin(id="a/one", name="one", enabled=True),
        Plugin(id="b/two", name="two", enabled=False),
    ])
    monkeypatch.setattr(discovery, "reload_registry", lambda: reg)
    s = make_session()
    console = FakeConsole()
    s.commands.get("reload-plugins").handler(s, "", console)
    assert "2" in console.text and "1" in console.text  # 2 plugins, 1 enabled
    if s.pending_coro is not None:
        s.pending_coro.close()  # F34.3 queues a live hot-load; skip it here


def test_dispatch_non_slash_is_text():
    r = CommandRegistry()
    register_builtins(r)
    s = make_session(commands=r)
    res = r.dispatch("hello there", s, FakeConsole())
    assert res.handled is False


def test_dispatch_unknown_slash_token_is_unhandled():
    r = CommandRegistry()
    register_builtins(r)
    s = make_session(commands=r)
    res = r.dispatch("/nope do something", s, FakeConsole())
    assert res.handled is False


def test_dispatch_is_case_insensitive():
    r = CommandRegistry()
    register_builtins(r)
    s = make_session(commands=r)
    res = r.dispatch("/QUIT", s, FakeConsole())
    assert res.handled is True and res.quit is True


def test_dispatch_legit_slash_prose_not_consumed():
    # "/etc/hosts ..." -> first token "etc/hosts" is not a registered name.
    r = CommandRegistry()
    register_builtins(r)
    s = make_session(commands=r)
    res = r.dispatch("/etc/hosts is the file", s, FakeConsole())
    assert res.handled is False


# --------------------------------------------------------------------------- #
# _make_config
# --------------------------------------------------------------------------- #

def test_make_config_shape():
    s = make_session()
    cfg = s._make_config()
    assert cfg["configurable"] == {
        "thread_id": "u1_researcher_abc123",
        "session_id": "u1_researcher_abc123",
        "user_id": "u1",
        "agent_id": "researcher",
        # project-memory/scratch (2026-07-15): the turn config now carries an
        # explicit workspace (gateway seam) so memory/scratch resolve per-
        # workspace instead of reading process cwd.
        "workspace": str(resolve_workspace_root()),
        # flavour-core (Phase C): no flavour was passed to make_session() here —
        # graph nodes fall back to keying memory on agent_id.
        "flavour": None,
        # SF-Task 2: no active_provider was set on this fake session — subagents
        # fall back to their own default when the parent carries none.
        "provider": None,
        # plugin-config (Task 7b): FakeProfile has no load_plugin_config, so
        # ChatSession.__post_init__ resolves plugin_gate to None (no gating).
        "plugin_gate": None,
        # PR 2 Task 6 (D66): the REPL is interactive, so plugin shell/tools are not inert.
        "plugins_headless": False,
        # D56: the REPL is an interactive session, so plugin monitors run here.
        "monitors": True,
    }
    assert "callbacks" not in cfg  # no langfuse handler attached


def test_make_config_attaches_langfuse_when_present():
    handler = object()
    s = make_session(langfuse_handler=handler)
    cfg = s._make_config()
    assert cfg["callbacks"] == [handler]
    assert cfg["metadata"]["langfuse_session_id"] == "u1_researcher_abc123"


# --------------------------------------------------------------------------- #
# Built-in handlers (fake session)
# --------------------------------------------------------------------------- #

def test_help_lists_all_commands_no_llm():
    s = make_session()
    con = FakeConsole()
    res = s.commands.get("help").handler(s, "", con)
    assert res.handled is True and res.quit is False
    # every registered canonical name appears in /help output
    for cmd in s.commands.all():
        assert f"/{cmd.name}" in con.text


def test_help_lists_core_only_and_hints_plugin_sheet():
    from ziro_cli.commands.registry import Command

    s = make_session()
    s.commands.register(Command("mp:greet", "greet macro", _noop, source="plugin"))
    con = FakeConsole()
    s.commands.get("help").handler(s, "", con)
    # core commands present; plugin macro absent from /help
    assert "/help" in con.text
    assert "mp:greet" not in con.text
    # a hint points users at the # plugin sheet
    assert "#" in con.text
    assert "plugin" in con.text.lower()


def test_memory_and_scratch_are_interactive_only():
    """/memory and /scratch must be interactive_only, matching siblings
    /mcp and /skills. Without it, chat_once forwards the literal text as a
    turn instead of dispatching the command (see ziro_cli/cli/chat_once.py's
    interactive_only gate)."""
    s = make_session()
    assert s.commands.get("memory").interactive_only is True
    assert s.commands.get("scratch").interactive_only is True


def test_thread_new_starts_fresh_thread():
    # /clear is retired; /thread new absorbs its "start a fresh thread" body.
    s = make_session()
    old = s.thread_id
    s.commands.get("thread").handler(s, "new", FakeConsole())
    assert s.thread_id != old
    assert s.config["configurable"]["thread_id"] == s.thread_id


def test_thread_switch_swaps_id_only(monkeypatch, tmp_path):
    # Isolate from any real threads.json on disk — an unindexed id must still
    # raw-switch (pre-consolidation /thread <id> behavior).
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    import ziro_cli.commands.builtins as b

    async def _noop_history(session, console):  # avoid heavy get_state_messages
        return None

    monkeypatch.setattr(b, "_print_resume_history", _noop_history)
    s = make_session()
    s.commands.get("thread").handler(s, "u1_researcher_OLD", FakeConsole())
    if s.pending_coro is not None:
        # C2: drain the composed (history + per-thread MCP resync) coroutine; the
        # resync is a no-op here (make_session has no mcp_manager).
        asyncio.run(s.pending_coro)
    assert s.thread_id == "u1_researcher_OLD"
    assert s.config["configurable"]["thread_id"] == "u1_researcher_OLD"


def test_thread_raw_switch_composes_resync_with_history(monkeypatch, tmp_path):
    """C2 FIX 3: the raw/unindexed ``/thread <id>`` path must NOT clobber the
    per-thread MCP resync that switch_thread queues on pending_coro — it composes
    the resume-history print WITH the resync so both run at the next turn
    boundary (history first, then the resync)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    import ziro_cli.commands.builtins as b

    ran: list[str] = []

    async def _fake_history(session, console):
        ran.append("history")

    monkeypatch.setattr(b, "_print_resume_history", _fake_history)

    s = make_session()

    async def _fake_resync():
        ran.append("resync")

    # switch_thread queues THIS onto pending_coro (instance attr shadows the method).
    s._resync_plugin_mcp = _fake_resync

    s.commands.get("thread").handler(s, "u1_researcher_RAW", FakeConsole())
    assert s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert ran == ["history", "resync"]  # composed, not clobbered
    assert s.thread_id == "u1_researcher_RAW"


def test_thread_indexed_resume_awaits_resync(monkeypatch, tmp_path):
    """Final review FIX 1: the INDEXED ``/thread <n>`` resume path goes through
    ``_resume_thread`` (not the raw-switch branch above), which the driver loop
    queues on ``pending_coro`` and then AWAITS DIRECTLY. Inside it,
    ``switch_thread`` re-queues a per-thread MCP resync onto that same
    ``pending_coro`` attribute — if ``_resume_thread`` doesn't rescue and await
    it, the resync is silently dropped (or leaks a 'coroutine was never
    awaited' warning onto the NEXT queued apply). Assert the resync actually
    runs, and that no dangling coroutine is left on ``pending_coro``
    afterwards."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    import ziro_cli.commands.builtins as b
    from ziro.state.threads_index import record_turn

    # Same agent as the session's default (FakeProfile.agent_id == "researcher")
    # so _resume_thread's rebuild_for_agent branch is skipped — isolates FIX 1.
    record_turn("u1_researcher_indexed01", "u1", "researcher", "indexed thread")

    ran: list[str] = []

    async def _fake_history(session, console):
        ran.append("history")

    monkeypatch.setattr(b, "_print_resume_history", _fake_history)

    s = make_session()

    async def _fake_resync():
        ran.append("resync")

    # switch_thread queues THIS onto pending_coro (instance attr shadows the method).
    s._resync_plugin_mcp = _fake_resync

    s.commands.get("thread").handler(s, "1", FakeConsole())
    assert s.pending_coro is not None  # the indexed path queues _resume_thread(...)
    asyncio.run(s.pending_coro)
    assert ran == ["history", "resync"]  # resync actually ran, not dropped
    assert s.thread_id == "u1_researcher_indexed01"
    assert s.pending_coro is None  # no dangling/never-awaited coroutine left behind


def test_thread_no_arg_lists_or_hints_when_empty(monkeypatch, tmp_path):
    # Bare /thread now lists indexed threads (or hints when there are none),
    # rather than printing the current thread id.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    s = make_session()
    con = FakeConsole()
    s.commands.get("thread").handler(s, "", con)
    assert "No indexed threads yet" in con.text


def test_thread_no_arg_lists_scoped_to_session_flavour(monkeypatch, tmp_path):
    """flavour-core (Phase C): the in-chat /thread (no arg) list is scoped to
    the session's CURRENT flavour — a thread recorded under a different
    flavour is never offered."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro.state.threads_index import record_turn

    record_turn("u1_default_aaaa0001", "u1", "default", "chat thread", flavour="chat")
    record_turn("u1_researcher_bbbb0002", "u1", "researcher", "research thread",
                flavour="research")
    s = make_session(flavour="chat")
    con = FakeConsole()
    s.commands.get("thread").handler(s, "", con)
    assert "chat thread" in con.text
    assert "research thread" not in con.text


def test_quit_returns_quit_true():
    s = make_session()
    res = s.commands.get("quit").handler(s, "", FakeConsole())
    assert res.quit is True


def test_agent_queues_pending_coro():
    s = make_session()
    res = s.commands.get("agent").handler(s, "researcher", FakeConsole())
    assert res.handled is True
    assert s.pending_coro is not None
    asyncio.get_event_loop_policy()  # keep loop tooling importable
    s.pending_coro.close()  # don't actually run the rebuild


def test_agent_no_arg_lists_agents():
    s = make_session()
    con = FakeConsole()
    res = s.commands.get("agent").handler(s, "", con)
    assert s.pending_coro is None
    assert "Available agents" in con.text


def test_agent_no_arg_list_filters_to_active_flavour():
    """flavour-core invariant: the mid-session /agent list is scoped to the
    active flavour's members — an out-of-flavour agent is never surfaced. Build
    the session WITH flavour="research" so its __post_init__ activates the
    flavour (the realistic launch path)."""
    s = make_session(flavour="research")  # __post_init__ activates the flavour
    con = FakeConsole()
    s.commands.get("agent").handler(s, "", con)
    assert "(researcher)" in con.text and "(analyst)" in con.text
    assert "(default)" not in con.text  # out-of-flavour agent never listed


# --------------------------------------------------------------------------- #
# flavour-core (Phase C): flavour is chosen once at launch and is NOT switchable
# mid-chat — there is no /flavour command (see test_command_set_is_stable below).
# --------------------------------------------------------------------------- #


def test_skills_lists_library_without_running_a_turn(monkeypatch):
    from ziro.core.skills_catalog import SkillInfo

    fake = [
        SkillInfo(name="Deep Research", description="Multi-source research.",
                  skill_id="deep-research", path=None),  # type: ignore[arg-type]
        SkillInfo(name="pdf", description="", skill_id="pdf", path=None),  # type: ignore[arg-type]
    ]
    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", lambda **kw: fake)
    s = make_session()
    con = FakeConsole()
    res = s.commands.get("skills").handler(s, "", con)
    assert res.handled is True and res.quit is False
    assert s.pending_coro is None and s.pending_human is None  # no turn / no rebuild
    assert "Deep Research (deep-research)" in con.text
    assert "Multi-source research." in con.text
    assert "pdf" in con.text


def test_skills_reports_empty_library(monkeypatch):
    monkeypatch.setattr("ziro.core.skills_catalog.list_skills", lambda **kw: [])
    s = make_session()
    con = FakeConsole()
    s.commands.get("skills").handler(s, "", con)
    assert "No skills found" in con.text


async def test_model_lists_a_short_provider_catalog_off_the_loop(monkeypatch):
    import threading

    loop_thread = threading.get_ident()
    calls = []

    def models(provider):
        calls.append((provider, threading.get_ident()))
        return ["invalid name", "model-0", *(f"model-{i}" for i in range(300))]

    monkeypatch.setattr("ziro.llm.capabilities.list_models", models)
    s = make_session(active_model="current", active_provider="deepseek")
    con = FakeConsole()
    s.commands.get("model").handler(s, "", con)
    assert s.pending_coro is not None
    await s.pending_coro
    assert len(calls) == 1 and calls[0][0] == "deepseek" and calls[0][1] != loop_thread
    assert "current (deepseek)" in con.text and "/model <name>" in con.text
    assert "model-0" in con.text and "model-10" not in con.text and "290 more" in con.text
    assert "invalid name" not in con.text


def test_model_queues_pending_coro():
    s = make_session()
    res = s.commands.get("model").handler(s, "anthropic/claude-x", FakeConsole())
    assert s.pending_coro is not None
    s.pending_coro.close()


def _seed_m(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    monkeypatch.setattr(
        catalog,
        "_CATALOG",
        {"m": ModelSpec("m", 200000, 8192, frozenset({"max_tokens", "image_url"}))},
    )


def test_model_info_prints_record_with_sources(monkeypatch):
    _seed_m(monkeypatch)
    s = make_session()
    s.active_model, s.active_provider = "m", "openrouter"
    con = FakeConsole()
    s.commands.get("model").handler(s, "info", con)
    assert s.pending_coro is None
    assert "vision: yes (catalog)" in con.text
    assert "context_length: 200000 (catalog)" in con.text
    assert "tools: no (catalog)" in con.text


def test_model_info_lines_unknown_renders_question_mark(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    from ziro_cli.commands.model_info import model_info_lines

    monkeypatch.setattr(catalog, "_CATALOG", {})
    assert "  vision: ? (catalog)" in model_info_lines("z/z", "openrouter")


def test_model_info_lists_tier_sources(monkeypatch):
    import os
    from pathlib import Path

    from ziro_cli.commands.model_info import model_info_lines

    _seed_m(monkeypatch)
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "env/plan")
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_FAST_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "std/model")
    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text("tiers: {openrouter: {execution: cfg/exec}}")
    lines = model_info_lines("m", "openrouter")
    assert "Tiers (openrouter):" in lines
    assert "  planning: env/plan (env)" in lines
    assert "  execution: cfg/exec (config:user)" in lines
    assert "  fast_execution: std/model (default)" in lines


def test_img_is_removed_notice():
    s = make_session()
    con = FakeConsole()
    s.commands.get("img").handler(s, "x.png what is this", con)
    assert s.pending_human is None
    assert "removed" in con.text and "@path" in con.text


def test_save_writes_transcript(tmp_path):
    from langchain_core.messages import AIMessage, HumanMessage

    class FakeSnapshot:
        values = {"messages": [HumanMessage(content="hi"), AIMessage(content="yo")]}

    class FakeGraph:
        def get_state(self, config):
            return FakeSnapshot()

    s = make_session(graph=FakeGraph())
    out = tmp_path / "t.json"
    s.commands.get("save").handler(s, str(out), FakeConsole())
    import json

    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [r["content"] for r in rows] == ["hi", "yo"]


def test_save_on_unreadable_state_writes_empty(tmp_path):
    class FakeGraph:
        def get_state(self, config):
            raise RuntimeError("locked")

    s = make_session(graph=FakeGraph())
    out = tmp_path / "t.json"
    s.commands.get("save").handler(s, str(out), FakeConsole())
    import json

    assert json.loads(out.read_text(encoding="utf-8")) == []


# --------------------------------------------------------------------------- #
# ChatSession rebuilds (stubbed deps)
# --------------------------------------------------------------------------- #

def test_clear_touches_only_thread_and_config():
    s = make_session(llm="LLM", tool_registry="REG", graph="GRAPH")
    old_thread = s.thread_id
    s.clear_thread()
    assert s.thread_id != old_thread
    assert "_" not in s.thread_id and len(s.thread_id) == 32  # pure UUID, no user/agent prefix
    # llm/registry/graph identity unchanged
    assert s.llm == "LLM" and s.tool_registry == "REG" and s.graph == "GRAPH"


def test_switch_thread_no_rebuild_when_resolved_pair_unchanged(monkeypatch):
    """switch_thread resolves a no-choice thread's (provider, model) to the
    agent's current default pair (F: switch_thread light rebind). When that
    resolved pair equals the session's current pair, it's a config-only swap —
    no llm/graph rebuild (mirrors TurnRunner.switch_thread's no-op branch)."""
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda *_: "openrouter")
    monkeypatch.setattr(
        "ziro.core.config.compatible_model", lambda pinned, provider, named_with=None: "default/model"
    )
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda tid: (None, None))
    s = make_session(
        llm="LLM", tool_registry="REG", graph="GRAPH",
        active_provider="openrouter", active_model="default/model",
    )
    s.switch_thread("newthread")
    s.pending_coro.close()  # C2: skip the queued MCP re-sync in this unit test
    assert s.thread_id == "newthread"
    # resolved pair == current pair -> no rebuild
    assert s.llm == "LLM" and s.tool_registry == "REG" and s.graph == "GRAPH"


def test_rebuild_for_agent_reassigns_objects(monkeypatch):
    import ziro_cli.commands.session as sess_mod

    calls: dict[str, Any] = {}

    new_profile = FakeProfile(agent_id="default", model=None, enabled=True)
    new_profile.load_attachment_config = lambda: "ATTACH"  # type: ignore[attr-defined]
    new_profile.load_mcp_config = lambda: McpSelector()  # type: ignore[attr-defined]
    new_profile.load_tool_policy = lambda: ToolPolicy(core_tools=["a"])  # type: ignore[attr-defined]

    monkeypatch.setattr(
        "ziro.core.agent_profiles.get_agent_profile", lambda aid: new_profile
    )
    monkeypatch.setattr(
        "ziro.core.config.get_agent_llm",
        lambda p, reasoning_effort=None: "NEW_LLM",
    )
    monkeypatch.setenv("OPENROUTER_MODEL", "env/model")
    monkeypatch.setattr(
        "ziro.tools.bootstrap.build_local_registry",
        lambda store, profile: "NEW_REG",
    )

    async def fake_mcp(cfg):
        return []

    monkeypatch.setattr("ziro.tools.mcp_client.build_mcp_tools", fake_mcp)
    monkeypatch.setattr(
        "ziro.tools.bootstrap.ingest_mcp_tools", lambda reg, tools: None
    )
    monkeypatch.setattr(
        "ziro.tools.bootstrap.register_subagent_tools",
        lambda reg, ctx, prof: calls.setdefault("subagents", True),
    )
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.SpawnContext",
        lambda **kw: object(),
    )
    monkeypatch.setattr(
        sess_mod, "build_graph",
        lambda llm, store, cp, registry, profile, model=None, provider=None, **_kw: "NEW_GRAPH",
    )

    s = make_session()
    old_thread = s.thread_id
    asyncio.run(s.rebuild_for_agent("default"))

    assert s.profile is new_profile
    assert s.llm == "NEW_LLM"
    assert s.tool_registry == "NEW_REG"
    assert s.graph == "NEW_GRAPH"
    assert s.active_model == "env/model"
    assert s.active_provider == "openrouter"  # new_profile.provider is None → global default
    # N2: switching agent KEEPS the current thread + its history (previously this
    # minted a fresh thread_id, throwing the conversation away).
    assert s.thread_id == old_thread
    assert s.config["configurable"]["agent_id"] == "default"


def test_agent_switch_keeps_flavour_scoped_memory_key():
    """flavour-core (Phase C): memory is keyed by flavour, not by the live
    agent — so a live agent switch WITHIN the same flavour never changes the
    memory-scope key the config carries, even though ``agent_id`` itself does.
    Supersedes the retired N2 agent-pinned memory-key mechanism (a thread's
    memory used to stick to its CREATING agent; now it sticks to its flavour,
    which every member agent already shares)."""
    s = make_session(flavour="research", thread_id="u1_researcher_aaaa1111")
    before = s._make_config()
    assert before["configurable"]["flavour"] == "research"

    # Simulate a live agent switch within the SAME flavour — the heavy async
    # rebuild plumbing (llm/registry/graph) is exercised elsewhere; this
    # isolates the config-shape invariant the memory keying depends on.
    s.profile = FakeProfile(agent_id="analyst")
    after = s._make_config()
    assert after["configurable"]["agent_id"] == "analyst"
    assert after["configurable"]["flavour"] == "research"  # unchanged by the switch


def test_rebuild_for_agent_rejects_disabled(monkeypatch):
    disabled = FakeProfile(agent_id="off", enabled=False)
    monkeypatch.setattr(
        "ziro.core.agent_profiles.get_agent_profile", lambda aid: disabled
    )
    s = make_session()
    with pytest.raises(ValueError, match="disabled"):
        asyncio.run(s.rebuild_for_agent("off"))


def test_rebuild_for_model_reassigns_llm_keeps_registry(monkeypatch):
    import ziro_cli.commands.session as sess_mod

    s = make_session(llm="OLD", tool_registry="REG", graph="OLD_G")
    s.profile.load_compaction_config = lambda: object()  # type: ignore[attr-defined]
    s.profile.load_tool_policy = lambda: ToolPolicy()  # type: ignore[attr-defined]

    monkeypatch.setattr(
        "ziro.compaction.window.resolve_output_budget", lambda m, c, p=None: 1024
    )
    monkeypatch.setattr(
        "ziro.core.config.get_llm",
        lambda m, max_tokens, reasoning_effort=None, provider=None, retry_cfg=None: "NEW_LLM",
    )
    monkeypatch.setattr(
        "ziro.tools.bootstrap.register_subagent_tools", lambda reg, ctx, prof: None
    )
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.SpawnContext", lambda **kw: object()
    )
    monkeypatch.setattr(
        sess_mod, "build_graph",
        lambda llm, store, cp, registry, profile, model=None, provider=None, **_kw: "NEW_G",
    )

    asyncio.run(s.rebuild_for_model("vendor/new-model"))
    assert s.llm == "NEW_LLM"
    assert s.active_model == "vendor/new-model"
    assert s.active_provider == "openrouter"  # inferred from the "vendor/..." id
    assert s.tool_registry == "REG"  # registry identity unchanged
    assert s.graph == "NEW_G"


# --------------------------------------------------------------------------- #
# Shared registry / parity
# --------------------------------------------------------------------------- #

def test_both_entry_points_use_register_builtins():
    # main.py and chat_once.py both build the table from register_builtins; assert
    # the recognised-name set is identical when built the same way.
    r1 = CommandRegistry()
    register_builtins(r1)
    r2 = CommandRegistry()
    register_builtins(r2)
    assert {c.name for c in r1.all()} == {c.name for c in r2.all()}
    # the shipped set: /threads collapsed into /thread as an alias. Flavour is
    # chosen once at launch and is NOT switchable mid-chat, so there is
    # deliberately no /flavour command. F40 adds /reload-skills; F42
    # adds /plugins + /reload-plugins; /new is the dedicated spelling of
    # /thread new (2026-07-15); /memory (D8) lists/forgets project-memory facts;
    # /scratch (2026-07-16) lists/clears the thread's tmp:// scratch dir (21);
    # /sidebar (Task 6) toggles the TUI's right pane (default off). /mode
    # (Task 9, Spec B) shows/switches the agent's execution mode. D91 restores
    # /theme (the UI theme list) as a dedicated command.
    # F44 adds /fork (session branch) and /side (tool-less side question).
    # F58 Task 7 adds /steer and /queue: registered here for /help and the
    # suggestion list only (the front-ends own the queue and the turn flag).
    assert {c.name for c in r1.all()} == {
        "help", "agent", "thread", "model", "img", "save", "quit",
        "voice", "think", "mcp", "skills", "stop",
        "capability", "user", "secrets", "settings", "reload-skills",
        "plugins", "reload-plugins", "new", "memory", "scratch", "sidebar",
        "mode", "tasks", "usage", "clear", "compact", "output-style", "theme", "lsp", "fork", "side",
        "steer", "queue", "login", "logout",
    }


def test_is_stop_command_recognizes_stop_and_alias():
    from ziro_cli.commands.builtins import is_stop_command

    assert is_stop_command("/stop")
    assert is_stop_command("/halt")
    assert is_stop_command("/STOP")          # case-insensitive
    assert is_stop_command("/stop now")      # name + trailing arg
    assert not is_stop_command("stop")       # no slash → plain text
    assert not is_stop_command("/stopwatch") # exact-name match only
    assert not is_stop_command("/quit")


def test_is_safe_while_busy_recognizes_popup_and_help():
    from ziro_cli.commands.builtins import is_safe_while_busy

    assert is_safe_while_busy("/mcp")
    assert is_safe_while_busy("/skills")
    assert is_safe_while_busy("/help")
    assert is_safe_while_busy("/h")
    assert is_safe_while_busy("/MCP")           # case-insensitive
    assert is_safe_while_busy("/mcp github")    # name + trailing arg
    # P2 (instant popups): these popups may now open mid-turn too — the COMMIT
    # of any mutation they trigger is deferred by the front-end, not blocked here.
    assert is_safe_while_busy("/settings")
    assert is_safe_while_busy("/thread")
    assert is_safe_while_busy("/threads")
    assert is_safe_while_busy("/resume")
    assert is_safe_while_busy("/user")
    assert is_safe_while_busy("/voice")
    assert is_safe_while_busy("/thread t")      # arg form too — same command name
    # Popup polish (C): /agent, /model, /capability now open a read-only picker
    # popup too (a committed pick still defers the actual mutation) — same
    # instant-open contract as /thread/settings/user above.
    assert is_safe_while_busy("/agent")
    assert is_safe_while_busy("/agent researcher")  # arg form too — same command name
    assert is_safe_while_busy("/model")
    assert is_safe_while_busy("/model x")
    assert is_safe_while_busy("/capability")
    assert is_safe_while_busy("/cap")
    # flavour is launch-only — there is no /flavour command, so it is not a
    # recognised safe-while-busy popup either.
    assert not is_safe_while_busy("/flavour")
    # turn / session-mutating commands with no popup are NOT safe to run mid-turn
    assert not is_safe_while_busy("/clear")
    assert not is_safe_while_busy("hello")      # plain text


def test_request_stop_cancels_inflight_turn():
    async def go() -> None:
        s = make_session()
        assert s.request_stop() is False  # nothing running

        started = asyncio.Event()

        async def long_turn() -> bool:
            started.set()
            await asyncio.sleep(60)
            return False

        task = asyncio.ensure_future(long_turn())
        s.current_turn = task
        await started.wait()
        assert s.request_stop() is True   # a live turn was cancelled
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

    asyncio.run(go())


def test_stop_command_handler_reports_nothing_running():
    s = make_session()
    console = FakeConsole()
    s.commands.dispatch("/stop", s, console)
    assert "Nothing is running" in console.text


def test_reset_langfuse_swaps_handler_and_rebuilds_config(monkeypatch):
    # A cancelled turn leaves the langfuse handler mid-span; reset_langfuse must hand
    # the session a FRESH handler and rebuild the config so later turns trace cleanly.
    fresh = object()
    import ziro.core.config as cfgmod

    monkeypatch.setattr(cfgmod, "reset_langfuse_handler", lambda: fresh)
    old = object()
    s = make_session(langfuse_handler=old)
    s.reset_langfuse()
    assert s.langfuse_handler is fresh
    assert s.config["callbacks"] == [fresh]


def test_reset_langfuse_is_noop_without_langfuse(monkeypatch):
    # Force the CURRENT env to be unconfigured regardless of what a real dev
    # checkout's .env happens to hold — reset_langfuse_handler() now resolves
    # creds dynamically (that's the fix), so this must pin the env, not rely
    # on frozen import-time constants being empty.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    s = make_session(langfuse_handler=None)
    s.reset_langfuse()  # must not raise
    assert s.langfuse_handler is None


def test_reset_langfuse_turns_on_when_keys_added_mid_session(monkeypatch):
    """Regression: ChatSession.reset_langfuse used to early-return when
    self.langfuse_handler was None, so adding Langfuse keys mid-session via
    /settings silently did nothing ("tracer reset" printed, nothing changed).
    With dynamic creds resolution + the early-return removed, the very next
    reset must actually attach a handler."""
    import sys
    import types

    class _FakeHandler:
        def __init__(self, **kw: Any) -> None:
            self.kwargs = kw

    fake_langfuse = types.ModuleType("langfuse")
    fake_langfuse.Langfuse = lambda **kw: None  # type: ignore[attr-defined]
    fake_langfuse.get_client = lambda: types.SimpleNamespace(flush=lambda: None)  # type: ignore[attr-defined]
    fake_langchain = types.ModuleType("langfuse.langchain")
    fake_langchain.CallbackHandler = _FakeHandler  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "langfuse", fake_langfuse)
    monkeypatch.setitem(sys.modules, "langfuse.langchain", fake_langchain)

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    s = make_session(langfuse_handler=None)
    assert "callbacks" not in s.config

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-live")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-live")
    s.reset_langfuse()

    assert isinstance(s.langfuse_handler, _FakeHandler)
    assert s.config["callbacks"] == [s.langfuse_handler]


def test_reset_langfuse_turns_off_when_keys_removed_mid_session(monkeypatch):
    """The honest-assignment half of the same fix: if the keys are cleared
    mid-session, reset_langfuse must actually drop the stale handler instead
    of falling back to it (the old ``... or self.langfuse_handler``)."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    stale = object()
    s = make_session(langfuse_handler=stale)
    s.reset_langfuse()
    assert s.langfuse_handler is None
    assert "callbacks" not in s.config


def test_voice_command_toggles_session_state():
    s = make_session(voice_session=object(), voice_on=False)
    s.commands.get("voice").handler(s, "on", FakeConsole())
    assert s.voice_on is True
    s.commands.get("voice").handler(s, "off", FakeConsole())
    assert s.voice_on is False
    s.commands.get("voice").handler(s, "", FakeConsole())  # bare toggle
    assert s.voice_on is True


def test_voice_command_no_session_warns():
    s = make_session(voice_session=None, voice_on=False)
    con = FakeConsole()
    s.commands.get("voice").handler(s, "on", con)
    assert s.voice_on is False
    assert "unavailable" in con.text.lower()


def test_voice_command_no_tool_registry_warns_without_offering_setup():
    """B4: with no live tool_registry (e.g. a not-yet-ready session), /voice
    can't build a CapabilityManager either — same message as before, no crash."""
    s = make_session(
        voice_session=None, voice_on=False, tool_registry=None,
        profile=FakeProfile(voice_enabled=False),
    )
    con = FakeConsole()
    s.commands.get("voice").handler(s, "on", con)
    assert s.voice_on is False
    assert "unavailable" in con.text.lower()


def test_voice_offer_setup_accept_runs_capability_add_and_turns_on(monkeypatch):
    """B4: policy disabled → /voice prints what's missing and offers to run the
    F21 capability add; accepting queues it on pending_coro (manager.add is a
    slow, potentially-blocking call), and once it flips the policy the retried
    VoiceSession.build succeeds → voice_on True."""
    from ziro.capabilities import manager as cap_mgr
    from ziro.capabilities.models import AddResult, CapabilityState, InstallEnv
    import ziro.voice.pipeline as voice_pipeline

    add_calls: list[str] = []

    class _FakeManager:
        def __init__(self, profile):
            self.profile = profile

        def describe_missing(self, cap_id):
            return ["voice_policy.yaml disabled"]

        def add(self, cap_id, *, mode="auto"):
            add_calls.append(cap_id)
            self.profile.voice_enabled = True  # simulate the real policy flip
            state = CapabilityState(True, True, True, False)
            env = InstallEnv(False, True, True, True, "pip")
            return AddResult(cap_id, state, [], env)

    monkeypatch.setattr(
        cap_mgr, "build_session_manager",
        lambda profile, registry, store=None, **kw: _FakeManager(profile),
    )

    class _FakeVoiceSession:
        pass

    monkeypatch.setattr(
        voice_pipeline.VoiceSession, "build", staticmethod(lambda cfg: _FakeVoiceSession())
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    s = make_session(
        voice_session=None, voice_on=False, tool_registry=object(),
        profile=FakeProfile(voice_enabled=False),
    )
    con = FakeConsole()
    s.commands.get("voice").handler(s, "on", con)
    assert "voice_policy.yaml disabled" in con.text
    assert s.pending_coro is not None  # the (potentially slow) add is queued
    asyncio.run(s.pending_coro)
    assert add_calls == ["voice-local"]
    assert s.voice_on is True
    assert isinstance(s.voice_session, _FakeVoiceSession)


def test_voice_offer_setup_declined_prints_hint_and_skips_add(monkeypatch):
    """B4: "leave it" — declining never runs the capability add."""
    from ziro.capabilities import manager as cap_mgr

    add_calls: list[str] = []

    class _FakeManager:
        def describe_missing(self, cap_id):
            return ["voice_policy.yaml disabled"]

        def add(self, cap_id, *, mode="auto"):
            add_calls.append(cap_id)
            raise AssertionError("must not run when the user declines")

    monkeypatch.setattr(cap_mgr, "build_session_manager", lambda *a, **k: _FakeManager())
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")

    s = make_session(
        voice_session=None, voice_on=False, tool_registry=object(),
        profile=FakeProfile(voice_enabled=False),
    )
    con = FakeConsole()
    s.commands.get("voice").handler(s, "on", con)
    assert add_calls == []
    assert s.voice_on is False
    assert s.pending_coro is None
    assert "capability add voice-local" in con.text


def test_voice_offer_setup_install_error_reports_and_survives(monkeypatch):
    """B4 review fix: manager.add() RAISES CapabilityInstallError when e.g. the
    pip install fails mid-way. The queued _do_add coroutine must catch it and
    print a failure line — the driver loop only guards pending_coro with a
    ValueError handler, so an uncaught CapabilityInstallError would break the
    REPL loop (the dead-end this feature exists to prevent)."""
    from ziro.capabilities import CapabilityInstallError
    from ziro.capabilities import manager as cap_mgr

    class _FakeManager:
        def describe_missing(self, cap_id):
            return ["faster_whisper not installed"]

        def add(self, cap_id, *, mode="auto"):
            raise CapabilityInstallError("pip failed")

    monkeypatch.setattr(cap_mgr, "build_session_manager", lambda *a, **k: _FakeManager())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    s = make_session(
        voice_session=None, voice_on=False, tool_registry=object(),
        profile=FakeProfile(voice_enabled=False),
    )
    con = FakeConsole()
    s.commands.get("voice").handler(s, "on", con)
    assert s.pending_coro is not None
    asyncio.run(s.pending_coro)  # must complete, not raise
    assert s.voice_on is False
    assert "voice setup failed" in con.text
    assert "pip failed" in con.text


def test_extension_command_registers_and_dispatches():
    # proves the F11/F13/F12 plug-in path: one register call -> appears + dispatches.
    r = CommandRegistry()
    register_builtins(r)
    fired: dict[str, bool] = {}

    def voice_handler(session, arg, console):
        fired["voice"] = True
        return CommandResult()

    r.register(Command("voice", "Toggle voice.", voice_handler, usage="/voice"))
    s = make_session(commands=r)
    assert any(c.name == "voice" for c in r.all())
    res = r.dispatch("/voice on", s, FakeConsole())
    assert res.handled is True and fired.get("voice") is True


# --------------------------------------------------------------------------- #
# Command consolidation — category field + retired-command hints
# --------------------------------------------------------------------------- #

def test_retired_commands_hint_and_consume():
    """A retired name is handled (never reaches the model) and prints its hint."""
    from rich.console import Console

    from ziro_cli.commands.registry import RETIRED_COMMANDS, CommandRegistry

    registry = CommandRegistry()
    console = Console(record=True, width=100)
    for name, hint in RETIRED_COMMANDS.items():
        res = registry.dispatch(f"/{name}", session=None, console=console)  # type: ignore[arg-type]
        assert res.handled and not res.quit
    out = console.export_text()
    assert "removed: a flavour is chosen once at launch" in out


def test_unknown_command_still_falls_through():
    from rich.console import Console

    from ziro_cli.commands.registry import CommandRegistry

    res = CommandRegistry().dispatch("/nosuchcmd", session=None, console=Console())  # type: ignore[arg-type]
    assert res.handled is False


def test_command_category_default():
    from ziro_cli.commands.registry import Command

    cmd = Command("x", "help", lambda s, a, c: None)  # type: ignore[arg-type]
    assert cmd.category == "general"


def test_command_source_default_is_builtin():
    from ziro_cli.commands.registry import Command

    cmd = Command("x", "h", lambda s, a, c: None)  # type: ignore[arg-type]
    assert cmd.source == "builtin"


def test_core_and_plugin_views_partition_by_source():
    from ziro_cli.commands.registry import Command, CommandRegistry

    r = CommandRegistry()
    r.register(Command("help", "h", _noop, source="builtin"))
    r.register(Command("mp:greet", "h", _noop, source="plugin"))
    r.register(Command("mp:bye", "h", _noop, source="plugin"))
    assert [c.name for c in r.core_commands()] == ["help"]
    assert [c.name for c in r.plugin_commands()] == ["mp:bye", "mp:greet"]


def test_group_plugin_commands_groups_by_plugin_id():
    from ziro_cli.commands.registry import Command, group_plugin_commands

    def _pc(name: str) -> Command:
        return Command(name, f"help {name}", _noop, source="plugin")

    cmds = [_pc("ralph-loop:ralph-loop"), _pc("caveman:cs-caveman"),
            _pc("ralph-loop:cancel-ralph")]
    grouped = group_plugin_commands(cmds)
    assert [pid for pid, _ in grouped] == ["caveman", "ralph-loop"]  # ids sorted
    by = dict(grouped)
    # order stable within a plugin (registration order preserved)
    assert [c.name for c in by["ralph-loop"]] == [
        "ralph-loop:ralph-loop", "ralph-loop:cancel-ralph"]


def test_dispatch_runs_plugin_command_under_hash():
    from ziro_cli.commands.registry import Command, CommandRegistry

    fired: dict[str, str] = {}

    def handler(session, arg, console):
        fired["arg"] = arg
        return CommandResult()

    r = CommandRegistry()
    r.register(Command("mp:greet", "h", handler, source="plugin"))
    res = r.dispatch("#mp:greet there", None, FakeConsole())  # type: ignore[arg-type]
    assert res.handled is True
    assert fired["arg"] == "there"


def test_dispatch_redirects_slash_plugin_to_hash():
    from ziro_cli.commands.registry import Command, CommandRegistry

    r = CommandRegistry()
    r.register(Command("mp:greet", "h", _noop, source="plugin"))
    con = FakeConsole()
    res = r.dispatch("/mp:greet", None, con)  # type: ignore[arg-type]
    assert res.handled is True
    assert "use #mp:greet" in con.text


def test_dispatch_redirects_hash_core_to_slash():
    r = CommandRegistry()
    register_builtins(r)
    con = FakeConsole()
    res = r.dispatch("#help", None, con)  # type: ignore[arg-type]
    assert res.handled is True
    assert "use /help" in con.text


def test_dispatch_unknown_hash_falls_through_as_text():
    r = CommandRegistry()
    register_builtins(r)
    res = r.dispatch("#1 priority is speed", None, FakeConsole())  # type: ignore[arg-type]
    assert res.handled is False  # plain text → goes to the agent


def test_group_commands_by_category_orders_sections_per_help_categories():
    """The ONE shared grouping both /help renderers consume (REPL `_help` and
    the TUI HelpModal): sections follow HELP_CATEGORIES order, unknown
    categories sort last (first-seen order), and commands keep their
    registration order within a section."""
    from ziro_cli.commands.registry import (
        HELP_CATEGORIES,
        Command,
        group_commands_by_category,
    )

    def _cmd(name: str, category: str) -> Command:
        return Command(name, f"help for {name}", lambda s, a, c: None,  # type: ignore[arg-type]
                       category=category)

    cmds = [
        _cmd("z-custom", "mystery"),       # unknown category → last
        _cmd("save", "transcript"),
        _cmd("quit", "control"),
        _cmd("agent", "session"),
        _cmd("thread", "session"),         # same section — keeps this order
        _cmd("model", "config"),
    ]
    grouped = group_commands_by_category(cmds)
    assert [cat for cat, _ in grouped] == [
        "session", "config", "transcript", "control", "mystery"
    ]
    # Known sections really do follow HELP_CATEGORIES' relative order.
    known = [cat for cat, _ in grouped if cat in HELP_CATEGORIES]
    assert known == sorted(known, key=HELP_CATEGORIES.index)
    by_cat = dict(grouped)
    assert [c.name for c in by_cat["session"]] == ["agent", "thread"]
    assert [c.name for c in by_cat["mystery"]] == ["z-custom"]


def test_repl_resume_renders_plugin_chip(monkeypatch):
    from langchain_core.messages import HumanMessage

    from ziro_cli.commands.builtins import _print_resume_history

    s = make_session()
    tagged = HumanMessage(
        content="[Context...]\n\nBIG TEMPLATE that must not print",
        additional_kwargs={"ziro_plugin_command": "mp:go", "ziro_plugin_args": "x"})

    async def _fake_msgs():
        return [tagged]

    s.get_state_messages = _fake_msgs  # type: ignore[method-assign]
    con = FakeConsole()
    asyncio.run(_print_resume_history(s, con))
    assert "▶ plugin · mp:go: x" in con.text
    assert "BIG TEMPLATE" not in con.text


def test_repl_resume_attached_line_and_skips_synthetic():
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro_cli.commands.builtins import _print_resume_history

    s = make_session()
    real = HumanMessage(
        content=[{"type": "text", "text": "look @a.png @b.py"},
                 {"type": "image", "ziro_media": "k", "ziro_name": "a.png"}],
        additional_kwargs={"ziro_refs": [{"rel": "b.py", "kind": "text"}]})
    followup = HumanMessage(content="MEDIA FOLLOWUP BODY",
                            additional_kwargs={"ziro_media_followup": True})
    expand = AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}],
                       additional_kwargs={"ziro_ref_expand": True})

    async def _fake_msgs():
        return [real, expand, followup, AIMessage(content="done")]

    s.get_state_messages = _fake_msgs  # type: ignore[method-assign]
    con = FakeConsole()
    asyncio.run(_print_resume_history(s, con))
    assert "look @a.png @b.py" in con.text
    assert "attached: b.py, a.png" in con.text
    assert "done" in con.text
    assert "MEDIA FOLLOWUP BODY" not in con.text


def test_new_command_starts_fresh_thread():
    # /new is the dedicated spelling of /thread new (2026-07-15 design).
    s = make_session()
    old = s.thread_id
    s.commands.get("new").handler(s, "", FakeConsole())
    assert s.thread_id != old
    assert s.config["configurable"]["thread_id"] == s.thread_id


def test_new_and_thread_new_are_equivalent():
    # Both spellings must run ONE implementation — no drift.
    a, b = make_session(), make_session()
    a.commands.get("new").handler(a, "", FakeConsole())
    b.commands.get("thread").handler(b, "new", FakeConsole())
    assert a.thread_id != "u1_researcher_abc123"
    assert b.thread_id != "u1_researcher_abc123"


def test_new_is_safe_while_busy():
    # /new mid-turn must DEFER like /thread new, not be dropped by the busy guard.
    from ziro_cli.commands.builtins import is_safe_while_busy

    assert is_safe_while_busy("/new")


def test_new_registered_under_session_category():
    s = make_session()
    cmd = s.commands.get("new")
    assert cmd is not None
    assert cmd.category == "session"
    assert cmd.source == "builtin"


@pytest.mark.parametrize("arg", ["", "today", "7d", "30d", "all", "chat", "all today"])
async def test_repl_usage_periods_and_a_wrong_word(arg, monkeypatch):
    from io import StringIO

    from rich.console import Console

    from ziro_cli import usage_report

    session = make_session()
    console = Console(file=StringIO(), width=84, record=True)
    reads = []
    read = usage_report.read_usage

    def track(period, *, thread_id):
        reads.append((period, thread_id))
        return read(period, thread_id=thread_id)

    monkeypatch.setattr(usage_report, "read_usage", track)
    assert session.commands.dispatch("/usage " + arg, session, console).handled
    assert session.pending_coro is not None
    await session.pending_coro
    if arg in ("chat", "all today"):
        assert not reads and usage_report.USAGE_LINE in console.export_text()
    else:
        assert reads == [(arg or "chat", session.thread_id)]
        assert "No usage recorded" in console.export_text()
