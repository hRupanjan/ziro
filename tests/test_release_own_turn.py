"""F45 6.2: ending a session or switching a thread clears the open-turn marker only when this process owns it."""

from __future__ import annotations

import asyncio
import os

import psutil
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.runtime.turns import TurnBusy, release_own_turn
from ziro.state import threads_index as ti


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


def _created(pid: int) -> float:
    return psutil.Process(pid).create_time()


def _own(turn_id: str = "mine") -> ti.TurnMarker:
    return ti.TurnMarker(turn_id, os.getpid(), _created(os.getpid()))


def _other_live(turn_id: str = "theirs") -> ti.TurnMarker:
    """A marker of another LIVE process (our parent)."""
    return ti.TurnMarker(turn_id, os.getppid(), _created(os.getppid()))


def test_only_a_marker_this_process_owns_is_released():
    ti.open_turn("t", _own())
    assert release_own_turn("t") and ti.turn_marker("t") is None
    assert not release_own_turn("t")  # nothing left

    ti.open_turn("t", _other_live())
    assert not release_own_turn("t")  # another live process's turn
    assert ti.turn_marker("t") is not None and ti.turn_marker("t").turn_id == "theirs"

    ti.open_turn("t", ti.TurnMarker("dead", 2**30, None))
    assert not release_own_turn("t") and ti.turn_marker("t") is not None  # a crash stays for the resume offer

    ti.open_turn("t", ti.TurnMarker("reused", os.getpid(), _created(os.getpid()) + 100))
    assert not release_own_turn("t") and ti.turn_marker("t") is not None  # our pid, but not our process


def test_release_also_finishes_our_root_lease(tmp_path):
    from ziro.core.paths import resolve_workspace_data_dir
    from ziro.runtime.turns import IndexMarker
    from ziro.subagents.records import SqliteSpawnRecords

    resolve_workspace_data_dir().mkdir(parents=True, exist_ok=True)
    records = SqliteSpawnRecords(resolve_workspace_data_dir() / "checkpoints.db")
    IndexMarker("t", records).open(_own())
    assert records.owner_of("t") is not None
    assert release_own_turn("t", records)
    assert records.claim_root("t", "someone-else", {"data_dir": "d", "user_id": "u", "session_id": "t"})  # free again


def _runner(monkeypatch, thread_id: str):
    from tests.test_runner import _FakeProfile
    from ziro.runtime import runner as runner_mod

    prof = _FakeProfile()
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)
    return runner_mod.TurnRunner("u", agent=None, thread_id=thread_id, interactive=False,
                                 store=InMemoryStore(), checkpointer=MemorySaver())


@pytest.mark.parametrize("marker_of, cleared", [("mine", True), ("theirs", False)])
def test_runner_session_end(monkeypatch, marker_of, cleared):
    r = _runner(monkeypatch, "t")

    async def noop(*_a, **_k):
        return None

    for name in ("_rebuild", "_shutdown_lsp", "_await_monitors_gone", "_fire_session_end", "_cancel_mcp_task"):
        monkeypatch.setattr(r, name, noop)
    monkeypatch.setattr(r, "_recover_bg_shells", lambda: None)
    monkeypatch.setattr(r, "_start_scratch_gc", lambda: None)
    monkeypatch.setattr(r, "_stop_monitors", lambda: None)
    ti.open_turn("t", _own() if marker_of == "mine" else _other_live())

    async def run():
        async with r.session():
            pass

    asyncio.run(run())
    assert (ti.turn_marker("t") is None) is cleared


@pytest.mark.parametrize("marker_of, cleared", [("mine", True), ("theirs", False)])
def test_runner_switch_thread(monkeypatch, marker_of, cleared):
    r = _runner(monkeypatch, "t")
    monkeypatch.setattr(r, "_close_bash_session", lambda: None)
    ti.open_turn("t", _own() if marker_of == "mine" else _other_live())
    r.switch_thread("t2")
    assert (ti.turn_marker("t") is None) is cleared


@pytest.mark.parametrize("marker_of, cleared", [("mine", True), ("theirs", False)])
def test_chat_session_switch_thread(monkeypatch, marker_of, cleared):
    import ziro_cli.commands.session as s
    from tests.test_session_coupling import _FakeProfile

    sess = s.ChatSession.__new__(s.ChatSession)
    sess.profile = _FakeProfile()
    sess.reasoning_effort = None
    sess.tool_registry = None
    sess.store = sess.checkpointer = None
    sess.thread_id = "t"
    sess.active_provider, sess.active_model = "openrouter", "m"
    sess._make_config = lambda: {}
    monkeypatch.setattr(sess, "_close_bash_session", lambda: None, raising=False)
    ti.open_turn("t", _own() if marker_of == "mine" else _other_live())
    sess.switch_thread("t2")
    if sess.pending_coro is not None:
        sess.pending_coro.close()
    assert (ti.turn_marker("t") is None) is cleared


async def test_repl_exit_after_turn_busy_leaves_the_other_processes_marker(monkeypatch, capsys):
    from tests.test_plugins_runner_wiring import _repl_stack

    cli_main = _repl_stack(monkeypatch, ["hello", "/quit"])
    from ziro.runtime import turns

    def busy(self, marker):
        raise TurnBusy()

    monkeypatch.setattr(turns.IndexMarker, "open", busy)
    ti.open_turn("u_thread", _other_live())
    import tests.test_plugins_runner_wiring as w

    monkeypatch.setattr(w._ReplSession, "__init__", _with_thread("u_thread", w._ReplSession.__init__))
    await asyncio.wait_for(cli_main.chat("u"), timeout=60)
    assert ti.turn_marker("u_thread") is not None and ti.turn_marker("u_thread").turn_id == "theirs"


def _with_thread(thread_id, original):
    def init(self, **kw):
        original(self, **{**kw, "thread_id": thread_id})

    return init
