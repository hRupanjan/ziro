# F37 Plugin Panel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Browse marketplace plugins in the panel, and install, update, uninstall and re-trust from it with the same consent as the commands.

**Architecture:** `PluginFlow` runs one operation against the existing installer and asks its questions through callbacks. The panel gains a second view and supplies those callbacks as modals. The installer does not change.

**Tech Stack:** Python 3.11, Textual, pytest with Textual pilot, mypy. No new dependency.

**Spec:** [2026-12-25-plugin-panel-and-export-design.md](../specs/2026-12-25-plugin-panel-and-export-design.md), sections 1 to 3.

## Global Constraints

- No network, git, npm or tree copy on the UI thread: every installer and marketplace call goes through `asyncio.to_thread`.
- Plugin and marketplace text passes `printable_ascii`, then `escape_markup` (or `markup=False`) in a `Static`, and `rich.markup.escape` only in table cells: a `Static` parses markup differently, and `[Context: x` escaped with Rich's function crashes it.
- No em-dashes in user-facing text. `uv run mypy .` stays clean.
- UI snapshots are regenerated on Linux only.
- The button row holds at most four buttons.
- The existing `/plugins` command tests pass unedited.
- Every task ends with `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.

## Review Focus

1. **The panel is closed during a fetch or while a consent question is open.** The staged tree is removed. Task 1 `test_cancelled_during_staging_discards_the_result`, Task 3 `test_closing_panel_cancels_staged`.
2. **A command source changes its command between the question and the run.** It is asked again, not run. Task 1 `test_changed_command_is_asked_again`.
3. **An update is a downgrade.** The question shows the same warning as the command. Task 1 `test_staging_notes_reach_the_question`.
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
    async def ask_consent(self, manifest: ConsentManifest, *, notes: Sequence[str] = (), dependency_of: str = "") -> Decision: ...  # notes: StagedInstall.notes, shown above the manifest
    async def ask_command(self, text: str) -> bool: ...
    def status(self, text: str) -> None: ...
    async def after_change(self, plugin_id: str, installed: bool) -> None: ...   # hot-load, then options

class PluginFlow:
    def __init__(self, ui: FlowUI) -> None: ...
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
async def test_cancel_commits_cancel(): ...
async def test_task_cancelled_during_question_discards_staged(): ...  # commit(staged, "cancel") exactly once
async def test_running_commit_is_not_interrupted(): ...           # cancelled mid-commit: the thread finishes, after_change still runs
async def test_cancelled_during_staging_discards_the_result(): ...    # stage_listing, stage_update and next_dependency_stage
async def test_staging_notes_reach_the_question(): ...            # a downgrade; InstallResult.notes reach status
async def test_command_is_shown_and_only_that_text_approved(): ...
async def test_changed_command_is_asked_again(): ...              # the real stage_listing with a command source
async def test_declined_command_runs_nothing(): ...
async def test_each_dependency_asks_for_itself(): ...             # two dependencies, two questions, dependency_of set
async def test_declined_dependency_keeps_the_plugin(): ...        # and it is not offered again
async def test_update_refreshes_marketplace_first(): ...
async def test_unchanged_update_asks_nothing(): ...
async def test_retrust_passes_shown_hash(): ...
async def test_installer_runs_off_the_loop_thread(): ...          # thread ident differs from the loop's
async def test_second_operation_returns_none(): ...
async def test_error_and_refused_reach_status(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_plugin_flow.py -q`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement.** One private `_run(stage)` loop covers install and update: stage, command question, consent, commit, dependencies. Keep the staged object in a local variable; the runner's `pending_plugin_install` belongs to the slash commands, and every staging has a directory of its own.
  - Shield the commit **and every staging call** with `asyncio.shield`: cancelling `asyncio.to_thread` does not stop its thread. On cancellation wait for the staging result and commit it with `cancel`.
  - `needs_approval` comes back only when no approve callback was given (`installer.py:491-500`); a callback that says no gives `refused`. So the callback records the text it gets, and if staging answers `refused` with a text other than the approved one, ask about the recorded text.
  - Dependencies follow `_install_dependencies` (`installer.py:1410-1433`): always pass the root's id, stop at any result other than installed or safe-only, keep the cap. `_commit_in_thread` passes the dependency's own id; do not copy that.
- [ ] **Step 4:** Run again: PASS. Full suite and mypy.
- [ ] **Step 5:** Commit `feat(plugins): install flow with UI callbacks`.

