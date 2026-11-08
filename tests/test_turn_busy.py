"""F45 6.2: a turn refused because another process runs the thread is said plainly by every host."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from dataclasses import dataclass

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from unittest.mock import MagicMock

from ziro.runtime.turns import TURN_BUSY_MESSAGE, TurnBusy

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_the_message_is_plain():
    assert str(TurnBusy()) == TURN_BUSY_MESSAGE
    assert TURN_BUSY_MESSAGE == ("This thread has a turn running in another ziro process. "
                                 "Wait for it to finish, or open another thread.")
    assert "—" not in TURN_BUSY_MESSAGE and "–" not in TURN_BUSY_MESSAGE


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


# ---- TUI -------------------------------------------------------------------------------------------------

async def test_tui_shows_a_notice_and_stays_usable():
    from tests.test_tui import ChatInput, TurnResult, ZiroTUI, _FakeRunner, _transcript_text

    @dataclass
    class _Busy(_FakeRunner):
        busy: bool = True

        async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
            if self.busy:
                self.busy = False  # the other process is gone for the next line
                raise TurnBusy()
            return await super().run_turn(human, renderer=renderer, on_event=on_event)

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        app = ZiroTUI(_Busy(reply="second one worked"), graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one(ChatInput).value = "first"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            text = " ".join(_transcript_text(app).split())  # the log wraps long lines
            assert TURN_BUSY_MESSAGE in text and "error" not in text.lower()
            assert app._busy is False
            app.query_one(ChatInput).value = "second"  # input is usable: the next line runs
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "second one worked" in _transcript_text(app)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)


# ---- REPL ------------------------------------------------------------------------------------------------

async def test_repl_prints_one_line_and_the_prompt_returns(monkeypatch, capsys):
    from tests.test_plugins_runner_wiring import _repl_stack
    from ziro.runtime import turns

    real_open = turns.IndexMarker.open
    attempts: list[int] = []

    def open_marker(self, marker):
        attempts.append(1)
        if len(attempts) == 1:
            raise TurnBusy()
        return real_open(self, marker)

    monkeypatch.setattr(turns.IndexMarker, "open", open_marker)
    cli_main = _repl_stack(monkeypatch, ["first", "second", "/quit"])
    await asyncio.wait_for(cli_main.chat("u"), timeout=60)
    out = capsys.readouterr().out
    assert out.count(TURN_BUSY_MESSAGE) == 1  # one printed line
    assert len(attempts) == 2  # the prompt came back and "second" ran a turn
    assert "Traceback" not in out and "hi there" in out


# ---- ziro -p ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("as_json", [False, True])
def test_print_mode_says_it_on_stderr_exits_nonzero_and_keeps_stdout_clean(monkeypatch, capsys, as_json):
    import ziro.runtime.runner as runner_mod
    import ziro.state.users as users

    async def busy(**_kw):
        raise TurnBusy()

    monkeypatch.setattr(runner_mod, "print_once", busy)
    monkeypatch.setattr(users, "last_user", lambda: "u")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setattr(sys, "argv", ["ziro", "-p", "hi", *(["--json"] if as_json else [])])
    from ziro_cli.main import main

    with pytest.raises(SystemExit) as exc:
        main()
    captured = capsys.readouterr()
    assert exc.value.code not in (0, None)
    assert captured.out == ""  # no half-written JSON, no reply
    assert captured.err.strip() == TURN_BUSY_MESSAGE  # plain text, not an {"error": ...} blob
    assert not captured.err.lstrip().startswith("{")


# ---- SDK -------------------------------------------------------------------------------------------------

def test_sdk_raises_turn_busy_and_documents_it(monkeypatch):
    from ziro import create_agent
    from ziro.agent import Agent
    from ziro.core.embeddings import EmbeddingsProvider
    from ziro.core.paths import resolve_workspace_data_dir
    from ziro.subagents.leases import OwnerId
    from ziro.subagents.records import SqliteSpawnRecords

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = lambda *_a, **_k: AIMessage(content="pong")
    agent = create_agent(llm=llm, memory=InMemoryStore())  # the default (durable) checkpointer
    try:
        assert agent.chat("hi", user="alice") == "pong"
        # another live process now holds this thread's root lease
        other = OwnerId(os.uname().nodename, os.getpid(), None, "another-process")
        records = SqliteSpawnRecords(resolve_workspace_data_dir() / "checkpoints.db")
        assert records.claim_root(agent.thread_id, other.encode(),
                                  {"data_dir": str(resolve_workspace_data_dir()), "user_id": "alice",
                                   "session_id": agent.thread_id})
        with pytest.raises(TurnBusy) as exc:
            agent.turn("again")
        assert str(exc.value) == TURN_BUSY_MESSAGE
        assert records.finish_root(agent.thread_id, other.encode())  # the other process finished
        assert agent.chat("once more") == "pong"  # and the thread is usable again
    finally:
        agent.close()
    for method in (Agent.aturn, Agent.turn):
        assert "TurnBusy" in (method.__doc__ or "")
