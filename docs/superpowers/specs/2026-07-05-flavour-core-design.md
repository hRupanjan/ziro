# Flavour as Top-Level Container — Core

**Date:** 2026-07-05
**Status:** Approved design, fast-mode
**Branch:** `feature/chat-experience-n2`
**Context:** Second of three flavour specs (after thread-deletion). Absorbs N2.
Followed later by the flavour shared-persona spec.

## Problem & Goal

Agents, threads, and memory are currently flat and per-agent. We want a
**flavour** to be the top-level container selected before a chat session: it
scopes which agents you see, which threads exist, and one shared memory — and
gives its agents a common behavioural baseline so switching agents inside a
thread is safe by construction. This dissolves N2 (agent-switch continuity)
entirely.

Decisions already locked (from design):
- **Scope-only** selection (no file mutation / no capability install at select
  time). F22's `ziro init --flavour` stays the separate bake-into-a-project tool.
- **Memory per `(user, flavour)`** — all a flavour's agents share one memory.
- **Launch-only**, `/flavour` switches by re-scoping to a fresh session-world.
- **Fresh start**, done safely (rename legacy data to `.bak`, never silent wipe).
- **Skip the flavour step when trivial** (one flavour / resolved), like the agent step.
- Overlay is **flavour-wide (`shared_policies`) + per-agent (`policies`)**.

## Non-Goals

- The shared-**persona** overlay (the "same taste" system-prompt layer) — that is
  the next spec. This spec ships the *policy* overlay + scoping; agents in a
  flavour are behaviourally *safe* to switch between (shared memory, shared
  policies) even before personas are unified.
- Migrating existing per-agent data (we start fresh).
- Capability install at flavour-select (scope-only; a missing capability
  degrades like `/voice` today).
- Mid-session light flavour rebind — `/flavour` is a full re-scope, not a rebind.

## The bundled flavours (replaces the old single-agent presets)

`flavours/chat.yaml`, `flavours/research.yaml`, `flavours/safe.yaml`:
- **chat** — `agents: [default]`, `default_agent: default`, standard behaviour.
- **research** — `agents: [researcher, researcher_docker]`,
  `default_agent: researcher`, `shared_policies` enabling webfetch/shell and
  lighter guardrails; the one flavour with an in-flavour agent choice.
- **safe** — `agents: [default]`, `shared_policies`
  (`guardrails_policy.yaml: {enable_input_guard: true, enable_output_guard: true}`).

The old `coder/guarded/minimal/research/voice-assistant` files are removed;
`ziro init --flavour` and its tests move to the new set. (F22 `apply_flavour`
logic is otherwise unchanged — it still reads `agents`/`policies`/`capabilities`.)

## Architecture

### 1. Manifest extension

`FlavourManifest` gains `shared_policies: dict` (`{"<file>.yaml": {overrides}}`)
applied to **every** member agent. `policies` (per-`<agent>/<file>`) stays for
fine-tuning; per-agent wins over shared on a key clash. `load_flavour` parses it.

### 2. Runtime overlay (scope-only, in-memory)

- **`app/core/flavour_runtime.py`** — process-level active flavour:
  `set_active_flavour(manifest: FlavourManifest | None)` / `active_flavour() ->
  FlavourManifest | None`. Set once at session start (and on `/flavour`). Fixed
  per session, so a process-global is appropriate (mirrors the active-theme
  singleton). Config-free, torch-free.
- **Overlay at the loader boundary:** the `app/core/config.py` policy loaders
  (`load_shell_config`, `load_policies`/guardrails, `load_webfetch_config`,
  `load_voice_config`, … — whichever a flavour may target) gain an optional
  `overrides: dict | None` merged onto the parsed YAML **dict** before the config
  object is built (`{**file_dict, **overrides}`). `AgentProfile.load_<policy>()`
  computes the overrides for `(agent_id, filename)` from `active_flavour()`
  (`shared_policies[file]` merged under `policies[f"{agent}/{file}"]`) and passes
  them in. No files are mutated. When no flavour is active, `overrides` is `{}` →
  byte-identical to today. Each targeted loader gets a focused test; the
  implementer confirms the parse-then-build shape per loader.
- **Agent filtering:** `list_agent_profiles(flavour: str | None = None)` returns
  only the flavour's `agents` when a flavour is named (else today's full list).
  `select_profile` / the agent picker / `/agent` all honour the active flavour so
  an out-of-flavour agent is never selectable.

### 3. Launch flow

