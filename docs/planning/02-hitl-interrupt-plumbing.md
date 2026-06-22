# HITL Interrupt Plumbing Plan

> Plan **02** · Track **B** · **Wave 0** (foundation) · Hard deps: none · Size: **M**
> Consumed by [`06-tool-permission-system.md`](06-tool-permission-system.md) (the `ask` path)
> and [`07-human-handoff.md`](07-human-handoff.md) (the `request_handoff` escalation).
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F5**.

## Context

The runtime is a compiled LangGraph state machine with a checkpointer that
**already** persists state across a pause. Today the graph never pauses: a turn
runs `START → … → agent ↔ tools → … → END` and the driver reads the final
message. The two interactive drivers both invoke once and read the tail:

```python
# app/main.py:74-80  (interactive REPL)
result = await graph.ainvoke(
    {"messages": [HumanMessage(content=user_input)]},
    config=config,
)
last_message = result["messages"][-1]
console.print(Markdown(extract_text(last_message.content)))
```

```python
# app/cli/chat_once.py:69-82  (single-shot JSON)
result = await graph.ainvoke(
    {"messages": [HumanMessage(content=message)]},
    config=config,
)
last = result["messages"][-1]
return {"thread_id": thread_id, "reply": extract_text(last.content), ...}
```

LangGraph supplies the pause/resume primitive: a node calls
`interrupt(payload)`, the graph halts and surfaces the payload under the
`__interrupt__` key of the invoke result, and the caller resumes by invoking the
**same thread** with `Command(resume=value)` — the resume value becomes the
return value of the original `interrupt()` call. All three requirements are
already met in this codebase:

1. **Checkpointer** — `get_checkpointer()` yields `AsyncSqliteSaver` (dev) /
   `AsyncPostgresSaver` (prod), wired into `graph.compile(checkpointer=...)`
   at [`app/graph/graph.py:290`](../../app/graph/graph.py).
2. **Thread ID** — every invoke already passes
   `config["configurable"]["thread_id"]` ([`app/main.py:26-32`](../../app/main.py),
   [`app/cli/chat_once.py:45-51`](../../app/cli/chat_once.py)).
3. **JSON-serializable payload** — we define one (`InterruptRequest`, below).

**So the only missing piece is the driver loop.** `graph.ainvoke` must detect an
interrupted result, render the request to a human, collect a decision, and
re-invoke with `Command(resume=...)` — looping until the result is no longer
interrupted. This plan delivers that loop plus a **typed, shared interrupt
contract** so that Tool Permission (06) and Human Handoff (07) raise and answer
interrupts through one mechanism instead of each re-inventing the
pause/render/resume dance.

Nothing about the graph *topology* changes. No new nodes, no edge rewiring — the
interrupt fires from inside an existing node (a hook, the tool node, or a future
handoff node) and is caught by the driver. That keeps this plan orthogonal to
the guardrail/compaction/reprompt machinery and safe to build in Wave 0.

## Key Abstraction: the typed interrupt contract (`InterruptRequest` / `InterruptResponse`)

A bare `interrupt("approve?")` returns an opaque string and forces every caller
to invent its own rendering and resume shape. Instead, **one Pydantic envelope
flows through `interrupt()`**, and **one envelope comes back through
`Command(resume=...)`**. Permission and handoff differ only by `kind` and the
free-form `payload` dict — rendering, the CLI prompt, and the auto-deny default
are written **once**.

```
   raise side (inside a node)                driver side (main.py / chat_once.py)
   ─────────────────────────                 ───────────────────────────────────
   request_permission(...)                   result = await ainvoke(...)
        │ builds InterruptRequest                  │ "__interrupt__" in result?
        ▼                                          ▼
   raise_interrupt(req)  ──interrupt(req.model_dump())──►  render(req) → ask human
        │  (pauses graph)                          │            │
        │                                          ▼            ▼
        └────◄── interrupt() returns ────  Command(resume=InterruptResponse(...).model_dump())
                 resp dict; node acts                  re-invoke same thread
```

- **`InterruptRequest`** — `kind` (`"tool_permission" | "handoff" | "validation"`),
  `reason` (human-readable), `payload` (kind-specific dict: the tool name + args
  for permission, the escalation context for handoff), and presentation hints
  (`options`, `default_action`). JSON-serializable → survives the checkpoint
  round-trip → a paused thread can be resumed **after a process restart**.
