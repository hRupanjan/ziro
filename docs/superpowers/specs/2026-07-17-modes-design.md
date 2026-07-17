# Modes (Spec B): Per-Agent, Config-Driven Execution Modes + Shift+Tab

**Date:** 2026-07-17
**Status:** Design — approved for planning
**Scope:** A **per-agent, config-driven** execution-mode system that overlays the
F06 permission layer, is switchable live with Shift+Tab, and supports a
plan-approval gate. Engine + UI. Spec B of the two-spec split (Spec A — TUI chrome
cleanup — shipped in PR #56).

## Goal

Each agent declares its own set of modes in a `modes_policy.yaml` (like
`permissions.yaml` / `guardrails_policy.yaml`). A mode overlays how much the agent
may do without asking. The engine is **generic** over whatever the YAML declares:

- An agent with **no `modes_policy.yaml`** has no modes at all — no Shift+Tab, no
  badge, no overlay. Byte-identical to today (opt-in).
- The shipped `default` (Generalist) agent ships a config with four modes —
  `normal` / `plan` / `auto` / `ask` — built from the four **presets**.
- Any agent can rename, reorder, add, or drop modes, and define custom modes with
  their own permission rules.

`Shift+Tab` cycles through **that agent's** mode list, live (including between the
approval pauses of a plan-execution flow). Switching agents reloads the mode set.

## Non-goals

- No change to the pure `evaluate()` core — modes wrap it.
- No mode for subagents — they run under the parent's already-resolved rights.
- Not in `AgentState` — mode is per-thread runtime state (`threads.json` + config),
  resolved live so a mid-turn switch takes effect on the next tool-eval.

## Config model (`ziro/modes/models.py`)

```python
Preset = Literal["passthrough", "readonly", "confirm", "auto"]
BadgeColor = Literal["steel", "amber", "red", "muted"]

class ModeSpec(BaseModel):
    name: str                              # id, e.g. "plan"; unique within an agent
    label: str | None = None               # footer badge text; default name.upper()
    preset: Preset = "passthrough"         # base behavior on the mutating set
    # Custom overlay globs (applied to ANY qname, higher precedence than the preset):
    deny: list[str] = []
    ask: list[str] = []
    allow: list[str] = []
    plan_gate: bool = False                # this mode enables exit_plan_mode approval
    exec_mode: str = ""                    # plan_gate: mode to switch to on approval (default: config.default)
    note: str = ""                         # system-prompt guidance (empty → nothing injected)
    badge_color: BadgeColor | None = None  # footer badge color; None → hidden badge (a plain "normal")

class ModesConfig(BaseModel):
    version: str = "1"
    enabled: bool = False                  # a MISSING file resolves to this → no modes (opt-in)
    modes: list[ModeSpec] = []             # the cycle order IS this list
    default: str = ""                      # default mode name (empty → first mode, else "normal")
    mutating_globs: list[str] = ["fs_write:*", "shell:*"]

    def by_name(self, name: str) -> ModeSpec | None: ...
    def default_name(self) -> str: ...     # default if set+valid, else first mode's name, else "normal"
    def next_name(self, current: str) -> str: ...  # next in `modes` (wrap); current-not-found → default
```

- **Presets** encode the built-in behaviors so common cases need no globs:
  - `passthrough` — no overlay (the "normal" mode).
  - `readonly` — hard-deny the mutating set (the Plan behavior).
  - `confirm` — force `ask` on mutating tools whose base verdict is `allow` (the Ask behavior).
  - `auto` — force `allow` on mutating tools + turn any base `ask` into `allow`; never lifts an explicit `policy.deny`, only the built-in `dangerous_default_deny` (the Auto behavior).
- **Custom globs** (`deny`/`ask`/`allow` on a `ModeSpec`) let a mode override *any*
  tool, not just the mutating set (e.g. a "safe" mode that `ask`s on `mcp:*`), and
  compose above the preset.

### `AgentProfile.load_modes_config()`

