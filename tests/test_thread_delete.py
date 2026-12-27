"""Batch 1 — thread-delete orchestrator (``app/memory/checkpointer.py``):
``purge_thread`` (checkpoint-only, opens its own ``get_checkpointer``) and
``delete_thread`` (purge + drop the ``threads.json`` entry, best-effort,
never raises)."""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path


class _StubCheckpointer:
    def __init__(self, *, raise_on_delete: bool = False) -> None:
        self.deleted: list[str] = []
        self._raise = raise_on_delete

    async def adelete_thread(self, thread_id: str) -> None:
        if self._raise:
            raise RuntimeError("boom")
        self.deleted.append(thread_id)

    async def aget_tuple(self, config) -> None:
        return None  # nothing is saved here


async def test_delete_thread_purges_and_removes_entry(ws):
    from ziro.memory.checkpointer import delete_thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    stub = _StubCheckpointer()

    result = await delete_thread("u1_default_aaaa0001", checkpointer=stub)

    assert result is True
    assert stub.deleted == ["u1_default_aaaa0001"]
    assert "u1_default_aaaa0001" not in ti.load_index()


async def test_delete_thread_swallows_checkpointer_errors(ws):
    """A raising checkpointer must not prevent (or crash) the entry removal —
    best-effort purge + entry drop."""
    from ziro.memory.checkpointer import delete_thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    stub = _StubCheckpointer(raise_on_delete=True)

    result = await delete_thread("u1_default_aaaa0001", checkpointer=stub)

    assert result is True
    assert "u1_default_aaaa0001" not in ti.load_index()


async def test_delete_thread_missing_entry_returns_false(ws):
    from ziro.memory.checkpointer import delete_thread

    stub = _StubCheckpointer()
    result = await delete_thread("nope", checkpointer=stub)

    assert result is False
    assert stub.deleted == ["nope"]  # purge is still attempted


