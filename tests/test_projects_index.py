from pathlib import Path

import pytest

import ziro.state.projects_index as pidx


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_register_returns_key_and_persists(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    key = pidx.register_project(ws)
    assert pidx.lookup_path(key) == str(ws.resolve())


def test_register_is_idempotent(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    k1 = pidx.register_project(ws)
    k2 = pidx.register_project(ws)
    assert k1 == k2
    assert len([p for p in pidx.list_projects() if p["key"] == k1]) == 1


def test_list_projects_most_recent_first(tmp_path: Path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    pidx.register_project(a)
    kb = pidx.register_project(b)
    assert pidx.list_projects()[0]["key"] == kb


def test_corrupt_index_recovers_empty(tmp_path: Path, monkeypatch):
    from ziro.core.paths import resolve_user_root

    idx = resolve_user_root() / "projects.json"
    idx.parent.mkdir(parents=True, exist_ok=True)
    idx.write_text("{ not json", encoding="utf-8")
    assert pidx.list_projects() == []
    ws = tmp_path / "p"
    ws.mkdir()
    key = pidx.register_project(ws)  # still writable after corruption
    assert pidx.lookup_path(key) == str(ws.resolve())