- **`InterruptResponse`** — `action` (the chosen option, e.g.
  `"allow" | "deny" | "allow_always"` for permission, or the human's reply text
  for handoff), plus an optional `payload` for edited data. The raising node
  parses this back into a typed object and decides what to do.
- **`raise_interrupt(req)`** is the single chokepoint that calls LangGraph's
  `interrupt()` and re-hydrates the resume value into an `InterruptResponse`.
  Plan 06 and 07 call **convenience builders** (`request_permission`,
  `request_handoff`) layered on top — they never touch `interrupt()` directly.

This is the contract 06 and 07 are written against. It is the deliverable of
Wave 0 that unblocks both Wave 2 features.

## Architecture

Topology is **unchanged** — the interrupt is raised from inside a node and the
graph pauses *in place*. What changes is the **driver loop** wrapped around
`ainvoke`:

```
            ┌──────────────────────── driver loop (main.py / chat_once.py) ────────────────────────┐
            │                                                                                       │
  user turn │   payload = {"messages": [HumanMessage(...)]}                                         │
     ───────┼──►  result = await graph.ainvoke(payload, config)                                     │
            │           │                                                                           │
            │           ▼                                                                           │
            │   "__interrupt__" in result ? ──no──►  render last message  ──►  done (return to REPL)│
            │           │ yes                                                                        │
            │           ▼                                                                            │
            │   for intr in result["__interrupt__"]:                                                │
            │       req  = InterruptRequest(**intr.value)                                           │
            │       resp = render_and_prompt(req)        # interactive: ask human                   │
            │                                            # chat_once:  auto-deny / queue            │
            │   payload = Command(resume={intr.id: resp.model_dump()})   # resume same thread       │
            │           └──────────────────────── loop back to ainvoke ──────────────────────────► │
            └───────────────────────────────────────────────────────────────────────────────────────┘

  Graph (unchanged), with the interrupt raised inside an existing node:

  START → [input_guard]? → [compaction]? → agent ──[tool_calls]──► tools ──► agent
                                              │                       │
                                              │                       └─[pre-tool hook / permission]
                                              │                            └─ ask → interrupt(req)  ⏸
                                              └─[done]──► [output_guard]? → END
                                              (handoff node, plan 07, also interrupt(req)  ⏸)
```

- The **`⏸`** points are where plan 06 (permission `ask`) and plan 07 (handoff)
  call `interrupt()`. This plan does not add them; it adds the **catcher**.
- The loop resumes the **same `thread_id`** with `Command(resume=...)`, so the
  checkpointer restores the paused frame and the node resumes from
  `interrupt()`'s return value. **Critical LangGraph semantics:** when a node
  resumes, it **re-runs from the top** — all code before `interrupt()` executes
  again. The raising helpers (06/07) must keep pre-interrupt work idempotent
  (covered under Risks).

## New / Changed Files

```
app/graph/interrupts.py     # NEW — typed contract + raise/render/resume helpers (the shared core)
app/graph/state.py          # CHANGED — optional pending_interrupt field (telemetry/inspection)
app/main.py                 # CHANGED — interactive interrupt-aware invoke loop
app/cli/chat_once.py        # CHANGED — non-interactive resume contract (auto-deny default)
tests/test_interrupts.py    # NEW — contract round-trip + driver-loop + resume-after-restart
```

No new YAML in this plan. The *consumers* own their policy files
(`permissions.yaml` in 06, handoff settings in 07); this plan ships only the
mechanism. The one knob it does surface — the non-interactive default — is a
constant with an env override (below), not a per-agent file, because it is a
driver concern, not an agent-config concern.

### `app/graph/interrupts.py` (new) — the shared core

