import pytest
from langgraph.store.memory import InMemoryStore

from ziro.sources import StoreSource, UnsafePathError

NS = ("acme", "skills")


def test_roundtrip_and_shape():
    store = InMemoryStore()
    StoreSource.put(store, NS, "skills/pdf/SKILL.md", "hello")
    StoreSource.put(store, NS + ("team",), "skills/deep/SKILL.md", "deep")
    src = StoreSource(store, NS)
    assert store.get(NS, "skills/pdf/SKILL.md").value == {"text": "hello"}
    assert src.files("skills/") == ["skills/deep/SKILL.md", "skills/pdf/SKILL.md"]
    assert (src.read("skills/pdf/SKILL.md"), src.read("skills/deep/SKILL.md")) == ("hello", "deep")
    with pytest.raises(FileNotFoundError):
        src.read("skills/nope/SKILL.md")
    with pytest.raises(UnsafePathError):
        StoreSource.put(store, NS, "../x", "t")


def test_bad_value_skipped_and_pagination():
    store = InMemoryStore()
    store.put(NS, "skills/bad/SKILL.md", {"body": 1})
    for i in range(250):
        StoreSource.put(store, NS, f"skills/s{i:03}/SKILL.md", "x")
    src = StoreSource(store, NS)
    assert len(src.files("skills/")) == 250
    assert [d.path for d in src.diagnostics()] == ["skills/bad/SKILL.md"]


def test_version_respects_ttl():
    store = InMemoryStore()
    StoreSource.put(store, NS, "skills/a/SKILL.md", "a")
    cached, live = StoreSource(store, NS, ttl=60), StoreSource(store, NS, ttl=0)
    v_cached, v_live = cached.version(), live.version()
    StoreSource.put(store, NS, "skills/b/SKILL.md", "b")
    assert cached.version() == v_cached and live.version() != v_live
