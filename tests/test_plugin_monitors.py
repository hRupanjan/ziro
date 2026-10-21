from __future__ import annotations

import asyncio
import os
import shlex
import sys
from pathlib import Path

import pytest

from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _bash_or_skip() -> None:
    from ziro.tools.shell import _resolve_bash
    from ziro.tools.shell_models import ShellConfig
    try:
        _resolve_bash(ShellConfig())
    except RuntimeError:
        pytest.skip("no bash on this host")


def _py(code: str) -> str:
    return f"{shlex.quote(Path(sys.executable).as_posix())} -c {shlex.quote(code)}"


def _setup(tmp_path, monkeypatch, *, command: str, when: str = "always", trusted: bool = True) -> Path:
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "mon"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    plugin = Plugin(id="local/mon", name="mon", source=PluginSource(kind="local", locator=str(d)),
                    components=[PluginComponent(kind="monitor", name="tick", path="monitors/monitors.json",
                                                payload={"config": {"name": "tick", "command": command, "when": when},
                                                         "origin": "monitors/monitors.json"})])
    reg = PluginRegistry(); reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    if trusted:
        trust.record_plugin_trust("local/mon", d)
    return d


def _alive(pid: int) -> bool:
    """Whether the process still exists (a zombie counts as alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cfg(tmp_path, **kw: object) -> dict[str, object]:
    # An interactive session: the ``monitors`` key AND the explicit interactive
    # marker (``plugins_headless: False``, D66). The gate fails closed, so a
    # config without the marker starts nothing.
    return {
        "monitors": True,
        "plugins_headless": False,
        "thread_id": "t1",
        "workspace": str(tmp_path),
        **kw,
    }


async def _wait(mgr, needle: str, timeout: float = 15.0) -> str:
    loop = asyncio.get_running_loop(); end = loop.time() + timeout; seen = ""
    while loop.time() < end:
        seen += mgr.drain_for_model("t1")
        if needle in seen:
            return seen
        await asyncio.sleep(0.2)
    return seen


async def test_always_monitor_reaches_model_and_display(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('hello'); print('world')"))
    mgr = MonitorManager(); shown: list[str] = []; mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "[mon:tick] hello" in text and "[mon:tick] world" in text
    assert "[mon:tick] hello" in shown


async def test_started_once_per_thread(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(5)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path)); await mgr.sync(_cfg(tmp_path))
        assert len(mgr._running) == 1
    finally:
        mgr.stop_all()


async def test_never_started_without_consent_or_interactivity(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _setup(tmp_path, monkeypatch, command="echo x", trusted=False)
    mgr = MonitorManager()
    await mgr.sync(_cfg(tmp_path))                       # untrusted
    trust.record_plugin_trust("local/mon", tmp_path / "mon")
    await mgr.sync({"thread_id": "t1", "workspace": str(tmp_path)})   # no monitors flag (-p, headless)
    await mgr.sync(_cfg(tmp_path, subagent_depth=1))     # child
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    await mgr.sync(_cfg(tmp_path))                       # strict
    assert mgr._running == []


async def test_user_config_in_command_never_starts(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _setup(tmp_path, monkeypatch, command="echo ${user_config.token}")
    mgr = MonitorManager()
    await mgr.sync(_cfg(tmp_path))
    assert mgr._running == []


async def test_on_skill_invoke_waits_for_that_plugin_skill(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('skill-mon')"), when="on-skill-invoke:review")
    monkeypatch.setattr(discovery, "plugin_skill_owners", lambda: {})
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path)); assert mgr._running == []
        mgr.note_skill_run("t1", "review")             # a native skill of the same name
        await mgr.sync(_cfg(tmp_path)); assert mgr._running == []
        mgr.note_skill_run("t1", "mon:review")
        await mgr.sync(_cfg(tmp_path)); assert len(mgr._running) == 1
    finally:
        mgr.stop_all()


async def test_disable_mid_session_keeps_it_and_stop_all_kills(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch,
           command=_py("import time\nwhile True:\n    print('tick', flush=True)\n    time.sleep(0.2)"))
    mgr = MonitorManager()
    await mgr.sync(_cfg(tmp_path))
    assert "tick" in await _wait(mgr, "tick")
    await mgr.sync(_cfg(tmp_path, plugin_active_ids=[]))
    assert mgr.running_labels() == ["mon:tick"]
    sh = mgr._running[0].shell
    mgr.stop_all()
    for _ in range(25):
        if not sh.running:
            break
        await asyncio.sleep(0.2)
    assert not sh.running and mgr._running == []


def test_turn_cap_and_discard():
    from ziro.plugins.monitors import MAX_TURN_CHARS, MonitorManager
    mgr = MonitorManager()
    for _ in range(2000):
        mgr._deliver("t", "p:m", "x" * 100)
    text = mgr.drain_for_model("t")
    assert len(text) <= MAX_TURN_CHARS and text.endswith("more monitor lines not shown)")
    assert mgr.drain_for_model("t") == ""


def test_turn_batch_keeps_version_when_quiet():
    from ziro.plugins.monitors import HEADER, MonitorManager
    mgr = MonitorManager()
    assert mgr.turn_batch("t") is None
    mgr._deliver("t", "p:m", "one")
    v1, t1 = mgr.turn_batch("t")
    assert t1.startswith(HEADER) and "[p:m] one" in t1
    assert mgr.turn_batch("t") == (v1, t1)
    mgr._deliver("t", "p:m", "two")
    v2, t2 = mgr.turn_batch("t")
    assert v2 != v1 and "two" in t2 and "one" not in t2


def test_no_sink_fills_the_display_buffer():
    from ziro.plugins.monitors import MonitorManager
    mgr = MonitorManager()
    mgr._deliver("t", "p:m", "shown later")
    assert mgr.drain_display() == ["[p:m] shown later"] and mgr.drain_display() == []


def test_monitor_entry_reads_pr1_config():
    from ziro.plugins.monitors import monitor_entry
    c = lambda payload: PluginComponent(kind="monitor", name="a", path="m.json", payload=payload)
    assert monitor_entry(c({"config": {"command": "x", "when": "on-skill-invoke:s"}})).when == "on-skill-invoke:s"
    assert monitor_entry(c({"config": {"command": "x"}})).when == "always"
    assert monitor_entry(c({"config": {}})) is None and monitor_entry(c({})) is None


# --- the consent, the trust and the containment ----------------------------


def test_the_import_lists_a_monitor_as_a_dangerous_grant(tmp_path, monkeypatch):
    """A monitor runs a command: the consent manifest must say so."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
    d = tmp_path / "mon"
    (d / "monitors").mkdir(parents=True)
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    (d / "monitors" / "monitors.json").write_text(
        '[{"name": "tick", "command": "echo hi"}]', encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    p.id, p.name = "local/mon", "mon"
    manifest = build_consent_manifest(p)
    assert manifest.has_dangerous
    assert any(g.kind == "shell_exec" for g in manifest.dangerous_grants)
    assert "Monitors 1" in render_consent_manifest(manifest)


async def test_a_plugin_that_loses_its_trust_loses_its_monitor(tmp_path, monkeypatch):
    """An edit (or a revoked consent) revokes the trust: the process stops."""
    """An edit (or a revoked consent) revokes the trust: the process stops."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    d = _setup(tmp_path, monkeypatch,
               command=_py("import time\nwhile True:\n    print('tick', flush=True)\n    time.sleep(0.2)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"]
        # the plugin tree changed: the trust hash no longer matches
        (d / "extra.txt").write_text("changed", encoding="utf-8")
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == []
        assert mgr._running == []
    finally:
        mgr.stop_all()


async def test_a_monitor_never_writes_stdout_or_stderr(tmp_path, monkeypatch, capfd):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('hello')"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    out = capfd.readouterr()
    assert out.out == "" and out.err == ""


async def test_the_monitor_runs_in_its_own_process_group(tmp_path, monkeypatch):
    """The monitor leads its own group, so it is killed as a tree."""
    """The monitor leads its own group, so it is killed as a tree."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        assert len(mgr._running) == 1
        pid = mgr._running[0].shell.pid
        import os
        assert os.getpgid(pid) == pid
    finally:
        mgr.stop_all()


async def test_the_monitor_is_invisible_to_the_shell_registry(tmp_path, monkeypatch):
    """A monitor is not a background shell: /tasks, read_shell and kill_shell
    never see it."""
    from ziro.plugins import monitors
    from ziro.tools import shell as shell_tools
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = monitors.MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        assert len(mgr._running) == 1
        assert shell_tools._BG.get("t1") in (None, {})
        assert shell_tools.list_background_shells("t1") == []
    finally:
        mgr.stop_all()


async def test_the_monitor_environment_is_scrubbed(tmp_path, monkeypatch):
    """The child gets the plugin-run allowlist, not the whole environment."""
    """The child gets the plugin-run allowlist, not the whole environment."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    monkeypatch.setenv("ZIRO_SOME_SETTING", "secret")
    code = (
        "import os;"
        "print('KEY=' + str(os.environ.get('OPENROUTER_API_KEY')));"
        "print('ROOT=' + str(os.environ.get('CLAUDE_PLUGIN_ROOT')));"
        "print('PROJ=' + str(os.environ.get('CLAUDE_PROJECT_DIR')));"
        "print('OPT=' + str(os.environ.get('CLAUDE_PLUGIN_OPTION_TOKEN')))"
    )
    _setup(tmp_path, monkeypatch, command=_py(code))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "KEY=None" in text
    assert "ZIRO_SOME_SETTING" not in text
    assert "ROOT=" + str(tmp_path / "mon") in text
    assert "PROJ=" + str(tmp_path) in text
    assert "OPT=None" in text


async def test_a_broken_command_never_raises(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command="this-command-does-not-exist-xyz")
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))  # a non-zero exit is not an error
        text = await _wait(mgr, "monitor exited")
        assert "monitor exited (code" in text
    finally:
        mgr.stop_all()


# --- the lifecycle: the fail-closed gate, the per-session ceiling, the stops ---


async def test_a_run_without_the_interactive_marker_starts_nothing(tmp_path, monkeypatch):
    """D66, fail-closed: a missing ``plugins_headless`` means headless.

    The ``monitors`` key alone is not enough: only an explicitly interactive
    run (``plugins_headless: False``) starts a monitor, so a third producer of
    the key (the SDK, a queue job, a future host) is protected by default."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('nope')"))
    mgr = MonitorManager()
    try:
        await mgr.sync({"monitors": True, "thread_id": "t1", "workspace": str(tmp_path)})
        assert mgr._running == []
        # an explicitly unattended run refuses as well
        await mgr.sync({"monitors": True, "plugins_headless": True, "thread_id": "t1",
                        "workspace": str(tmp_path)})
        assert mgr._running == []
        # the interactive marker is what starts it
        await mgr.sync(_cfg(tmp_path))
        assert len(mgr._running) == 1
    finally:
        mgr.stop_all()


