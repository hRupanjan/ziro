"""F44 Part A: /fork in the REPL and TUI, TurnRunner/ChatSession.fork, --fork-session."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from rich.console import Console

from ziro.state.fork import ForkRefused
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

    async def get_state_messages(self) -> list[BaseMessage]:
        return self.messages

    async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
        self.calls.append({"at_message_id": at_message_id, "name": name})
        if self.refuse:
            raise ForkRefused(self.refuse)
        self.thread_id = uuid.uuid4().hex
        self.messages = []
        return self.thread_id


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
    assert _parse_fork_arg("3") == ("n", 3, None)
    assert _parse_fork_arg("3 my exp") == ("n", 3, "my exp")
    assert _parse_fork_arg("my exp") == ("latest", None, "my exp")


def test_fork_registered_interactive_only_and_safe_while_busy():
    cmd = _registry().get("fork")
    assert cmd is not None and cmd.interactive_only is True and cmd.category == "session"
    assert is_safe_while_busy("/fork pick")


async def test_runner_fork_switches_thread_and_keeps_pair():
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


def _tui_runner(messages: list[BaseMessage] | None = None):
    from tests.test_tui_snapshots import _SnapRunner

    @dataclass
    class _ForkRunner(_SnapRunner):
        msgs: list[BaseMessage] = field(default_factory=list)
        calls: list[dict[str, object]] = field(default_factory=list)

        async def get_state_messages(self) -> list:
            return self.msgs

        async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
            self.calls.append({"at_message_id": at_message_id, "name": name})
            self.thread_id = "t2"
            return "t2"

        async def _resync_plugin_mcp(self) -> None:
            return None

    return _ForkRunner(msgs=list(messages or [
        HumanMessage("q1", id="h1"), AIMessage("a1", id="a1"),
        HumanMessage("q2", id="h2"), AIMessage("a2", id="a2"),
    ]))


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
