"""Tests for self-improving memory (app/memory: models, store, reflection, node).

All LLM calls are stubbed — no live network in unit tests.
"""

from __future__ import annotations

import uuid

import pytest

from ziro.memory.models import MemoryConfig, MemoryRecord
from ziro.memory.store import MemoryStore, load_memories, save_memory


# --------------------------------------------------------------------------- #
# Fake store: mimics the LangGraph BaseStore surface MemoryStore relies on
# (put / search / delete) over an in-memory dict, with an optional semantic
# search whose ``.score`` is controllable per query.
# --------------------------------------------------------------------------- #
class FakeItem:
    def __init__(self, key, value, score=None, namespace=None):
        self.key = key
        self.value = value
        self.score = score
        self.namespace = namespace


class FakeStore:
    """In-memory stand-in. ``semantic`` toggles whether query=... is honored.

    When ``semantic`` is True, ``index_config`` is non-None so MemoryStore takes
    the vector-search branch; ``score_fn(content, item)`` supplies the cosine.
    """

    def __init__(self, semantic=False, score_fn=None):
        self._data: dict = {}
        self.index_config = {"dims": 384} if semantic else None
        self._score_fn = score_fn or (lambda content, item: 0.0)

    def put(self, namespace, key, value):
        self._data.setdefault(namespace, {})[key] = dict(value)

    def delete(self, namespace, key):
        self._data.get(namespace, {}).pop(key, None)

    def search(self, namespace, query=None, limit=None, offset=0):
        items = [
            FakeItem(k, v, namespace=namespace) for k, v in self._data.get(namespace, {}).items()
        ]
        if query is not None:
            for it in items:
                it.score = self._score_fn(query, it)
            items.sort(key=lambda i: i.score, reverse=True)
        if limit is not None:
            items = items[offset : offset + limit]
        elif offset:
            items = items[offset:]
        return items


# --------------------------------------------------------------------------- #
# MemoryRecord round-trip
# --------------------------------------------------------------------------- #
def test_record_to_value_from_item_roundtrip():
    rec = MemoryRecord(id="abc", content="User likes Python", salience=0.7, hits=3)
    value = rec.to_value()
    # JSON-serializable flat dict
    import json

    json.dumps(value)
    assert "content" in value and value["content"] == "User likes Python"

    item = FakeItem("abc", value)
    back = MemoryRecord.from_item(item)
    assert back.id == "abc"
    assert back.content == "User likes Python"
    assert back.salience == 0.7
    assert back.hits == 3
    assert back.superseded_by is None
    assert back.source == "agent"


def test_record_from_item_legacy_plain_string_shape():
    """Legacy memories were ``{"content": str}`` only — must still load."""
    item = FakeItem(str(uuid.uuid4()), {"content": "Legacy fact"})
    rec = MemoryRecord.from_item(item)
    assert rec.content == "Legacy fact"
    assert rec.salience == 0.5
    assert rec.hits == 1
    assert rec.superseded_by is None


def test_all_records_pages_past_ten():
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    mem = MemoryStore(store, MemoryConfig(), "u1", "a")
    for i in range(25):
        store.put(("memory", "u1", "a"), f"k{i}", {"content": f"fact {i}"})
    assert len(mem.all_records()) == 25


def test_all_records_ignores_sub_namespaces():
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    store.put(("memory", "u1", "a"), "own", {"content": "own"})
    store.put(("memory", "u1", "a", "deeper"), "sub", {"content": "sub"})
    assert [r.id for r in MemoryStore(store, MemoryConfig(), "u1", "a").all_records()] == ["own"]


def test_namespace_override_and_upsert_record_reports_merge():
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    namespace = ("memory", "u1", "_ws", "repo-1234abcd", "a")
    mem = MemoryStore(store, MemoryConfig(), "u1", "a", namespace=namespace)
    record_id, merged = mem.upsert_record(MemoryRecord(id="x", content="likes uv", title="uv", source="agent"))
    assert merged is False and store.get(namespace, record_id).value["title"] == "uv"
    record_id2, merged2 = mem.upsert_record(MemoryRecord(id="y", content="likes uv", source="agent"))
    assert (record_id2, merged2) == (record_id, True)


