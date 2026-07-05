# Thread Deletion — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: subagent-driven-development or executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** delete a thread (index entry + checkpointed conversation, not memory) with a confirm modal, from the in-chat `/threads` picker, the launch-time picker, and REPL `/thread delete`.

**Spec:** `docs/superpowers/specs/2026-07-05-thread-deletion-design.md`
**Branch:** `feature/chat-experience-n2`. Two batches, review gate each.

## Global Constraints
- `app/onboarding/*` stays torch/config-free (`delete_entry` is pure JSON — no new imports). The purge/orchestrator live in `app/memory/checkpointer.py` (checkpointer import allowed there); `delete_thread` imports `threads_index.delete_entry` function-locally.
- `import app.tui.app`/`app/tui/screens/*` stay torch/config-free; new modal imports function-local where they touch heavier code.
- Deletion is permanent and never touches memory. Every primitive is no-op-safe (missing thread/entry → False/no-op, never raises).
- Windows: `uv run pytest …`, `uv run mypy app`. Known pre-existing failures: `test_launch_sync` (revert `.vscode/launch.json`), Pilot timing flakes (`test_pageup…`, `test_turn_error…`) — pass standalone.
- Commits: conventional prefix + `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Batch 1 — Primitives + confirm modal (one commit)

**Files:** `app/onboarding/threads_index.py` (`delete_entry`), `app/memory/checkpointer.py` (`purge_thread`, `delete_thread`), `app/tui/screens/info_modals.py` (`ConfirmModal`); tests: `tests/test_onboarding_threads_index.py`, a new `tests/test_thread_delete.py`, `tests/test_onboarding_screens.py`.

- [ ] RED tests:
  1. `delete_entry`: seed the index (ZIRO_WORKSPACE tmp fixture) with two threads; `delete_entry(tid1)` returns True and the entry is gone, the other remains; `delete_entry("missing")` returns False, no raise.
  2. `delete_thread` (async): a stub checkpointer whose `adelete_thread` records the thread_id; seed an index entry; `await delete_thread(tid, checkpointer=stub)` → stub recorded tid AND the index entry is gone, returns True. A stub whose `adelete_thread` raises → `delete_thread` still removes the entry and does not raise (best-effort).
  3. `purge_thread` (async): monkeypatch `get_checkpointer` to yield the stub; `await purge_thread(tid)` → stub recorded tid.
  4. `ConfirmModal`: Pilot — push `ConfirmModal("Delete X?")`; pressing the Delete button dismisses True; Cancel/Esc dismiss False.
- [ ] Implement:
  - `threads_index.delete_entry(thread_id) -> bool`: `idx = load_index(); existed = thread_id in idx; idx.pop(thread_id, None); atomic_write_json(index_path(), idx); return existed`. (Only write if existed, to avoid needless writes — or always write; keep simple.)
  - `app/memory/checkpointer.py`: `async def purge_thread(thread_id: str) -> None` (open `get_checkpointer()` briefly, `await cp.adelete_thread(thread_id)`, swallow errors); `async def delete_thread(thread_id, *, checkpointer=None) -> bool` (purge via passed checkpointer else `purge_thread`, wrapped in try/except; then `from app.onboarding.threads_index import delete_entry; return delete_entry(thread_id)`).
  - `ConfirmModal(ModalScreen[bool])` in info_modals.py: centered box (match the family), a message `Static`, `[Delete]` (variant="error") + `[Cancel]` buttons, `Binding("escape","cancel")`; `on_button_pressed`/`action_cancel` → `dismiss(True/False)`.
- [ ] GREEN + `uv run pytest tests/test_onboarding_threads_index.py tests/test_thread_delete.py tests/test_onboarding_screens.py -v`; `uv run mypy app` clean.
- [ ] Commit: `feat(chat): thread-delete primitives + confirm modal`.

---

### Batch 2 — Wiring (one commit)

**Files:** `app/tui/screens/pickers.py` (`ThreadPickerScreen` `on_delete` + Del key + in-place removal), `app/tui/app.py` (`/threads` wires `on_delete`; launch-flow `_advance_flow` wires the launch purge; delete-current-thread handling), `app/commands/session.py` + `app/cli/runner.py` (`delete_thread` method), `app/commands/builtins.py` (`/thread delete`); tests: `tests/test_onboarding_screens.py`, `tests/test_tui.py`, `tests/test_onboarding_commands.py`; docs: CLAUDE.md.

- [ ] RED tests:
  1. `ThreadPickerScreen(rows, on_delete=stub)`: highlight a thread row, press `delete` → a `ConfirmModal` is pushed; confirm → `on_delete` called with that tid and the row is removed from the OptionList (assert the option count dropped and the tid is gone); Del on the "+ New thread" row → no modal, no call.
  2. REPL `/thread delete <n>`: stub session with `delete_thread` recording the tid + a `y` confirm (monkeypatch input) → `delete_thread` called; deleting the current thread → `clear_thread`/fresh thread followed.
  3. `ChatSession.delete_thread`/`TurnRunner.delete_thread`: calls the orchestrator with `self._checkpointer` and removes the entry; current-thread delete mints a fresh thread.
  4. Launch picker: `_advance_flow`'s ThreadPickerScreen has `on_delete` wired to the brief-open purge (monkeypatch `get_checkpointer`); a delete there removes the entry.
- [ ] Implement:
  - `ThreadPickerScreen.__init__(rows, allow_new=True, on_delete=None)`; `BINDINGS += Binding("delete","delete_thread","Delete",show=True)`; `action_delete_thread`: if the highlighted option is a real thread (not the `_NEW` sentinel) and `on_delete` set → `self.app.push_screen(ConfirmModal(f"Delete '{title}' and its conversation? This can't be undone."), lambda ok: ok and self._do_delete(tid))`; `_do_delete` runs `on_delete(tid)` (a worker, since it's async) and removes the option in place. Update the hint to mention "Del to delete".
  - `app/tui/app.py`: the `/threads` branch passes `on_delete=self._delete_thread_live` (a coroutine that calls `self.runner.delete_thread(tid)` and returns True/False); after deleting the CURRENT thread, `new_thread()` + clear transcript + refresh footer. The launch `_advance_flow` ThreadPickerScreen passes `on_delete` = a launch purge (`from app.memory.checkpointer import delete_thread`; `await delete_thread(tid)`); function-local imports.
  - `ChatSession.delete_thread`/`TurnRunner.delete_thread(thread_id)`: `from app.memory.checkpointer import delete_thread as _del; await _del(thread_id, checkpointer=self._checkpointer/self.checkpointer)`; if `thread_id == self.thread_id`: `self.clear_thread()`/`self.new_thread()`.
  - `_thread` REPL handler (builtins.py): `delete`/`rm` subcommand → resolve `<n|id>` via `threads_for`; `input("Delete '…' permanently? [y/N] ")`; on `y` → `session.pending_coro = session.delete_thread(tid)` (+ note current-thread handling); arg-less → usage.
  - CLAUDE.md: one line — threads can be deleted (index + checkpoint) from `/threads` (Del), the launch picker, and REPL `/thread delete`.
- [ ] GREEN + `uv run pytest tests/test_onboarding_screens.py tests/test_tui.py tests/test_onboarding_commands.py tests/test_commands.py tests/test_runner.py -v`; `uv run mypy app` clean; snapshots stable (regen only a legitimately-new ConfirmModal baseline if one is added).
- [ ] Commit: `feat(chat): delete threads from the picker, launch flow, and REPL`.
