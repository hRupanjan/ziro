# F45 Child Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every prompt, the root's and every child's, waits in place on one approval queue that the front-end answers one at a time. A child's permission request reaches the human labelled with the child, a crash asks again without running anything twice, and session grants and session hooks reach every agent of the session.

**Architecture:** Six PRs, one per spec phase, each shippable alone and merged in order:
- Phase 0: the approval queue; the root's prompts wait in place through it in every host (TUI, REPL, headless, queue worker, SDK); LangGraph interrupt only as the fallback for hosts that drive the graph themselves; `sync` saves; a turn cut off by a crash continues only when the user says so.
- Phase 1: children push their permission prompts to the same queue, labelled; session grants; deny rules before grants.
- Phase 2: spawn records, fenced leases, recovery of running children after a restart, spawn calls that reattach.
- Phase 3: a typing badge in the TUI and SDK polling.
- Phase 4: `permissionMode` and `hooks:` in child files; session hooks in children.
- Phase 5: compiled children for the SDK.

Already merged or open ahead of F45: #258 (gate and run passes, request ids), #260 (a child raises permission prompts only), #261 (tool-call journal). Phase 0 branches off master after all three merge.

**Tech Stack:** Python 3.11, LangGraph (`durability`, interrupt for the fallback), aiosqlite / psycopg, Textual, pytest (`-n 8`), mypy.

**Spec:** `docs/superpowers/specs/2026-11-04-child-approvals-mailbox-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- Never write stdout or stderr from the graph background thread (AGENTS.md).
- No em-dashes in user-facing text (tool messages, prompts, notices, docs).
- `uv run mypy .` stays clean; no declared `Any` where a concrete type exists.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Provider and model resolve as one pair; a recovered child keeps the pair it ran with.
- A subagent evaluates its own permission policy; a HITL-gated parent never gets a shell- or write-capable child past the spawn ceiling.
- UI snapshots regenerate on Linux only.
- Each PR: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean. Known flake: `tests/test_bg_shell_store.py::test_spawn_persists_record_then_updates_on_exit`; rerun it alone.
- Before any push or PR, switch gh by `git config user.email` (`hrupanjan@gmail.com` means `gh auth switch -u hRupanjan`), then confirm with `gh api user -q .login`.
- Branches: `feat/f45-p0-approval-queue`, `feat/f45-p1-child-prompts`, `feat/f45-p2-recovery`, `feat/f45-p3-badge-polling`, `feat/f45-p4-child-files`, `feat/f45-p5-compiled`. Each branches off master after the previous one merges.

## Review Focus

1. **Waiting in place across threads.** The graph runs on its own loop and thread; the TUI on another. A push must never block the graph thread, an answer must wake the waiter on its own loop, and a sync prompt tool in an executor thread must be able to block on the same queue. Tests: Task 0.1 `test_answer_wakes_waiter_on_its_loop`, `test_sync_tool_blocks_on_queue_from_executor`, Task 0.3 `test_push_from_graph_thread_does_not_block`.
2. **`/stop` while several requests are queued.** It cancels the root's and the killed foreground children's items, closes the modal of a cancelled item without a key press, keeps background ones (including a killed child's background grandchildren), and leaves no child thread. Tests: Task 0.1 `test_cancel_runs_exact`, Task 0.3 `test_stop_closes_modal_of_cancelled_item_without_key_press`, Task 1.1 `test_stop_cancels_items_and_leaves_no_child_thread`.
3. **A child asking mid-turn in the REPL.** It is shown through `ReplInput` without Enter and never deadlocks. Test: Task 0.4 `test_repl_child_request_shown_mid_turn_without_enter` (the root case in phase 0, the child case added in Task 1.1).
4. **A slow answer.** A waiting child, or a waiting grandchild's ancestors, must not hit `timeout_s`; the timeout loop must not spin; a blocking prompt must not lose a phase 2 lease. Tests: Task 1.1 `test_waiting_does_not_count_toward_timeout`, `test_grandchild_wait_pauses_parent_spawn_clock`, `test_timeout_loop_does_not_spin_after_deadline`, Task 2.2 `test_lease_kept_while_blocking_prompt_open`.
5. **A crash at each point, and a stop that is not a crash.** Prompt open, tool running, model answering, child waiting: on relaunch the user is asked whether to continue; if so nothing runs twice, nothing already answered is asked again, and an open prompt is asked again. A stopped, errored or step-limited turn is never offered. Tests: Task 0.5 `test_crash_with_prompt_open_reasks`, `test_crash_while_tool_runs_does_not_rerun_or_reask`, `test_stopped_turn_never_offered`, Task 2.4 `test_restart_with_child_prompt_open`.
6. **The two paths stay apart.** Anything that changes which prompts a re-run raises, or when grants are saved, is queue-path only; the fallback path (no `ask_human`) must behave exactly as #258 and #261 leave it. Tests: Task 0.2 `test_fallback_unchanged_with_in_tool_interrupt_after_approval`, `tests/test_permission_round_asks.py` and `tests/test_tool_call_journal.py` unmodified.

---

# Phase 0: prompts wait in place (PR `feat/f45-p0-approval-queue`)

### Task 0.1: `ApprovalQueue`

**Files:**
- Create: `packages/ziro-core/src/ziro/graph/approvals.py`
- Test: `tests/test_approval_queue.py`

**Interfaces:**
- Produces, in `ziro.graph.approvals`:
  - `@dataclass(frozen=True) class Pending` with `req: InterruptRequest`, `depth: int`, `lineage: tuple[str, ...]` (run ids from the root down; the root is `()`), `turn_id: str | None` (set on root items only), `seq: int`, `created_at: float` (UTC epoch seconds), `future: concurrent.futures.Future[InterruptResponse]`.
  - `class ApprovalQueue(default: Callable[[InterruptRequest], InterruptResponse] = render_non_interactive)`. All state is guarded by one `threading.Lock`; every method is safe from any thread and never blocks on the UI. No expiry (spec 4.1).
    - `push(req, *, depth=0, lineage=(), turn_id=None) -> concurrent.futures.Future[InterruptResponse]`. A root push (`depth == 0`) requires `turn_id`; a child push must not carry one. With no consumer attached, returns a future already resolved with `default(req)` (`source` from `default`). Cancelling the future removes the item.
    - `attach_consumer() -> detach` and `consumers -> int`: `consume` and the TUI subscriber attach; `run_turn(renderer=...)` attaches for one turn.
    - `current() -> Pending | None`: the item being shown. Once set, it stays until answered or cancelled; a new push never replaces it.
    - `next() -> Pending | None`: takes the next item by `_key` and makes it current; returns the current one if set.
    - `answer(seq, resp) -> bool`: resolves that item's future under the lock, ignoring `InvalidStateError`; clears `current` if it was that item; appends `(turn_id, req, resp)` to the turn log for a root item; `False` if the item is gone.
    - `cancel_turn(turn_id) -> int`: cancels the root items of that turn.
    - `cancel_runs(run_ids: set[str]) -> int`: cancels the items pushed by exactly those runs (the last element of `lineage`), never by prefix.
    - `close() -> None`: cancels every item and refuses later pushes (they resolve with `default`).
    - `turn_log(turn_id) -> list[tuple[InterruptRequest, InterruptResponse]]`, cleared by `drop_turn_log(turn_id)`.
    - Removing an item that is `current` clears `current` and notifies subscribers, so `next()` never returns a dead item.
    - `subscribe(cb) -> unsubscribe`: `cb` runs on the thread that changed the queue, after the lock is released, and must not block.
    - `__len__`
  - The ordering, given in full because it is the algorithm:

```python
def _key(p: Pending) -> tuple[bool, int]:
    return (p.depth != 0, p.seq)  # the root's own requests first, then arrival order