async def test_an_exited_monitor_frees_its_ceiling_slot(tmp_path, monkeypatch):
    """A monitor that exits does not hold its slot: the ceiling counts the LIVE
    monitors only."""
    from ziro.plugins.monitors import MonitorManager, _monitor_ceiling  # noqa: F401
    _bash_or_skip()
    ceiling = _monitor_ceiling()
    d = tmp_path / "mon"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    comps = [
        PluginComponent(kind="monitor", name=f"m{i}", path="monitors/monitors.json",
                        payload={"config": {"name": f"m{i}", "command": _py("print('x')"),
                                             "when": "always"},
                                 "origin": "monitors/monitors.json"})
        for i in range(ceiling + 2)
    ]
    plugin = Plugin(id="local/mon", name="mon", source=PluginSource(kind="local", locator=str(d)),
                    components=comps)
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust("local/mon", d)
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        # the first ones start and exit at once
        for _ in range(60):
            if not mgr._running:
                break
            await asyncio.sleep(0.1)
        assert mgr._running == []
        # the freed slots let the rest start
        await mgr.sync(_cfg(tmp_path))
        started = {r.entry_name for r in mgr._running}
        assert len(started) > 0
    finally:
        mgr.stop_all()


async def test_a_thread_switch_never_starts_a_second_copy(tmp_path, monkeypatch):
    """The "already started" mark and the ceiling are per SESSION: a thread
    switch never starts a second copy of the same monitor."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        assert len(mgr._running) == 1
        await mgr.sync(_cfg(tmp_path, thread_id="t2"))
        assert len(mgr._running) == 1
        assert mgr._running[0].shell.pid == mgr._running[0].shell.pid
    finally:
        mgr.stop_all()


async def test_a_plugin_that_leaves_the_registry_has_its_monitor_stopped(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    """An uninstalled plugin (it left the registry) loses its monitor."""
    """An uninstalled plugin (it left the registry) loses its monitor."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"]
        pid = mgr._running[0].shell.pid
        # the plugin vanished (uninstalled, removed, renamed)
        monkeypatch.setattr(discovery, "_REGISTRY", PluginRegistry())
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == []
        assert mgr._running == []
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("the monitor of an uninstalled plugin is still alive")
    finally:
        mgr.stop_all()


