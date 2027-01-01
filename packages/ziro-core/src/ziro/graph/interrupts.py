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

import asyncio
import concurrent.futures
import hashlib
import json
import os
import threading
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Literal, Optional

from loguru import logger
from pydantic import BaseModel, Field
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from rich.console import Console

    from ziro.graph.approvals import AskHuman
    from ziro.hooks.models import HookContext

# Bound on the non-interactive resume loop so a node that re-interrupts on a
# denied action can never wedge automation in an infinite loop.
MAX_INTERRUPT_ROUNDS = 8
_EMPTY_CONFIG: RunnableConfig = {}

# ---- F30: notification fire on HITL interrupt ----
#
# The active build's HookRunner, registered by build_graph (graph.py) via
# set_interrupt_hook_runner(). A ContextVar (not a module global) so it stays
# consistent with the rest of the hooks plumbing, which is per-build/per-task
# scoped; None (the default) means "no runner registered" — the fire below is
# then a no-op, so this stays free for every caller that never opts in.
#
# KNOWN LIMITATION: a ContextVar set at build_graph time may not propagate to
# every async task/thread a tool later runs `raise_interrupt` from (ContextVars
# only flow into tasks spawned via the same context — e.g. `asyncio.create_task`
# copies the caller's context, but a fresh thread or an already-detached task
# does not). When that happens the lookup below returns None and the fire
# safely no-ops — never raises, never blocks the interrupt.
_hook_runner_var: ContextVar[object | None] = ContextVar("_interrupt_hook_runner", default=None)
_notified_var: ContextVar[set[str] | None] = ContextVar("_interrupt_notified", default=None)


# Claude Code `notification_type` for each request kind (Decision 21); the rest keep their own name.
_NOTIFICATION_TYPE = {"tool_permission": "permission_prompt", "plan_approval": "permission_prompt",
                      "ask_user_question": "elicitation_dialog"}


def set_interrupt_hook_runner(runner: object | None) -> None:
    """Register the active HookRunner so raise_interrupt can emit `notification`.

    Called once per graph build (graph.py). Resets the per-request dedupe set
    so a fresh build starts clean.
    """
    _hook_runner_var.set(runner)
    _notified_var.set(set())


def _fire_notification(req: "InterruptRequest", *, dedupe: bool = True) -> None:
    """Fire HookEvent.notification once per unique InterruptRequest.

    LangGraph re-runs the code *before* interrupt() on every resume (see
    raise_interrupt's docstring), so a naive fire here would re-fire on every
    resume of the same request. The dedupe set is keyed on kind+reason+payload
    (not kind+reason alone) — `reason` is a constant, templated string for
    several request kinds (e.g. every `request_ask_user_question` call shares
    "Agent needs clarification"; every `request_permission` for the same tool
    shares "Approve tool call: <tool>" regardless of args), so kind+reason
    would collapse genuinely distinct interrupts into one signature and
    silently drop every notification but the first. Including a stable
    serialization of `req.payload` makes this fire exactly once per unique
    request (a resume-rerun rebuilds the identical payload → same signature →
    deduped), while a new/different request (different questions, different
    tool args) gets a different signature and still fires.
    """
    runner = _hook_runner_var.get()
    if runner is None:  # no runner registered → zero-cost no-op
        return
    seen = _notified_var.get()
    if seen is None:
        seen = set()
        _notified_var.set(seen)
    kind = str(getattr(req.kind, "value", req.kind))
    try:
        payload_key = json.dumps(req.payload, sort_keys=True, default=str)
        sig = f"{kind}|{req.reason}|{payload_key}"
    except Exception:  # noqa: BLE001 — never let payload serialization skip the pause
        sig = f"{kind}|{req.reason}"
    if dedupe and sig in seen:  # resume re-runs the pre-interrupt code — fire once per request
        return
    if dedupe:
        seen.add(sig)
    try:
        from ziro.hooks.models import HookEvent, hook_context

        try:
            from langgraph.config import get_config

            config: dict = dict(get_config())
        except RuntimeError:  # outside a graph run
            config = {}
        # The request payload (tool args) is never sent: a hook sees the one-line reason and the kind only.
        ctx = hook_context(
            HookEvent.notification, config, tool_result={"kind": kind, "reason": req.reason},
            event_data={"message": req.reason, "notification_type": _NOTIFICATION_TYPE.get(kind, kind)})
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            runner.run(HookEvent.notification, ctx)  # type: ignore[attr-defined]
        else:  # raised from an async node: a slow hook must not freeze the loop or delay the prompt
            threading.Thread(target=_run_notification, args=(runner, ctx), name="ziro-notify", daemon=True).start()
    except Exception:  # noqa: BLE001 — a notification hook must never break the interrupt
        pass