```python
"""Typed interrupt/resume plumbing shared by Tool Permission (06) and Human
Handoff (07).

One envelope (`InterruptRequest`) flows out through LangGraph's `interrupt()`;
one envelope (`InterruptResponse`) flows back through `Command(resume=...)`.
Callers raise via the convenience builders; the driver renders via `render_*`.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from langgraph.types import interrupt
from pydantic import BaseModel, Field


class InterruptKind(str, Enum):
    TOOL_PERMISSION = "tool_permission"   # plan 06
    HANDOFF = "handoff"                   # plan 07
    VALIDATION = "validation"             # generic re-prompt / collect-missing-data


class InterruptRequest(BaseModel):
    """JSON-serializable payload passed to `interrupt()`. Survives the
    checkpoint round-trip, so a paused thread resumes across a process restart."""
    kind: InterruptKind
    reason: str                                   # one-line human-readable summary
    payload: dict[str, Any] = Field(default_factory=dict)  # kind-specific detail
    options: list[str] = Field(default_factory=list)       # selectable actions, e.g. ["allow","deny","allow_always"]
    default_action: str | None = None             # used by non-interactive drivers + on timeout


class InterruptResponse(BaseModel):
    """Returned to the raising node via `Command(resume=...)`."""
    action: str                                   # the chosen option (or free-text reply for handoff)
    payload: dict[str, Any] = Field(default_factory=dict)  # optional edited data
    source: Literal["human", "auto_deny", "timeout", "policy"] = "human"


def raise_interrupt(req: InterruptRequest) -> InterruptResponse:
    """Single chokepoint over LangGraph `interrupt()`.

    NOTE: code *before* this call re-runs on every resume (LangGraph restarts the
    node from the top). Keep side effects after the return, or make them idempotent.
    """
    resume_value = interrupt(req.model_dump())     # pauses the graph here
    # On resume, `resume_value` is the dict we shaped on the driver side.
    if isinstance(resume_value, InterruptResponse):
        return resume_value
    if isinstance(resume_value, dict):
        return InterruptResponse(**resume_value)
    # Bare/legacy resume (e.g. a raw string) → treat as the action verbatim.
    return InterruptResponse(action=str(resume_value), source="human")


# ---- Convenience builders (plan 06 / 07 call these, never interrupt() directly) ----

def request_permission(tool_name: str, args: dict, *, default: str = "deny") -> InterruptResponse:
    """Plan 06 entry point. Returns the operator's allow/deny/allow_always decision."""
    return raise_interrupt(InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason=f"Approve tool call: {tool_name}",
        payload={"tool": tool_name, "args": args},
        options=["allow", "deny", "allow_always"],
        default_action=default,
    ))


def request_handoff(reason: str, context: dict | None = None) -> InterruptResponse:
    """Plan 07 entry point. Returns the human operator's authored reply."""
    return raise_interrupt(InterruptRequest(
        kind=InterruptKind.HANDOFF,
        reason=reason,
        payload=context or {},
        options=[],                # free-text reply, no fixed options
        default_action="__queue__",  # non-interactive: park for an operator
    ))


# ---- Driver-side rendering (used by main.py / chat_once.py) ----

def render_interactive(req: InterruptRequest, console=None) -> InterruptResponse:
    """Render an interrupt request at an interactive terminal and collect a decision.

    `console` is a rich.Console (optional); falls back to builtin input()."""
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


def render_non_interactive(req: InterruptRequest) -> InterruptResponse:
    """chat_once / programmatic driver: no human present → apply the safe default.

    Permission → deny (fail-closed). Handoff → queue (park for an operator).
    Configurable via CHAT_ONCE_INTERRUPT_DEFAULT for callers that prefer auto-allow
    in trusted automation."""
    import os
    forced = os.getenv("CHAT_ONCE_INTERRUPT_DEFAULT")  # e.g. "allow" | "deny" | "queue"
    action = forced or req.default_action or "deny"
    source = "auto_deny" if action in ("deny", "__queue__") else "policy"
    return InterruptResponse(action=action, source=source)


def _format_prompt(req: InterruptRequest) -> str:
    lines = [f"\n[bold yellow]⏸ {req.kind.value} — action required[/bold yellow]",
             req.reason]
    if req.payload:
        lines.append(f"  details: {req.payload}")
    if req.options:
        lines.append(f"  options: {', '.join(req.options)}"
                     + (f"  (default: {req.default_action})" if req.default_action else ""))
    return "\n".join(lines)
```

### `app/graph/state.py` (changed) — optional `pending_interrupt`

