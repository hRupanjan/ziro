"""F27 loop guard — a ``pre_tool`` hook that breaks runaway ``run_shell`` retries.

Motivated by Langfuse session ``test-92``: an agent with no file-write tool tried
to create a script via ``python -c "open(...).write(b'...')"`` and spent 166 shell
calls fighting quote-escaping ``SyntaxError``s until a human killed it. This guard
detects that pattern — a tail streak of failing ``run_shell`` calls whose commands
are near-identical to the one about to run — and returns a ``deny`` decision with a
steering message toward ``write_file``. It never crashes a turn (buggy hooks are
caught by the registry) and, crucially, does NOT deadlock: a *different* command
(e.g. ``python build_pdf.py`` after ``write_file`` created it) is allowed straight
through, because it is not similar to the failing streak.

Wire it from a per-agent ``hooks.yaml``::

    - name: shell-loop-guard
      event: pre_tool
      matcher: "*run_shell"
      python: app.hooks.guards:shell_loop_guard
      on_error: allow
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from app.hooks.models import HookContext, HookDecision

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


def _run_shell_history(messages: list) -> list[tuple[str, bool]]:
    """Pair each run_shell tool call with its result, in order.

    Returns ``[(command, ok), ...]``. Pairing is by ``tool_call_id`` so only real
    ``run_shell`` calls are counted (the guard's own deny messages, which carry no
    matching id, are ignored — preventing a self-reinforcing block)."""
    cmd_by_id: dict[str, str] = {}
    for m in messages:
        for tc in getattr(m, "tool_calls", None) or []:
            name = tc.get("name", "") if isinstance(tc, dict) else ""
            if name.endswith("run_shell"):
                cmd = str((tc.get("args") or {}).get("command", ""))
                tid = tc.get("id") or ""
                if tid:
                    cmd_by_id[tid] = cmd
    history: list[tuple[str, bool]] = []
    for m in messages:
        tid = getattr(m, "tool_call_id", None)
        if tid and tid in cmd_by_id:
            content = m.content if isinstance(getattr(m, "content", None), str) else str(getattr(m, "content", ""))
            ok = "exit_code=0" in content
            history.append((cmd_by_id[tid], ok))
    return history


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
