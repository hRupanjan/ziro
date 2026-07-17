# TUI Chrome Cleanup (Spec A)

**Date:** 2026-07-17
**Status:** Design — approved for planning
**Scope:** Cosmetic / chrome layer of the Textual TUI (`app/tui/`). No graph or
`AgentState` change. Read-only widgets + one thread-id generation change + one
CLI flag alias.

This is **Spec A** of a two-spec split. **Spec B — Modes (Plan gate + Ask/Auto
presets + Shift+Tab)** is deferred to its own design/plan/implement cycle
because it touches the F06 permission layer and adds an approval-gate interrupt
flow (engine work), not chrome. Spec A ships first.

## Goal

Move the TUI toward the cleaner, quieter look of the grok / claude CLIs: a
grok-style three-region header (workspace left, identity+version center,
context right), an off-by-default sidebar, a single top-right context
indicator with a hover gauge, opaque UUID thread ids, a live terminal tab
title, and a copy-paste resume hint on exit.

## Non-goals

- Modes (Plan/Auto/Ask, Shift+Tab) — Spec B.
- Any change to the REPL (`--no-tui`) or headless (`-p`/`chat_once`) paths
  beyond the new `--resume` alias and the pure-UUID thread id.
- Theme/palette changes — the carbon theme and `app/tui/theme.py` are untouched;
  every new widget reads colors from `active()` like the existing ones.

## The six pieces

Each is independent — any one can ship or be cut without the others.

### 1. Header redesign — grok-style three regions

Replace the single-line `HeaderBar` (`app/tui/widgets.py`) with a
`Horizontal` container `#header` holding three read-only `Static`s:

| Region | Widget | Content |
|---|---|---|
| Left | `HeaderWorkspace` | Workspace path from `resolve_workspace_root()`, middle-truncated to fit (e.g. `d:\…\deepagent_test`). |
| Center (`width: 1fr`) | `HeaderIdentity` | `ZIRO v<ver> · <flavour> › <agent> / <model> (<provider>) · think: <effort>` — today's identity string plus a version badge. |
| Right | `ContextBadge` | `<used> / <budget>` compact count (e.g. `25K / 500K`). |

- **Version** from `importlib.metadata.version("ziro-core")`, resolved once at
  import and cached; falls back to `"dev"` on `PackageNotFoundError` (editable
  install without metadata). Baked into the center string.
- **Truncation** — `HeaderWorkspace` middle-ellipsizes so the drive + basename
  stay visible (`d:\…\deepagent_test`); on a very narrow terminal the left
  region shrinks first, center next, right (context) is never dropped.
- All three subscribe to the `UIStore` fields they paint (identity → `agent_name`
  / `flavour` / `model` / `effort` / `provider` / `theme`; context → `used_tokens`).
  `HeaderWorkspace` is static after mount (workspace is fixed per session).
- The accent rule under the header (stylesheet `#header` border-bottom) is kept.

`escape_markup` (every `[` → `\[`) is applied to workspace path, agent, model,
flavour, provider, effort — same injection guard the current header uses.

### 2. Context bar — single source, hover gauge

- `ContextBadge` (the right header region) shows the absolute count
  `<used> / <budget>` always (once `used_tokens` is known; hidden until then).
  `budget` is the usable input budget from the same `resolve_budget_gauge`
  math the old meter used.
