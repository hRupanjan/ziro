"""#223: the scratch root is per-user and private. A shared ``<temp>/ziro`` let whoever made
it first read every user's scratch and plant folders or links that redirect their writes."""
import os
import stat
import sys
from pathlib import Path

import pytest

import ziro.fs.scratch as sc
from ziro.core import paths

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership and modes")


@pytest.fixture
def temp(tmp_path: Path, monkeypatch) -> Path:
    t = tmp_path / "temp"
    t.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(t))
    monkeypatch.setattr(paths, "_SCRATCH_FALLBACK", {})
    return t


def _mode(p: Path) -> int:
    return stat.S_IMODE(os.lstat(p).st_mode)


def _ours(root: Path, temp: Path) -> bool:
    return root.parent == temp and root.name.startswith(f"ziro-{os.getuid()}")


@posix
def test_scratch_root_is_per_user_and_private(temp):
    old = os.umask(0o002)  # the umask that made the shared root 0o775
    try:
        d = paths.resolve_scratch_dir("t1", temp)
        d.mkdir(parents=True, exist_ok=True)
        root = paths.scratch_root()
    finally:
        os.umask(old)
    assert root == temp / f"ziro-{os.getuid()}"
    assert _mode(root) == 0o700
    assert _mode(d) & 0o077 == 0 and _mode(d.parent) & 0o077 == 0


@posix
def test_a_root_another_user_made_first_is_never_used(temp, monkeypatch):
    planted = temp / f"ziro-{os.getuid()}"
    planted.mkdir(mode=0o700)
    (planted / "decoy").mkdir()
    real_lstat = os.lstat

    class _Foreign:
        def __init__(self, st: os.stat_result):
            self.st_mode, self.st_uid = st.st_mode, st.st_uid + 1

    def lstat(p, *a, **kw):
        st = real_lstat(p, *a, **kw)
        return _Foreign(st) if Path(p) == planted else st

    monkeypatch.setattr(os, "lstat", lstat)
    root = paths.scratch_root()
    assert root != planted and _ours(root, temp)
    assert _mode(root) == 0o700
    assert (planted / "decoy").is_dir()  # another user's folder is never chmodded or deleted
    assert paths.scratch_root() == root  # one fallback per process, not one per call


@posix
def test_a_group_readable_root_is_never_used(temp):
    loose = temp / f"ziro-{os.getuid()}"
    loose.mkdir()
    os.chmod(loose, 0o775)
    root = paths.scratch_root()
    assert root != loose and _ours(root, temp)
    assert _mode(loose) == 0o775  # refused, not chmodded



@posix
def test_racing_first_calls_agree_on_one_fallback(temp, monkeypatch):
    # the launch sweep thread and a tool call can both miss the cache: scratch must not move
    loose = temp / f"ziro-{os.getuid()}"
    loose.mkdir()
    os.chmod(loose, 0o775)
    real_mkdtemp = paths.tempfile.mkdtemp
    inner: list[Path] = []
    calls: list[int] = []

    def mkdtemp(*a, **kw):
        made = real_mkdtemp(*a, **kw)
        calls.append(1)
        if len(calls) == 1:
            inner.append(paths.scratch_root())  # the other thread finishes first
        return made

    monkeypatch.setattr(paths.tempfile, "mkdtemp", mkdtemp)
    assert paths.scratch_root() == inner[0] == paths.scratch_root()

@posix
def test_a_symlinked_root_is_never_used(tmp_path, temp):
    target = tmp_path / "home"
    target.mkdir(mode=0o700)
    try:
        (temp / f"ziro-{os.getuid()}").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    root = paths.scratch_root()
    assert not root.is_symlink() and _ours(root, temp)
    d = paths.resolve_scratch_dir("t1", temp)
    d.mkdir(parents=True, exist_ok=True)
    assert not any(target.iterdir())  # nothing redirected into the link's target


@posix
def test_the_sweep_never_enters_the_old_shared_root(temp):
    import time

    old = temp / "ziro" / "work" / "t"
    old.mkdir(parents=True)
    t = time.time() - 30 * 86400
    os.utime(old, (t, t))
    sc.gc_sweep(ttl_days=7)
    assert old.is_dir()  # it may be another user's; the OS temp cleaner ages it out


def test_windows_keeps_the_per_user_temp_folder(temp, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert paths.scratch_root() == temp / "ziro"
    assert (temp / "ziro").is_dir()


# --- the doctor names a squatted root (#238) --------------------------------------------------------


def _doctor_root_issues(temp: Path) -> list:
    from ziro.config_doctor import run_doctor

    return [i for i in run_doctor().issues if i.file.startswith(str(temp))]


@posix
def test_doctor_reports_squatted_root(temp):
    root = temp / f"ziro-{os.getuid()}"
    root.mkdir()
    root.chmod(0o755)
    (issue,) = _doctor_root_issues(temp)
    assert issue.file == str(root) and issue.severity == "warning"
    assert "temporary private folder" in issue.effect
    assert _mode(root) == 0o755 and list(temp.iterdir()) == [root]  # reported, never changed


@posix
def test_doctor_creates_nothing_and_accepts_a_private_root(temp):
    assert _doctor_root_issues(temp) == [] and list(temp.iterdir()) == []
    (temp / f"ziro-{os.getuid()}").mkdir(mode=0o700)
    assert _doctor_root_issues(temp) == []
