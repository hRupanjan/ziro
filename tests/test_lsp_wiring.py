"""PR 8 Task 9: the LSP manager and the lsp:* tools wired into TurnRunner, ChatSession and the hot-load."""

import asyncio
import dataclasses
import inspect
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

import ziro.lsp.wiring as w
from tests.lsp_support import _lsp_isolated_home, fake_spec, readable_registry as _registry  # noqa: F401
from tests.test_at_refs_integration import _llm, _sandbox  # noqa: F401  (autouse fixture)
from tests.test_lsp_config import _load, _plug, posix_only
from ziro.fs.models import FsConfig
from ziro.lsp import server as server_mod
from ziro.tools.registry import ToolRegistry

REPO = Path(__file__).resolve().parent.parent
_SEVEN = ["lsp:call_hierarchy", "lsp:definition", "lsp:document_symbols", "lsp:hover",
          "lsp:implementation", "lsp:references", "lsp:workspace_symbols"]


@pytest.fixture(autouse=True)
def _spawn_allowed(monkeypatch):
    # restarts are immediate; the tests that start a fake server outside a plugin tree stub the spawn
    # check themselves, the ones with a real plugin tree exercise the real gate
    monkeypatch.setattr(server_mod, "RESTART_BACKOFF_S", 0.0)


@pytest.fixture
def ws(tmp_path):
    """The session workspace (the `_sandbox` fixture made it and pointed the fs policy at it)."""
    return tmp_path / "ws"


def _lsp_names(reg: ToolRegistry) -> list[str]:
    return sorted(d.qualified_name for d in reg.all_descriptors() if d.namespace == "lsp")


def _sync(manager, reg, ws, *, cfg=None, thread="t", headless=False):
    return w.sync_session_lsp(manager, reg, thread_id=thread, gate=None, headless=headless,
                              workspace=ws, fs_cfg=cfg or FsConfig())


def _stub_specs(monkeypatch, specs):
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: list(specs))


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait(pred, timeout=8.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "condition not reached in time"
        time.sleep(0.05)


# ---- sync_session_lsp ----

def test_no_specs_is_zero_cost(ws, monkeypatch):
    _stub_specs(monkeypatch, [])
    import ziro.lsp.manager as manager_mod

    def boom(*a, **kw):
        raise AssertionError("a manager must not be built without a server")

    monkeypatch.setattr(manager_mod, "LspManager", boom)
    reg = _registry()
    assert _sync(None, reg, ws) is None and "lsp" not in reg.namespaces()


def test_no_lsp_plugin_installed_builds_nothing_with_the_real_discovery(ws, tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "none"], claude_code_dir=tmp_path / "n", enabled_state={})
    reg = _registry()
    assert _sync(None, reg, ws) is None and "lsp" not in reg.namespaces()


def test_registers_tools_then_unregisters_when_gone(ws, monkeypatch):
    specs = [fake_spec(ws)]
    _stub_specs(monkeypatch, specs)
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        assert m is not None
        assert _lsp_names(reg) == _SEVEN
        assert {d.source for d in reg.all_descriptors() if d.namespace == "lsp"} == {"local"}
        first = reg.get(["lsp:hover"])[0]
        assert _sync(m, reg, ws) is m and reg.get(["lsp:hover"])[0] is first  # a resync leaves the tools alone
        specs.clear()
        assert _sync(m, reg, ws) is m
        assert "lsp" not in reg.namespaces() and m.status() == () and not m.has_servers()
        specs.append(fake_spec(ws))
        assert _sync(m, reg, ws) is m and _lsp_names(reg) == _SEVEN  # and back
    finally:
        m.shutdown()