- **Hover gauge** — `ContextBadge.tooltip` (Textual's native tooltip) is set to
  the multi-line gauge string: the `▰▱` bar + `<pct>% · compaction at <trigger>%`.
  Recomputed on each `used_tokens` change. Textual renders it on mouse hover with
  no extra wiring.
- **Remove** the bottom-right `ContextMeter` widget and its mount site — the
  badge is the single source, so the number is never shown twice. `read_total_tokens`
  and `resolve_budget_gauge` are reused verbatim (the extraction/​budget logic is
  not touched, only where it renders).

### 3. Thread IDs → pure UUID

`ziro/runtime/runner.py`: both the `__init__` new-thread branch (line ~217) and
`new_thread()` (line ~726) change from
`f"{user_id}_{agent_id}_{uuid.uuid4().hex[:8]}"` to `uuid.uuid4().hex` (32-char
opaque id).

- Thread ids are treated as opaque strings throughout (`threads_index.py` keys on
  them, checkpoints key on them, the store keys memory on `configurable` fields
  not the id). The plan MUST grep for any code that splits a thread id on `_` to
  recover user/agent and confirm none exists (design assumption: none — verified
  no splitter in the initial scan).
- Subagent thread ids (`{parent}::sub::{agent}::{n}`) are unaffected — they wrap
  whatever the parent id is; a pure-UUID parent works identically.
- Existing `<user>_<agent>_<hex>` threads on disk keep resolving (opaque match) —
  no migration needed; only newly-minted ids change shape.

### 4. Terminal tab title

Set the host terminal's tab/window title via Textual's native `App.title` /
`App.sub_title` (Textual writes the OS title from these — no manual OSC escape,
so it stays correct on Windows Terminal / xterm / tmux).

- `self.sub_title = "ziro"`; `self.title = <thread title>` when the thread has a
  generated/fallback title, else `"ziro"` (avoids `— ziro` with an empty left).
- Updated at: engine attach, thread switch (`_switch_worker`), and when the
  background AI thread-title lands. Title text comes from `threads_index` (the
  same source the thread picker shows); `escape` is not needed (OS title, not markup).

### 5. Footer thread toggle

- The footer keeps `agent · model · tokens`. The `thread: <id>` segment is gated
  behind a new `ui_prefs` boolean `show_thread_in_footer`, **default `False`**.
- `StatusFooter.set_session` reads the flag and omits the thread segment when off.
- `/settings` gains a row to toggle it (TUI `SettingsScreen` + REPL section);
  persisted to `data/ui_prefs.json` via `app/core/ui_prefs.py` alongside the theme
  pref. Changing it repaints the footer live (watch the pref or repaint on the
  settings-commit boundary — footer repaint is cheap, no rebuild).

### 6. Sidebar toggle + resume-on-exit

- **Sidebar toggle** — `SidePane` (right pane: todos / active tools / active
  plugins) is hidden by default. `Ctrl+G` and the `/sidebar` command toggle its
  `display`. State is session-only (no persistence — default off every launch, as
  specified). When both the sidebar and the (now-removed bottom meter) are absent,
  the right pane collapses entirely for the minimal grok/claude look.
  - New `Binding("ctrl+g", "toggle_sidebar", "Sidebar", show=False)` and
    `action_toggle_sidebar`. `/sidebar` registered in `app/commands/builtins.py`
    (tools category), dispatched via the existing local-command path so it works
    mid-turn.
- **Resume hint** — after `app.run()` returns in `_launch_tui` (`app/main.py`),
  print one line to stdout: `Resume:  ziro --resume <thread-id>`. Printed after the
  TUI tears down (main thread, post-run — never from the graph bg thread).
- **`--resume` flag** — `main.py`'s arg parser gains `--resume` as an alias of
  `--thread` (same dest); if both given, they must agree or `--resume` wins (pick
  one rule in the plan). `chat_once` is out of scope (keeps `--thread` only).

## Architecture / data flow

No new state channels. Everything reads existing `UIStore` reactive fields and
existing helpers:

```
resolve_workspace_root() ─────────────► HeaderWorkspace (static)
importlib.metadata.version ──┐
UIStore identity fields ─────┴────────► HeaderIdentity (watch)
UIStore.used_tokens ──► read_total_tokens ─► resolve_budget_gauge ─► ContextBadge
                                                              └─► ContextBadge.tooltip (gauge)
threads_index title ──────────────────► App.title / sub_title (terminal tab)
ui_prefs.show_thread_in_footer ───────► StatusFooter.set_session
session flag sidebar_visible ─────────► SidePane.display  (Ctrl+G / /sidebar)
runner: uuid.uuid4().hex ──────────────► thread_id (opaque)
main.py post-run ─────────────────────► stdout "Resume: ziro --resume <id>"
```

## Testing

- **Snapshot regression** — the header/footer layout change and the removed
  bottom meter are covered by regenerating the `pytest-textual-snapshot`
  baselines (`tests/test_tui_snapshots.py --snapshot-update`) and eyeballing the
  diff (three-region header present, no bottom meter, sidebar hidden by default).
- **Unit** —
  - `ContextBadge`: count formatting (`25K / 500K`) + tooltip string reveals the
    gauge; hidden until `used_tokens` set.
  - `HeaderWorkspace`: middle-truncation keeps drive + basename; injection-safe.
  - `runner`: `new_thread()` / init produce a 32-char hex with no `_`.
  - `StatusFooter`: thread segment present iff `show_thread_in_footer` true.
  - `/sidebar` + `action_toggle_sidebar`: flips `SidePane.display`, default off.
  - `main.py`: `--resume X` resolves to the same thread as `--thread X`; exit
    prints the resume line with the current thread id.
- **Demo** — `app/tui/demo.py`'s `ScriptedRunner` peek still renders (used to
  visually confirm the new header + hidden sidebar without the real engine).

## Risks / open questions

- **Header width on narrow terminals** — three regions can crowd. Mitigation:
  left region shrinks first (middle-ellipsis), context never dropped. If still
  tight, the plan may collapse `think:`/provider from the center string under a
  width threshold. Snapshot at 80-col to check.
- **Version metadata in editable installs** — `importlib.metadata.version` may
  raise `PackageNotFoundError`; fall back to `"dev"`. (Confirm the workspace wheel
  actually exposes `ziro-core` metadata under `uv sync`; if not, a `__version__`
  constant in `ziro/__init__.py` is the fallback source.)
- **Pure-UUID thread ids** — assumes nothing parses user/agent out of the id.
  Verified none in the initial scan; the plan re-greps before changing. Old ids
  keep working (opaque).
