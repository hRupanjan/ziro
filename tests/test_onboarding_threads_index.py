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
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "  Plan   my week please, it is a long one truly  ")
    entry = ti.load_index()["u1_default_aaaa0001"]
    assert entry["user"] == "u1" and entry["agent"] == "default"
    assert entry["title"] == "Plan my week please, it is a long one truly"
    first_created = entry["created_at"]
    ti.record_turn("u1_default_aaaa0001", "u1", "default", "second turn text")
    entry2 = ti.load_index()["u1_default_aaaa0001"]
    assert entry2["title"] == entry["title"]  # title set once
    assert entry2["created_at"] == first_created


def test_namespaced_threads_never_indexed(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("t1::sub::scout::1", "u1", "scout", "child run")
    assert ti.load_index() == {}


def test_threads_for_filters_and_sorts(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    ti.record_turn("u2_default_bbbb0002", "u2", "default", "two")
    ti.record_turn("u1_researcher_cccc0003", "u1", "researcher", "three")
    rows = ti.threads_for("u1")
    assert [tid for tid, _ in rows] == ["u1_researcher_cccc0003", "u1_default_aaaa0001"]


def test_title_from_multimodal_content(ws):
    from app.onboarding.threads_index import title_from_content

    blocks = [{"type": "text", "text": "look at this"}, {"type": "image_url", "image_url": {}}]
    assert title_from_content(blocks) == "look at this"
    assert title_from_content("x" * 100) == "x" * 60


def test_backfill_from_sqlite_checkpoints(ws):
    from app.core.paths import resolve_workspace_data_dir
    from app.onboarding import threads_index as ti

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
        "from app.core.paths import resolve_workspace_data_dir\n"
        "d = resolve_workspace_data_dir(); d.mkdir(parents=True, exist_ok=True)\n"
        "con = sqlite3.connect(str(d / 'checkpoints.db'))\n"
        "con.execute('CREATE TABLE checkpoints (thread_id TEXT)')\n"
        "con.execute(\"INSERT INTO checkpoints VALUES ('u_default_aaaa0001')\")\n"
        "con.commit(); con.close()\n"
        "from app.onboarding.threads_index import backfill_if_missing, load_index\n"
        "backfill_if_missing()\n"
        "assert 'u_default_aaaa0001' in load_index(), 'backfill produced no entry'\n"
        "sys.exit(1 if 'app.core.config' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"backfill pulled in app.core.config or failed:\n{proc.stderr[:800]}"


def test_run_turn_records_thread(ws, monkeypatch):
    """run_turn upserts the index with the human text as title."""
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage

    from app.cli.runner import TurnRunner
    from app.onboarding import threads_index as ti

    runner = TurnRunner.__new__(TurnRunner)  # no engine build — stub what run_turn touches
    runner.user_id = "u1"
    runner.thread_id = "u1_default_deadbeef"
    from tests.test_tui_snapshots import _FakeProfile

    runner.profile = _FakeProfile(agent_id="default")
    runner._config = {}
    runner.interactive = False  # this test only checks record_turn, not §6 titling

    async def fake_invoke(self, _input, _sink):  # class-level patch → bound: self first
        return {"messages": [AIMessage(content="hi")]}

    monkeypatch.setattr(TurnRunner, "_invoke", fake_invoke, raising=True)

    from app.graph.interrupts import InterruptResponse

    res = asyncio.run(runner.run_turn(
        HumanMessage(content="hello world"),
        renderer=lambda req: InterruptResponse(action="deny", source="auto"),
    ))
    assert res.reply == "hi"
    assert ti.load_index()["u1_default_deadbeef"]["title"] == "hello world"


def test_set_title_upgrades_fallback_only(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u_default_aaaa0001", "u", "default", "raw first message text")
    assert ti.load_index()["u_default_aaaa0001"]["title_source"] == "fallback"
    assert ti.set_title("u_default_aaaa0001", '  "Plan the  launch"  ')
    entry = ti.load_index()["u_default_aaaa0001"]
    assert entry["title"] == "Plan the launch" and entry["title_source"] == "llm"
    assert not ti.set_title("u_default_aaaa0001", "Another Title")  # llm never overwritten
    assert ti.load_index()["u_default_aaaa0001"]["title"] == "Plan the launch"


def test_set_title_rejects_empty_and_missing(ws):
    from app.onboarding import threads_index as ti

    assert not ti.set_title("nope", "Title")
    ti.record_turn("u_default_bbbb0002", "u", "default", "hello")
    assert not ti.set_title("u_default_bbbb0002", '  ""  ')
    assert ti.load_index()["u_default_bbbb0002"]["title_source"] == "fallback"


def test_set_title_caps_sixty(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u_default_cccc0003", "u", "default", "hi")
    assert ti.set_title("u_default_cccc0003", "x" * 100)
    assert len(ti.load_index()["u_default_cccc0003"]["title"]) == 60


# --------------------------------------------------------------------------- #
# owner_agent (N2: memory follows the conversation, not the live agent)
# --------------------------------------------------------------------------- #

def test_owner_agent_parses_known_ids(ws):
    from app.onboarding import threads_index as ti

    # underscore-bearing bundled agent id → proves longest-first known-id matching
    assert ti.owner_agent("ribhu_researcher_docker_aaaa0001") == "researcher_docker"
    assert ti.owner_agent("u_default_bbbb0002") == "default"


def test_owner_agent_none_on_garbage(ws):
    from app.onboarding import threads_index as ti

    assert ti.owner_agent("garbage") is None
    assert ti.owner_agent("no_hex_here") is None


def test_owner_agent_never_imports_config(ws):
    code = (
        "import os, sys, tempfile\n"
        "os.environ['ZIRO_WORKSPACE'] = tempfile.mkdtemp()\n"
        "os.environ['ZIRO_HOME'] = tempfile.mkdtemp()\n"
        "from app.onboarding.threads_index import owner_agent\n"
        "r = owner_agent('ribhu_researcher_docker_aaaa0001')\n"
        "assert r == 'researcher_docker', r\n"
        "sys.exit(1 if 'app.core.config' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"owner_agent pulled in app.core.config or failed:\n{proc.stderr[:800]}"


# --------------------------------------------------------------------------- #
# delete_entry (thread deletion — Batch 1)
# --------------------------------------------------------------------------- #

def test_delete_entry_removes_and_reports_existed(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    ti.record_turn("u1_default_bbbb0002", "u1", "default", "two")

    assert ti.delete_entry("u1_default_aaaa0001") is True
    idx = ti.load_index()
    assert "u1_default_aaaa0001" not in idx
    assert "u1_default_bbbb0002" in idx  # the other entry survives


def test_delete_entry_missing_returns_false_no_raise(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_bbbb0002", "u1", "default", "two")
    assert ti.delete_entry("missing") is False
    assert "u1_default_bbbb0002" in ti.load_index()  # untouched
