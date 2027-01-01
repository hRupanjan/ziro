"""#234: the Windows file lock waits instead of giving up after ten seconds and writing unlocked."""
from __future__ import annotations

import errno
import os
import subprocess
import sys
import textwrap
import time
from types import SimpleNamespace

import pytest

from ziro.plugins import installer
from ziro.state import fileio


class _Locking:
    """Stands in for ``msvcrt.locking``: raises each of ``errors`` once, then succeeds."""

    def __init__(self, *errors: int) -> None:
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, fd: int, mode: int, nbytes: int) -> None:
        self.calls += 1
        if self.errors:
            code = self.errors.pop(0)
            raise OSError(code, os.strerror(code))


def test_contention_retried_until_acquired():
    locking = _Locking(errno.EDEADLK, errno.EACCES, errno.EDEADLK)
    fileio._lock_windows(0, locking, 1)
    assert locking.calls == 4


def test_non_contention_error_not_retried():
    locking = _Locking(errno.EINVAL, errno.EINVAL)
    with pytest.raises(OSError) as raised:
        fileio._lock_windows(0, locking, 1)
    assert raised.value.errno == errno.EINVAL and locking.calls == 1


def test_lasting_access_denied_is_not_waited_on_for_ever(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(fileio.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(fileio.time, "sleep", lambda s: now.__setitem__(0, now[0] + 20))
    locking = _Locking(*[errno.EACCES] * 100)
    with pytest.raises(OSError):
        fileio._lock_windows(0, locking, 1)
    assert locking.calls == 5  # 0, 20, 40, 60 and then past the 60 s limit


@pytest.fixture()
def fake_windows(monkeypatch) -> _Locking:
    locking = _Locking(errno.EDEADLK, errno.EDEADLK)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_LOCK=1))
    return locking


def test_file_lock_holds_the_lock_before_the_write(monkeypatch, tmp_path, fake_windows):
    monkeypatch.setattr(fileio, "sys", SimpleNamespace(platform="win32"))
    with fileio.file_lock(tmp_path / "f"):
        assert fake_windows.calls == 3


def test_plugin_ledger_lock_waits_too(monkeypatch, tmp_path, fake_windows):
    monkeypatch.setattr(installer, "sys", SimpleNamespace(platform="win32"))
    fd = os.open(tmp_path / "installed.json.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        installer._lock_fd(fd)
        assert fake_windows.calls == 3
    finally:
        os.close(fd)


@pytest.mark.skipif(os.name != "nt", reason="msvcrt locking")
def test_second_process_waits_past_ten_seconds(tmp_path):
    code = textwrap.dedent("""
        import sys, time
        from pathlib import Path
        from ziro.state.fileio import file_lock
        with file_lock(Path(sys.argv[1])):
            print("held", flush=True)
            time.sleep(12)
    """)
    path = tmp_path / "f"
    holder = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        started = time.monotonic()
        with fileio.file_lock(path):
            assert time.monotonic() - started > 11
    finally:
        holder.wait(timeout=30)
