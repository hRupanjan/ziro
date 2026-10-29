"""F44 Part C: ``/side``, a tool-less side question over the settled checkpoint."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """run_turn records into the threads index; keep it off the dev checkout."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    """Keep the embeddings model + tool index off the test path."""
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm(reply: str = "noted"):
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content=reply)
    return llm


def _runner(llm, saver):
    from ziro.runtime.runner import TurnRunner

    return TurnRunner(
        "alice", agent=None, thread_id=None, interactive=False,
        profile=SpecProfile(AgentSpec(name="echo", system_prompt="You are Echo.")),
        llm=llm, store=InMemoryStore(), checkpointer=saver,
    )


async def _turn(runner, text: str):
    from ziro.graph.interrupts import render_non_interactive

    human, _ = runner.make_human(text, None)
    return await runner.run_turn(human, renderer=render_non_interactive)


async def test_agent_node_uses_render_system_prompt():
    from ziro.graph.nodes import model_input, render_system_prompt
    from ziro.state.snapshot import latest_values

    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello there")
        values = await latest_values(saver, runner.thread_id)
        assert values is not None
        sent = llm.invoke.call_args[0][0]
        system = sent[0]
        assert isinstance(system, SystemMessage)
        assert system.content == render_system_prompt(
            runner.profile, runner._registry, runner.config["configurable"], values
        )
        msgs = list(values["messages"])
        assert isinstance(msgs[-1], AIMessage)
        built = model_input(
            msgs[:-1], model=runner.active_model, provider=runner.active_provider, thread_id=runner.thread_id
        )
        assert built.messages == sent[1:]


# ---- C2: runtime/side.py ---------------------------------------------------------


def _tc(cid: str) -> dict:
    return {"id": cid, "name": "read_file", "args": {}, "type": "tool_call"}


def test_drop_dangling_cases():
    from langchain_core.messages import HumanMessage, ToolMessage

    from ziro.runtime.side import drop_dangling

    h = HumanMessage("hi")
    ai1 = AIMessage("", tool_calls=[_tc("c1")])
    t1 = ToolMessage("r1", tool_call_id="c1")
    ai2 = AIMessage("", tool_calls=[_tc("c2"), _tc("c3")])
    t2 = ToolMessage("r2", tool_call_id="c2")
    assert drop_dangling([h, ai1, t1, ai2, t2]) == [h, ai1, t1]
    done = [h, AIMessage("a")]
    assert drop_dangling(done) == done
    assert drop_dangling([h, ai1, t1]) == [h, ai1, t1]
    assert drop_dangling([ToolMessage("x", tool_call_id="cx")]) == []


def test_drop_dangling_keeps_an_answered_tool_call_with_no_id():
    """A missing call id alone is not "unanswered": the AI message and its results stay (#223)."""
    from langchain_core.messages import HumanMessage, ToolMessage

    from ziro.runtime.side import drop_dangling

    h = HumanMessage("hi")
    ai = AIMessage("", tool_calls=[{"id": None, "name": "read_file", "args": {}, "type": "tool_call"}])
    t = ToolMessage("r", tool_call_id="")
    assert drop_dangling([h, ai, t]) == [h, ai, t]
    assert drop_dangling([h, ai]) == [h]  # no result at all is still a turn in progress


def test_side_request_shape():
    from langchain_core.messages import HumanMessage

    from ziro.runtime.side import SIDE_PREAMBLE, side_request

    req = side_request("SYS", [HumanMessage("hello"), AIMessage("hey")], [("q1", "a1")], "what now?",
                       model=None, provider=None, thread_id=None)
    assert isinstance(req[0], SystemMessage) and req[0].content == "SYS"
    assert req[-3].content == SIDE_PREAMBLE + "\nq1" and isinstance(req[-3], HumanMessage)
    assert isinstance(req[-2], AIMessage) and req[-2].content == "a1"
    assert isinstance(req[-1], HumanMessage) and req[-1].content == SIDE_PREAMBLE + "\nwhat now?"


async def _side(runner, saver, llm, question: str, prior=()):
    from ziro.runtime.side import side_question

    return await side_question(
        runner.thread_id, question, prior=list(prior), checkpointer=saver, llm=llm,
        profile=runner.profile, registry=runner._registry, config=runner.config,
        model=runner.active_model, provider=runner.active_provider,
    )


async def _snapshot(saver, tid):
    from ziro.state.snapshot import thread_config

    return [(t.checkpoint, t.metadata) async for t in saver.alist(thread_config(tid))]


def _texts(msgs) -> list[str]:
    from ziro.graph.state import extract_text

    return [extract_text(m.content) for m in msgs]


async def test_side_answer_reflects_conversation_and_checkpoint_unchanged():
    from ziro.state.threads_index import load_index

    llm, saver = _fake_llm("noted"), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "my cat is Miso")
        before, index_before = await _snapshot(saver, runner.thread_id), load_index()
        llm.invoke.return_value = AIMessage("Miso")
        answer = await _side(runner, saver, runner.spawn_ctx.llm, "what is my cat?")
        assert answer == "Miso"
        req = llm.invoke.call_args[0][0]
        assert any("my cat is Miso" in t for t in _texts(req))
        assert await _snapshot(saver, runner.thread_id) == before
        assert load_index() == index_before


