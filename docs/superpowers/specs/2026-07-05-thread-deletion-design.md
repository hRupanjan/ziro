# Thread Deletion

**Date:** 2026-07-05
**Status:** Approved design, fast-mode
**Branch:** `feature/chat-experience-n2`
**Context:** First of three specs for the flavour re-architecture (independent; ships alone). Later: flavour-as-top-level core (absorbs N2), flavour shared persona.

## Problem

There is no way to delete a thread. Stale/unwanted conversations accumulate in
the `/threads` picker with no removal, and their content lingers in the
checkpoint DB indefinitely.

## Goal

Delete a thread — its index entry **and** its checkpointed conversation —
permanently, with a confirmation, from the in-chat `/threads` picker, the REPL
`/thread delete`, and the launch-time thread picker.

## Non-Goals

- Deleting memory. Memory is agent/flavour-scoped and shared across a scope's
  threads, so deleting one thread must never touch it.
- Bulk/multi-select delete, undo, or trash. One thread at a time, permanent
  (the checkpointer offers no restore).
- Any flavour work — that is the next spec.

## Design

### Deletion primitives

- **`threads_index.delete_entry(thread_id: str) -> bool`** (in
  `app/onboarding/threads_index.py`, config-free): drop the entry from
  `threads.json` (atomic write via the existing `atomic_write_json`); return
  True if it existed. Never raises.
- **Checkpoint purge** — the langgraph checkpointer exposes
  `adelete_thread(thread_id)` (verified on `AsyncSqliteSaver`; same on the
  Postgres saver). Two call paths:
  - *Engine live* (in-chat): use the session's already-open checkpointer.
  - *No engine* (launch picker): a new
    `app/memory/checkpointer.py::purge_thread(thread_id)` opens
    `get_checkpointer()` briefly, `await cp.adelete_thread(thread_id)`, closes.
    Never raises (a missing thread is a no-op).
- **One orchestrator** both faces call, in `app/memory/checkpointer.py`
  (alongside `purge_thread` — both need the checkpointer, and this file is
  outside the config-free onboarding constraint):
  `async delete_thread(thread_id, *, checkpointer=None) -> bool` — purge the
  checkpoint (via the passed checkpointer, else `purge_thread`), then
  `threads_index.delete_entry` (function-local import to avoid a cycle); return
  the entry-existed bool. Never raises (best-effort purge + entry drop).

### Confirm modal

`ConfirmModal(ModalScreen[bool])` (new, `app/tui/screens/info_modals.py` — same
centered modal family): renders a message + `[Delete]` (error variant) /
`[Cancel]` buttons; Esc = Cancel; dismisses `True`/`False`. Reusable for future
destructive confirms.

### TUI — in-chat `/threads` picker

`ThreadPickerScreen` gains an optional `on_delete: Callable[[str],
Awaitable[bool]]`. A `delete` key (the Del key; hint "Del to delete") on a
highlighted *thread* row (not "+ New thread") → push `ConfirmModal` naming the
thread's title → on confirm, `await on_delete(tid)`; on success remove that row
from the `OptionList` in place and **stay open** (delete several, then pick).
The `/threads` command wires `on_delete` to the session's `delete_thread`
(live checkpointer). Deleting the **current** thread → after success, the
`/threads` handler starts a fresh thread (`runner.new_thread()` + clear
transcript), since the session can't point at a purged thread.

### TUI — launch-time thread picker

`_advance_flow` wires the same `ThreadPickerScreen(on_delete=…)` to a launch
purge: `delete_thread(tid, checkpointer=None)` (opens a checkpointer briefly).
After a delete the picker refreshes in place; the launch flow's thread list is
re-read on the next `compute_steps` pass if needed. (If the user deletes every
thread, the picker's "+ New thread" default still stands.)

### REPL — `/thread delete <n|id>`

`_thread` handler gains a `delete`/`rm` subcommand: resolve `<n|id>` against
`threads_for(user)` (same resolution as resume), print a `y/N` confirm, then
`session.delete_thread(tid)`; if it was the current thread, `clear_thread()`.
Arg-less `/thread delete` prints usage.

### Session/runner method

`ChatSession.delete_thread(thread_id)` and `TurnRunner.delete_thread(thread_id)`
(async): `await delete_thread(thread_id, checkpointer=self._checkpointer)`; if
`thread_id == self.thread_id`, follow with the existing fresh-thread path. Both
duck-type the same for the shared REPL handler.

## Edge cases

- Deleting a thread not in the index but present in checkpoints (or vice-versa):
  each primitive is independently a no-op-safe; the orchestrator attempts both.
- Concurrent instances: last-write-wins on `threads.json`; a double delete is a
  harmless no-op.
- Namespaced (`::`) subagent/job threads never appear in the index, so they are
  never offered for deletion.

## Testing

- `delete_entry` removes the entry (atomic) and returns True/False correctly;
  missing id → False, no raise.
- `purge_thread` / `delete_thread` call `adelete_thread` (stub checkpointer
  records the thread_id) and remove the index entry; a stub that raises on
  purge still doesn't crash and the entry removal is attempted.
- `ConfirmModal` dismisses True on Delete, False on Cancel/Esc (Pilot).
- `ThreadPickerScreen`: Del on a thread row → confirm modal → on confirm the
  `on_delete` fires with the tid and the row disappears; Del on "+ New thread"
  is a no-op; Cancel leaves the row.
- REPL `/thread delete <n>` confirms + deletes; deleting the current thread
  starts a fresh one.
- Launch picker delete wires to the brief-open purge (stub `get_checkpointer`).
- Full sweep + `mypy app` green; snapshots stable (ConfirmModal is a new
  baseline if snapshotted; existing baselines unaffected).

## Plan (fast batches)
1. **Primitives + confirm modal:** `delete_entry`, `purge_thread`,
   `delete_thread` orchestrator, `ConfirmModal` + their tests.
2. **Wiring:** ThreadPickerScreen `on_delete` + Del key + in-place removal;
   `/threads` and launch-flow wiring; session/runner `delete_thread`; REPL
   `/thread delete`; tests. Docs sentence.