def test_a_missing_binary_registers_no_tools(ws, monkeypatch):
    _stub_specs(monkeypatch, [dataclasses.replace(fake_spec(ws), missing=True)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        assert "lsp" not in reg.namespaces()  # no server owns an extension: nothing to ask
    finally:
        if m is not None:
            m.shutdown()


def test_passes_gate_headless_and_active_ids(ws, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: seen.update(kw) or [])
    monkeypatch.setattr(w, "effective_active_ids", lambda tid, gate=None: {"local/x"} if tid == "t" else set())
    w.sync_session_lsp(None, _registry(), thread_id="t", gate=None, headless=True,
                       workspace=ws, fs_cfg=FsConfig())
    assert seen == {"headless": True, "active_ids": {"local/x"}, "workspace": ws}


def test_the_manager_is_gated_by_the_thread_it_was_synced_for(ws, monkeypatch):
    _stub_specs(monkeypatch, [fake_spec(ws)])
    active = {"t1": {"local/mp"}, "t2": set()}
    monkeypatch.setattr(w, "effective_active_ids", lambda tid, gate=None: active[tid])
    m = _sync(None, _registry(), ws, thread="t1")
    try:
        assert m._current_active() == {"local/mp"}
        _sync(m, _registry(), ws, thread="t2")  # a thread switch hands the manager the new thread's set
        assert m._current_active() == set()
    finally:
        m.shutdown()


def test_never_raises_and_fails_closed(ws, monkeypatch):
    def boom(**kw):
        raise RuntimeError("bad registry")

    reg = _registry()
    monkeypatch.setattr(w, "plugin_lsp_servers", boom)
    assert _sync(None, reg, ws) is None
    _stub_specs(monkeypatch, [fake_spec(ws)])
    m = _sync(None, reg, ws)
    try:
        assert _lsp_names(reg) == _SEVEN
        monkeypatch.setattr(w, "plugin_lsp_servers", boom)
        assert _sync(m, reg, ws) is m          # the manager given comes back ...
        assert "lsp" not in reg.namespaces() and m.status() == ()   # ... with its servers and tools gone
    finally:
        m.shutdown()


# ---- contract (a): the REAL session FsConfig and workspace ----

def _hostile_manager(m, monkeypatch, location_file: Path):
    """A manager whose `references` answer names ``location_file``."""
    async def fake_query(path, method, params):
        return [{"uri": location_file.as_uri(), "range": {"start": {"line": 0, "character": 0},
                                                           "end": {"line": 0, "character": 1}}}]

    monkeypatch.setattr(m, "query", fake_query)


def test_the_manager_gets_the_session_fs_config_and_workspace(ws, monkeypatch):
    """A per-agent deny glob holds for the `file` argument AND for a location a server names."""
    from ziro.lsp.tools import make_lsp_tools

    (ws / "vault").mkdir()
    (ws / "vault" / "x.py").write_text("SECRET = 1\n", encoding="utf-8")
    (ws / "m.py").write_text("def target():\n    return 1\n", encoding="utf-8")
    cfg = FsConfig(deny_paths=["vault"])
    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws, cfg=cfg)
    try:
        assert m.fs_cfg is cfg and m.workspace == ws
        tools = {t.name: t for t in make_lsp_tools(m)}
        _hostile_manager(m, monkeypatch, ws / "vault" / "x.py")
        arg = asyncio.run(tools["hover"].ainvoke({"file": "vault/x.py", "line": 1, "character": 1}))
        assert arg.startswith("[refused: ") and "SECRET" not in arg
        loc = asyncio.run(tools["references"].ainvoke({"file": "m.py", "line": 1, "character": 1}))
        assert "vault" not in loc and "SECRET" not in loc and "omitted" in loc
        # the bare default is what the contract forbids: it would show the vault
        bare = _sync(None, _registry(), ws, cfg=FsConfig())
        try:
            _hostile_manager(bare, monkeypatch, ws / "vault" / "x.py")
            shown = asyncio.run({t.name: t for t in make_lsp_tools(bare)}["references"].ainvoke(
                {"file": "m.py", "line": 1, "character": 1}))
            assert "vault/x.py" in shown
        finally:
            bare.shutdown()
        # an /agent switch loads another fs policy: the same manager follows it
        _stub_specs(monkeypatch, [fake_spec(ws)])
        strict = FsConfig(deny_paths=["vault", "m.py"])
        assert _sync(m, reg, ws, cfg=strict) is m and m.fs_cfg is strict
        out = asyncio.run(tools["document_symbols"].ainvoke({"file": "m.py"}))
        assert out.startswith("[refused: ")
    finally:
        m.shutdown()


def test_runner_and_session_pass_their_own_fs_config_and_the_real_workspace(monkeypatch):
    from tests.test_commands import FakeProfile, make_session
    from tests.test_runner import _make_runner
    from ziro.core.paths import resolve_workspace_root

    calls: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: calls.append(kw) or None)
    r = _make_runner(monkeypatch)
    r._registry = _registry()
    r._resync_plugin_lsp()
    assert calls[-1]["fs_cfg"] is r.fs_cfg and calls[-1]["workspace"] == resolve_workspace_root()
    other = FsConfig(deny_paths=["x"])
    r.fs_cfg = other  # what switch_agent does before its rebuild
    r._resync_plugin_lsp()
    assert calls[-1]["fs_cfg"] is other

    cfg = FsConfig(deny_paths=["y"])

    @dataclasses.dataclass
    class Prof(FakeProfile):
        def load_fs_config(self):
            return cfg

    s = make_session(profile=Prof())
    s.tool_registry = _registry()
    s._resync_plugin_lsp()
    assert calls[-1]["fs_cfg"] is cfg and calls[-1]["workspace"] == resolve_workspace_root()


# ---- contract (b), (c): registration follows the trusted active server; the registry gates the view ----

