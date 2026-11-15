"""F28 — threads index: upsert, title-once, ordering, backfill."""
from __future__ import annotations

import sqlite3
import subprocess
import sys

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path


def test_record_turn_upserts_and_titles_once(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "  Plan   my week please, it is a long one truly  ")
    entry = ti.load_index()["u1_default_aaaa0001"]
    assert entry["user"] == "u1" and entry["agent"] == "default"
    assert entry["title"] == "Plan my week please, it is a long one truly"
    first_created = entry["created_at"]
    ti.record_turn("u1_default_aaaa0001", "u1", "default", "second turn text")
    entry2 = ti.load_index()["u1_default_aaaa0001"]
    assert entry2["title"] == entry["title"]  # title set once
    assert entry2["created_at"] == first_created


def test_title_from_content_uses_plugin_tag(ws):
    from langchain_core.messages import HumanMessage

    from ziro_cli.onboarding import threads_index as ti

    tagged = HumanMessage(
        content="[Context: ...]\n\nRalph Loop Command — Execute the setup script ...",
        additional_kwargs={"ziro_plugin_command": "ralph-loop:ralph-loop",
                           "ziro_plugin_args": ""})
    # a plugin-command message titles as "▶ <command>", NOT its note+template body
    assert ti.title_from_content(tagged) == "▶ ralph-loop:ralph-loop"
    # a plain HumanMessage → unwrapped to its content; a raw str → unchanged
    assert ti.title_from_content(HumanMessage(content="just hi")) == "just hi"
    assert ti.title_from_content("plain text") == "plain text"
    # record_turn stores the CLEAN title (not the "[Context: ..." body) for a tagged
    # first message — the fix for the crash-on-resume + ugly-title regression.
    ti.record_turn("u1_default_dddd0004", "u1", "default", tagged)
    assert ti.load_index()["u1_default_dddd0004"]["title"] == "▶ ralph-loop:ralph-loop"