# --------------------------------------------------------------------------- #
# MemoryConfig validators
# --------------------------------------------------------------------------- #
def test_config_defaults_and_validators():
    cfg = MemoryConfig()
    assert cfg.enabled is True
    assert cfg.top_n >= 1

    with pytest.raises(ValueError):
        MemoryConfig(dedup_threshold=1.5)
    with pytest.raises(ValueError):
        MemoryConfig(salience_weight=-0.1)
    with pytest.raises(ValueError):
        MemoryConfig(top_n=0)
    with pytest.raises(ValueError):
        MemoryConfig(reflect_every_k=0)


# --------------------------------------------------------------------------- #
# Dedup-on-write (semantic)
# --------------------------------------------------------------------------- #
def test_upsert_appends_new_record():
    store = FakeStore(semantic=True, score_fn=lambda q, it: 0.0)
    cfg = MemoryConfig()
    mem = MemoryStore(store, cfg, "u1", "default")
    rid = mem.upsert("User is vegetarian")
    assert rid
    records = mem.all_records()
    assert len(records) == 1
    assert records[0].content == "User is vegetarian"
    assert records[0].hits == 1


def test_upsert_near_duplicate_merges_bumps_hits():
    # score_fn returns >= dedup_threshold for any existing record → merge.
    store = FakeStore(semantic=True, score_fn=lambda q, it: 0.95)
    cfg = MemoryConfig(dedup_threshold=0.88)
    mem = MemoryStore(store, cfg, "u1", "default")
    rid1 = mem.upsert("User is vegetarian")
    rid2 = mem.upsert("The user is a vegetarian")
    rid3 = mem.upsert("User does not eat meat")
    # All merged into the first record: one active record, hits == 3.
    assert rid1 == rid2 == rid3
    records = mem.all_records()
    assert len(records) == 1
    assert records[0].hits == 3
    assert records[0].salience > 0.5  # reinforced


def test_upsert_dissimilar_appends_second_record():
    # Low score → no merge → append.
    store = FakeStore(semantic=True, score_fn=lambda q, it: 0.10)
    cfg = MemoryConfig(dedup_threshold=0.88)
    mem = MemoryStore(store, cfg, "u1", "default")
    mem.upsert("User is vegetarian")
    mem.upsert("User lives in Berlin")
    assert len(mem.all_records()) == 2


def test_upsert_does_not_merge_into_tombstoned_record():
    """A superseded record must never absorb a new near-duplicate."""
    store = FakeStore(semantic=True, score_fn=lambda q, it: 0.95)
    cfg = MemoryConfig(dedup_threshold=0.88)
    mem = MemoryStore(store, cfg, "u1", "default")
    rid = mem.upsert("User lives in Berlin")
    # Tombstone it directly.
    ns = ("memory", "u1", "default")
    val = store._data[ns][rid]
    val["superseded_by"] = "newer-id"
    # New near-dup should append (tombstone is skipped), not merge.
    mem.upsert("User resides in Berlin")
    active = [r for r in mem.all_records() if r.superseded_by is None]
    assert len(active) == 1


# --------------------------------------------------------------------------- #
# Dedup fallback (no index → substring containment)
# --------------------------------------------------------------------------- #
def test_upsert_fallback_substring_merge():
    store = FakeStore(semantic=False)
    cfg = MemoryConfig()
    mem = MemoryStore(store, cfg, "u1", "default")
    rid1 = mem.upsert("User is vegetarian")
    # Substring containment → merge.
    rid2 = mem.upsert("vegetarian")
    assert rid1 == rid2
    assert len(mem.all_records()) == 1


def test_upsert_fallback_unrelated_appends():
    store = FakeStore(semantic=False)
    cfg = MemoryConfig()
    mem = MemoryStore(store, cfg, "u1", "default")
    mem.upsert("User is vegetarian")
    mem.upsert("User lives in Berlin")
    assert len(mem.all_records()) == 2


