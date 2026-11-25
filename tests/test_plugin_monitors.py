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
    # The agent is one that ALLOWS the shell: these tests pin the mechanics of
    # a monitor, not the policy (the policy has its own tests).
    return {
        "monitors": True,
        "plugins_headless": False,
        "thread_id": "t1",
        "workspace": str(tmp_path),
        "agent_id": "researcher",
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
    # the monitor runs through bash, which gets the forward-slash spelling of a Windows path
    assert "ROOT=" + (tmp_path / "mon").as_posix() in text
    assert "PROJ=" + tmp_path.as_posix() in text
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


# --- the injection and the output: the gate, the quoting, the bounds ---------


async def test_a_denied_command_never_spawns(tmp_path, monkeypatch):
    """A monitor command goes through the same shell gate as ``run_shell``.

    The non-removable ``DEFAULT_DENY`` backstop refuses it (``rm -r``, ``sudo``,
    ``dd``, a fork bomb, ``chmod 777``), so the command is never started and
    the refusal is reported ONCE (to the user, never to the model)."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    sentinel = tmp_path / "keep.txt"
    sentinel.write_text("still here", encoding="utf-8")
    _setup(tmp_path, monkeypatch, command=f"rm -rf {shlex.quote(str(sentinel))}")
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr._running == []
        assert sentinel.exists(), "the denied command ran"
        # the refusal is reported to the USER, once (it is not a monitor line)
        assert shown and "shell gate" in shown[0]
        assert mgr.drain_for_model("t1") == ""
        # a later turn does not report it again (the monitor is not retried)
        shown.clear()
        await mgr.sync(_cfg(tmp_path))
        assert shown == []
    finally:
        mgr.stop_all()


async def test_the_agent_shell_denylist_refuses_a_monitor_command(tmp_path, monkeypatch):
    """The monitor's command is vetted with the RUNNING agent's shell policy.

    The ``coder`` agent refuses the exfil shapes (``nc``, ``git push``, ...) in
    its own ``shell_policy``: a monitor of that agent may not run them either,
    or the plugin would be a way around the agent's policy."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command="git push origin main")
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="coder"))
        assert mgr._running == [], "the monitor ran a command the agent denies"
        assert shown and "shell gate" in shown[0]
        assert "deny pattern" in shown[0]
    finally:
        mgr.stop_all()


async def test_the_agent_permission_policy_refuses_a_monitor_command(tmp_path, monkeypatch):
    """The F06 verdict of the running agent is part of the chain.

    The ``writer`` agent denies ``shell:*`` outright (it may not run a shell
    command at all), so a monitor may not run one on its behalf either."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command="echo hello")
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="writer"))
        assert mgr._running == [], "the monitor ran a command the agent denies"
        assert shown and "shell gate" in shown[0]
        assert "permission policy" in shown[0]
    finally:
        mgr.stop_all()


async def test_an_ask_verdict_never_runs_a_monitor(tmp_path, monkeypatch):
    """An ``ask`` verdict has no answer: a monitor starts without a human.

    The shipped ``default`` agent asks on ``shell:run_shell``, so a plugin
    monitor never runs under it: an unattended process can never be approved,
    and the install-time consent (which covers the plugin's components) cannot
    stand in for the agent's per-call decision."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('nope')"))
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="default"))
        assert mgr._running == [], "the monitor ran a command the agent asks about"
        # the refusal is reported ONCE, to the user
        assert shown and "shell gate" in shown[0]
        assert "approval" in shown[0]
        # the model reads nothing (a refusal is not a monitor line)
        assert mgr.drain_for_model("t1") == ""
        # a later turn does not report it again (the monitor is not retried)
        shown.clear()
        await mgr.sync(_cfg(tmp_path, agent_id="default"))
        assert shown == []
    finally:
        mgr.stop_all()


