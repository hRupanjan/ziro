"""Typed interrupt/resume plumbing shared by Tool Permission (06) and Human
Handoff (07).

One envelope (:class:`InterruptRequest`) flows out through LangGraph's
``interrupt()``; one envelope (:class:`InterruptResponse`) flows back through
``Command(resume=...)``. Callers raise via the convenience builders
(:func:`request_permission` / :func:`request_handoff`); the drivers render via
:func:`render_interactive` / :func:`render_non_interactive`.

The payload is a plain JSON-serializable dict, so a paused thread survives the
checkpoint round-trip and can be resumed after a process restart (and, in Prod,
by a *different* process reading the shared Postgres checkpoint).
"""

from __future__ import annotations

import os
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional

from langgraph.types import interrupt
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from rich.console import Console

# Bound on the non-interactive resume loop so a node that re-interrupts on a
# denied action can never wedge automation in an infinite loop.
MAX_INTERRUPT_ROUNDS = 8


class InterruptKind(str, Enum):
    TOOL_PERMISSION = "tool_permission"  # plan 06
    HANDOFF = "handoff"                   # plan 07
    VALIDATION = "validation"             # generic re-prompt / collect-missing-data
    ASK_USER_QUESTION = "ask_user_question"  # LLM-initiated clarifying questions


class InterruptRequest(BaseModel):
    """JSON-serializable payload passed to ``interrupt()``.

    Survives the checkpoint round-trip, so a paused thread resumes across a
    process restart.
    """

    kind: InterruptKind
    reason: str                                              # one-line human-readable summary
    payload: dict[str, Any] = Field(default_factory=dict)    # kind-specific detail
    options: list[str] = Field(default_factory=list)         # selectable actions, e.g. ["allow","deny","allow_always"]
    default_action: Optional[str] = None                     # used by non-interactive drivers + on timeout


class InterruptResponse(BaseModel):
    """Returned to the raising node via ``Command(resume=...)``."""

    action: str                                             # the chosen option (or free-text reply for handoff)
    payload: dict[str, Any] = Field(default_factory=dict)   # optional edited data
    source: Literal["human", "auto_deny", "timeout", "policy"] = "human"


def raise_interrupt(req: InterruptRequest) -> InterruptResponse:
    """Single chokepoint over LangGraph ``interrupt()``.

    NOTE: code *before* this call re-runs on every resume (LangGraph restarts the
    interrupting node from the top). Keep side effects *after* the return, or make
    them idempotent. The convenience builders below do nothing but build the
    request before the ``interrupt()`` call, so they are safe by construction.
    """
    resume_value = interrupt(req.model_dump())  # pauses the graph here
    # On resume, ``resume_value`` is the dict we shaped on the driver side.
    if isinstance(resume_value, InterruptResponse):
        return resume_value
    if isinstance(resume_value, dict):
        return InterruptResponse(**resume_value)
    # Bare/legacy resume (e.g. a raw string) → treat as the action verbatim.
    return InterruptResponse(action=str(resume_value), source="human")


# ---- Convenience builders (plan 06 / 07 call these, never interrupt() directly) ----

def request_permission(
    tool_name: str, args: dict[str, Any], *, default: str = "deny"
) -> InterruptResponse:
    """Plan 06 entry point. Returns the operator's allow/deny/allow_always decision."""
    return raise_interrupt(
        InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason=f"Approve tool call: {tool_name}",
            payload={"tool": tool_name, "args": args},
            options=["allow", "deny", "allow_always"],
            default_action=default,
        )
    )


def request_handoff(reason: str, context: Optional[dict[str, Any]] = None) -> InterruptResponse:
    """Plan 07 entry point. Returns the human operator's authored reply."""
    return raise_interrupt(
        InterruptRequest(
            kind=InterruptKind.HANDOFF,
            reason=reason,
            payload=context or {},
            options=[],                  # free-text reply, no fixed options
            default_action="__queue__",  # non-interactive: park for an operator
        )
    )


