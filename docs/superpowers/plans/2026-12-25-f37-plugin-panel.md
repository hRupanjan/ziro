# F37 Plugin Panel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Browse marketplace plugins in the panel, and install, update, uninstall and re-trust from it with the same consent as the commands.

**Architecture:** `PluginFlow` runs one operation against the existing installer and asks its questions through callbacks. The panel gains a second view and supplies those callbacks as modals. The installer does not change.

**Tech Stack:** Python 3.11, Textual, pytest with Textual pilot, mypy. No new dependency.

**Spec:** [2026-12-25-plugin-panel-and-export-design.md](../specs/2026-12-25-plugin-panel-and-export-design.md), sections 1 to 3.

## Global Constraints

- No network, git, npm or tree copy on the UI thread: every installer and marketplace call goes through `asyncio.to_thread`.
- Plugin and marketplace text passes `printable_ascii`, then `rich.markup.escape`.
- No em-dashes in user-facing text. `uv run mypy .` stays clean.
- UI snapshots are regenerated on Linux only.
- The button row holds at most four buttons.
- The existing `/plugins` command tests pass unedited.
- Every task ends with `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.

## Review Focus

1. **The panel is closed while a consent question is open.** The staged tree is removed. Task 3 `test_closing_panel_cancels_staged`.
2. **A command source changes its command between the question and the run.** It is asked again, not run. Task 1 `test_changed_command_is_asked_again`.
3. **A slash command had an install waiting.** It is cancelled and named. Task 1 `test_waiting_install_is_cancelled_first`.
4. **Two marketplaces offer the same plugin name.** Each row installs its own. Task 2 `test_same_name_two_marketplaces`.
5. **A description contains markup or escape codes.** It is shown as text. Task 2 `test_listing_text_is_inert`.

---

### Task 1: The flow

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/plugin_flow.py`
- Test: `tests/test_plugin_flow.py`

**Interfaces, consumed:** `installer.stage_listing`, `stage_update`, `commit`, `next_dependency_stage`, `retrust`, `remove`; `_refresh_marketplace` (`ziro_cli/cli/plugin.py:213`).

**Interfaces, produced:**

```python
Decision = Literal["install", "safe_only", "cancel"]

class FlowUI(Protocol):
    async def ask_consent(self, manifest: ConsentManifest, *, dependency_of: str = "") -> Decision: ...
    async def ask_command(self, text: str) -> bool: ...
    def status(self, text: str) -> None: ...
    async def after_change(self, plugin_id: str, installed: bool) -> None: ...   # hot-load, then options

class PendingSlot(Protocol):
    pending_plugin_install: object | None      # the runner

class PluginFlow:
    def __init__(self, ui: FlowUI, slot: PendingSlot) -> None: ...
    busy: bool
    async def install(self, listing: PluginListing) -> InstallResult | None: ...
    async def update(self, plugin_id: str) -> InstallResult | None: ...
    async def retrust(self, plugin_id: str) -> InstallResult | None: ...
    async def remove(self, plugin_id: str, *, keep_data: bool) -> bool: ...
```

`None` means another operation is running.

- [ ] **Step 1: Failing tests**, with a recording fake UI and a monkeypatched installer.

```python
async def test_install_commits_the_decision(): ...               # "install" and "safe_only" reach commit unchanged
async def test_cancel_commits_cancel_and_clears_slot(): ...
async def test_task_cancelled_during_question_discards_staged(): ...  # commit(staged, "cancel") exactly once
async def test_running_commit_is_not_interrupted(): ...           # cancelled mid-commit: the thread finishes, after_change still runs
async def test_waiting_install_is_cancelled_first(): ...          # slot holds an old staged; commit(old, "cancel"), status names it
async def test_command_is_shown_and_only_that_text_approved(): ...
async def test_changed_command_is_asked_again(): ...              # second needs_approval with other text -> a second ask_command
async def test_declined_command_runs_nothing(): ...
async def test_each_dependency_asks_for_itself(): ...             # two dependencies, two questions, dependency_of set
async def test_declined_dependency_keeps_the_plugin(): ...
async def test_update_refreshes_marketplace_first(): ...
async def test_unchanged_update_asks_nothing(): ...
async def test_retrust_passes_shown_hash(): ...
async def test_installer_runs_off_the_loop_thread(): ...          # thread ident differs from the loop's
async def test_second_operation_returns_none(): ...
async def test_error_and_refused_reach_status(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_plugin_flow.py -q`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement.** One private `_run(stage)` loop covers install and update: stage, command question, consent, commit, dependencies. Put the staged object in the slot while a question is open and clear it in `finally`. Shield the commit with `asyncio.shield`.
- [ ] **Step 4:** Run again: PASS. Full suite and mypy.
- [ ] **Step 5:** Commit `feat(plugins): install flow with UI callbacks`.

