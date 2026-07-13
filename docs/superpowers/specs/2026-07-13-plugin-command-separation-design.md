# Plugin-command separation (`#`) + cleaner plugin sheet + smoother macro flow

**Date:** 2026-07-13
**Status:** Design — approved for planning
**Scope:** `app/commands/` + `app/tui/` (+ `app/main.py` REPL dispatch). No graph / `AgentState` change.

## Problem

The slash palette and `/help` mix two fundamentally different things:

- **Core/native commands** — control actions handled by the driver loop *before* the
  LLM (`/help`, `/quit`, `/model`, `/settings`, `/mcp`, `/plugins`, `/thread`, …).
- **Plugin commands** — Claude-Code plugin `commands/*.md`, surfaced as **prompt
  macros** (`register_plugin_prompt_commands`). `/<plugin>:<name>` expands a Markdown
  template into a message and runs a normal agent turn (`ralph-loop:cancel-ralph`,
  `caveman:cs-caveman`, `feature-dev:feature-dev`, …).

Three pain points reported:

1. **Mixed palette.** Core and plugin commands share one `/` list, so the sheet is
   noisy and hard to scan — especially a plugin like `ralph-loop` that ships several
   commands.
2. **Unreadable plugin listing.** The many plugin commands are a flat list with no
   grouping; hard to tell which plugin owns what.
3. **Plugin-command flow feels broken.** Typing `/ralph-loop:cancel-ralph` "goes to
   the agent" with no acknowledgement, and a fully-typed command needs *two* Enters
   (the first only completes the highlighted suggestion). It reads as "did nothing."

**Key reframing (verified):** a plugin command *is* a Markdown instruction template —
`cancel-ralph.md`'s body literally says "check if `.claude/ralph-loop.local.md`
exists, `rm` it, report the iteration." Handing that to the agent, which then executes
it with its tools, **is** the correct Claude-Code plugin model. There is no separate
plugin "runtime" to execute these. So the fix is not a new execution path — it is
**separation, clarity, and a smoother invocation flow.**

## Goals

- **G1** — Core commands live under `/`; plugin commands live under a new `#` trigger,
  each with its own palette. `/` stops listing/running plugin commands (redirect hint
  instead).
- **G2** — The `#` palette (the "plugins sheet") groups commands under their owning
  plugin, cleanly aligned.
- **G3** — Plugin-command invocation is smooth and legible:
  - **Enter** on `#plugin:cmd [extra]` runs it **on the first Enter** as an agent turn,
    with a clean transcript label (`▶ plugin · ralph-loop:cancel-ralph`) instead of the
    raw expanded blob. Trailing text becomes the macro's `$ARGUMENTS` ("attach to the
    task").
  - **Tab** on a highlighted `#plugin:cmd` expands the **full template text** into the
    input box for editing before sending.

## Non-goals

- No plugin *runtime* / local execution of plugin commands — they remain prompt macros
  that run as agent turns.
- No change to plugin discovery, trust/consent, install, or the `/plugins`
  management command (that stays under `/` as a core command — it manages plugins, it
  is not itself a plugin command).
- No graph, `AgentState`, or checkpoint change.

## Design

### 1. Registry: tag commands by origin

`Command` (`app/commands/registry.py`) gains two fields:

```python
source: str = "builtin"        # "builtin" (core) | "plugin"
template: str | None = None    # raw prompt-macro template, set for plugin commands only
```

- `register_builtins` leaves the defaults (`source="builtin"`, `template=None`).
- `make_prompt_command` / `register_plugin_prompt_commands`
  (`app/commands/prompt_macros.py`) set `source="plugin"` and stash the **raw**
  `template` on the `Command` so the TUI can expand it on Tab without re-reading disk.

`CommandRegistry` gains two filtered views over its existing `all()`:

```python
def core_commands(self)   -> list[Command]:  # source == "builtin"
def plugin_commands(self) -> list[Command]:  # source == "plugin"
```

An explicit `source` flag is the single discriminator every surface reads (palette,
`/help`, `#help`, dispatch), so the split can never drift. (Plugin macro names already
carry a `:`, but an explicit field beats string-sniffing.)

### 2. Two triggers, two palettes