```

  - `ASK_HUMAN_KEY = "ask_human"`, added to the live config keys.
  - `make_ask_human(queue, depth, lineage) -> AskHuman`, where `AskHuman` is a frozen dataclass with `push(req) -> concurrent.futures.Future` only (no read or answer access).
  - `async consume(queue, render) -> None`: takes `next()`, renders it, answers its `seq`, repeats; sleeps on a change notification while empty. A sync `render` runs via `asyncio.to_thread`. If `render` raises after its item was cancelled, the error goes to the file logger only.
  - `CHILD_KINDS = frozenset({InterruptKind.TOOL_PERMISSION})`; `push` raises `ValueError` for a request with a `child` field and another kind (used from phase 1).

- [ ] **Step 1: Write the failing tests:**
  - `test_root_request_first_then_arrival_order`: push child `c1`, child `c2`, then root `p`; `next()` gives `p`, `c1`, `c2`.
  - `test_current_never_replaced_by_new_push`
  - `test_answer_wakes_waiter_on_its_loop`: a waiter on a second loop in another thread awaits `asyncio.wrap_future(fut)`; answering from the main thread completes it.
  - `test_sync_tool_blocks_on_queue_from_executor`: a function in `run_in_executor` blocks on `fut.result()`; answering unblocks it.
  - `test_subscriber_called_outside_lock`
  - `test_cancel_runs_exact`: cancelling run `r1` leaves its child `r1/r2`'s item queued.
  - `test_cancel_turn_cancels_root_items_only`: a background child's item pushed during the turn stays.
  - `test_cancel_wakes_executor_waiter`: a thread blocked on `fut.result()` gets `CancelledError`.
  - `test_close_cancels_everything_and_later_pushes_get_default`
  - `test_no_consumer_answers_with_default_at_once`
  - `test_cancel_current_clears_it_and_notifies`
  - `test_answer_racing_cancel_from_another_thread_is_harmless`
  - `test_answer_after_cancel_returns_false`
  - `test_turn_log_records_root_answers`
  - `test_child_request_of_another_kind_is_rejected`
- [ ] **Step 2: Run.** Expected: FAIL (module missing).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(graph): approval queue`.

### Task 0.2: Every prompt asks through `ask()`