### Task 2: The Available view

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py`, `packages/ziro-cli/src/ziro_cli/tui/styles.tcss` (`:338-349`)
- Test: `tests/test_plugin_panel_available.py`

**Interfaces, produced:**
- `available_rows(listings: Sequence[PluginListing], installed: Collection[str], query: str) -> list[PluginListing]`: pure. Compares install ids (the ledger's spelling, through `normalize_plugin_id`); sorts by name, then marketplace.
- `PluginPanel.view: reactive[Literal["installed", "available"]]`, `action_switch_view()`, `action_focus_filter()`.

- [ ] **Step 1: Failing tests** (pilot, modelled on `tests/test_plugin_panel.py`, `_make_host`).

```python
def test_available_rows_hides_installed_by_id(): ...
def test_available_rows_filters_name_and_description(): ...
async def test_tab_switches_view_and_keeps_selection(): ...
async def test_rows_appear_per_marketplace(): ...          # the first is visible while the second still loads
async def test_failed_marketplace_shows_reason(): ...
async def test_no_marketplaces_shows_how_to_add_one(): ...
async def test_open_does_not_refresh_and_f_does(): ...
async def test_same_name_two_marketplaces(): ...           # distinct row keys
async def test_listing_text_is_inert(): ...                # "[red]x[/red]\x1b[2J" rendered as text, one line
async def test_typing_in_filter_does_not_trigger_keys(): ... # "i", "x", "u" go into the input
async def test_late_result_after_close_is_ignored(): ...
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** Load with a Textual worker, one `asyncio.to_thread` call per marketplace. `list_plugins(name)` skips a broken marketplace silently, so call `parse_marketplace(name)` first and show its failure. Bind `tab` with `priority=True`, and check that focus can still leave the filter with `Esc`. An `Esc` in the filter returns to the table; a second one closes the panel.
- [ ] **Step 4:** Tests PASS with `tests/test_plugin_panel.py` and `tests/test_plugin_panel_thread_state.py` unedited. Full suite, mypy.
- [ ] **Step 5:** Commit `feat(tui): browse marketplace plugins in the panel`.

### Task 3: Modals and actions

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/tui/plugin_modals.py`
- Modify: `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py`, `packages/ziro-cli/src/ziro_cli/tui/app.py` (`action_open_plugins`, `:1831`), `styles.tcss`
- Test: `tests/test_plugin_panel_actions.py`, UI snapshots

**Interfaces, produced:**
- `PluginConsentModal(ModalScreen[Decision])`, `PluginCommandModal(ModalScreen[bool])`, `PluginRemoveModal(ModalScreen[Literal["remove", "keep_data", "cancel"]])`
- `PluginPanel(..., flow_slot: PendingSlot | None = None, on_changed: Callable[[], Awaitable[None]] | None = None)`; `None` keeps the panel as it is today, so existing tests need no change.
- Keys `i`, `u`, `x`, `t`.

- [ ] **Step 1: Failing tests.**

```python
async def test_consent_text_equals_the_command(): ...       # render_consent_manifest output, verbatim
async def test_cancel_is_focused_everywhere(): ...          # Enter on an untouched modal installs or removes nothing
async def test_safe_only_offered_only_with_dangerous_grants(): ...
async def test_long_manifest_scrolls_and_buttons_stay_visible(): ...   # 80x24
async def test_install_moves_row_to_installed_and_hotloads(): ...
async def test_options_modal_opens_when_options_missing(): ...
async def test_update_and_trust_only_apply_where_they_can(): ...       # one-line reason, no call
async def test_remove_names_options_and_secrets(): ...
async def test_remove_keep_data(): ...
async def test_removing_active_plugin_reconciles_mcp(): ...
async def test_closing_panel_cancels_staged(): ...
async def test_keys_refused_while_busy(): ...
async def test_install_with_real_installer_from_local_marketplace(tmp_path): ...
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** The panel implements `FlowUI`: each question is `await self.app.push_screen_wait(modal)` inside a worker. `on_changed` runs the coroutine that `_plugin_hotload_coro` (`builtins.py:1324`) builds, so both paths load the same way. On unmount, cancel the worker; Task 1 does the cleanup.
- [ ] **Step 4:** Regenerate snapshots on Linux and look at each one. Full suite, mypy.
- [ ] **Step 5:** Run ziro, add a local marketplace, then install, update, answer a trust and remove one plugin. Record it in the pull request.
- [ ] **Step 6:** Commit `feat(tui): install, update, remove and re-trust plugins from the panel`.

### Task 4: Documentation

**Files:**
- Modify: `apps/docs/guides/plugins.mdx`, `apps/docs/interfaces/commands.mdx`, `AGENTS.md` (the plugin panel entry), `ROADMAP.md` (F37 row)

- [ ] **Step 1:** Describe the two views, the keys, and what uninstall deletes. Run `pnpm --filter @ziro/docs check`.
- [ ] **Step 2:** Commit `docs(plugins): panel browse and install`.
