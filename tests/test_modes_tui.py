"""TUI pilot test for the PLAN_APPROVAL interrupt (Task 5 of Modes).

Mirrors ``test_approval_modal`` / ``test_question_modal`` in
tests/test_tui_snapshots.py: raise a PLAN_APPROVAL interrupt via
``app._approve(req)``, assert a ``PlanApprovalModal`` is pushed and shows the
plan text, then simulate pressing Approve and assert the returned
``InterruptResponse.action == "approve"``.
"""
from __future__ import annotations

from tests.test_tui_snapshots import _SnapRunner, snap_app_factory  # deterministic fake runner


async def test_plan_approval_modal_shows_plan_and_approve_returns_action():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from app.tui.modals import PlanApprovalModal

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
    from app.tui.modals import PlanApprovalModal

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
