# Instant Centered Popups — No Queueing, Overlay Everything

**Date:** 2026-07-05
**Status:** Approved design, pre-implementation
**Depends on:** F28 screens, command consolidation (both on `feature/first-run-onboarding`)

## Problem

User acceptance finding: typing `/settings`, `/thread`, `/user`, or `/voice`
while a turn is running prints `queued (after current turn)` instead of
opening the screen — `SAFE_WHILE_BUSY_COMMANDS` (app/commands/builtins.py:113)
only contains `mcp/skills/help`, so everything else falls to the busy guard
(app/tui/app.py:813). And the F28 screens are full opaque `Screen`s that
replace the chat, unlike the repo's native popups (`McpPanel`, `SkillsModal`,
`ApprovalModal`) which are centered `ModalScreen`s floating over the dimmed
chat. Expected behavior ("like Claude"): every popup opens instantly over the
chat, centered, and closes cleanly.

## Goal

1. All six F28-family screens become centered modal overlays: `WizardScreen`,
   `SettingsScreen`, `UserPickerScreen`, `ThreadPickerScreen`,
   `AgentPickerScreen`, `VoiceSetupScreen` → `ModalScreen[T]` (same dismissal
   contracts), chat dimmed-but-visible behind, one shared overlay style
   matching the existing modal family. **Esc always closes** (pickers →
   cancel/None; settings → close; wizard section → skip; voice → Not now).
2. Popup commands bypass the busy queue: `SAFE_WHILE_BUSY_COMMANDS` grows to
   `{settings, thread, threads, resume, user, voice, mcp, skills, help, h}` —
   typed mid-turn they open instantly.
3. Mid-turn mutations defer, never block, never corrupt: committing a
   session-mutating choice from a popup while a turn runs (thread switch, user
   switch, model-default rebind, voice install-and-enable) closes the popup
   immediately, logs a one-line notice ("… queued — applies when this turn
   finishes"), and runs the action from a small deferred-action queue drained
   at turn end. Idle sessions apply immediately, exactly as today.

## Non-Goals

- REPL changes: the plain REPL is line-based; its inflight queue behavior
  stays. TUI-only feature.
- Changing the launch flow's step logic: the same screens float over the
  freshly painted shell at first run (`_advance_flow` untouched — ModalScreen
  IS a Screen; the mandatory-loop None-re-present behavior is unchanged).
- ApprovalModal/QuestionModal/McpPanel/SkillsModal: already modal; untouched.

## Design

- **Conversion:** each screen's base class flips to `ModalScreen[T]`; the
  shared centered-box CSS gains the modal-family backdrop (mirror how
  `app/tui/modals.py` / `app/tui/mcp_panel.py` style theirs — reuse, don't
  invent). Bindings/dismissal values unchanged; add Esc where a screen lacks
  it. `check_action`'s pushed-screen gate already covers modals.
- **Busy bypass:** extend the frozenset; the TUI's `is_safe_while_busy` path
  (app/tui/app.py:797) then routes these straight to `_handle_command`. Note
  `/thread <id>` WITH an argument is also routed there mid-turn — the handler
  itself defers the mutation (below), so argument forms are safe too.
- **Deferred actions:** `ZiroTUI` gains `_deferred_actions:
  list[tuple[str, Callable[[], Coroutine]]]` (notice, coroutine factory —
  factory so the coroutine is created only when run). Producers: the
  thread-pick callback / `/thread <n|id|new>` arg path, the user-pick
  callback, `_settings_done`'s rebind cases, voice setup's install-confirm.
  Each producer: `if self._busy: append + log notice` else current immediate
  behavior. Drained in the turn-end path (where `_busy` resets after a turn —
  the same boundary that replays `_pending_input`), FIFO, each via the
  existing `_switch`/worker machinery, before queued input replays.
- **Ordering:** deferred ACTIONS run before queued INPUT lines at turn end
  (a queued line may be a message for the new thread the user just picked).

## Testing

- Pilot (real ZiroTUI, stub runner, `_busy=True`): each popup command opens
  its modal instantly with NO "queued" transcript line; Esc closes it.
- Mid-busy thread pick → notice logged, no switch yet; simulate turn end →
  switch applied (stub runner records call order).
- Idle-path regression: picks/settings apply immediately (existing tests).
- Snapshot baselines regenerate for all six screens (backdrop change); two
  consecutive runs stable.
- Full sweep + `mypy app` green.
