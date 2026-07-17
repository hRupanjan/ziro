# Modes (Spec B): Plan / Auto / Ask + Shift+Tab

**Date:** 2026-07-17
**Status:** Design — approved for planning
**Scope:** A per-thread **mode** that overlays the F06 permission layer, adds a
Plan-approval gate, and is switchable live with Shift+Tab. Engine + UI. Spec B of
the two-spec split (Spec A — TUI chrome cleanup — shipped in PR #56).

## Goal

Give the user a Claude-Code-style mode switch that changes how much the agent may
do without asking, live in one thread:

- **normal** — no overlay; the agent's own permission policy applies unchanged
  (today's behavior — full back-compat, the default).
- **plan** — read-only. Mutating tools are hard-denied; the agent researches and
  drafts a plan, then calls `exit_plan_mode(plan)`, which pauses for human
  approval before any execution.
- **ask** — mutations (`fs_write:*`, `shell:*`) require per-call approval.
- **auto** — hands-off: mutations run without confirmation (lifts the built-in
  `shell:*` dangerous-default-deny and every `ask`).

`Shift+Tab` cycles normal → plan → auto → ask → normal, at any time (including
between the approval pauses of a plan-execution flow).

## Non-goals

- No change to the pure `evaluate()` core (`ziro/permissions/policy.py`) — modes
  are a *wrapper* around it, so the 8-step precedence stays tested and intact.
- Subagents have no mode of their own — they run under the parent's
  already-resolved rights (mode is a top-level concern).
- No new persisted policy files; a mode is runtime state (like the per-thread llm
  override), never written into `permissions.yaml`.

## Core decisions (from brainstorming)

| Decision | Choice |
|---|---|
| Mutating set | `["fs_write:*", "shell:*"]` (configurable) |
| Plan → Ask/Auto mapping | Plan=hard-deny mutating; Ask=force-ask mutating; Auto=force-allow mutating + `ask`→`allow` |
| Plan exit | `exit_plan_mode(plan)` tool → `PLAN_APPROVAL` interrupt |
| Post-approval mode | **ask** (approve the plan, still confirm each edit); user may Shift+Tab to auto mid-execution |
| Default new-thread mode | **normal** (no overlay) |
| Cycle order | normal → plan → auto → ask → normal |
| Persistence | per-thread in `threads.json`; live-read per tool-eval (mid-turn switch takes effect next tool call) |
| Surfaces | TUI (Shift+Tab + footer badge + `/mode`), REPL (`/mode`), headless (`--mode`) |

## Components

### 1. Mode state + persistence

- `Mode = Literal["normal","plan","auto","ask"]` in a new `ziro/modes/models.py`
  (with `CYCLE = ["normal","plan","auto","ask"]` and `next_mode(m)`).
- `ziro/state/threads_index.py` gains `set_thread_mode(thread_id, mode)` /
  `thread_mode(thread_id) -> Mode` (default `"normal"`), mirroring
  `set_thread_llm`/`thread_llm` exactly (namespaced `::` thread ids skipped;
  tolerant of a missing entry).
- `TurnRunner` / `ChatSession` hold `self.mode`, expose `set_mode(mode)` (persists
  via `set_thread_mode` + updates in-memory), and thread `mode` into every
  `RunnableConfig["configurable"]`. On `switch_thread`/resume, `self.mode =
  thread_mode(thread_id)`. `new_thread` → `"normal"`.

### 2. Live mode resolution (the mid-turn-switch requirement)

The permission gate must honor a Shift+Tab pressed **during** a turn's approval
pause. So the effective mode is resolved **live per tool evaluation**, not frozen
in the turn's config:

```
resolve_mode(config) -> Mode:
    # explicit config mode wins (headless --mode, subagent inheritance=normal);
    # else the live persisted thread mode (so a mid-turn Shift+Tab that persisted
    # takes effect on the very next tool eval).
    tid = config["configurable"].get("thread_id")
    return config["configurable"].get("mode") or thread_mode(tid) or "normal"
```

`TurnRunner.set_mode` persists to `threads.json` **and** does NOT put a frozen
`mode` in the running turn's config (it passes `mode=None` in configurable so the
live read governs). Headless passes an explicit `mode` (no live switching there).

### 3. Permission overlay (`ziro/permissions/mode.py`)

A pure function wrapping `evaluate()`, the single new decision seam:

```
def apply_mode(policy, qname, source, mode, thread_grants, durable_grants,
               mutating_globs=("fs_write:*", "shell:*")) -> PermissionDecision:
    mutating = any(fnmatch.fnmatchcase(qname, g) for g in mutating_globs)

    # Plan: hard-deny mutating tools ABOVE grants (returns before evaluate), so a
    # remembered thread-grant can't punch through read-only.
    if mode == "plan" and mutating:
        return PermissionDecision(action="deny",
            reason="read-only in Plan mode — draft a plan and call exit_plan_mode")

    d = evaluate(policy, qname, source, thread_grants, durable_grants)

    if mode == "ask" and mutating and d.action == "allow":
        return PermissionDecision(action="ask", reason="Ask mode: confirm mutation",
                                  scope=policy.remember_default_scope)

    if mode == "auto":
        # An explicit hand-written `deny:` rule is NEVER lifted (deliberate hard
        # deny). Only the built-in shell dangerous-default-deny + any `ask` are
        # relaxed to allow.
        explicit_deny = d.action == "deny" and _matches(qname, policy.deny) is not None
        if not explicit_deny and (mutating or d.action == "ask"):
            return PermissionDecision(action="allow", reason="Auto mode")

    return d  # normal, or a case no mode overrides
```

- **Plan deny is above grants** — a remembered thread-grant can't lift read-only.
- **Auto keeps explicit `deny`** — `explicit_deny` checks the match against
  `policy.deny` (an agent's hand-written rule); only the built-in
  `dangerous_default_deny` (`shell:*`) and any `ask` are relaxed. `_matches` is the
  same helper `policy.py` uses (exported or re-implemented in `mode.py`).

### 4. Two call sites (parity)

`apply_mode` replaces the bare `evaluate` call in:
- **`ziro/graph/nodes.py`** — the inline `dynamic_tool_node` gate (the resumable
  path that raises the real HITL interrupt). Resolves the live mode via
  `resolve_mode(config)`.
- **`ziro/permissions/hook.py`** — the `pre_tool` hook (degraded-interrupt
  parity), same resolution.

Both are top-level-only for the overlay: a subagent config carries `mode="normal"`
(or no mode → `thread_mode` of a `::sub::` id → default normal), so children are
never plan/ask/auto-overlaid — they run under the intersection rights the parent
already computed.

### 5. Plan gate — `exit_plan_mode` tool + interrupt

- New core tool `exit_plan_mode(plan: str)` (namespace `mode`,
  `ziro/modes/tools.py`), registered like the other core tools. It reads
  `resolve_mode(config)`:
  - not in plan → returns a `ToolMessage` "not in Plan mode" (no-op; the model is
    only told about it in Plan mode, so this is a guard).
  - in plan → raises the shared interrupt
    `InterruptKind.PLAN_APPROVAL` (added to `ziro/graph/interrupts.py`, same
    `raise_interrupt` chokepoint as F06/F07/clarify) with the plan text.
- **Resume:** on **approve** → `set_thread_mode(thread_id, "ask")` and fold the
  approved plan back as the `ToolMessage` result ("Plan approved — proceeding in
  Ask mode:\n<plan>") so the agent continues executing it. On **reject** → stay in
  Plan; the `ToolMessage` carries the reviewer's note.
- TUI: a `PlanApprovalModal` (mirrors `ApprovalModal`) rendering the plan +
  Approve/Reject. REPL: prints the plan + y/N. Headless: auto-reject (fail-closed,
  like `chat_once` auto-denies `ask`), leaving mode in plan.

### 6. System-prompt injection

`make_agent_node` appends a one-paragraph mode note (top-level turns only — the
existing `not cfg.get("scoped_skills")` / `subagent_depth` gate, same as AGENTS.md
and project memory), from `resolve_mode(config)`:
- plan → "PLAN MODE: you are read-only (file writes and shell are blocked).
  Research the task, then call `exit_plan_mode` with a concise plan for approval."
- ask → "ASK MODE: file writes and shell require the user's approval per call."
- auto → "AUTO MODE: your edits and commands run without confirmation."
- normal → nothing (byte-identical to today).

### 7. UI

- **TUI** — `Binding("shift+tab", "cycle_mode", priority=True)` on `ZiroTUI`
  (priority so it intercepts before `ChatInput`'s reverse-focus). `action_cycle_mode`
  → `runner.set_mode(next_mode(current))`, persists, repaints the footer. Works
  while busy (it only flips persisted state + badge; the live gate picks it up on
  the next tool eval — the mid-turn requirement). A new `ModeChanged` message +
  `UIStore.mode` reactive drives the badge.
- **Footer badge** — `StatusFooter` renders the mode **left of `agent:`** when mode
  != normal, e.g. `[PLAN] · agent: … | model: … | think: …`. Colors: plan =
  secondary (steel), ask = primary (amber), auto = error (red) — the loudest color
  for the most permissive mode. normal → no badge.
- **REPL** — `/mode [normal|plan|auto|ask]` (no arg: print current + list). In
  `SAFE_WHILE_BUSY_COMMANDS`.
- **Headless** — `--mode` on `main.py` + `chat_once` (default `normal`), passed as
  an explicit `configurable["mode"]` (no live switching in a one-shot run).

## Architecture / data flow

```
Shift+Tab / /mode / --mode ─► runner.set_mode ─► set_thread_mode(threads.json)
                                        └─► UIStore.mode ─► StatusFooter badge
tool call ─► dynamic_tool_node gate ─► resolve_mode(config)=live thread_mode
                                     ─► apply_mode(policy, qname, mode, grants…)
                                          ├─ plan+mutating → deny (read-only)
                                          ├─ ask+mutating  → HITL approve
                                          ├─ auto          → allow
                                          └─ else          → evaluate() verdict
exit_plan_mode(plan) ─► PLAN_APPROVAL interrupt ─► approve → mode=ask + inject plan
make_agent_node ─► resolve_mode ─► mode note in system prompt (top-level only)
```

No `AgentState` field is added — mode lives in `threads.json` + config, resolved
live. (Contrast: it is deliberately NOT in `AgentState`, so a mid-turn switch is a
one-line persisted write, not a graph-state mutation that would need a reducer.)

## Testing

- **`apply_mode` unit matrix** (pure, offline): for each mode × {mutating tool,
  read tool, explicitly-denied tool, mcp tool, thread-granted tool} assert the
  decision. Pin: plan denies mutating above a thread grant; auto keeps an explicit
  `deny` but lifts `shell:*` dangerous-default-deny; ask only escalates a base
  `allow`; normal == `evaluate()` exactly.
- **`resolve_mode`** — config override wins; else live `thread_mode`; else normal.
- **threads_index** — `set/get_thread_mode` round-trip; namespaced id skipped;
  missing entry → normal.
- **exit_plan_mode** — not-in-plan → no-op ToolMessage; in-plan → raises
  `PLAN_APPROVAL`; approve resume switches thread mode to ask + injects plan;
  reject stays plan.
- **Live mid-turn switch** — persist a new mode, assert the next `resolve_mode`
  read reflects it (proves a Shift+Tab during an approval pause takes effect).
- **TUI** — `action_cycle_mode` advances the cycle + repaints; footer badge shows
  the mode left of agent (and is absent in normal); Shift+Tab binding reaches the
  app over ChatInput. Snapshot: a `[PLAN]`/`[AUTO]` footer (stub mode like Spec A
  stubs workspace/version — keep baselines portable).
- **Headless** — `--mode auto` allows a mutating tool without prompting; `--mode
  plan` denies it; `exit_plan_mode` auto-rejects headless.
- **Back-compat** — with mode normal (default), every existing permission test is
  unchanged (`apply_mode(..., "normal", ...) is evaluate(...)`-equivalent).

## Risks / open questions

- **Mid-turn effect granularity** — a Shift+Tab lands on the *next tool
  evaluation*, not the tool already in flight. Documented; acceptable (you can't
  un-run a call already executing). The plan notes this in the `/mode` + Shift+Tab
  help text.
- **Auto + explicit deny** — the corrected `apply_mode` must distinguish an
  explicit `policy.deny` match from the built-in `dangerous_default_deny`; the plan
  carries a dedicated test so Auto can't silently lift a hand-written deny.
- **`exit_plan_mode` misuse outside plan** — guarded by a mode check + only
  instructed in the Plan system-prompt note; harmless no-op otherwise.
- **Shift+Tab terminal support** — some terminals send `shift+tab` as `backtab`;
  the binding registers both (`"shift+tab"` and Textual's `"backtab"` alias) to be
  safe.
