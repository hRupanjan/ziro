# Reactive, Event-Based TUI + UI Peek — Design

**Date:** 2026-06-30
**Status:** Approved (brainstorming) — pending implementation plan
**Scope:** `app/tui/` (the F12 Textual front-end) and its tests.

## Problem

The TUI repaints **imperatively**. `app/tui/app.py` hand-calls `_refresh_footer()`,
`_refresh_usage()`, `SidePane.update_state()`, `StatusFooter.update_usage()`,
`HeaderBar.set_session()`, `ContextMeter.update_usage()`, `WorkingIndicator.start/stop()`
from many event handlers. State lives spread across widgets; keeping every widget in
sync after a turn / `/agent` / `/model` / `/think` / `/thread` switch is manual and
error-prone, and there is no single source of truth.

Two goals:

1. **Fully reactive + event-based** — events flow in as typed messages, mutate one
   observable state store, and reactive watchers repaint the affected widgets
   automatically. No hand-called `update_*`.
2. **Fully inspectable UI** — the running UI can be *seen*: driven live in a browser
   (Playwright) and captured as committed SVG snapshots for regression in CI.

## Decisions (from brainstorming)

- **Reactive depth:** central reactive **state store** mutated **only** via typed
  Textual `Message`s. (Idiomatic Textual: messages in → store mutation → reactive
  watchers repaint.)
- **Store scope:** *state-bearing data only*. Transcript token-streaming and the
  slash-suggestion popup stay imperative — they are interaction mechanics, not derived
  state.
- **UI peek:** **both** `pytest-textual-snapshot` SVG baselines **and** live
  `textual serve` + Playwright.
- **Serve target:** **both** — a scripted, deterministic demo harness as the default
  served app, with a `--real` opt-in to serve the live engine.

## Architecture

One direction of flow:

```
turn / stream / session events ─► typed Messages ─► UIStore (reactive) ─► watch_* ─► widgets repaint
                                     post_message      single source       auto
```

- **`UIStore`** — one non-visual object holding all state-bearing UI data as Textual
  `reactive()` fields. Lives on the `App`. Nothing else owns session state.
- **Messages** — typed `textual.message.Message` subclasses are the *only* way state
  mutates. `app.py` handlers and the stream sink post them; a single set of
  `on_<Message>` handlers fold each into the store.
- **Widgets** — pure functions of store slices. Each `watch_`es its bound reactive(s)
  and repaints. No widget reads the runner; no handler calls `widget.update_*()`.

The manual `_refresh_footer` / `_refresh_usage` helpers and the scattered `update_*`
call sites are deleted, replaced by store mutations via messages.

## Components

### `app/tui/store.py` — `UIStore`

A dedicated reactive holder (unit-testable without mounting the App). Fields:

- **session:** `agent_name`, `agent_id`, `model`, `thread`, `effort`
- **lifecycle:** `busy`, `turn_active`, `build_ready`, `startup` (dict)
- **content:** `todos` (list), `active_tools` (list[str]), `used_tokens` (int | None)
- **chrome:** `theme`

### `app/tui/messages.py` — typed events

`SessionSwitched`, `TurnStarted`, `TurnEnded`, `TokenStreamed`, `StateChanged`
(todos / active_tools / usage), `StartupTicked`, `ThemeChanged`, `BusyChanged`,
`ApprovalRequested`. The stream sink (`_on_event` / `_on_event_cross`) translates raw
stream dicts into these messages instead of poking widgets directly. Cross-loop posting
uses `post_message` / `call_from_thread` (thread-safe), which *simplifies* the current
direct-widget-mutation-from-the-graph-thread path.

### Widgets — reactive bindings

Render logic unchanged; inputs become reactive:

- `HeaderBar`, `StatusFooter` → watch session + usage + startup slices
- `SidePane` → watch `todos` + `active_tools`
- `ContextMeter` → watch `used_tokens` (+ configured model / cfg)
- `WorkingIndicator` → watch `busy` / `turn_active`

**Unchanged (imperative, by decision):** `TranscriptLog` token streaming + scroll-follow,
and `CommandSuggestions` matching/windowing.

### `app/tui/demo.py` — scripted harness

Builds `DeepAgentTUI` with a `ScriptedRunner` (extends the test fake runner) that emits
canned tokens, todos, active-tools, usage, and an approval modal on a timeline.
Deterministic — no keys, no network, no torch (must not import the graph stack).

- `python -m app.tui.demo` — run locally
- `textual serve "python -m app.tui.demo"` — serve for browser / Playwright
- `--real` flag — serve the actual engine (manual end-to-end checks only)

## UI Peek / Testing

- **`pytest-textual-snapshot`** (new dev dep): snapshot tests render named app states
  (idle, streaming, modal open, busy, side-pane populated, context-meter hot) to **SVG**
  baselines committed under `tests/__snapshots__/`; CI diffs them.
- **Live Playwright peek:** `textual serve` the demo harness → drive via the Playwright
  MCP (navigate localhost, screenshot PNG, click, type). Runbook in `docs/tui-peek.md`.
- **Existing `run_test` / Pilot tests** stay and extend: assert on **store reactive
  values** (deterministic) instead of scraping `last_text`; keep `last_text` asserts
  where they verify actual rendering.

### Snapshot determinism

Pin terminal size + theme; freeze the spinner frame and any time-derived text in
snapshot runs, so baselines are stable.

## Migration (incremental, test-green throughout)

1. Add deps (`pytest-textual-snapshot`) + `docs/tui-peek.md` + demo harness + serve
   runbook. Capture **first SVG baselines of the current UI** (lock behavior before the
   refactor).
2. Introduce `UIStore` + `messages.py`; wire the store onto the `App`; widgets gain
   reactive bindings **alongside** the existing `update_*` (no behavior change yet).
3. Flip event handlers + `_on_event` to post messages / mutate the store; delete the
   `update_*` call sites and `_refresh_*` helpers.
4. Re-point Pilot tests to store assertions; re-baseline snapshots.
5. Remove dead imperative code; `mypy .` green.

Each step keeps `pytest tests/test_tui.py` and the snapshot suite green.

## Risks / Notes

- **Cross-loop marshalling** (`_on_event_cross`, `_approve_cross`) stays; switching to
  `post_message` is thread-safe and removes ad-hoc `call_from_thread` widget pokes.
- **Snapshot flakiness** — mitigated by pinning size/theme and freezing the spinner /
  time.
- **No torch in the demo path** — the shell is already torch-free; the harness must keep
  it that way so `textual serve` and `save_screenshot` stay fast and offline.
- **Approval modal + suggestion popup** focus/`check_action` logic is unchanged — the
  refactor touches state plumbing, not the modal/nav rules already covered by tests.

## Out of Scope

- No graph topology or `AgentState` change.
- No change to transcript streaming UX or suggestion-popup behavior (only their state
  plumbing where it overlaps the store — which is none, by the Q3 decision).
- Voice, MCP panel, skills panel internals unchanged beyond receiving session/theme via
  the store where they already read it.
