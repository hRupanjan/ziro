"""Layer 1: drive the REAL ziro TUI per golden over tui-test.

Exercises the true user path including permission gating (which the -p eval
path auto-denies). Emits a manifest of thread ids + HITL/snapshot outcomes for
the offline scorer (Layer 2) to consume."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

# Ruling 1: under `python -m tests.evals.tui_driver`, sys.path[0] is the repo
# root, NOT tests/evals/; the bare sibling import below needs this inserted first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cascade import UNREADABLE  # noqa: E402 -- sibling module, as below
from goldens import load_goldens  # noqa: E402 -- sibling module, on sys.path via sys.path.insert above

_SESSION = "eval"
_MANIFEST = Path(__file__).with_name(".tui_run.json")
_REPO = Path(__file__).resolve().parents[2]
# ZIRO_EVAL_ISOLATE=1 (the harness tier) runs ziro with ZIRO_WORKSPACE set to
# a scratch root holding only eval_ws/, so fs/shell cannot reach the repo, and
# with it the goldens' own answer keys in tests/evals (a repo-wide grep found
# them in a live run). Checkpoints follow the workspace to <root>/.ziro/data,
# which trace_score reads with the same setting. Off by default: the doc-QA
# goldens need the repo and its RAG index.
_ISOLATE = os.getenv("ZIRO_EVAL_ISOLATE") == "1"
_WS_ROOT = _REPO / ".eval_workspace" if _ISOLATE else _REPO
# Scratch workspace the behavioral goldens act on, reset from the fixture
# before every golden. Without isolation it sits at the repo root, hidden from
# git via .git/info/exclude, NOT .gitignore: ziro's fs tools refuse to read
# gitignored files. Isolated, the workspace's own root has no .gitignore, so the
# repo .gitignore can list .eval_workspace/ safely.
_WS = _WS_ROOT / "eval_ws"
_WS_FIXTURE = Path(__file__).with_name("fixtures") / "eval_ws"
# tui-test keeps `expect snapshot` baselines in <client cwd>/__snapshots__ and silently
# records (and passes) a missing one, so pin the cwd to keep them in one committed place.
_SNAP_DIR = Path(__file__).parent

# Anchors. The input-box hint "Enter to send" is ALWAYS on screen while the TUI
# is up, even mid-run, so it marks "TUI ready for input", NOT "turn done". The
# real turn boundary is the busy spinner "Ctrl+S to stop": present while the
# agent works, gone when it finishes. A turn completes on the spinner's edge --
# it appears, then clears. (Live-run finding: gating on the permanent hint made
# every turn after the first return instantly and skip, since only turn 0's HITL
# modal forced a real wait.) Override via env for other TUI versions.
_READY = os.getenv("ZIRO_EVAL_READY_ANCHOR", "Enter to send")
_BUSY = os.getenv("ZIRO_EVAL_BUSY_ANCHOR", "Ctrl+S to stop")
_ASK = os.getenv("ZIRO_EVAL_ASK_ANCHOR", "tool_permission: action required")
# A hitl step's `expect` picks the modal it waits for: "ask" = ApprovalModal
# (tool permission), "plan" = PlanApprovalModal (exit_plan_mode). Both focus
# their approve button on mount, so the same approve/deny keys drive either.
_MODAL_ANCHORS = {
    "ask": _ASK,
    "plan": os.getenv("ZIRO_EVAL_PLAN_ANCHOR", "Review plan"),
}
_TIMEOUT_MS = str(int(float(os.getenv("ZIRO_EVAL_TURN_TIMEOUT", "120")) * 1000))
_BUSY_SETTLE_MS = "3000"  # busy anchor must stay gone this long to end a turn
_TUITEST_TIMED_OUT = 1  # `tui-test expect` exit on timeout; 2 = bad args, 3 = no session
_EXIT_TIMEOUT_MS = "30000"  # graceful /quit, including the Langfuse flush

# Ruling 3: approve/deny keys are env-overridable.
# "Enter" activates the focused "allow" button (default focus on ApprovalModal mount).
# "Escape" dismisses the modal (deny path).
_APPROVE_KEY = os.getenv("ZIRO_EVAL_APPROVE_KEY", "Enter")
_DENY_KEY = os.getenv("ZIRO_EVAL_DENY_KEY", "Escape")
# --flavour bypasses the flavour picker shown to any new user (>=2 flavours).
# "chat" is the general-purpose flavour; the HITL golden (golden 38) needs
# the default agent's ask-gated fs_write, which is present in every flavour.
_FLAVOUR = os.getenv("ZIRO_EVAL_FLAVOUR", "chat")
_AGENT = "default"
_CODE = os.getenv("ZIRO_EVAL_CODE", "off")  # `code.mode` of that agent: off, mixed or only (F60)


def _child_env() -> dict[str, str]:
    """This process's env minus every key the repo .env defines, so the spawned
    ziro reads those from .env like a terminal run does. load_dotenv never
    overrides a set var, so an inherited LANGFUSE_* (e.g. a Claude Code tracing
    project) silently sent eval sessions to the wrong Langfuse project. Same rule
    as tests/e2e/harness.py CHILD_ENV."""
    from dotenv import dotenv_values

    owned = dotenv_values(_REPO / ".env")
    env = {k: v for k, v in os.environ.items() if k not in owned}
    if _ISOLATE:
        env["ZIRO_WORKSPACE"] = str(_WS_ROOT)
    return env


def _tuitest(*args: str, check: bool = True, extra_env: dict[str, str] | None = None,
             cwd: Path | None = None) -> int:
    return subprocess.run(
        ["tui-test", "--session", _SESSION, *args],
        check=check, env={**_child_env(), **(extra_env or {})}, cwd=cwd,
    ).returncode


def _modal_open() -> bool:
    return any(
        _tuitest("expect", "text", a, "--timeout", "1500", check=False) == 0
        for a in _MODAL_ANCHORS.values()
    )


def _deny_open_modals() -> int:
    """Esc every approval modal still on screen; returns how many. A pending
    modal hides the busy spinner, so a turn stalled on an unscripted prompt
    looks finished, and any later Enter (e.g. the /quit submit) would click its
    focused approve button. Deny is the safe answer."""
    denied = 0
    while denied < 5 and _modal_open():
        _tuitest("key", "press", _DENY_KEY)
        denied += 1
    return denied


def _turns_of(g: dict) -> list[dict]:
    turns = g.get("turns")
    return turns if turns is not None else [g]


def _reset_workspace() -> None:
    exclude = _REPO / ".git" / "info" / "exclude"
    if not _ISOLATE and exclude.parent.is_dir():  # absent in a worktree (.git is a file)
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if "/eval_ws/" not in text:
            exclude.write_text(text + "\n/eval_ws/\n", encoding="utf-8")
    shutil.rmtree(_WS, ignore_errors=True)
    shutil.copytree(_WS_FIXTURE, _WS)
    if _ISOLATE:
        # The scratch root grows a .ziro/ (its checkpoints), which makes ziro
        # ask "Trust this directory?" on launch. Trust exactly this root, at its
        # config hash; data/ is excluded from the hash, so only a real config
        # dropped in later would bring the prompt back.
        from ziro.core import trust

        (_WS_ROOT / ".ziro").mkdir(exist_ok=True)
        if not trust.is_trusted(_WS_ROOT):
            trust.record_trust(_WS_ROOT)


def _scratch_dirs(tid: str) -> list[Path]:
    """This thread's tmp:// dirs: its own plus any subagent's (`<tid>__<sub>-<hash>`)."""
    from ziro.core.paths import resolve_scratch_dir

    base = resolve_scratch_dir(tid, _WS_ROOT)
    return sorted(base.parent.glob(f"{tid}*")) if base.parent.is_dir() else []


def _resolve(path: str, tid: str) -> Path | None:
    if not path.startswith("tmp://"):
        return _WS_ROOT / path
    rel = path[len("tmp://"):]
    return next((d / rel for d in _scratch_dirs(tid) if (d / rel).is_file()), None)


def _read(f: Path) -> str:
    """File text; for pdf/docx the extracted text, so contains/equals specs work
    on documents. A document that will not parse (wrong magic, corrupt) comes
    back as UNREADABLE + why, which the cascade fails on."""
    suffix = f.suffix.lower()
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            if not f.read_bytes().startswith(b"%PDF-"):
                raise ValueError("no %PDF- header")
            return "\n".join(p.extract_text() or "" for p in PdfReader(f).pages)
        if suffix == ".docx":
            xml = zipfile.ZipFile(f).read("word/document.xml").decode("utf-8")
            return html.unescape(re.sub(r"<[^>]+>", "", xml.replace("</w:p>", "\n")))
    except Exception as exc:  # noqa: BLE001 -- any parse failure is the verdict
        return f"{UNREADABLE}{suffix}: {exc}]"
    return f.read_text(encoding="utf-8", errors="replace")


def _capture(specs: list[dict] | None, tid: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for spec in specs or []:
        f = _resolve(spec["path"], tid)
        out[spec["path"]] = _read(f) if f is not None and f.is_file() else None
    return out


# Not walked for new files, besides every dot-dir (.git, .venv, and .ziro, which
# holds the checkpoints every turn writes). Anything else a turn creates counts.
_SNAPSHOT_SKIP = {"node_modules", "__pycache__"}


def _snapshot(tid: str) -> set[str]:
    """Every file under the workspace (posix, workspace-relative) and in the
    thread's scratch (tmp://<rel>), for the allow_new diff."""
    seen: set[str] = set()
    for d, dirs, files in os.walk(_WS_ROOT):
        dirs[:] = [x for x in dirs if not x.startswith(".") and x not in _SNAPSHOT_SKIP]
        rel = Path(d).relative_to(_WS_ROOT)
        seen.update((rel / f).as_posix() for f in files)
    for sd in _scratch_dirs(tid):
        seen.update(
            "tmp://" + f.relative_to(sd).as_posix() for f in sd.rglob("*") if f.is_file()
        )
    return seen