def _run_notification(runner: object, ctx: "HookContext") -> None:
    """Notify-only, so the result is dropped; the runner logs its own failures and never prints."""
    try:
        runner.run(ctx.event, ctx)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - nothing may escape a background thread
        logger.debug("notification hook failed: {}", type(exc).__name__)


class InterruptKind(str, Enum):
    TOOL_PERMISSION = "tool_permission"  # plan 06
    HANDOFF = "handoff"                   # plan 07
    VALIDATION = "validation"             # generic re-prompt / collect-missing-data
    ASK_USER_QUESTION = "ask_user_question"  # LLM-initiated clarifying questions
    PLAN_APPROVAL = "plan_approval"       # modes: exit_plan_mode gate
    RESUME_TURN = "resume_turn"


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


@dataclass
class ToolCall:
    """The tool call the tool node is running. ``asks`` counts the prompts it raised, per prompt digest."""

    id: str
    asks: dict[str, int] = field(default_factory=dict)


CURRENT_CALL: "ContextVar[ToolCall | None]" = ContextVar("ziro_current_call", default=None)
"""The tool call the tool node is running, so an interrupt raised inside a tool names its call."""


class MisroutedAnswer(Exception):
    """The answer replayed into this interrupt was given for a different request. LangGraph replays answers
    by position when a node re-runs; if the requests asked before this one changed between runs (a grant
    written meanwhile, a hook answering differently), the answers shift. The caller refuses the call."""


def resume_value(req: InterruptRequest, resp: InterruptResponse) -> dict[str, Any]:
    """What a driver resumes with: the response, plus the request's ``request_id`` when it had one, so the
    node can tell an answer meant for another request (``MisroutedAnswer``)."""
    value = resp.model_dump()
    if (request_id := req.payload.get("request_id")) is not None:
        value["payload"] = {**value["payload"], "request_id": request_id}
    return value


def interrupt(value: Any) -> Any:
    """LangGraph's ``interrupt``, imported on first call: the TUI imports this module
    for the request/response models before it paints, and ``langgraph.types``
    costs ~0.4 s there. Stays a module-level name so tests can patch it."""
    from langgraph.types import interrupt as _interrupt

    return _interrupt(value)


def raise_interrupt(req: InterruptRequest) -> InterruptResponse:
    """Single chokepoint over LangGraph ``interrupt()``.

    NOTE: code *before* this call re-runs on every resume (LangGraph restarts the
    interrupting node from the top). Keep side effects *after* the return, or make
    them idempotent. The convenience builders below do nothing but build the
    request before the ``interrupt()`` call, so they are safe by construction.
    """
    call = CURRENT_CALL.get()
    call_id = req.payload.get("call_id") or (call.id if call else None)
    if call_id and "request_id" not in req.payload:  # an interrupt raised inside a tool names its call
        # Named by content, not position: if an earlier prompt of this call is gone on a re-run, a position
        # number would renumber the rest and the shifted answer would still match. Repeats of one prompt count.
        body = json.dumps([req.kind, req.reason, req.options, req.payload], sort_keys=True, default=str)
        digest = hashlib.sha256(body.encode()).hexdigest()[:12]
        n = call.asks.get(digest, 0) if call else 0
        if call:
            call.asks[digest] = n + 1  # the tool node sets a fresh ToolCall per run, so a re-run counts the same
        req = req.model_copy(update={"payload": {**req.payload, "request_id": f"tool:{call_id}:{digest}:{n}"}})
    expected = req.payload.get("request_id")
    _fire_notification(req)  # idempotent per request (dedupes resume-reruns)
    resume_value = interrupt(req.model_dump())  # pauses the graph here
    got = resume_value.get("payload", {}).get("request_id") if isinstance(resume_value, dict) else None
    if expected is not None and got != expected:  # an answer without an id is refused too: fail closed
        raise MisroutedAnswer(f"answer for {got or 'an unnamed request'} reached {expected}")
    # On resume, ``resume_value`` is the dict we shaped on the driver side.
    if isinstance(resume_value, InterruptResponse):
        return resume_value
    if isinstance(resume_value, dict):
        return InterruptResponse(**resume_value)
    # Bare/legacy resume (e.g. a raw string) → treat as the action verbatim.
    return InterruptResponse(action=str(resume_value), source="human")


