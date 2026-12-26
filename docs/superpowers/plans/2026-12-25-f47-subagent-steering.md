# F47 Subagent Steering (stage 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The user (`/steer @sub_2 ...`) and the parent agent (`steer_subagent`) can give a running child a new instruction, which it reads before its next model call.

**Architecture:** Each local child gets a `SteerInbox`. `run_subagent` hands a per-attempt handle to the child's config as `steer_source`, the seam `agent_node` already reads since F58. Delivery is confirmed from the child's `steers_delivered` channel. A steer waiting at the final answer sends the child back to work, bounded; anything never delivered is reported.

**Tech Stack:** Python 3.12, LangGraph, Textual (TUI), pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-11-15-subagent-steering-design.md` (stage 1, sections 4 and 5). Stage 2 is not in this plan.

## Global Constraints

- Never write stdout or stderr from the graph background thread; use `loguru`'s file logger.
- No em-dashes in user-facing text (tool descriptions, notes, notices, docs).
- `uv run mypy .` stays clean; no declared `Any` where a concrete type exists.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Core (`packages/ziro-core`) never imports `ziro_cli`.
- A steer is text only. It never changes the child's rights, permission policy or timeout. One exception on steps: each of the at most two steer continuations is a new `ainvoke` and so gets a fresh `recursion_limit`. The Stop-hook limit (`MAX_SUBAGENT_STOP_CONTINUATIONS`) is counted once for the whole run, not once per steer.
- A user steer's message stays byte-identical to F58's.
- UI snapshots regenerate on Linux only.
- Suite: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`.
- Before any push, map `git config user.email` to the right gh account (AGENTS.md).
- Branch `feat/f47-subagent-steering` off master; one PR.

## Review Focus

1. **The child is refused because its record cannot be written.** `steer_source` is a live object; outside `LIVE_KEYS` it makes `_dumps` raise and the child never starts. Task 2 `test_child_with_inbox_is_recorded_and_runs`.
2. **A steer accepted and then lost** in the gap between the last model call and the end of the run. Task 1 `test_put_racing_close_if_empty_is_never_lost`, Task 3 `test_steer_before_final_answer_continues_child`.
3. **A steer lost or doubled on failover.** Task 2 `test_failover_redelivers_steer_to_next_attempt`.
4. **An endless child** kept alive by steers. Task 3 `test_continuations_stop_at_the_cap_and_report_leftover`.
5. **A killed child that comes back after a restart**, because its record was never settled. Task 3 `test_kill_during_steer_continuation_settles_the_record`.
6. **A sender told "accepted" for a run nobody can reach** (a reattached spawn call, a compiled child). Task 3 `test_reattached_run_refuses_steers`, Task 4 `test_steer_outcomes`.

## Deviations from the spec

None.

---

### Task 1: `SteerInbox` and the parent note

**Files:**
- Create: `packages/ziro-core/src/ziro/queue/steer.py`
- Modify: `packages/ziro-core/src/ziro/graph/steer.py`, `packages/ziro-core/src/ziro/graph/state.py` (tag constant next to `STEER`)
- Test: `tests/test_steer_inbox.py`, `tests/test_steer_tag.py`

**Interfaces:**
- Consumes: `Steer`, `SteerSource`, `STEER_NOTES`, `steer_message` (`graph/steer.py`).
- Produces:
  - `graph/steer.py`: `SteerFrom = Literal["user", "parent", "peer"]` (used by `Steer.source`); `STEER_NOTES["parent"]`.
  - `graph/state.py`: `STEER_SOURCE = "ziro_steer_source"`; `steer_source_of(m: object) -> SteerFrom | None` (`"user"` for a steer without the key, `None` for a message that is no steer).
  - `queue/steer.py`:
    ```python
    class AttemptSteers:                       # implements SteerSource
        def take(self) -> list[Steer]: ...
        def drop(self, steer_id: int) -> None: ...

    class SteerInbox:
        def put(self, text: str, source: SteerFrom, *, token: str | None = None,
                on_lost: Callable[[str], None] | None = None) -> Steer | None: ...
        def begin_attempt(self) -> AttemptSteers: ...
        def settle(self, handle: AttemptSteers, delivered: set[str]) -> None: ...
        def requeue_delivered(self) -> None: ...
        def close_if_empty(self) -> bool: ...
        def close(self) -> list[Steer]: ...
    ```