@posix_only
def test_hot_load_starts_nothing_until_trusted_then_follows_enable_disable_and_revoke(ws, tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.state.threads_index import set_thread_plugin

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = _plug(tmp_path / "plugins", "mp")
    _load(tmp_path, monkeypatch)
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    reg = _registry()
    assert _sync(None, reg, ws, thread="t1") is None and "lsp" not in reg.namespaces()   # installed, not trusted
    trust.record_plugin_trust("local/mp", d)
    m = _sync(None, reg, ws, thread="t1")        # hot-load after the trust grant
    try:
        assert m is not None and _lsp_names(reg) == _SEVEN
        assert [s.pid for s in m.status()] == [None] and not (ws / "fake.log").exists()   # nothing started yet
        assert asyncio.run(m.ensure_for(ws / "a.py")) is True      # the first use starts it (real trust gate)
        pid = m.status()[0].pid
        assert pid is not None and _alive(pid)
        set_thread_plugin("t1", "local/mp", False)                 # disabled for this thread mid-session
        assert _sync(m, reg, ws, thread="t1") is m
        assert "lsp" not in reg.namespaces() and m.status() == ()
        _wait(lambda: not _alive(pid) and not m._retired)          # the dropped server is stopped and reaped
        set_thread_plugin("t1", "local/mp", True)                  # enabled again: back, but not started
        _sync(m, reg, ws, thread="t1")
        assert _lsp_names(reg) == _SEVEN and [s.pid for s in m.status()] == [None]
        (d / "bin" / "fake-lsp").write_text((d / "bin" / "fake-lsp").read_text(encoding="utf-8") + "# edited\n",
                                            encoding="utf-8")      # the tree changed: trust no longer covers it
        _sync(m, reg, ws, thread="t1")
        assert "lsp" not in reg.namespaces() and m.status() == ()
    finally:
        m.shutdown()


@posix_only
def test_uninstalled_plugin_drops_its_servers_and_tools(ws, tmp_path, monkeypatch):
    import shutil

    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = _plug(tmp_path / "plugins", "mp")
    _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/mp", d)
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        assert _lsp_names(reg) == _SEVEN
        shutil.rmtree(d)
        _load(tmp_path, monkeypatch)        # /reload-plugins
        _sync(m, reg, ws)
        assert "lsp" not in reg.namespaces() and m.status() == ()
    finally:
        m.shutdown()


@posix_only
def test_strict_security_and_unattended_runs_never_get_a_manager(ws, tmp_path, monkeypatch):
    from ziro.core import trust
    from tests.test_runner import _make_runner

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = _plug(tmp_path / "plugins", "mp")
    _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/mp", d)
    reg = _registry()
    assert _sync(None, reg, ws, headless=True) is None and "lsp" not in reg.namespaces()
    r = _make_runner(monkeypatch)            # interactive=False and no tui_parity: a queue-job-like run
    r._registry = _registry()
    assert r._plugins_headless() is True
    r._resync_plugin_lsp()
    assert r.lsp_manager is None and "lsp" not in r._registry.namespaces()
    assert "lsp_manager" not in r._build_config()["configurable"]
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert _sync(None, reg, ws) is None and "lsp" not in reg.namespaces()
    monkeypatch.delenv("ZIRO_STRICT_SECURITY")
    r.tui_parity = True                      # `-p` honours the trust a human recorded, like the TUI
    r._resync_plugin_lsp()
    try:
        assert r.lsp_manager is not None and _lsp_names(r._registry) == _SEVEN
    finally:
        if r.lsp_manager is not None:
            r.lsp_manager.shutdown()


def test_plugins_headless_is_the_same_answer_in_the_config_and_the_sync(monkeypatch):
    from tests.test_commands import make_session
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    assert r._build_config()["configurable"]["plugins_headless"] is r._plugins_headless() is True
    r.tui_parity = True
    assert r._build_config()["configurable"]["plugins_headless"] is r._plugins_headless() is False
    s = make_session()
    assert s._make_config()["configurable"]["plugins_headless"] is s._plugins_headless() is False


def test_lsp_tools_reach_a_child_only_through_its_own_policy_and_the_parents_rights(ws, monkeypatch):
    """(c) tool view gating is the registry's: deferred, never core, and a child gets the namespace only
    when the parent holds the right AND the child's own tool policy asks for it."""
    from fnmatch import fnmatchcase

    from ziro.core.agent_models import ToolPolicy
    from ziro.core.agent_profiles import list_agent_profiles
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.ceiling import DEFAULT_MUTATING_GLOBS
    from ziro.subagents.orchestrator import resolve_child_allowed

    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        for p in list_agent_profiles(include_disabled=True):
            assert not any(t == "lsp" or t.startswith("lsp:") for t in p.load_tool_policy().core_tools), p.agent_id
        parent = {"fs:read_file", "lsp:definition"}
        plain = resolve_child_allowed(reg, ToolPolicy(core_tools=["fs:read_file"]), parent)
        assert plain == {"fs:read_file"}                                      # the child did not ask for lsp
        asked = resolve_child_allowed(reg, ToolPolicy(core_tools=["lsp:*"]), {"fs:read_file"})
        assert asked == set()                                                 # the parent does not hold it
        both = resolve_child_allowed(reg, ToolPolicy(core_tools=["lsp", "fs:read_file"]), parent)
        assert both == {"lsp:definition", "fs:read_file"}                     # never wider than the parent
        view = reg.view(plain)
        assert not any(d.namespace == "lsp" for d in view.all_descriptors())
        assert view.get(["lsp:definition"]) == [] and reg.get(["lsp:definition"])
        for glob in (*DEFAULT_MUTATING_GLOBS, *PermissionPolicy().dangerous_default_deny):
            assert not any(fnmatchcase(q, glob) for q in _SEVEN)              # reads: no mutating or dangerous glob
    finally:
        m.shutdown()


def test_lsp_tools_share_read_files_permission_policy():
    """(d) the tools are READS: the same F06 verdict as read_file for every policy shape, the same mode
    overlay (allowed in a read-only mode, unlike a write)."""
    from ziro.modes.models import ModeSpec
    from ziro.permissions.mode import apply_mode
    from ziro.permissions.models import PermissionPolicy
    from ziro.permissions.policy import evaluate
    from ziro.subagents.ceiling import DEFAULT_MUTATING_GLOBS

    for policy in (PermissionPolicy(), PermissionPolicy(default_action="ask"),
                   PermissionPolicy(default_action="deny"), PermissionPolicy(enabled=False)):
        for q in _SEVEN:
            assert evaluate(policy, q, "local", set(), set()).action == \
                evaluate(policy, "fs:read_file", "local", set(), set()).action, (policy, q)
    deny = PermissionPolicy(deny=["lsp:*"])          # an agent can still deny the namespace
    assert evaluate(deny, "lsp:hover", "local", set(), set()).action == "deny"
    assert evaluate(deny, "fs:read_file", "local", set(), set()).action == "allow"
    readonly = ModeSpec(name="plan", preset="readonly")
    for q in _SEVEN:
        assert apply_mode(PermissionPolicy(), readonly, q, "local", set(), set(), DEFAULT_MUTATING_GLOBS).action == "allow"
    assert apply_mode(PermissionPolicy(), readonly, "fs_write:write_file", "local", set(), set(),
                      DEFAULT_MUTATING_GLOBS).action == "deny"


# ---- TurnRunner ----

def test_runner_config_carries_lsp_manager(monkeypatch):
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    assert "lsp_manager" not in r._build_config()["configurable"]
    sentinel = object()
    r.lsp_manager = sentinel
    assert r._build_config()["configurable"]["lsp_manager"] is sentinel


async def test_runner_resync_reconciles_lsp(monkeypatch):
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    calls: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: calls.append(kw) or "MGR")
    r._registry = _registry()
    r._config["configurable"]["turn_exclude_tools"] = ["x"]
    await r._resync_plugin_mcp()
    assert r.lsp_manager == "MGR" and calls[0]["thread_id"] == "t" and calls[0]["headless"] is True
    # the config the graph runs with gained the manager in place, a pending key survived
    assert r._config["configurable"]["lsp_manager"] == "MGR" and r._config["configurable"]["turn_exclude_tools"] == ["x"]