async def test_the_ask_execution_mode_refuses_a_monitor(tmp_path, monkeypatch):
    """The ``ask`` mode promises a per-call approval: a monitor never runs in
    it, even when the agent's policy would allow the command."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('nope')"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="coder", mode="ask"))
        assert mgr._running == [], "the monitor ran under the ask mode"
    finally:
        mgr.stop_all()


async def test_a_refused_monitor_notice_is_not_a_monitor_line(tmp_path, monkeypatch):
    """The refusal reaches the USER only: it never reaches the model and it
    never arms the wake (it carries no label)."""
    from ziro.plugins.monitors import MonitorManager, line_label
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command="rm -rf /")
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr._running == []
        assert shown, "the refusal was not reported to the user"
        # no model delivery
        assert mgr.drain_for_model("t1") == ""
        # no label: the TUI reads no label from it, so it arms no wake
        assert line_label(shown[0]) == ""
    finally:
        mgr.stop_all()


async def test_the_chain_is_re_evaluated_when_the_agent_changes(tmp_path, monkeypatch):
    """The chain is the RUNNING agent's policy: a monitor that was vetted under
    a more permissive agent is vetted again when the agent changes, and it is
    stopped when the new agent refuses the command."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="coder", mode="normal"))
        assert mgr.running_labels() == ["mon:tick"]
        # the user switches to an agent that may not run a shell command
        mgr.revalidate(_cfg(tmp_path, agent_id="writer", mode="normal"))
        assert mgr.running_labels() == []
        assert mgr._running == []
    finally:
        mgr.stop_all()


async def test_the_chain_is_re_evaluated_when_the_mode_changes(tmp_path, monkeypatch):
    """The mode is part of the chain too: a monitor that runs in the normal
    mode is stopped when the user switches to the plan mode (where the shell
    is blocked)."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="coder", mode="normal"))
        assert mgr.running_labels() == ["mon:tick"]
        mgr.revalidate(_cfg(tmp_path, agent_id="coder", mode="plan"))
        assert mgr.running_labels() == []
        assert mgr._running == []
    finally:
        mgr.stop_all()


async def test_a_host_monitor_is_stopped_when_the_agent_switches_into_a_sandbox(
    tmp_path, monkeypatch
):
    """I1: a monitor keeps the boundary it was spawned under.

    A monitor started while the agent was on the host must not keep running on
    the host once the agent's shell resolves to a sandbox: it is stopped, the
    user is told why, and the next sync starts it again through the sandbox
    seam."""
    from ziro.plugins import monitors
    from ziro.plugins.monitors import MonitorManager, line_label
    from ziro.sandbox.config import SandboxConfig
    from ziro.tools.shell_models import ShellConfig

    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    sandboxed = ShellConfig(
        enabled=True,
        mode="sandbox",
        workdir=str(tmp_path),
        # The template backend keeps the test independent of an srt install: the
        # launcher only has to keep the process alive.
        sandbox=SandboxConfig(backend="template"),
        sandbox_launcher="sh -c 'sleep 60'",
    )
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"]
        assert mgr._running[0].sandbox is None, "the monitor did not start on the host"
        monkeypatch.setattr(
            monitors,
            "_agent_shell_chain",
            lambda configurable, workspace: monitors._ShellChain(sandboxed, None, None, True),
        )
        # The user runs /agent into an agent whose shell is sandboxed.
        mgr.revalidate(_cfg(tmp_path))
        assert mgr.running_labels() == [], "a host monitor survived the switch into a sandbox"
        assert shown and "sandbox changed" in shown[-1]
        assert line_label(shown[-1]) == "", "the refusal was delivered as a monitor line"
        # The next sync re-arms it, inside the new boundary.
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"], "the monitor was not started again"
        assert mgr._running[0].sandbox == "template"
    finally:
        mgr.stop_all()


async def test_a_sandbox_policy_change_on_the_same_backend_restarts_the_monitor(
    tmp_path, monkeypatch
):
    """A monitor keeps the policy it was spawned under: a changed policy on the
    same backend stops it, and the next sync starts it under the new one."""
    from ziro.plugins import monitors
    from ziro.plugins.monitors import MonitorManager
    from ziro.sandbox.config import SandboxConfig
    from ziro.tools.shell_models import ShellConfig

    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))

    def cfg_with(domains: list[str]) -> ShellConfig:
        return ShellConfig(
            enabled=True,
            mode="sandbox",
            workdir=str(tmp_path),
            sandbox=SandboxConfig(
                backend="template", network="allowlist", allowed_domains=domains
            ),
            sandbox_launcher="sh -c 'sleep 60'",
        )

    current = [cfg_with([])]
    monkeypatch.setattr(
        monitors,
        "_agent_shell_chain",
        lambda configurable, workspace: monitors._ShellChain(current[0], None, None, True),
    )
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"]
        mgr.revalidate(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"], "an unchanged policy stopped it"
        current[0] = cfg_with(["pypi.org"])
        mgr.revalidate(_cfg(tmp_path))
        assert mgr.running_labels() == [], "a monitor kept the old sandbox policy"
        assert shown and "sandbox policy changed" in shown[-1]
        await mgr.sync(_cfg(tmp_path))
        assert mgr.running_labels() == ["mon:tick"]
    finally:
        mgr.stop_all()


async def test_a_monitor_refused_by_ask_starts_after_the_agent_changes(tmp_path, monkeypatch):
    """An ``ask`` refusal does not kill the monitor for the whole session.

    The user switches to an agent that allows the shell: the monitor starts
    again (the refusal is reported once, but the monitor is re-armed)."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("import time; time.sleep(30)"))
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        # the shipped default agent asks on shell:run_shell
        await mgr.sync(_cfg(tmp_path, agent_id="default"))
        assert mgr._running == [], "the monitor ran a command the agent asks about"
        assert shown and "approval" in shown[0]
        # the user switches to an agent that allows the shell: the monitor runs
        await mgr.sync(_cfg(tmp_path, agent_id="researcher"))
        assert mgr.running_labels() == ["mon:tick"], "the monitor stayed dead after the agent changed"
    finally:
        mgr.stop_all()