def _ask_human(config: RunnableConfig) -> AskHuman | None:
    configurable = config.get("configurable") or {}
    return configurable.get("ask_human")


def ask(req: InterruptRequest, config: RunnableConfig) -> InterruptResponse:
    """Ask the configured host in place, or use LangGraph's interrupt fallback."""
    ask_human = _ask_human(config)
    if ask_human is None:
        return raise_interrupt(req)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("ask() cannot block a thread running an event loop; use aask()")
    _fire_notification(req, dedupe=False)
    future = ask_human.push(req)
    try:
        return future.result()
    except concurrent.futures.CancelledError as exc:
        raise asyncio.CancelledError() from exc


async def aask(req: InterruptRequest, config: RunnableConfig) -> InterruptResponse:
    """Async counterpart to :func:`ask`."""
    ask_human = _ask_human(config)
    if ask_human is None:
        return raise_interrupt(req)
    _fire_notification(req, dedupe=False)
    future = ask_human.push(req)
    try:
        return await asyncio.wrap_future(future)
    except concurrent.futures.CancelledError as exc:
        raise asyncio.CancelledError() from exc


# ---- Convenience builders (plan 06 / 07 call these, never interrupt() directly) ----

def request_permission(
    tool_name: str,
    args: dict[str, Any],
    *,
    default: str = "deny",
    reason: str | None = None,
    options: list[str] | None = None,
    call_id: str | None = None,
    stage: str = "permission",
    config: RunnableConfig = _EMPTY_CONFIG,
) -> InterruptResponse:
    """Plan 06 entry point. Returns the operator's allow/deny/allow_always decision.
    ``reason``/``options`` let an overlay (the git guard) explain the ask and drop
    ``allow_always`` for an action that must be confirmed every time. ``call_id`` and ``stage``
    (``permission``, or ``hook`` for a plugin hook's confirmation of the same call) make the
    request id a driver echoes back through ``resume_value``; a replayed answer for any other
    request raises ``MisroutedAnswer``."""
    return ask(
        InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason=reason or f"Approve tool call: {tool_name}",
            payload={"tool": tool_name, "args": args, **({"call_id": call_id, "request_id": f"{stage}:{call_id}"} if call_id else {})},
            options=options or ["allow", "allow_session", "deny", "allow_always"],
            default_action=default,
        ), config
    )


async def arequest_permission(
    tool_name: str, args: dict[str, Any], *, config: RunnableConfig,
    default: str = "deny", reason: str | None = None, options: list[str] | None = None,
    call_id: str | None = None, stage: str = "permission", extra: Mapping[str, object] | None = None,
) -> InterruptResponse:
    """:func:`request_permission` for async code. ``extra`` is more for the person to see: for a call made by a
    script (F60) its ``origin``, and its whole ``code`` when the answer covers the script."""
    return await aask(InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION, reason=reason or f"Approve tool call: {tool_name}",
        payload={"tool": tool_name, "args": args, **(extra or {}),
                 **({"call_id": call_id, "request_id": f"{stage}:{call_id}"} if call_id else {})},
        options=options or ["allow", "allow_session", "deny", "allow_always"], default_action=default,
    ), config)


