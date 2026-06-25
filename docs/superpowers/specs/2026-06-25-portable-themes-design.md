# Portable, Switchable Themes — design

**Date:** 2026-06-25
**Status:** Draft (awaiting user review)
**Goal:** Make the UI theme customisable — switchable at runtime with a `/theme`
command and portable, so anyone can author a theme file and use it.

## Decisions (fixed with the user)

- **Format:** themes are **YAML** files (matches the repo's config style).
- **Discovery:** bundled (`app/tui/themes/`) + project (`./themes/`) + personal
  (`~/.deepagent/themes/`); later roots override earlier by name.
- **Persistence:** the chosen theme **persists** across restarts (a small prefs
  file), plus a `--theme <name>` launch flag overrides for one launch.

## Background

The Carbon redesign hardcoded one Textual `Theme` and two accent constants
(`AMBER`/`STEEL`) in `app/tui/theme.py`. Widgets and the REPL import those
constants directly. To switch themes at runtime, the palette must become **data**
(a file) and the colors widgets paint with must be read from the **active** palette
at render time, not from import-time constants. Both renderers support live
switching: Textual via `app.theme = "<name>"` (reactive repaint) and Rich via
`console.push_theme(...)` mid-REPL.

## The theme model

A **theme** is a YAML file declaring eight semantic color slots (roles, not literal
color names — so any palette maps cleanly):

```yaml
name: nord            # unique id (filename stem should match)
label: Nord           # human label for the picker
background: "#2E3440"
surface:    "#3B4252"
panel:      "#434C5E"
foreground: "#ECEFF4"
primary:    "#88C0D0"   # the "you / focus / in-progress" accent
secondary:  "#81A1C1"   # the "agent / section headers / borders" accent
muted:      "#6B7280"   # dim secondary text / meta
error:      "#BF616A"   # error / refusal states only
```

A `Palette` dataclass mirrors these slots. **Carbon becomes
`app/tui/themes/carbon.yaml`** (no longer hardcoded). Two more themes ship —
`nord.yaml`, `gruvbox.yaml` — as portability proof and author templates.

## Components

### `app/tui/theme.py` (expanded — palette registry)

One module owns palettes; small, focused responsibilities:

- `Palette` — frozen dataclass with the eight slots + `name`, `label`.
- `load_palette(path) -> Palette` — parse one YAML file; raise `ValueError` on a
  missing required slot (caught by discovery).
- `BUILTIN_CARBON: Palette` — the carbon palette synthesized in code, so the app is
  never themeless even if `carbon.yaml` is absent.
- `discover_palettes() -> dict[str, Palette]` — scan the three roots in order
  (`app/tui/themes/` → `./themes/` → `~/.deepagent/themes/`); later roots override
  earlier by `name`; always include `BUILTIN_CARBON` (a `carbon.yaml` may override
  it). A malformed/unreadable file is skipped with a logged warning, never crashes.
- `to_textual_theme(p) -> textual.theme.Theme` — build a Textual `Theme` from a
  `Palette` (the current `CARBON` construction, parameterised).
- `to_rich_theme(p) -> rich.theme.Theme` — build the REPL Rich theme (`you`,
  `agent`, `meta`, `wordmark`, `rule.line`) from a `Palette`.
- Active-palette pointer: module-level `_ACTIVE: Palette` with `active() -> Palette`
  and `set_active(name_or_palette)`; `set_active` resolves a name through
  `discover_palettes()` and raises `KeyError` on an unknown name (caller lists).
- `to_textual_theme(p)` names the Textual theme `f"deepagent-{p.name}"` (Textual
  keys themes by this registered name, **not** the palette name).
- `apply_theme(app, name: str | None = None) -> bool` — resolve the palette (named,
  else `active()`), register its Textual theme on `app` (idempotent re-register is
  fine), set `app.theme = f"deepagent-{p.name}"`, update `_ACTIVE`; wrapped so
  failure returns `False` without raising. This is the **only** way the TUI changes
  theme — callers never set `app.theme` directly (they'd have to know the
  `deepagent-` prefix and pre-register).

Back-compat: `AMBER`/`STEEL`/`MUTED`/`ERROR` remain as the carbon literals (used by
`carbon.yaml`'s in-code synthesis and any test that pins them), but **widgets stop
importing them** — they read `active()` instead.

### `app/tui/themes/{carbon,nord,gruvbox}.yaml`

Bundled themes. `carbon.yaml` reproduces the shipped palette exactly.

### `app/core/ui_prefs.py` (new — persistence)

- `load_prefs() -> dict` / `save_prefs(dict) -> None` over `./data/ui_prefs.json`.
- Tolerant: a missing or corrupt file reads as `{}`; `save_prefs` creates the dir.
- Helpers `get_theme_pref() -> str | None` / `set_theme_pref(name) -> None`.

### `app/tui/widgets.py` (read the active palette)

`HeaderBar`, `TranscriptLog` (`you`/`agent` labels), `SidePane` (headers + marks),
`WorkingIndicator` (spinner), `CommandSuggestions` (selected/rows), `StatusFooter`
(tokens) read `active().primary` / `.secondary` / `.muted` at render time instead of
the module constants. No signature changes; `last_text` substrings preserved.

### `app/tui/app.py` (apply on mount + `/theme`)

- `on_mount`: `apply_theme(self, self._initial_theme)` where `_initial_theme` is
  resolved by the launcher (flag > pref > `"carbon"`).
- `_handle_command` gains `theme`:
  - bare → list discovered themes (`label — name`) + mark current.
  - `<name>` → `apply_theme(self, name)` (registers + activates the Textual theme and
    updates `_ACTIVE`); `self._refresh_footer()` + repaint side pane;
    `set_theme_pref(name)`. Unknown name → list, no change.
- Suggestion arg-provider `"theme": lambda: sorted(discover_palettes())` so
  `/theme <Tab>` completes names (like `/agent`, `/model`).

### `app/main.py` (REPL apply + `/theme` + flag)

- Resolve the initial theme (flag > pref > carbon); `set_active(it)`;
  `console = Console(theme=to_rich_theme(active()))`.
- `--theme <name>` argparse flag threaded into `chat()` and `_launch_tui`.
- `REPL_THEME` / `render_banner` read `to_rich_theme(active())` / `active()`.

### `app/commands/builtins.py` (`/theme` for the REPL)

`_theme(session, arg, console)`:
- bare → list themes + current.
- `<name>` → `set_active(name)`; `console.push_theme(to_rich_theme(active()))`;
  `set_theme_pref(name)`; confirm. Unknown → list, no change. Needs the live
  `console` (already passed) and the `ChatSession` to stash the active console.

Registered as `Command("theme", "Switch the UI theme.", _theme, usage="/theme [name]")`.

## Data flow

```
startup: --theme | ui_prefs.json | "carbon"  ──► set_active(palette)
   ├─ TUI : apply_theme(app, name)            (Textual Theme registered + active)
   └─ REPL: Console(theme=to_rich_theme(active()))
/theme <n>: set_active(n) ─► live apply (app.theme / console.push_theme) ─► set_theme_pref(n)
render: widgets read active().primary/.secondary/.muted ; REPL markup via Rich theme styles
```

No `AgentState`/graph change. Presentation + a tiny prefs file only.

## Error handling & edge cases

- Unknown `/theme x` → print "unknown theme" + the list; no switch.
- Malformed/partial theme YAML → skipped in discovery with a warning; others load.
- Missing `~/.deepagent/themes/` → ignored.
- Corrupt `ui_prefs.json` → read as `{}`; the app starts in carbon.
- `carbon` always resolvable (synthesized in code); `apply_theme` failure → `False`,
  Textual falls back to its built-in dark theme.
- REPL `console.push_theme` is reversible/stackable; we push (not pop) — a later
  switch pushes again. Acceptable (no unbounded growth in practice: one push per
  switch, session-scoped).

## Testing

- `load_palette` parses a valid YAML; raises `ValueError` on a missing slot.
- `discover_palettes` includes bundled carbon/nord/gruvbox; a `./themes/` file with a
  duplicate name overrides the bundled one (precedence); a malformed file is skipped.
- `to_textual_theme` / `to_rich_theme` produce a `Theme` with the palette's
  primary/secondary; the Rich theme has `you`/`agent`/`meta` styles.
- `set_active("nord")` makes `active().primary` the nord accent; a `SidePane`
  re-render then contains the nord color.
- `ui_prefs` round-trips; a corrupt file reads as `{}`.
- TUI: `/theme nord` switches `app.theme` and persists; `/theme bogus` lists without
  changing; `apply_theme(app, "carbon")` sets `app.theme == "deepagent-carbon"` or
  the carbon theme name.
- REPL: `_theme` switches the console theme and persists; bare lists.
- `--theme` flag beats the persisted pref at startup.
- Existing TUI/banner tests stay green (assert against `active()` carbon defaults).
- `mypy` clean; manual smoke: launch, `/theme nord`, eyeball; restart, confirm nord
  persisted; `--theme gruvbox` overrides.

## Files

| File | Change |
|---|---|
| `app/tui/themes/carbon.yaml` | **new** — carbon palette as data |
| `app/tui/themes/nord.yaml` | **new** — example/template |
| `app/tui/themes/gruvbox.yaml` | **new** — example/template |
| `app/tui/theme.py` | expand: `Palette`, load/discover, converters, active-pointer, `apply_theme(name)` |
| `app/core/ui_prefs.py` | **new** — `./data/ui_prefs.json` load/save + theme pref helpers |
| `app/tui/widgets.py` | read `active()` instead of `AMBER`/`STEEL` constants |
| `app/tui/app.py` | apply initial theme on mount; `/theme` handler + suggestion provider |
| `app/main.py` | resolve initial theme; `--theme` flag; REPL theme from `active()` |
| `app/commands/builtins.py` | `/theme` command (REPL) |
| `tests/test_themes.py` | **new** — palette/discovery/converters/active/prefs |
| `tests/test_tui.py`, `tests/test_tui_theme.py`, `tests/test_repl_banner.py` | update where constants → `active()` |

## Out of scope (YAGNI)

- No in-app theme editor / colour picker.
- No file-watch hot-reload (restart or `/theme` re-pick picks up new files).
- No per-agent themes; the theme is a UI-global preference.
- No light/dark auto-detection.
