import os
import time
from pathlib import Path

import pytest

import ziro.fs.scratch as sc


@pytest.fixture(autouse=True)
def _private_temp(tmp_path: Path, monkeypatch):
    # gc_sweep walks all of <temp>/ziro: never sweep the developer's real scratch
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "proj"
    ws.mkdir()
    return ws


def test_is_scratch_uri():
    assert sc.is_scratch_uri("tmp://a.txt")
    assert not sc.is_scratch_uri("a.txt")


def test_resolve_maps_under_thread_dir(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, reason = sc.resolve_scratch_path("tmp://draft.tex", "t1", ws)
    assert reason == ""
    from ziro.core.paths import resolve_scratch_dir

    assert resolved == resolve_scratch_dir("t1", ws) / "draft.tex"


def test_resolve_refuses_escape(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, reason = sc.resolve_scratch_path("tmp://../../etc/passwd", "t1", ws)
    assert resolved is None
    assert "escapes" in reason


def test_clear_removes_files(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    assert resolved is not None
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"hello")
    assert sc.scratch_size_bytes("t1", ws) == 5
    removed = sc.clear_thread_scratch("t1", ws)
    assert removed >= 5
    assert sc.scratch_size_bytes("t1", ws) == 0


def test_gc_sweep_removes_old(tmp_path: Path, monkeypatch):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    assert resolved is not None
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"x")
    # backdate mtime 10 days
    old = time.time() - 10 * 86400
    os.utime(resolved.parent, (old, old))
    removed = sc.gc_sweep(ttl_days=7)
    assert removed == 1
    assert not resolved.parent.exists()


def test_gc_sweep_keeps_fresh(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t2", ws)
    assert resolved is not None
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"x")
    sc.gc_sweep(ttl_days=7)
    assert resolved.parent.exists()


# --- empty workspace folders (#238) ---------------------------------------------------------------


def _workspace_folder(tmp_path: Path, *, age_days: int, thread_age_days: int | None = None) -> Path:
    from ziro.core.paths import scratch_root

    folder = scratch_root() / "ws-key"
    folder.mkdir()
    if thread_age_days is not None:
        thread = folder / "thread"
        thread.mkdir()
        then = time.time() - thread_age_days * 86400
        os.utime(thread, (then, then))
    then = time.time() - age_days * 86400
    os.utime(folder, (then, then))
    return folder


def test_gc_removes_old_empty_workspace_folder(tmp_path: Path):
    empty = _workspace_folder(tmp_path, age_days=10)
    assert sc.gc_sweep(ttl_days=7) == 0  # the count is thread folders only
    assert not empty.exists()


def test_gc_removes_workspace_folder_the_sweep_emptied(tmp_path: Path):
    folder = _workspace_folder(tmp_path, age_days=10, thread_age_days=10)
    assert sc.gc_sweep(ttl_days=7) == 1
    assert not folder.exists()


def test_gc_keeps_recent_empty_workspace_folder(tmp_path: Path):
    """Another process may have just made it, before its first thread folder."""
    empty = _workspace_folder(tmp_path, age_days=0)
    sc.gc_sweep(ttl_days=7)
    assert empty.exists()


def test_gc_keeps_folder_with_live_thread(tmp_path: Path):
    folder = _workspace_folder(tmp_path, age_days=10, thread_age_days=0)
    sc.gc_sweep(ttl_days=7)
    assert (folder / "thread").exists()
