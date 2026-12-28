"""Memory tools over a MemoryProvider (C3): search, read, save, forget.

The tools resolve scopes from the run config (never from the model's say-so),
validate every draft before the provider sees it, and report the provider's
verdict exactly. Provider failures surface as ``RuntimeError("memory provider
failed")``, which the tool node turns into an error ToolMessage.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

from ziro.memory.models import MemoryConfig
from ziro.memory.provider import (
    Accepted,
    MemoryEntry,
    MemoryHit,
    MemoryItem,
    Scope,
)
from ziro.memory.tools import make_memory_tools


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def _cfg(**extra) -> RunnableConfig:
    return RunnableConfig(configurable={"user_id": "u1", "agent_id": "a1", **extra})


class RecordingProvider:
    """In-memory provider double recording every call and returning canned data."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.save_result = Accepted("agent:new")
        self.get_item: MemoryItem | None = None
        self.search_hits: list[MemoryHit] = []
        self.forget_result: bool = True

    async def index(self, scopes, budget_tokens):
        raise AssertionError("index is not used by the tools")

    async def search(self, scopes, query, k):
        self.calls.append(("search", scopes, query, k))
        return self.search_hits

    async def get(self, scope, id):
        self.calls.append(("get", scope, id))
        return self.get_item

    async def save(self, scope, draft, *, origin):
        self.calls.append(("save", scope, draft, origin))
        return self.save_result

    async def forget(self, scope, id):
        self.calls.append(("forget", scope, id))
        return self.forget_result


def _tools(provider, cfg: MemoryConfig | None = None) -> dict:
    return {t.name: t for t in make_memory_tools(provider, cfg)}


async def test_default_save_goes_to_agent_scope():
    provider = RecordingProvider()
    out = await _tools(provider)["save_memory"].ainvoke({"content": "prefers uv"}, _cfg())
    calls = [c for c in provider.calls if c[0] == "save"]
    assert len(calls) == 1
    _kind, scope, _draft, origin = calls[0]
    assert scope.kind == "agent"
    assert origin == "agent"
    assert out.startswith("saved: ")


async def test_qualified_ids_route_to_their_scope():
    provider = RecordingProvider()
    tools = _tools(provider)
    await tools["read_memory"].ainvoke({"id": "user:k"}, _cfg())
    await tools["read_memory"].ainvoke({"id": "agent:k"}, _cfg())
    reads = [c for c in provider.calls if c[0] == "get"]
    assert [(c[1].kind, c[2]) for c in reads] == [("user", "user:k"), ("agent", "agent:k")]