def request_handoff(reason: str, context: Optional[dict[str, Any]] = None, *, config: RunnableConfig = _EMPTY_CONFIG) -> InterruptResponse:
    """Plan 07 entry point. Returns the human operator's authored reply."""
    return ask(
        InterruptRequest(
            kind=InterruptKind.HANDOFF,
            reason=reason,
            payload=context or {},
            options=[],                  # free-text reply, no fixed options
            default_action="__queue__",  # non-interactive: park for an operator
        ), config
    )


def request_ask_user_question(
    questions: list[dict[str, Any]], config: RunnableConfig = _EMPTY_CONFIG, *, default: str = "__best_effort__"
) -> InterruptResponse:
    """Ask-user-question entry point. Returns the human's structured answers
    (``resp.payload["answers"]``) or the best-effort sentinel when no human
    is present (headless drivers)."""
    return ask(
        InterruptRequest(
            kind=InterruptKind.ASK_USER_QUESTION,
            reason="Agent needs clarification",
            payload={"questions": questions},
            options=[],                 # structured per-question answers, not a flat option list
            default_action=default,
        ), config
    )


def request_plan_approval(plan: str, config: RunnableConfig = _EMPTY_CONFIG, *, default: str = "reject") -> InterruptResponse:
    """Modes entry point (exit_plan_mode). Returns the human's approve/reject
    decision on a proposed plan before the thread leaves a plan-gate mode."""
    return ask(
        InterruptRequest(
            kind=InterruptKind.PLAN_APPROVAL,
            reason="Approve plan before execution",
            payload={"plan": plan},
            options=["approve", "reject"],
            default_action=default,
        ), config
    )


# ---- Driver-side rendering (used by main.py / chat_once.py) ----

def render_interactive(
    req: InterruptRequest,
    console: "Console | None" = None,
    read_line: "Callable[[str], str] | None" = None,
) -> InterruptResponse:
    """Render an interrupt request at an interactive terminal and collect a decision.

    ``console`` is a ``rich.Console`` (optional); falls back to builtin ``input()``.
    """
    line_reader = read_line or (console.input if console is not None else input)
    if req.kind == InterruptKind.RESUME_TURN:
        say = (lambda text: console.print(text, markup=False)) if console is not None else print
        say("The last turn on this thread was cut off.")
        for call in req.payload.get("finished_calls", []):
            say(f"  {call}")
        for call in req.payload.get("pending_calls", []):
            say(f"  not finished: {call}")
    if req.kind == InterruptKind.ASK_USER_QUESTION:
        return _render_ask_user_question(req, console, read_line=line_reader)
    if req.kind == InterruptKind.PLAN_APPROVAL:
        return _render_plan_approval(req, console, read_line=line_reader)

    if "allow_session" in req.options:
        say = console.print if console is not None else print
        say("allow_session: Allow every call of this tool for this session, all agents. "
            "Lasts until this thread is deleted.")

    if code := script_code(req):  # before the question, which a long script would push off the screen
        if console is not None:
            console.print(code, markup=False, emoji=False, highlight=False, soft_wrap=True)
        else:
            print(code)
    prompt = _format_prompt(req)
    if console is not None:
        console.print(prompt)
        raw = line_reader("[bold yellow]Decision:[/bold yellow] ").strip()
    else:
        print(prompt)
        raw = line_reader("Decision: ").strip()

    if req.kind == InterruptKind.HANDOFF:
        # Handoff: the whole line is the operator's authored reply.
        return InterruptResponse(action=raw or "", source="human")

    # Permission/validation: map the typed answer to an option, default on blank.
    choice = raw.lower() or (req.default_action or "deny")
    if req.options and choice not in req.options:
        say = console.print if console is not None else print
        while choice not in req.options:
            say(f"{raw} was not sent to chat; choose one of: {', '.join(req.options)}")
            raw = line_reader("Decision: ").strip()
            choice = raw.lower() or (req.default_action or "deny")
    return InterruptResponse(action=choice, source="human")