- `app/onboarding/flow.py`: new `Step.FLAVOUR`; `FlowState` gains
  `flavour: str | None`, `flavour_count: int`. `compute_steps` inserts FLAVOUR
  after USER and before THREAD, shown only when `flavour is None` and
  `flavour_count >= 2` (skip-when-trivial). `apply_flavour_choice(state, name)`
  sets `state.flavour`, sets the process active flavour (so downstream agent/
  thread counts are flavour-scoped), and refreshes `thread_count` (now
  flavour-scoped) + `agent_count` (the flavour's agents). `finalize` returns
  `(user, flavour, agent, thread)`. `build_initial_state` resolves `--flavour` /
  `last_flavour(user)`; a `--flavour` flag pre-resolves the step.
- **`last_flavour` per user** in `users.json` (`users.set_last_flavour(user,
  name)` / `last_flavour(user)`); remembered so returning users skip the step.
- **`FlavourPickerScreen(ModalScreen[str | None])`** — mirrors
  `AgentPickerScreen` (name · description · agent-count); centered overlay,
  Esc/`__back__` handled like the others. Console: a flavour prompt in
  `run_flow_console` mirroring the agent prompt.
- **Engine build:** `TurnRunner`/`ChatSession` gain a `flavour: str | None`
  param → resolve the manifest, `set_active_flavour(manifest)` before building
  the graph, and thread `flavour` into the runnable config + memory/thread scope.
  `--flavour` CLI flag added; headless `-p`/`chat_once` accept `--flavour` (else
  `last_flavour` / the single/default flavour) so they stay non-interactive.

### 4. Memory + thread scoping

- **Memory:** the runnable config carries `flavour`; `app/graph/nodes.py`'s
  `load_memories` and the `save_memory` tool key on `("memory", user, flavour)`
  (via `cfg["flavour"]`). This **replaces** both the per-agent `agent_id` key and
  the superseded `memory_scope`/`owner_agent` logic from `0cfcb99` (removed).
  `MemoryStore`'s namespace param becomes the flavour. A missing `flavour` in the
  config (subagents, legacy) falls back to the agent_id key so nothing crashes.
- **Threads:** `threads.json` entries gain a `flavour` field. `record_turn(...,
  flavour=…)` writes it; `threads_for(user, flavour=None)` filters by flavour
  when given. The launch/`/threads` pickers and `compute_steps`' thread_count use
  the flavour filter. thread_id stays `{user}_{agent}_{hex}`; the flavour lives in
  the entry + config (recovered on resume from the entry).
- **N2 reconciliation:** the *keep-the-thread-on-agent-switch* behaviour from
  `0cfcb99` STAYS (correct under flavours — same flavour, same memory). Its
  `owner_agent`/`memory_scope` mechanism is REMOVED (flavour keying supersedes).
  The `owner_agent` helper is deleted if it has no other consumer.

### 5. `/flavour` command

Returns to the surface (removed in consolidation). `/flavour` lists flavours;
`/flavour <name>` re-scopes the session to that flavour: `set_active_flavour`,
rebuild under its default agent, switch the memory + thread scope, start a fresh
thread, and persist `last_flavour`. A heavier `/user` (whole-world swap). Added
to `SAFE_WHILE_BUSY_COMMANDS`; mid-turn switch defers via the existing
`_defer_or_run`. TUI: a `FlavourPickerScreen` for the no-arg form (like `/agent`).

### 6. Fresh start (safe)

On first launch under the new version, `threads_index` detects a legacy index
(entries lacking `flavour`) and renames the file to `threads.json.pre-flavour.bak`
(atomic rename, never a delete), starting the flavour-scoped index clean. Old
memory rows under `("memory", user, agent)` are simply never read again under the
flavour key (orphaned, not deleted). A one-time stderr/transcript notice explains
it and points at the `.bak`. `ZIRO_RESET_FLAVOUR=1` (or a `ziro reset` follow-up)
can hard-clear if the user wants — out of scope here.

## Testing

- Manifest: `shared_policies` parsed; per-agent overrides win over shared.
- Overlay: with an active flavour, a targeted loader returns the merged config;
  no active flavour → identical to today; **no file is written** (assert the
  policy files on disk are untouched after a session).
- Agent filtering: `list_agent_profiles("research")` == `[researcher,
  researcher_docker]`; `select_profile`/picker never surface an out-of-flavour
  agent.
- Flow: `compute_steps` inserts FLAVOUR correctly (skip on 1 flavour / resolved /
  `--flavour`); `finalize` 4-tuple; `last_flavour` remembered + auto-applied;
  agent/thread counts become flavour-scoped after `apply_flavour_choice`.
- Memory: `load_memories`/`save_memory` key on `("memory", user, flavour)`; a
  config without `flavour` falls back to agent (no crash); switching agents in a
  thread keeps the same flavour memory.
- Threads: `record_turn` writes `flavour`; `threads_for(user, "research")`
  filters; deletion (spec 1) still works with the flavour dimension.
- Fresh start: a legacy index → renamed `.bak`, fresh index; idempotent (second
  launch doesn't re-bak).
- `/flavour <name>` re-scopes (new agent set, memory, fresh thread) and persists
  last_flavour; `/flavour` no-arg opens the picker (TUI) / lists (REPL).
- N2: `owner_agent`/`memory_scope` removed with no dangling references; the
  sticky-thread agent switch still keeps the thread.
- Snapshots for `FlavourPickerScreen`; full sweep + `mypy app` green; torch/
  config-free guards hold (flow + screens); headless contracts unchanged.

## Phases (build order)

- **Phase A — the flavour object:** manifest `shared_policies`; the 3 bundled
  flavours (+ remove old, update `ziro init` + its tests); `flavour_runtime`
  (active flavour); loader `overrides` param + `AgentProfile` overlay;
  `list_agent_profiles(flavour=)` filtering. Ships a working overlay with no UI.
- **Phase B — selecting a flavour:** `Step.FLAVOUR` + `FlowState` + `finalize`
  4-tuple; `FlavourPickerScreen` + console prompt; `last_flavour`; `--flavour`
  flag + engine `flavour` param; `_launch_tui`/`run_flow_console`/`chat_once`
  wiring. Ships end-to-end selection (memory/threads still agent-keyed until C).
- **Phase C — scoping + switch + fresh start:** memory re-key to flavour;
  threads `flavour` field + filtering; fresh-start `.bak`; `/flavour` command;
  N2 reconciliation (remove `owner_agent`/`memory_scope`). Ships the full model.