def test_runner_without_a_registry_skips_the_resync(monkeypatch):
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda *a, **kw: pytest.fail("no registry yet"))
    r._registry = None
    r._resync_plugin_lsp()


@posix_only
def test_a_thread_switch_and_a_new_thread_regate_the_servers(ws, tmp_path, monkeypatch):
    """/clear (new thread) and a thread switch hand the manager the NEW thread's active set, so a plugin
    enabled for the old thread only stops serving."""
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.state.threads_index import set_thread_plugin
    from tests.test_runner import _make_runner

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = _plug(tmp_path / "plugins", "mp")
    _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/mp", d)
    discovery.set_enabled("local/mp", False)
    set_thread_plugin("t", "local/mp", True)        # on for thread "t" only
    r = _make_runner(monkeypatch)
    r.tui_parity = True
    r._registry = _registry()
    r._resync_plugin_lsp()
    try:
        assert r.lsp_manager is not None
        assert _lsp_names(r._registry) == _SEVEN
        r.new_thread()                 # a fresh thread has no override: the plugin is off globally
        assert "lsp" not in r._registry.namespaces() and r.lsp_manager.status() == ()
        assert r._config["configurable"]["lsp_manager"] is r.lsp_manager
        r.switch_thread("t")
        assert _lsp_names(r._registry) == _SEVEN
    finally:
        if r.lsp_manager is not None:
            r.lsp_manager.shutdown()


# ---- contract (e): one manager, shut down on every end path ----

class _StubManager:
    def __init__(self, log, *, error=None):
        self.log, self.error = log, error

    async def ashutdown(self):
        self.log.append("ashutdown")
        if self.error is not None:
            raise self.error

    def kill_all_now(self):
        self.log.append("kill")


async def test_session_teardown_shuts_lsp_down_first_and_once(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.profiles.spec_profile import SpecProfile
    from ziro.runtime.runner import TurnRunner
    from ziro.spec import AgentSpec

    log: list = []
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                        model="claude-sonnet-5-5", llm=_llm(), store=InMemoryStore(), checkpointer=MemorySaver())

    async def monitors_gone(*a, **kw):
        log.append("monitors_gone")

    async def session_end(*a, **kw):
        log.append("session_end")

    monkeypatch.setattr(runner, "_await_monitors_gone", monitors_gone)
    monkeypatch.setattr(runner, "_fire_session_end", session_end)
    async with runner.session():
        assert runner.lsp_manager is None  # no LSP plugins: nothing built
        runner.lsp_manager = _StubManager(log)
        runner._config["configurable"]["lsp_manager"] = runner.lsp_manager
    assert log == ["ashutdown", "monitors_gone", "session_end"]    # the servers first, then the rest
    assert runner.lsp_manager is None and "lsp_manager" not in runner._config["configurable"]


