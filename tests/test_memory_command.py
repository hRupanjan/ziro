"""``/memory`` over the memory provider (C3).

The text helper is pure and async; every surface runs it under a 6 s budget
(``_run_memory``), so a hung provider shows ``memory provider unavailable``
instead of freezing the UI or crashing the REPL.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from typing import Literal

from ziro.memory.models import MemoryConfig
from ziro.memory.provider import MemoryEntry, MemoryHit, MemoryIndex, MemoryItem, Scope


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def _item(
    scope: Scope, id: str, origin: Literal["agent", "extractor", "import"] = "agent"
) -> MemoryItem:
    now = datetime.now(timezone.utc)
    return MemoryItem(
        id=id, scope=scope, title=f"Title {id}", description="d", body="body text",
        type=None, salience=0.5, created_at=now, updated_at=now, origin=origin,
    )


class FakeMemory:
    """Recording provider double with a canned two-entry index."""

    def __init__(self):
        self.calls: list[tuple] = []

    async def index(self, scopes, budget_tokens):
        self.calls.append(("index", list(scopes), budget_tokens))
        return MemoryIndex(
            [
                MemoryEntry("agent:k1", Scope("agent", "a"), "First", "d1"),
                MemoryEntry("user:k2", Scope("user", "u"), "Second", "d2"),
            ],
            "v",
        )

    async def search(self, scopes, query, k):
        self.calls.append(("search", list(scopes), query, k))
        return [MemoryHit(MemoryEntry("agent:k1", Scope("agent", "a"), "First", "d1"), "snip", 0.5)]

    async def get(self, scope, id):
        self.calls.append(("get", scope, id))
        origin: Literal["agent", "extractor", "import"] = "import" if id == "user:k2" else "agent"
        return _item(scope, id, origin)

    async def save(self, scope, draft, *, origin):
        self.calls.append(("save", scope, draft, origin))
        raise AssertionError("save is not used by /memory")

    async def forget(self, scope, id):
        self.calls.append(("forget", scope, id))
        return True


def _scopes() -> list[Scope]:
    return [Scope("agent", "a"), Scope("user", "u"), Scope("project", "ws-1")]


@pytest.mark.parametrize(
    "arg,expected",
    [
        ("", ("[agent]", "- agent:k1: First  (agent)", "[user]", "- user:k2: Second  (import)")),
        ("search uv", ("- agent:k1 | First | snip",)),
        ("show agent:k", ("agent:k (agent)", "# Title agent:k", "body text")),
        ("forget agent:k", ("forgot agent:k",)),
        ("forget uses-uv", ("forgot project:uses-uv",)),
        ("path", ("host provider",)),
    ],
)
async def test_memory_text_subcommands(arg, expected):
    from ziro_cli.commands.builtins import memory_command_text

    provider = FakeMemory()
    text = await memory_command_text(
        arg, provider, _scopes(), Path("/tmp/ws"), budget_tokens=2000
    )
    for fragment in expected:
        assert fragment in text
    if arg == "forget uses-uv":
        assert ("forget", _scopes()[2], "project:uses-uv") in provider.calls


async def test_memory_path_shows_default_provider_dir(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.ziro_provider import ZiroMemoryProvider
    from ziro_cli.commands.builtins import memory_command_text

    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    text = await memory_command_text("path", provider, _scopes(), tmp_path, budget_tokens=2000)
    from ziro.core.paths import memory_layers

    assert text == str(memory_layers(tmp_path)[0])


def test_run_memory_with_graph_loop():
    from ziro_cli.commands.builtins import _run_memory

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:

        async def ok():
            return "from the graph loop"

        assert _run_memory(lambda: ok(), loop=loop) == "from the graph loop"
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_run_memory_without_loop():
    from ziro_cli.commands.builtins import _run_memory

    result: dict = {}

    def _thread():

        async def ok():
            return "from a plain thread"

        result["text"] = _run_memory(lambda: ok())

    thread = threading.Thread(target=_thread)
    thread.start()
    thread.join()
    assert result["text"] == "from a plain thread"


def test_run_memory_wedged_loop_times_out():
    from ziro_cli.commands.builtins import MEMORY_UNAVAILABLE, _run_memory

    loop = asyncio.new_event_loop()  # never run: the coroutine can never complete
    try:

        async def ok():
            return "never"

        assert _run_memory(lambda: ok(), loop=loop, timeout=0.1) == MEMORY_UNAVAILABLE
    finally:
        # Drain the cancelled task quietly (a never-awaited task warns at GC).
        loop.run_until_complete(asyncio.sleep(0))
        loop.close()


def test_run_memory_provider_error():
    from ziro_cli.commands.builtins import MEMORY_UNAVAILABLE, _run_memory

    async def boom():
        raise RuntimeError("provider down")

    assert _run_memory(lambda: boom()) == MEMORY_UNAVAILABLE


async def test_repl_memory_queues_pending_coro():
    from types import SimpleNamespace

    from langgraph.store.memory import InMemoryStore

    from ziro.memory.ziro_provider import ZiroMemoryProvider
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro_cli.commands.builtins import _memory

    provider = FakeMemory()
    session = SimpleNamespace(
        profile=SpecProfile(AgentSpec(name="m", memory=provider)),
        store=InMemoryStore(),
        config={"configurable": {"user_id": "u", "agent_id": "a"}},
        pending_coro=None,
    )
    console = SimpleNamespace(printed=[], print=lambda text: console.printed.append(text))

    _memory(session, "", console)  # type: ignore[arg-type]
    assert session.pending_coro is not None
    await session.pending_coro
    assert any("[agent]" in line for line in console.printed)


async def test_tui_memory_runs_in_thread_worker(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import TranscriptLog

    class Profile:
        agent_id = "a"

        def load_memory_config(self):
            return MemoryConfig()

    runner = _FakeRunner()
    runner.store = InMemoryStore()
    runner.config = {"configurable": {"user_id": "u", "agent_id": "a", "workspace": str(tmp_path)}}
    runner.profile = Profile()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/memory")
        assert handled is True
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
    assert "No memory yet." in text


def test_memory_is_interactive_only_in_chat_once():
    """Without interactive_only=True, chat_once's recognized-command branch
    (ziro_cli/cli/chat_once.py) never matches "/memory" and falls through to
    ``message = rest.strip()`` — i.e. a real LLM turn with the literal text
    "/memory" as the prompt, instead of the clean interactive-only rejection
    every other UI-only command (/mcp, /skills, /img, ...) gets."""
    import asyncio

    from ziro_cli.cli import chat_once

    result = asyncio.run(chat_once.run("u1", "/memory", "EXISTING_T"))
    assert result == {
        "error": "/memory is interactive-only (not supported in single-shot)",
        "thread_id": "EXISTING_T",
    }


def _repl_session(profile):
    from types import SimpleNamespace

    from langgraph.store.memory import InMemoryStore

    return SimpleNamespace(
        profile=profile,
        store=InMemoryStore(),
        config={"configurable": {"user_id": "u", "agent_id": "a"}},
        pending_coro=None,
    )


class _CfgProfile:
    agent_id = "a"

    def __init__(self, cfg: MemoryConfig):
        self.cfg = cfg
        self.load_threads: list[int] = []

    def load_memory_config(self):
        self.load_threads.append(threading.get_ident())
        return self.cfg


async def test_repl_memory_config_load_is_off_the_loop():
    from types import SimpleNamespace

    from ziro_cli.commands.builtins import _memory

    profile = _CfgProfile(MemoryConfig())
    session = _repl_session(profile)
    console = SimpleNamespace(printed=[], print=lambda text: console.printed.append(text))
    _memory(session, "", console)  # type: ignore[arg-type]
    assert session.pending_coro is not None
    await session.pending_coro
    assert profile.load_threads and threading.get_ident() not in profile.load_threads


async def test_memory_command_says_so_when_memory_is_disabled():
    from types import SimpleNamespace

    from ziro_cli.commands.builtins import MEMORY_DISABLED, _memory

    session = _repl_session(_CfgProfile(MemoryConfig(enabled=False)))
    console = SimpleNamespace(printed=[], print=lambda text: console.printed.append(text))
    _memory(session, "forget agent:k", console)  # type: ignore[arg-type]
    await session.pending_coro
    assert console.printed == [MEMORY_DISABLED]


def test_memory_is_deliberately_not_safe_while_busy():
    """/memory forget mutates the store at once, so a mid-turn /memory is queued
    until the turn ends (the busy-guard rule for commands that mutate)."""
    from ziro_cli.commands.builtins import SAFE_WHILE_BUSY_COMMANDS

    assert "memory" not in SAFE_WHILE_BUSY_COMMANDS
