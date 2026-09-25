"""HITL write-approval flow e2e: the F06 interrupt -> ApprovalModal -> resume path driven
through the real TUI in BOTH directions. Deny (Escape) leaves no file and a readable
`was not approved` transcript; approve (bare Enter, `allow` is focused on mount) lands the
file. Both turns still complete. This is the e2e guard for the GraphBubbleUp re-raise gotcha.

`--flavour chat --agent default` -- the only agent whose fs_write is ask-gated, so the modal
actually appears (coder/writer allow writes outright and would never prompt).

DENY BEFORE APPROVE, on purpose: a plain "allow" records a THREAD-SCOPED grant for the tool's
qualified name (default agent's remember_default_scope: thread; graph/nodes.py), so once you
approve fs_write:write_file every later write in the same thread skips the prompt. Deny records
no grant. Approving first would therefore make the second (deny) turn write ungated and hang
the modal wait. Denying first leaves the gate intact for the approve turn that follows.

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

# The modal appears only AFTER the model's cold tool-discovery (search_tools + load_tools,
# which pays the first-call embedding warm), so the wait for it needs more than one TURN_MS.
MODAL_MS = "180000"


@requires_shelluse
@requires_langfuse
def test_write_approval_modal_deny_then_approve(ziro_iso, ws):
    tui = ziro_iso(agent="default", flavour="chat")
    t1, t2 = uuid.uuid4().hex[:10], uuid.uuid4().hex[:10]

    # Deny path (FIRST -- leaves no grant): modal up -> Esc -> refusal line, NO file on disk,
    # turn still completes cleanly. Steer to the file tool so the gated call is fs_write.
    tui.submit(f"Use your file-writing tool to create secret.txt containing exactly {t1}.")
    tui.wait_text("tool_permission: action required", MODAL_MS)
    tui.press("Escape")
    tui.wait_text("was not approved")
    poll_file(ws / "secret.txt", absent=True, timeout_s=10)
    tui.wait_turn_done()
    tui.assert_clean()

    # Approve path (SECOND -- deny recorded no grant, so it still prompts): modal up ->
    # Enter (default focus is `allow`) -> file lands on disk.
    tui.submit(f"Use your file-writing tool to create note.txt containing exactly {t2} and nothing else.")
    tui.wait_text("tool_permission: action required", MODAL_MS)
    tui.wait_text("Approve tool call: fs_write:write_file")
    tui.press("Enter")
    poll_file(ws / "note.txt", contains=[t2])
    tui.wait_turn_done()
    tui.assert_clean()

    # Layer 3: langfuse movement over the two turns (warn-only on generation shortfall).
    tui.settle()
    assert_movement(fetch_observations(tui.thread, 2), tui.thread, turns=2)
