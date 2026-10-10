"""TUI pilot tests for Modes: the PLAN_APPROVAL interrupt (Task 5) and the
Shift+Tab mode cycle + footer badge (Task 8).

Mirrors ``test_approval_modal`` / ``test_question_modal`` in
tests/test_tui_snapshots.py: raise a PLAN_APPROVAL interrupt via
``app._approve(req)``, assert a ``PlanApprovalModal`` is pushed and shows the
plan text, then simulate pressing Approve and assert the returned
``InterruptResponse.action == "approve"``.
"""
from __future__ import annotations

from textual.binding import Binding

from ziro.modes.models import ModesConfig

from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.widgets import StatusFooter

from tests.test_tui import _FakeRunner
from tests.test_tui_snapshots import _SnapRunner, snap_app_factory  # deterministic fake runner


async def test_plan_approval_modal_shows_plan_and_approve_returns_action():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.tui.modals import PlanApprovalModal

    app = snap_app_factory(_SnapRunner())
    async with app.run_test(size=(100, 30)) as pilot:
        req = InterruptRequest(
            kind=InterruptKind.PLAN_APPROVAL,
            reason="Approve plan before execution",
            payload={"plan": "1. Read the file\n2. Fix the bug"},
            options=["approve", "reject"],
            default_action="reject",
        )
        worker = pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            if isinstance(pilot.app.screen, PlanApprovalModal):
                break
            await pilot.pause()
        assert isinstance(pilot.app.screen, PlanApprovalModal)
        await pilot.pause()  # let the modal's layout pass complete before clicking

        modal = pilot.app.screen
        assert "Read the file" in modal.plan

        await pilot.click("#opt-approve")
        result = await worker.wait()
        assert result.action == "approve"


async def test_plan_approval_modal_reject_button():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.tui.modals import PlanApprovalModal

    app = snap_app_factory(_SnapRunner())
    async with app.run_test(size=(100, 30)) as pilot:
        req = InterruptRequest(
            kind=InterruptKind.PLAN_APPROVAL,
            reason="Approve plan before execution",
            payload={"plan": "do the thing"},
            options=["approve", "reject"],
            default_action="reject",
        )
        worker = pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            if isinstance(pilot.app.screen, PlanApprovalModal):
                break
            await pilot.pause()
        await pilot.pause()  # let the modal's layout pass complete before clicking

        await pilot.click("#opt-reject")
        result = await worker.wait()
        assert result.action == "reject"


# ---------------------------------------------------------------------------
# Task 8: Shift+Tab mode cycle + footer badge
# ---------------------------------------------------------------------------


def test_shift_tab_binding_registered():
    """Both spellings some terminals send for Shift+Tab reach ``cycle_mode``."""
    keys = {b.key: b.action for b in ZiroTUI.BINDINGS if isinstance(b, Binding)}
    assert keys.get("shift+tab") == "cycle_mode"
    assert keys.get("backtab") == "cycle_mode"


async def test_cycle_mode_advances_over_agent_list_and_repaints():
    """Shift+Tab (via ``action_cycle_mode``) cycles the default agent's 4 modes
    in declaration order and wraps — mirroring ``ModesConfig.next_name``."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.store.mode == "normal"
        for expected in ("plan", "auto", "ask", "normal"):
            app.action_cycle_mode()
            await pilot.pause()
            assert app.store.mode == expected
            assert app.runner.mode == expected  # the runner's live mode advanced too


async def test_footer_badge_shown_for_plan_hidden_for_normal():
    """The badge sits LEFT of 'agent:' for a mode with a badge_color (plan/steel);
    a plain passthrough mode (normal) shows no badge at all — the footer looks
    exactly like an agent with no modes."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(StatusFooter)
        assert footer.last_text.startswith("agent:")  # normal: no badge prefix
        assert "PLAN" not in footer.last_text

        app.action_cycle_mode()  # normal -> plan
        await pilot.pause()
        assert "\\[PLAN]" in footer.last_text
        assert footer.last_text.index("PLAN") < footer.last_text.index("agent:")


