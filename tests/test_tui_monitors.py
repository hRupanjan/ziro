"""D56: the plugin monitors' lines reach the TUI and the REPL.

The rules this file pins:

* the TUI receives the lines ONLY as a posted message (the reader task runs on
  the graph loop and never touches a widget or stdio);
* a line is escaped before it reaches the transcript (it is third-party text);
* the pending buffer is bounded, and a flush writes at most 50 lines;
* a plugin the user DISABLED mid-session shows no line at all (the engine's
  delivery gate does that, the UI only reuses it);
* the REPL prints the lines on the main loop, with the markup off, and drains
  them PER THREAD;
* the headless paths (``-p``, ``--json``, a queue job) never print them.
"""
from __future__ import annotations

import asyncio
import shlex
import sys
from pathlib import Path

import pytest

from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.messages import MonitorOutput
from ziro_cli.tui.widgets import TranscriptLog

from tests.test_tui import _FakeRunner


def _spy(monkeypatch, app) -> list[str]:
    writes: list[str] = []
    log = app.query_one(TranscriptLog)

    def _write(*a: object, **k: object) -> TranscriptLog:
        writes.append(str(a[0]) if a else "")
        return log

    monkeypatch.setattr(log, "write", _write)
    return writes


async def test_lines_queue_while_busy_and_flush_escaped(monkeypatch):
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        app._busy = True
        app.post_message(MonitorOutput(line="[p:m] a [b]"))
        await pilot.pause()
        assert writes == [] and app._pending_monitor_lines == ["[p:m] a [b]"]
        app._busy = False
        app._flush_monitor_lines()
        await pilot.pause()
        assert any("a \\[b]" in w for w in writes) and app._pending_monitor_lines == []


async def test_idle_line_is_written_at_once(monkeypatch):
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        app._busy = False
        app.post_message(MonitorOutput(line="[p:m] hi"))
        await pilot.pause()
        assert any("[p:m] hi" in w.replace("\\[", "[") for w in writes)


async def test_flush_caps_at_fifty(monkeypatch):
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        app._busy = False
        app._pending_monitor_lines = [f"[p:m] {i}" for i in range(60)]
        app._flush_monitor_lines()
        assert len(writes) == 51 and "(10 more monitor lines)" in writes[-1]


async def test_sink_posts_messages(monkeypatch):
    import ziro.plugins.monitors as M
    mgr = M.MonitorManager(); monkeypatch.setattr(M, "_MANAGER", mgr)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._wire_monitor_sink()
        app._busy = True
        mgr._deliver("t1", "p:m", "from-loop")
        await pilot.pause()
        assert app._pending_monitor_lines == ["[p:m] from-loop"]


async def test_monitor_run_writes_nothing_to_stdio(tmp_path, monkeypatch, capsys):
    """Review focus 6: the reader and the sink never touch stdout/stderr."""
    from tests.test_plugin_monitors import _bash_or_skip, _cfg, _setup
    import ziro.plugins.monitors as M
    _bash_or_skip()
    _setup(tmp_path, monkeypatch, command=f"{shlex.quote(Path(sys.executable).as_posix())} -c \"print('q')\"")
    mgr = M.MonitorManager(); got: list[str] = []; mgr.set_display_sink(got.append)
    try:
        await mgr.sync(_cfg(tmp_path))
        for _ in range(75):
            if any("monitor exited" in g for g in got):
                break
            await asyncio.sleep(0.2)
    finally:
        mgr.stop_all()
    out = capsys.readouterr()
    assert any("[mon:tick] q" in g for g in got) and out.out == "" and out.err == ""


# --- the rules the plan left open ------------------------------------------


async def test_the_pending_buffer_is_bounded(monkeypatch):
    """A monitor that floods must not grow the UI's memory: the lines that do
    not fit are dropped and counted (the count is shown with the next flush)."""
    from ziro.plugins.monitors import MAX_DISPLAY_LINES
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        app._busy = True
        for i in range(MAX_DISPLAY_LINES + 25):
            app.post_message(MonitorOutput(line=f"[p:m] {i}"))
        await pilot.pause()
        assert len(app._pending_monitor_lines) == MAX_DISPLAY_LINES
        assert app._monitor_lines_dropped == 25
        app._busy = False
        app._flush_monitor_lines()
        await pilot.pause()
        # 50 lines are written; the 150 that did not fit the flush and the 25
        # that did not fit the buffer are counted in one note.
        assert "(175 more monitor lines)" in writes[-1]


async def test_a_disabled_plugin_shows_no_line(monkeypatch):
    """D56: a plugin the user DISABLED mid-session keeps its process, but its
    lines reach neither the model nor the UI. The engine's delivery gate does
    the filtering; the UI only reuses it."""
    import ziro.plugins.monitors as M
    mgr = M.MonitorManager(); monkeypatch.setattr(M, "_MANAGER", mgr)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._wire_monitor_sink()
        app._busy = True
        # the plugin is active for the thread
        mgr._active["t1"] = {"local/mon"}
        mgr._deliver("t1", "mon:tick", "visible", "local/mon")
        await pilot.pause()
        assert app._pending_monitor_lines == ["[mon:tick] visible"]
        # the user disables it: the line is dropped before it reaches the UI
        mgr._active["t1"] = set()
        mgr._deliver("t1", "mon:tick", "secret", "local/mon")
        await pilot.pause()
        assert app._pending_monitor_lines == ["[mon:tick] visible"]


