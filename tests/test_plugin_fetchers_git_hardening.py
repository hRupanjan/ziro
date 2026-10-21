"""PR 5 review fix batch 2: git runs in its own process group, redaction, askpass.

Offline: a fake ``git`` on ``PATH``.
"""

import os
import time

import pytest

from tests.plugin_fx import fake_bin, plugin_env  # noqa: F401


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_run_git_timeout_kills_the_grandchild(tmp_path, monkeypatch):
    from ziro.plugins import fetchers

    pidfile = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen(['sleep', '120'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(120)\n"
    )
    monkeypatch.setenv("PATH", f"{fake_bin(tmp_path / 'bin', 'git', script)}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(fetchers.subprocess.TimeoutExpired):
        fetchers.run_git(["status"], timeout=1.5)
    pid = int(pidfile.read_text())
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.1)
    assert not _alive(pid), "the grandchild survived the git timeout"


def test_kill_tree_is_shared():
    import inspect

    from ziro.core.proctree import kill_tree
    from ziro.hooks import cc
    from ziro.tools import shell

    assert shell._kill_tree is kill_tree
    assert "ziro.core.proctree import kill_tree" in inspect.getsource(cc.run_bounded)


@pytest.mark.parametrize(
    "text",
    ["https://ghp_SECRET123@example.com/r.git", "https://:ghp_SECRET123@example.com/r.git",
     "https://user:ghp_SECRET123@example.com/r.git", "ssh://deploy:ghp_SECRET123@host/r.git"],
)
def test_redact_hides_the_whole_userinfo(text):
    from ziro.plugins.fetchers import redact as _redact

    assert "SECRET123" not in _redact(f"fatal: unable to access '{text}': denied")


def test_describe_is_ascii_and_capped():
    import subprocess

    from ziro.plugins.fetchers import _describe

    exc = subprocess.CalledProcessError(128, "git", stderr="fatal: bad \x1b[31mRED\x1b[0m \x07 and ‮ text" + "z" * 900)
    msg = _describe(exc)
    assert msg.isascii() and "\x1b" not in msg and len(msg) <= 400


def test_git_env_neutralises_askpass(monkeypatch):
    from ziro.plugins.fetchers import git_env

    monkeypatch.setenv("GIT_ASKPASS", "/usr/bin/ask")
    assert git_env()["GIT_ASKPASS"] == ""