# --------------------------------------------------------------------------- #
# Ranked read: top-N by salience x recency, excludes tombstones
# --------------------------------------------------------------------------- #
def test_load_excludes_tombstones_and_caps_top_n():
    store = FakeStore(semantic=False)
    cfg = MemoryConfig(top_n=2)
    mem = MemoryStore(store, cfg, "u1", "default")
    ns = ("memory", "u1", "default")
    # Three active records of varying salience + one tombstone.
    store.put(ns, "a", MemoryRecord(id="a", content="A", salience=0.9).to_value())
    store.put(ns, "b", MemoryRecord(id="b", content="B", salience=0.5).to_value())
    store.put(ns, "c", MemoryRecord(id="c", content="C", salience=0.1).to_value())
    store.put(
        ns,
        "d",
        MemoryRecord(id="d", content="D", salience=1.0, superseded_by="a").to_value(),
    )
    loaded = mem.load()
    assert "D" not in loaded  # tombstone excluded
    assert len(loaded) == 2  # capped at top_n
    assert loaded[0] == "A"  # highest salience first


def test_load_memories_back_compat_shim_returns_strings():
    store = FakeStore(semantic=False)
    save_memory(store, "u1", "User likes tea", "default")
    out = load_memories(store, "u1", "default")
    assert out == ["User likes tea"]


def test_load_memories_legacy_records_still_load():
    """Plain-string legacy records (no salience/timestamps) must load."""
    store = FakeStore(semantic=False)
    ns = ("memory", "u1", "default")
    store.put(ns, str(uuid.uuid4()), {"content": "Legacy A"})
    store.put(ns, str(uuid.uuid4()), {"content": "Legacy B"})
    out = load_memories(store, "u1", "default")
    assert set(out) == {"Legacy A", "Legacy B"}


# --------------------------------------------------------------------------- #
# Reflection (stubbed LLM)
# --------------------------------------------------------------------------- #
class StubLLM:
    """Records invocations and returns a canned response. Has no bind_tools."""

    def __init__(self, response_text):
        self._response = response_text
        self.calls: list = []

    def invoke(self, prompt, *args, **kwargs):
        self.calls.append(prompt)

        class _Resp:
            content = self._response

        return _Resp()


def test_reflector_supersede_contradiction():
    from ziro.memory.reflection import make_reflector

    recs = [
        MemoryRecord(id="berlin", content="User lives in Berlin"),
        MemoryRecord(id="lisbon", content="User moved to Lisbon"),
    ]
    response = (
        '[{"id":"berlin","content":"User lives in Berlin","salience":0.4,'
        '"superseded_by":"lisbon"},'
        '{"id":"lisbon","content":"User lives in Lisbon","salience":0.9,'
        '"superseded_by":null}]'
    )
    reflect = make_reflector(StubLLM(response), MemoryConfig())
    out = reflect(recs)
    by_id = {r.id: r for r in out}
    assert by_id["berlin"].superseded_by == "lisbon"
    assert by_id["lisbon"].superseded_by is None
    assert by_id["lisbon"].salience == 0.9


def test_reflector_malformed_json_returns_originals():
    from ziro.memory.reflection import make_reflector

    recs = [MemoryRecord(id="x", content="A fact")]
    reflect = make_reflector(StubLLM("not json at all {{{"), MemoryConfig())
    out = reflect(recs)
    assert len(out) == 1
    assert out[0].id == "x"
    assert out[0].content == "A fact"
    assert out[0].superseded_by is None


def test_reflector_handles_code_fence():
    from ziro.memory.reflection import make_reflector

    recs = [MemoryRecord(id="x", content="A fact")]
    fenced = '```json\n[{"id":"x","content":"A fact","salience":0.8,"superseded_by":null}]\n```'
    reflect = make_reflector(StubLLM(fenced), MemoryConfig())
    out = reflect(recs)
    assert out[0].salience == 0.8