The interrupt mechanism does **not** require a state field — LangGraph tracks the
paused frame in the checkpoint, and `__interrupt__` is surfaced by the runtime,
not by `AgentState`. We add **one optional, additive scalar** purely for
**inspection/telemetry** (so a `--thread` resume or a Langfuse span can see *why*
a thread is parked) and to let plan 07 mark a thread "handoff active" without a
second field round-trip. Last-write-wins; no custom reducer; JSON-serializable.

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    # NEW (additive, optional — telemetry/inspection only; the interrupt itself
    # lives in the checkpoint, not here):
    pending_interrupt: dict   # last raised InterruptRequest.model_dump(); {} when none pending
```

> **Coordination note:** per the roadmap, `app/graph/state.py` is the
> high-contention file (plans 05/06/08/09 also add fields). This plan adds
> exactly **one** additive scalar with no reducer, batched through the single
> `state.py` owner. If field-count pressure is a concern, this field is
> **droppable** — the driver loop works without it. Treat it as optional.

### `app/main.py` (changed) — interactive interrupt-aware loop

Replace the single `ainvoke` at [`app/main.py:74-80`](../../app/main.py) with a
resume loop. The graph build, config threading, and message rendering are
untouched.

```python
from langgraph.types import Command
from app.graph.interrupts import InterruptRequest, render_interactive

# ... inside the `while True:` REPL, replacing the current ainvoke block ...
invoke_input: dict | Command = {"messages": [HumanMessage(content=user_input)]}
while True:
    result = await graph.ainvoke(invoke_input, config=config)
    interrupts = result.get("__interrupt__")
    if not interrupts:
        break                                  # normal completion — render below
    # Render each pending interrupt; build the id→response resume map.
    resume_map = {}
    for intr in interrupts:
        req = InterruptRequest(**intr.value)
        resp = render_interactive(req, console)
        resume_map[intr.id] = resp.model_dump()
    invoke_input = Command(resume=resume_map)   # resume SAME thread_id
    # loop: re-invoke; the node continues from interrupt() with our response

last_message = result["messages"][-1]
console.print("\n[bold cyan]Agent:[/bold cyan]")
console.print(Markdown(extract_text(last_message.content)))
```

Resuming with the **id→value map** (`{intr.id: resp}`) is the
LangGraph-recommended shape and correctly handles the (rare) case of multiple
pending interrupts from parallel branches; for the single-interrupt common case
it degrades to a one-entry map.

### `app/cli/chat_once.py` (changed) — non-interactive resume contract

`chat_once` is the single-shot JSON driver consumed by automation; **no human is
present**. It must not hang on an interrupt. Replace the single `ainvoke` at
[`app/cli/chat_once.py:69-72`](../../app/cli/chat_once.py) with the same loop,
but resolve each interrupt via `render_non_interactive` (fail-closed: permission
→ deny, handoff → queue). The loop is bounded so a node that re-interrupts on a
denied action can't spin forever.

```python
from langgraph.types import Command
from app.graph.interrupts import InterruptRequest, render_non_interactive

invoke_input: dict | Command = {"messages": [HumanMessage(content=message)]}
interrupt_log: list[dict] = []
for _ in range(MAX_INTERRUPT_ROUNDS):           # bound: e.g. 8
    result = await graph.ainvoke(invoke_input, config=config)
    interrupts = result.get("__interrupt__")
    if not interrupts:
        break
    resume_map = {}
    for intr in interrupts:
        req = InterruptRequest(**intr.value)
        resp = render_non_interactive(req)
        interrupt_log.append({"kind": req.kind.value, "reason": req.reason,
                              "action": resp.action, "source": resp.source})
        resume_map[intr.id] = resp.model_dump()
    invoke_input = Command(resume=resume_map)