async def test_purge_thread_uses_get_checkpointer(ws, monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    stub = _StubCheckpointer()

    @asynccontextmanager
    async def fake_get_checkpointer():
        yield stub

    monkeypatch.setattr(cp_mod, "get_checkpointer", fake_get_checkpointer)

    await cp_mod.purge_thread("u1_default_aaaa0001")

    assert stub.deleted == ["u1_default_aaaa0001"]


async def test_purge_thread_never_raises(ws, monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    @asynccontextmanager
    async def fake_get_checkpointer():
        raise RuntimeError("boom")
        yield  # pragma: no cover — unreachable, keeps this an async generator

    monkeypatch.setattr(cp_mod, "get_checkpointer", fake_get_checkpointer)

    await cp_mod.purge_thread("nope")  # must not raise


@pytest.fixture()
def media(ws, monkeypatch):
    from ziro.io import media_store

    monkeypatch.setattr(media_store, "media_root", lambda: ws / "data" / "media")
    return media_store


async def test_delete_keeps_media_of_a_fork_source(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry, load_index

    key = media.put(b"PNG", ".png", "src")
    fork_entry("src", "f1", title=None, message_id="m")
    stub = _StubCheckpointer()
    await delete_thread("src", checkpointer=stub)
    assert media.get(key) == b"PNG"
    assert "src" not in load_index()
    assert stub.deleted == ["src"]


async def test_delete_unforked_thread_still_clears_media(ws, media):
    from ziro.memory.checkpointer import delete_thread

    key = media.put(b"PNG", ".png", "src")
    await delete_thread("src", checkpointer=_StubCheckpointer())
    assert media.get(key) is None


async def test_media_kept_for_fork_of_deleted_fork(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    key = media.put(b"PNG", ".png", "src")
    fork_entry("src", "a", title=None, message_id="m1")
    fork_entry("a", "b", title=None, message_id="m2")
    await delete_thread("a", checkpointer=_StubCheckpointer())
    await delete_thread("src", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"PNG"


async def test_media_kept_through_a_chain_whose_middle_fork_was_deleted(ws, media):
    """src -> a -> b -> c: c's messages carry a's media (copied via b); deleting b then a keeps it."""
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    key = media.put(b"PNG", ".png", "a")
    fork_entry("src", "a", title=None, message_id="m1")
    fork_entry("a", "b", title=None, message_id="m2")
    fork_entry("b", "c", title=None, message_id="m3")
    await delete_thread("b", checkpointer=_StubCheckpointer())
    await delete_thread("a", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"PNG"


async def test_deleted_sources_media_goes_with_its_last_fork(ws, media):
    """src -> a -> b; src and a are deleted first (b still needs their media). Deleting b, the last
    fork, frees it: nothing references it any more (#223)."""
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    src_key, a_key = media.put(b"S", ".png", "src"), media.put(b"A", ".png", "a")
    fork_entry("src", "a", title=None, message_id="m1")
    fork_entry("a", "b", title=None, message_id="m2")
    await delete_thread("src", checkpointer=_StubCheckpointer())
    await delete_thread("a", checkpointer=_StubCheckpointer())
    assert media.get(src_key) == b"S" and media.get(a_key) == b"A"
    await delete_thread("b", checkpointer=_StubCheckpointer())
    assert media.get(src_key) is None and media.get(a_key) is None


async def test_deleted_sources_media_kept_while_another_fork_needs_it(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry, record_turn

    key = media.put(b"S", ".png", "src")
    record_turn("src", "u1", "default", "hi")
    fork_entry("src", "f1", title=None, message_id="m1")
    fork_entry("src", "f2", title=None, message_id="m1")
    await delete_thread("src", checkpointer=_StubCheckpointer())
    await delete_thread("f1", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"S"  # f2 still points at it
    await delete_thread("f2", checkpointer=_StubCheckpointer())
    assert media.get(key) is None


async def test_live_source_keeps_its_media_when_its_fork_is_deleted(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry, record_turn

    key = media.put(b"S", ".png", "src")
    record_turn("src", "u1", "default", "hi")
    fork_entry("src", "f1", title=None, message_id="m1")
    await delete_thread("f1", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"S"


async def test_unindexed_live_source_keeps_its_media_when_its_last_fork_is_deleted(ws, media):
    """A source with no index entry (an SDK thread) is not deleted just because threads.json lacks it."""
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    from ziro.graph.state import AgentState
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    saver = MemorySaver()
    g = StateGraph(AgentState)
    g.add_node("n", lambda s: {})
    g.add_edge(START, "n")
    g.add_edge("n", END)
    await g.compile(checkpointer=saver).ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "src"}})
    key = media.put(b"S", ".png", "src")
    fork_entry("src", "f1", title=None, message_id="m1")
    await delete_thread("f1", checkpointer=saver)
    assert media.get(key) == b"S"


async def test_media_kept_when_a_deleted_id_shares_a_fork_source_media_dir(ws, media):
    """"a b" and "a_b" sanitize to one media dir; deleting "a b" must not wipe a forked "a_b"'s media."""
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    key = media.put(b"PNG", ".png", "a_b")
    fork_entry("a_b", "f1", title=None, message_id="m")
    await delete_thread("a b", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"PNG"


async def test_delete_keeps_media_of_an_unforked_thread_whose_id_sanitizes_alike(ws, media):
    """#219: "a b" and "a_b" must not share a media dir; deleting "a b" keeps "a_b"'s media."""
    from ziro.memory.checkpointer import delete_thread

    key = media.put(b"PNG", ".png", "a_b")
    gone = media.put(b"GIF", ".gif", "a b")
    await delete_thread("a b", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"PNG"
    assert media.get(gone) is None


def _legacy_put(media, folder: str, data: bytes) -> str:
    """A blob written under the pre-#219 dir naming (the key old checkpoints still hold)."""
    import hashlib

    key = f"{folder}/{hashlib.sha256(data).hexdigest()}.png"
    (media.media_root() / folder).mkdir(parents=True, exist_ok=True)
    (media.media_root() / key).write_bytes(data)
    return key


async def test_delete_clears_a_legacy_media_dir_no_other_thread_maps_to(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("other", "u1", "default", "hi")
    key = _legacy_put(media, "a_b", b"PNG")
    assert media.get(key) == b"PNG"  # old keys still read back
    await delete_thread("a b", checkpointer=_StubCheckpointer())
    assert media.get(key) is None


async def test_delete_keeps_a_legacy_media_dir_another_thread_maps_to(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("a_b", "u1", "default", "hi")
    key = _legacy_put(media, "a_b", b"PNG")
    await delete_thread("a b", checkpointer=_StubCheckpointer())
    assert media.get(key) == b"PNG"
    await delete_thread("a_b", checkpointer=_StubCheckpointer())
    assert media.get(key) is None


def _runs(store, owner):
    return [i.key for i in store.search(("subagent_runs", owner), limit=100)]


async def test_delete_drops_the_threads_subagent_transcripts(ws):
    """Subagent transcripts outlived their thread in the store (#223)."""
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.checkpointer import delete_thread
    from ziro.subagents.orchestrator import _persist_transcript

    store = InMemoryStore()
    _persist_transcript(store, "t1", "t1::sub::scout::1-a", "scout", [])
    _persist_transcript(store, "t1::sub::scout::1-a::m0", "nested", "scout", [])
    _persist_transcript(store, "t10", "t10::sub::scout::1-b", "scout", [])
    await delete_thread("t1", checkpointer=_StubCheckpointer(), store=store)
    assert _runs(store, "t1") == [] and _runs(store, "t1::sub::scout::1-a::m0") == []
    assert _runs(store, "t10") == ["t10::sub::scout::1-b"]


async def test_a_fork_keeps_its_sources_transcripts_until_it_goes(ws):
    """A fork reads its source's transcripts for the run ids in its ledger: they stay while it lives."""
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry
    from ziro.subagents.orchestrator import _persist_transcript

    store = InMemoryStore()
    _persist_transcript(store, "src", "src::sub::scout::1-a", "scout", [])
    fork_entry("src", "f1", title=None, message_id="m")
    await delete_thread("src", checkpointer=_StubCheckpointer(), store=store)
    assert _runs(store, "src") == ["src::sub::scout::1-a"]
    await delete_thread("f1", checkpointer=_StubCheckpointer(), store=store)
    assert _runs(store, "src") == []


async def test_delete_keeps_another_workspaces_transcripts_of_the_same_thread_id(ws, monkeypatch):
    """The store is per user but threads are per workspace: ``--thread main`` in two projects is two
    threads sharing one ``("subagent_runs", "main")`` namespace. Deleting one dropped the other's runs."""
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.checkpointer import delete_thread
    from ziro.subagents.orchestrator import _persist_transcript

    store = InMemoryStore()
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws / "other"))
    _persist_transcript(store, "main", "main::sub::scout::1-b", "scout", [])
    _persist_transcript(store, "main::sub::scout::1-b::m0", "nested-b", "scout", [])
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws))
    _persist_transcript(store, "main", "main::sub::scout::1-a", "scout", [])
    await delete_thread("main", checkpointer=_StubCheckpointer(), store=store)
    assert _runs(store, "main") == ["main::sub::scout::1-b"]
    assert _runs(store, "main::sub::scout::1-b::m0") == ["nested-b"]


async def test_delete_keeps_an_untagged_legacy_transcript(ws):
    """A transcript written before runs were tagged with their workspace may be another project's."""
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.checkpointer import delete_thread

    store = InMemoryStore()
    store.put(("subagent_runs", "main"), "main::sub::scout::1", {"transcript": "x"})
    await delete_thread("main", checkpointer=_StubCheckpointer(), store=store)
    assert _runs(store, "main") == ["main::sub::scout::1"]


def _legacy(media, name: str) -> str:
    """A pre-#219 media dir (no hash suffix) holding one blob; returns its key."""
    key = f"{name}/{'0' * 64}.png"
    (media.media_root() / name).mkdir(parents=True)
    (media.media_root() / key).write_bytes(b"OLD")
    return key


async def test_delete_clears_its_subagents_pre_219_media(ws, media):
    """Children ran on "src::sub::coder::1" and wrote "src__sub__coder__1"; nothing else maps there."""
    from ziro.memory.checkpointer import delete_thread

    child = _legacy(media, "src__sub__coder__1")
    nested = _legacy(media, "src__sub__coder__1__sub__web__2")
    other = _legacy(media, "srcx__sub__coder__1")  # another parent's child
    await delete_thread("src", checkpointer=_StubCheckpointer())
    assert media.get(child) is None and media.get(nested) is None
    assert media.get(other) == b"OLD"


async def test_subagent_pre_219_media_kept_when_another_known_thread_maps_to_it(ws, media):
    """"src b" and "src_b" share the old name, as does a thread literally named like a child: keep."""
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import record_turn

    record_turn("src_b", "u1", "default", "hi")
    record_turn("src b__sub__coder__1", "u1", "default", "hi")
    shared = _legacy(media, "src_b__sub__web__3")
    named = _legacy(media, "src_b__sub__coder__1")
    await delete_thread("src b", checkpointer=_StubCheckpointer())
    assert media.get(shared) == b"OLD" and media.get(named) == b"OLD"


async def test_subagent_pre_219_media_kept_while_a_fork_needs_the_parent(ws, media):
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import fork_entry

    child = _legacy(media, "src__sub__coder__1")
    fork_entry("src", "f1", title=None, message_id="m")
    await delete_thread("src", checkpointer=_StubCheckpointer())
    assert media.get(child) == b"OLD"
    await delete_thread("f1", checkpointer=_StubCheckpointer())  # the last fork frees it
    assert media.get(child) is None