async def test_side_binds_no_tools():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        binds = llm.bind_tools.call_count
        await _side(runner, saver, runner.spawn_ctx.llm, "q?")
        assert llm.bind_tools.call_count == binds
        assert "tools" not in llm.invoke.call_args.kwargs


async def test_side_tags_side_for_langfuse():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        await _side(runner, saver, runner.spawn_ctx.llm, "q?")
        cfg = llm.invoke.call_args[0][1]
        assert "side" in cfg["tags"]
        assert cfg["run_name"] == "ziro-side"


async def test_side_system_prompt_matches_agent_node():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        turn_req = llm.invoke.call_args[0][0]
        await _side(runner, saver, runner.spawn_ctx.llm, "q?")
        side_req = llm.invoke.call_args[0][0]
        assert side_req[0].content == turn_req[0].content
        assert side_req[1:len(turn_req)] == turn_req[1:]


async def test_side_drops_trailing_dangling_tool_call():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        await runner.graph.aupdate_state(
            runner.config, {"messages": [AIMessage("", tool_calls=[_tc("d1")])]}, as_node="agent"
        )
        await _side(runner, saver, runner.spawn_ctx.llm, "q?")
        req = llm.invoke.call_args[0][0]
        assert not any(c.get("id") == "d1" for m in req for c in (getattr(m, "tool_calls", None) or []))
        assert not any(getattr(m, "tool_call_id", None) == "d1" for m in req)


async def test_second_side_question_sees_first():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        await _side(runner, saver, runner.spawn_ctx.llm, "q2", prior=[("q1", "a1")])
        req = llm.invoke.call_args[0][0]
        assert isinstance(req[-2], AIMessage) and req[-2].content == "a1"


async def test_side_on_empty_thread_raises():
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        with pytest.raises(ValueError, match="Nothing to ask about yet: this thread has no messages."):
            await _side(runner, saver, runner.spawn_ctx.llm, "q?")


# ---- C3: runner, REPL session and the /side command -----------------------------


def _registry():
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    r = CommandRegistry()
    register_builtins(r)
    return r


class _FakeSideSession:
    def __init__(self, answer: str = "A1", fail: Exception | None = None):
        self.thread_id = "t1"
        self.pending_coro = None
        self.side_history: dict[str, list[tuple[str, str]]] = {}
        self.answer, self.fail = answer, fail

    async def side_question(self, question, prior):
        if self.fail:
            raise self.fail
        return self.answer


async def _dispatch(line: str, session) -> str:
    from rich.console import Console

    console = Console(record=True, width=200)
    _registry().dispatch(line, session, console)
    coro, session.pending_coro = session.pending_coro, None
    if coro is not None:
        await coro
    return console.export_text()


def test_side_registered_interactive_only_and_safe_while_busy():
    from ziro_cli.commands.builtins import is_safe_while_busy

    cmd = _registry().get("side")
    assert cmd is not None and cmd.interactive_only and cmd.category == "session"
    assert is_safe_while_busy("/side what now?")


def test_chat_once_refuses_side():
    import asyncio

    from ziro_cli.cli import chat_once

    result = asyncio.run(chat_once.run("u", "/side hi", None))
    assert result["error"] == "/side is interactive-only (not supported in single-shot)"


async def test_repl_side_prints_prefixed_and_reshows_last():
    s = _FakeSideSession()
    assert "[side] A1" in await _dispatch("/side q1", s)
    assert s.side_history == {"t1": [("q1", "A1")]}
    assert "[side] A1" in await _dispatch("/side", s)
    assert "No side question yet: /side <question>" in await _dispatch("/side", _FakeSideSession())


async def test_repl_side_prints_brackets_literally():
    s = _FakeSideSession(answer="[bold]x[/b]")
    assert "[side] [bold]x[/b]" in await _dispatch("/side q", s)


async def test_repl_side_failure_keeps_history():
    s = _FakeSideSession(fail=RuntimeError("boom"))
    assert "[side] Side question failed: boom" in await _dispatch("/side q", s)
    assert s.side_history.get("t1", []) == []


async def test_runner_side_question_wires_live_llm():
    from ziro.runtime.side import SIDE_PREAMBLE

    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        llm.invoke.return_value = AIMessage("side answer")
        assert await runner.side_question("q", []) == "side answer"
        assert llm.invoke.call_args[0][0][-1].content.startswith(SIDE_PREAMBLE)
        assert await runner.side_question("q", [], thread_id=runner.thread_id) == "side answer"