**`CommandSuggestions.update_for`** (`app/tui/widgets.py`) learns the leading char:

- starts with `/` → suggest **core** commands only.
- starts with `#` → suggest **plugin** commands only, grouped (§3).
- else → hide.

The widget holds both lists (or reads the registry views); `_compute` branches on the
first char. Argument-mode completion (`/model <id>`, `/agent <id>`) is unchanged and
only applies to `/`.

**Submit routing.** A `#`-prefixed line is dispatched as a plugin command:

- **TUI** — `on_chat_input_submitted` → `_dispatch_line` → `_handle_command` accept a
  leading `#` as well as `/`. `_handle_command` looks the name up via
  `plugin_commands()` and runs it through the prompt-macro path
  (`_run_registry_command`, which already handles `pending_human`).
- **REPL** — `CommandRegistry.dispatch` accepts a leading `/` **or** `#` and enforces
  **trigger ↔ source matching** (below). `app/main.py`'s unknown-command branch is
  widened from `startswith("/")` to also cover `#`.

**Trigger ↔ source enforcement** (both surfaces, one rule in `dispatch`):

| Typed | Command source | Result |
|---|---|---|
| `/name` | builtin | run |
| `/name` | plugin | **redirect hint** — "plugin commands now use `#name`" |
| `#name` | plugin | run |
| `#name` | builtin | **redirect hint** — "`name` is a core command; use `/name`" |
| `/name` or `#name` | not found | `handled=False` → treated as plain text |

Exact-match-or-text is preserved end to end: `#not-a-command` (or a message that merely
*starts* with `#`, e.g. `#1 priority is…`) falls through as a normal message to the
agent, exactly as an unknown `/…` does today. The `#`-palette popup simply shows no
matches and hides for such input.

The old `/plugin:cmd` → run behavior is **removed** (full redirect, per decision). The
redirect reuses the existing `RETIRED_COMMANDS`-style one-line hint mechanism.

### 3. Cleaner `#` plugins sheet (G2)

The `#` palette groups commands under a dim plugin header, indented, aligned:

```
ralph-loop
  #ralph-loop:ralph-loop     Start Ralph Loop in current session
  #ralph-loop:cancel-ralph   Cancel active Ralph Loop
  #ralph-loop:help           Explain the Ralph Loop plugin
caveman
  #caveman:cs-caveman        Activate persistent caveman-mode
```

- **Plugin id** = the segment before the first `:` in the command name.
- Typing `#ralph` narrows to plugins/commands matching that prefix (group headers whose
  members survive the filter are kept).
- Grouping is a shared pure helper `group_plugin_commands(commands) ->
  list[tuple[str, list[Command]]]` (plugin id → its commands, plugin ids sorted, order
  stable within a plugin), consumed by the `#` palette rendering (mirrors the existing
  `group_commands_by_category`).
- `/help` lists **core** commands only, and appends one hint line —
  `Plugin commands: press # to browse (N available)` — so the full-view path still
  points at the plugin sheet without re-mixing the two.
- Header/selection styling reuses the active `Palette` slots already used by
  `CommandSuggestions._paint` (`primary`/`secondary`/dim) — no new theme surface.

### 4. Plugin-command flow (G3)

**Enter — run now, labeled.** `_run_registry_command` (TUI) currently echoes
`log.add_user(f"/{cmd.name} {arg}")` then `_start_turn(human)`. For a `source="plugin"`
command it instead writes a clean marker line — `▶ plugin · {cmd.name}` (+ `— {arg}`
when the user appended text) — and drives the turn with the expanded template. The raw
expanded template is *not* shown as if the user typed it. Trailing text after the
command name is passed through `expand_template` as `$ARGUMENTS`/`$1..$9` (unchanged
macro semantics) — this is the "attach it to the task" behavior.

**Single-Enter fix.** In `on_chat_input_submitted`, the highlighted-suggestion block
currently completes a name to `"/name "` (adds a space) and `return`s without
submitting, forcing a second Enter. Refined rule: **if the highlighted completion,
stripped, already equals the typed line stripped** (i.e. the name is fully typed and
needs no further completion), do **not** re-complete — fall through and submit the line.
This fixes the two-Enter quirk for `/` and `#` alike. Commands that genuinely want an
argument list on selection (`/agent`, `/model`, `/thread`) are unaffected: their
no-arg handlers already do the sensible thing (list / open a picker) when Enter submits
`/agent` with no arg, so firing on Enter is safe.