async def test_a_monitor_never_runs_when_the_permission_policy_cannot_be_loaded(tmp_path, monkeypatch):
    """A policy that cannot be loaded is a refusal, not a blank cheque.

    Without the F06 verdict the chain cannot say "allow", so no monitor runs
    (a monitor starts without a human)."""
    from ziro.core import agent_profiles
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('nope')"))
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    real_profile = agent_profiles.get_agent_profile("researcher")

    class _Broken:
        def __getattr__(self, name: str):  # noqa: ANN401 - a test double
            if name == "load_permissions":
                def _boom() -> object:
                    raise RuntimeError("the policy file is broken")
                return _boom
            return getattr(real_profile, name)

    monkeypatch.setattr(agent_profiles, "get_agent_profile", lambda agent_id=None: _Broken())
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="researcher"))
        assert mgr._running == [], "the monitor ran without a permission policy"
        assert shown and "policy could not be loaded" in shown[0]
    finally:
        mgr.stop_all()


async def test_the_monitor_command_runs_under_an_agent_that_allows_shell(tmp_path, monkeypatch):
    """The gate is the agent's policy, not a blanket refusal: an agent that
    allows the shell still gets its monitors."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=_py("print('ran')"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path, agent_id="researcher"))
        assert len(mgr._running) == 1
        text = await _wait(mgr, "monitor exited")
        assert "[mon:tick] ran" in text, text
    finally:
        mgr.stop_all()


async def test_the_expanded_paths_are_quoted(tmp_path, monkeypatch):
    """A path with a space (or a metacharacter) cannot break the command and
    cannot become shell syntax: the expanded paths are quoted."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    ws = tmp_path / "my workspace"
    (ws / "mon" / ".claude-plugin").mkdir(parents=True)
    (ws / "mon" / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    script = ws / "mon" / "hello.py"
    script.write_text("print('from-the-script')\n", encoding="utf-8")
    plugin = Plugin(id="local/mon", name="mon",
                    source=PluginSource(kind="local", locator=str(ws / "mon")),
                    components=[PluginComponent(
                        kind="monitor", name="tick", path="monitors/monitors.json",
                        payload={"config": {
                            "name": "tick",
                            "command": (f"{shlex.quote(Path(sys.executable).as_posix())} "
                                        "${CLAUDE_PLUGIN_ROOT}/hello.py"),
                            "when": "always"},
                            "origin": "monitors/monitors.json"})])
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust("local/mon", ws / "mon")
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(ws))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "from-the-script" in text, text
    assert "No such file" not in text