Rules the tests pin: one `threading.Lock`; ids count from 1; `token` defaults to `uuid4().hex`; `take` returns waiting steers oldest first; `settle` closes the handle first; `close` returns waiting, in-flight and dropped steers in id order and calls each one's `on_lost(text)` outside the lock, exceptions logged and swallowed; the inbox keeps that list, so a later `close` returns the same list and calls nothing. `close_if_empty` only refuses new puts: it fixes no list, so a steer that a later `settle` finds undelivered is still in `close()`'s list. `close_if_empty` returns `False` and changes nothing while a steer waits; an already closed inbox returns `True`.

The parent note, exact text: `[The agent that started you sent this while you were working. Take it into account and continue the current task. Do not start over.]`

- [ ] **Step 1: Write the failing tests**
  - `test_put_take_settle_removes_delivered`: put two, take both, settle with the first token; a new handle's `take()` returns only the second.
  - `test_closed_handle_takes_nothing`
  - `test_dropped_steer_is_not_retaken_but_is_reported_by_close`
  - `test_requeue_delivered_puts_them_in_front`: deliver A, put B, requeue; next take is `[A, B]`.
  - `test_put_after_close_returns_none`; `test_close_twice_returns_same_list_and_calls_on_lost_once`; `test_settle_after_close_if_empty_still_reports_undelivered`
  - `test_on_lost_called_only_for_undelivered`; `test_on_lost_error_is_swallowed`
  - `test_put_racing_close_if_empty_is_never_lost`: 500 rounds of `put` in one thread against `close_if_empty` in another; in every round exactly one holds: `put` returned a steer and `close_if_empty` was `False` or that steer is in `close()`'s list, or `put` returned `None`.
  - in `test_steer_tag.py`: `test_parent_steer_has_its_note_and_source`; `test_user_steer_message_unchanged` (`additional_kwargs == {STEER: token}`); `test_strip_steer_note_strips_parent_note`.
- [ ] **Step 2:** `uv run pytest tests/test_steer_inbox.py tests/test_steer_tag.py -q`. Expected: FAIL (`ModuleNotFoundError: ziro.queue.steer`).
- [ ] **Step 3:** Implement. `steer_message` adds `STEER_SOURCE: s.source` only when the source is not `"user"`. Update the two comments in `graph/steer.py` and `graph/nodes.py` that say F47 adds the parent note.
- [ ] **Step 4:** Same command. Expected: PASS. Then `uv run mypy .`.
- [ ] **Step 5:** Commit `feat(subagents): steer inbox and the parent steer note (F47)`.

---

### Task 2: Wire the inbox into a child's run

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/approvals.py:52` (`LIVE_KEYS`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`, `start_background_subagent`, `BackgroundSubagent.__init__`)
- Test: `tests/test_subagent_steer.py` (new), `tests/test_approval_queue.py:317` (the pinned key set)

**Interfaces:**
- Consumes: `SteerInbox`, `AttemptSteers` (Task 1).
- Produces:
  - `run_subagent(..., steers: SteerInbox | None = None)`
  - `BackgroundSubagent(..., steers: SteerInbox | None = None)` with attribute `steers`
  - `async def _delivered_tokens(graph, child_config: RunnableConfig) -> set[str]`: reads `steers_delivered` through `graph.aget_state`; an unreadable state gives `set()`, never an exception
  - `_steerable(agent_id: str, spawn_ctx: SpawnContext) -> bool`: `False` for a missing `spawn_ctx`, for no checkpointer, for a profile that cannot be loaded, and when the profile has `compiled`. It never raises: an unknown child id must still reach the polite refusal inside `run_subagent`. A harness child (F56) must be `False` too: whichever of F47 and F56 lands second adds that condition, with `test_harness_child_has_no_inbox`

