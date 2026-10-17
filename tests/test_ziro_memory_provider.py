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


async def test_dotted_workspace_memory_roundtrips_in_sqlite(tmp_path):
    from langgraph.store.sqlite import SqliteStore

    workspace = tmp_path / "my.repo"
    workspace.mkdir()
    scope = Scope("agent", "coder", "u1", str(workspace))
    seen: list[str] = []
    with SqliteStore.from_conn_string(str(tmp_path / "memory.db")) as store:
        store.setup()
        provider = ZiroMemoryProvider(
            store,
            MemoryConfig(),
            reflector=lambda records: (seen.extend(record.id for record in records), records)[1],
        )

        saved = await provider.save(
            scope,
            MemoryDraft("title", "description", "dotted workspace fact"),
            origin="agent",
        )

        assert isinstance(saved, Accepted)
        assert [entry.id for entry in (await provider.index([scope], 2000)).entries] == [saved.id]
        assert [hit.entry.id for hit in await provider.search([scope], "dotted workspace", 3)] == [saved.id]
        assert provider.active_count(scope) == 1
        await provider.maintain([scope])
        assert seen == [saved.id.split(":", 1)[1]]
        assert [entry.id for entry in (await provider.index([scope], 2000)).entries] == [saved.id]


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


def test_semantic_search_accepts_unembedded_items():
    store = InMemoryStore(index={"dims": 2, "embed": lambda texts: [[1.0, 0.0] for _ in texts]})
    namespace = ("memory", "u1", "coder")
    store.put(namespace, "one", {"content": "first fact"}, index=False)
    store.put(namespace, "two", {"content": "second fact"}, index=False)
    provider = ZiroMemoryProvider(store, MemoryConfig())

    hits = provider.search_sync([Scope("agent", "coder", "u1")], "fact", 3)

    assert {hit.entry.id for hit in hits} == {"agent:one", "agent:two"}
    assert all(hit.score == 0 for hit in hits)


async def test_project_scope_roundtrip_and_inherited_forget_refused(tmp_path):
    from ziro.memory.project_memory import write_fact

    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    write_fact("parent-fact", "from main", "body", workspace=main)
    scope = Scope("project", workspace_key(worktree), "u1", str(worktree))
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    entry = (await provider.index([scope], 1000)).entries[0]
    assert entry.id == "project:parent-fact"
    assert await provider.forget(scope, entry.id) is False
    assert provider.layer_of(scope, entry.id) == "inherited"
    own = await provider.save(scope, MemoryDraft("own", "local", "body", name="own-fact"), origin="agent")
    assert own.id == "project:own-fact"
    assert await provider.forget(scope, own.id)


async def test_maintain_only_touches_layer1(tmp_path):
    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    store = InMemoryStore()
    own_ns = ("memory", "u1", "_ws", workspace_key(worktree), "coder")
    main_ns = ("memory", "u1", "_ws", workspace_key(main), "coder")
    legacy_ns = ("memory", "u1", "coder")
    store.put(own_ns, "own1", {"content": "own"})
    store.put(main_ns, "main1", {"content": "main"})
    store.put(legacy_ns, "legacy1", {"content": "legacy"})
    seen = []
    provider = ZiroMemoryProvider(
        store,
        MemoryConfig(),
        reflector=lambda records: (seen.extend(record.id for record in records), records)[1],
    )
    await provider.maintain([Scope("agent", "coder", "u1", str(worktree))])
    assert seen == ["own1"]
    assert store.get(main_ns, "main1").value["content"] == "main"
    assert store.get(legacy_ns, "legacy1").value["content"] == "legacy"


async def test_provider_save_runs_the_secret_check_itself(tmp_path):
    """Every write path validates, not only the save tool."""
    from ziro.memory.provider import Rejected

    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    scope = Scope("agent", "coder", "u1", None)
    result = await provider.save(scope, MemoryDraft("t", "d", "AKIAIOSFODNN7EXAMPLE"), origin="extractor")
    assert result == Rejected("looks like a secret")
    assert provider.active_count(scope) == 0


async def test_provider_save_rejects_frontmatter_injection_in_project_name(tmp_path):
    from ziro.core.paths import memory_layers
    from ziro.memory.provider import Rejected

    ws = tmp_path / "proj"
    ws.mkdir()
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    scope = Scope("project", workspace_key(ws), "u1", str(ws))
    draft = MemoryDraft("t", "d", "body", name="x\ntype: reference")
    assert isinstance(await provider.save(scope, draft, origin="agent"), Rejected)
    assert not list(memory_layers(ws)[0].glob("*.md"))


async def test_provider_save_derived_project_name_cannot_inject(tmp_path):
    from ziro.memory.project_memory import read_facts

    ws = tmp_path / "proj"
    ws.mkdir()
    provider = ZiroMemoryProvider(InMemoryStore(), MemoryConfig())
    scope = Scope("project", workspace_key(ws), "u1", str(ws))
    saved = await provider.save(scope, MemoryDraft("t", "d", "real\rname: forged\nmore"), origin="agent")
    assert saved == Accepted("project:real-name-forged")
    assert [f.name for f in read_facts(ws)] == ["real-name-forged"]


async def test_maintain_reverts_a_reflector_rewrite_that_looks_like_a_secret(tmp_path):
    store = InMemoryStore()
    ns = ("memory", "u1", "coder")
    store.put(ns, "r1", {"content": "prefers uv"})
    store.put(ns, "r2", {"content": "uses ruff"})

    def reflector(records):
        records[0].content = "token AKIAIOSFODNN7EXAMPLE"
        records[1].content = "uses ruff and mypy"
        return records

    provider = ZiroMemoryProvider(store, MemoryConfig(), reflector=reflector)
    await provider.maintain([Scope("agent", "coder", "u1", None)])
    assert store.get(ns, "r1").value["content"] == "prefers uv"
    assert store.get(ns, "r2").value["content"] == "uses ruff and mypy"