### Task 2: The Available view

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py`, `packages/ziro-cli/src/ziro_cli/tui/styles.tcss` (`:338-349`)
- Test: `tests/test_plugin_panel_available.py`

**Interfaces, produced:**
- `available_rows(listings: Sequence[PluginListing], installed: Collection[tuple[str, str]], query: str) -> list[PluginListing]`: pure. `installed` holds `(marketplace, entry name)` pairs. The loading thread builds them from the ledger and follows `renames` with `resolve_rename`: a renamed plugin keeps its old ledger id and would otherwise be offered as new. Of entries with the same name in one marketplace the last counts, as in `find_listing`. Sorts by name, then marketplace.
- `PluginPanel.view: reactive[Literal["installed", "available"]]`, `action_switch_view()`, `action_focus_filter()`.

- [ ] **Step 1: Failing tests** (pilot, modelled on `tests/test_plugin_panel.py`, `_make_host`).

```python
def test_available_rows_hides_installed_by_id(): ...
async def test_renamed_plugin_is_not_offered(): ...
async def test_duplicate_entry_is_one_row(): ...           # DataTable.add_row raises on a second key
def test_available_rows_filters_name_and_description(): ...
async def test_tab_switches_view_and_keeps_selection(): ...
async def test_rows_appear_per_marketplace(): ...          # the first is visible while the second still loads
async def test_failed_marketplace_shows_reason(): ...
async def test_failed_refresh_keeps_the_old_rows(): ...
async def test_no_marketplaces_shows_how_to_add_one(): ...
async def test_open_does_not_refresh_and_f_does(): ...
async def test_same_name_two_marketplaces(): ...           # distinct row keys
async def test_listing_text_is_inert(): ...                # "[red]x[/red]\x1b[2J" rendered as text, one line
async def test_typing_in_filter_does_not_trigger_keys(): ... # "i", "x", "u" go into the input
async def test_late_result_after_close_is_ignored(): ...
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** Load with a Textual worker, one `asyncio.to_thread` call per marketplace. `list_plugins(name)` skips a broken marketplace silently, so call `parse_marketplace(name)` first. It returns `None` without a reason, so show the text of `check_marketplace(name)` when that refuses, and otherwise "could not be fetched or read". After a failed `f`, list the checkout that is still there and add "refresh failed". Bind `tab` with `priority=True`, and check that focus can still leave the filter with `Esc`. An `Esc` in the filter returns to the table; a second one closes the panel.
- [ ] **Step 4:** Tests PASS with `tests/test_plugin_panel.py` and `tests/test_plugin_panel_thread_state.py` unedited. Full suite, mypy.
- [ ] **Step 5:** Commit `feat(tui): browse marketplace plugins in the panel`.

### Task 3: Modals and actions

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/tui/plugin_modals.py`
- Modify: `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py`, `packages/ziro-cli/src/ziro_cli/tui/app.py` (`action_open_plugins`, `:1844`), `styles.tcss`
- Test: `tests/test_plugin_panel_actions.py`, UI snapshots

**Interfaces, produced:**
- `PluginConsentModal(ModalScreen[Decision])`, `PluginCommandModal(ModalScreen[bool])`, `PluginRemoveModal(ModalScreen[Literal["remove", "keep_data", "cancel"]])`
- `PluginPanel(..., flow: PluginFlow | None = None)`; `None` keeps the panel as it is today, without the new keys, so existing tests need no change.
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
async def test_trust_applies_to_pending_consent_too(): ...  # discovery.plugin_needs_consent(id)
async def test_reopened_panel_sees_the_running_flow(): ...
async def test_options_close_before_the_next_dependency_asks(): ...
async def test_remove_names_options_and_secrets(): ...
async def test_remove_keep_data(): ...
async def test_removing_active_plugin_reconciles_mcp(): ...
async def test_closing_panel_cancels_staged(): ...
async def test_keys_refused_while_busy(): ...
async def test_install_with_real_installer_from_local_marketplace(tmp_path): ...
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** The app owns the flow, its worker and the `FlowUI`, so an operation outlives the panel; each question is `await self.push_screen_wait(modal)` inside that worker, and status goes to the panel's detail line or, when it is closed, to `app.notify`. Closing the panel cancels the worker; Task 1 does the cleanup and lets a running commit finish. `after_change` awaits `self._submit(_plugin_hotload_coro(self.runner, console))` (`builtins.py:1398`), because the MCP connections belong to the graph loop, not the UI loop. Then it calls `_refresh_plugin_commands()`, `_refresh_plugin_sidebar()` and `_reapply_theme()`, and awaits the options modal; `_open_config` returns at once.
- [ ] **Step 4:** Regenerate snapshots on Linux and look at each one. Full suite, mypy.
- [ ] **Step 5:** Run ziro, add a local marketplace, then install, update, answer a trust and remove one plugin. Record it in the pull request.
- [ ] **Step 6:** Commit `feat(tui): install, update, remove and re-trust plugins from the panel`.

### Task 4: Documentation

**Files:**
- Modify: `apps/docs/guides/plugins.mdx`, `apps/docs/interfaces/commands.mdx`, `AGENTS.md` (the plugin panel entry), `docs/planning/roadmap.md` (F37 row)

- [ ] **Step 1:** Describe the two views, the keys, and what uninstall deletes. Run `pnpm --filter @ziro/docs check`.
- [ ] **Step 2:** Commit `docs(plugins): panel browse and install`.