async def test_a_disabled_plugin_delivers_no_line(tmp_path, monkeypatch):
    """D56: a disabled plugin keeps its process, but its lines reach neither
    the model nor the UI."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch,
           command=_py("import time\nwhile True:\n    print('tick', flush=True)\n    time.sleep(0.2)"))
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        assert "tick" in await _wait(mgr, "tick")
        # the user disables the plugin for this thread
        await mgr.sync(_cfg(tmp_path, plugin_active_ids=[]))
        assert mgr.running_labels() == ["mon:tick"]   # the process stays (D56)
        mgr._pending.clear()
        shown.clear()
        # a line that arrives now is dropped
        mgr._deliver("t1", "mon:tick", "secret line", "local/mon")
        assert mgr.drain_for_model("t1") == ""
        assert shown == []
    finally:
        mgr.stop_all()


def test_the_stop_clears_every_per_thread_state():
    """A finished session leaves nothing behind: the next session on the same
    thread id starts empty (no plugin output of the old session leaks into
    the new one)."""
    from ziro.plugins.monitors import MonitorManager
    mgr = MonitorManager()
    mgr._deliver("t", "p:m", "old line")
    mgr.note_skill_run("t", "demo")
    mgr._last["t"] = ("v", "text")
    mgr._dropped["t"] = 3
    mgr.stop_all()
    assert mgr._pending == {} and mgr._dropped == {} and mgr._last == {}
    assert mgr._skill_runs == {} and mgr._started == set()
    assert mgr.drain_display() == []
    assert mgr.turn_batch("t") is None


async def test_the_stop_removes_the_output_files_and_the_meta_record(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    """The monitor's output files and its meta record do not outlive it."""
    """The monitor's output files and its meta record do not outlive it."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    await mgr.sync(_cfg(tmp_path))
    assert len(mgr._running) == 1
    shell = mgr._running[0].shell
    out_file = Path(shell.out_file)
    err_file = Path(shell.err_file)
    assert out_file.exists() and err_file.exists()
    bg_dir = out_file.parent
    records = list(bg_dir.glob("*.meta.json"))
    assert records
    mgr.stop_all()
    assert not out_file.exists() and not err_file.exists()
    assert not list(bg_dir.glob("*.meta.json"))


async def test_a_cancelled_start_kills_the_process_it_created(tmp_path, monkeypatch):
    """A cancellation between the spawn and the tracking must not leave an
    orphan: the process tree is killed before the cancellation is re-raised."""
    from ziro.plugins import monitors
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    real_spawn = monitors._spawn_monitor
    holder: list[object] = []

    async def _spawn_then_cancel(*args, **kwargs):
        shell = await real_spawn(*args, **kwargs)
        holder.append(shell)
        raise asyncio.CancelledError()

    monkeypatch.setattr(monitors, "_spawn_monitor", _spawn_then_cancel)
    mgr = monitors.MonitorManager()
    try:
        with pytest.raises(asyncio.CancelledError):
            await mgr.sync(_cfg(tmp_path))
        assert holder, "the fake spawn did not run"
        shell = holder[0]
        pid = shell.pid
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("the cancelled spawn left the process alive")
    finally:
        mgr.stop_all()


async def test_no_monitor_child_process_survives_the_session_end(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    """D56: the session end kills every monitor: no child outlives it, and the
    teardown stops them BEFORE any long await."""
    import ziro.runtime.runner as R
    from ziro.plugins import monitors
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    # the runner's teardown stops the PROCESS-WIDE manager
    monkeypatch.setattr(monitors, "_MANAGER", mgr)
    await mgr.sync(_cfg(tmp_path))
    assert len(mgr._running) == 1
    pid = mgr._running[0].shell.pid
    pgid = os.getpgid(pid)
    object.__new__(R.TurnRunner)._stop_monitors()
    await mgr.wait_gone(5.0)
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.1)
    assert not _alive(pid), "the monitor process outlived the session"
    if os.name != "nt":
        with pytest.raises(ProcessLookupError):
            os.killpg(pgid, 0)
