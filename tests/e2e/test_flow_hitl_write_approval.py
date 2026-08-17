"""HITL write-approval flow e2e: the F06 interrupt -> ApprovalModal -> resume path driven
through the real TUI in BOTH directions. Approve (bare Enter, `allow` is focused on mount)
lands the file; deny (Escape) leaves no file and a readable `was not approved` transcript,
and the turn still completes. This is the e2e guard for the GraphBubbleUp re-raise gotcha.

`--flavour chat --agent default` -- the only agent whose fs_write is ask-gated, so the modal
actually appears (coder/writer allow writes outright and would never prompt).

Opt-in, self-skipping, LOCAL-ONLY (see conftest.py). Real model turns: slow, token-spending.
Run deliberately:  uv run pytest tests/e2e/test_flow_hitl_write_approval.py -v
"""
from __future__ import annotations

import uuid

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    assert_movement,
    fetch_observations,
    poll_file,
    requires_langfuse,
    requires_shelluse,
)


@requires_shelluse
@requires_langfuse
def test_write_approval_modal_approve_then_deny(ziro_iso, ws):
    tui = ziro_iso(agent="default", flavour="chat")
    t1, t2 = uuid.uuid4().hex[:10], uuid.uuid4().hex[:10]

    # Approve path: modal up -> Enter (default focus is `allow`) -> file lands on disk.
    tui.submit(f"Create the file note.txt containing exactly {t1} and nothing else.")
    tui.wait_text("tool_permission: action required")
    tui.wait_text("Approve tool call: fs_write:write_file")
    tui.press("Enter")
    poll_file(ws / "note.txt", contains=[t1])
    tui.wait_turn_done()
    tui.assert_clean()

    # Deny path: modal up -> Esc -> refusal line, NO file, turn still completes cleanly.
    tui.submit(f"Create the file secret.txt containing exactly {t2}.")
    tui.wait_text("tool_permission: action required")
    tui.press("Escape")
    tui.wait_text("was not approved")
    poll_file(ws / "secret.txt", absent=True, timeout_s=10)
    tui.wait_turn_done()
    tui.assert_clean()

    # Layer 3: langfuse movement over the two turns (warn-only on generation shortfall).
    tui.settle()
    assert_movement(fetch_observations(tui.thread, 2), tui.thread, turns=2)