def test_reflection_consolidates_merge_via_store():
    """End-to-end: reflector consolidation written back to store."""
    from ziro.memory.reflection import make_reflector

    store = FakeStore(semantic=False)
    cfg = MemoryConfig()
    mem = MemoryStore(store, cfg, "u1", "default")
    ns = ("memory", "u1", "default")
    store.put(ns, "a", MemoryRecord(id="a", content="User likes Python").to_value())
    store.put(ns, "b", MemoryRecord(id="b", content="User enjoys Python").to_value())
    # Reflector marks b superseded by a.
    response = (
        '[{"id":"a","content":"User likes Python","salience":0.9,"superseded_by":null},'
        '{"id":"b","content":"User enjoys Python","salience":0.3,"superseded_by":"a"}]'
    )
    reflect = make_reflector(StubLLM(response), cfg)
    consolidated = reflect(mem.all_records())
    mem.apply_reflection(consolidated)
    active = [r.content for r in mem.all_records() if r.superseded_by is None]
    assert active == ["User likes Python"]
    # b survives in the store as audit trail (not hard-deleted).
    assert "b" in store._data[ns]


def test_maintenance_retains_record_provenance():
    """C1 review note M1: a maintained record keeps its own provenance.

    Reflection rewrites content/salience/tombstones only; it must not stamp
    ``source`` with a value ``MemoryRecord.from_item`` then normalizes away, or
    an imported/extracted record comes back looking like a plain agent save.
    """
    from ziro.memory.reflection import make_reflector

    store = FakeStore(semantic=False)
    cfg = MemoryConfig()
    mem = MemoryStore(store, cfg, "u1", "default")
    ns = ("memory", "u1", "default")
    store.put(ns, "a", MemoryRecord(id="a", content="User likes Python", source="import").to_value())
    store.put(ns, "b", MemoryRecord(id="b", content="User enjoys Python", source="extractor").to_value())
    response = (
        '[{"id":"a","content":"User likes Python","salience":0.9,"superseded_by":null},'
        '{"id":"b","content":"User enjoys Python","salience":0.3,"superseded_by":"a"}]'
    )
    reflect = make_reflector(StubLLM(response), cfg)
    mem.apply_reflection(reflect(mem.all_records()))
    reloaded = {r.id: r for r in mem.all_records()}
    assert reloaded["a"].source == "import"
    assert reloaded["b"].source == "extractor"


# --------------------------------------------------------------------------- #
# Reflect-memory node gating
# --------------------------------------------------------------------------- #
def _config(user="u1", agent="default"):
    return {"configurable": {"user_id": user, "agent_id": agent}}


class _Profile:
    def __init__(self, agent_id, cfg):
        self.agent_id = agent_id
        self._cfg = cfg

    def load_memory_config(self):
        return self._cfg


async def test_reflection_uses_flavour_scope_like_reads(tmp_path):
    from langgraph.store.memory import InMemoryStore

    from ziro.core.paths import workspace_key
    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    store = InMemoryStore()
    workspace = str(tmp_path)
    namespace = ("memory", "u1", "_ws", workspace_key(tmp_path), "research")
    store.put(namespace, "r1", {"content": "fact"})
    seen = []
    cfg = MemoryConfig(reflect_every_k=1)
    provider = ZiroMemoryProvider(store, cfg, reflector=lambda recs: (seen.extend(r.id for r in recs), recs)[1])
    node = make_reflect_memory_node(provider, cfg, _Profile("analyst", cfg))
    out = await node(
        {"reflect_turn_count": 0},
        {"configurable": {"user_id": "u1", "agent_id": "analyst", "flavour": "research", "workspace": workspace}},
    )
    assert out == {"reflect_turn_count": 1} and seen == ["r1"]


async def test_node_disabled_returns_empty():
    from ziro.memory.node import make_reflect_memory_node

    cfg = MemoryConfig(enabled=False)
    node = make_reflect_memory_node(None, cfg, _Profile("default", cfg))
    assert await node({"reflect_turn_count": 0}, _config()) == {}


