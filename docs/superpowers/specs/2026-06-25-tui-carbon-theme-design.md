# DeepAgent UI Redesign — "Carbon" theme

**Date:** 2026-06-25
**Status:** Draft (awaiting user review)
**Goal:** Replace the dull, default-themed "office desk" look of the chat UI with an
appealing, functional, approachable aesthetic — carried by typography, whitespace,
and restrained accents rather than decoration.

## Aesthetic contract

These constraints are fixed (chosen with the user) and govern every decision below:

- **Carbon-black background.** Near-black, slightly warm.
- **Two accent colors only:** amber (primary) + steel-blue (secondary).
- **No gradients. No emoji** scattered through the UI.
- Identity comes from **typography, whitespace, and hairline borders** — not glow,
  bubbles, or avatars.
- A single muted red is reserved **only** for error/refusal states. It is a
  functional semantic color so errors actually read, not a third brand accent.

## Scope

Two surfaces, both currently bare:

1. **Textual TUI** (`app/tui/`) — the primary face. Full restyle + a new header.
2. **Rich REPL** (`app/main.py`) — the plain-`print()` fallback. Themed startup
   banner + colored speaker prompts so both faces read as one product.

No `AgentState`, graph, or behavior change. This is a pure presentation layer.

## Palette

| Token | Hex | Role |
|---|---|---|
| background | `#0E0F13` | carbon black (slightly warm) |
| surface | `#15171C` | lifted panels (modal, input) |
| panel | `#1B1E25` | side pane / suggestions backdrop |
| foreground | `#D7D3CA` | warm off-white body text |
| dim / muted | `#6B7280` | secondary text, meta, scroll hints |
| **amber (primary)** | `#E8A33D` | you, focus border, in-progress mark, prompt caret, tokens |
| **steel (secondary)** | `#6FA8C7` | agent, section headers, hairline borders |
| error (semantic only) | `#C5524A` | error / refusal lines |

## Architecture — one theme, single source of truth

The redesign hangs on **one** new module so colors never scatter into widget
literals.

### `app/tui/theme.py` (new)

- Defines `CARBON = Theme("deepagent-carbon", primary=AMBER, secondary=STEEL,
  background="#0E0F13", surface="#15171C", panel="#1B1E25", foreground="#D7D3CA",
  …, dark=True)` using `textual.theme.Theme` (Textual 8.2.7 — full Theme API).
- Exports the two accent constants `AMBER = "#E8A33D"` and `STEEL = "#6FA8C7"` (plus
  `MUTED = "#6B7280"`, `ERROR = "#C5524A"`) for the few spots that emit direct Rich
  markup: TUI speaker labels and the REPL.
- `apply_theme(app)` registers `CARBON` and sets it active, wrapped in try/except so
  a Theme-API hiccup falls back to Textual's built-in dark theme (never wedges
  startup).

Because every widget reads Textual design tokens (`$primary`, `$secondary`,
`$background`, `$surface`, `$panel`, `$foreground`, `$text-muted`), activating the
theme repaints the whole app. `styles.tcss` is rewritten to reference these tokens
instead of hardcoding `$accent`/`round $primary`, so a later palette change is a
one-line edit in `theme.py`.

## Components

Each unit below has one clear job, a small surface, and is independently testable.

### `HeaderBar(Static)` — new widget (`app/tui/widgets.py`)

- Renders `DEEPAGENT` wordmark (bold, foreground) on the left and `<agent> / <model>`
  (steel, dim) on the right, with a thin **amber** rule beneath.
- `set_session(agent, model)` updates it; called from `app.on_mount` and the existing
  `_refresh_footer` path.
- Added to `compose()` as the first child of `#main`, above the transcript.
- **Additive** — it does not replace `StatusFooter`. The footer keeps `set_session`
  (so `test_app_mounts_core_widgets` stays green) but is visually demoted to a quiet
  steel-dim status line; the token count renders in amber.

### `TranscriptLog` — restyle (no API change)

- `add_user`: label `you` in **amber bold**, body indented, preceded by a blank line.
- `add_agent`: label `agent` in **steel bold**, then the Markdown reply (unchanged
  rendering), indented.
- Whitespace rhythm (one blank line between turns) does the visual separation — no
  rules or bubbles between messages.
- Error lines written via the widget use the `ERROR` color.

### `SidePane` — restyle (no API change)

- `Todos` / `Active tools` headers in **steel**.
- Status marks colored: in-progress `~` amber, done `✓` steel, cancelled `-` dim,
  pending ` ` plain. The existing canonical status mapping
  (`in_progress`/`done`/`cancelled`) is preserved — the bug-63 vocabulary stays
  intact, only color is added.
- `last_text` still contains the same mark substrings the tests assert
  (`[✓] finished`, `[~] doing`, `[-] dropped`, `[ ] pend`) — color is applied around
  the marks, not by changing them.

### `WorkingIndicator` — restyle

