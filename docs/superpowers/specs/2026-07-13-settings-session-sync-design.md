# `/settings` session sync (provider/model/key/tiers) + tier/theme visibility

**Date:** 2026-07-13
**Status:** Design — approved for planning
**Scope:** TUI `app/tui/screens/wizard.py` (`SettingsScreen`, `WizardScreen`) + `app/tui/app.py` (`_settings_done`, the `SettingsScreen` push site). No graph / `AgentState` / checkpoint change.

## Problem

Opening `/settings` inside a thread that uses a non-default provider (e.g. Anthropic) shows the wrong provider everywhere, and two settings rows look missing:

1. **Provider not pre-selected / wrong catalog / wrong key / wrong tier models.**
   `WizardScreen.__init__` seeds `self._provider = get_default_provider()`
   (`wizard.py:121`) — the **global env default** (`ZIRO_LLM_PROVIDER`), not the
   thread's `runner.active_provider`. Every sub-section keys off `self._provider`,
   so the provider row highlights the wrong provider, the model / planning /
   execution / fast-execution sections list the **global default provider's**
   catalog, and the key section reads the **global default provider's** key. In an
   Anthropic thread you see OpenRouter models and the OpenRouter key.

2. **Apply re-reads the global default.** `_settings_done` (`app.py:1333-1372`)
   applies via `get_default_provider()` / `get_default_model()` (global), so even
   after the seed is fixed, a model-only edit in an Anthropic thread could switch
   the thread to the **OpenRouter** default model.

3. **Theme + Fast-Execution look missing.** They are already coded: `_SETTINGS_ROWS`
   (`wizard.py:450`) lists provider, key, model, planning_model, execution_model,
   fast_execution_model, **theme**, advanced — 8 rows. But the menu `OptionList` is
   capped at `max-height: 8` (`wizard.py:104`) and the tier rows carry long
   descriptions that wrap to two lines, so the list overflows and **theme +
   fast_execution scroll below the fold** with no visible affordance. A visibility
   bug, not a missing feature.

## Goals

- **G1 — Visibility.** All 8 settings rows are visible at once (no hidden scroll):
  concise row labels + a menu height that fits them.
- **G2 — Seed from the live session.** `/settings` (and the `WizardScreen` sections
  it opens) start from the **thread's** active provider + model, so the provider row
  pre-selects it and the model / key / planning / execution / fast-execution sections
  all read the **active provider's** catalog, key, and env values.
- **G3 — Apply the exact selection.** Saving a provider/model change switches the
  runner to the provider+model actually picked (scoped to the selected provider),
  not a global re-read. A provider/model change **also** updates the global default
  (env, via the wizard's existing `_commit`), so new threads inherit it (approved:
  "thread + global default").

## Non-goals

- The REPL `/settings` (`builtins._settings`, a numbered-prompt path with only
  key/model/langfuse/db and no tiers) is unchanged.
- No new live-rebind for **tier** sections: `planning_model` / `execution_model` /
  `fast_execution_model` are build-time env defaults (read fresh at each
  agent/subagent build), so editing one persists to env (scoped to the active
  provider) with no immediate rebind — unchanged from today.
- No graph / state / checkpoint change; no provider registry change.

## Design

### G1 — Visibility (fit all 8 rows)

- **Shorten `_SETTINGS_ROWS` descriptions** to one short clause each (drop the
  verbose "— tier override, blank uses the default model" tails), e.g.
  `("planning_model", "Planning-tier model")`, so no row wraps at the 76-col box
  width.
- **Give the menu room.** Append a specific rule to `SettingsScreen.DEFAULT_CSS`:
  `SettingsScreen #settings-menu { height: auto; max-height: 14; }` — enough for all
  8 non-wrapping rows plus the border, so provider…advanced all show without a
  hidden scroll. (The inherited generic `SettingsScreen OptionList { max-height: 8 }`
  still applies to the sub-wizard's inner lists; the `#settings-menu` id rule is more
  specific and wins for the top menu.)

### G2 — Seed from the live session

- **`WizardScreen.__init__`** gains two optional params:
  `initial_provider: str | None = None`, `initial_model: str | None = None`.
  - `self._provider = initial_provider or get_default_provider()` — the thread's
    provider when supplied, else the global default (first-run path unchanged, since
    first-run passes neither).
  - Store `self._initial_provider = initial_provider` and
    `self._initial_model = initial_model`.
  - In the **model** section (`sec == "model"`), pre-fill the current value from the
    thread's model when the flow is still on the thread's provider:
    `current = self._staged.get(env_var) or (self._initial_model if self._provider == self._initial_provider else "") or os.environ.get(env_var, "")`.
    (Tier sections keep their env-based current — they are global per-provider
    defaults, not thread-scoped.) The catalog (`_load_model_ids(self._provider)`),
    key hint, and tier env reads already key off `self._provider`, so seeding it is
    the whole fix for those.

- **`SettingsScreen.__init__`** gains `active_provider: str | None = None`,
  `active_model: str | None = None`; stores them and threads them into every
  `WizardScreen(...)` it opens:
  `WizardScreen(sections=..., settings_mode=True, initial_provider=self._active_provider, initial_model=self._active_model)`.

