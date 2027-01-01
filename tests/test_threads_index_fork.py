"""F44 Part A: threads.json fork metadata (fork_entry, forked_from, is_fork_source)."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from ziro.state import threads_index as ti


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path


def _seed_src() -> None:
    ti.record_turn("src", "u1", "default", "hello world", flavour="dev")
    ti.set_thread_llm("src", "openai", "gpt-x")
    ti.set_thread_mode("src", "plan")
    ti.set_thread_plugin("src", "p1", True)


def test_fork_entry_copies_metadata_and_sets_forked_from(ws):
    _seed_src()
    before = copy.deepcopy(ti.load_index()["src"])
    ti.fork_entry("src", "dst", title=None, message_id="m1")
    idx = ti.load_index()
    dst = idx["dst"]
    assert (dst["user"], dst["agent"], dst["flavour"]) == ("u1", "default", "dev")
    assert (dst["provider"], dst["model"], dst["mode"], dst["plugins"]) == ("openai", "gpt-x", "plan", {"p1": True})
    assert dst["title"] == "hello world (fork)" and dst["title_source"] == "fork"
    assert dst["forked_from"] == {"thread": "src", "message_id": "m1", "root": "src", "ancestors": ["src"]}
    assert idx["src"] == before


def test_fork_entry_uses_name(ws):
    _seed_src()
    ti.fork_entry("src", "dst", title="exp", message_id="m1")
    assert ti.load_index()["dst"]["title"] == "exp"


def test_fork_of_fork_keeps_root(ws):
    _seed_src()
    ti.fork_entry("src", "a", title=None, message_id="m1")
    ti.fork_entry("a", "b", title=None, message_id="m2")
    assert ti.load_index()["b"]["forked_from"] == {
        "thread": "a", "message_id": "m2", "root": "src", "ancestors": ["src", "a"]}


def test_fork_entry_without_source_entry(ws):
    ti.fork_entry("src", "dst", title=None, message_id="m1")
    dst = ti.load_index()["dst"]
    assert dst["user"] == "" and dst["flavour"] is None and dst["forked_from"]["thread"] == "src"


def test_is_fork_source_and_forked_from(ws):
    _seed_src()
    ti.fork_entry("src", "a", title=None, message_id="m1")
    ti.fork_entry("a", "b", title=None, message_id="m2")
    assert ti.is_fork_source("src") and ti.is_fork_source("a") and not ti.is_fork_source("b")
    assert ti.forked_from("b") == "a" and ti.forked_from("src") is None


async def test_auto_title_does_not_overwrite_fork_title(ws, monkeypatch):
    from ziro.core import thread_titles

    _seed_src()
    ti.fork_entry("src", "dst", title=None, message_id="m1")
    calls: list[object] = []
    monkeypatch.setattr(thread_titles, "get_summary_llm", lambda *a, **k: calls.append(a))
    profile = SimpleNamespace(load_compaction_config=lambda: None, model="m", provider="p")
    await thread_titles.maybe_title_thread("src", profile, "q", "a", provider=None, model=None)  # type: ignore[arg-type]
    assert len(calls) == 1  # control: a fallback-titled thread does reach the titling model
    await thread_titles.maybe_title_thread("dst", profile, "q", "a", provider=None, model=None)  # type: ignore[arg-type]
    assert len(calls) == 1
    assert ti.load_index()["dst"]["title"] == "hello world (fork)"


def test_fork_entry_requiring_a_source_that_is_gone_writes_nothing(ws):
    _seed_src()
    before = copy.deepcopy(ti.load_index())
    with pytest.raises(KeyError):
        ti.fork_entry("gone", "dst", title=None, message_id="m1", require_source=True)
    assert ti.load_index() == before
