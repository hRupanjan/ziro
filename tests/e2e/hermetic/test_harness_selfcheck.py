"""The harness catches what it promises to catch (no ziro involved)."""
from __future__ import annotations

import subprocess
import sys

import pytest

from tests.e2e.hermetic.harness import Sandbox, poll


def test_a_daemonised_descendant_is_found_reaped_and_reported(sandbox: Sandbox):
    # a grandchild in its own session, as a plugin MCP server or monitor might leave behind
    code = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'], start_new_session=True)"
    subprocess.run([sys.executable, "-c", code], env=sandbox.env(), check=True)
    poll(lambda: bool(sandbox.leftovers()), "the orphan to show up", timeout_s=10)
    survivors = sandbox.reap(grace_s=0.3)
    assert survivors and "sleep(60)" in survivors[0]
    poll(lambda: not sandbox.leftovers(), "the orphan to be killed", timeout_s=10)


def test_a_clean_sandbox_has_no_survivors(sandbox: Sandbox):
    subprocess.run([sys.executable, "-c", "pass"], env=sandbox.env(), check=True)
    assert sandbox.reap(grace_s=0.3) == []


def test_the_child_env_is_an_allowlist(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SOME_REAL_SECRET_TOKEN", "do-not-leak")
    monkeypatch.setenv("OPENROUTER_API_KEY", "real-looking-key")
    env = sandbox.env()
    assert "SOME_REAL_SECRET_TOKEN" not in env
    assert env["OPENROUTER_API_KEY"] == "unused"
    assert env["OPENAI_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["HOME"] == str(sandbox.home) and env["ZIRO_HOME"] == str(sandbox.ziro_home)
    assert not any("do-not-leak" in v or "real-looking-key" in v for v in env.values())