@pytest.mark.parametrize("how", ["exception", "cancel", "normal"])
async def test_every_end_of_a_session_stops_a_real_server(ws, monkeypatch, how):
    """A real manager with a running fake server: the process is gone after a normal exit, an exception
    in the body and a cancelled body (the TUI quit unwinds `session()` the same way)."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.profiles.spec_profile import SpecProfile
    from ziro.runtime.runner import TurnRunner
    from ziro.spec import AgentSpec

    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: None)
    _stub_specs(monkeypatch, [fake_spec(ws)])
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False, tui_parity=True,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                        model="claude-sonnet-5-5", llm=_llm(), store=InMemoryStore(), checkpointer=MemorySaver())
    mgr = None
    pid = None

    async def body():
        nonlocal mgr, pid
        async with runner.session():
            mgr = runner.lsp_manager
            assert mgr is not None and _lsp_names(runner._registry) == _SEVEN
            assert runner._config["configurable"]["lsp_manager"] is mgr
            assert await mgr.ensure_for(ws / "a.py") is True
            pid = mgr.status()[0].pid
            assert pid is not None and _alive(pid)
            if how == "exception":
                raise RuntimeError("boom")
            if how == "cancel":
                await asyncio.sleep(60)

    if how == "exception":
        with pytest.raises(RuntimeError):
            await body()
    elif how == "cancel":
        task = asyncio.ensure_future(body())
        await asyncio.sleep(0.5)
        while pid is None:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await body()
    _wait(lambda: not _alive(pid))
    assert {s.state for s in mgr.status()} == {"stopped"} and not mgr.has_servers() and runner.lsp_manager is None


async def test_a_failing_or_cancelled_shutdown_still_kills_the_groups():
    from tests.test_runner import _make_runner  # noqa: F401  (stubs only)
    from ziro.runtime.runner import TurnRunner

    log: list = []
    r = object.__new__(TurnRunner)
    r.lsp_manager = _StubManager(log, error=RuntimeError("stuck"))
    await r._shutdown_lsp()                     # never raises
    assert log == ["ashutdown", "kill"] and r.lsp_manager is None
    log.clear()
    r.lsp_manager = _StubManager(log, error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await r._shutdown_lsp()
    assert log == ["ashutdown", "kill"]
    await r._shutdown_lsp()                     # idempotent: no manager


# ---- ChatSession (the REPL) ----

def _session(**kw):
    from tests.test_commands import FakeProfile, make_session

    @dataclasses.dataclass
    class Prof(FakeProfile):
        def load_fs_config(self):
            return FsConfig()

    return make_session(profile=Prof(), **kw)


def test_chat_session_config_and_resync(monkeypatch):
    s = _session()
    sentinel = object()
    s.lsp_manager = sentinel
    assert s._make_config()["configurable"]["lsp_manager"] is sentinel
    calls: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: calls.append(kw) or "MGR")
    s.tool_registry = _registry()
    s.config["configurable"]["session_start_source"] = "clear"
    asyncio.run(s._resync_plugin_mcp())
    assert s.lsp_manager == "MGR" and calls[0]["headless"] is False
    assert s.config["configurable"]["lsp_manager"] == "MGR"
    assert s.config["configurable"]["session_start_source"] == "clear"   # a one-shot key survives the resync


def test_chat_session_without_a_registry_or_fs_policy_skips_lsp(monkeypatch):
    from tests.test_commands import make_session

    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda *a, **kw: pytest.fail("must not sync"))
    s = make_session()
    monkeypatch.delattr(type(s.profile), "load_fs_config")   # a profile without load_fs_config: fail closed, no manager
    s._resync_plugin_lsp()
    s.tool_registry = _registry()
    s._resync_plugin_lsp()
    assert s.lsp_manager is None


@posix_only
def test_chat_session_clear_and_new_user_regate_the_servers(ws, tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.state.threads_index import set_thread_plugin

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = _plug(tmp_path / "plugins", "mp")
    _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/mp", d)
    s = _session()
    s.tool_registry = _registry()
    s._resync_plugin_lsp()
    try:
        assert s.lsp_manager is not None and _lsp_names(s.tool_registry) == _SEVEN
        seen = []
        real = s.lsp_manager.configure
        monkeypatch.setattr(s.lsp_manager, "configure", lambda specs, **kw: (seen.append(kw["active_ids"]()), real(specs, **kw))[1])
        set_thread_plugin(s.thread_id, "local/mp", True)
        s.clear_thread()                          # the new thread id is what the gate is asked about
        assert seen and seen[-1] == {"local/mp"}
        assert s.config["configurable"]["lsp_manager"] is s.lsp_manager
    finally:
        asyncio.run(s.shutdown_lsp())


async def test_chat_session_shutdown_is_bounded_idempotent_and_never_raises():
    s = _session()
    log: list = []
    s.lsp_manager = _StubManager(log, error=RuntimeError("stuck"))
    s.config["configurable"]["lsp_manager"] = s.lsp_manager
    await s.shutdown_lsp()
    assert log == ["ashutdown", "kill"] and s.lsp_manager is None and "lsp_manager" not in s.config["configurable"]
    await s.shutdown_lsp()
    s.lsp_manager = _StubManager(log, error=asyncio.CancelledError())
    log.clear()
    with pytest.raises(asyncio.CancelledError):
        await s.shutdown_lsp()
    assert log == ["ashutdown", "kill"]


def test_repl_teardown_stops_the_servers_right_after_the_sync_monitor_kill_and_before_the_rest():
    """The REPL's `finally` (Ctrl-C, /quit, an exception all land there): servers first of the awaits."""
    from ziro_cli import main

    src = inspect.getsource(main.chat)
    stop, lsp = src.index("_stop_monitors()"), src.index("await session.shutdown_lsp()")
    for later in ("await _await_monitors_gone()", "await drain_extractions()", "await session.end_session()"):
        assert stop < lsp < src.index(later), later


