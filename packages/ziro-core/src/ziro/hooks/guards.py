"""``pre_tool`` hooks that break runaway ``run_shell`` retry loops.

Two independent, complementary guards live here:

- ``shell_loop_guard`` (F27) — trips on near-identical *command text* repeated
  through a failing streak. Motivated by Langfuse session ``test-92``: an agent
  with no file-write tool tried to create a script via
  ``python -c "open(...).write(b'...')"`` and spent 166 shell calls fighting
  quote-escaping ``SyntaxError``s until a human killed it.
- ``verification_loop_guard`` — trips on a recurring *failure signature*
  (extracted from the output, independent of the tool or exact command text).
  Motivated by Langfuse session ``test-104``: an agent burned through the whole
  recursion_limit fixing a caching feature because each pytest rerun used a
  slightly different command (so ``shell_loop_guard`` never saw a repeat) while
  the underlying bug — and the failure it produced — stayed the same. Not
  pytest-specific: it recognizes pytest, go test, jest/mocha, mypy/tsc/eslint/
  rustc-style compiler errors, Go panics, and generic tracebacks, so the same
  guard catches a stuck build/lint/test loop in any of those tools.

Both never crash a turn (buggy hooks are caught by the registry) and neither
deadlocks: a genuinely different command or a new failure is allowed straight
through.

Wire them from a per-agent ``hooks.yaml``::

    - name: shell-loop-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:shell_loop_guard
      on_error: allow
    - name: verification-loop-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:verification_loop_guard
      on_error: allow
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from ziro.hooks.models import HookContext, HookDecision

if TYPE_CHECKING:  # pragma: no cover
    pass

# A tail streak of this many failing run_shell calls trips the guard.
STREAK_THRESHOLD = 5
# How similar (0..1) the current command must be to a recent failure to count as a
# "retry of the same thing" rather than a genuinely new approach.
SIMILARITY = 0.7

_STEER = (
    "Loop guard: the last {n} shell commands failed with the same approach. "
    "Stop retrying variations of this command. If you are trying to create a "
    "file, use the write_file tool with the full file contents (no shell quoting, "
    "no `python -c`), then run it with run_shell. Change your approach."
)


def _command_of(msg: Any) -> str:
    """Best-effort extract the shell command string from a tool-call args dict."""
    args = getattr(msg, "args", None)
    if isinstance(args, dict):
        return str(args.get("command", ""))
    return ""


def _is_inline_write(cmd: str) -> bool:
    """The exact test-92 anti-pattern: a multi-char program crammed into python -c
    that writes a file."""
    c = cmd.replace(" ", "")
    return ("python-c" in c or "python3-c" in c) and (".write(" in c or "open(" in c)


def _run_shell_pairs(messages: list) -> list[tuple[str, str]]:
    """Pair each run_shell tool call with its raw result text, in order.

    Returns ``[(command, output), ...]``. Pairing is by ``tool_call_id`` so only
    real ``run_shell`` calls are counted (a guard's own deny messages, which carry
    no matching id, are ignored — preventing a self-reinforcing block)."""
    cmd_by_id: dict[str, str] = {}
    for m in messages:
        for tc in getattr(m, "tool_calls", None) or []:
            name = tc.get("name", "") if isinstance(tc, dict) else ""
            if name.endswith("run_shell"):
                cmd = str((tc.get("args") or {}).get("command", ""))
                tid = tc.get("id") or ""
                if tid:
                    cmd_by_id[tid] = cmd
    pairs: list[tuple[str, str]] = []
    for m in messages:
        tid = getattr(m, "tool_call_id", None)
        if tid and tid in cmd_by_id:
            content = m.content if isinstance(getattr(m, "content", None), str) else str(getattr(m, "content", ""))
            pairs.append((cmd_by_id[tid], content))
    return pairs


def _run_shell_history(messages: list) -> list[tuple[str, bool]]:
    """Pair each run_shell tool call with success/failure, in order.

    Returns ``[(command, ok), ...]`` — ``ok`` is ``True`` when the captured
    output starts with ``exit_code=0``."""
    return [(cmd, "exit_code=0" in content) for cmd, content in _run_shell_pairs(messages)]


def _similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if _is_inline_write(a) and _is_inline_write(b):
        return True
    return SequenceMatcher(None, a, b).ratio() >= SIMILARITY


def shell_loop_guard(ctx: HookContext) -> HookDecision:
    """Deny a run_shell call that is a near-repeat of a failing streak; else allow."""
    current = str((ctx.tool_args or {}).get("command", ""))
    if not current:
        return HookDecision.allow()
    messages = (ctx.state or {}).get("messages") or []
    history = _run_shell_history(messages)
    if not history:
        return HookDecision.allow()

    # Trailing streak of consecutive failures.
    streak: list[str] = []
    for cmd, ok in reversed(history):
        if ok:
            break
        streak.append(cmd)
    if len(streak) < STREAK_THRESHOLD:
        return HookDecision.allow()

    # Only block when the CURRENT command repeats the failing approach — a genuinely
    # different command (the corrective path) is allowed through.
    if any(_similar(current, prev) for prev in streak):
        return HookDecision(
            verb="deny",
            reason="run_shell loop guard tripped",
            payload={"message": _STEER.format(n=len(streak))},
        )
    return HookDecision.allow()


# --------------------------------------------------------------------------- #
# Verification loop guard
# --------------------------------------------------------------------------- #
# Motivated by Langfuse session `test-104`: an agent iterating on a caching
# feature spent ~20 edit/pytest-rerun rounds fixing DIFFERENT root causes each
# time (a lazy-import monkeypatch mismatch, then an SSRF guard rejecting
# fictional test domains) and still burned through the whole recursion_limit
# before converging — the turn died mid-feature and had to be restarted in a
# fresh trace. shell_loop_guard never tripped because each command was
# textually distinct (different one-off edits in between), so its
# command-similarity check saw no repeat.
#
# This guard is deliberately NOT tied to pytest (or any single tool) — it
# classifies EVERY run_shell output as ok / fail(signature) / unknown using a
# small library of common verification-tool failure formats (pytest, go test,
# jest/mocha, mypy/tsc/eslint/rustc-style "file:line: error: msg", a Go panic,
# a generic "SomeError: message" traceback tail, ...) and trips once the SAME
# signature recurs, regardless of which command produced it or how different
# the edits/commands in between looked. A brand-new tool's output that matches
# none of these patterns simply can't be tracked yet — extend
# ``_FAILURE_SIGNATURE_PATTERNS`` rather than adding another tool-specific guard.

VERIFICATION_FAILURE_STREAK_THRESHOLD = 2

_VERIFICATION_STEER = (
    "Loop guard: the same failure ({signature!r}) has recurred {n} times in a "
    "row across different attempts. Repeating verification runs (tests, build, "
    "lint, ...) is not converging. Before the next attempt, read the full "
    "output and the implementation under test (read_file) to confirm the "
    "actual root cause, then make one deliberate change — or use "
    "request_handoff if you are stuck."
)

# Ordered most-specific-first: a tool-specific format (names the failing test/
# file) is a more stable signature than the generic exception-line fallback,
# so it is tried first when a traceback also happens to contain one.
_FAILURE_SIGNATURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^FAILED (\S+)", re.MULTILINE),  # pytest
    re.compile(r"^\s*---\s*FAIL:\s*(\S+)", re.MULTILINE),  # go test -v
    re.compile(r"^FAIL\s+(\S+)", re.MULTILINE),  # go test / jest package summary
    re.compile(r"^\s*(?:✕|✗)\s+(.+)$", re.MULTILINE),  # jest / mocha per-case
    # mypy / tsc / eslint / rustc / gcc-style "path:line[:col]: error: msg"
    re.compile(r"^(\S+\.\w+:\d+(?::\d+)?):\s*(?:error|Error)\b:?\s*(.*)$", re.MULTILINE),
    re.compile(r"panic:\s*(.+)"),  # Go panic
    re.compile(r"\b(\w+(?:Error|Exception)):\s*(.+)"),  # generic traceback tail
)


def _extract_failure_signature(output: str) -> str | None:
    """Best-effort extract a stable failure signature from run_shell output.

    Tries each known tool format in turn; returns ``None`` when nothing
    recognizable is found (e.g. a plain non-zero exit with no structured
    error output)."""
    for pattern in _FAILURE_SIGNATURE_PATTERNS:
        m = pattern.search(output)
        if m:
            return " ".join(g for g in m.groups() if g).strip()
    return None


def _classify_run_shell_output(content: str) -> tuple[str, str | None]:
    """Classify one run_shell result as ``("ok", None)``, ``("fail", signature)``,
    or ``("unknown", None)`` (a failure with no recognizable signature)."""
    first_line = content.splitlines()[0] if content else ""
    if first_line.startswith("exit_code=0"):
        return "ok", None
    signature = _extract_failure_signature(content)
    if signature is not None:
        return "fail", signature
    return "unknown", None


def verification_loop_guard(ctx: HookContext) -> HookDecision:
    """Deny a run_shell call once the SAME failure signature has recurred across
    a streak of prior run_shell calls — any tool, any command text.

    Unlike ``shell_loop_guard`` (which requires the retried *commands* to look
    alike), this tracks the failure's identity, so a streak of genuinely
    different commands/edits that all still hit the same underlying error
    still trips it. A ``run_shell`` call with no recognizable failure output
    (``"unknown"``) is skipped rather than breaking the streak — it is not
    part of the verify/fail cycle being tracked. Any successful run
    (``exit_code=0``) resets the streak — real progress was made."""
    messages = (ctx.state or {}).get("messages") or []
    pairs = _run_shell_pairs(messages)
    if not pairs:
        return HookDecision.allow()

    streak = 0
    target: str | None = None
    for _cmd, content in reversed(pairs):
        kind, signature = _classify_run_shell_output(content)
        if kind == "ok":
            break
        if kind == "unknown":
            continue
        if target is None:
            target = signature
        elif signature != target:
            break
        streak += 1

    if target is None or streak < VERIFICATION_FAILURE_STREAK_THRESHOLD:
        return HookDecision.allow()

    return HookDecision(
        verb="deny",
        reason="verification loop guard tripped",
        payload={"message": _VERIFICATION_STEER.format(signature=target, n=streak)},
    )