def _busy_cleared(timeout_ms: str) -> bool:
    """Wait for the busy anchor to clear AND stay clear. One frame without it
    is not a finished turn: a redraw or a spinner label swap can drop it while
    the agent still works (seen live: the driver moved on mid-turn and its
    /quit cancelled the run, leaving an empty reply). False on timeout, and on
    any other tui-test failure (a dead session is not a finished turn)."""
    deadline = time.monotonic() + int(timeout_ms) / 1000
    while True:
        left = str(max(1000, int((deadline - time.monotonic()) * 1000)))
        if _tuitest("expect", "text", _BUSY, "--not", "--timeout", left, check=False) != 0:
            return False
        rc = _tuitest("expect", "text", _BUSY, "--timeout", _BUSY_SETTLE_MS, check=False)
        if rc == _TUITEST_TIMED_OUT:
            return True  # stayed gone for the settle window
        if rc != 0:
            return False
        if time.monotonic() >= deadline:
            return False


def _drive_turn(turn: dict, tid: str) -> dict:
    row: dict = {"hitl_seen": False, "hitl_ok": True, "snapshot_ok": None, "status": "ok"}
    # Opt-in: a non-isolated walk covers the whole repo, so pay for it only
    # when the golden asserts on new files.
    before = _snapshot(tid) if "allow_new" in turn else None
    _tuitest("expect", "text", _READY, "--timeout", _TIMEOUT_MS)
    _tuitest("submit", turn["input"])
    for step in turn.get("hitl") or []:
        anchor = _MODAL_ANCHORS[step.get("expect", "ask")]
        if _tuitest("expect", "text", anchor, "--timeout", _TIMEOUT_MS, check=False) != 0:
            row["hitl_seen"] = False
            row["hitl_ok"] = False
            break
        row["hitl_seen"] = True
        key = _APPROVE_KEY if step.get("action") == "approve" else _DENY_KEY
        # The anchor paints before the modal focuses its buttons; a key sent in
        # that gap is lost (seen live: the approve never landed, the prompt sat
        # open). Let the screen settle, press, and re-press once if it is still up.
        for _ in range(2):
            _tuitest("wait", "idle", "--timeout", "3000", check=False)
            _tuitest("key", "press", key)
            if _tuitest("expect", "text", anchor, "--not", "--timeout", "5000", check=False) == 0:
                break
    # Turn boundary = the busy spinner's rising then falling edge. It appears once
    # the agent starts working and clears when it is done; that clear is the only
    # reliable "turn finished" signal on the resumed thread.
    # A turn may raise its own ceiling ("timeout": seconds): building a document
    # (search skill, write a script, run it, verify) outlasts the 120s default,
    # and a turn cut short is captured mid-build.
    done_ms = str(max(int(_TIMEOUT_MS), int(turn.get("timeout", 0)) * 1000))
    _tuitest("expect", "text", _BUSY, "--timeout", _TIMEOUT_MS, check=False)
    if not _busy_cleared(done_ms):
        row["status"] = "error"
    if _deny_open_modals():
        # The agent asked for an approval the golden did not script. Record it
        # as a HITL failure; the denial lets the turn finish on its own terms.
        row["hitl_ok"] = False
        row["unexpected_prompt"] = True
        _busy_cleared(done_ms)
    snap = turn.get("snapshot")
    if snap and sys.platform.startswith("linux"):
        row["snapshot_ok"] = _tuitest("expect", "snapshot", snap, check=False,
                                      cwd=_SNAP_DIR) == 0
    row["files"] = _capture(turn.get("expect_files"), tid)
    if before is not None:
        row["new_files"] = sorted(_snapshot(tid) - before)
    return row