def request_ask_user_question(
    questions: list[dict[str, Any]], *, default: str = "__best_effort__"
) -> InterruptResponse:
    """Ask-user-question entry point. Returns the human's structured answers
    (``resp.payload["answers"]``) or the best-effort sentinel when no human
    is present (headless drivers)."""
    return raise_interrupt(
        InterruptRequest(
            kind=InterruptKind.ASK_USER_QUESTION,
            reason="Agent needs clarification",
            payload={"questions": questions},
            options=[],                 # structured per-question answers, not a flat option list
            default_action=default,
        )
    )


# ---- Driver-side rendering (used by main.py / chat_once.py) ----

def render_interactive(req: InterruptRequest, console: "Console | None" = None) -> InterruptResponse:
    """Render an interrupt request at an interactive terminal and collect a decision.

    ``console`` is a ``rich.Console`` (optional); falls back to builtin ``input()``.
    """
    if req.kind == InterruptKind.ASK_USER_QUESTION:
        return _render_ask_user_question(req, console)

    prompt = _format_prompt(req)
    if console is not None:
        console.print(prompt)
        raw = console.input("[bold yellow]Decision:[/bold yellow] ").strip()
    else:
        print(prompt)
        raw = input("Decision: ").strip()

    if req.kind == InterruptKind.HANDOFF:
        # Handoff: the whole line is the operator's authored reply.
        return InterruptResponse(action=raw or "", source="human")

    # Permission/validation: map the typed answer to an option, default on blank.
    choice = raw.lower() or (req.default_action or "deny")
    if req.options and choice not in req.options:
        choice = req.default_action or req.options[-1]
    return InterruptResponse(action=choice, source="human")


def _render_ask_user_question(
    req: InterruptRequest, console: "Console | None" = None
) -> InterruptResponse:
    """One question at a time: numbered options, comma-separated for multi-select,
    blank defaults to the first option, any non-numeric line is free-text "Other"."""
    say = console.print if console is not None else print
    ask = (lambda p: console.input(p)) if console is not None else input

    answers: dict[str, list[str] | str] = {}
    for q in req.payload.get("questions", []):
        header = q["header"]
        options = q["options"]
        say(f"\n[bold yellow]?[/bold yellow] {q['question']}" if console else f"\n? {q['question']}")
        for i, opt in enumerate(options, 1):
            desc = f" — {opt['description']}" if opt.get("description") else ""
            say(f"  {i}. {opt['label']}{desc}")
        raw = ask(f"{header} [1-{len(options)}, blank=1, or type free text]: ").strip()

        if not raw:
            answers[header] = [options[0]["label"]]
            continue

        tokens = [t.strip() for t in raw.split(",")]
        if all(t.isdigit() and 1 <= int(t) <= len(options) for t in tokens):
            answers[header] = [options[int(t) - 1]["label"] for t in tokens]
        else:
            answers[header] = f"Other: {raw}"

    return InterruptResponse(action="answered", payload={"answers": answers}, source="human")


def render_non_interactive(req: InterruptRequest) -> InterruptResponse:
    """chat_once / programmatic driver: no human present → apply the safe default.

    Permission → deny (fail-closed). Handoff → queue (park for an operator).
    Configurable via ``CHAT_ONCE_INTERRUPT_DEFAULT`` for callers that prefer
    auto-allow in trusted automation.
    """
    forced = os.getenv("CHAT_ONCE_INTERRUPT_DEFAULT")  # e.g. "allow" | "deny" | "queue"
    action = forced or req.default_action or "deny"
    source: Literal["human", "auto_deny", "timeout", "policy"] = (
        "auto_deny" if action in ("deny", "__queue__") else "policy"
    )
    return InterruptResponse(action=action, source=source)


def _format_prompt(req: InterruptRequest) -> str:
    lines = [
        f"\n[bold yellow]⏸ {req.kind.value} — action required[/bold yellow]",
        req.reason,
    ]
    if req.payload:
        lines.append(f"  details: {req.payload}")
    if req.options:
        lines.append(
            f"  options: {', '.join(req.options)}"
            + (f"  (default: {req.default_action})" if req.default_action else "")
        )
    return "\n".join(lines)
