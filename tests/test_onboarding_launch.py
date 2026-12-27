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
    for key in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


async def test_tui_flow_completes_with_trio(iso, monkeypatch):
    """Key present + last_user set + flavour pre-resolved + agent pre-resolved +
    no threads → zero screens; the completion callback fires immediately with
    the resolved quartet. (agent_flag pins the agent: this repo ships 3 enabled
    agents, so an unresolved agent would legitimately open the agent picker;
    flavour_flag likewise pins the flavour — 3 bundled flavours ship, so an
    unresolved flavour would legitimately open the flavour picker.)"""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding import users
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI

    users.touch_user("ribhu")
    state = build_initial_state(
        user_flag=None, agent_flag="default", thread_flag=None, flavour_flag="chat",
    )
    got: list = []
    app = ZiroTUI(flow_state=state,
                  on_flow_complete=lambda u, f, a, t: got.append((u, f, a, t)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
    assert got == [("ribhu", "chat", "default", None)]


async def test_tui_flow_pushes_user_picker_on_first_run(iso, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)


async def test_tui_down_arrow_moves_selection_on_user_picker(iso, monkeypatch):
    """Defect A1 (F28): Up/Down are dead on the launch-flow screens.

    ZiroTUI.check_action gated the priority suggest_move binding on
    ``isinstance(self.screen, ModalScreen)`` — but UserPickerScreen (like the
    other F28 screens) is a plain full ``Screen``, not a ``ModalScreen``. So
    with the picker pushed, check_action's "no modal" branch ran instead: it
    falls through to querying the base chat screen's CommandSuggestions/
    ChatInput (still mounted beneath the pushed screen), decides nothing should
    intercept, and returns True — which lets the app-level suggest_move action
    fire and scroll the (hidden) transcript instead of the key ever reaching
    the picker's focused OptionList. This must FAIL before the check_action fix
    (the highlighted index never changes) and pass after."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from textual.widgets import OptionList

    from ziro_cli.onboarding import users
    from ziro.state.fileio import atomic_write_json
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    # Two known users so the OptionList has more than one selectable row (the
    # "+ New user" row plus both), while last_user stays unset so the USER step
    # (and therefore the picker) is still presented by compute_steps.
    users.touch_user("alice")
    users.touch_user("bob")
    reg = users.load_registry()
    reg["last_user"] = None
    atomic_write_json(users.users_path(), reg)

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)
        ol = app.screen.query_one("#user-list", OptionList)
        before = ol.highlighted
        assert before is not None
        await pilot.press("down")
        await pilot.pause()
        assert ol.highlighted == before + 1, (
            "Down arrow did not move the picker's highlighted option — "
            "the priority app-level binding swallowed it (A1)."
        )


async def test_tui_ctrl_b_on_agent_picker_returns_to_thread_picker(iso, monkeypatch):
    """B2: pressing Ctrl+B on the AGENT picker returns to the THREAD picker that
    preceded it. flavour_flag="research" pre-resolves the FLAVOUR step (2
    agents, so the AGENT step still runs downstream) so THREAD is genuinely the
    first PRESENTED step (a thread recorded for the user, so compute_steps
    doesn't skip straight to AGENT); "+ New thread" then advances to AGENT —
    Ctrl+B there must pop back to the thread picker."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding import threads_index as ti, users
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import AgentPickerScreen, ThreadPickerScreen

    users.touch_user("ribhu")
    # flavour-core: threads_for/thread_count are flavour-scoped, so this thread
    # must carry the SAME flavour ("research") pinned by flavour_flag below, or
    # it would be filtered out and the THREAD step would be skipped entirely.
    ti.record_turn("u_default_aaaa0001", "ribhu", "default", "hi", flavour="research")
    state = build_initial_state(
        user_flag="ribhu", agent_flag=None, thread_flag=None, flavour_flag="research",
    )
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        await pilot.press("enter")  # "+ New thread" (highlighted default)
        await pilot.pause()
        assert isinstance(app.screen, AgentPickerScreen)
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)


async def test_tui_ctrl_b_on_thread_picker_returns_to_flavour_picker(iso, monkeypatch):
    """B4: FLAVOUR now precedes THREAD when both are presented — Ctrl+B on the
    THREAD picker must pop back to the FLAVOUR picker (not skip past it)."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding import threads_index as ti, users
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import FlavourPickerScreen, ThreadPickerScreen

    users.touch_user("ribhu")
    # flavour-core: threads_for/thread_count are flavour-scoped — this thread
    # must carry the flavour ("chat") that gets picked below (the alphabetically
    # first bundled flavour, highlighted by default), or the THREAD step would
    # be filtered to zero rows and skipped entirely.
    ti.record_turn("u_default_aaaa0001", "ribhu", "default", "hi", flavour="chat")
    state = build_initial_state(user_flag="ribhu", agent_flag=None, thread_flag=None)
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, FlavourPickerScreen)
        await pilot.press("enter")  # highlighted default = first flavour ("chat")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert isinstance(app.screen, FlavourPickerScreen)


async def test_tui_ctrl_b_on_first_step_is_silent_no_op(iso, monkeypatch):
    """B2: Ctrl+B on the very FIRST presented step (empty history) just
    re-presents the same step — no crash, no completion callback fired."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import UserPickerScreen

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    got: list = []
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: got.append((u, f, a, t)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)
    assert got == []  # flow never completed


def test_headless_requires_user_and_key(iso):
    """-p with no resolvable user (fresh HOME) errors cleanly, exit 1."""
    import os

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-m", "ziro_cli.main", "-p", "hi"],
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
        [sys.executable, "-m", "ziro_cli.cli.chat_once", "--message", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "--user" in proc.stderr or "OPENROUTER_API_KEY" in proc.stderr

    # With a user resolved, the missing key must be the fail-fast (key check).
    proc = subprocess.run(
        [sys.executable, "-m", "ziro_cli.cli.chat_once", "--user", "u", "--message", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "OPENROUTER_API_KEY" in proc.stderr


async def test_tui_flow_thread_picker_delete_purges_via_checkpointer(iso, monkeypatch):
    """The launch-time ThreadPickerScreen wires on_delete to the brief-open
    purge (ziro.memory.checkpointer.delete_thread, no live engine/session yet)
    — Del there still removes both the checkpoint (via a freshly-opened
    checkpointer) and the threads.json entry."""
    from contextlib import asynccontextmanager

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from textual.widgets import Button

    from ziro_cli.onboarding import threads_index as ti, users
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.info_modals import ConfirmModal
    from ziro_cli.tui.screens.pickers import ThreadPickerScreen

    users.touch_user("ribhu")
    # flavour-core: tag with the SAME flavour pinned by flavour_flag below, or
    # threads_for's flavour filter would drop this thread and skip THREAD.
    ti.record_turn("u_default_aaaa0001", "ribhu", "default", "hi", flavour="chat")

    class _StubCheckpointer:
        def __init__(self) -> None:
            self.deleted: list[str] = []

        async def adelete_thread(self, thread_id: str) -> None:
            self.deleted.append(thread_id)

    stub = _StubCheckpointer()

    import ziro.memory.checkpointer as cp_mod

    @asynccontextmanager
    async def fake_get_checkpointer():
        yield stub

    monkeypatch.setattr(cp_mod, "get_checkpointer", fake_get_checkpointer)

    # flavour_flag pins the flavour so THREAD is the first PRESENTED step —
    # this test is about the thread-delete wiring, not the flavour step.
    state = build_initial_state(
        user_flag="ribhu", agent_flag=None, thread_flag=None, flavour_flag="chat",
    )
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, f, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        await pilot.press("down")  # past "+ New thread" onto the recorded row
        await pilot.pause()
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.screen.query_one("#confirm-delete", Button).focus()
        await pilot.pause()
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

    assert stub.deleted == ["u_default_aaaa0001"]
    assert "u_default_aaaa0001" not in ti.load_index()


async def test_tui_flow_presents_flavour_picker_and_completes_quartet(iso, monkeypatch):
    """B4: a fresh user with no flavour resolved (3 bundled flavours ship) →
    FlavourPickerScreen is presented; picking one folds through to
    on_flow_complete's (user, flavour, agent, thread) quartet."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from ziro_cli.onboarding import users
    from ziro_cli.onboarding.flow import build_initial_state
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.pickers import FlavourPickerScreen

    users.touch_user("ribhu")
    state = build_initial_state(user_flag=None, agent_flag="default", thread_flag=None)
    got: list = []
    app = ZiroTUI(flow_state=state,
                  on_flow_complete=lambda u, f, a, t: got.append((u, f, a, t)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, FlavourPickerScreen)
        await pilot.press("enter")  # highlighted default = first flavour ("chat")
        await pilot.pause()
    assert got == [("ribhu", "chat", "default", None)]


def test_onboarding_imports_are_torch_and_config_free():
    code = (
        "import os, sys, tempfile\n"
        "os.environ['ZIRO_HOME'] = tempfile.mkdtemp()\n"
        "os.environ['ZIRO_WORKSPACE'] = tempfile.mkdtemp()\n"
        "from ziro_cli.onboarding.flow import build_initial_state, finalize\n"
        "import ziro_cli.tui.screens.wizard, ziro_cli.tui.screens.pickers\n"
        "import ziro_cli.tui.app\n"
        "s = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)\n"
        "s.user_id = 'u'\n"
        "finalize(s)  # flow completion itself must also stay config-free\n"
        "bad = [m for m in ('torch', 'ziro.core.config') if m in sys.modules]\n"
        "sys.exit(1 if bad else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"onboarding pulled forbidden modules:\n{proc.stderr[:800]}"