Notes for the builder:
- The settle belongs in `run_subagent`'s inner `finish()`, before `_drop_child_thread`, and must run on every path that ends an attempt. The `LeaseLost` handler (`:1276`) returns `_lost(...)` without `finish()`, so settle there too. On the failover path it is followed by `requeue_delivered()` before `continue`.
- `start_background_subagent` calls `run_subagent` in two places inside `_body`; both pass `steers`. Pass the keyword only when an inbox exists, as `_route_kw` does, so tests that monkeypatch `run_subagent` with the old signature keep working.
- Without a checkpointer (`saver is None`) `_delivered_tokens` cannot read state. Then the steers stay undelivered in the books and are reported, though the child may have read them. Give such a child no inbox (`steers=None`).

- [ ] **Step 1: Write the failing tests** (fake chat model and `InMemorySaver`, using the child-graph fakes of `tests/test_background_subagents.py`; the record tests use `SqliteSpawnRecords` as `tests/test_spawn_records.py` does)
  - `test_steer_during_tool_round_is_in_next_request`: a tool of the child calls `bg.steers.put("only the parser", "parent")`; the fake model's second request holds a human message with the parent note and the text.
  - `test_child_with_inbox_is_recorded_and_runs`: with a record store the run completes, and the stored `configurable` has no `steer_source`.
  - `test_failover_redelivers_steer_to_next_attempt`: attempt 1 commits a model reply that took the steer, then raises with no tool run; attempt 2's first request holds the steer once.
  - `test_grandchild_config_has_no_steer_source`: with `max_depth=2`, the grandchild's captured `configurable` lacks the parent's handle object.
  - `test_child_without_checkpointer_has_no_inbox`; `test_compiled_child_has_no_inbox`; `test_unknown_child_is_still_denied_not_raised` (alone, and second in a dispatch batch)
  - `test_steer_while_child_waits_for_approval_is_delivered_after`: the steer is in the request that follows the answered approval.
  - `test_steer_leaves_rights_and_limits_unchanged`: the captured `recursion_limit`, bound tool names and `child_mode` keys are equal with and without a steer.
- [ ] **Step 2:** `uv run pytest tests/test_subagent_steer.py tests/test_approval_queue.py -q`. Expected: FAIL (`unexpected keyword argument 'steers'`).
- [ ] **Step 3:** Implement the wiring and add `"steer_source"` to `LIVE_KEYS`; update the pinned set in `tests/test_approval_queue.py`.
- [ ] **Step 4:** Same command plus `tests/test_background_subagents.py tests/test_subagent_failover.py tests/test_spawn_records.py tests/test_compiled_child.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(subagents): a running child reads steers from its inbox (F47)`.

---

### Task 3: The final answer, the end of a run, and recovery

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`_stop_continuations` callers, `BackgroundSubagent._finish`, `_run_recovered`, `_reattach`, `recover`), `packages/ziro-core/src/ziro/subagents/models.py` (`SubagentRunResult`), `packages/ziro-core/src/ziro/subagents/tool.py` (`_render`)
- Test: `tests/test_subagent_steer.py`, `tests/test_spawn_reattach.py`, `tests/test_recovery.py`

**Interfaces:**
- Produces:
  - `MAX_STEER_CONTINUATIONS = 2`
  - `async def _finish_with_steers(messages: list, *, steers: SteerInbox | None, handle: AttemptSteers | None, graph, child_config: RunnableConfig, durability: Literal["sync"] | None, durable: _Durable | None, stop: Callable[[list], Awaitable[list]]) -> tuple[list, int]`: the one loop both `run_subagent` and `_run_recovered` call; `stop` is `_stop_continuations` with its arguments bound
  - `SubagentRunResult.undelivered_steers: list[str] = []`
  - `_run_recovered(..., steers: SteerInbox | None = None)`

