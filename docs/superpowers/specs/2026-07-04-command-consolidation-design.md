# Chat Command Consolidation (19 → 15) + AI Thread Titles

**Date:** 2026-07-04
**Status:** Approved design, pre-implementation
**Depends on:** F28 (first-run onboarding — introduced the `/thread`/`/threads` overlap this removes, and the threads index the titles live in)

## Problem

The chat slash-command surface has grown to 19 commands with real redundancy:
three commands plus an alias manage "which thread am I on" (`/thread`,
`/threads`/`/resume`, `/clear`), `/theme` fully duplicates the `/settings`
theme section (same live-preview + persistence path), and `/help` renders one
flat list that makes the surface feel larger than it is.

## Goal

- **One `/thread` command** covering switch / browse / resume / new.
- **`/theme` removed** (lives in `/settings` only).
- **`/flavour` removed from chat** — command only; all F22 machinery stays
  (the feature returns later in a different form).
- **`/help` grouped by category** in both faces.
- Retired names give a one-line redirect hint instead of "Unknown command".
- **AI-generated thread titles** — new threads get a concise LLM-written
  name (like Claude/ChatGPT) instead of a truncated first message; the
  truncation remains the always-available fallback.

## Non-Goals

- No change to `/model`, `/think` (session-scoped overrides — deliberately
  distinct from `/settings`' persisted defaults), `/capability`, or any other
  surviving command.
- No change to the F22 flavour core: `apply_flavour`,
  `ChatSession.use_flavour`, `all_flavours`, `ziro init --flavour` all stay.
- No change to the TUI **Ctrl+L** binding (it calls the runner directly).
- No change to `--theme` CLI flag, the wizard theme step, or theme persistence.

## Design

### 1. The merged `/thread`

Registered once with aliases `("threads", "resume")`; usage
`/thread [n|id|new]`.

| Invocation | Behavior |
|---|---|
| `/thread` | TUI: push `ThreadPickerScreen` (today's `/threads`). REPL: numbered list. (The old "print current id" is redundant — the header/banner shows it.) |
| `/thread <n>` | Resume the n-th indexed thread (agent-rebuild-first semantics, unchanged). |
| `/thread <id>` | Resume by indexed id; if the id is NOT in the index, fall back to a raw `switch_thread(id)` (preserves unindexed-thread resume, today's `/thread <id>`). Raw fallback replays history the same way (empty for a truly unknown id). |
| `/thread new` | Fresh thread on the same agent (absorbs `/clear`). `new` is reserved: it wins over an indexed thread literally named "new" (ids are `{user}_{agent}_{hex}`, so no real collision). |

Implementation: the existing `_threads` handler absorbs `_thread`'s raw-switch
branch and a `new` branch (delegating to the same logic `/clear` used);
`_thread` and `_clear` handlers deleted. The TUI's `_handle_command` branches
collapse the same way (`thread`/`threads`/`resume` → one branch; `clear`
branch deleted; `action_clear`/Ctrl+L unchanged).

### 2. `/theme` removal

Delete the `_theme` handler + registration, the TUI `theme` branch, and the
`"theme"` entry in the TUI `arg_providers` dict. `app/tui/app.py::_switch_theme`
stays only if the settings path still uses it — if nothing references it after
removal, delete it too (the settings screen applies themes via
`app.tui.theme.apply_theme` directly).

### 3. `/flavour` removal (command only)

Delete the `_flavour` handler + registration. `ChatSession.use_flavour`,
`ApplyFlavourResult`, `active_flavour`, and the F23 footer reading stay —
`/capability` and flavours-on-init still exercise the plane. Tests that test
the *command* are deleted; tests that test the *core* stay.

### 4. Grouped `/help`

`Command` (app/commands/registry.py) gains `category: str = "general"`.
Categories assigned: **session** (agent, user, thread), **config** (model,
think, settings), **tools** (mcp, skills, capability, voice, img),
**transcript** (save), **control** (stop, help, quit). Both help renderers
(`_help` in builtins.py; `_show_help` in the TUI) group by category, one
section per category in the order above, aliases inline:
`/thread (threads, resume)`. The suggestion popup is unchanged.

### 5. Retired-command hints

A `RETIRED_COMMANDS: dict[str, str]` map in `app/commands/registry.py`:

```python
{"clear": "merged into /thread new",
 "theme": "moved into /settings",
 "flavour": "removed — capability bundles return in a future release"}
```

`CommandRegistry.dispatch` (REPL) and the TUI's unknown-command tail both
check it and print `/clear was merged into /thread new` style one-liners
(handled=True, no model turn). Removable in a later release.

### 6. AI-generated thread titles

Threads are currently titled with the first user message truncated to 60
chars — functional, but not the human-readable names Claude/ChatGPT users
expect. New behavior:

- **When:** after a thread's FIRST completed turn on the interactive paths
  (TUI + REPL). Headless `-p`/`chat_once` threads keep the fallback title
  (the process exits immediately; a background call would be killed).
- **How:** a fire-and-forget async task (never blocks or breaks the turn;
  `try/except Exception` throughout) calls the existing summary LLM
  (`get_summary_llm()` — the clean tool-free model compaction already uses)
  with the first user message + first assistant reply (each truncated to
  ~500 chars) and the prompt: *"Give this conversation a short title
  (3–6 words, no quotes, no trailing punctuation). Reply with the title
  only."*
- **Storage:** `threads_index` entries gain `title_source:
  "fallback" | "llm"`. `record_turn` keeps writing the truncated
  first-message title with `title_source="fallback"` (unchanged fallback).
  A new `threads_index.set_title(thread_id, title, source="llm")` upgrades
  it; an `"llm"` title is never overwritten, and generation is attempted
  only while `title_source == "fallback"` (so a failed attempt retries on
  the next turn of that thread, and old fallback-titled threads upgrade
  organically when revisited).
- **Sanitization:** LLM output is whitespace-collapsed, stripped of
  surrounding quotes, capped at 60 chars; empty/failed output → keep
  fallback. Pickers already render titles with `markup=False`, so no
  injection surface.
- **No new config**; rides the existing summary-LLM env/policy. Cost: one
  small LLM call per new interactive thread.

## Command Surface After

`/help /agent /user /thread /model /think /settings /voice /img /mcp
/capability /skills /stop /save /quit` — **15 commands** (down from 19),
aliases: `h`, `threads`, `resume`, `cap`, `halt`, `exit`, `q`.

## Testing

- Update the pinned command-name set in
  `tests/test_commands.py::test_both_entry_points_use_register_builtins`.
- New: `/thread new` mints a fresh thread; `/thread <unindexed-raw-id>`
  falls back to raw switch; `/thread` no-arg lists (REPL) — extend
  `tests/test_onboarding_commands.py`.
- New: grouped help contains each category header exactly once and every
  registered command exactly once (both faces).
- New: each retired name yields its hint and never reaches the model
  (dispatch returns handled).
- Delete: `/theme`-command tests (`tests/test_theme_command.py` — inspect:
  keep any parts testing `apply_theme`/persistence directly), `/flavour`
  command tests in `tests/test_flavours.py` (keep core apply tests),
  `/clear` handler tests.
- TUI snapshot baselines unaffected (no visual change to existing screens).
- Titles: `set_title` upgrades fallback→llm and never downgrades/overwrites
  llm; sanitization (quotes stripped, 60-char cap, empty → fallback kept);
  generation task failure leaves the turn + fallback title intact (stubbed
  summary LLM — no network in tests); headless path generates nothing.

## Branch

Lands directly on `feature/first-run-onboarding` (user decision — this work
ships together with F28).
