"""#223: a thread id must never steer scratch cleanup outside ``<temp>/ziro``, and two
threads must never share a scratch folder (case-insensitive or dot-trimming filesystems)."""
import os
import time
from pathlib import Path

import pytest

import ziro.fs.scratch as sc
from ziro.core import paths
from ziro.io import media_store

_HOSTILE = ["../../..", "..", ".", "a/../../b", "..\\..\\x", "/etc", "C:\\Windows", "C:", "x/y"]


@pytest.fixture
def temp(tmp_path: Path, monkeypatch) -> Path:
    t = tmp_path / "outer" / "temp"
    t.mkdir(parents=True)
    monkeypatch.setattr("tempfile.tempdir", str(t))
    return t


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "proj"
    ws.mkdir()
    return ws


@pytest.mark.parametrize("tid", _HOSTILE)
def test_scratch_dir_stays_one_level_under_the_workspace_key(tmp_path, temp, tid):
    ws = _ws(tmp_path)
    key_dir = (temp / "ziro" / paths.workspace_key(ws)).resolve()
    assert paths.resolve_scratch_dir(tid, ws).resolve().parent == key_dir


def test_clearing_a_traversal_thread_deletes_nothing_outside_temp(tmp_path, temp):
    ws = _ws(tmp_path)
    victim = tmp_path / "outer" / "victim.txt"
    victim.write_text("keep")
    paths.resolve_scratch_dir("other", ws).mkdir(parents=True)  # the key dir exists once any thread used scratch
    sc.clear_thread_scratch("../../..", ws)
    assert victim.read_text() == "keep"
    assert temp.is_dir()


def _fold(name: str) -> str:
    # what NTFS/APFS treat as the same name: case-insensitive, trailing dots and spaces dropped
    return name.lower().rstrip(". ")


@pytest.mark.parametrize("a,b", [("a", "a."), ("a", "A"), ("a", "a "), ("t::x", "t--x"), ("a b", "a_b")])
def test_threads_that_fold_alike_get_distinct_scratch_dirs(tmp_path, temp, a, b):
    ws = _ws(tmp_path)
    da, db = paths.resolve_scratch_dir(a, ws).name, paths.resolve_scratch_dir(b, ws).name
    assert _fold(da) != _fold(db)


def test_media_and_scratch_share_one_naming(temp):
    for tid in ["t1", "t1::sub::scout::0", "../x", "A."]:
        assert paths.resolve_scratch_dir(tid, Path(".")).name == media_store.thread_dir(tid)


def test_gc_sweep_never_deletes_through_a_symlinked_key_dir(tmp_path, temp):
    outside = tmp_path / "elsewhere"
    (outside / "precious").mkdir(parents=True)
    old = time.time() - 30 * 86400
    os.utime(outside / "precious", (old, old))
    (temp / "ziro").mkdir()
    try:
        (temp / "ziro" / "proj-deadbeef").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    sc.gc_sweep(ttl_days=7)
    assert (outside / "precious").is_dir()


def test_gc_sweep_still_removes_old_dirs_inside_the_root(tmp_path, temp):
    ws = _ws(tmp_path)
    d = paths.resolve_scratch_dir("t1", ws)
    d.mkdir(parents=True)
    old = time.time() - 30 * 86400
    os.utime(d, (old, old))
    assert sc.gc_sweep(ttl_days=7) == 1
    assert not d.exists()


def _old_dir_in(root: Path) -> Path:
    d = root / "work" / "old"
    d.mkdir(parents=True)
    old = time.time() - 30 * 86400
    os.utime(d, (old, old))
    return d


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_gc_sweep_ignores_a_ziro_root_another_user_linked(tmp_path, temp, monkeypatch):
    # a shared /tmp lets another user plant <temp>/ziro first, as a link to the victim's home
    victim = _old_dir_in(tmp_path / "home")
    try:
        (temp / "ziro").symlink_to(tmp_path / "home", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    owner = os.lstat(temp / "ziro").st_uid
    monkeypatch.setattr(os, "getuid", lambda: owner + 1)
    assert sc.gc_sweep(ttl_days=7) == 0
    assert victim.is_dir()


def test_gc_sweep_still_sweeps_a_ziro_root_you_linked_yourself(tmp_path, temp):
    old = _old_dir_in(tmp_path / "big-disk")
    try:
        (temp / "ziro").symlink_to(tmp_path / "big-disk", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert sc.gc_sweep(ttl_days=7) == 1
    assert not old.exists()


_DEVICES = {"con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(10))}


@pytest.mark.parametrize("tid", ["con.x", "NUL.tar.gz", "com1.log", "Lpt9.a", "aux."])
def test_thread_folders_never_take_a_windows_device_name(tmp_path, temp, tid, monkeypatch):
    # Windows opens "con.x-<hash>" as the console, whatever follows the first dot
    assert paths.thread_dirname(tid).split(".")[0].lower() not in _DEVICES
    # media written under the old name still reads: a key carries its own folder
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "media")
    key = f"{paths.sanitize_thread_id(tid)[:48]}-{'0' * 16}/{'a' * 64}.png"
    (tmp_path / "media" / key).parent.mkdir(parents=True)
    (tmp_path / "media" / key).write_bytes(b"png")
    assert media_store.get(key) == b"png"