def test_namespaced_threads_never_indexed(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("t1::sub::scout::1", "u1", "scout", "child run")
    assert ti.load_index() == {}


def test_threads_for_filters_and_sorts(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    ti.record_turn("u2_default_bbbb0002", "u2", "default", "two")
    ti.record_turn("u1_researcher_cccc0003", "u1", "researcher", "three")
    rows = ti.threads_for("u1")
    assert [tid for tid, _ in rows] == ["u1_researcher_cccc0003", "u1_default_aaaa0001"]


# --------------------------------------------------------------------------- #
# flavour-core (Phase C): threads gain a flavour field + filtering
# --------------------------------------------------------------------------- #

def test_record_turn_writes_flavour(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "hello", flavour="chat")
    assert ti.load_index()["u1_default_aaaa0001"]["flavour"] == "chat"


def test_record_turn_defaults_flavour_to_none(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "hello")
    entry = ti.load_index()["u1_default_aaaa0001"]
    assert "flavour" in entry and entry["flavour"] is None


def test_threads_for_filters_by_flavour(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one", flavour="chat")
    ti.record_turn("u1_researcher_bbbb0002", "u1", "researcher", "two", flavour="research")
    ti.record_turn("u1_default_cccc0003", "u1", "default", "three", flavour="chat")

    chat_rows = ti.threads_for("u1", "chat")
    assert {tid for tid, _ in chat_rows} == {"u1_default_aaaa0001", "u1_default_cccc0003"}

    research_rows = ti.threads_for("u1", "research")
    assert [tid for tid, _ in research_rows] == ["u1_researcher_bbbb0002"]

    all_rows = ti.threads_for("u1")  # no flavour filter → everything, same as today
    assert len(all_rows) == 3


# --------------------------------------------------------------------------- #
# flavour-core (Phase C): safe fresh-start migration of a pre-flavour index
# --------------------------------------------------------------------------- #

def test_migrate_legacy_index_renames_to_bak_once(ws):
    from ziro_cli.onboarding import threads_index as ti

    # A pre-flavour-core index: record_turn with NO flavour is still tagged
    # with an explicit ``"flavour": None`` key by the current code, so simulate
    # a genuinely legacy (pre-Phase-C) entry by writing the index directly.
    from ziro.state.fileio import atomic_write_json

    atomic_write_json(ti.index_path(), {
        "u1_default_aaaa0001": {
            "user": "u1", "agent": "default", "title": "hi",
            "created_at": "t", "last_at": "t", "title_source": "fallback",
        },
    })

    ti._migrate_legacy_index()
    bak = ti.index_path().with_suffix(".json.pre-flavour.bak")
    assert bak.is_file()
    assert ti.load_index() == {}  # fresh, empty index after the rename

    # idempotent: a second call does nothing further — no crash, no re-bak —
    # even though the FRESH post-migration entries below also lack a flavour
    # value (None is still an explicit key, but idempotency here is keyed off
    # "a .bak already exists", not per-entry inspection).
    ti.record_turn("u2_default_bbbb0002", "u2", "default", "hi again", flavour="chat")
    ti._migrate_legacy_index()
    assert bak.is_file()
    assert "u2_default_bbbb0002" in ti.load_index()  # untouched by the second call


def test_migrate_legacy_index_noop_when_no_index(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti._migrate_legacy_index()  # no threads.json yet → silent no-op
    assert not ti.index_path().with_suffix(".json.pre-flavour.bak").is_file()


def test_backfill_if_missing_migrates_legacy_index_first(ws):
    """backfill_if_missing runs the legacy-index migration before its own
    seed-from-checkpoints logic, so a pre-flavour index is archived (never
    silently mixed into the flavour-scoped world) even with no checkpoints.db
    to reseed from."""
    from ziro_cli.onboarding import threads_index as ti
    from ziro.state.fileio import atomic_write_json

    atomic_write_json(ti.index_path(), {
        "u1_default_aaaa0001": {
            "user": "u1", "agent": "default", "title": "hi",
            "created_at": "t", "last_at": "t", "title_source": "fallback",
        },
    })

    ti.backfill_if_missing()
    bak = ti.index_path().with_suffix(".json.pre-flavour.bak")
    assert bak.is_file()
    assert ti.load_index() == {}


def test_title_from_multimodal_content(ws):
    from ziro.state.threads_index import title_from_content

    blocks = [{"type": "text", "text": "look at this"}, {"type": "image_url", "image_url": {}}]
    assert title_from_content(blocks) == "look at this"
    assert title_from_content("x" * 100) == "x" * 60


def test_backfill_from_sqlite_checkpoints(ws):
    from ziro.core.paths import resolve_workspace_data_dir
    from ziro_cli.onboarding import threads_index as ti

    db_dir = resolve_workspace_data_dir()
    db_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_dir / "checkpoints.db")
    con.execute("CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT)")
    con.executemany(
        "INSERT INTO checkpoints VALUES (?, ?)",
        [
            ("ribhu_default_aaaa0001", "c1"),
            ("ribhu_default_aaaa0001", "c2"),          # dup thread → one entry
            ("t1::sub::scout::1", "c3"),               # namespaced → skipped
            ("weird-no-agent-match", "c4"),            # unparseable → skipped
        ],
    )
    con.commit()
    con.close()

    ti.backfill_if_missing()
    idx = ti.load_index()
    assert list(idx) == ["ribhu_default_aaaa0001"]
    assert idx["ribhu_default_aaaa0001"]["user"] == "ribhu"
    assert idx["ribhu_default_aaaa0001"]["agent"] == "default"
    assert idx["ribhu_default_aaaa0001"]["title"] == ""  # untitled backfill

    # second call is a no-op (index exists now)
    ti.backfill_if_missing()
    assert list(ti.load_index()) == ["ribhu_default_aaaa0001"]


def test_backfill_never_imports_config(ws):
    code = (
        "import os, sys, sqlite3, tempfile\n"
        "os.environ['ZIRO_WORKSPACE'] = tempfile.mkdtemp()\n"
        "os.environ['ZIRO_HOME'] = tempfile.mkdtemp()\n"
        "from ziro.core.paths import resolve_workspace_data_dir\n"
        "d = resolve_workspace_data_dir(); d.mkdir(parents=True, exist_ok=True)\n"
        "con = sqlite3.connect(str(d / 'checkpoints.db'))\n"
        "con.execute('CREATE TABLE checkpoints (thread_id TEXT)')\n"
        "con.execute(\"INSERT INTO checkpoints VALUES ('u_default_aaaa0001')\")\n"
        "con.commit(); con.close()\n"
        "from ziro.state.threads_index import backfill_if_missing, load_index\n"
        "backfill_if_missing()\n"
        "assert 'u_default_aaaa0001' in load_index(), 'backfill produced no entry'\n"
        "sys.exit(1 if 'ziro.core.config' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"backfill pulled in ziro.core.config or failed:\n{proc.stderr[:800]}"


def test_run_turn_records_thread(ws, monkeypatch):
    """run_turn upserts the index with the human text as title."""
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage

    from ziro.runtime.runner import TurnRunner
    from ziro_cli.onboarding import threads_index as ti

    runner = TurnRunner.__new__(TurnRunner)  # no engine build — stub what run_turn touches
    runner.user_id = "u1"
    runner.thread_id = "u1_default_deadbeef"
    from ziro.graph.approvals import ApprovalQueue
    runner.queue = ApprovalQueue()
    from tests.test_tui_snapshots import _FakeProfile

    runner.profile = _FakeProfile(agent_id="default")
    runner._config = {"configurable": {}}
    runner.interactive = False  # this test only checks record_turn, not §6 titling
    runner.flavour = "chat"  # flavour-core (Phase C): threaded into record_turn

    async def fake_invoke(self, _input, _sink):  # class-level patch → bound: self first
        return {"messages": [AIMessage(content="hi")]}

    monkeypatch.setattr(TurnRunner, "_invoke", fake_invoke, raising=True)

    from ziro.graph.interrupts import InterruptResponse

    res = asyncio.run(runner.run_turn(
        HumanMessage(content="hello world"),
        renderer=lambda req: InterruptResponse(action="deny", source="auto"),
    ))
    assert res.reply == "hi"
    entry = ti.load_index()["u1_default_deadbeef"]
    assert entry["title"] == "hello world"
    assert entry["flavour"] == "chat"


def test_set_title_upgrades_fallback_only(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u_default_aaaa0001", "u", "default", "raw first message text")
    assert ti.load_index()["u_default_aaaa0001"]["title_source"] == "fallback"
    assert ti.set_title("u_default_aaaa0001", '  "Plan the  launch"  ')
    entry = ti.load_index()["u_default_aaaa0001"]
    assert entry["title"] == "Plan the launch" and entry["title_source"] == "llm"
    assert not ti.set_title("u_default_aaaa0001", "Another Title")  # llm never overwritten
    assert ti.load_index()["u_default_aaaa0001"]["title"] == "Plan the launch"


def test_set_title_rejects_empty_and_missing(ws):
    from ziro_cli.onboarding import threads_index as ti

    assert not ti.set_title("nope", "Title")
    ti.record_turn("u_default_bbbb0002", "u", "default", "hello")
    assert not ti.set_title("u_default_bbbb0002", '  ""  ')
    assert ti.load_index()["u_default_bbbb0002"]["title_source"] == "fallback"


def test_set_title_caps_sixty(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u_default_cccc0003", "u", "default", "hi")
    assert ti.set_title("u_default_cccc0003", "x" * 100)
    assert len(ti.load_index()["u_default_cccc0003"]["title"]) == 60


# --------------------------------------------------------------------------- #
# N2 removal (flavour-core Phase C): owner_agent/memory_scope machinery is gone
# --------------------------------------------------------------------------- #

def test_owner_agent_removed(ws):
    from ziro_cli.onboarding import threads_index as ti

    assert not hasattr(ti, "owner_agent")


def test_no_dangling_memory_scope_or_owner_agent_references():
    """Grep-style guard: neither name may appear anywhere under ziro_cli/ any more —
    flavour keying supersedes the N2 mechanism entirely."""
    import re

    from ziro.core.paths import PACKAGE_ROOT

    pattern = re.compile(r"memory_scope|owner_agent")
    hits: list[str] = []
    for path in (PACKAGE_ROOT / "packages" / "ziro-cli" / "src" / "ziro_cli").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if pattern.search(text):
            hits.append(str(path))
    assert hits == []


# --------------------------------------------------------------------------- #
# delete_entry (thread deletion — Batch 1)
# --------------------------------------------------------------------------- #

def test_delete_entry_removes_and_reports_existed(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    ti.record_turn("u1_default_bbbb0002", "u1", "default", "two")

    assert ti.delete_entry("u1_default_aaaa0001") is True
    idx = ti.load_index()
    assert "u1_default_aaaa0001" not in idx
    assert "u1_default_bbbb0002" in idx  # the other entry survives


def test_delete_entry_missing_returns_false_no_raise(ws):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn("u1_default_bbbb0002", "u1", "default", "two")
    assert ti.delete_entry("missing") is False
    assert "u1_default_bbbb0002" in ti.load_index()  # untouched


def test_a_fork_racing_a_delete_keeps_its_entry(ws, monkeypatch):
    """Two processes editing threads.json at once: the delete read the index before the fork wrote
    and wrote after it, dropping the fork's entry, so the media sweep could free files the fork
    still needs (#223). Threads stand in for the processes: the lock blocks both."""
    import threading

    from ziro.state import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "source")
    ti.record_turn("u1_default_aaaa0002", "u1", "default", "doomed")
    real_write = ti.atomic_write_json
    forker = threading.Thread(target=lambda: ti.fork_entry(
        "u1_default_aaaa0001", "u1_default_aaaa0003", title=None, message_id="m1"))

    def _write(path, idx):
        if not forker.is_alive() and forker.ident is None:  # the delete's write: fork in between
            forker.start()
            forker.join(timeout=0.5)
        real_write(path, idx)

    monkeypatch.setattr(ti, "atomic_write_json", _write)
    ti.delete_entry("u1_default_aaaa0002")
    forker.join(timeout=5)
    idx = ti.load_index()
    assert "u1_default_aaaa0003" in idx
    assert "u1_default_aaaa0002" not in idx
