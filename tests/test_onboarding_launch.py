"""F28 — launch flow wiring: TUI flow completion, headless contracts, guards."""
from __future__ import annotations

import subprocess
import sys

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


async def test_tui_flow_completes_with_trio(iso, monkeypatch):
    """Key present + last_user set + agent pre-resolved + no threads → zero
    screens; the completion callback fires immediately with the resolved trio.
    (agent_flag pins the agent: this repo ships 3 enabled agents, so an
    unresolved agent would legitimately open the agent picker.)"""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from app.onboarding import users
    from app.onboarding.flow import build_initial_state
    from app.tui.app import ZiroTUI

    users.touch_user("ribhu")
    state = build_initial_state(user_flag=None, agent_flag="default", thread_flag=None)
    got: list = []
    app = ZiroTUI(flow_state=state,
                  on_flow_complete=lambda u, a, t: got.append((u, a, t)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
    assert got == [("ribhu", "default", None)]


async def test_tui_flow_pushes_user_picker_on_first_run(iso, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from app.onboarding.flow import build_initial_state
    from app.tui.app import ZiroTUI
    from app.tui.screens.pickers import UserPickerScreen

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)


def test_headless_requires_user_and_key(iso):
    """-p with no resolvable user (fresh HOME) errors cleanly, exit 1."""
    import os

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-m", "app.main", "-p", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "--user" in proc.stderr or "OPENROUTER_API_KEY" in proc.stderr


def test_chat_once_requires_user_and_key(iso):
    """chat_once (ziro-once) shares the -p headless contract: fresh HOME with no
    resolvable user errors cleanly; a user but no key errors cleanly — exit 1,
    clean stderr, no wizard (and no raw traceback from a half-built engine)."""
    import os

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli.chat_once", "--message", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "--user" in proc.stderr or "OPENROUTER_API_KEY" in proc.stderr

    # With a user resolved, the missing key must be the fail-fast (key check).
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli.chat_once", "--user", "u", "--message", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "OPENROUTER_API_KEY" in proc.stderr


def test_onboarding_imports_are_torch_and_config_free():
    code = (
        "import os, sys, tempfile\n"
        "os.environ['ZIRO_HOME'] = tempfile.mkdtemp()\n"
        "os.environ['ZIRO_WORKSPACE'] = tempfile.mkdtemp()\n"
        "from app.onboarding.flow import build_initial_state, finalize\n"
        "import app.tui.screens.wizard, app.tui.screens.pickers\n"
        "import app.tui.app\n"
        "s = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)\n"
        "s.user_id = 'u'\n"
        "finalize(s)  # flow completion itself must also stay config-free\n"
        "bad = [m for m in ('torch', 'app.core.config') if m in sys.modules]\n"
        "sys.exit(1 if bad else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"onboarding pulled forbidden modules:\n{proc.stderr[:800]}"
