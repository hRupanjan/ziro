"""F28 — /user and /threads in-chat commands (session-level semantics)."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _session():
    """A ChatSession with only the fields rebuild_for_user touches."""
    from ziro_cli.commands.session import ChatSession
    from tests.test_tui_snapshots import _FakeProfile

    return ChatSession(
        user_id="old", profile=_FakeProfile(agent_id="default"),  # type: ignore[arg-type]
        thread_id="old_default_aaaa0001", store=None, checkpointer=None,  # type: ignore[arg-type]
    )


def test_rebuild_for_user_swaps_scope_and_thread(iso):
    from ziro_cli.onboarding import users

    s = _session()
    asyncio.run(s.rebuild_for_user("newbie"))
    assert s.user_id == "newbie"
    assert "_" not in s.thread_id and len(s.thread_id) == 32  # fresh thread, pure UUID
    assert s.config["configurable"]["user_id"] == "newbie"
    assert users.last_user() == "newbie"


def test_user_command_lists_and_switches(iso, capsys):
    from rich.console import Console

    from ziro_cli.commands.builtins import _user
    from ziro_cli.onboarding import users

    users.touch_user("alpha")
    s = _session()
    res = _user(s, "", Console())
    assert res.handled
    res = _user(s, "beta", Console())
    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert s.user_id == "beta"


def test_settings_command_asks_on_the_repls_reader(iso, monkeypatch):
    """Langfuse and the database stay in /settings (the provider section is tested in test_login_cli)."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from rich.console import Console

    from ziro.state.env_store import read_env_file
    from ziro_cli.commands.builtins import _settings

    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "DATABASE_URL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    asked: list[bool] = []
    answers = iter(["2", "pk-made-up", "sk-made-up", "", "3", "sqlite:///x.db"])

    def ask(question, *, secret=False):
        asked.append(secret)
        return next(answers)

    s = _session()
    s.reset_langfuse = lambda: None  # type: ignore[method-assign]
    s.repl_input = SimpleNamespace(ask=ask, private_input=nullcontext)  # type: ignore[assignment]
    for _ in range(2):
        assert _settings(s, "", Console()).handled
        asyncio.run(s.pending_coro)
    env = read_env_file()
    assert (env["LANGFUSE_PUBLIC_KEY"], env["LANGFUSE_SECRET_KEY"]) == ("pk-made-up", "sk-made-up")
    assert env["DATABASE_URL"] == "sqlite:///x.db"
    assert asked == [False, False, True, False, False, False]


def test_settings_command_without_a_terminal_asks_nothing(iso, capsys):
    from rich.console import Console

    from ziro_cli.commands.builtins import _settings

    s = _session()
    assert _settings(s, "", Console()).handled
    assert s.pending_coro is None and "Run `ziro setup` in a terminal." in capsys.readouterr().out


def test_threads_command_resumes_and_switches_agent(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("old_researcher_bbbb0002", "old", "researcher", "res chat")
    s = _session()

    async def fake_rebuild(agent_id):
        s.profile.agent_id = agent_id  # stand-in for the real heavy rebuild

    s.rebuild_for_agent = fake_rebuild  # type: ignore[method-assign]
    res = _thread(s, "1", Console())
    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert s.thread_id == "old_researcher_bbbb0002"
    assert s.profile.agent_id == "researcher"


class _FakeSnapshot:
    def __init__(self, messages: list) -> None:
        self.values = {"messages": messages}


class _FakeGraph:
    """Stand-in for the compiled graph's ``aget_state`` — the ASYNC state API
    ``ChatSession.get_state_messages`` (mirroring ``TurnRunner``) must use."""

    def __init__(self, messages: list) -> None:
        self._messages = messages

    async def aget_state(self, config):
        return _FakeSnapshot(self._messages)


def test_get_state_messages_reads_checkpointed_messages(iso):
    """Defect A3: ChatSession has no ``get_state_messages`` at all yet — the
    REPL /threads resume path (and any future /save-style export) needs the
    same checkpoint read TurnRunner already exposes."""
    from langchain_core.messages import AIMessage, HumanMessage

    s = _session()
    s.graph = _FakeGraph([HumanMessage(content="hello"), AIMessage(content="world")])
    msgs = asyncio.run(s.get_state_messages())
    assert [m.content for m in msgs] == ["hello", "world"]


def test_get_state_messages_empty_on_no_graph(iso):
    """No graph yet (never built) → empty list, never a crash."""
    s = _session()
    assert asyncio.run(s.get_state_messages()) == []


def test_threads_command_resume_replays_history_to_console(iso):
    """Defect A3: resuming a thread via /thread must show the user their prior
    chat history — currently _resume_thread only swaps the thread id and prints
    nothing, so a resumed thread looks exactly like a brand-new empty one."""
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti
    from langchain_core.messages import AIMessage, HumanMessage

    ti.record_turn("old_default_ccccdddd", "old", "default", "hi there")
    s = _session()
    s.graph = _FakeGraph([HumanMessage(content="hello"), AIMessage(content="world")])

    console = Console(record=True, width=200)
    res = _thread(s, "1", console)
    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)

    out = console.export_text()
    assert "hello" in out
    assert "world" in out