- Braille spinner frames in **amber**; the label in dim. (Frames unchanged, so
  `test_working_indicator_toggles_display` stays green.)

### `CommandSuggestions` — restyle

- Selected row `reverse` **amber**; other rows steel-dim; `↑ N more` / `↓ N more`
  hints dim. Match/selection logic untouched (all suggestion tests stay green).

### `StatusFooter` — restyle (demoted)

- Quiet steel-dim session line; token count in amber. `set_session` / `update_usage`
  signatures and `last_text` content preserved.

### `ApprovalModal` (`app/tui/modals.py`) + modal CSS

- Carbon `surface` background, **amber** title, steel detail text, themed buttons
  (`$primary` / `$surface`). Structure and dismiss contract unchanged (modal tests
  stay green).

### `styles.tcss` — rewrite

- `Screen` / panels use `$background` carbon.
- Borders become selective hairlines: `solid $secondary` (steel) by default, the
  prompt/focus border `solid $primary` (amber). Drop `round`-everywhere.
- Generous padding (left pad on transcript, breathing room around panels).
- Add `#header { height: 2; }` with the amber rule.

### REPL banner (`app/main.py`)

- Replace the plain `print(...)` startup block with a themed banner rendered through a
  small Rich `Theme` (`console = Console(theme=Theme({"you": AMBER, "agent": STEEL,
  "meta": "dim", ...}))`):
  - a thin amber rule, `DEEPAGENT`, then the existing session/resume/help lines in
    `meta` (dim).
- Colorize the speaker prompts: `You:` → amber, `Agent:` → steel (the existing
  `[bold green]You:[/bold green]` / `[bold cyan]Agent:[/bold cyan]` markup is swapped
  for the shared palette styles).
- Reuse `AMBER`/`STEEL` from `app/tui/theme.py` so the two faces cannot drift.

## Data flow

```
theme.py (CARBON + AMBER/STEEL constants)
   │
   ├─ apply_theme(app)  → Textual design tokens → styles.tcss → every TUI widget
   └─ AMBER/STEEL       → Rich markup in TranscriptLog labels (TUI) + main.py (REPL)
```

One palette definition, two render paths. No state crosses into the graph.

## Error handling & edge cases

- **Theme registration** wrapped in try/except → falls back to the built-in dark
  theme; startup never fails on a Theme-API change.
- **TUI import guard** unchanged: no Textual / no TTY still degrades to the REPL.
- **Non-truecolor / Windows terminals:** Rich downshifts carbon + accents to
  256/16-color automatically; carbon may render as the terminal's default dark bg —
  acceptable. The banner uses box-drawing chars already present in the codebase and
  the existing encoding-safe console, so no new `cp1252` hazards.
- **Error/refusal lines** use the muted-red semantic color in both faces.

## Testing

Existing tests assert widget `last_text` substrings and the `StatusFooter` session
line — all preserved by the additive/where-color-wraps-marks approach above. Changes:

- **Update** any expected substring only where a label string actually changed
  (e.g. `You:` → `you`), if a test pins it. (Current tests pin marks and ids, not the
  speaker words, so likely no change.)
- **Add** `tests/test_tui_theme.py`:
  - `apply_theme` registers `deepagent-carbon` and sets it active on a mounted app.
  - `HeaderBar.set_session` renders the wordmark + `<agent> / <model>`.
  - `SidePane` colored marks still contain the canonical mark substrings.
  - Fallback: `apply_theme` does not raise if theme registration fails (monkeypatched).
- **Add** a REPL banner smoke test: the banner renderer returns/contains `DEEPAGENT`
  and does not raise under a non-truecolor console.
- `mypy .` clean.
- **Manual:** launch the TUI (`python -m app.main --user dev`) and the REPL
  (`--no-tui`); eyeball both against the agreed mockup.

## Files

| File | Change |
|---|---|
| `app/tui/theme.py` | **new** — `CARBON` theme, `AMBER`/`STEEL`/`MUTED`/`ERROR`, `apply_theme` |
| `app/tui/app.py` | register/activate theme on mount; add `HeaderBar` to `compose`; wire `set_session` |
| `app/tui/widgets.py` | `HeaderBar` (new); restyle `TranscriptLog`, `SidePane`, `WorkingIndicator`, `CommandSuggestions`, `StatusFooter` |
| `app/tui/styles.tcss` | rewrite to theme tokens; carbon bg; hairline borders; header rule; padding |
| `app/tui/modals.py` | themed modal (amber title, steel detail) |
| `app/main.py` | themed REPL banner + colored speaker prompts via shared constants |
| `tests/test_tui_theme.py` | **new** — theme + header + fallback + banner smoke |

## Out of scope (YAGNI)

- No runtime theme switching / multiple themes — one carbon theme.
- No light variant.
- No new layout regions beyond the header.
- No changes to voice, queue, commands, or any non-visual behavior.