The loop: while a steer waits and fewer than `MAX_STEER_CONTINUATIONS` were used, `durable.step(...)` then `graph.ainvoke` with one plain `HumanMessage` tagged `STOP_CONTINUE_TAG` (do not call `_stop_continue_message`: it wraps text as data from a hook); then `stop(messages)`; then `close_if_empty()`: `True` ends it, `False` repeats until the cap, after which `steers.settle(handle, await _delivered_tokens(graph, child_config))` and then `steers.close()` end it. Never close before settling: a delivered steer would be reported as lost. The settle in `finish()` then finds nothing left to do, and `_finish` reads the kept list. "A steer waits" needs a read that takes nothing: use `SteerInbox.waiting() -> bool`, added here. A continuation that raises keeps the answer the child already gave (as in `_stop_continuations`), then settles and closes; `GraphBubbleUp` and `LeaseLost` are re-raised.

The summary: `_completed_result` joins all assistant text since the last turn boundary, and a continuation is no boundary, so the parent would get the old answer and the new one. `_finish_with_steers` therefore also returns the index of the last steer continuation that produced a reply, and `_completed_result` builds the summary from the messages after it. If the continuation failed, the earlier answer stands. Stop-hook continuations keep today's behaviour.

Recovery: `_run_recovered` has no `finish()`. It calls `begin_attempt()`, adds `steer_source` to its `conf.update`, and settles before `_drop_child_thread` in both its `stop()` and its success path.

Lost lease: `_stop_continuations` catches `Exception`, and `LeaseLost` is one, so today it goes on. It must re-raise it; otherwise a waiting steer starts the graph again on a thread another process now drives.

Cancellation: in `run_subagent` the continuations run after the attempt's `try`, so a kill during one skips the handler that saves the result, and the record stays `running`. Wrap the `_finish_with_steers` call in its **own** `try` with the same two handlers: `CancelledError` awaits `finish(...)` with the "Cancelled." result and re-raises; `LeaseLost` returns `_lost(...)`. Do not move the call into the first `try`: its `except Exception` would fail over to another model after the child had answered. `_run_recovered` already runs its continuations inside such a `try`.

The message text: `[A message for you arrived as you were finishing. It follows. Take it into account, then give your final answer again.]` For a child with a `response_format`, add: `Call submit_result again with the updated result.` Without it the child may answer in prose, and the parent gets the old JSON.

- [ ] **Step 1: Write the failing tests**
  - `test_steer_before_final_answer_continues_child`: a steer put while the model writes its final answer causes exactly one more `ainvoke`; the result's summary is the second answer; `undelivered_steers == []`.
  - `test_continuations_stop_at_the_cap_and_report_leftover`: a steer put in every answer gives 3 answers in total and the last steer in `undelivered_steers`.
  - `test_delivered_steer_is_not_reported_lost_at_the_cap`: with the cap reached, `on_lost` ran for the leftover only, and once.
  - `test_kill_during_steer_continuation_settles_the_record`: cancel while the continuation's model call is blocked; the spawn record is `error`, `orphaned_children` returns nothing, and the child thread is gone. `test_kill_during_stop_hook_continuation_settles_the_record`: the same for the existing path.
  - `test_lease_lost_during_continuation_returns_lost`: parametrized over a steer and a Stop-hook continuation; delivered steers are not reported lost, and no further `ainvoke` runs.
  - `test_stop_hook_limit_is_shared_across_steers`: a hook that always denies gives at most `MAX_SUBAGENT_STOP_CONTINUATIONS` continuations in total.
  - `test_stop_hook_and_steer_continuations_compose`: a Stop hook that denies once and a steer that arrives during its continuation are both honored, and the hook runs again after the steer.
  - `test_failed_continuation_keeps_first_answer`
  - `test_structured_child_steered_at_the_end_submits_again`: `structured` is the second submission, and the continuation request names `submit_result`.
  - `test_blocked_steer_is_reported`: the input guard blocks the text; it is in `undelivered_steers`.
  - `test_render_lists_undelivered_steers`: the rendered text ends with `steers not delivered (too late or blocked): <text>`; `test_render_structured_stays_json`: `json.loads(_render(result))` works with a non-empty list.
  - `test_cancel_closes_inbox`: after `bg.cancel()` and the task's end, `put` returns `None` and `on_lost` ran.
  - in `test_recovery.py`: `test_recovered_background_child_takes_a_steer` (`undelivered_steers == []`, `on_lost` not called); `test_continuation_step_saved_before_steer_continuation`.
  - in `test_spawn_reattach.py`: `test_reattached_run_refuses_steers`: a spawn call that returns a saved result, or waits on a driver started elsewhere, has a closed inbox.