def _launch(g: dict, tid: str, user: str, home: str) -> None:
    if _CODE != "off":
        from ziro.code.runtime import unavailable_reason

        if reason := unavailable_reason():  # ziro would go on without it, and the arm would measure nothing
            raise RuntimeError(reason)
        settings = Path(home, "agents", _AGENT, "settings.yaml")
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(f"code:\n  mode: {_CODE}\n", encoding="utf-8")
    # Ruling 2: --mode ask guarantees fs_write calls gate on the HITL modal.
    # --flavour bypasses the picker for new users (see _FLAVOUR comment above).
    _tuitest(
        "run", "uv", "run", "ziro",
        "--thread", tid,
        "--user", user,
        "--agent", _AGENT,
        "--mode", g.get("mode", "ask"),
        "--flavour", _FLAVOUR,
        # A golden may raise the tier's step cap (eval-smoke sets 18): a
        # document build legitimately takes more tool rounds than that.
        # A throwaway user root per golden: project memory lives under it, so one
        # conversation's saved facts must not answer another's recall question.
        extra_env={
            "ZIRO_HOME": home,
            # The fresh home trusts nothing, so the eval workspace would stop at the
            # folder-trust prompt; it is a directory this harness created and resets.
            "ZIRO_TRUST_ALL": "1",
            **({"ZIRO_RECURSION_LIMIT": str(g["recursion_limit"])} if "recursion_limit" in g else {}),
        },
    )