# --------------------------------------------------------------------------- #
# Command consolidation — the merged /thread command + grouped /help
# --------------------------------------------------------------------------- #

def test_thread_new_starts_fresh(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread

    s = _session()
    old = s.thread_id
    res = _thread(s, "new", Console())
    assert res.handled
    assert s.thread_id != old
    assert "_" not in s.thread_id and len(s.thread_id) == 32  # pure UUID


def test_thread_raw_id_fallback(iso):
    """An id not in the index still switches (old /thread <id> behavior) AND
    replays its history the same way the indexed path does (spec: "Raw
    fallback replays history the same way")."""
    from langchain_core.messages import AIMessage, HumanMessage
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread

    s = _session()
    s.graph = _FakeGraph([HumanMessage(content="h"), AIMessage(content="a")])
    console = Console(record=True, width=200)
    res = _thread(s, "some_unindexed_thread", console)
    assert res.handled and s.thread_id == "some_unindexed_thread"
    assert s.pending_coro is not None  # the replay is queued for the loop
    asyncio.run(s.pending_coro)
    out = console.export_text()
    assert "You: h" in out  # both canned messages replayed, same renderer
    assert "Agent: a" in out


def test_thread_noarg_lists(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("old_default_aaaa0001", "old", "default", "chat one")
    s = _session()
    console = Console(record=True, width=100)
    res = _thread(s, "", console)
    assert res.handled
    assert "chat one" in console.export_text()


# --------------------------------------------------------------------------- #
# Thread deletion (Batch 2) — ChatSession.delete_thread + REPL /thread delete.
# --------------------------------------------------------------------------- #

async def test_chat_session_delete_thread_calls_orchestrator_with_checkpointer(iso, monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    calls: list[tuple[str, object, object]] = []

    async def fake_delete(thread_id, *, checkpointer=None, store=None):
        calls.append((thread_id, checkpointer, store))
        return True

    monkeypatch.setattr(cp_mod, "delete_thread", fake_delete)
    s = _session()
    sentinel = object()
    s.checkpointer = sentinel  # type: ignore[assignment]

    store = object()
    s.store = store  # type: ignore[assignment]

    ok = await s.delete_thread("some_other_thread")

    assert ok is True
    assert calls == [("some_other_thread", sentinel, store)]
    assert s.thread_id == "old_default_aaaa0001"  # unchanged — not the current thread


async def test_chat_session_delete_thread_current_thread_starts_fresh(iso, monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    async def fake_delete(thread_id, *, checkpointer=None, store=None):
        return True

    monkeypatch.setattr(cp_mod, "delete_thread", fake_delete)
    s = _session()
    old = s.thread_id

    ok = await s.delete_thread(old)

    assert ok is True
    assert s.thread_id != old
    assert "_" not in s.thread_id and len(s.thread_id) == 32  # pure UUID


def test_thread_delete_command_confirms_and_queues_delete(iso, monkeypatch):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("old_default_bbbb0002", "old", "default", "some chat")
    s = _session()
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    called: list[str] = []

    async def fake_delete_thread(thread_id: str) -> bool:
        called.append(thread_id)
        return True

    s.delete_thread = fake_delete_thread  # type: ignore[method-assign]

    res = _thread(s, "delete 1", Console())

    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert called == ["old_default_bbbb0002"]


def test_thread_delete_command_declined_does_not_queue(iso, monkeypatch):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("old_default_bbbb0002", "old", "default", "some chat")
    s = _session()
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")

    res = _thread(s, "delete 1", Console())

    assert res.handled and s.pending_coro is None


def test_thread_delete_noarg_prints_usage(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread

    s = _session()
    console = Console(record=True, width=100)
    res = _thread(s, "delete", console)
    assert res.handled and s.pending_coro is None
    assert "Usage" in console.export_text()


def test_thread_rm_alias_resolves_by_id(iso, monkeypatch):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("old_default_cccc0003", "old", "default", "another chat")
    s = _session()
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    called: list[str] = []

    async def fake_delete_thread(thread_id: str) -> bool:
        called.append(thread_id)
        return True

    s.delete_thread = fake_delete_thread  # type: ignore[method-assign]

    res = _thread(s, "rm old_default_cccc0003", Console())

    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert called == ["old_default_cccc0003"]


def test_thread_delete_unknown_id_reports_no_such_thread(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _thread

    s = _session()
    console = Console(record=True, width=100)
    res = _thread(s, "delete nope-not-a-thread", console)
    assert res.handled and s.pending_coro is None
    assert "No such thread" in console.export_text()


def test_help_grouped(iso):
    from rich.console import Console

    from ziro_cli.commands.builtins import _help, register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    s = _session()
    s.commands = CommandRegistry()
    register_builtins(s.commands)
    console = Console(record=True, width=100)
    _help(s, "", console)
    out = console.export_text()
    for section in ("session", "config", "tools", "transcript", "control"):
        assert out.count(section.capitalize()) == 1
    assert "/thread" in out and "/theme" in out
    # Flavour is chosen once at launch and is not switchable mid-chat: there is
    # no /flavour command, so it must not appear in the help listing.
    assert "/flavour" not in out