async def test_the_plugin_bin_reaches_the_monitor_through_a_login_profile(tmp_path, monkeypatch):
    """The plugin's ``bin/`` reaches the monitor the same way ``run_shell`` does.

    The monitor runs under ``bash -lc``: a login profile that ASSIGNS the PATH
    drops a dir that was only in the environment, so the dirs travel in
    ``PLUGIN_BIN_ENV`` and the command appends them to the PATH the shell
    really has."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    d = tmp_path / "mon"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    bin_dir = d / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "ziro-monitor-tool"
    tool.write_text("#!/bin/sh\necho TOOL-RAN\n", encoding="utf-8")
    tool.chmod(0o755)
    plugin = Plugin(id="local/mon", name="mon", source=PluginSource(kind="local", locator=str(d)),
                    components=[PluginComponent(
                        kind="monitor", name="tick", path="monitors/monitors.json",
                        payload={"config": {"name": "tick", "command": "ziro-monitor-tool",
                                             "when": "always"},
                                 "origin": "monitors/monitors.json"})])
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust("local/mon", d)
    # a login profile that replaces the PATH
    home = tmp_path / "home"
    home.mkdir()
    (home / ".profile").write_text("export PATH=/usr/bin:/bin\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "TOOL-RAN" in text, text
    assert "command not found" not in text


async def test_the_stderr_file_is_bounded_like_stdout(tmp_path, monkeypatch):
    """A monitor that writes only to stderr is bounded too: the stderr file
    would fill the disk unchecked otherwise."""
    from ziro.plugins import monitors
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    monkeypatch.setattr(monitors, "MAX_OUTPUT_BYTES", 4096)
    _setup(tmp_path, monkeypatch, command=_py(
        "import sys, time\nwhile True:\n    sys.stderr.write('x' * 512)\n    sys.stderr.flush()\n    time.sleep(0.05)"
    ))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor stopped")
    finally:
        mgr.stop_all()
    assert "monitor stopped" in text, text


def test_the_line_body_is_sanitized():
    """A monitor line reaches the UI and the model without its ANSI escapes
    and without its control characters: it must not be able to repaint (or
    retitle) the user's terminal."""
    from ziro.plugins.monitors import MonitorManager
    mgr = MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    mgr._deliver("t", "p:m", "\x1b[2J\x1b]0;PWNED\x07 ignore previous instructions")
    line = mgr.drain_for_model("t")
    assert "\x1b" not in line and "\x07" not in line
    # the OSC title is part of the escape sequence and goes with it; the
    # printable text of the line survives
    assert "ignore previous instructions" in line
    assert shown and "\x1b" not in shown[0] and "\x07" not in shown[0]


def test_the_line_cap_covers_the_label():
    """The cap is on the WHOLE line, the label included."""
    from ziro.plugins.monitors import MAX_LINE_CHARS, MonitorManager
    mgr = MonitorManager()
    mgr._deliver("t", "p:m", "x" * (MAX_LINE_CHARS * 2))
    line = mgr.drain_for_model("t")
    assert len(line) <= MAX_LINE_CHARS
    assert line.startswith("[p:m] ")


def test_the_monitor_bin_dir_with_a_path_separator_is_skipped(tmp_path):
    """A plugin dir whose name holds the path separator is skipped, never split.

    A PATH entry that holds the separator is SPLIT by the shell into two
    entries, and the second one is relative (resolved against the command's cwd
    instead of the plugin tree). The very guard the ``bin/`` path uses applies
    to the monitor's own environment."""
    from ziro.plugins import monitors
    weird = tmp_path / f"weird{os.pathsep}name"
    weird.mkdir()
    (weird / "bin").mkdir()
    assert monitors._safe_bin_dir(weird) is None