def _quit() -> None:
    # Quit gracefully before closing. Langfuse batches spans and sends the
    # tail from its atexit hook; `close` alone kills the process and drops
    # them, so a short conversation never reached Langfuse. Same order as
    # tests/e2e/harness.py stop(), but waiting on the real exit, not a sleep.
    # Clear any open modal first: /quit ends in Enter, which would approve it.
    _deny_open_modals()
    _tuitest("submit", "/quit", check=False)
    _tuitest("wait", "exit", "--timeout", _EXIT_TIMEOUT_MS, check=False)
    _tuitest("close", check=False)


def _drive_one(i: int, g: dict) -> dict:
    tid = uuid.uuid4().hex
    # Long-term memory is keyed on the user, so a shared "deepeval" user leaked
    # facts between runs (memory_save answered "already saved" and skipped the
    # tool). A per-golden user starts every golden with an empty memory.
    user = f"deepeval-{tid[:8]}"
    row: dict = {"golden_id": i, "thread_id": tid, "user": user, "status": "ok", "turns": []}
    turns = _turns_of(g)
    home = tempfile.mkdtemp(prefix="ziro-eval-home-")
    try:
        # Drop any stale session from a previous run or a failed close.
        # The e2e harness does the same before each launch (ZiroTUI.start).
        _tuitest("close", check=False)
        _reset_workspace()
        _launch(g, tid, user, home)
        for j, turn in enumerate(turns):
            if j and turn.get("new_thread"):
                # A fresh session for the same user and workspace: proves what
                # survives a session (long-term memory), not chat history.
                _quit()
                tid = uuid.uuid4().hex
                _launch(g, tid, user, home)
            tr = _drive_turn(turn, tid)
            tr["index"] = j
            tr["thread_id"] = tid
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
        _quit()
        shutil.rmtree(home, ignore_errors=True)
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
