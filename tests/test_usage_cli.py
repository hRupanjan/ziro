"""CLI installation and recording through a real turn against a fake HTTP provider."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing, nullcontext
from pathlib import Path

import httpx
import pytest
from langgraph.store.memory import InMemoryStore
from loguru import logger

from tests.usage_gateway import gateway  # noqa: F401
from ziro.usage import UsageEvent, default_usage_listener
from ziro_cli import homes, main, secrets_store, usage_store
from ziro_cli.cli import chat_once, run_scenarios


@pytest.fixture(autouse=True)
def isolated_cli(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr(secrets_store, "install", lambda: None)
    monkeypatch.setattr(main, "_route_autoupdate_logging", lambda: None)
    monkeypatch.setattr(main, "_install_lsp_process_hooks", lambda: None)
    monkeypatch.setattr("ziro.state.env_store.load_env_layers", lambda: None)
    sink = main._route_usage_logging(tmp_path)
    try:
        yield
    finally:
        logger.remove(sink)


@pytest.mark.parametrize("entry", [main.main, homes.once_main, run_scenarios.main])
def test_installation_and_home(entry, monkeypatch, tmp_path: Path):
    original = usage_store.usage_path()
    selected = tmp_path / "custom"
    args = [] if entry is run_scenarios.main else ["--home", str(selected)]
    monkeypatch.setattr(sys, "argv", ["ziro", *args, "--help"])
    with pytest.raises(SystemExit) as exit:
        entry()
    assert exit.value.code == 0
    listener = default_usage_listener()
    if entry is run_scenarios.main:
        assert listener is None
        return
    assert listener is not None
    path = selected / "usage.db"
    assert not path.exists()
    listener(UsageEvent(1, None, None, "background", "p", "m", None, None, None, None, None))
    assert path.is_file()
    assert not (tmp_path / "usage.log").exists()
    assert not original.exists()


@pytest.fixture
def turn(gateway, monkeypatch, capsys):
    agent = usage_store.usage_path().parent / "agents" / "usage-test"
    agent.mkdir(parents=True)
    (agent / "settings.yaml").write_text(
        "meta: {enabled: true, provider: openrouter, model: m}\n"
        "queue: {enabled: true}\n"
        "guardrails: {enable_input_guard: false, enable_output_guard: false}\n"
        "memory: {enabled: false}\n"
        "tools: {core_tools: [search_tools]}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-marker")
    respond = gateway.respond

    def marked(request):
        assert request.headers["authorization"] == "Bearer key-marker"
        response = respond(request)
        return httpx.Response(200, content=response.content.replace(b'"ok"', b'"reply-marker"'),
                              headers={"content-type": response.headers["content-type"]})

    monkeypatch.setattr(gateway, "respond", marked)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", [
            "ziro-once", "--user", "u", "--agent", "usage-test", "--message", "prompt-marker", *args,
        ])
        chat_once.main()
        out, err = capsys.readouterr()
        assert "usage not recorded" not in err
        return json.loads(out)

    return invoke


def test_only_usage_is_stored(turn, gateway):
    path = usage_store.usage_path()
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("PRAGMA journal_mode=WAL")
        result = turn()
        assert result["reply"] == "reply-marker"
        assert "prompt-marker" in json.dumps(gateway.requests)
        assert "search_tools" in json.dumps(gateway.requests)
        assert reader.execute(
            "SELECT root_thread, input_tokens, output_tokens, cost_usd FROM usage WHERE kind='chat'"
        ).fetchall() == [(result["thread_id"], 13, 2, 0.012)]
        for file in (path, path.with_name("usage.db-wal")):
            data = file.read_bytes()
            for marker in (b"prompt-marker", b"reply-marker", b"search_tools", b"key-marker"):
                assert marker not in data


@pytest.mark.parametrize("failure", ["corrupt", "locked", "read-only"])
def test_turn_with_a_broken_store_is_unchanged(turn, failure, monkeypatch, tmp_path):
    path = usage_store.usage_path()
    path.touch(mode=0o600)
    if failure == "corrupt":
        path.write_bytes(b"bad database" * 100)
    with closing(sqlite3.connect(path)) as db:
        if failure == "locked":
            db.execute("BEGIN EXCLUSIVE")
        if failure == "read-only":
            connect = sqlite3.connect

            def read_only(database, *args, **kwargs):
                conn = connect(database, *args, **kwargs)
                if database == path:
                    conn.execute("PRAGMA query_only=ON")
                return conn

            monkeypatch.setattr(sqlite3, "connect", read_only)
        assert turn()["reply"] == "reply-marker"
    expected = "DatabaseError" if failure == "corrupt" else "OperationalError"
    assert (tmp_path / "usage.log").read_text() == f"usage not recorded: {expected}\n"


def test_queue_job_is_recorded(turn, monkeypatch):
    monkeypatch.setattr(chat_once, "get_store", lambda: nullcontext(InMemoryStore()))
    job = turn("--submit")
    assert job["result"] == "reply-marker"
    with closing(sqlite3.connect(usage_store.usage_path())) as db:
        assert db.execute("SELECT thread_id, kind FROM usage").fetchall() == [(job["thread_id"], "background")]