- [ ] **Step 2:** `uv run pytest tests/test_subagent_steer.py tests/test_recovery.py tests/test_spawn_reattach.py -q`. Expected: FAIL on the new names.
- [ ] **Step 3:** Implement. `_finish` closes the inbox on every path, the early return for `cancelled` included, and sets `result.undelivered_steers` before `on_done` runs, only when the list is not empty: a reattached call returns the driver's own result object, and an empty list would erase its report. (`_finish` is the task's first done-callback, so an inline waiter sees the field set.) In `_reattach`, hand `steers` to `_run_recovered` when this call takes the lease, and close it in the other branches. `recover()` creates an inbox for each background row.
- [ ] **Step 4:** Same command plus `tests/test_hooks_subagent_stop.py tests/test_subagent_structured.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(subagents): a steer at the final answer continues the child; leftovers are reported (F47)`.

---

### Task 4: `steer_subagent`, the core function and the tool

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`, `packages/ziro-core/src/ziro/subagents/tool.py`, `packages/ziro-core/src/ziro/tools/registry.py:14-22`
- Test: `tests/test_subagent_steer.py`, `tests/test_background_subagents.py:375`, `tests/test_tools.py:1031-1038`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class SteerOutcome:
      kind: Literal["accepted", "no_such_handle", "finished", "not_steerable"]
      message: str                       # one line, shown as is

  def steer_subagent(thread_id: str, handle: str, text: str, source: SteerFrom, *,
                     on_lost: Callable[[str], None] | None = None) -> SteerOutcome: ...
  def steerable_handles(thread_id: str) -> list[str]: ...   # running or queued, with an open inbox
  ```
  - tool `steer_subagent(handle: str, message: str) -> str`, imported under an alias in `tool.py` as `kill_subagent` does with its core function.

Messages: `sent to sub_2; it reads this before its next step`, `no such subagent: 'sub_9'`, `sub_2 already finished (completed); start a new one instead`, `sub_2 is finishing and takes no more messages`, `sub_2 cannot be steered` (also for a run this process only reattached to). An empty text is refused by each front door before the call.

- [ ] **Step 1: Write the failing tests**
  - `test_steer_outcomes` (parametrized): unknown handle, completed, failed, cancelled, closed inbox while `running`, compiled child, accepted; every refusal leaves nothing queued.
  - `test_queued_child_accepts_steer`: with `gate_parallel` and a full semaphore the outcome is `accepted` and the first request holds the text.
  - `test_awaited_child_is_steerable`: `detached=False`, steered from another task.
  - `test_steer_tool_sends_as_parent`: the child's message carries the parent note; `test_steer_tool_refuses_empty_message`.
  - `test_child_steers_only_its_own_children`: the tool called with a child's config cannot reach a handle of the root thread.
  - Update the two pinned tool lists to include `steer_subagent`.
- [ ] **Step 2:** `uv run pytest tests/test_subagent_steer.py tests/test_background_subagents.py tests/test_tools.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Add `subagent:steer_subagent` to `_SUBAGENT_FOLLOWUPS`. The tool description says: use it to correct or narrow a running child, not to ask for status, and that it returns before the child has read it.
- [ ] **Step 4:** Same command, then `uv run mypy .`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(subagents): steer_subagent tool (F47)`.

