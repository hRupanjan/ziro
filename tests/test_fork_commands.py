"""F44 Part A: /fork in the REPL and TUI, TurnRunner/ChatSession.fork, --fork-session."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from rich.console import Console

from ziro.state.fork import ForkPoint, ForkRefused, fork_points
from ziro_cli.commands.builtins import _parse_fork_arg, is_safe_while_busy, register_builtins
from ziro_cli.commands.registry import CommandRegistry


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


def _registry() -> CommandRegistry:
    r = CommandRegistry()
    register_builtins(r)
    return r


@dataclass
class _FakeSession:
    thread_id: str = "t1"
    pending_coro: object = None
    messages: list[BaseMessage] = field(default_factory=lambda: [HumanMessage("q", id="h"), AIMessage("a", id="a1")])
    calls: list[dict[str, object]] = field(default_factory=list)
    refuse: str | None = None
    gone: set[str] = field(default_factory=set)  # replies whose original chat was deleted

    async def get_state_messages(self) -> list[BaseMessage]:
        return self.messages

    async def fork_points(self) -> list[ForkPoint]:
        return _mark(fork_points(self.messages), self.gone)

    async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
        self.calls.append({"at_message_id": at_message_id, "name": name})
        if self.refuse:
            raise ForkRefused(self.refuse)
        self.thread_id = uuid.uuid4().hex
        self.messages = []
        return self.thread_id


def _mark(points: list[ForkPoint], gone: set[str]) -> list[ForkPoint]:
    from dataclasses import replace

    return [replace(p, available=p.message_id not in gone) for p in points]


_TWO_TURNS: list[BaseMessage] = [HumanMessage("q1", id="h1"), AIMessage("a1", id="a1"),
                                 HumanMessage("q2", id="h2"), AIMessage("a2", id="a2")]
NOTE = "Some fork points are unavailable because the original chat was deleted."


async def _dispatch(line: str, session: _FakeSession) -> str:
    console = Console(record=True, width=200)
    _registry().dispatch(line, session, console)  # type: ignore[arg-type]
    coro, session.pending_coro = session.pending_coro, None
    if coro is not None:
        await coro  # type: ignore[misc]
    return console.export_text()


def test_parse_fork_arg():
    assert _parse_fork_arg("") == ("latest", None, None)
    assert _parse_fork_arg("pick") == ("pick", None, None)
    assert _parse_fork_arg("pick my exp") == ("pick", None, "my exp")  # the name was dropped (#223)
    assert _parse_fork_arg("3") == ("n", 3, None)
    assert _parse_fork_arg("3 my exp") == ("n", 3, "my exp")
    assert _parse_fork_arg("my exp") == ("latest", None, "my exp")
    assert _parse_fork_arg("²") == ("latest", None, "²")  # isdigit but not int()-able: a name, not a crash


def test_fork_registered_interactive_only_and_safe_while_busy():
    cmd = _registry().get("fork")
    assert cmd is not None and cmd.interactive_only is True and cmd.category == "session"
    assert is_safe_while_busy("/fork pick")


async def test_runner_fork_switches_thread_and_keeps_pair(monkeypatch):
    from ziro.graph.interrupts import render_non_interactive
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.runtime.runner import TurnRunner
    from ziro.spec import AgentSpec
    from ziro.state.threads_index import set_thread_llm, thread_llm
    from langgraph.store.memory import InMemoryStore

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    # the fork's openai pair rebuilds the graph, whose summary model would be a real client needing a key
    monkeypatch.setattr("ziro.llm.registry.build_adapter", lambda *a, **k: llm)
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False,
                        profile=SpecProfile(AgentSpec(name="fk")), llm=llm,
                        store=InMemoryStore(), checkpointer=MemorySaver())
    async with runner.session():
        human, _ = runner.make_human("hi", None)
        await runner.run_turn(human, renderer=render_non_interactive)
        src = runner.thread_id
        set_thread_llm(src, "openai", "gpt-x")
        new = await runner.fork()
    assert runner.thread_id == new != src
    assert thread_llm(new) == ("openai", "gpt-x")
    assert (runner.active_provider, runner.active_model) == ("openai", "gpt-x")


async def test_repl_fork_prints_notice_and_switches():
    s = _FakeSession()
    out = await _dispatch("/fork exp", s)
    assert s.calls == [{"at_message_id": "a1", "name": "exp"}]
    assert f"Forked t1 to {s.thread_id}. Return to the original with /thread t1." in out


async def test_repl_fork_pick_lists_numbered_replies():
    s = _FakeSession()
    out = await _dispatch("/fork pick", s)
    assert "1. a" in out and "Run /fork <n> [name] to fork at one." in out
    assert s.calls == []


async def test_repl_fork_pick_with_a_name_carries_it_into_the_hint():
    out = await _dispatch("/fork pick my exp", _FakeSession())
    assert "Run /fork <n> my exp to fork at one." in out


async def test_repl_fork_pick_dims_unavailable_points_and_notes_why():
    s = _FakeSession(messages=list(_TWO_TURNS), gone={"a1"})
    console = Console(record=True, width=200, force_terminal=True, color_system="truecolor")
    _registry().dispatch("/fork pick", s, console)  # type: ignore[arg-type]
    await s.pending_coro  # type: ignore[misc]
    out = console.export_text(clear=False)
    assert "1. a1 (unavailable)" in out and "2. a2\n" in out and NOTE in out
    first, second = console.export_text(styles=True).splitlines()[:2]
    assert first.startswith("\x1b[2m") and not second.startswith("\x1b[2m")  # only the unavailable row is dim


async def test_repl_fork_pick_without_unavailable_points_has_no_note():
    assert NOTE not in await _dispatch("/fork pick", _FakeSession(messages=list(_TWO_TURNS)))


async def test_repl_fork_n_refuses_an_unavailable_point():
    s = _FakeSession(messages=list(_TWO_TURNS), gone={"a1"})
    out = await _dispatch("/fork 1", s)
    assert "the thread it was copied from is no longer saved" in out and s.calls == []
    await _dispatch("/fork", s)
    assert s.calls == [{"at_message_id": "a2", "name": None}]


async def test_repl_fork_pick_when_no_point_is_available_says_so():
    s = _FakeSession(messages=list(_TWO_TURNS), gone={"a1", "a2"})
    out = await _dispatch("/fork pick", s)
    assert "No reply here can be forked" in out and "1. a1" not in out


async def test_repl_fork_out_of_range_is_refused():
    s = _FakeSession()
    out = await _dispatch("/fork 5", s)
    assert "No agent reply 5: pick 1-1." in out and s.calls == []


async def test_repl_fork_refusal_from_engine_is_printed():
    s = _FakeSession(refuse="No saved checkpoint ends on that reply (its history was cleared).")
    out = await _dispatch("/fork", s)
    assert "No saved checkpoint ends on that reply (its history was cleared)." in out
    assert s.thread_id == "t1"


async def test_chat_session_fork_rescues_resync():
    from tests.test_onboarding_commands import _session
    from tests.test_session_fork import _tiny_graph, _turn

    s = _session()
    saver = MemorySaver()
    s.checkpointer = saver
    await _turn(_tiny_graph(saver), s.thread_id, "q1", 1)
    src = s.thread_id
    new = await s.fork()
    assert s.pending_coro is None
    assert s.thread_id == new != src


# ---- Task A6: TUI /fork and the fork picker ---------------------------------


def _tui_runner(messages: list[BaseMessage] | None = None, gone: frozenset[str] = frozenset()):
    from tests.test_tui_snapshots import _SnapRunner

    @dataclass
    class _ForkRunner(_SnapRunner):
        msgs: list[BaseMessage] = field(default_factory=list)
        calls: list[dict[str, object]] = field(default_factory=list)

        async def get_state_messages(self) -> list:
            return self.msgs

        async def fork_points(self) -> list[ForkPoint]:
            return _mark(fork_points(self.msgs), set(gone))

        async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
            self.calls.append({"at_message_id": at_message_id, "name": name})
            self.thread_id = "t2"
            return "t2"

        async def _resync_plugin_mcp(self) -> None:
            return None

    return _ForkRunner(msgs=list(messages or _TWO_TURNS))


async def test_tui_fork_refused_while_busy():
    from tests.test_tui import _transcript_text
    from tests.test_tui_snapshots import snap_app_factory

    runner = _tui_runner()
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        assert await app._handle_command("/fork") is True
        await pilot.pause()
        assert "Wait for the current turn to finish, then run /fork." in _transcript_text(app)
    assert runner.calls == []


async def test_tui_fork_pick_opens_picker_and_forks_selected():
    from tests.test_tui import _transcript_text
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    runner = _tui_runner()
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork pick")
        await pilot.pause()
        assert isinstance(app.screen, ForkPickerModal)
        await pilot.press("up")
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert runner.calls == [{"at_message_id": "a1", "name": None}]
        assert "Forked from t1. Return to the original with /thread t1." in _transcript_text(app)


async def test_tui_fork_pick_with_a_name_names_the_fork():
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    runner = _tui_runner()
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork pick my exp")
        await pilot.pause()
        assert isinstance(app.screen, ForkPickerModal)
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert runner.calls == [{"at_message_id": "a2", "name": "my exp"}]


async def test_tui_fork_n_out_of_range():
    from tests.test_tui import _transcript_text
    from tests.test_tui_snapshots import snap_app_factory

    runner = _tui_runner()
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork 9")
        await pilot.pause()
        assert "No agent reply 9: pick 1-2." in _transcript_text(app)
    assert runner.calls == []


async def test_tui_fork_picker_skips_and_refuses_unavailable_points():
    from textual.widgets import OptionList

    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    three = [*_TWO_TURNS, HumanMessage("q3", id="h3"), AIMessage("a3", id="a3")]
    runner = _tui_runner(three, gone=frozenset({"a1", "a3"}))
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork pick")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, ForkPickerModal)
        ol = modal.query_one("#fork-list", OptionList)
        assert ol.highlighted == 1  # the latest available, not the latest
        assert [ol.get_option_at_index(i).disabled for i in range(3)] == [True, False, True]
        assert str(modal.query_one("#fork-note").render()) == NOTE
        for key in ("up", "down"):
            await pilot.press(key)
            assert ol.highlighted == 1  # disabled rows are skipped both ways
        ol.highlighted = 0  # even forced onto a disabled row, Enter does nothing
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen is modal and runner.calls == []
        await pilot.click(OptionList, offset=(2, 1))  # the first row, disabled
        await pilot.pause()
        assert app.screen is modal and runner.calls == []


async def test_tui_fork_picker_has_no_note_when_all_points_are_available():
    from textual.css.query import NoMatches

    from tests.test_tui_snapshots import snap_app_factory

    app = snap_app_factory(_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork pick")
        await pilot.pause()
        with pytest.raises(NoMatches):
            app.screen.query_one("#fork-note")


async def test_tui_fork_pick_with_no_available_point_refuses_without_a_picker():
    from tests.test_tui import _transcript_text
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    app = snap_app_factory(_tui_runner(gone=frozenset({"a1", "a2"})))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/fork pick")
        await pilot.pause()
        assert not isinstance(app.screen, ForkPickerModal)
        assert "No reply here can be forked" in _transcript_text(app)


async def test_fork_picker_renders_brackets_literally():
    from textual.widgets import OptionList

    from tests.test_tui_snapshots import snap_app_factory
    from ziro.state.fork import ForkPoint
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    app = snap_app_factory(_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.push_screen(ForkPickerModal([ForkPoint(1, "a1", "[bold]x[/b]")]))
        await pilot.pause()
        opt = app.screen.query_one("#fork-list", OptionList).get_option_at_index(0)
        assert str(opt.prompt) == "1. [bold]x[/b]"


# ---- Task A7: --fork-session ------------------------------------------------


def test_fork_session_without_resume_errors(monkeypatch, capsys):
    import sys

    from ziro_cli.main import main

    monkeypatch.setattr(sys, "argv", ["ziro", "--fork-session"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "--fork-session requires --resume <id>" in capsys.readouterr().err


async def _seed_sqlite_thread(tid: str) -> None:
    from tests.test_session_fork import _tiny_graph, _turn
    from ziro.memory.checkpointer import get_checkpointer

    async with get_checkpointer() as saver:
        await _turn(_tiny_graph(saver), tid, "q1", 1)


def _rows(db, tid: str) -> list[tuple[object, ...]]:
    import sqlite3

    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT checkpoint_id, checkpoint, metadata FROM checkpoints "
                           "WHERE thread_id=? ORDER BY checkpoint_id", (tid,)).fetchall()
    finally:
        con.close()


def test_resume_fork_session_opens_new_id_and_leaves_source_identical(monkeypatch, capsys):
    import asyncio

    from ziro.core.paths import resolve_workspace_data_dir
    from ziro_cli.main import _fork_session_or_exit

    monkeypatch.delenv("DATABASE_URL", raising=False)
    asyncio.run(_seed_sqlite_thread("src"))
    db = resolve_workspace_data_dir() / "checkpoints.db"
    before = _rows(db, "src")
    assert before
    new = _fork_session_or_exit("src")
    assert new != "src"
    assert _rows(db, "src") == before
    assert len(_rows(db, new)) == 1
    assert f"Forked src to {new}." in capsys.readouterr().err


def test_fork_session_unknown_id_exits_nonzero(monkeypatch, capsys):
    from ziro_cli.main import _fork_session_or_exit

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit) as exc:
        _fork_session_or_exit("nope")
    assert exc.value.code == 1
    assert "error: No saved conversation for thread nope." in capsys.readouterr().err


def test_print_fork_session_runs_on_the_fork(monkeypatch, capsys):
    import sys

    import ziro.core.config as config
    import ziro.runtime.runner as runner_mod
    import ziro.state.users as users
    import ziro_cli.main as cli_main

    seen: dict[str, object] = {}

    async def _print_once(**kw: object) -> dict[str, object]:
        seen.update(kw)
        return {"reply": "ok"}

    monkeypatch.setattr(cli_main, "_fork_session_or_exit", lambda tid: "NEW")
    monkeypatch.setattr(runner_mod, "print_once", _print_once)
    monkeypatch.setattr(config, "headless_problem", lambda agent, thread: None)
    monkeypatch.setattr(users, "last_user", lambda: "u")
    monkeypatch.setattr(sys, "argv", ["ziro", "-p", "hi", "--thread", "src", "--fork-session"])
    cli_main.main()
    assert seen["thread_id"] == "NEW"


def test_chat_once_fork_session_requires_thread(monkeypatch, capsys):
    import sys

    from ziro_cli.cli.chat_once import main

    monkeypatch.setattr(sys, "argv", ["chat_once", "--message", "hi", "--fork-session"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "--fork-session requires --thread <id>" in capsys.readouterr().err