**Tab — expand to edit (TUI only).** When a `#plugin:cmd` row is highlighted, Tab
(`action_complete_command`) inserts `expand_template(cmd.template, "")` — the full
rendered instruction text — into the input box instead of just completing the name.
`$ARGUMENTS`/`$1..$9` render empty, `@file` tokens inline (existing `expand_template`
behavior), giving readable, editable text. The user edits and presses Enter to send it
as a normal turn. The palette footer hints `Enter: run · Tab: expand to edit`. (Core
`/` commands keep Tab = complete-name.) Tab-expand is a TUI-only affordance; the REPL
has no live input box, so REPL users append args inline instead.

## Components & boundaries

| Unit | Responsibility | Depends on |
|---|---|---|
| `Command` (+`source`,`template`), `CommandRegistry.{core,plugin}_commands`, `dispatch` trigger/source rule, `group_plugin_commands` | The origin tag + filtered views + one grouping helper + trigger↔source enforcement | stdlib only |
| `prompt_macros.make_prompt_command` / `register_plugin_prompt_commands` | Stamp `source="plugin"` + stash `template` | registry, discovery |
| `builtins._help` | List **core** commands only under `/help` | registry views |
| `CommandSuggestions` (widgets) | `/` core palette, `#` grouped plugin palette; Tab-expand for plugin rows | registry views, `expand_template` |
| `ZiroTUI._handle_command` / `_run_registry_command` / `on_chat_input_submitted` | Accept `#`; single-Enter fix; labeled plugin-turn | registry, prompt_macros |
| `app/main.py` REPL dispatch | `#` recognised; unknown-`#` message parity | `CommandRegistry.dispatch` |

Each unit is independently testable: the registry split and grouping are pure; the
palette rendering is a string; dispatch is a pure decision.

## Error handling / edge cases

- **Unknown `#`/`/` token** → plain text to the agent (existing exact-match-or-text).
- **Plugin with no commands** → absent from the `#` sheet (no empty header).
- **Name collision across plugins** — impossible in practice (names are `<plugin>:<cmd>`
  namespaced); first-registered still wins in the registry, unchanged.
- **`#` palette when no plugins enabled** → empty popup hides; `/help`'s hint line
  reads `Plugin commands: none (enable one with /plugins)`.
- **Surfacing failure** — plugin registration is already best-effort/swallowed; a
  failure just yields an empty plugin set, never wedges startup.

## Testing

- **Registry** — `plugin_commands()`/`core_commands()` partition by `source`;
  `make_prompt_command` sets `source="plugin"` + `template`; `dispatch` runs `/builtin`
  and `#plugin`, redirects the cross cases, falls through on unknown.
- **Grouping** — `group_plugin_commands` groups by pre-`:` id, sorted, stable-within.
- **Palette** — `update_for("/")` → core only; `update_for("#")` → grouped plugin only;
  `update_for("#ralph")` narrows; core absent from `#`, plugins absent from `/`.
- **Single-Enter** — submitting a fully-typed `#ralph-loop:cancel-ralph` (suggestion
  highlighted) fires the turn on the first Enter, not the second.
- **Tab-expand** — Tab on a highlighted plugin row fills the input with the expanded
  template text.
- **Labeled run** — running a plugin command writes the `▶ plugin · …` marker, not the
  raw template, and starts a turn with the expanded content.
- **REPL** — `dispatch("#ralph-loop:cancel-ralph", …)` sets `pending_human`;
  `dispatch("/ralph-loop:cancel-ralph", …)` prints the redirect hint.
- Existing command/TUI tests (`tests/test_prompt_macros.py`, command dispatch, TUI
  snapshots) updated for the split; snapshot baselines regenerated for the new palettes.

## Rollout / compatibility

- Behavioral change: `/plugin:cmd` no longer runs — it prints a redirect hint. Muscle
  memory is caught and pointed at `#`. This is the intended, approved break.
- No config, checkpoint, or persisted-state migration.