async def test_the_lines_are_escaped_and_dim(monkeypatch):
    """A monitor line is third-party text: it can never inject markup into the
    transcript."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        app._busy = False
        app.post_message(MonitorOutput(line="[bold red]pwned[/]"))
        await pilot.pause()
        assert writes and all("[bold red]" not in w.replace("\\[", "") for w in writes)
        assert any("\\[bold red]pwned" in w for w in writes)
        assert all(w.startswith("[dim]") for w in writes)


async def test_attach_runner_wires_the_monitor_sink(monkeypatch):
    """The real seam: the launcher attaches the built runner, and that is where
    the monitor lines start coming to the UI."""
    import ziro.plugins.monitors as M
    mgr = M.MonitorManager(); monkeypatch.setattr(M, "_MANAGER", mgr)
    app = ZiroTUI()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.attach_runner(_FakeRunner())
        await pilot.pause()
        app._busy = True
        mgr._deliver("t1", "p:m", "from-loop")
        await pilot.pause()
        assert app._pending_monitor_lines == ["[p:m] from-loop"]


async def test_a_line_that_arrives_during_a_turn_is_written_at_its_end(monkeypatch):
    """A line that arrives while the turn runs waits for the turn boundary (it
    never barges into the running turn) and is written when the turn is over."""
    runner = _FakeRunner(reply="the reply")
    app = ZiroTUI(runner)
    original = runner.run_turn

    async def _run_turn(human, *, renderer, on_event=None):
        app.post_message(MonitorOutput(line="[p:m] during"))
        return await original(human, renderer=renderer, on_event=on_event)

    runner.run_turn = _run_turn
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy(monkeypatch, app)
        from ziro_cli.tui.widgets import ChatInput

        app.query_one(ChatInput).value = "hello"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.pause()
        assert any("[p:m] during" in w.replace("\\[", "[") for w in writes)


def test_the_display_buffer_is_drained_per_thread():
    """The display buffer is keyed per thread: a consumer drains ONE thread's
    lines and never shows another thread's plugin output."""
    from ziro.plugins.monitors import MonitorManager
    mgr = MonitorManager()
    mgr._deliver("t1", "p:m", "one")
    mgr._deliver("t2", "p:m", "two")
    assert mgr.drain_display("t1") == ["[p:m] one"]
    # the other thread's line is still there (and only it)
    assert mgr.drain_display("t2") == ["[p:m] two"]
    assert mgr.drain_display("t1") == []


def test_the_display_buffer_is_bounded():
    from ziro.plugins.monitors import MAX_DISPLAY_LINES, MonitorManager
    mgr = MonitorManager()
    for i in range(MAX_DISPLAY_LINES + 50):
        mgr._deliver("t", "p:m", f"line {i}")
    assert len(mgr.drain_display("t")) == MAX_DISPLAY_LINES


def test_the_repl_prints_the_lines_dim_and_marked_off(monkeypatch):
    """The REPL prints the monitor lines on the main loop, with the markup OFF
    (a Rich console would otherwise read ``[p:m]`` as a tag)."""
    import ziro.plugins.monitors as M
    import ziro_cli.main as main
    mgr = M.MonitorManager(); monkeypatch.setattr(M, "_MANAGER", mgr)
    mgr._deliver("t1", "p:m", "a line")
    printed: list[tuple[str, dict]] = []

    class _Console:
        def print(self, *a, **k):
            printed.append((str(a[0]) if a else "", k))

    main._print_monitor_lines(_Console(), "t1")
    assert printed and printed[0][0] == "[p:m] a line"
    assert printed[0][1].get("markup") is False
    assert printed[0][1].get("style") == "dim"
    # the buffer is drained: the same line is not printed twice
    main._print_monitor_lines(_Console(), "t1")
    assert len(printed) == 1


def test_the_repl_drains_only_its_own_thread(monkeypatch):
    import ziro.plugins.monitors as M
    import ziro_cli.main as main
    mgr = M.MonitorManager(); monkeypatch.setattr(M, "_MANAGER", mgr)
    mgr._deliver("t1", "p:m", "mine")
    mgr._deliver("t2", "p:m", "other")
    printed: list[str] = []

    class _Console:
        def print(self, *a, **k):
            printed.append(str(a[0]) if a else "")

    main._print_monitor_lines(_Console(), "t1")
    assert printed == ["[p:m] mine"]


def test_the_headless_paths_never_print_monitor_lines():
    """``-p`` / ``--json`` / a queue job never show a monitor line: only the
    REPL drains the display buffer, and the engine never prints it."""
    import ziro
    import ziro_cli

    engine = Path(ziro.__file__).parent
    drains = [p.name for p in engine.rglob("*.py") if "drain_display(" in p.read_text(encoding="utf-8")]
    assert drains == ["monitors.py"], drains  # only the definition lives in the engine
    cli = Path(ziro_cli.__file__).parent
    cli_drains = [
        str(p.relative_to(cli)) for p in cli.rglob("*.py")
        if "drain_display(" in p.read_text(encoding="utf-8")
    ]
    assert cli_drains == ["main.py"], cli_drains  # only the REPL front-end


def test_the_headless_turn_never_mentions_the_monitors():
    """The headless one-shot (``print_once``) neither starts a monitor nor
    prints one: it is the ``-p``/``--json`` path."""
    import inspect

    from ziro.runtime.runner import print_once

    src = inspect.getsource(print_once)
    assert "monitor" not in src.lower()
    assert "drain_display" not in src


@pytest.mark.parametrize("front", ["chat_once", "queue"])
def test_the_other_headless_front_ends_never_drain_the_display(front):
    import inspect

    import ziro.queue.worker as worker
    import ziro_cli.cli.chat_once as chat_once

    src = inspect.getsource(chat_once if front == "chat_once" else worker)
    assert "drain_display" not in src
    assert "monitor" not in src.lower()