async def test_node_under_cadence_counts_only_no_llm():
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    cfg = MemoryConfig(reflect_every_k=6, reflect_record_threshold=100)
    called = {"n": 0}

    def reflector(recs):
        called["n"] += 1
        return recs

    node = make_reflect_memory_node(ZiroMemoryProvider(InMemoryStore(), cfg, reflector=reflector), cfg, _Profile("a", cfg))
    assert await node({"reflect_turn_count": 0}, _config()) == {"reflect_turn_count": 1}
    assert called["n"] == 0


async def test_node_due_turn_invokes_reflector_and_writes():
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    store = InMemoryStore()
    cfg = MemoryConfig(reflect_every_k=2, reflect_record_threshold=100)
    ns = ("memory", "u1", "default")
    store.put(ns, "a", MemoryRecord(id="a", content="Fact A").to_value())
    called = {"n": 0}

    def reflector(recs):
        called["n"] += 1
        for record in recs:
            record.salience = 0.99
        return recs

    node = make_reflect_memory_node(ZiroMemoryProvider(store, cfg, reflector=reflector), cfg, _Profile("default", cfg))
    out1 = await node({"reflect_turn_count": 0}, _config())
    assert called["n"] == 0
    out2 = await node(out1, _config())
    assert out2 == {"reflect_turn_count": 2}
    assert called["n"] == 1
    assert store.get(ns, "a").value["salience"] == 0.99


async def test_node_reflector_raises_turn_still_succeeds():
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    cfg = MemoryConfig(reflect_every_k=1, reflect_record_threshold=100)

    def reflector(recs):
        raise RuntimeError("boom")

    node = make_reflect_memory_node(ZiroMemoryProvider(InMemoryStore(), cfg, reflector=reflector), cfg, _Profile("default", cfg))
    assert await node({"reflect_turn_count": 0}, _config()) == {"reflect_turn_count": 1}


async def test_node_due_by_record_threshold():
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    store = InMemoryStore()
    cfg = MemoryConfig(reflect_every_k=100, reflect_record_threshold=2)
    ns = ("memory", "u1", "default")
    for key in ("a", "b", "c"):
        store.put(ns, key, {"content": key})
    called = {"n": 0}

    def reflector(recs):
        called["n"] += 1
        return recs

    node = make_reflect_memory_node(ZiroMemoryProvider(store, cfg, reflector=reflector), cfg, _Profile("default", cfg))
    await node({"reflect_turn_count": 0}, _config())
    assert called["n"] == 1


async def test_reflection_threshold_store_search_runs_off_event_loop():
    import threading

    from langgraph.store.memory import InMemoryStore

    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    class ThreadRecordingStore(InMemoryStore):
        search_thread: int | None = None

        def search(self, *args, **kwargs):
            self.search_thread = threading.get_ident()
            return super().search(*args, **kwargs)

    store = ThreadRecordingStore()
    cfg = MemoryConfig(reflect_every_k=100, reflect_record_threshold=100)
    node = make_reflect_memory_node(ZiroMemoryProvider(store, cfg), cfg, _Profile("default", cfg))
    event_loop_thread = threading.get_ident()

    await node({"reflect_turn_count": 0}, _config())

    assert store.search_thread != event_loop_thread


# --------------------------------------------------------------------------- #
# Concurrent upsert dedups (regression: parallel save_memory calls in one turn)
# --------------------------------------------------------------------------- #
def test_concurrent_upsert_of_identical_content_dedups():
    """Several save_memory calls can run in parallel within a single turn. Without
    serialization each one's dedup search runs before any sibling's put commits,
    so identical facts all append side-by-side. The upsert lock must collapse them
    to a single record."""
    import threading

    store = FakeStore(semantic=False)  # substring dedup path
    cfg = MemoryConfig()
    n = 8
    barrier = threading.Barrier(n)

    def worker():
        barrier.wait()  # release all threads into upsert together
        MemoryStore(store, cfg, "u1", "default").upsert("verify race marker")

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ns = ("memory", "u1", "default")
    assert len(store._data.get(ns, {})) == 1