async def test_same_key_two_scopes_distinct(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.ziro_provider import ZiroMemoryProvider

    ws = tmp_path / "proj"
    ws.mkdir()
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    tools = _tools(provider)
    config = _cfg(workspace=str(ws))
    out_agent = await tools["save_memory"].ainvoke({"content": "prefers uv", "scope": "agent"}, config)
    out_user = await tools["save_memory"].ainvoke({"content": "prefers uv", "scope": "user"}, config)
    assert out_agent.startswith("saved: ") and out_user.startswith("saved: ")
    id_agent = out_agent.split("saved: ", 1)[1]
    id_user = out_user.split("saved: ", 1)[1]
    assert id_agent != id_user
    body_agent = await tools["read_memory"].ainvoke({"id": id_agent}, config)
    body_user = await tools["read_memory"].ainvoke({"id": id_user}, config)
    assert body_agent.endswith("prefers uv") and body_user.endswith("prefers uv")


async def test_foreign_scope_not_found():
    provider = RecordingProvider()
    tools = _tools(provider)
    config = _cfg(subagent_depth=1)  # no workspace: no project scope resolves
    assert await tools["read_memory"].ainvoke({"id": "project:x"}, config) == "not found: project:x"
    assert await tools["read_memory"].ainvoke({"id": "abc"}, config) == "not found: abc"
    assert provider.calls == []


async def test_child_reads_project_on_demand(tmp_path):
    provider = RecordingProvider()
    ws = tmp_path / "proj"
    ws.mkdir()
    tools = _tools(provider)
    config = _cfg(subagent_depth=1, workspace=str(ws))
    await tools["read_memory"].ainvoke({"id": "project:x"}, config)
    reads = [c for c in provider.calls if c[0] == "get"]
    assert reads and reads[0][1].kind == "project"
    provider.calls.clear()
    out = await tools["save_memory"].ainvoke({"content": "x", "scope": "project"}, config)
    assert out == "rejected: scope 'project' is not writable here"
    assert provider.calls == []


async def test_save_rejects_long_and_control():
    provider = RecordingProvider()
    tools = _tools(provider)
    out = await tools["save_memory"].ainvoke({"content": "x", "title": "x" * 81}, _cfg())
    assert out == "rejected: title longer than 80 characters"
    out = await tools["save_memory"].ainvoke({"content": "a\x07"}, _cfg())
    assert out == "rejected: control characters are not allowed"
    assert provider.calls == []


async def test_save_rejects_secret():
    provider = RecordingProvider()
    out = await _tools(provider)["save_memory"].ainvoke(
        {"content": "OPENAI_API_KEY=" + "q" * 20}, _cfg()
    )
    assert out == "rejected: looks like a secret"
    assert provider.calls == []


async def test_subagent_save_to_user_rejected_unless_write_scopes():
    provider = RecordingProvider()
    tools = _tools(provider)
    out = await tools["save_memory"].ainvoke({"content": "x", "scope": "user"}, _cfg(subagent_depth=1))
    assert out == "rejected: scope 'user' is not writable here"
    out = await tools["save_memory"].ainvoke(
        {"content": "x", "scope": "user"},
        _cfg(subagent_depth=1, memory_write_kinds=["agent", "user"]),
    )
    assert out.startswith("saved: ")


async def test_forget_inherited_and_legacy(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from ziro.core.paths import memory_layers
    from ziro.memory.models import MemoryRecord
    from ziro.memory.project_memory import write_fact
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    ws = tmp_path / "repo-wt"
    ws.mkdir()
    (ws / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    write_fact("only-parent", "d", "body", workspace=main)

    store = InMemoryStore()
    store.put(
        ("memory", "u1", "a1"),
        "legacy-key",
        MemoryRecord(id="legacy-key", content="old fact").to_value(),
    )
    provider = ZiroMemoryProvider(store, MemoryConfig())
    tools = _tools(provider)
    config = _cfg(workspace=str(ws))

    out = await tools["forget_memory"].ainvoke({"id": "project:only-parent"}, config)
    assert out == f"rejected: inherited, forget in {memory_layers(ws)[1]}"
    assert (memory_layers(main)[0] / "only-parent.md").exists()

    out = await tools["forget_memory"].ainvoke({"id": "agent:legacy-key"}, config)
    assert out == "forgot agent:legacy-key (legacy record: removed for every workspace)"


async def test_load_project_memory_alias(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.project_memory import write_fact
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    ws = tmp_path / "proj"
    ws.mkdir()
    write_fact("uses-uv", "deps via uv", "uv sync installs", workspace=ws)
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    tools = _tools(provider)
    config = _cfg(workspace=str(ws))
    aliased = await tools["load_project_memory"].ainvoke({"name": "uses-uv"}, config)
    direct = await tools["read_memory"].ainvoke({"id": "project:uses-uv"}, config)
    assert aliased == direct


async def test_tool_provider_timeout_is_error(monkeypatch):
    from ziro.memory import tools as memory_tools

    class SlowProvider(RecordingProvider):
        async def search(self, scopes, query, k):
            await asyncio.sleep(1.0)
            return []

    monkeypatch.setattr(memory_tools, "PROVIDER_TIMEOUT_S", 0.05)
    with pytest.raises(RuntimeError, match="memory provider failed"):
        await _tools(SlowProvider())["search_memory"].ainvoke({"query": "uv"}, _cfg())


async def test_tool_wrong_type_is_error():
    class WrongProvider(RecordingProvider):
        async def save(self, scope, draft, *, origin):
            return None

    with pytest.raises(RuntimeError, match="memory provider failed"):
        await _tools(WrongProvider())["save_memory"].ainvoke({"content": "x"}, _cfg())


def test_sync_host_provider_works():
    class SyncProvider:
        def search(self, scopes, query, k):
            entry = MemoryEntry("agent:k", Scope("agent", "a1"), "title", "desc")
            return [MemoryHit(entry, "snippet", 0.5)]

    provider = SyncProvider()
    out = asyncio.run(_tools(provider)["search_memory"].ainvoke({"query": "uv"}, _cfg()))
    assert out == "- agent:k | title | snippet"


def test_tools_not_registered_when_memory_disabled():
    from ziro.core import config as core_config
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    class Profile:
        agent_id = "a1"

        def load_memory_config(self):
            return MemoryConfig(enabled=False)

        def __getattr__(self, name):
            loader = getattr(core_config, name, None)
            if callable(loader):
                return loader
            raise AttributeError(name)

    registry = build_local_registry(InMemoryStore(), profile=Profile())
    assert "memory" not in registry.namespaces()
    assert registry.get(["memory:save_memory", "memory:read_memory"]) == []


async def _seed_forget(forget_result: bool = True):
    provider = RecordingProvider()
    provider.forget_result = forget_result
    provider.get_item = None
    return provider


async def test_child_with_agent_ceiling_cannot_forget_user_or_project():
    """Deleting is a write: the subagent write ceiling covers forget_memory."""
    provider = await _seed_forget()
    tools = _tools(provider)
    config = _cfg(subagent_depth=1, memory_write_kinds=["agent"], workspace="/tmp/ws")
    for qid in ("user:u1-note", "project:some-fact"):
        out = await tools["forget_memory"].ainvoke({"id": qid}, config)
        assert out.startswith("rejected:"), out
    assert not [c for c in provider.calls if c[0] == "forget"]
    out = await tools["forget_memory"].ainvoke({"id": "agent:mine"}, config)
    assert out == "forgot agent:mine"
    assert [c[1].kind for c in provider.calls if c[0] == "forget"] == ["agent"]


async def test_top_level_agent_only_write_scopes_cannot_forget_but_can_read():
    provider = await _seed_forget()
    tools = _tools(provider, MemoryConfig(write_scopes=["agent"]))
    config = _cfg(workspace="/tmp/ws")
    for qid in ("user:u1-note", "project:some-fact"):
        out = await tools["forget_memory"].ainvoke({"id": qid}, config)
        assert out.startswith("rejected:"), out
    assert not [c for c in provider.calls if c[0] == "forget"]
    await tools["read_memory"].ainvoke({"id": "user:u1-note"}, config)
    assert [c[1].kind for c in provider.calls if c[0] == "get"] == ["user"]


async def test_empty_write_scopes_writes_and_forgets_nothing():
    provider = await _seed_forget()
    tools = _tools(provider, MemoryConfig(write_scopes=[]))
    config = _cfg(workspace="/tmp/ws")
    out = await tools["save_memory"].ainvoke({"content": "x", "scope": "agent"}, config)
    assert out.startswith("rejected:"), out
    out = await tools["forget_memory"].ainvoke({"id": "agent:mine"}, config)
    assert out.startswith("rejected:"), out
    assert not [c for c in provider.calls if c[0] in ("save", "forget")]


async def test_forget_resolves_inherited_dir_off_the_loop(tmp_path, monkeypatch):
    import threading

    from langgraph.store.memory import InMemoryStore

    from ziro.core import paths
    from ziro.memory.project_memory import write_fact
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    ws = tmp_path / "repo-wt"
    ws.mkdir()
    (ws / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    write_fact("only-parent", "d", "body", workspace=main)

    real = paths.memory_layers
    threads: list[int] = []

    def spy(workspace=None):
        threads.append(threading.get_ident())
        return real(workspace)

    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    tools = _tools(provider)
    monkeypatch.setattr(paths, "memory_layers", spy)
    out = await tools["forget_memory"].ainvoke({"id": "project:only-parent"}, _cfg(workspace=str(ws)))
    assert out.startswith("rejected: inherited, forget in ")
    assert threading.get_ident() not in threads


async def test_first_call_waits_for_the_model_download(monkeypatch):
    """A new install downloads the embedding model inside the first memory call."""
    import time

    from langgraph.store.memory import InMemoryStore

    from ziro.core import embeddings
    from ziro.memory import tools as memory_tools
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    model = embeddings.EmbeddingsProvider()
    monkeypatch.setattr(embeddings, "_PROVIDER", model)
    monkeypatch.setattr(memory_tools, "PROVIDER_TIMEOUT_S", 0.05)
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())

    def slow_search(scopes, query, k):
        time.sleep(0.3)
        return []

    monkeypatch.setattr(provider, "search_sync", slow_search)
    search = _tools(provider)["search_memory"]
    await search.ainvoke({"query": "uv"}, _cfg())  # longer than the usual limit, but the model is cold

    monkeypatch.setattr(memory_tools, "MODEL_LOAD_TIMEOUT_S", 0.05)
    with pytest.raises(RuntimeError, match="still downloading"):
        await search.ainvoke({"query": "uv"}, _cfg())

    model._state = embeddings.EmbState.READY  # loaded: back to the short limit
    with pytest.raises(RuntimeError, match="memory provider failed"):
        await search.ainvoke({"query": "uv"}, _cfg())