- **`app.py` push site** (`_handle_command`, `name == "settings"`): construct
  `SettingsScreen(active_provider=self.runner.active_provider, active_model=self.runner.active_model)`.

### G3 — Apply the exact selection

- **`SettingsScreen` carries the selected provider back.** Replace the bare
  `section: str` dismiss value with a small result so the caller applies the exact
  provider (not a global re-read):

  ```python
  class SettingsResult(NamedTuple):
      section: str          # which row was edited
      provider: str         # the provider the sub-wizard operated on (self._provider)
  ```

  In `on_option_list_option_selected._done`, when the sub-wizard completed with a
  real change (`_ok is True and screen.sections_changed`), set
  `self._edited = SettingsResult(section, screen._provider)`. `action_close`
  dismisses `self._edited` (a `SettingsResult` or `None`).

- **`_settings_done(result: SettingsResult | None)`** in `app.py` reads
  `result.section` / `result.provider` and applies scoped to `result.provider`
  (env is already committed by the wizard, so `get_default_model(result.provider)`
  returns the freshly-written model for the **selected** provider):
  - `"provider"` → `runner.switch_provider(result.provider, get_default_model(result.provider))`.
  - `"model"` → `m = get_default_model(result.provider)`; if `m` and
    `m != runner.active_model`: `runner.switch_model(m)` (provider unchanged — a
    model-only edit never changes provider).
  - `"key"` → `runner.switch_model(runner.active_model)` (rebind with the new key —
    unchanged).
  - `"theme"` → post `ThemeChanged` (unchanged).
  - `"advanced"` → langfuse reset (unchanged).
  - tier sections (`planning_model`/`execution_model`/`fast_execution_model`) → no
    live rebind (env write is the effect); a one-line `[dim]<tier> default saved[/dim]`
    ack is fine.

  The `_defer_or_run` / `_switch` / `_switch_worker` plumbing around each branch is
  unchanged — only the values fed in change (from global re-reads to
  `result.provider`-scoped reads).

Because the wizard's `_commit` still writes `~/.ziro/.env` (provider → its key +
model, and `ZIRO_LLM_PROVIDER` on a provider change), the global default is updated
too — new threads inherit the change (G3's "thread + global default").

## Components & boundaries

| Unit | Responsibility | Change |
|---|---|---|
| `WizardScreen.__init__` / model section | Accept `initial_provider`/`initial_model`; seed `self._provider`; pre-fill the thread's model | Modify |
| `SettingsScreen.__init__` / compose / `_done` | Accept `active_provider`/`active_model`; short labels; taller menu; dismiss `SettingsResult` | Modify |
| `SettingsResult` (NamedTuple) | Carry `(section, provider)` to the caller | New (small) |
| `app.py` push site + `_settings_done` | Pass live provider/model in; apply scoped to `result.provider` | Modify |

First-run (`WizardScreen(WIZARD_SECTIONS)`) passes neither new param → byte-identical
behavior (seed from `get_default_provider()`, no model pre-fill).

## Error handling / edge cases

- **Provider switched mid sub-flow** (provider→key→model): `self._provider` changes,
  so the model section's `self._provider == self._initial_provider` guard is False →
  no stale thread-model pre-fill; the catalog + env reads follow the newly-picked
  provider. Correct.
- **Offline / uncached catalog:** `_load_model_ids` returns `[]` → the custom-id
  input still lets any model id through (unchanged).
- **No runner yet / `active_provider is None`:** `SettingsScreen(active_provider=None)`
  → `WizardScreen(initial_provider=None)` → falls back to `get_default_provider()`
  (today's behavior). Safe.
- **Look-only (no edit):** nothing staged → `sections_changed` empty → `self._edited`
  stays `None` → no rebind, no env write (unchanged).

## Testing

- **Seed** — `WizardScreen(sections=("provider",), initial_provider="anthropic")`
  highlights `anthropic`; `_load_model_ids` is called with `anthropic` for the model
  section (assert `self._provider == "anthropic"`). A model section built with
  `initial_provider="anthropic", initial_model="anthropic/claude-x"` pre-fills the
  input with that id.
- **First-run unchanged** — `WizardScreen(WIZARD_SECTIONS)` (no initial params) →
  `self._provider == get_default_provider()`.
- **SettingsScreen threads params** — `SettingsScreen(active_provider="anthropic",
  active_model="anthropic/claude-x")` opens a `WizardScreen` with
  `initial_provider="anthropic"` (verify via a monkeypatched/captured constructor or
  the pushed screen's `_provider`).
- **Result carries provider** — after a completed model edit, the dismissed value is
  `SettingsResult(section="model", provider="anthropic")`.
- **Apply scoped** — `_settings_done(SettingsResult("model", "anthropic"))` calls
  `runner.switch_model(get_default_model("anthropic"))`, not the openrouter default
  (fake runner records the call).
- **Visibility** — all `_SETTINGS_ROWS` ids (incl. `theme`, `fast_execution_model`)
  are present in the rendered `#settings-menu` options; snapshot baseline for the
  settings screen regenerated if it shifts.
- Existing wizard/settings tests + TUI snapshots stay green.

## Rollout / compatibility

- Behavioral change: `/settings` now reflects and edits the **active thread's**
  provider/model (previously the global default). Env persistence (global default)
  is preserved, so new-thread defaults are unchanged.
- No config/state migration.