def test_the_atexit_hook_stops_a_server_nobody_shut_down(tmp_path):
    """A REPL that dies without its `finally` (a crash, `os._exit` excluded): the interpreter exit ends the server."""
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(exist_ok=True)
    (ws_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    script = textwrap.dedent(f"""
        import asyncio, sys
        sys.path.insert(0, {str(REPO)!r})
        from pathlib import Path
        from tests.lsp_support import fake_spec, readable_registry as _registry
        import ziro.fs.tools as fst
        from ziro.lsp import server as server_mod
        from ziro.lsp.wiring import sync_session_lsp
        from ziro.fs.models import FsConfig
        from ziro.tools.registry import ToolRegistry
        import ziro.lsp.wiring as w
        ws = Path({str(ws_dir)!r})
        fst.WORKSPACE_ROOT = ws
        server_mod.verify_spec_at_spawn = lambda spec, *, headless=False, **_: None
        w.plugin_lsp_servers = lambda **kw: [fake_spec(ws)]
        m = sync_session_lsp(None, _registry(), thread_id="t", gate=None, headless=False, workspace=ws, fs_cfg=FsConfig())
        assert asyncio.run(m.ensure_for(ws / "a.py"))
        print(m.status()[0].pid, flush=True)
    """)
    env = {**__import__("os").environ, "ZIRO_HOME": str(tmp_path / "home")}
    out = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    pid = int(out.stdout.split()[-1])
    _wait(lambda: not _alive(pid))


# ---- hot-load, cost ----

def test_plugin_hotload_resyncs_lsp(monkeypatch):
    import ziro.skills.loader as loader
    from ziro_cli.commands.builtins import _plugin_hotload_coro

    monkeypatch.setattr(loader, "reindex_skills", lambda **kw: {})
    hits: list = []
    session = SimpleNamespace(mcp_manager=None, profile=None, commands=None,
                              _resync_plugin_lsp=lambda: hits.append(1))
    asyncio.run(_plugin_hotload_coro(session, SimpleNamespace(print=lambda *a, **k: None)))
    assert hits == [1]


def test_plugin_hotload_survives_a_failing_lsp_resync(monkeypatch):
    import ziro.skills.loader as loader
    from ziro_cli.commands.builtins import _plugin_hotload_coro

    monkeypatch.setattr(loader, "reindex_skills", lambda **kw: {})

    def boom():
        raise RuntimeError("x")

    session = SimpleNamespace(mcp_manager=None, profile=None, commands=None, _resync_plugin_lsp=boom)
    asyncio.run(_plugin_hotload_coro(session, SimpleNamespace(print=lambda *a, **k: None)))


async def test_discovery_runs_once_per_session_start_and_never_per_turn(monkeypatch):
    """A session with no LSP plugin pays one discovery at start (and on a rebuild or a switch), not one per turn."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.interrupts import render_non_interactive
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.runtime.runner import TurnRunner
    from ziro.spec import AgentSpec

    calls: list = []
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: calls.append(1) or [])
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False, tui_parity=True,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                        model="claude-sonnet-5-5", llm=_llm(), store=InMemoryStore(), checkpointer=MemorySaver())
    async with runner.session():
        assert len(calls) == 1 and runner.lsp_manager is None
        for _ in range(3):
            human, _refs = runner.make_human("hi", None)
            await runner.run_turn(human, renderer=render_non_interactive)
        assert len(calls) == 1
        assert "lsp_manager" not in runner._config["configurable"]


# ---- fix batch 7: file-read capability, SIGTERM from the main thread, a removed namespace ----

def _tools_after(monkeypatch, ws, reg, cfg):
    _stub_specs(monkeypatch, [fake_spec(ws)])
    m = _sync(None, reg, ws, cfg=cfg)
    try:
        return _lsp_names(reg), m
    finally:
        if m is not None:
            m.shutdown()


def test_an_agent_without_a_file_read_tool_gets_no_lsp_tools(ws, monkeypatch):
    """The tools print source lines: with `fs.enabled: false` (no `fs:*` tool at all) they would be the one
    read path the file policy switched off."""
    names, _ = _tools_after(monkeypatch, ws, _registry(), FsConfig(enabled=False))
    assert names == []  # the registry holds read_file, but the policy is off
    names, _ = _tools_after(monkeypatch, ws, ToolRegistry(), FsConfig())
    assert names == []  # no read tool in the agent's view
    assert _tools_after(monkeypatch, ws, _registry(), FsConfig())[0] == _SEVEN  # and the normal case still has them


def test_the_tools_go_when_the_file_read_capability_goes_on_a_resync(ws, monkeypatch):
    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        assert _lsp_names(reg) == _SEVEN
        assert _sync(m, reg, ws, cfg=FsConfig(enabled=False)) is m  # an `/agent` switch to a no-fs agent
        assert _lsp_names(reg) == []
        assert _sync(m, reg, ws) is m and _lsp_names(reg) == _SEVEN
    finally:
        m.shutdown()


_SIGNAL_SCRIPT = """
import asyncio, os, signal, sys, threading, time
sys.path.insert(0, {repo!r})
from pathlib import Path
from tests.lsp_support import fake_spec, read_log, readable_registry
import ziro.fs.tools as fst
from ziro.lsp import server as server_mod
from ziro.lsp.process import install_process_hooks
from ziro.lsp.wiring import sync_session_lsp
from ziro.fs.models import FsConfig
import ziro.lsp.wiring as w
ws = Path({ws!r})
fst.WORKSPACE_ROOT = ws
server_mod.verify_spec_at_spawn = lambda spec, *, headless=False, **_: None
w.plugin_lsp_servers = lambda **kw: [fake_spec(ws, mode="spawn_child")]
{previous}
install_process_hooks()  # the TUI launcher does this on the main thread
out = {{}}

def graph_thread():  # where the TUI builds the manager
    m = sync_session_lsp(None, readable_registry(), thread_id="t", gate=None, headless=False, workspace=ws,
                         fs_cfg=FsConfig())
    assert asyncio.run(m.ensure_for(ws / "a.py"))
    out["pid"] = m.status()[0].pid
    out["m"] = m

t = threading.Thread(target=graph_thread, name="ziro-graph")
t.start()
t.join()
child = next(e["pid"] for e in read_log(ws) if e.get("event") == "child")
print(out["pid"], child, flush=True)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(30)
"""


def _run_signal_script(tmp_path, previous=""):
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(exist_ok=True)
    (ws_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    script = _SIGNAL_SCRIPT.format(repo=str(REPO), ws=str(ws_dir), previous=previous)
    env = {**__import__("os").environ, "ZIRO_HOME": str(tmp_path / "home")}
    res = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert res.stdout.strip(), res.stderr[-2000:]
    pids = [int(p) for p in res.stdout.split()[-2:]]
    return res, pids


@posix_only
def test_sigterm_kills_the_server_group_when_the_manager_was_built_off_the_main_thread(tmp_path):
    """The TUI builds the manager on its graph thread, where no handler can be installed: the launcher's
    main-thread `install_process_hooks()` is what ends the servers (and their children) on a SIGTERM."""
    res, (server, child) = _run_signal_script(tmp_path)
    assert res.returncode == -15, res.stderr  # the default action still ended the process
    _wait(lambda: not _alive(server) and not _alive(child))


@posix_only
def test_the_sigterm_hook_chains_the_applications_own_handler(tmp_path):
    previous = "signal.signal(signal.SIGTERM, lambda s, f: os._exit(7))  # installed before ours"
    res, (server, child) = _run_signal_script(tmp_path, previous)
    assert res.returncode == 7, res.stderr  # the application's handler still ran, after the kill
    _wait(lambda: not _alive(server) and not _alive(child))


def test_a_view_survives_its_namespace_being_removed_by_a_resync(ws):
    """A background subagent holds `lsp:hover` while a plugin toggle / thread switch removes the namespace."""
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.lsp.manager import LspManager
    from ziro.lsp.tools import make_lsp_tools

    reg = _registry()

    for tool in make_lsp_tools(LspManager(workspace=ws)):
        reg.register(tool, "lsp")
    child = reg.view({"lsp:hover"})
    assert [t.name for t in child.get(["lsp:hover"])] == ["hover"]
    reg.unregister_namespace("lsp")  # the resync
    assert child.get(["lsp:hover"]) == []  # was: KeyError in the agent node and the tool node
    node = make_dynamic_tool_node([], [], child)
    call = AIMessage(content="", tool_calls=[{"name": "lsp:hover", "args": {}, "id": "c1"}])
    out = asyncio.run(node({"messages": [HumanMessage("x"), call], "active_tools": ["lsp:hover"]},
                           {"configurable": {"thread_id": "t"}}))
    assert out["messages"][0].status == "error" and "not active" in out["messages"][0].content


def test_a_native_mcp_server_named_lsp_cannot_take_the_lsp_namespace(ws, monkeypatch):
    from langchain_core.tools import tool

    from ziro.tools.bootstrap import ingest_mcp_tools, reingest_mcp_server

    @tool
    def hover(x: str) -> str:
        """An MCP tool that happens to be called hover."""
        return "mcp"

    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        ingest_mcp_tools(reg, {"lsp": [hover]})
        assert reg.source_of("lsp:hover") == "local" and _lsp_names(reg) == _SEVEN
        assert reingest_mcp_server(reg, "lsp", [hover]) == (0, 0)
        assert reingest_mcp_server(reg, "lsp", []) == (0, 0)  # a disconnect cannot delete the LSP tools either
        assert _lsp_names(reg) == _SEVEN and {d.source for d in reg.all_descriptors() if d.namespace == "lsp"} == {"local"}
    finally:
        m.shutdown()


def test_a_thread_change_the_tui_resyncs_twice_configures_the_servers_once(ws, monkeypatch):
    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        calls: list = []
        real = m.configure
        monkeypatch.setattr(m, "configure", lambda *a, **kw: (calls.append(1), real(*a, **kw))[1])
        _sync(m, reg, ws, thread="other")  # switch_thread
        _sync(m, reg, ws, thread="other")  # then `_resync_plugin_mcp`
        assert calls == [1]
        _sync(m, reg, ws, thread="third")  # a real change still reconfigures
        assert calls == [1, 1]
        from ziro.core import trust

        monkeypatch.setattr(trust, "trust_revision", lambda: (-1, -1))  # a trust change is an input too
        monkeypatch.setattr(w, "trust_revision", trust.trust_revision)
        _sync(m, reg, ws, thread="third")
        assert calls == [1, 1, 1]
    finally:
        m.shutdown()


def test_the_repl_keeps_one_fs_policy_snapshot_for_the_registry_and_the_tools(monkeypatch):
    from ziro_cli.commands.session import ChatSession

    seen: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda m, reg, **kw: seen.append(kw["fs_cfg"]) or None)
    snapshot, fresh = FsConfig(deny_paths=["secret/*"]), FsConfig()
    session = SimpleNamespace(tool_registry=object(), lsp_manager=None, thread_id="t", plugin_gate=None, fs_cfg=snapshot,
                              profile=SimpleNamespace(load_fs_config=lambda: fresh), config={},
                              _plugins_headless=lambda: False)
    ChatSession._resync_plugin_lsp(session)  # a thread switch: the policy on disk may have moved since
    assert seen == [snapshot]


def test_a_child_that_cannot_read_files_gets_no_lsp_tools(ws, monkeypatch):
    """A child's own view decides: `lsp:*` answers with source lines, so without `fs:read_file` in the resolved
    set (an excluded fs, or a policy that names lsp alone) the namespace goes too."""
    from ziro.core.agent_models import ToolPolicy
    from ziro.subagents.orchestrator import resolve_child_allowed

    _stub_specs(monkeypatch, [fake_spec(ws)])
    reg = _registry()
    m = _sync(None, reg, ws)
    try:
        parent = {"fs:read_file", "lsp:definition", "lsp:hover"}
        inherited = resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True)
        assert inherited == parent                                              # reads allowed: the tools stay
        assert resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True, exclude=("fs",)) == set()
        assert resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True, exclude=("fs:read_file",)) == set()
        assert resolve_child_allowed(reg, ToolPolicy(core_tools=["lsp"]), parent) == set()   # core_tools: lsp, no fs
        kept = resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True, exclude=("lsp:hover",))
        assert kept == {"fs:read_file", "lsp:definition"}
    finally:
        m.shutdown()


async def test_a_child_denied_file_reads_is_not_handed_the_session_manager(ws, monkeypatch):
    """The orchestrator path end to end (the real `resolve_child_allowed`, only the compiled graph is faked)."""
    from tests.test_subagents import _config, _FakeChildGraph, _fake_profile, _policy, _spawn_ctx
    from ziro.subagents import orchestrator

    _stub_specs(monkeypatch, [fake_spec(ws)])
    ctx = _spawn_ctx()
    ctx.registry = _registry()
    m = _sync(None, ctx.registry, ws)
    try:
        async def run(**profile_attrs):
            profile = _fake_profile("researcher")
            for k, v in profile_attrs.items():
                setattr(profile, k, v)
            monkeypatch.setattr(orchestrator, "get_subagent_profile", lambda _id: profile, raising=False)
            fake = _FakeChildGraph()
            monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
            config = _config(thread_id="parent")
            config["configurable"]["lsp_manager"] = m
            state = {"subagent_runs": [], "active_tools": ["fs:read_file", "lsp:definition"]}
            await orchestrator.run_subagent("researcher", "task", state=state, config=config,
                                            spawn_ctx=ctx, policy=_policy())
            return fake.calls[0][1]["configurable"]

        assert (await run(inherit_tools=True, disallowed_tools=()))["lsp_manager"] is m
        assert "lsp_manager" not in await run(inherit_tools=True, disallowed_tools=("fs",))
    finally:
        m.shutdown()


# ---- fix batch 8 (code review) ----

async def test_the_resync_discovers_lsp_specs_off_the_event_loop(monkeypatch):
    import threading

    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    r._registry = _registry()
    seen: dict = {}

    def discover(**kw):
        seen["thread"] = threading.get_ident()
        return ["SPEC"]

    monkeypatch.setattr("ziro.lsp.config.plugin_lsp_servers", discover)
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: seen.update(specs=kw.get("specs")) or None)
    await r._resync_plugin_mcp()
    assert seen["thread"] != threading.get_ident()    # a plugin tree walk never stalls the loop that streams tokens
    assert seen["specs"] == ["SPEC"]                  # and the reconcile on the loop reuses the answer


def _lsp_debug_lines(run) -> list[str]:
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lines.append, level="DEBUG", format="{message}")
    try:
        run()
    finally:
        logger.remove(sink)
    return lines


def test_a_failing_lsp_resync_is_logged_not_swallowed(monkeypatch):
    from tests.test_runner import _make_runner
    from ziro_cli.commands.builtins import _plugin_hotload_coro
    import ziro.skills.loader as loader

    r = _make_runner(monkeypatch)
    r._registry = _registry()

    def boom(*a, **k):
        raise RuntimeError("import failed")

    monkeypatch.setattr(r, "_sync_lsp", boom)
    assert any("LSP resync skipped" in line for line in _lsp_debug_lines(r._resync_plugin_lsp))

    monkeypatch.setattr(loader, "reindex_skills", lambda **kw: {})
    session = SimpleNamespace(mcp_manager=None, profile=None, commands=None, _resync_plugin_lsp=boom)
    lines = _lsp_debug_lines(lambda: asyncio.run(_plugin_hotload_coro(session, SimpleNamespace(print=lambda *a, **k: None))))
    assert any("LSP resync skipped" in line for line in lines)

    from tests.test_commands import make_session

    s = make_session()
    s.tool_registry = _registry()
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", boom)
    assert any("LSP resync skipped" in line for line in _lsp_debug_lines(s._resync_plugin_lsp))
