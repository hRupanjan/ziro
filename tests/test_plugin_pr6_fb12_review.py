"""PR 6 fix batch 12, code-review group: one regression test per finding."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from tests.plugin_fx import plugin_env  # noqa: F401
from tests.test_output_style_command import styled  # noqa: F401
from tests.test_tui import _FakeRunner


# --- the tree signature walks pruned ----------------------------------------------


def test_the_signature_ignores_the_hash_excluded_root_dirs_and_never_walks_them(tmp_path, monkeypatch):
    from ziro.core import trust

    d = tmp_path / "p"
    (d / "skills").mkdir(parents=True)
    (d / "skills" / "SKILL.md").write_text("x", encoding="utf-8")
    for name in ("node_modules", ".git", ".mcpb-cache"):
        (d / name / "deep").mkdir(parents=True)
        (d / name / "deep" / "f").write_text("a", encoding="utf-8")
    before = trust.tree_signature_state(d)
    if os.name == "nt":
        # NTFS reports a directory entry's size and times lazily, so a baseline taken right after the
        # writes can still change once with nothing touched; wait for two equal reads
        for _ in range(100):
            time.sleep(0.05)
            again = trust.tree_signature_state(d)
            if again == before:
                break
            before = again
    for name in ("node_modules", ".git", ".mcpb-cache"):
        (d / name / "deep" / "state.log").write_text("server state", encoding="utf-8")
        (d / name / "deep" / "f").write_text("changed", encoding="utf-8")
    assert trust.tree_signature_state(d) == before
    # the bundle downloads are content: a new archive there changes the signature
    (d / ".mcpb-cache" / "downloads").mkdir()
    (d / ".mcpb-cache" / "downloads" / "a.mcpb").write_bytes(b"zip")
    with_download = trust.tree_signature_state(d)
    assert with_download != before
    # and the walk never entered an excluded dir
    scanned: list[str] = []
    real = os.scandir

    def spy(path):
        scanned.append(str(path))
        return real(path)

    monkeypatch.setattr(trust.os, "scandir", spy)
    trust.tree_signature_state(d)
    assert not any("node_modules" in p or ".git" in p.split(os.sep)[-1:] or p.endswith("deep") for p in scanned), scanned


# --- the archive digest is memoized, the lock is held, the launch re-hashes --------


def _archive(tmp_path: Path) -> tuple[Path, Path]:
    from tests.test_plugin_bundles import _zip

    manifest = {"name": "x", "server": {"entry_point": "s.js", "mcp_config": {"command": "node", "args": ["${__dirname}/s.js"]}}}
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(manifest), "s.js": "//"})
    return tmp_path / ".mcpb-cache", arc


def test_a_config_build_does_not_rehash_the_archive_but_the_launch_does(plugin_env, tmp_path, monkeypatch):
    from ziro.plugins import bundles

    cache, arc = _archive(tmp_path)
    calls: list[Path] = []
    real = bundles._archive_sha256
    monkeypatch.setattr(bundles, "_archive_sha256", lambda a: (calls.append(a), real(a))[1])
    bundles._DIGEST_CACHE.clear()
    for _ in range(4):
        dest, err = bundles.ensure_extracted(cache, arc)
        assert err is None
    # one real hash for the first build (the extraction records it again); later builds hit the memo
    first = len(calls)
    bundles.ensure_extracted(cache, arc)
    bundles.ensure_extracted(cache, arc)
    assert len(calls) == first
    bundles.verify_at_spawn({"archive": str(arc), "cache": str(cache), "binding": "", "tree": str(dest)})
    assert len(calls) > first        # the launch seam hashes for real


def test_the_extraction_runs_under_the_cache_lock(plugin_env, tmp_path, monkeypatch):
    from ziro.plugins import bundles

    cache, arc = _archive(tmp_path)
    depth = {"n": 0, "seen": 0}
    real_lock = bundles._extraction_lock

    import contextlib

    @contextlib.contextmanager
    def spy(c):
        with real_lock(c):
            depth["n"] += 1
            try:
                yield
            finally:
                depth["n"] -= 1

    real_extract = bundles.safe_extract

    def checked(a, dest):
        assert depth["n"] == 1, "the extraction ran without the lock"
        depth["seen"] += 1
        return real_extract(a, dest)

    monkeypatch.setattr(bundles, "_extraction_lock", spy)
    monkeypatch.setattr(bundles, "safe_extract", checked)
    dest, err = bundles.ensure_extracted(cache, arc)
    assert err is None and depth["seen"] == 1
    assert list((Path(os.environ["ZIRO_HOME"]) / "locks").glob("bundle-*.lock"))


# --- the monitor reader gets raw bytes -------------------------------------------


async def test_read_new_raw_has_no_footer_and_a_split_character_survives(tmp_path):
    from ziro.tools.shell import BackgroundShell

    out = tmp_path / "o.out"
    err = tmp_path / "o.err"
    out.write_bytes(("é" * 40).encode("utf-8"))
    err.write_bytes(b"")
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await proc.wait()
    shell = BackgroundShell(proc, "x", cap=0, out_file=out, err_file=err, meta={}, bg_dir=tmp_path)
    chunks = []
    while True:
        raw, _e, _r, _c = await shell.read_new_raw(7)       # 7 splits a 2-byte character
        if not raw:
            break
        chunks.append(raw)
    assert b"".join(chunks) == ("é" * 40).encode("utf-8")
    assert all(b"more output pending" not in c for c in chunks)


async def test_a_flooding_monitor_never_delivers_the_pending_footer(tmp_path, monkeypatch):
    from ziro.plugins.monitors import MonitorManager
    from tests.test_plugin_monitors import _bash_or_skip, _cfg, _py, _setup

    _bash_or_skip()
    code = "import sys\nfor i in range(12000):\n    sys.stdout.write('é' * 10 + ' line %d\\n' % i)\n"
    _setup(tmp_path, monkeypatch, command=_py(code))
    mgr = MonitorManager()
    lines: list[str] = []
    mgr.set_display_sink(lines.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        # the exit notice reaches the display, not the model channel (that one is capped, so it never shows)
        for _ in range(150):
            if any("monitor exited" in line for line in lines):
                break
            await asyncio.sleep(0.2)
    finally:
        mgr.stop_all()
    assert lines, "nothing was delivered"
    assert not any("more output pending" in line or "�" in line for line in lines)
    assert any("line 11999" in line for line in lines), "the flooded tail was lost"


# --- a cancelled spawn kills the process tree ------------------------------------


async def test_a_cancelled_spawn_kills_the_tree_and_leaks_no_descriptor(tmp_path, monkeypatch):
    from ziro.plugins import monitors
    from tests.test_plugin_monitors import _alive, _bash_or_skip, _cfg, _py, _setup

    _bash_or_skip()
    pidfile = tmp_path / "child.pid"
    code = f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid())); time.sleep(60)"
    _setup(tmp_path, monkeypatch, command=_py(code) + " & wait")   # the python is a CHILD of bash
    from ziro.tools import shell as shell_mod

    real = shell_mod.spawn_with_config
    started = asyncio.Event()

    async def slow(*a, **kw):
        proc = await real(*a, **kw)
        started.set()
        await asyncio.sleep(0.3)         # the cancellation lands while the spawn is still awaited
        return proc

    monkeypatch.setattr(shell_mod, "spawn_with_config", slow)
    before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    mgr = monitors.MonitorManager()
    task = asyncio.ensure_future(mgr.sync(_cfg(tmp_path)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if pidfile.exists():
            break
        await asyncio.sleep(0.1)
    pid = int(pidfile.read_text()) if pidfile.exists() else None
    await asyncio.sleep(0.6)
    mgr.stop_all()
    if pid is not None:
        for _ in range(50):
            if not _alive(pid):
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("the cancelled spawn left its process alive")
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) <= before + 2


async def test_a_failed_second_open_closes_the_first(tmp_path, monkeypatch):
    from ziro.plugins import monitors
    from tests.test_plugin_monitors import _bash_or_skip, _setup

    _bash_or_skip()
    d = _setup(tmp_path, monkeypatch, command="echo x")
    from ziro.plugins import discovery

    plugin = discovery.get_registry().plugins()[0]
    entry = monitors.MonitorEntry(name="tick", command="echo x", description="", when="always")
    opened: list[object] = []
    import builtins
    real_open = builtins.open

    def flaky(path, mode="r", *a, **kw):
        if str(path).endswith(".err") and "b" in mode:
            raise OSError("disk full")
        fh = real_open(path, mode, *a, **kw)
        if str(path).endswith(".out"):
            opened.append(fh)
        return fh

    monkeypatch.setattr(builtins, "open", flaky)
    with pytest.raises(OSError):
        await monitors._spawn_monitor("t1", plugin, d, entry, tmp_path, handle="mon_1", command="echo x")
    assert opened and all(fh.closed for fh in opened)


# --- the TUI never stays "scheduled" on a turn that did not start ----------------


async def test_a_turn_worker_that_never_starts_does_not_leave_the_tui_stuck():
    from ziro.spec import PluginConfig
    from ziro_cli.tui.app import ZiroTUI

    r = _FakeRunner()
    r.plugin_gate = PluginConfig()  # type: ignore[attr-defined]
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        human, _ = r.make_human("hello", attach=None, outside_media=True)
        app._start_turn(human)
        assert app._turn_scheduled is True
        app.workers.cancel_all()                 # cancelled before its first step
        assert app._turn_scheduled is False


async def test_a_worker_that_cannot_be_created_clears_the_scheduled_mark():
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        human, _ = app.runner.make_human("hello", attach=None, outside_media=True)

        def boom(*a, **kw):
            raise RuntimeError("no worker")

        app.run_worker = boom  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            app._start_turn(human)
        assert app._turn_scheduled is False


# --- the UI's own monitor state goes with the thread --------------------------


async def test_the_ui_monitor_lines_and_wakes_are_dropped_on_a_thread_switch():
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._pending_monitor_lines.append("[p:m] old thread")
        app._monitor_wake_due.add("p:m")
        app._queue.put("wake", object())  # type: ignore[arg-type]
        app._drop_monitor_ui_state()
        assert app._pending_monitor_lines == [] and app._monitor_wake_due == set() and app._queue.count("wake") == 0


async def test_a_skipped_wake_does_not_use_up_a_wake_turn():
    from ziro_cli.tui.app import ZiroTUI

    r = _FakeRunner()
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        human, _ = r.make_human("wake", attach=None, outside_media=True)
        app._wake_may_fire = lambda: False  # type: ignore[method-assign]
        app._start_wake_turn(human)
        assert app._monitor_wake_turns == []


# --- the theme id is one function -----------------------------------------------


def test_the_info_theme_id_is_the_id_theme_accepts(plugin_env):
    from ziro.plugins.text import theme_id
    from ziro_cli.tui.cc_theme import plugin_palettes  # noqa: F401  (the same import path /theme uses)

    assert theme_id("mk/p", "themes/thème.json") == "p:th-me"
    assert theme_id("mk/we:ird", "themes/x.json") == "we-ird:x"
    # the extras info block builds its line with the same function
    import inspect
    from ziro.plugins import extras

    assert "theme_id(plugin.id, comp.path)" in inspect.getsource(extras._extras_lines)


# --- the minors ------------------------------------------------------------------


def test_reload_plugins_never_raises_at_the_ui_boundary(monkeypatch):
    from rich.console import Console
    from ziro_cli.commands import builtins
    from ziro_cli.tui import theme

    monkeypatch.setattr(theme, "refresh_active", lambda: (_ for _ in ()).throw(RuntimeError("broken plugin")))
    builtins._reapply_active_theme(Console())      # no raise


def test_one_broken_plugin_offers_no_theme_and_breaks_nothing(plugin_env, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin, PluginComponent, PluginSource
    from ziro.plugins.registry import PluginRegistry
    from ziro_cli.tui import cc_theme

    plugin = Plugin(id="local/t", name="t", source=PluginSource(kind="local", locator="/nowhere"),
                    components=[PluginComponent(kind="theme", name="x", path="themes/x.json",
                                                payload={"config": {"base": "dark"}})])
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    monkeypatch.setattr(cc_theme, "_plugin_may_contribute", lambda p: (_ for _ in ()).throw(RuntimeError("x")))
    cc_theme._PALETTE_CACHE.clear()
    assert cc_theme.plugin_palettes() == {}


def test_theme_choices_come_from_one_snapshot():
    from ziro_cli.tui.theme import discover_palettes, theme_choices

    snap = dict(discover_palettes())
    snap.pop("carbon")
    assert "carbon" not in [n for n, _ in theme_choices(snap)]


def test_stop_everything_clears_every_per_session_mark():
    from ziro.plugins.monitors import MonitorManager

    m = MonitorManager()
    m._refused.add(("p", "m"))
    m._label_plugins["p:m"] = "mk/p"
    m._stop_everything()
    assert m._refused == set() and m._label_plugins == {}


def test_a_headless_style_the_run_does_not_start_says_so(styled, monkeypatch, capsys):
    from ziro.runtime.runner import _resolve_headless_output_style

    assert _resolve_headless_output_style("nope", {}) is None
    err = capsys.readouterr().err
    assert "'nope' is not available" in err and "the run was not started" in err and "using none" not in err


def test_the_control_stripper_is_one_helper():
    from ziro.plugins.text import has_control, strip_control

    assert strip_control("a\x1bb\x9fc‮d") == "abc‮d"
    assert has_control("x\x85") and not has_control("plain é")