---

### Task 5: `/steer @handle` in both front-ends, and the SDK

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/queue_cmds.py`, `packages/ziro-cli/src/ziro_cli/main.py:228-240`, `packages/ziro-cli/src/ziro_cli/tui/app.py` (`_steer_command`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py:2535` (usage), the TUI's argument completion, `packages/ziro-core/src/ziro/agent.py:246`
- Test: `tests/test_queue_commands.py:162,173`, `tests/test_tui_session_queue.py`, `tests/test_repl_session_queue.py`, `tests/test_agent_steer.py`

**Interfaces:**
- Produces:
  - `queue_cmds.steer_child(thread_id: str, handle: str, text: str, *, on_lost: Callable[[str], None]) -> str`: the line to show. Accepted: `steer -> sub_2: <text>`; otherwise the outcome's message.
  - `STEER_USAGE = "usage: /steer [@<handle>] <message>"`; `SUBAGENT_STEER_REFUSED` is deleted.
  - `Agent.steer(text: str, *, handle: str | None = None) -> bool`

Notes: `on_lost` runs on the graph loop. The TUI posts it to the UI thread the way `SubagentDone` is posted; the REPL has no such channel, so add one: a `deque` per session that `on_lost` appends to, printed beside `_print_monitor_lines` (`ziro_cli/main.py:964`). Neither prints from the callback. The lost line: `steer to sub_2 not delivered: <text>`. An address with no text shows `STEER_USAGE`. An addressed steer never enters `SessionQueue`, so it works idle and `/queue` does not list it.

- [ ] **Step 1: Write the failing tests**
  - `test_steer_child_lines`: accepted, unknown handle, finished.
  - Replace the two refusal tests with `test_tui_steer_at_handle_reaches_child` and `test_repl_steer_at_handle_reaches_child`; both assert the session queue is empty afterwards.
  - `test_steer_at_handle_without_text_shows_usage`; `test_steer_at_handle_works_while_idle`
  - `test_lost_steer_is_written_on_the_ui_thread` (assert the thread id inside the handler)
  - `test_repl_lost_steer_is_printed_between_prompts`
  - `test_steer_completion_lists_running_handles`
  - `test_agent_steer_handle`: `True` for a running child, `False` for an unknown one, with no turn running in either case.
- [ ] **Step 2:** `uv run pytest tests/test_queue_commands.py tests/test_tui_session_queue.py tests/test_repl_session_queue.py tests/test_agent_steer.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Escape the text before writing it to the transcript, as the other steer lines do.
- [ ] **Step 4:** Same command. Expected: PASS. Regenerate a snapshot only if `/help` text is in one (Linux).
- [ ] **Step 5:** Commit `feat(cli): /steer @handle steers a running child (F47)`.

---

### Task 6: Docs, full suite, live check

**Files:**
- Modify: `docs/subagents.md`, `AGENTS.md` (subagent tool list and the `queue/` map entry), `apps/docs/interfaces/commands.mdx:32-94`, `apps/docs/guides/background-jobs.mdx`, `docs/planning/roadmap.md` (F47 row: stage 1 shipped)

- [ ] **Step 1:** Write the docs: the two senders, what "accepted" means, the two-continuation bound, what cannot be steered. In AGENTS.md record the trap: a live object in a child's `configurable` must be in `LIVE_KEYS` or the child is not started.
- [ ] **Step 2:** Full suite and `uv run mypy .`. Expected: PASS.
- [ ] **Step 3:** Live check on one provider: ask for a background child with a long task, `/steer @sub_1 stop after the first file`, confirm its next step follows it; then steer it after it finished and confirm the refusal line. Record the transcript in the PR.
- [ ] **Step 4:** Commit `docs: subagent steering (F47)` and open the PR. It closes #194; file stage 2 as a new issue only if the owner took decision 6's default.
