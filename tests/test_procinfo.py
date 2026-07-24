"""psutil-backed process liveness + identity (PID-reuse guard). See
docs/superpowers/plans/2026-07-24-durable-background-shells.md (Task 1)."""

from __future__ import annotations

import subprocess
import sys
import time

from ziro.tools.procinfo import is_alive, kill_tree, proc_identity


def _spawn_sleeper() -> subprocess.Popen:
    # A short-lived child that stays alive long enough to probe. Python so it is
    # cross-platform (no reliance on `sleep`/`timeout`).
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])


def test_proc_identity_and_liveness():
    p = _spawn_sleeper()
    try:
        ident = proc_identity(p.pid)
        assert ident is not None
        assert "create_time" in ident and "cmdline" in ident
        assert is_alive(p.pid) is True
        assert is_alive(p.pid, ident) is True  # identity matches
    finally:
        kill_tree(p.pid)
        p.wait(timeout=5)


def test_dead_pid_is_not_alive():
    p = _spawn_sleeper()
    pid = p.pid
    ident = proc_identity(pid)
    kill_tree(pid)
    p.wait(timeout=5)
    # Give the OS a moment to reap.
    for _ in range(20):
        if not is_alive(pid):
            break
        time.sleep(0.1)
    assert is_alive(pid) is False
    assert is_alive(pid, ident) is False


def test_identity_mismatch_blocks_reuse():
    """A live pid whose stored create_time doesn't match is treated as reused —
    the PID-reuse guard that stops a recovered kill hitting the wrong process."""
    p = _spawn_sleeper()
    try:
        ident = proc_identity(p.pid)
        assert ident is not None
        stale = dict(ident, create_time=ident["create_time"] + 9999.0)
        assert is_alive(p.pid, stale) is False  # mismatch ⇒ not the same process
    finally:
        kill_tree(p.pid)
        p.wait(timeout=5)


def test_proc_identity_none_for_bogus_pid():
    assert proc_identity(2_000_000_000) is None
    assert is_alive(2_000_000_000) is False


def test_shell_config_persistence_defaults():
    from ziro.tools.shell_models import ShellConfig

    c = ShellConfig()
    assert c.persist_background is False
    assert c.bg_shell_ttl_hours == 24