def _render_ask_user_question(
    req: InterruptRequest, console: "Console | None" = None,
    *, read_line: "Callable[[str], str] | None" = None,
) -> InterruptResponse:
    """One question at a time: numbered options, comma-separated for multi-select,
    blank defaults to the first option, any non-numeric line is free-text "Other"."""
    say = console.print if console is not None else print
    ask = read_line or (console.input if console is not None else input)

    answers: dict[str, list[str] | str] = {}
    for q in req.payload.get("questions", []):
        header = q["header"]
        options = q["options"]
        say(f"\n[bold yellow]?[/bold yellow] {q['question']}" if console else f"\n? {q['question']}")
        for i, opt in enumerate(options, 1):
            desc = f": {opt['description']}" if opt.get("description") else ""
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


def _render_plan_approval(
    req: InterruptRequest, console: "Console | None" = None,
    *, read_line: "Callable[[str], str] | None" = None,
) -> InterruptResponse:
    """Print the plan, read one line: y/yes/approve → approve, anything else
    (including blank) → reject (fail-closed, mirrors the non-interactive default)."""
    plan = req.payload.get("plan", "")
    say = console.print if console is not None else print
    ask = read_line or (console.input if console is not None else input)

    say(f"\n[bold yellow]Plan:[/bold yellow]\n{plan}" if console else f"\nPlan:\n{plan}")
    raw = ask("Approve this plan? [y/N]: ").strip().lower()
    action = "approve" if raw in ("y", "yes", "approve") else "reject"
    return InterruptResponse(action=action, source="human")


def render_non_interactive(req: InterruptRequest) -> InterruptResponse:
    """chat_once / programmatic driver: no human present → apply the safe default.

    Permission → deny (fail-closed). Handoff → queue (park for an operator).
    Configurable via ``CHAT_ONCE_INTERRUPT_DEFAULT`` for callers that prefer
    auto-allow in trusted automation.
    """
    if req.kind == InterruptKind.RESUME_TURN:
        return InterruptResponse(action="leave", source="policy")
    forced = os.getenv("CHAT_ONCE_INTERRUPT_DEFAULT")  # e.g. "allow" | "deny" | "queue"
    action = forced or req.default_action or "deny"
    source: Literal["human", "auto_deny", "timeout", "policy"] = (
        "auto_deny" if action in ("deny", "__queue__") else "policy"
    )
    return InterruptResponse(action=action, source=source)


def script_code(req: InterruptRequest) -> str:
    """The code a permission prompt covers, or "". It is shown as text of its own: whole, and not as a value among
    the details."""
    code = req.payload.get("code") if req.kind == InterruptKind.TOOL_PERMISSION else None
    return code if isinstance(code, str) else ""


def prompt_reason(req: InterruptRequest) -> str:
    """The request in one line, and where the call comes from when a script makes it (F60)."""
    origin = req.payload.get("origin") if req.kind == InterruptKind.TOOL_PERMISSION else None
    return f"{req.reason} ({origin})" if isinstance(origin, str) else req.reason


def prompt_details(req: InterruptRequest) -> dict[str, Any]:
    """The payload as a person should see it: without the ids, which are for the graph, and what is shown elsewhere."""
    hidden = {"call_id", "request_id", *(["code"] if script_code(req) else []),
              *(["origin"] if prompt_reason(req) != req.reason else [])}
    return {k: v for k, v in req.payload.items() if k not in hidden}


def _format_prompt(req: InterruptRequest) -> str:
    lines = [
        f"\n[bold yellow]⏸ {req.kind.value}: action required[/bold yellow]",
        prompt_reason(req),
    ]
    if detail := prompt_details(req):
        lines.append(f"  details: {detail}")
    if req.options:
        lines.append(
            f"  options: {', '.join(req.options)}"
            + (f"  (default: {req.default_action})" if req.default_action else "")
        )
    return "\n".join(lines)
