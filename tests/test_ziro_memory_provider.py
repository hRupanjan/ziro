import threading

from langgraph.store.memory import InMemoryStore

from ziro.core.paths import workspace_key
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import Accepted, MemoryDraft, Merged, Scope
from ziro.memory.store import MemoryStore
from ziro.memory.ziro_provider import ZiroMemoryProvider


async def test_save_in_workspace_a_invisible_in_b(tmp_path):
    store = InMemoryStore()
    provider = ZiroMemoryProvider(store, MemoryConfig())
    workspace_a, workspace_b = tmp_path / "a", tmp_path / "b"
    workspace_a.mkdir(); workspace_b.mkdir()
    scope_a = Scope("agent", "coder", "u1", str(workspace_a))
    scope_b = Scope("agent", "coder", "u1", str(workspace_b))
    await provider.save(scope_a, MemoryDraft("t", "d", "fact"), origin="agent")
    assert (await provider.index([scope_b], 2000)).entries == []
    child_a = Scope("agent", "scout", "u1", str(workspace_a))
    child_b = Scope("agent", "scout", "u1", str(workspace_b))
    await provider.save(child_a, MemoryDraft("t", "d", "child fact"), origin="agent")
    assert (await provider.index([child_b], 2000)).entries == []


async def test_legacy_records_read_everywhere_mapped_never_written(tmp_path):
    store = InMemoryStore()
    workspace = tmp_path / "repo"
    workspace.mkdir()
    scope = Scope("agent", "coder", "u1", str(workspace))
    store.put(("memory", "u1", "coder"), "old", {"content": "x" * 300})
    provider = ZiroMemoryProvider(store, MemoryConfig())
    entry = (await provider.index([scope], 2000)).entries[0]
    assert (entry.id, entry.title, entry.description) == ("agent:old", "x" * 80, "x" * 200)
    await provider.save(scope, MemoryDraft("t", "d", "new fact"), origin="agent")
    assert [item.key for item in store.search(("memory", "u1", "coder"))] == ["old"]


async def test_legacy_layer_has_no_prefix_leak(tmp_path):
    store = InMemoryStore()
    workspace_a, workspace_b = tmp_path / "a", tmp_path / "b"
    workspace_a.mkdir(); workspace_b.mkdir()
    scope_a = Scope("agent", "coder", "u1", str(workspace_a))
    store.put(("memory", "u1", "_ws", workspace_key(workspace_a), "coder"), "a1", {"content": "a"})
    store.put(("memory", "u1", "_ws", workspace_key(workspace_b), "coder"), "b1", {"content": "b"})
    store.put(("memory", "u1", "coder"), "old", {"content": "legacy"})
    legacy = MemoryStore(store, MemoryConfig(), "u1", "coder")
    assert [record.id for record in legacy.all_records()] == ["old"]
    assert {entry.id for entry in (await ZiroMemoryProvider(store, MemoryConfig()).index([scope_a], 2000)).entries} == {
        "agent:a1",
        "agent:old",
    }


async def test_forget_legacy_deletes_at_item_namespace(tmp_path):
    store = InMemoryStore()
    workspace = tmp_path / "repo"
    workspace.mkdir()
    scope = Scope("agent", "coder", "u1", str(workspace))
    store.put(("memory", "u1", "coder"), "old", {"content": "legacy"})
    provider = ZiroMemoryProvider(store, MemoryConfig())
    assert await provider.forget(scope, "agent:old")
    assert store.get(("memory", "u1", "coder"), "old") is None


async def test_worktree_reads_main_but_cannot_forget(tmp_path):
    store = InMemoryStore()
    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    main_ns = ("memory", "u1", "_ws", workspace_key(main), "coder")
    store.put(main_ns, "shared", {"content": "shared"})
    provider = ZiroMemoryProvider(store, MemoryConfig())
    scope = Scope("agent", "coder", "u1", str(worktree))
    assert [entry.id for entry in (await provider.index([scope], 100)).entries] == ["agent:shared"]
    assert provider.layer_of(scope, "agent:shared") == "inherited"
    assert await provider.forget(scope, "agent:shared") is False


async def test_unkeyed_scope_reads_and_writes_legacy_namespace():
    store = InMemoryStore()
    provider = ZiroMemoryProvider(store, MemoryConfig())
    scope = Scope("agent", "coder", "u1")
    result = await provider.save(scope, MemoryDraft("t", "d", "fact"), origin="agent")
    assert isinstance(result, Accepted)
    assert store.get(("memory", "u1", "coder"), result.id.split(":", 1)[1]) is not None


async def test_flavour_isolation_and_user_scope_across_flavours():
    store = InMemoryStore()
    provider = ZiroMemoryProvider(store, MemoryConfig())
    engineering, research = Scope("agent", "engineering", "u1"), Scope("agent", "research", "u1")
    user = Scope("user", "u1", "u1")
    await provider.save(engineering, MemoryDraft("e", "e", "engineering fact"), origin="agent")
    await provider.save(user, MemoryDraft("u", "user fact", "user fact"), origin="agent")
    assert {e.description for e in (await provider.index([research, user], 2000)).entries} == {"user fact"}


async def test_dedup_only_layer1(tmp_path):
    store = InMemoryStore()
    workspace = tmp_path / "repo"
    workspace.mkdir()
    scope = Scope("agent", "coder", "u1", str(workspace))
    provider = ZiroMemoryProvider(store, MemoryConfig())
    first = await provider.save(scope, MemoryDraft("t", "d", "prefers uv"), origin="agent")
    second = await provider.save(scope, MemoryDraft("t", "d", "prefers uv"), origin="agent")
    assert isinstance(first, Accepted) and second == Merged(first.id)
    store.put(("memory", "u1", "coder"), "legacy", {"content": "uses ruff"})
    assert isinstance(await provider.save(scope, MemoryDraft("t", "d", "uses ruff"), origin="agent"), Accepted)


async def test_round_robin_index_within_budget():
    store = InMemoryStore()
    user, agent = Scope("user", "u1", "u1"), Scope("agent", "coder", "u1")
    for i in range(5):
        store.put(("memory", "u1", "_user"), f"u{i}", {"content": f"u{i}", "title": "user", "description": "user"})
        store.put(("memory", "u1", "coder"), f"a{i}", {"content": f"a{i}", "title": "agent", "description": "agent"})
    entries = (await ZiroMemoryProvider(store, MemoryConfig()).index([user, agent], 30)).entries
    assert [entry.scope.kind for entry in entries[:4]] == ["user", "agent", "user", "agent"]
    assert sum(len(f"- {entry.id}: {entry.description or entry.title}") // 4 + 1 for entry in entries) <= 30


async def test_ids_qualified_and_same_key_distinct():
    store = InMemoryStore()
    user, agent = Scope("user", "u1", "u1"), Scope("agent", "coder", "u1")
    store.put(("memory", "u1", "_user"), "k", {"content": "user fact"})
    store.put(("memory", "u1", "coder"), "k", {"content": "agent fact"})
    provider = ZiroMemoryProvider(store, MemoryConfig())
    assert {e.id for e in (await provider.index([user, agent], 1000)).entries} == {"user:k", "agent:k"}
    assert await provider.get(agent, "user:k") is None


async def test_async_methods_run_off_loop(monkeypatch):
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    loop_thread = threading.get_ident()
    seen = []
    original = provider.index_sync
    monkeypatch.setattr(provider, "index_sync", lambda *args: (seen.append(threading.get_ident()), original(*args))[1])
    await provider.index([Scope("agent", "coder", "u1")], 100)
    assert seen and seen[0] != loop_thread