```

Extend the JSON return so callers can see that interrupts were auto-handled
(additive keys — existing parsers ignore them):

```python
return {
    "thread_id": thread_id,
    "agent_id": profile.agent_id,
    "reply": extract_text(last.content),
    "guardrail_blocked": result.get("guardrail_blocked", False),
    "guardrail_reason": result.get("guardrail_reason") or None,
    "guardrail_category": result.get("guardrail_category") or None,
    # NEW:
    "interrupted": bool(interrupt_log),         # were any interrupts auto-resolved?
    "interrupts": interrupt_log,                # [{kind, reason, action, source}, ...]
}
```

The `__queue__` action for handoff means "no auto-reply; park for a human" — in
`chat_once` it currently resolves to a deny-equivalent so the turn terminates,
and the JSON flags `interrupted: true` with `source: "auto_deny"` so the
orchestrator knows a human follow-up is owed. Plan 07 may later add a durable
queue table; this plan only needs the contract and the non-blocking default.

## Integration points (exact `file:line` refs)

| Where | Today | Change |
|---|---|---|
| [`app/main.py:74-80`](../../app/main.py) | single `await graph.ainvoke(...)` then render tail | wrap in the resume `while` loop; `Command(resume=...)` for interrupts |
| [`app/cli/chat_once.py:69-72`](../../app/cli/chat_once.py) | single `await graph.ainvoke(...)` | bounded resume loop with `render_non_interactive` |
| [`app/cli/chat_once.py:74-82`](../../app/cli/chat_once.py) | result dict | add `interrupted` + `interrupts` keys (additive) |
| [`app/graph/state.py:45-54`](../../app/graph/state.py) | `AgentState` TypedDict | add optional `pending_interrupt: dict` |
| [`app/graph/graph.py:290`](../../app/graph/graph.py) | `graph.compile(checkpointer=..., store=...)` | **no change** — checkpointer already enables interrupts |
| [`app/memory/checkpointer.py:13-20`](../../app/memory/checkpointer.py) | `AsyncSqliteSaver` / `AsyncPostgresSaver` | **no change** — both persist interrupt frames; resume works identically in Prod |
| [`app/graph/graph.py:134-149`](../../app/graph/graph.py) `_make_agent_router` | routes agent → tools / reprompt / fallback / END | **no change**, but see Risks: the reprompt/empty-reply machinery must not collide with interrupts |
| [`app/graph/nodes.py:217-304`](../../app/graph/nodes.py) `make_dynamic_tool_node` | tool dispatch loop | **no change here** — plan 06 raises the permission interrupt inside this node via `request_permission` |

**The interactive vs. non-interactive split is the only behavioral fork.** Both
drivers share the same loop shape and the same `interrupts.py` contract; they
differ only in `render_interactive` vs `render_non_interactive`. Extract the loop
into a small shared helper (`drive_with_interrupts(graph, invoke_input, config,
renderer)`) in `interrupts.py` if duplication grows — but keep the two call
sites readable; the duplication is small.

## Dependencies

- **No new packages.** `interrupt` and `Command` are in `langgraph.types`
  (already installed — the lock resolves langgraph 1.x, the same stack the
  guardrail/compaction plans target). `pydantic` is already a transitive
  dependency (used by `guardrails/models.py`, `compaction/models.py`).
- **Checkpointer** — relied upon, already present
  ([`app/memory/checkpointer.py`](../../app/memory/checkpointer.py)). Dev uses
  `AsyncSqliteSaver`; Prod uses `AsyncPostgresSaver`. The interrupt payload is a
  plain dict, so the resume contract is **backend-identical** — this is exactly
  what makes multi-operator Human Handoff (plan 07) work in Prod, where one
  process pauses the thread and a *different* process resumes it from the shared
  Postgres checkpoint.
- **Soft synergy with Hooks (plan 01):** the cleanest place for plan 06 to raise
  a permission interrupt is a `pre_tool` hook. This plan does not depend on
  hooks; it only requires *some* node to call `request_permission` /
  `request_handoff`.

## Risks & mitigations

- **Resume re-runs the node from the top (idempotency).** LangGraph restarts the
  interrupting node on resume; any code *before* `interrupt()` runs again. A
  permission check that, say, mutated `tool_permissions` before pausing would
  double-apply. *Mitigation:* the `raise_interrupt` docstring mandates "side
  effects after the return"; convenience builders do nothing but build the
  request before the `interrupt()` call. Document this contract loudly for 06/07.
- **Interrupt vs. the empty-reply / reprompt machinery.** `_make_agent_router`
  ([`graph.py:134-149`](../../app/graph/graph.py)) inspects the **last message**
  for `tool_calls` / empty text and routes to `reprompt` / `reply_fallback`. An
  interrupt does **not** append a message — it pauses *inside* a node and surfaces
  via `__interrupt__`, so the router never sees a half-finished turn and cannot
  mistake a pause for an empty reply. *Mitigation:* the driver checks
  `__interrupt__` **before** reading `result["messages"][-1]`, so a paused result
  is never rendered as a blank agent turn. Add a regression test
  (interrupt fired → driver loop catches it → no `reply_fallback` triggered).
- **Interrupt vs. compaction round-trip ordering.** Compaction runs at *turn
  entry* (`input_guard|START → compaction → agent`) and emits `RemoveMessage`s;
  interrupts fire later (in the tool node / a handoff node). Because compaction
  has already committed before the pause, the resumed frame sees the
  *post-compaction* message list — consistent, no double-compaction (the
  compaction node is a no-op on the resumed turn since it already ran).
  *Mitigation:* test a thread that compacts and then interrupts in the same turn;
  assert message IDs are stable across the resume so id-based removals and the
  resume both target the correct frame.
- **Non-interactive hang.** If `chat_once` looped forever on a node that
  re-interrupts after a denial, automation would wedge. *Mitigation:*
  `MAX_INTERRUPT_ROUNDS` bound + fail-closed default; the JSON surfaces
  `interrupted: true` so the caller knows resolution was automatic.
- **`Command(update=...)` antipattern.** Passing `Command(update=...)` (instead
  of `Command(resume=...)`) to `ainvoke` silently resumes from the latest
  checkpoint and the graph appears stuck. *Mitigation:* the only `Command` the
  drivers ever build is `Command(resume=...)`; covered by a test asserting the
  resume payload shape.
- **Multiple parallel interrupts.** Rare today (no parallel branches raise
  interrupts), but the id→value resume map handles it correctly and costs nothing
  for the single-interrupt case. Future-proofs 06/07 if either ever fans out.
- **Stale `pending_interrupt`.** If used, the field must be cleared on resume to
  avoid a stale "parked" flag. *Mitigation:* set it when raising, clear it (`{}`)
  in the node body after `raise_interrupt` returns; or simply don't ship the
  field (it's optional).

## Acceptance criteria

1. **A graph node can interrupt.** A test node calling
   `request_permission("demo_tool", {...})` pauses the graph; `await
   graph.ainvoke(...)` returns a result with a non-empty `__interrupt__` whose
   `.value` round-trips into an `InterruptRequest` (correct `kind`, `reason`,
   `options`).
2. **The CLI prompts and resumes.** In `app/main.py`, the driver renders the
   request, accepts a typed decision, re-invokes with `Command(resume=...)`, and
   the node continues from `interrupt()`'s return value — the final agent reply
   reflects the chosen action (allow → tool ran; deny → declined message).
3. **Resume survives a process restart.** Start a turn that interrupts; **exit
   the process**; restart `python -m app.main --user U --agent A --thread T`;
   invoke `Command(resume=...)` on the same `thread_id`; the thread continues with
   state intact (works on `AsyncSqliteSaver` dev and, by design, identically on
   `AsyncPostgresSaver` prod).
4. **Non-interactive never hangs.** `chat_once` on a thread that interrupts
   returns valid JSON with `interrupted: true`, the auto-default applied
   (`source: "auto_deny"` for permission/handoff), within `MAX_INTERRUPT_ROUNDS`.
5. **Shared contract is consumable.** `request_permission` / `request_handoff`
   are importable and produce envelopes that 06 and 07 can raise without touching
   `interrupt()` directly. No driver code is duplicated between the two consumers.
6. **No interference.** Empty-reply reprompt/fallback and compaction behave
   exactly as before when no interrupt is raised; `mypy .` clean.

## Testing

`tests/test_interrupts.py`, mirroring the existing test entry points
(`mypy .`, [`app/cli/run_scenarios.py`](../../app/cli/run_scenarios.py)). Use an
`InMemorySaver`-backed tiny graph for unit tests and the real
`AsyncSqliteSaver` for the restart test.

- **Contract round-trip (unit, no graph):**
  `InterruptRequest(...).model_dump()` → `InterruptRequest(**dump)` is identity;
  `InterruptResponse` parses from dict, bare string, and a typed instance via
  `raise_interrupt`'s re-hydration branch.
- **Render unit:** `render_interactive` maps a typed answer to an option, falls
  back to `default_action` on blank/invalid input, and treats a handoff line as
  free-text reply; `render_non_interactive` returns deny for permission, queue
  for handoff, and honors `CHAT_ONCE_INTERRUPT_DEFAULT`.
- **Driver loop (integration, InMemorySaver):** a one-node graph that calls
  `request_permission`; assert the first `ainvoke` returns `__interrupt__`, the
  resume map is `{id: resp.model_dump()}`, and the second invoke
  (`Command(resume=...)`) completes with the action visible in state.
- **Resume after restart (integration, AsyncSqliteSaver):** invoke to the
  pause, drop and rebuild the graph from a fresh checkpointer on the same DB +
  `thread_id`, resume, assert continuation and state integrity. This is the
  Prod-parity proof.
- **No-interference regressions:** (a) interrupt fired → driver catches it →
  `reply_fallback` / `reprompt` never triggered and no blank turn rendered;
  (b) compaction-then-interrupt in one turn → message IDs stable across resume,
  no double-compaction.
- **Non-interactive bound:** a node that re-interrupts on deny terminates within
  `MAX_INTERRUPT_ROUNDS` and returns JSON with `interrupted: true`.
- **Antipattern guard:** assert the drivers only ever build `Command(resume=...)`
  (never `Command(update=...)`) as invoke input.

## Phased task checklist

**Phase 0 — Contract (the deliverable 06/07 wait on).**
- [ ] `app/graph/interrupts.py`: `InterruptKind`, `InterruptRequest`,
      `InterruptResponse`, `raise_interrupt`.
- [ ] Convenience builders `request_permission`, `request_handoff`.
- [ ] Unit tests: model round-trip + `raise_interrupt` re-hydration branches.

**Phase 1 — Rendering + non-interactive default.**
- [ ] `render_interactive`, `render_non_interactive`, `_format_prompt`.
- [ ] `CHAT_ONCE_INTERRUPT_DEFAULT` env override + `MAX_INTERRUPT_ROUNDS` const.
- [ ] Render unit tests (option mapping, blank→default, handoff free-text).

**Phase 2 — Driver loops.**
- [ ] `app/main.py`: replace [`:74-80`](../../app/main.py) single invoke with the
      interactive resume loop (`__interrupt__` check before tail render).
- [ ] `app/cli/chat_once.py`: replace [`:69-72`](../../app/cli/chat_once.py) with
      the bounded non-interactive loop; add `interrupted` + `interrupts` to the
      result dict ([`:74-82`](../../app/cli/chat_once.py)).
- [ ] (Optional) extract `drive_with_interrupts(...)` shared helper if the two
      loops drift.

**Phase 3 — State + persistence proof.**
- [ ] (Optional) add `pending_interrupt: dict` to
      [`AgentState`](../../app/graph/state.py); set on raise, clear on resume.
- [ ] Integration test: driver loop on InMemorySaver graph.
- [ ] Integration test: **resume after process restart** on `AsyncSqliteSaver`
      (Prod-parity proof for `AsyncPostgresSaver`).

**Phase 4 — Hardening & no-interference.**
- [ ] Regression: interrupt vs. `reprompt`/`reply_fallback` (no blank turn).
- [ ] Regression: compaction-then-interrupt message-ID stability.
- [ ] `Command(resume=...)`-only antipattern guard test.
- [ ] `mypy .` clean; manual smoke: raise a demo interrupt in `main.py`, approve,
      observe continuation; deny, observe declined reply.

**Hand-off to consumers.**
- [ ] [`06-tool-permission-system.md`](06-tool-permission-system.md): the `ask`
      path calls `request_permission(name, args)` from its `pre_tool` hook /
      tool-node check and acts on `InterruptResponse.action`.
- [ ] [`07-human-handoff.md`](07-human-handoff.md): `request_handoff(reason,
      context)` from the `request_handoff` tool / escalation node injects the
      returned reply as the assistant turn; uses `pending_interrupt` (if shipped)
      to mark `handoff_active`.
