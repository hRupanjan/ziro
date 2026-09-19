"""Layer 1: drive the REAL ziro TUI per golden over shell-use.

Exercises the true user path including permission gating (which the -p eval
path auto-denies). Emits a manifest of thread ids + HITL/snapshot outcomes for
the offline scorer (Layer 2) to consume."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

# Ruling 1: under `python -m tests.evals.tui_driver`, sys.path[0] is the repo
# root, NOT tests/evals/; the bare sibling import below needs this inserted first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from goldens import load_goldens  # type: ignore[import-not-found]  # noqa: E402 -- sibling module, on sys.path via sys.path.insert above

_SESSION = "eval"
_MANIFEST = Path(__file__).with_name(".tui_run.json")

# Anchors confirmed via Step 1 probe (golden 38, --mode ask).
# Source: e2e harness (tests/e2e/harness.py) which drives the same TUI.
#   "Enter to send"  -- input-area hint in idle state; disappears when busy
#                       (busy shows "Ctrl+S to stop" instead); reappears on done.
#   "tool_permission: action required" -- ApprovalModal header line.
# Override via env if the TUI version ships different strings.
_READY = os.getenv("ZIRO_EVAL_READY_ANCHOR", "Enter to send")
_DONE = os.getenv("ZIRO_EVAL_DONE_ANCHOR", _READY)
_ASK = os.getenv("ZIRO_EVAL_ASK_ANCHOR", "tool_permission: action required")
_TIMEOUT_MS = str(int(float(os.getenv("ZIRO_EVAL_TURN_TIMEOUT", "120")) * 1000))

# Ruling 3: approve/deny keys are env-overridable.
# "Enter" activates the focused "allow" button (default focus on ApprovalModal mount).
# "Escape" dismisses the modal (deny path).
_APPROVE_KEY = os.getenv("ZIRO_EVAL_APPROVE_KEY", "Enter")
_DENY_KEY = os.getenv("ZIRO_EVAL_DENY_KEY", "Escape")
# --flavour bypasses the flavour picker shown to any new user (>=2 flavours).
# "chat" is the general-purpose flavour; the HITL golden (golden 38) needs
# the default agent's ask-gated fs_write, which is present in every flavour.
_FLAVOUR = os.getenv("ZIRO_EVAL_FLAVOUR", "chat")


def _su(*args: str, check: bool = True) -> int:
    return subprocess.run(
        ["shell-use", "--session", _SESSION, *args], check=check
    ).returncode


def _turns_of(g: dict) -> list[dict]:
    turns = g.get("turns")
    if turns is not None:
        return turns
    return [{"input": g["input"], "hitl": g.get("hitl"), "snapshot": g.get("snapshot")}]


def _drive_turn(turn: dict) -> dict:
    row: dict = {"hitl_seen": False, "hitl_ok": True, "snapshot_ok": None, "status": "ok"}
    _su("wait", "text", _READY, "--timeout", _TIMEOUT_MS)
    _su("submit", turn["input"])
    for step in turn.get("hitl") or []:
        if _su("wait", "text", _ASK, "--timeout", _TIMEOUT_MS, check=False) != 0:
            row["hitl_seen"] = False
            row["hitl_ok"] = False
            break
        row["hitl_seen"] = True
        key = _APPROVE_KEY if step.get("action") == "approve" else _DENY_KEY
        _su("press", key)
    if _su("wait", "text", _DONE, "--timeout", _TIMEOUT_MS, check=False) != 0:
        row["status"] = "error"
    snap = turn.get("snapshot")
    if snap and sys.platform.startswith("linux"):
        row["snapshot_ok"] = _su("expect", "snapshot", snap, check=False) == 0
    return row


def _drive_one(i: int, g: dict) -> dict:
    tid = uuid.uuid4().hex
    row: dict = {"golden_id": i, "thread_id": tid, "status": "ok", "turns": []}
    turns = _turns_of(g)
    try:
        # Drop any stale session from a previous run or a failed close.
        # The e2e harness does the same before each launch (ZiroTUI.start).
        _su("close", check=False)
        # Ruling 2: --mode ask guarantees fs_write calls gate on the HITL modal.
        # --flavour bypasses the picker for new users (see _FLAVOUR comment above).
        _su(
            "run", "uv", "run", "ziro",
            "--thread", tid,
            "--user", "deepeval",
            "--agent", "default",
            "--mode", "ask",
            "--flavour", _FLAVOUR,
        )
        for j, turn in enumerate(turns):
            tr = _drive_turn(turn)
            tr["index"] = j
            row["turns"].append(tr)
            if tr["status"] == "error":
                row["status"] = "error"
                for k in range(j + 1, len(turns)):
                    row["turns"].append({"index": k, "status": "skipped"})
                break
    except Exception as exc:  # noqa: BLE001 -- a wedged case is a named error, not a crash
        row["status"] = "error"
        row["reason"] = str(exc)
        done = len(row["turns"])
        for k in range(done, len(turns)):
            row["turns"].append({"index": k, "status": "skipped"})
    finally:
        _su("close", check=False)
    return row


def run_goldens(goldens: list[dict]) -> list[dict]:
    return [_drive_one(i, g) for i, g in enumerate(goldens)]


def main() -> None:
    rows = run_goldens(load_goldens())
    _MANIFEST.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    ok = sum(r["status"] == "ok" for r in rows)
    print(f"driver: {ok}/{len(rows)} conversations completed; manifest -> {_MANIFEST}")


if __name__ == "__main__":
    main()