async def test_runner_side_question_refuses_a_thread_it_moved_off():
    """A switch restores the new thread's provider, model and mode: reading the pinned thread's
    messages with them sent one thread's conversation to another thread's provider (#223)."""
    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello")
        t1 = runner.thread_id
        runner.new_thread()
        llm.invoke.reset_mock()
        with pytest.raises(ValueError, match=r"^The conversation switched before the side question ran"):
            await runner.side_question("q", [], thread_id=t1)
        llm.invoke.assert_not_called()


# ---- C4: TUI /side overlay ---------------------------------------------------------


def _side_tui_runner(answer: str = "A", fail: Exception | None = None, gate=None):
    from dataclasses import dataclass, field

    from tests.test_tui_snapshots import _SnapRunner

    @dataclass
    class _SideRunner(_SnapRunner):
        calls: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)

        async def side_question(self, question, prior, thread_id=None):
            self.calls.append((question, list(prior)))
            if gate is not None:
                await gate.wait()
            if fail is not None:
                raise fail
            return answer

    return _SideRunner()


def _answer_text(modal) -> str:
    from textual.widgets import Static

    return str(modal.query_one("#side-answer", Static).render())


async def test_tui_side_opens_overlay_while_busy():
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import SideAnswerModal

    app = snap_app_factory(_side_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        assert await app._handle_command("/side what?") is True
        await pilot.pause()
        assert isinstance(app.screen, SideAnswerModal)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _answer_text(app.screen) == "A"
        assert app._side_history["t1"] == [("what?", "A")]
        assert app._busy is True


@pytest.mark.parametrize("key", ["space", "enter", "escape"])
async def test_side_overlay_closes_on_space_enter_esc(key):
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import SideAnswerModal

    app = snap_app_factory(_side_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/side what?")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, SideAnswerModal)
        await pilot.press(key)
        await pilot.pause()
        assert not isinstance(app.screen, SideAnswerModal)


async def test_side_answer_after_dismiss_is_kept():
    import asyncio

    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import SideAnswerModal

    gate = asyncio.Event()
    app = snap_app_factory(_side_tui_runner(gate=gate))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/side q")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, SideAnswerModal)
        gate.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app._side_history["t1"] == [("q", "A")]


async def test_tui_side_does_not_cancel_running_turn():
    import asyncio

    from tests.test_tui_snapshots import snap_app_factory

    app = snap_app_factory(_side_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        turn_done = asyncio.Event()
        turn = app.run_worker(turn_done.wait(), exclusive=True)
        await app._handle_command("/side q")
        for _ in range(20):
            await pilot.pause()
            if app._side_history.get("t1"):
                break
        assert app._side_history["t1"] == [("q", "A")]
        assert not turn.is_cancelled and not turn.is_finished
        turn_done.set()
        await app.workers.wait_for_complete()


async def test_tui_side_pins_the_thread_it_was_asked_on():
    """A thread switch queued just before /side ran first on the graph loop, so the side call read the
    NEW thread's messages with the OLD thread's side history (#223)."""
    import asyncio
    from dataclasses import dataclass, field

    from tests.test_tui_snapshots import _SnapRunner, snap_app_factory

    gate = asyncio.Event()

    @dataclass
    class _Runner(_SnapRunner):
        read_from: list[str] = field(default_factory=list)

        async def side_question(self, question, prior, thread_id=None):
            await gate.wait()  # the queued switch lands before the side call reads its thread
            self.read_from.append(thread_id or self.thread_id)
            return "A"

    runner = _Runner()
    app = snap_app_factory(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._side_history["t1"] = [("q0", "a0")]
        await app._handle_command("/side q")
        await pilot.pause()
        runner.thread_id = "t2"
        gate.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert runner.read_from == ["t1"]
    assert app._side_history["t1"] == [("q0", "a0"), ("q", "A")]


async def test_tui_side_reshow_and_empty():
    from tests.test_tui import _transcript_text
    from tests.test_tui_snapshots import snap_app_factory
    from ziro_cli.tui.screens.info_modals import SideAnswerModal

    app = snap_app_factory(_side_tui_runner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/side")
        await pilot.pause()
        assert "No side question yet: /side <question>" in _transcript_text(app)
        await app._handle_command("/side q1")
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        await app._handle_command("/side")
        await pilot.pause()
        assert isinstance(app.screen, SideAnswerModal)
        assert _answer_text(app.screen) == "A"


async def test_tui_side_error_in_overlay():
    from tests.test_tui_snapshots import snap_app_factory

    app = snap_app_factory(_side_tui_runner(fail=RuntimeError("down")))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/side q")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _answer_text(app.screen) == "Side question failed: down"
        assert app._side_history["t1"] == []
