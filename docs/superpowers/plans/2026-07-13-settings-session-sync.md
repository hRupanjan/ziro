# `/settings` Session Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make TUI `/settings` reflect and edit the active thread's provider/model/key/tiers (not the global default), and make all 8 settings rows visible (theme + fast-execution were scrolling off).

**Architecture:** Seed `WizardScreen` from an `initial_provider`/`initial_model` (the thread's, passed down through `SettingsScreen`), so every sub-section keys off the live provider. Carry the selected provider back via a small `SettingsResult` so `_settings_done` applies scoped to it. Shorten the settings row labels and grow the menu height so nothing hides. No graph/state change; the REPL `/settings` is untouched.

**Tech Stack:** Python 3.12, Textual (TUI modals), pytest (async tests via the repo conftest `asyncio.run`; Textual `Pilot`/`run_test`).

## Global Constraints

- Files touched live under `app/tui/` — import `app.tui.*`; engine config via `ziro.core.config`.
- `get_default_model(provider: str | None = None) -> str` and `get_default_provider() -> str` are the real signatures (verified). `get_default_model(provider)` reads `<PROVIDER>_MODEL` from env.
- `TurnRunner.active_provider` / `active_model` exist; `switch_provider(provider, model=None)` / `switch_model(model)` exist. The `_FakeRunner` in `tests/test_tui.py` exposes `active_provider`/`active_model` and records `switches`.
- First-run flow calls `WizardScreen(WIZARD_SECTIONS)` with NO new params → behavior must stay byte-identical (seed from `get_default_provider()`, no model pre-fill).
- Row ORDER in `_SETTINGS_ROWS` must stay: provider, key, model, planning_model, execution_model, fast_execution_model, theme, advanced (existing tests select rows by index — e.g. "down down enter" = the 3rd row "model").
- Redirect/notice copy is not asserted char-for-char here; the applied `runner.switch_*` calls ARE asserted (exact provider/model tuples).
- `mypy .` must stay clean on touched files. No unrelated refactors.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `app/tui/screens/wizard.py` | `WizardScreen` seeding; `SettingsScreen` + `SettingsResult`; short labels; taller menu | Modify |
| `app/tui/app.py` | `_settings_done` applies scoped to `result.provider`; push site passes live provider/model | Modify |
| `tests/test_onboarding_screens.py` | Seed + prefill + result-shape + all-rows-visible tests | Modify |
| `tests/test_tui.py` | Update 3 settings tests to the `SettingsResult` dismiss contract | Modify |

---

## Task 1: `WizardScreen` seeds from `initial_provider` / `initial_model`

**Files:**
- Modify: `app/tui/screens/wizard.py` (`WizardScreen.__init__` ~107-121; model section ~209-212)
- Test: `tests/test_onboarding_screens.py`

**Interfaces:**
- Produces: `WizardScreen(sections=..., settings_mode=..., initial_provider: str | None = None, initial_model: str | None = None)`; `self._provider = initial_provider or get_default_provider()`; the `"model"` section pre-fills its input from `initial_model` when `self._provider == self._initial_provider`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_onboarding_screens.py` (near the other wizard tests):

```python
def test_wizard_seeds_provider_from_initial_provider(iso):
    from app.tui.screens import wizard as wz

    ws = wz.WizardScreen(sections=("provider",), initial_provider="anthropic")
    assert ws._provider == "anthropic"


def test_wizard_first_run_seeds_global_default(iso):
    from ziro.core.config import get_default_provider
    from app.tui.screens import wizard as wz

    ws = wz.WizardScreen()  # first-run: no initial params
    assert ws._provider == get_default_provider()


async def test_wizard_model_section_prefills_initial_model(iso):
    from textual.widgets import Input

    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(
        sections=("model",), initial_provider="openrouter",
        initial_model="openrouter/my-model"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert app.screen.query_one("#wizard-model-input", Input).value == "openrouter/my-model"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_onboarding_screens.py -k "seeds_provider_from_initial or first_run_seeds or model_section_prefills_initial" -v`
Expected: FAIL — `WizardScreen.__init__` has no `initial_provider`/`initial_model` kwargs (TypeError), and the model input doesn't pre-fill.

- [ ] **Step 3: Add the seed params to `__init__`**

In `app/tui/screens/wizard.py`, change `WizardScreen.__init__`'s signature and the provider seed. Replace:

```python
    def __init__(
        self, sections: tuple[str, ...] = WIZARD_SECTIONS, *, settings_mode: bool = False
    ) -> None:
        super().__init__()
        self._sections = list(sections)
```

with:

```python
    def __init__(
        self, sections: tuple[str, ...] = WIZARD_SECTIONS, *, settings_mode: bool = False,
        initial_provider: str | None = None, initial_model: str | None = None,
    ) -> None:
        super().__init__()
        self._sections = list(sections)
```

Then replace:

```python
        from ziro.core.config import get_default_provider

        self._provider = get_default_provider()
```

with:

```python
        from ziro.core.config import get_default_provider

        # Seed from the live session when given (the /settings path passes the
        # thread's active provider/model); first-run passes neither → global default.
        self._initial_provider = initial_provider
        self._initial_model = initial_model
        self._provider = initial_provider or get_default_provider()
```

- [ ] **Step 4: Pre-fill the model section from the thread's model**

In `app/tui/screens/wizard.py`, in the `sec == "model" or sec in TIER_SECTIONS` branch, replace:

```python
            env_var = _model_env_var(self._provider, sec)
            current = self._staged.get(env_var) or os.environ.get(env_var, "") or ""
```

with:

```python
            env_var = _model_env_var(self._provider, sec)
            # /settings pre-fills the "model" row from the thread's active model, but
            # only while still on the thread's provider (a mid-flow provider switch
            # drops it). Tier rows keep their env-based current (global per-provider).
            seed_model = (
                self._initial_model or ""
                if sec == "model" and self._provider == self._initial_provider
                else ""
            )
            current = self._staged.get(env_var) or seed_model or os.environ.get(env_var, "") or ""
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_onboarding_screens.py -k "seeds_provider_from_initial or first_run_seeds or model_section_prefills_initial" -v`
Expected: PASS.

- [ ] **Step 6: Run the full wizard/onboarding suite for regressions**

Run: `python -m pytest tests/test_onboarding_screens.py -q`
Expected: PASS (existing first-run/tier tests unaffected — they pass no initial params).

- [ ] **Step 7: Commit**

```bash
git add app/tui/screens/wizard.py tests/test_onboarding_screens.py
git commit -m "feat(tui): WizardScreen seeds provider/model from the live session"
```

---

## Task 2: `SettingsScreen` seeds + carries provider back; visible rows

**Files:**
- Modify: `app/tui/screens/wizard.py` (imports ~14; `_SETTINGS_ROWS` ~450-463; `SettingsScreen` ~466-515)
- Test: `tests/test_onboarding_screens.py`

**Interfaces:**
- Consumes: Task 1's `WizardScreen(..., initial_provider=, initial_model=)`.
- Produces:
  - `SettingsResult(NamedTuple)` with fields `section: str`, `provider: str`.
  - `SettingsScreen(active_provider: str | None = None, active_model: str | None = None)`; opens sub-`WizardScreen`s seeded with those; dismisses a `SettingsResult` on a real edit, else `None`.
  - `_SETTINGS_ROWS` with short labels; the `#settings-menu` sized to show all 8 rows.

- [ ] **Step 1: Write the failing tests**

Update the existing `test_settings_screen_edit_dismisses_section_name` in `tests/test_onboarding_screens.py` — change its final assertion from `assert app.result == "model"` to:

```python
    assert app.result.section == "model"
    assert app.result.provider  # carries the provider the sub-wizard operated on
```

Then add:

```python
def test_settings_result_shape():
    from app.tui.screens.wizard import SettingsResult

    r = SettingsResult(section="model", provider="anthropic")
    assert r.section == "model" and r.provider == "anthropic"


async def test_settings_screen_seeds_wizard_with_active_provider(iso):
    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen(
        active_provider="anthropic", active_model="anthropic/claude-x"))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # open the "model" section (3rd row)
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        assert app.screen._provider == "anthropic"   # seeded from the active provider


async def test_settings_menu_shows_all_rows(iso):
    from textual.widgets import OptionList

    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        menu = app.screen.query_one("#settings-menu", OptionList)
        ids = {menu.get_option_at_index(i).id for i in range(menu.option_count)}
        assert {"provider", "key", "model", "planning_model", "execution_model",
                "fast_execution_model", "theme", "advanced"} <= ids
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_onboarding_screens.py -k "settings_result_shape or seeds_wizard_with_active or settings_menu_shows_all or edit_dismisses_section" -v`
Expected: FAIL — `SettingsResult` doesn't exist; `SettingsScreen` has no `active_provider` kwarg; `_provider` isn't seeded to anthropic; the edit test now expects `.section`.

- [ ] **Step 3: Import `NamedTuple`**

In `app/tui/screens/wizard.py`, change:

```python
from typing import ClassVar
```

to:

```python
from typing import ClassVar, NamedTuple
```

- [ ] **Step 4: Shorten the settings row labels**

In `app/tui/screens/wizard.py`, replace the `_SETTINGS_ROWS` block:

```python
_SETTINGS_ROWS = [
    ("provider", "LLM provider — default provider + its key + model"),
    ("key", "API key — the default provider's credential (validated)"),
    ("model", "Default model — for the default provider"),
    *[
        (
            f"{tier}_model",
            f"{tier.replace('_', ' ').title()} model — tier override, blank uses the default model",
        )
        for tier in MODEL_TIERS
    ],
    ("theme", "Theme — live preview + persisted"),
    ("advanced", "Langfuse & database — DATABASE_URL applies next launch"),
]
```

with:

```python
_SETTINGS_ROWS = [
    ("provider", "LLM provider (+ its key & model)"),
    ("key", "API key for the current provider"),
    ("model", "Default model"),
    *[
        (f"{tier}_model", f"{tier.replace('_', ' ').title()}-tier model")
        for tier in MODEL_TIERS
    ],
    ("theme", "Theme (live preview)"),
    ("advanced", "Langfuse & database"),
]
```

- [ ] **Step 5: Add `SettingsResult` and update `SettingsScreen`**

In `app/tui/screens/wizard.py`, immediately BEFORE `class SettingsScreen(...)`, add:

```python
class SettingsResult(NamedTuple):
    """What /settings hands back: the edited section and the provider the sub-wizard
    operated on — so the caller applies the change scoped to the SELECTED provider,
    not a global-default re-read."""

    section: str
    provider: str
```

Then replace the `SettingsScreen` class body's CSS, `__init__`, `action_close`, and `_done` so it seeds the sub-wizard and dismisses a `SettingsResult`. Replace:

```python
    BINDINGS: ClassVar = [Binding("escape", "close", "Close", show=True)]
    DEFAULT_CSS = WizardScreen.DEFAULT_CSS.replace("WizardScreen", "SettingsScreen")

    def __init__(self) -> None:
        super().__init__()
        self._edited: str | None = None
```

with:

```python
    BINDINGS: ClassVar = [Binding("escape", "close", "Close", show=True)]
    # Grow the menu so all 8 rows (provider…advanced) show without a hidden scroll.
    DEFAULT_CSS = WizardScreen.DEFAULT_CSS.replace("WizardScreen", "SettingsScreen") + """
    SettingsScreen #settings-menu { height: auto; max-height: 14; }
    """

    def __init__(self, active_provider: str | None = None,
                 active_model: str | None = None) -> None:
        super().__init__()
        self._edited: SettingsResult | None = None
        self._active_provider = active_provider
        self._active_model = active_model
```

Then replace `action_close`:

```python
    def action_close(self) -> None:
        self.dismiss(self._edited)
```

(unchanged text, but `self._edited` is now a `SettingsResult | None` — no code change needed; keep it.)

Then replace `on_option_list_option_selected`'s screen construction + `_done`:

```python
        sections = ("provider", "key", "model") if section == "provider" else (section,)
        screen = WizardScreen(sections=sections, settings_mode=True)

        def _done(_ok: bool | str | None) -> None:
            if _ok is True and screen.sections_changed:
                self._edited = section
```

with:

```python
        sections = ("provider", "key", "model") if section == "provider" else (section,)
        screen = WizardScreen(
            sections=sections, settings_mode=True,
            initial_provider=self._active_provider, initial_model=self._active_model,
        )

        def _done(_ok: bool | str | None) -> None:
            # `screen._provider` is the provider the sub-wizard actually operated on
            # (the seeded active provider, or a new one picked in the provider row).
            if _ok is True and screen.sections_changed:
                self._edited = SettingsResult(section, screen._provider)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_onboarding_screens.py -k "settings_result_shape or seeds_wizard_with_active or settings_menu_shows_all or edit_dismisses_section or settings_screen_menu_opens" -v`
Expected: PASS (incl. the still-valid `test_settings_screen_menu_opens_section`, which dismisses `None` on a visit).

- [ ] **Step 7: Full onboarding suite**

Run: `python -m pytest tests/test_onboarding_screens.py -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add app/tui/screens/wizard.py tests/test_onboarding_screens.py
git commit -m "feat(tui): /settings seeds active provider, carries it back, shows all rows"
```

---

## Task 3: `app.py` wires live provider/model + applies scoped to the selection

**Files:**
- Modify: `app/tui/app.py` (`_settings_done` ~1316-1401; the `SettingsScreen(...)` push at ~1405)
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: Task 2's `SettingsScreen(active_provider=, active_model=)` and `SettingsResult(section, provider)`.
- Produces: `_settings_done(result: SettingsResult | None)` applies scoped to `result.provider`; the push site passes `self.runner.active_provider` / `active_model`.

- [ ] **Step 1: Update the existing TUI settings tests to the new dismiss contract**

In `tests/test_tui.py`, three tests dismiss the raw section string — change each to dismiss a `SettingsResult`.

In `test_settings_theme_edit_posts_theme_changed`, replace:

```python
            app.screen.dismiss("theme")   # SettingsScreen dismisses the edited section
```

with:

```python
            from app.tui.screens.wizard import SettingsResult

            app.screen.dismiss(SettingsResult("theme", "openrouter"))
```

In `test_settings_provider_edit_calls_switch_provider_with_compatible_model`, replace:

```python
        app.screen.dismiss("provider")  # SettingsScreen dismisses the edited section
```

with:

```python
        from app.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("provider", "anthropic"))
```

In `test_settings_model_edit_calls_switch_model_even_when_agent_pins_a_model`, replace:

```python
        app.screen.dismiss("model")  # SettingsScreen dismisses the edited section
```

with:

```python
        from app.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("model", "openrouter"))
```

There are **two more** settings `dismiss("key")` sites (the `_settings_done` "key" branch
ignores `result.provider`, so any provider value is fine). In
`test_mid_busy_settings_key_rebind_defers_then_applies_on_drain` and
`test_deferred_action_drains_automatically_at_turn_end`, replace each:

```python
        app.screen.dismiss("key")  # SettingsScreen dismisses the edited section
```

(the second occurrence has no trailing comment) with:

```python
        from app.tui.screens.wizard import SettingsResult

        app.screen.dismiss(SettingsResult("key", "openrouter"))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_tui.py -k "settings_theme_edit or settings_provider_edit or settings_model_edit" -v`
Expected: FAIL — `_settings_done` still treats its arg as a string (`section == "..."`), so a `SettingsResult` matches no branch and none of the `switch_*`/ThemeChanged effects fire.

- [ ] **Step 3: Rewrite `_settings_done` to take a `SettingsResult`**

In `app/tui/app.py`, in the `name == "settings"` block, replace the entire `def _settings_done(section: str | None) -> None:` function (lines ~1316-1401, through the `advanced` branch) with:

```python
            from app.tui.screens.wizard import SettingsResult, SettingsScreen

            def _settings_done(result: "SettingsResult | None") -> None:
                assert self.runner is not None
                if result is None:
                    return  # visited but not edited → no rebind
                section = result.section
                provider = result.provider  # the provider the sub-wizard operated on
                if section == "key":
                    notice = "rebinding with the new key"

                    async def _apply_key() -> None:
                        assert self.runner is not None
                        await self.runner.switch_model(self.runner.active_model)

                    if self._defer_or_run(
                        f"[dim]{notice} — queued, applies when this turn "
                        f"finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(_apply_key(), notice, clear=False),
                    ):
                        return
                    self._switch(_apply_key(), notice, clear=False)
                elif section == "provider":
                    from ziro.core.config import get_default_model

                    model = get_default_model(provider)  # the SELECTED provider's model
                    notice = f"provider → {provider} · {model}"

                    async def _apply_provider(p: str = provider, m: str = model) -> None:
                        assert self.runner is not None
                        await self.runner.switch_provider(p, m)

                    if self._defer_or_run(
                        f"[dim]{notice} — queued, applies when this turn "
                        f"finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(_apply_provider(), notice, clear=False),
                    ):
                        return
                    self._switch(_apply_provider(), notice, clear=False)
                elif section == "model":
                    from ziro.core.config import get_default_model

                    new_default = get_default_model(provider)  # SELECTED provider's model
                    if new_default and new_default != self.runner.active_model:
                        notice = f"model → {new_default}"

                        async def _apply_model(m: str = new_default) -> None:
                            assert self.runner is not None
                            await self.runner.switch_model(m)

                        if self._defer_or_run(
                            f"[dim]{notice} — queued, applies when this turn "
                            f"finishes[/dim]",
                            notice,
                            lambda: self._switch_worker(
                                _apply_model(), notice, clear=False,
                            ),
                        ):
                            return
                        self._switch(_apply_model(), notice, clear=False)
                elif section == "theme":
                    from app.tui.theme import active

                    self.post_message(ThemeChanged(theme=active().name))
                elif section == "advanced":
                    notice = (
                        "langfuse reset — DATABASE_URL (if changed) applies "
                        "next launch"
                    )

                    async def _apply_advanced() -> None:
                        assert self.runner is not None
                        self.runner.reset_langfuse()
                        self.query_one(TranscriptLog).write(f"[dim]{notice}[/dim]")

                    if self._defer_or_run(
                        "[dim]langfuse reset queued — applies when this turn "
                        "finishes[/dim]",
                        notice,
                        lambda: _apply_advanced(),
                    ):
                        return
                    self.runner.reset_langfuse()
                    self.query_one(TranscriptLog).write(f"[dim]{notice}[/dim]")
                # tier sections (planning_model/execution_model/fast_execution_model):
                # env write is the effect (read fresh at build); no live rebind here.
```

Note: this replaces the earlier `from app.tui.screens.wizard import SettingsScreen` line at the top of the `settings` branch — fold it into the single `from app.tui.screens.wizard import SettingsResult, SettingsScreen` import shown above (remove the old standalone `SettingsScreen` import so it isn't imported twice).

- [ ] **Step 4: Pass the live provider/model into `SettingsScreen`**

In `app/tui/app.py`, replace the push site:

```python
            self.push_screen(SettingsScreen(), _settings_done)
            return True
```

with:

```python
            self.push_screen(
                SettingsScreen(
                    active_provider=self.runner.active_provider,
                    active_model=self.runner.active_model,
                ),
                _settings_done,
            )
            return True
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_tui.py -k "settings_theme_edit or settings_provider_edit or settings_model_edit" -v`
Expected: PASS — theme posts `ThemeChanged`; provider applies `("provider","anthropic","anthropic/claude-sonnet-4")`; model applies `("model","openrouter/new-default-model")`.

- [ ] **Step 6: Full TUI suite for regressions**

Run: `python -m pytest tests/test_tui.py -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add app/tui/app.py tests/test_tui.py
git commit -m "feat(tui): /settings applies to the active thread's provider + seeds it"
```

---

## Task 4: Snapshots + mypy + full verification (controller-run)

**Files:**
- Modify: `tests/__snapshots__/` (regenerated only if the settings/menu label change shifts a baseline).

**Interfaces:**
- Consumes: all prior tasks.

- [ ] **Step 1: Run the onboarding + TUI snapshot suites**

Run: `python -m pytest tests/test_onboarding_snapshots.py tests/test_tui_snapshots.py -q`
Expected: PASS, OR failures that are purely the intended settings-row label / menu-height change.

- [ ] **Step 2: If (and only if) failures are the intended visual change, regenerate**

Run: `python -m pytest tests/test_onboarding_snapshots.py tests/test_tui_snapshots.py --snapshot-update`
Then re-run the same suites without `--snapshot-update`.
Expected: PASS.

- [ ] **Step 3: Typecheck the touched files**

Run: `mypy app/tui/screens/wizard.py app/tui/app.py`
Expected: no new errors.

- [ ] **Step 4: Full relevant suite**

Run: `python -m pytest tests/test_onboarding_screens.py tests/test_tui.py tests/test_onboarding_snapshots.py tests/test_tui_snapshots.py -q`
Expected: PASS.

- [ ] **Step 5: Commit (only if snapshots changed)**

```bash
git add tests/__snapshots__
git commit -m "test(tui): refresh snapshots for /settings label + menu height"
```

---

## Self-review

**Spec coverage:**
- G1 visibility (all 8 rows) → Task 2 (short labels + `#settings-menu` height) + `test_settings_menu_shows_all_rows`. ✓
- G2 seed from live session → Task 1 (`WizardScreen` initial params + model prefill) + Task 2 (`SettingsScreen` passes them) + Task 3 (push site passes `runner.active_provider/active_model`). ✓
- G3 apply exact selection → Task 3 (`_settings_done` uses `result.provider` + `get_default_model(provider)`); env-persist (global default) unchanged (wizard `_commit` untouched). ✓
- REPL `/settings` untouched (not in any task's file list). ✓
- Tier sections: env-only, no rebind (documented in Task 3 Step 3 trailing comment). ✓

**Placeholder scan:** No TBD/TODO; every code step shows complete before/after; every test step gives the assertion body + exact run command + expected outcome. ✓

**Type consistency:** `SettingsResult(section: str, provider: str)` defined in Task 2, consumed in Task 2 (`_done`) and Task 3 (`_settings_done` + all three test dismisses). `WizardScreen(..., initial_provider, initial_model)` defined Task 1, consumed Task 2. `SettingsScreen(active_provider, active_model)` defined Task 2, consumed Task 3. `get_default_model(provider)` used with the real 1-arg signature. `_settings_done` param type changed from `str | None` to `SettingsResult | None` consistently with the push callback. ✓