**Files:**
- Modify: `graph/interrupts.py` (`ask`, `aask`, `arequest_permission`; `request_permission`, `request_handoff`, `request_ask_user_question`, `request_plan_approval` take `config` and route through them; the notification dedupe applies on the fallback path only)
- Modify: `graph/journal.py` (states `approved` and `denied`; `PROMPT_TOOLS` write no `started` row)
- Modify: `graph/nodes.py` (the journal opens before the gate pass; on the queue path the gate skips calls with a saved outcome, re-reads grants after each wait and saves an answer's grant at once; the gate awaits `arequest_permission`)
- Modify: `clarify/tools.py`, `handoff/tools.py`, `modes/tools.py` (the tools take `config: RunnableConfig` and pass it)
- Test: `tests/test_ask_in_place.py`

**Interfaces:**
- `ask(req: InterruptRequest, config: RunnableConfig) -> InterruptResponse` (sync tools) and `async aask(req, config) -> InterruptResponse`; `arequest_permission(...)` is the node's async twin of `request_permission`:
  - With `configurable[ASK_HUMAN_KEY]` (queue path): `_fire_notification(req)` once per push, push (root pushes pass `configurable["turn_id"]`), wait (`fut.result()` or `await asyncio.wrap_future(fut)`). A cancelled wait raises `CancelledError`. `ask()` raises `RuntimeError` if the calling thread is running an event loop (`asyncio.get_running_loop()` succeeds), where blocking would deadlock.
  - Without it (fallback path): `raise_interrupt(req)` (#258's path, request ids and dedupe included).
- `queue_path = ASK_HUMAN_KEY in configurable`, computed once per node run. The rules below apply only when it is true (spec 4.2 table); when false the node is byte-for-byte #261's behaviour.
- Journal additions (`graph/journal.py`):
  - `approved(key, *, args, pre_context, git_check)` and `denied(key, message)` rows, written right after the answer and before the next call is judged.
  - On a re-run, `entry(key)["state"]`: `denied` gives a `ToolMessage` with the saved message; `approved` puts the saved plan tuple in `plans` without running hooks or prompts; `started`/`done`/`failed` as in #261.
  - `PROMPT_TOOLS = frozenset({"clarify:ask_user_question", "handoff:request_handoff", "mode:exit_plan_mode"})`: no `started` row; a `done` row is still written after the tool returns.
  - The journal now opens before the gate pass (on both paths; on the fallback path only the run pass reads it).
- Grants on the queue path: after each answer, durable and session grants are re-loaded before the next call is judged, and an `allow_always` is saved at once (on the fallback path both stay as in #258).
- No round snapshot, no batching, no tags. `ToolMessage` text for a deny is unchanged.

- [ ] **Step 1: Write the failing tests** (real `build_graph`, scripted model, an `ask_human` whose consumer answers from a script, as `scratchpad/wip/wip.py` did):
  - `test_allow_then_deny_waits_in_place`: `ran == ["deploy"]`, `wipe` denied, `aget_state().interrupts` empty after every step.
  - `test_grant_written_while_prompt_open_applies_to_later_calls`: while `deploy`'s prompt is open, another agent saves a durable grant for `wipe`; `deploy` gets its own answer and `wipe` is not asked.
  - `test_ask_user_question_waits_in_place`: the tool returns the typed answer; the graph never pauses.
  - `test_handoff_waits_in_place`
  - `test_plan_approval_waits_in_place`
  - `test_no_ask_human_uses_interrupt`: `tests/test_permission_round_asks.py` and `tests/test_tool_call_journal.py` pass unchanged.
  - `test_fallback_unchanged_with_in_tool_interrupt_after_approval`: no `ask_human`; `deploy` approved, then `confirm` interrupts inside the run pass; on resume the gate asks again through replay, `confirm` gets its own answer, `deploy` runs once.
  - `test_rerun_reuses_gate_outcome_on_queue_path`: queue path; `deploy` approved, `wipe` denied, then a raw in-tool `interrupt()` re-runs the node; no prompt is pushed again, `wipe` keeps its denial, `deploy` runs once.
  - `test_approved_call_runs_with_saved_args`: a `pre_tool` hook rewrote the args before the crash; the re-run uses the saved args and does not fire the hook again.
  - `test_prompt_tool_has_no_started_row_while_waiting`
  - `test_allow_always_saved_at_once_on_queue_path`
  - `test_ask_on_event_loop_thread_raises`
  - `test_notification_fires_per_push_on_queue_path`
  - `test_stopped_turn_cancels_its_prompt`: cancelling the turn task while a prompt is open leaves no item queued and runs nothing.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permission_round_asks.py tests/test_tool_call_journal.py tests/test_clarify.py tests/test_interrupts.py tests/test_modes_gate.py`. Expected: PASS, with the two existing files unmodified.
- [ ] **Step 5: Commit** `feat(graph): prompts wait in place when the host has an approval queue`.

### Task 0.3: TUI consumer

**Files:**
- Modify: `ziro_cli/tui/app.py`: the runner's queue gets a subscriber (attached as a consumer); `_approval_modal` is replaced. `_approve` and `_approve_cross` stay as thin wrappers over `queue.push(req, depth=0, turn_id=...)`, so model-switch (`switch_model(approve=...)`) and pending-macro (`finish_pending_macro(approve=...)`) approvals go through the queue. Turn end and `/stop` no longer auto-deny: the stopped turn cancels its own items. `action_stop` with no turn future calls `self.workers.cancel_group(self, "default")` instead of `self.workers.cancel_all()` (`app.py:1381`); check that every worker it was meant to reach runs in the default group.
- Modify: `ziro_cli/tui/modals.py`: the approval, question, handoff, plan and `RESUME_TURN` modals take a `Pending` and the queue; a live "1 of N" counter; an `unsolicited: bool` flag that focuses "deny" (or "Leave it") and ignores Enter until `clock() - opened_at >= 0.5`, with `clock` injectable.
- Test: `tests/test_tui.py` (pilot), `tests/test_tui_snapshots.py`

**Interfaces:**
- The subscriber is `lambda: ui_loop.call_soon_threadsafe(self._on_queue_change)`, never `call_from_thread` (it blocks the graph thread; the freeze `app.py` documents).
- `_on_queue_change` (UI loop):
  - A modal open whose `seq` is no longer queued (cancelled): close it at once.
  - A modal open otherwise: update its counter only. Never replace it.
  - No modal, no `opening` flag, queue non-empty: set `opening = True`, start the worker with `self.run_worker(..., group="approvals", exclusive=False)` (F12). The worker is the only place a modal opens: it shows `queue.next()`, and after each answer shows the next. Its `finally` clears `opening` and calls `_on_queue_change()` once, so a cancelled worker never leaves later prompts unshown.
  - A modal is `unsolicited` unless it opened in direct reply to a key the user pressed (model switch, macro approval).
- A modal answers `queue.answer(self.pending.seq, resp)`; on `False` it closes without effect.

- [ ] **Step 1: Write the failing tests:**
  - `test_root_prompt_through_queue_modal`
  - `test_modal_counter_updates_while_open`
  - `test_new_request_waits_until_shown_one_is_answered`
  - `test_typed_answer_kept_when_request_arrives`
  - `test_push_from_graph_thread_does_not_block`
  - `test_stop_closes_modal_of_cancelled_item_without_key_press`
  - `test_two_notifications_open_one_modal`
  - `test_stop_without_turn_keeps_modal_worker_usable`: `/stop` with no turn running, then a push; the modal opens.
  - `test_cancelled_modal_worker_clears_opening_flag`
  - `test_unsolicited_modal_focuses_deny_and_ignores_early_enter`
  - `test_model_switch_approval_waits_behind_shown_request`
  - `test_macro_approval_goes_through_queue`
  - snapshot `test_approval_modal_queue`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_tui.py`; existing tests that press Enter on a modal at once pass a clock past the guard. Regenerate snapshots on Linux ("deny" is now focused). Expected: PASS.
- [ ] **Step 5: Commit** `feat(tui): one approval modal fed by the queue`.

### Task 0.4: REPL, headless, queue worker, SDK

**Files:**
- Modify: `runtime/runner.py`:
  - `TurnRunner` owns one queue (kept across `/threads` switches) and closes it in `close()`.
  - `run_turn` creates a `turn_id`; every turn config carries `ask_human`, `session_id = thread_id` and `turn_id`; its `finally` calls `queue.cancel_turn(turn_id)`; `TurnResult.interrupts` and `interrupted` are built from `queue.turn_log(turn_id)` on the queue path (from `__interrupt__` on the fallback path, as today).
  - `run_turn(renderer=...)`: when `queue.consumers == 0`, attach `consume(queue, renderer)` for this turn and detach in the `finally`.
  - `open_session(render)` attaches `consume` for headless and SDK hosts for the life of the runner.
  - `print_once` (in this file) calls `open_session`.
  - The resume loop (`MAX_INTERRUPT_ROUNDS`) stays for the fallback.
- Modify: `agent.py` (an `Agent` owns a queue; `on_interrupt` becomes its renderer; sync handlers run via `asyncio.to_thread`; `close()` closes the queue)
- Modify: `ziro_cli/repl_input.py`: `ask()` serves one request at a time (a second `ask()` waits on a condition); `cancel_request()`; a `/stop` line read for a request is reported as a stop.
- Modify: `ziro_cli/commands/session.py` (`ChatSession` owns a queue, sets `ask_human`, `session_id` and `turn_id`, starts the consumer with the session, closes the queue on exit)
- Modify: `ziro_cli/main.py` (macro approvals through the queue)
- Modify: `ziro_cli/commands/builtins.py` (the model-switch approval goes through the queue as a root item; command prompts such as `/plugins config`, which reads a secret, stay on `ReplInput.ask` directly)
- Modify: `graph/interrupts.py` (`render_interactive` and `_render_ask_user_question` take `read_line: Callable[[str], str] = input`; an answer that matches no option asks again and prints the line back as "not sent to chat")
- Modify: `queue/worker.py` (each job owns a queue answered by today's headless rules, `__queue__` handoff included; the job's `interrupts` come from the turn log)
- Test: `tests/test_queue_hosts.py`

**Interfaces:**
- The REPL consumer is `consume(queue, render)` for the whole session, `render = lambda req: render_interactive(req, read_line=session.repl_input.ask)` via `asyncio.to_thread`. It is not the prompt loop (the REPL awaits whole turns). Command prompts calling `ReplInput.ask` directly wait their turn in its FIFO, so the consumer never asks while one is open.
- `ReplInput.cancel_request()` is wired through the queue's subscriber, so a cancelled item's pending `ask()` is dropped and the next line goes to chat.
- A `/stop` line read for a request cancels the turn and does not answer it; between turns it cancels nothing and the request stays.

- [ ] **Step 1: Write the failing tests:**
  - `test_repl_prompt_shown_mid_turn_without_enter`
  - `test_repl_cancelled_request_does_not_swallow_next_line`
  - `test_repl_stop_line_during_request_stops_turn`
  - `test_second_ask_waits_for_first`
  - `test_prompt_never_receives_plugin_secret`: `/plugins config` is reading a secret when a prompt arrives; the secret goes to the plugin prompt only.
  - `test_only_repl_input_thread_reads_terminal`
  - `test_repl_macro_and_model_switch_approvals_use_queue`
  - `test_unmatched_answer_reasks_and_prints_line_back`
  - `test_headless_answers_with_default`
  - `test_worker_handoff_queue_default_unchanged`
  - `test_worker_job_interrupts_listed_on_queue_path`
  - `test_turn_result_interrupts_listed_on_queue_path`
  - `test_run_turn_renderer_is_attached_when_no_consumer`
  - `test_background_request_between_turns_without_consumer_gets_default_and_note`
  - `test_sdk_sync_handler_runs_off_loop`
  - `test_agent_close_with_prompt_open_returns`
  - `test_repl_exit_with_prompt_open_returns`
  - `test_root_config_has_session_id_ask_human_and_turn_id`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_runner.py tests/test_create_agent.py tests/test_cli*.py tests/test_repl*.py tests/test_queue*.py tests/evals/` collection only (`--collect-only`, the evals call `run_turn(renderer=...)`). Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): every host answers prompts through the queue`.

### Task 0.5: `sync` durability, the turn-open marker, asking to continue

**Files:**
- Modify: `state/threads_index.py` (`TurnMarker(turn_id, pid, create_time)`; `open_turn(thread_id, marker)`, `close_turn(thread_id, turn_id)`, `turn_marker(thread_id) -> TurnMarker | None`; creates the entry for a new thread)
- Create: `packages/ziro-core/src/ziro/runtime/procinfo.py` (`owner_is_dead(pid, create_time) -> bool`: psutil `NoSuchProcess` or a different `create_time`; any other error alive; never `os.kill`)
- Modify: `runtime/runner.py` (`_invoke` passes `durability="sync"`; `run_turn` opens the marker before invoking and closes it in the `finally` that also cancels the turn's items, so finish, stop, error and the step-limit path all clear it; `resume_pending()`; `release()` on `/threads` switch and `close()`)
- Modify: `graph/interrupts.py` (`InterruptKind.RESUME_TURN`, root-only, options `continue` and `leave`, headless default `leave`)
- Modify: `agent.py` (`Agent.resume_cut_off() -> TurnResult | None`)
- Modify: `queue/worker.py` (on start, a job with `requeue_running_on_start` whose thread has a cut-off marker continues with `ainvoke(None)` instead of re-sending its message)
- Modify: `ziro_cli/commands/session.py` and `ziro_cli/main.py` (REPL: `durability="sync"`, the marker, `resume_pending` on start)
- Modify: `ziro_cli/tui/app.py` (call `resume_pending()` on launch, resume and `/threads` switch, before accepting input)
- Modify: `subagents/orchestrator.py` (children `durability="sync"`; delete the child thread on `CancelledError`)
- Modify: `AGENTS.md` (children no longer run `durability="exit"`)
- Test: `tests/test_resume_pending.py`

**Interfaces:**
- `TurnRunner.resume_pending() -> TurnResult | None`:
  1. `m = turn_marker(thread_id)`; return `None` if `m` is None, or if `not owner_is_dead(m.pid, m.create_time)` (a live process has the thread mid-turn).
  2. Count the round's finished calls from the journal for the message.
  3. Push a `RESUME_TURN` item ("The last turn was cut off when ziro stopped. Continue it?", N of M calls had finished) and wait.
  4. `continue`: take over the marker for a new `turn_id` and run the turn from `ainvoke(None, cfg)` through the normal `run_turn` machinery (journal, queue, resume loop for a fallback interrupt). `leave`: `close_turn` and return `None`.
- Headless (`print_once`): the `RESUME_TURN` default is `leave`, so it prints "The last turn on this thread was cut off and was not continued" and runs the new prompt.
- The orphan repair and the next turn after `leave` behave as after a `/stop` today (asserted by a test, not assumed).

- [ ] **Step 1: Write the failing tests** (subprocess + `os._exit`, as `scratchpad/wip/wip.py`):
  - `test_crash_with_prompt_open_reasks`: relaunch, answer `continue`; the same prompt is asked again, nothing ran, answering completes the turn.
  - `test_crash_after_first_answer_asks_only_the_second`
  - `test_crash_while_tool_runs_does_not_rerun_or_reask`: relaunch, `continue`; the finished call is not re-run and its prompt is not shown, the cut-off one is reported as interrupted.
  - `test_crash_with_question_open_asks_again`
  - `test_crash_mid_turn_keeps_user_message`
  - `test_leave_clears_marker_and_next_message_runs`
  - `test_stopped_turn_never_offered`, `test_errored_turn_never_offered`, `test_step_limited_turn_never_offered` (an agent with an output guard, so `next` stays pending)
  - `test_live_owner_not_offered`
  - `test_headless_never_continues`
  - `test_sdk_resume_cut_off_is_explicit`
  - `test_worker_continues_instead_of_resending`
  - `test_marker_released_on_thread_switch_and_close`
  - `test_cancelled_child_leaves_no_thread`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_runner.py tests/test_checkpoint_retention.py tests/test_background_subagents.py tests/test_queue*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): sync saves; a cut-off turn continues only when the user says so`. Open the PR `feat(subagents): F45 phase 0`.

---

# Phase 1: children on the queue, session grants (PR `feat/f45-p1-child-prompts`)

### Task 1.1: Children push their permission prompts

**Files:**
- Modify: `subagents/orchestrator.py`: `run_subagent` and `start_background_subagent` put `labelled(ask_human, ...)` and `session_id` in `child_config`; the fallback loop for a raw `interrupt()`; no failover once the child has run a tool or waited; the `SubagentStop` continuation runs with the same config.
- Modify: `subagents/models.py` (`SpawnPolicy.max_child_requests: int = 50`)
- Modify: `subagents/tool.py` (the foreground timeout excludes waiting time; `/stop` and `kill_subagent` call `queue.cancel_runs` with exactly the runs they kill)
- Test: `tests/test_subagent_asks.py`

**Interfaces:**
- `label_request(req, agent_id, run_id, depth) -> InterruptRequest`: `reason=f"[{agent_id}, depth {depth}] {req.reason}"`; `payload["child"] = {"agent_id", "run_id", "depth"}`, kept if already set (a grandchild).
- `class LabelledAskHuman(AskHuman)`: `push(req)` labels, counts (past `max_child_requests` it returns a done future with `deny`, `source="policy"`), marks the wait on the run's `WaitClock`, and records every non-human answer for the note.
- `class WaitClock`: `waited`, `open_waits`, `parent`, `changed: asyncio.Event`; `open()`/`close()` act on this clock and every ancestor; `running(now)` is time with no wait open. One per run, created with the parent run's clock, stored on the `BackgroundSubagent` handle. Opened and closed from any thread through `loop.call_soon_threadsafe`.
- The foreground wait in `tool.py` wraps both waits in tasks (Python 3.11 rejects bare coroutines in `asyncio.wait`): `done_t = asyncio.ensure_future(bg.wait())` once, and a fresh `changed_t = asyncio.ensure_future(clock.changed.wait())` per iteration (after `clock.changed.clear()`), then `asyncio.wait({done_t, changed_t}, timeout=..., return_when=FIRST_COMPLETED)`. While a wait is open, no timeout; otherwise `timeout_s - running(now)`. It never re-arms with a zero or negative timeout, and it cancels the losing `changed_t` each iteration and both tasks on exit.
- A child's items carry no `turn_id`; they end by answer, by `cancel_runs` for the exact killed runs, or by `queue.close()` (spec 4.1).
- Fallback: while the child's result has `__interrupt__`, push each request through the labelled push and resume with `Command(resume={intr.id: resume_value(req, resp)})`. A child without a checkpointer answers deny and records the note.
- Note suffix when any answer was not human: `"\n[An approval request from this subagent was answered automatically with '<action>'; no one was asked.]"`, once per distinct action.

- [ ] **Step 1: Write the failing tests** (real `run_subagent`, scripted child with `ask=["custom:*"]`):
  - `test_child_ask_reaches_queue_labelled`: reason starts `[tester, depth 1]`; after `allow` the tool ran once; status `completed` (fails today: partial text, tool never ran).
  - `test_deny_keeps_child_running`
  - `test_background_child_asks_through_queue`
  - `test_dispatched_children_ask_one_at_a_time`
  - `test_grandchild_request_keeps_label`
  - `test_raw_interrupt_in_child_tool_is_routed`
  - `test_child_without_checkpointer_raw_interrupt_denied_with_note`
  - `test_waiting_does_not_count_toward_timeout`: `timeout_s=0.5`, answer after 1 s, the child completes.
  - `test_grandchild_wait_pauses_parent_spawn_clock`
  - `test_timeout_loop_does_not_spin_after_deadline`
  - `test_no_failover_after_wait`
  - `test_dash_p_child_answer_carries_note`
  - `test_request_limit_denies_after_max`
  - `test_stop_cancels_items_and_leaves_no_child_thread`
  - `test_repl_child_request_shown_mid_turn_without_enter`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_background_subagents.py tests/test_background_routing.py tests/test_child_graph_bound_tools.py tests/test_spawn_ceiling.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(subagents): a child's approval request is asked instead of lost`.

### Task 1.2: Session grants and deny before grants

**Files:**
- Modify: `permissions/store.py`
- Modify: `permissions/policy.py`: the deny-rule check moves before the grant checks; `evaluate` gains `session_grants: frozenset[str] = frozenset()`, checked after deny and before ask
- Modify: `permissions/mode.py` (`apply_mode`/`_apply_mode` pass it; the LSP read rule reads it), `permissions/gate.py`
- Modify: `graph/nodes.py` (`_f06_verdict` and the git-commit grant check take it; the gate loads it once per round; the round's end saves new ones)
- Modify: `subagents/ceiling.py` (`ceiling_withheld(..., session_grants=)`, its own argument) and its caller
- Modify: `permissions/hook.py`, `memory/checkpointer.py` (`delete_thread` clears), `permissions/models.py` and `graph/interrupts.py` (option `allow_session`), `ziro_cli/tui/modals.py` (label and help text), `render_interactive`
- `graph/graph.py` `mcp_hook_access` is unchanged.
- Test: `tests/test_session_grants.py`

**Interfaces:**
- In `ziro.permissions.store`: `session_of(configurable) -> str` (`session_id`, else `thread_id`); `load_session_grants(store, session_id) -> set[str]` (`set()` on failure); `save_session_grant(store, session_id, grant_key, granted_by)`; `clear_session_grants(store, session_id)`.
- Write rule: `resp.action == "allow_session"` and `resp.source == "human"`, never destructive git. `resolve_parent_rights` is unchanged.
- SDK docs (`agent.py` `on_interrupt` docstring and the SDK guide): a handler answering without a person returns `source="policy"`.
- Modal help text: "Allow every call of this tool for this session, all agents. Lasts until this thread is deleted."

- [ ] **Step 1: Write the failing tests:**
  - `test_child_allow_session_lifts_root_and_sibling_ask`
  - `test_plain_allow_from_child_does_not_reach_root`
  - `test_headless_default_never_writes_session_grant`
  - `test_deny_rule_beats_session_grant`
  - `test_deny_rule_beats_durable_and_thread_grants`
  - `test_ceiling_deny_beats_session_grant`
  - `test_ceiling_reads_session_grant`
  - `test_session_grant_not_in_parent_rights`
  - `test_child_allow_always_stays_with_child`
  - `test_session_grants_cleared_with_root_thread`
  - `test_destructive_git_never_session_granted`
  - `test_lsp_sees_session_grants`
  - `test_mcp_hook_access_ignores_session_grants`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permissions.py tests/test_permission_round_asks.py tests/test_git_guard.py tests/test_tui.py tests/test_modes_gate.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): "allow for this session, all agents"; deny rules before grants`. Open the PR `feat(subagents): F45 phase 1`.

---

# Phase 2: spawn records, leases, recovery (PR `feat/f45-p2-recovery`)

Phases 0 and 1 already survive a crash without a wrong answer or a repeated call. Phase 2 recovers children that were running or waiting when the process died.

### Task 2.1: Spawn record store

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/records.py` (`SpawnRecordStore` protocol, `SqliteSpawnRecords`, `PostgresSpawnRecords` with a migration)
- Modify: `memory/checkpointer.py` (open the store beside the saver; `RetainingPostgresSaver` that deletes `::sub::` threads; `delete_thread` deletes records, then checkpoints)
- Test: `tests/test_spawn_records.py`

**Interfaces:**
- Table `spawn_record` as in spec 6.1. SQLite: own `aiosqlite` connection to `checkpoints.db`, WAL, `busy_timeout`.
- `LIVE_KEYS = frozenset({"lsp_manager", "skill_library", "event_channel", "ask_human"})`; `configurable` stores every other key.
- `put(record)`, `get(run_id)`, `find_by_call(parent_thread, parent_ai_message_id, parent_position, task_index)`, `set_result(run_id, owner, status, result) -> bool` (fenced), `running_for_root(root_thread, data_dir, user_id)`, `delete_root(root_thread)`.

- [ ] **Step 1: Write the failing tests:** `test_record_round_trip`, `test_stored_config_keys_match_child_config_minus_live`, `test_find_by_call`, `test_delete_root_removes_records_before_checkpoints`, `test_postgres_retaining_saver_deletes_sub_threads` (skipped without a database URL).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): spawn records`.

### Task 2.2: Leases

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/leases.py`
- Modify: `subagents/records.py` (fenced writes), `runtime/runner.py` (the root-thread lease replaces the turn-open marker's owner check in `resume_pending`; the marker itself stays, since it tells a crash from a stop)
- Test: `tests/test_leases.py`

**Interfaces:**
- `OwnerId(host, pid, create_time, nonce)`; `owner_is_dead(owner) -> bool` (same host and psutil `NoSuchProcess` or a different `create_time`; any other error alive; never `os.kill`).
- `LeaseKeeper`: a dedicated thread with its own connection renews `lease_until = now + 30 s` every 10 s on every held record; a renewal counts only when its `UPDATE` changed exactly one row; Postgres uses the server's `now()`; logs to the file logger only. `owns(run_id) -> bool`: last successful renewal less than 25 s ago on `time.clock_gettime(CLOCK_BOOTTIME)` (Linux) or `time.monotonic()`, timestamp taken before the `UPDATE`.
- `try_take(run_id) -> bool`: `UPDATE ... WHERE lease_until < now` or the owner is dead.

- [ ] **Step 1: Write the failing tests:** `test_lease_kept_while_blocking_prompt_open`, `test_renewal_changing_zero_rows_does_not_count`, `test_taken_lease_rejects_writes`, `test_owner_is_dead_never_signals` (patch `os.kill` to fail the test), `test_access_denied_counts_as_alive`, `test_same_host_dead_owner_taken_without_waiting`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): fenced ownership leases`.

### Task 2.3: Spawn calls reattach

**Files:**
- Modify: `graph/journal.py` (a `started` entry for a spawn tool re-runs instead of reporting interrupted: `REATTACH_TOOLS = frozenset({"subagent:spawn_subagent", "subagent:dispatch_subagents"})`)
- Modify: `subagents/orchestrator.py` (a run registry `run_id -> Future[SubagentRunResult]`; `run_subagent` writes the record before starting the child and attaches when `find_by_call` returns one), `subagents/tool.py`
- Test: `tests/test_spawn_reattach.py`

- [ ] **Step 1: Write the failing tests:** `test_cut_off_spawn_reattaches_without_second_child`, `test_done_record_returns_result`, `test_dispatch_reattaches_each_task`, `test_registry_attach_when_recovery_drives`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_tool_call_journal.py tests/test_background_subagents.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): a cut-off spawn call reattaches to its child`.

### Task 2.4: Recovery on thread open, cleanup and stop

**Files:**
- Modify: `subagents/orchestrator.py` (`recover(root_thread)`: records with an expired lease, deepest first, rebuilt from the record, ceiling re-evaluated, trust re-applied, driven with `ainvoke(None, child_config)` under `sync`, `recursion_limit = child_recursion_count_default - (step - continuation_step)`; `abandon(root_thread)`: the turn's `running` records become `error` and their background children are cancelled; `run_subagent` sets `continuation_step` at the start of each `SubagentStop` continuation)
- Modify: `runtime/runner.py` (`resume_pending` runs `recover` only after the user answers `continue`, before resuming the root's step; on `leave` it runs `abandon`)
- Modify: `memory/checkpointer.py` and `subagents/orchestrator.py` (`_drop_child_thread`, `adelete_thread(parent)` and the old-DB sweep skip a `running` child unless its root is being deleted)
- Test: `tests/test_recovery.py`

- [ ] **Step 1: Write the failing tests** (subprocess kill and relaunch):
  - `test_restart_with_child_prompt_open`: relaunch, answer `continue`; the child's prompt is asked again, the child finishes, the parent's spawn call returns its result once.
  - `test_restart_leave_abandons_children`: answer `leave`; the turn's records become `error`, no child is driven, the next message runs.
  - `test_restart_while_child_runs_mid_step`
  - `test_second_process_never_drives_first_process_children`
  - `test_recovered_plugin_agent_stays_toolless_headless`
  - `test_record_with_missing_profile_errors`
  - `test_paused_child_not_swept`
  - `test_recursion_budget_counts_steps_since_continuation`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): recover running children when their thread opens`. Open the PR `feat(subagents): F45 phase 2`.

---

# Phase 3: typing badge and SDK polling (PR `feat/f45-p3-badge-polling`)

### Task 3.1: TUI typing badge

- When the queue becomes non-empty while the input has focus and is non-empty, show a footer badge "N requests (ctrl+r)" instead of opening the modal; `ctrl+r` opens it. With empty input, the modal opens at once.
- Tests (pilot): `test_badge_while_typing`, `test_ctrl_r_opens_modal`; Linux snapshot `test_request_badge`.

### Task 3.2: SDK polling

- `Agent.requests() -> list[PendingRequest]` lists the queue's items. `PendingRequest` is a frozen view: `seq`, `req`, `depth`, `lineage`.
- `Agent.answer(seq: int, resp: InterruptResponse) -> bool`; `on_interrupt` keeps receiving every request, labelled.
- Tests: `test_sdk_requests_include_root_prompt`, `test_sdk_poll_and_answer`.
- Commit each task separately. Open the PR `feat(subagents): F45 phase 3`, then run the live check from spec 13 on one provider.

---

# Phase 4: child files and session hooks in children (PR `feat/f45-p4-child-files`)

### Task 4.1: Frontmatter fields

**Files:** `skills/frontmatter.py` (`AgentFrontmatter`, `parse_agent_frontmatter`), `core/agent_profiles.py` (`subagent_profile` exposes `permission_mode: str | None`, `child_hooks: HooksConfig | None`).

- `permissionMode` accepts `default`, `manual`, `plan`, `dontAsk`, `acceptEdits`, `auto` and `bypassPermissions`. Anything else is ignored with a diagnostic.
- `hooks:` is parsed by the existing `_hooks` parser and converted via `hooks/cc.py`.
- Plugin agents ignore both fields, as today's D40 says.
- Tests: `test_permission_mode_parsed`, `test_unknown_permission_mode_ignored`, `test_hooks_block_parsed`, `test_plugin_agent_ignores_both`.

### Task 4.2: Mode inheritance

**Files:** `permissions/mode.py` (`resolve_spec`), `modes/models.py` (new preset `accept_edits`), `subagents/orchestrator.py` (pass `parent_mode` and `child_mode` in `child_config`).

- Map Claude Code values to ziro presets:

| Claude Code value | Ziro preset |
|---|---|
| `default`, `manual` | `passthrough` |
| `plan` | `readonly` for the whole run (a child has no `exit_plan_mode`, #260) |
| `dontAsk` | a flag that turns `ask` into deny |
| `acceptEdits` | `accept_edits`: `fs_write:*` allowed inside the workspace |
| `auto` | `auto` |
| `bypassPermissions` | ignored |

- The parent's `readonly` pins the child. The parent's `auto` gives the child `auto`. Otherwise the child's value applies, else the parent's.
- An untrusted project's value applies only toward stricter.
- Tests: `test_mode_table`, `test_child_plan_mode_stays_readonly`, `test_parent_plan_pins_child`, `test_bypass_ignored`, `test_untrusted_only_stricter`, `test_ceiling_still_limits_accept_edits_child`.

### Task 4.3: Child hook runner

**Files:** `graph/graph.py` (`build_hook_runner`), `hooks/runner.py`, `subagents/orchestrator.py` (`get_child_graph` cache key; `SubagentStop` from file `Stop` hooks).

- `build_hook_runner(profile, *, headless, top_level, child_hooks: HooksConfig | None = None, plugin_gate=None)`. For a child: native `hooks.yaml`; plugin hooks folded with the root's plugin gate and `plugins_headless`; the root profile's `code_hooks`; `child_hooks`.
- Plugin and code hooks in a child fire only for `CHILD_HOOK_EVENTS = frozenset({pre_tool, permission_request, permission_denied, post_tool, post_tool_batch, task_created, task_completed})`. Native hooks keep today's events.
- Hook input carries `agent_id`, `agent_type` and `session_id = session_of(configurable)`.
- Plugin skill hooks (`register_skill_hooks`) stay root-only.
- The cache key adds a digest of `child_hooks`, a digest of the root's plugin gate and `plugin_active_ids`, `plugins_headless`, and `id(root_profile.code_hooks)`.
- The file's `Stop` hooks become `SubagentStop`, fired in `run_subagent` beside today's call and scoped to that child.
- An untrusted project child runs without its `hooks:`, logging one line.
- Tests: `test_plugin_pre_tool_sees_child_call_with_agent_id`, `test_plugin_deny_refuses_child_call`, `test_code_hook_sees_child_call`, `test_gate_denied_plugin_hooks_absent_in_child`, `test_headless_child_keeps_plugin_shell_hooks_inert`, `test_pre_turn_and_session_start_not_fired_for_child`, `test_concurrent_runs_with_different_hook_files_do_not_cross`, `test_file_stop_hook_fires_once_per_run`, `test_untrusted_project_skips_file_hooks`, `test_headless_and_tui_runs_do_not_share_child_runner`, `test_two_sdk_agents_do_not_share_code_hooks`, `test_child_hook_input_session_id_is_root_session`.
- Commit each task. Open the PR `feat(subagents): F45 phase 4`.

---

# Phase 5: compiled children, SDK only (PR `feat/f45-p5-compiled`)

### Task 5.1: `AgentSpec.compiled`

**Files:** `spec.py`, `sources/subagents.py` (`SubagentLibrary._spec_profile` keeps the graph), `subagents/orchestrator.py` (use the supplied graph instead of `get_child_graph`).

- `AgentSpec.compiled: CompiledStateGraph | None = None`.
- Spawn still applies depth, caps, allowlist and ceiling. The ceiling-filtered registry view goes into `configurable["registry"]` (added to `LIVE_KEYS`), and the docstring says the graph must use it.
- A HITL-gated parent refuses to spawn a compiled child whose `AgentSpec.tools` declares shell or write tools the ceiling would withhold.
- It receives the labelled `ask_human`; a raw `interrupt()` takes the Task 1.1 fallback.
- Tests: `test_compiled_child_result_folds_back`, `test_compiled_child_gets_filtered_registry`, `test_hitl_parent_refuses_shell_compiled_child`, `test_compiled_child_raw_interrupt_reaches_queue`.
- Commit, then open the PR `feat(sdk): F45 phase 5 compiled children`.