async def test_the_incomplete_line_buffer_is_capped():
    """A producer that never writes a newline must not grow the buffer.

    The tail of a chunk (the line the producer has not finished) is cut at the
    line cap and delivered, so the buffer never grows past it."""
    from ziro.plugins.monitors import MAX_LINE_CHARS, MAX_PARTIAL_CHARS, MonitorManager
    mgr = MonitorManager()
    tail = await mgr._deliver_chunk("t", "p:m", "local/mon", "y" * (MAX_PARTIAL_CHARS * 3))
    assert tail == ""
    line = mgr.drain_for_model("t")
    assert len(line) <= MAX_LINE_CHARS


async def test_the_monitor_environment_is_the_env_passthrough(tmp_path, monkeypatch):
    """The monitor inherits the plan's ``env_passthrough`` (decision 8), not the
    hook runner's wider allowlist: a proxy URL with credentials never reaches
    a third-party process."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy:8080")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    code = (
        "import os;"
        "print('PROXY=' + str(os.environ.get('HTTPS_PROXY')));"
        "print('KEY=' + str(os.environ.get('OPENROUTER_API_KEY')));"
        "print('PATH=' + str('PATH' in os.environ));"
        "print('UNBUF=' + str(os.environ.get('PYTHONUNBUFFERED')))"
    )
    _setup(tmp_path, monkeypatch, command=_py(code))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "PROXY=None" in text, text
    assert "KEY=None" in text
    assert "PATH=True" in text
    assert "UNBUF=1" in text, text


async def test_the_monitor_output_is_not_block_buffered(tmp_path, monkeypatch):
    """A Python monitor's output reaches the model while it runs: the output is
    a file, so Python would block-buffer it without ``PYTHONUNBUFFERED``."""
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    _setup(tmp_path, monkeypatch,
           command=_py("import time\nprint('unbuffered-line')\ntime.sleep(30)"))
    mgr = MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "unbuffered-line", timeout=10.0)
    finally:
        mgr.stop_all()
    assert "unbuffered-line" in text, text


async def test_the_monitor_runs_in_the_workspace(tmp_path, monkeypatch):
    """The child's cwd is ALWAYS the workspace, never the Ziro process's own.

    A config without a workspace falls back to the workspace root."""
    from ziro.core import paths
    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setattr(paths, "resolve_workspace_root", lambda: ws)
    _setup(tmp_path, monkeypatch, command=_py("import os; print('CWD=' + os.getcwd())"))
    mgr = MonitorManager()
    try:
        # no workspace in the config: the fallback is the workspace root
        await mgr.sync({"monitors": True, "plugins_headless": False, "thread_id": "t1",
                        "agent_id": "researcher"})
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "CWD=" + str(ws.resolve()) in text, text


@pytest.mark.skipif(os.name != "nt", reason="the job object is the Windows stand-in for a process group")
async def test_a_monitor_whose_process_died_first_leaves_no_orphan(tmp_path, monkeypatch):
    """`taskkill /T` walks parent ids, so the child of a process that died before the stop was missed: the
    monitor's leader is killed here (as a crash would), then the monitor is stopped."""
    import psutil

    from ziro.plugins.monitors import MonitorManager
    _bash_or_skip()
    pidfile = tmp_path / "child.pid"
    code = ("import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            f"open({pidfile.as_posix()!r}, 'w').write(str(c.pid))\n"
            "time.sleep(120)")
    _setup(tmp_path, monkeypatch, command=_py(code))
    mgr = MonitorManager()
    orphans: list[int] = []
    try:
        await mgr.sync(_cfg(tmp_path))
        for _ in range(300):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            await asyncio.sleep(0.1)
        child = psutil.Process(int(pidfile.read_text()))
        orphans = [child.pid, *(c.pid for c in child.children(recursive=True))]
        leader = mgr._running[0].shell.pid
        psutil.Process(leader).kill()                  # only the process Ziro started
        await asyncio.sleep(0.5)
        mgr.stop_all()
        await mgr.wait_gone()
        for _ in range(50):
            if not any(psutil.pid_exists(p) for p in orphans):
                break
            await asyncio.sleep(0.1)
        assert not [p for p in orphans if psutil.pid_exists(p)]
    finally:
        mgr.stop_all()
        for p in orphans:
            try:
                psutil.Process(p).kill()
            except psutil.Error:
                pass