Per-file root fallback like `load_permissions_config()` (`_resolve`: per-agent dir →
project `.ziro` → `~/.ziro` → bundled). **A missing file resolves to
`ModesConfig(enabled=False)`** — the opt-in default (mirrors the plugin-config
default-off precedent). A malformed file → `ModesConfig(enabled=False)` + a loud
warning (fail-safe: don't silently apply a broken overlay).

### Shipped configs

- `app/agents/default/modes_policy.yaml`:
  ```yaml
  enabled: true
  default: normal
  modes:
    - {name: normal, preset: passthrough}
    - {name: plan,   preset: readonly, plan_gate: true, exec_mode: ask,
       badge_color: steel, note: "PLAN MODE: read-only — file writes and shell are
       blocked. Research, then call exit_plan_mode with a concise plan to approve."}
    - {name: auto,   preset: auto, badge_color: red,
       note: "AUTO MODE: your edits and shell commands run without confirmation."}
    - {name: ask,    preset: confirm, badge_color: amber,
       note: "ASK MODE: file writes and shell commands require approval per call."}
  ```
- `researcher`, `researcher_docker`, and any user-scaffolded agent ship **no file** →
  mode-free.

## Engine

### 1. Live mode resolution (`ziro/permissions/mode.py::resolve_mode`)

```
resolve_mode(config) -> str:   # the mode NAME
    conf = config["configurable"]
    if conf.get("mode") in <known names>: return conf["mode"]   # explicit (headless)
    return thread_mode(conf.get("thread_id")) or config-default or "normal"
```

Resolved **per tool-eval** so a mid-turn Shift+Tab (which persists to `threads.json`)
takes effect on the next tool call. The gate then looks up the `ModeSpec` by name in
the agent's `ModesConfig`; an unknown name or a disabled config → a synthetic
`passthrough` spec (⇒ no overlay).

### 2. Generic overlay (`apply_mode`)

```python
def apply_mode(policy, mode, qname, source, thread_grants, durable_grants,
               mutating_globs) -> PermissionDecision:
    mutating = any(fnmatch(qname, g) for g in mutating_globs)

    # (a) custom mode-deny → hard deny (above grants)
    if _matches(qname, mode.deny):
        return deny("mode '%s' denies this" % mode.name)
    # (b) preset readonly → hard-deny mutating (above grants)
    if mode.preset == "readonly" and mutating:
        return deny("read-only in %s mode — use exit_plan_mode" % mode.name)

    d = evaluate(policy, qname, source, thread_grants, durable_grants)

    # (c) custom mode-ask
    if _matches(qname, mode.ask) and d.action != "deny":
        return ask(scope=policy.remember_default_scope)
    # (d) preset confirm on mutating (base allow → ask)
    if mode.preset == "confirm" and mutating and d.action == "allow":
        return ask(scope=policy.remember_default_scope)
    # (e) preset auto (keep explicit policy.deny; lift dangerous-default-deny + ask)
    if mode.preset == "auto":
        explicit_deny = d.action == "deny" and _matches(qname, policy.deny)
        if not explicit_deny and (mutating or d.action == "ask"):
            return allow("%s mode" % mode.name)
    # (f) custom mode-allow (turn a base ask into allow for matched)
    if _matches(qname, mode.allow) and d.action == "ask":
        return allow("mode '%s' allows this" % mode.name)

    return d
```

`passthrough` with no custom globs ⇒ returns `evaluate(...)` verbatim (back-compat).
`evaluate()` is untouched; `_matches` is the same helper `policy.py` uses.

### 3. Two call sites (parity)

`apply_mode` runs at both permission call sites, each resolving the live mode +
`ModeSpec` and **forcing `passthrough` for subagents** (`config` carries
`scoped_skills`):
- `ziro/graph/nodes.py` — inline `dynamic_tool_node` gate (raises the real HITL
  interrupt). The `ModesConfig` reaches the node like `_perm_policy` does (threaded
  from the profile through `make_dynamic_tool_node`).
- `ziro/permissions/hook.py` — `pre_tool` hook (degraded-interrupt parity).

### 4. Plan gate — `exit_plan_mode` (`ziro/modes/tools.py`)

A core tool registered **only when the agent has at least one `plan_gate` mode**
(else omitted, so an agent without a plan mode never sees it). It reads the live
mode; if the current `ModeSpec.plan_gate` is false → guard no-op message. Else raises
`InterruptKind.PLAN_APPROVAL` with the plan. On **approve** →
`set_thread_mode(thread_id, spec.exec_mode or config.default_name())` and inject
"Plan approved — proceeding in <exec> mode:\n<plan>"; on **reject** → stay, return
the reviewer's note. TUI `PlanApprovalModal` / REPL y-N / headless auto-reject.

### 5. System-prompt note

`make_agent_node` (top-level turns only) appends `resolve_spec(config).note` when
non-empty — from the mode's YAML `note`, so an agent controls its own wording.

## UI

- **Shift+Tab** — `Binding("shift+tab"/"backtab", "cycle_mode", priority)`.
  `action_cycle_mode` → `runner.set_mode(modes_config.next_name(current))`; a no-op
  when the agent's modes are disabled/empty. Persists + repaints. Works while busy
  (flips persisted state + badge; the live gate picks it up next tool-eval).
- **Footer badge** — left of `agent:`, showing `spec.label` in `spec.badge_color`;
  **hidden** when the mode's `badge_color is None` (a plain passthrough) so a
  mode-free or normal-mode session looks exactly like today.
- **REPL** — `/mode [name]` (no arg: current + the agent's list). Rejects a name not
  in the agent's modes.
- **Headless** — `--mode <name>` on `main.py` + `chat_once` (validated against the
  resolved agent's modes; unknown/omitted → the agent's default).

## Per-thread persistence + agent switch

- `threads_index.set_thread_mode`/`thread_mode` store the mode **name** (default
  `"normal"`; namespaced `::` ids skipped) — as before.
- On `/agent` switch (`switch`/`rebuild_for_agent`), if the stored mode name is not
  in the new agent's `ModesConfig` → reset to the new agent's `default_name()`. The
  runner reloads `modes_config` from the new profile.

## Testing

- **Config model** — `by_name`/`default_name`/`next_name` (wrap, unknown→default);
  `load_modes_config` missing→disabled, malformed→disabled+warning, shipped `default`
  agent parses to 4 modes.
- **`apply_mode` matrix** — for `passthrough`(==evaluate), `readonly`(deny mutating
  above grants), `confirm`(escalate allowed mutating), `auto`(allow + keep explicit
  deny), and a **custom mode** (`ask:["mcp:*"]`, `deny:["shell:*"]`, `allow:[...]`)
  × {mutating, read, mcp, explicitly-denied, granted} tools.
- **resolve_mode** — explicit config wins; else live thread_mode; else default.
- **Opt-in** — an agent with no config: `apply_mode(passthrough) == evaluate`;
  Shift+Tab no-op; no `exit_plan_mode` registered; no badge.
- **Plan gate** — registered only with a `plan_gate` mode; approve switches to
  `exec_mode` + injects; reject stays; headless auto-rejects.
- **Agent switch** — a stored mode absent from the new agent resets to its default.
- **UI** — cycle advances over the agent's list + repaints; badge shows label/color,
  hidden for passthrough; snapshots stub a fixed mode (Spec A portability fixture).
- **Back-compat** — every existing permission test unchanged (disabled/passthrough).

## Risks / open questions

- **Mid-turn granularity** — a switch lands on the *next* tool-eval, not the call in
  flight. Documented in the `/mode` + Shift+Tab help.
- **Auto vs explicit deny** — `apply_mode` distinguishes `policy.deny` from
  `dangerous_default_deny` (dedicated test) so Auto can't lift a hand-written deny.
- **Custom-glob precedence** — a mode's `deny` is a HARD deny above grants (like a
  readonly preset); `ask`/`allow` compose above the preset but below a deny. The test
  matrix pins each rung.
- **Name collisions on agent switch** — handled by the reset-to-default rule.
- **exit_plan_mode misuse** — guarded by the live-mode `plan_gate` check; only
  instructed via the plan mode's `note`.
