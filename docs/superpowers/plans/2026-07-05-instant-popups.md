# Instant Centered Popups — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** All six F28-family screens become centered `ModalScreen` overlays (chat dimmed behind, Esc closes); popup commands open instantly mid-turn instead of queueing; mid-turn mutations defer to a turn-end action queue with an honest notice.

**Architecture:** Two batches. Batch P1 (screens only): ModalScreen conversion + shared backdrop CSS + Esc coverage + snapshot regen. Batch P2 (app/commands): `SAFE_WHILE_BUSY_COMMANDS` extension + `_deferred_actions` queue in ZiroTUI + defer wiring at every mutation producer + turn-end drain ordered before queued-input replay.

**Spec:** `docs/superpowers/specs/2026-07-05-instant-popups-design.md`
**Branch:** `feature/first-run-onboarding`.

## Global Constraints

- `import app.tui.app` and `app/tui/screens/*` module scope stay torch/config-free.
- Dismissal CONTRACTS unchanged (types and values of every screen's `dismiss(...)`); `_advance_flow`, the launch mandatory-loop, and all existing callbacks must work unmodified.
- Backdrop style: mirror the existing modal family (`app/tui/modals.py`, `app/tui/mcp_panel.py`) — read theirs first, reuse the idiom, do not invent a new one.
- Esc semantics per screen: pickers → `dismiss(None)` (exists); SettingsScreen → close (exists); WizardScreen → `action_skip_section` (exists; on a single optional section this closes); VoiceSetupScreen → Not-now/False (exists). Verify each still fires as a ModalScreen (modal binding chains differ — priority bindings on the App are gated by `check_action`'s pushed-screen test, which covers modals; the screens' OWN bindings must keep working).
- `SAFE_WHILE_BUSY_COMMANDS` exact new value: `frozenset({"mcp", "skills", "help", "h", "settings", "thread", "threads", "resume", "user", "voice"})`.
- Deferred queue: `_deferred_actions: list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]]` — (done-notice, coroutine FACTORY). Producers append only when `self._busy`; idle behavior byte-identical to today. Drain at the turn-end boundary BEFORE `_pending_input` replay, FIFO.
- Mid-turn voice INSTALL may run concurrently (I/O only, no graph state) — the voice confirm path defers only the final `VoiceSession.build`+enable when busy, not the screen.
  CORRECTION for the implementer: simplest correct rule — defer the ENTIRE install-and-enable action when busy (one deferred action), since `manager.add` also re-registers tools into the shared registry which a running turn may be iterating. Note the notice text: "voice setup queued — starts when this turn finishes".
- Windows: `uv run pytest …`, `uv run mypy app`. Known pre-existing failures: `test_launch_sync.py::test_real_launch_json_is_in_sync` (revert `.vscode/launch.json` if it runs), rare Pilot timing flakes (`test_pageup_scrolls_transcript_even_while_busy`, `test_turn_error_while_modal_open_is_cleaned_up_automatically`) — pass standalone.
- Commits: conventional prefix + trailer `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Batch P1: ModalScreen conversion (one commit)

**Files:** `app/tui/screens/wizard.py`, `app/tui/screens/pickers.py`, `app/tui/screens/voice_setup.py`; tests: `tests/test_onboarding_screens.py` (adjust if any test asserts `Screen`-ness), `tests/test_onboarding_snapshots.py` (regen baselines).

**Steps:**
- [ ] Read `app/tui/modals.py` + `app/tui/mcp_panel.py` backdrop/centering CSS. Write a failing Pilot test: push each of the six screens over a host app that has visible content; assert `isinstance(app.screen, ModalScreen)` for each (RED: they're plain Screens).
- [ ] Convert all six classes to `ModalScreen[T]` (import from `textual.screen`); apply the family backdrop via the shared CSS blocks (`_BOX_CSS`, `WizardScreen.DEFAULT_CSS`, voice_setup CSS) — centered box unchanged, add the dim backdrop idiom from the modal family. Keep every binding, `dismiss` value, and callback contract identical.
- [ ] Verify Esc on each screen still fires its existing close/skip/cancel action under ModalScreen (existing Esc tests must stay green — run `tests/test_onboarding_screens.py` in full).
- [ ] Regenerate ALL six snapshot baselines (`uv run pytest tests/test_onboarding_snapshots.py --snapshot-update`), then verify stable across two plain runs.
- [ ] Full sweep: `uv run pytest tests/test_onboarding_screens.py tests/test_onboarding_snapshots.py tests/test_onboarding_launch.py tests/test_tui.py -v` + `uv run mypy app` → green/clean. The launch-flow Pilot tests (flow completes, pickers present) are the regression net for `_advance_flow` compatibility.
- [ ] Commit: `feat(tui): all onboarding/settings/voice screens are centered modal overlays`.

### Batch P2: busy bypass + deferred actions (one commit)

**Files:** `app/commands/builtins.py` (`SAFE_WHILE_BUSY_COMMANDS`), `app/tui/app.py` (queue + drain + producer wiring); tests: `tests/test_tui.py` (or wherever `_handle_command` Pilot tests live — follow the file).

**Steps:**
- [ ] Failing tests first (real ZiroTUI, stub runner, force `self._busy = True`):
  1. `await app._handle_command("/settings")` → SettingsScreen is on top, transcript has NO "queued" line. Same for `/thread`, `/user` (pickers open).
  2. Simulate a mid-busy thread pick (invoke the pick callback with an indexed tid while busy): stub runner's `switch_agent`/`switch_thread` NOT called yet; transcript contains "queued — applies when this turn finishes"; then invoke the turn-end drain directly and assert the switch ran (record call order on the stub).
  3. Idle regression: same pick with `_busy = False` applies immediately (existing tests may already cover — verify, don't duplicate).
- [ ] Implement: extend the frozenset (exact value in Global Constraints). Add `self._deferred_actions` to `ZiroTUI.__init__`. Add `_defer_or_run(notice_queued: str, notice_done: str, factory)` helper: busy → append `(notice_done, factory)` + `log.write(notice_queued)`; idle → run now (via the same code path the producer uses today). Wire producers: `_picked_thread`/the `/thread <n|id|new>` arg path, `_picked_user`, `_settings_done` rebind cases, voice install-confirm. Locate the turn-end boundary (where `_busy` flips false after `_drive` — its `finally`) and drain: for each `(notice, factory)` FIFO, `log.write(notice)` then run `factory()` through `_switch`/the appropriate worker; drain BEFORE `_pending_input` replay. Note `_drive`'s finally runs per turn including drained queued turns — guard re-entrancy (drain only when `_deferred_actions` non-empty; actions themselves must not re-trigger a drain).
- [ ] Sweep: `uv run pytest tests/test_tui.py tests/test_onboarding_screens.py tests/test_onboarding_commands.py tests/test_commands.py tests/test_instant_tui.py -v` + `uv run mypy app` → green/clean.
- [ ] Commit: `feat(tui): popup commands bypass the busy queue; mid-turn mutations defer to turn end`.

### Batch P3 (fold into P2's commit if trivial): docs

- [ ] CLAUDE.md F28/F14 sections: one sentence — popups open instantly over the chat even mid-turn; mid-turn mutations apply at turn end. Reconcile any "queued" claims.
