from __future__ import annotations

import asyncio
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


def _cfg(tmp_path, **kw: object) -> dict[str, object]:
    return {"monitors": True, "thread_id": "t1", "workspace": str(tmp_path), **kw}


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