async def test_mode_command_switches_and_repaints_badge():
    """Task 9: /mode <name> falls through to the shared CommandRegistry handler
    (no bespoke TUI branch needed — TurnRunner/ChatSession duck-type
    identically for set_mode/modes_config), but that fall-through path must
    still repaint the footer badge — the bug the review caught: _mode()'s
    synchronous session.set_mode() call has no pending_coro to trigger a
    _switch, so _run_registry_command must post ModeChanged itself."""
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(StatusFooter)
        assert footer.last_text.startswith("agent:")  # normal: no badge yet

        handled = await app._handle_command("/mode plan")
        await pilot.pause()
        assert handled is True
        assert app.store.mode == "plan"
        assert app.runner.mode == "plan"
        assert "\\[PLAN]" in footer.last_text  # badge repainted, not stale


async def test_exit_plan_mode_tool_end_repaints_badge():
    """Plan approval: ``exit_plan_mode`` persists plan→exec_mode (here ``ask``) by
    writing the thread's mode directly, bypassing ``runner.mode`` and posting no
    ``ModeChanged`` — so without this fix the badge stays stale on ``[PLAN]``
    through the whole execution phase. The tool's ``tool_end`` stream event (on
    the UI thread, after the mode was persisted) must re-sync + repaint."""
    from ziro.io.turn_stream import StreamEvent

    runner = _FakeRunner()
    runner.mode = "plan"
    runner.stored_mode = "ask"  # what the thread holds after approval
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Start with the stale plan badge painted (as it would be mid-turn).
        app.store.mode = "plan"
        app.store.mode_badge, app.store.mode_color = app._mode_badge_color()
        await pilot.pause()
        footer = app.query_one(StatusFooter)
        assert "\\[PLAN]" in footer.last_text

        # The exit_plan_mode result surfaces as a tool_end event.
        app._dispatch_stream_event(
            StreamEvent(kind="tool_end", name="exit_plan_mode", status="ok")
        )
        await pilot.pause()

        assert app.store.mode == "ask"
        assert app.runner.mode == "ask"
        assert "\\[ASK]" in footer.last_text
        assert "PLAN" not in footer.last_text


async def test_tool_end_self_heals_stale_mode_badge():
    """The badge self-heals on ANY tool_end (not just ``exit_plan_mode``): if the
    thread's persisted mode drifted from ``runner.mode`` — e.g. ``exit_plan_mode``
    transitioned it but its own tool_end repaint was missed — the next tool's
    tool_end re-syncs and repaints. ``sync_mode_from_thread`` self-gates, so a
    tool_end with NO drift is a no-op (see ``test_tool_end_no_drift_is_noop``)."""
    from ziro.io.turn_stream import StreamEvent

    runner = _FakeRunner()
    runner.mode = "plan"
    runner.stored_mode = "ask"  # thread drifted to ask; badge still shows plan
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.store.mode = "plan"
        app.store.mode_badge, app.store.mode_color = app._mode_badge_color()
        await pilot.pause()

        app._dispatch_stream_event(
            StreamEvent(kind="tool_end", name="read_file", status="ok")
        )
        await pilot.pause()

        assert app.store.mode == "ask"
        assert app.runner.mode == "ask"


async def test_tool_end_no_drift_is_noop():
    """A tool_end with the badge already matching the thread's mode must not
    repaint — ``sync_mode_from_thread`` returns False (no drift), so no
    ``ModeChanged`` fires and the badge is left exactly as it was."""
    from ziro.io.turn_stream import StreamEvent

    runner = _FakeRunner()
    runner.mode = "ask"
    runner.stored_mode = "ask"  # no drift
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._dispatch_stream_event(
            StreamEvent(kind="tool_end", name="read_file", status="ok")
        )
        await pilot.pause()
        assert app.runner.mode == "ask"


async def test_mode_free_agent_shift_tab_is_noop():
    """An agent with no (or disabled) modes_config: Shift+Tab never changes the
    mode and the badge never appears — mirrors ``runner.cycle_mode()``'s no-op."""
    runner = _FakeRunner(modes_config=ModesConfig(enabled=False))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.store.mode == "normal"
        footer = app.query_one(StatusFooter)
        assert footer.last_text.startswith("agent:")

        app.action_cycle_mode()
        await pilot.pause()
        assert app.store.mode == "normal"
        assert runner.mode == "normal"
        assert footer.last_text.startswith("agent:")
