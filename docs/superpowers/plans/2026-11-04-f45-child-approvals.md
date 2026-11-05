# F45 Child Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A subagent's approval request reaches the human through the root, survives a restart, and is answered by call id. Session grants and session hooks reach every agent of the session.

**Architecture:** Six PRs, one per spec phase, each shippable alone and merged in order:
- Phase 0 finishes the tool-round work #258 started (request ids on every prompt): one batched prompt per round, pausing tools first in their pass, `sync` saves.
- Phase 1 adds one approval queue per process: the root and every child push requests, one modal (or REPL reader, SDK handler) answers them one at a time, the root's own prompts first and then in arrival order. It also adds session grants.
- Phase 2 backs those requests with a durable mailbox, spawn records, fenced leases, a tool journal and recovery, and puts children's pending requests back in the queue after a restart.
- Phase 3 adds a typing badge in the TUI and SDK polling.
- Phase 4 adds `permissionMode` and `hooks:` to child files, and runs session hooks in children.
- Phase 5 adds compiled children for the SDK.

**Tech Stack:** Python 3.11, LangGraph (interrupt/resume, `durability`), aiosqlite / psycopg, Textual, pytest (`-n 8`), mypy.

**Spec:** `docs/superpowers/specs/2026-11-04-child-approvals-mailbox-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- Never write stdout or stderr from the graph background thread (AGENTS.md).
- No em-dashes in user-facing text (tool messages, prompts, notices, docs).
- `uv run mypy .` stays clean; no declared `Any` where a concrete type exists.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Provider and model resolve as one pair; a resumed or recovered child keeps the pair it ran with.
- A subagent evaluates its own permission policy; a HITL-gated parent never gets a shell- or write-capable child past the spawn ceiling.
- UI snapshots regenerate on Linux only.
- Each PR: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean. Known flake: `tests/test_bg_shell_store.py::test_spawn_persists_record_then_updates_on_exit`; rerun it alone.
- Before any push or PR, switch gh by `git config user.email` (`hrupanjan@gmail.com` means `gh auth switch -u hRupanjan`), then confirm with `gh api user -q .login`.
- Branches: `feat/f45-p0-batched-asks`, `feat/f45-p1-approval-queue`, `feat/f45-p2-mailbox`, `feat/f45-p3-badge-polling`, `feat/f45-p4-child-files`, `feat/f45-p5-compiled`. Each branches off master after the previous one merges.

## Review Focus

1. **A grant written by another agent while the root is paused, then a deny.** The batch must not shrink and the deny must apply. Test: Task 0.2 `test_grant_written_while_paused_keeps_batch_and_deny`.
2. **`/stop` while several requests are queued.** It cancels the root's and the killed foreground children's requests, closes the modal of a cancelled item without a key press, keeps background ones (including a killed child's background grandchildren), and leaves no child thread. Test: Task 1.2 `test_stop_cancels_requests_and_leaves_no_child_thread`, Task 1.3 `test_stop_closes_modal_of_cancelled_item_without_key_press`, Task 1.1 `test_cancel_runs_exact`.
3. **A child asking mid-turn in the REPL.** It is shown through `ReplInput` without Enter and never deadlocks. Test: Task 1.4 `test_repl_child_request_shown_mid_turn_without_enter`.
4. **A slow answer.** A waiting child, or a waiting grandchild's ancestors, must not hit `timeout_s`, the timeout loop must not spin, and a blocking prompt must not lose a phase 2 lease. Test: Task 1.2 `test_waiting_does_not_count_toward_timeout`, `test_grandchild_wait_pauses_parent_spawn_clock`, `test_timeout_loop_does_not_spin_after_deadline`, Task 2.3 `test_lease_kept_while_blocking_prompt_open`.
5. **Restart with requests pending.** The root's prompt is re-asked (Task 1.1 `test_resume_pending_reasks_root_prompt`), children's are restored in order with phase 2 alone (Task 2.6 `test_restart_with_two_pending_reopens_in_order`), and a quick same-host restart needs no lease wait and signals no process (Task 2.6 `test_same_host_restart_recovers_without_lease_wait`, Task 2.3 `test_owner_is_dead_never_signals`).

---

# Phase 0: batched asks, pausing tools first, `sync` (PR `feat/f45-p0-batched-asks`)

#258 already did these:
- the gate pass and run pass;
- grants saved after the round runs;
- request ids (`permission:<call id>`, `hook:<call id>`, `tool:<call id>:<digest>:<n>`) with `CURRENT_CALL`/`ToolCall` and `MisroutedAnswer`, in `ziro.graph.interrupts`; an answer without an id is refused for a prompt that has one;
- `resume_value`;
- the git recheck.

Keep `tests/test_permission_round_asks.py` green throughout, except `test_in_tool_answer_for_another_request_is_refused` and `test_grant_does_not_shift_an_answer_given_inside_a_tool`, which Task 0.2 and Task 0.3 rewrite on purpose (spec 4.4).

### Task 0.1: Batched permission interrupt, split by the drivers

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/interrupts.py`
- Modify: the resume loops in `runtime/runner.py` (`run_turn`), `queue/worker.py` and `ziro_cli/main.py` (REPL)
- Test: `tests/test_interrupt_batch.py`

**Interfaces:**
- Produces, in `ziro.graph.interrupts`:
  - `permissions_request(asks: list[dict[str, Any]], stage: str = "permission") -> InterruptRequest`. Each ask is `{"call_id", "tool", "args", "reason", "options"}`.
    - Each ask gets `ask_id = f"{stage}:{call_id}:{digest}"`, the digest a short sha256 over `(ai_message_id, position, tool, args as shown, reason, options)` (spec 4.1). Asks therefore carry `ai_message_id` and `position` too.
    - The payload is `{"calls": asks, "request_id": batch_id}` with `batch_id = f"{stage}-batch:" + sha256(",".join(sorted(ask_ids)))[:16]`; a batch of one uses its `ask_id` as `batch_id`.
    - With one ask, the payload also carries `tool`, `args` and `call_id`, and `reason`/`options` come from the ask.
    - With more than one: `reason=f"Approve {n} tool calls"`, `options=["allow", "allow_always", "deny"]`, `default_action="deny"`.
  - `request_permissions(asks, stage="permission") -> dict[str, InterruptResponse]`, keyed by call id.
    - A replayed answer is accepted only on an exact batch id match (#258's equality check, unchanged). The grant snapshot in Task 0.2 keeps the batch stable across re-runs, so no looser rule is needed.
    - `MisroutedAnswer` propagates; the node refuses every call of the batch on it.
    - An unanswered call becomes `InterruptResponse(action="deny", source="auto_deny")`. Unknown ids are ignored.
  - `split_request(req: InterruptRequest) -> list[InterruptRequest]`. A batch becomes single-call requests, each with `request_id` = its `ask_id` and the batch's `child` label copied. Any other request comes back as `[req]`.
  - `batch_resume_value(batch_request_id: str, answers: dict[str, InterruptResponse]) -> dict[str, Any]`: the one builder of the batch resume value, `{"action": first action, "payload": {"answers": {call_id: dump}, "request_id": batch_request_id}, "source": first source}`. The ids sit inside `payload`, where `raise_interrupt` reads them. Phase 2 recovery uses it too.
  - `request_permission` (single prompt, kept for other callers) uses the same `ask_id` form; `one_prompt_id(ask) -> str` returns it, so the test below can compare.
  - `async answer_request(req, render) -> dict[str, Any]`, the resume value. `render` returns `InterruptResponse` or an awaitable of one.
    - Batch: `batch_resume_value(req.payload["request_id"], answers)`.
    - Otherwise: `resume_value(req, resp)`.
- Drivers replace `resume_value(req, resp)` with `await answer_request(req, renderer)`, and log one `interrupt_log` entry per answered call.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_batch_into_single_requests():
    parts = split_request(permissions_request([ask("c1", "a"), ask("c2", "b")]))
    assert [p.payload["request_id"].rsplit(":", 1)[0] for p in parts] == ["permission:c1", "permission:c2"]
    assert all("calls" not in p.payload for p in parts)

def test_split_copies_child_label():
    req = permissions_request([ask("c1", "a"), ask("c2", "b")])
    req.payload["child"] = {"agent_id": "tester", "run_id": "r", "depth": 1}
    assert all(p.payload["child"]["agent_id"] == "tester" for p in split_request(req))

async def test_answer_request_keys_answers_by_call_id():
    answers = iter(["allow_always", "deny"])
    value = await answer_request(permissions_request([ask("c1", "a"), ask("c2", "b")]),
                                 lambda r: InterruptResponse(action=next(answers)))
    assert value["payload"]["answers"]["c1"]["action"] == "allow_always"
    assert value["payload"]["answers"]["c2"]["action"] == "deny"
    assert value["payload"]["request_id"].startswith("permission-batch:")
    assert value == batch_resume_value(value["payload"]["request_id"], {
        "c1": InterruptResponse(action="allow_always"), "c2": InterruptResponse(action="deny")})

async def test_sdk_handler_sees_one_call_at_a_time():
    seen = []
    await answer_request(permissions_request([ask("c1", "a"), ask("c2", "b")]),
                         lambda r: seen.append(r) or InterruptResponse(action="allow"))
    assert [r.payload["call_id"] for r in seen] == ["c1", "c2"] and all("calls" not in r.payload for r in seen)

def test_ask_id_changes_with_args():
    a = permissions_request([ask("c1", "a", args={"x": 1})]).payload["request_id"]
    b = permissions_request([ask("c1", "a", args={"x": 2})]).payload["request_id"]
    assert a != b

def test_replayed_answer_for_rewritten_args_is_refused(monkeypatch):
    import ziro.graph.interrupts as interrupts
    first = permissions_request([ask("c1", "a", args={"x": 1})])
    stored = batch_resume_value(first.payload["request_id"], {"c1": InterruptResponse(action="allow")})
    monkeypatch.setattr(interrupts, "interrupt", lambda value: stored)
    with pytest.raises(MisroutedAnswer):
        request_permissions([ask("c1", "a", args={"x": 2})])

def test_same_call_id_in_later_round_gets_new_id():
    a = permissions_request([ask("c1", "a", ai_message_id="m1")]).payload["request_id"]
    b = permissions_request([ask("c1", "a", ai_message_id="m2")]).payload["request_id"]
    assert a != b

def test_batch_of_one_id_equals_single_prompt_id():
    one = ask("c1", "a")
    assert permissions_request([one]).payload["request_id"] == one_prompt_id(one)  # the id request_permission uses

async def test_headless_default_applies_per_call(monkeypatch):
    monkeypatch.setenv("CHAT_ONCE_INTERRUPT_DEFAULT", "allow")
    value = await answer_request(permissions_request([ask("c1", "a"), ask("c2", "b")]), render_non_interactive)
    assert {a["action"] for a in value["payload"]["answers"].values()} == {"allow"}
```

- [ ] **Step 2: Run** `uv run pytest tests/test_interrupt_batch.py -q -p no:xdist`. Expected: ImportError.
- [ ] **Step 3: Implement** the functions and update the drivers.
- [ ] **Step 4: Run** the new tests plus `tests/test_interrupts.py tests/test_runner.py tests/test_permission_round_asks.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(interrupts): batched permission requests, answered per call id`.

### Task 0.2: The tool node asks once per stage

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`make_dynamic_tool_node` gate pass)
- Test: `tests/test_permission_round_asks.py` (extend)

**Interfaces:**
- Consumes: `request_permissions` (Task 0.1).
- Gate pass, in this order:
  - **A.** Per call: name checks, F06 verdict, `permission_request` hook. An `ask` call is recorded as pending, nothing asked yet.
  - **B.** One `request_permissions(pending)`.
  - **C.** Apply answers in call order.
  - **D.** `pre_tool` per surviving call. Plugin `hitl` asks are collected.
  - **E.** One `request_permissions(collected, stage="hook")` with `options=["allow", "deny"]`.
  - **F.** The run pass. Grants are saved at the end of the round, as #258 does.
- Round snapshot (spec 4.1):
  - New `AgentState` field `round_snapshot: dict | None` (replace-on-write): `{"ai_message_id": str, "grants": list[str], "mode": str}`. The agent node writes it with every AIMessage that has tool calls: `grants` = `load_durable_grants(store, user, agent)` plus `load_session_grants(store, session_of(cfg))` (phase 1; empty set until then), `mode` = `resolve_mode(config)`.
  - The gate's grant set is `set(snapshot["grants"]) & current_durable_and_session`, plus thread grants from state, plus grants this round saved in an earlier pass (kept in the node's state update as `round_grants: list[str]`, cleared when a new round starts). Its mode is `snapshot["mode"]`.
  - No snapshot for the latest AIMessage (a thread paused before the upgrade): current grants and mode, as today.
  - No timestamps; `load_durable_grants` is unchanged.
- On `MisroutedAnswer` at B or E: every call of that batch gets `_MISROUTED`.
- The per-call `request_permission` calls in the node are removed. `request_permission` stays exported.
- "Answered" (calls skipped) and duplicate ids are computed only over messages after the latest AIMessage, by position. A duplicate or empty call id after the first gets an error `ToolMessage`: "Duplicate tool call id; this call was not run."

- [ ] **Step 1: Write the failing tests:**
  - `test_two_asks_in_one_round_raise_one_interrupt`: one `__interrupt__`, and its `payload["request_id"] == "permission:c1,c2"`.
  - `test_batched_answers_apply_per_call`: answers `{"c1": "allow_always", "c2": "deny"}`; `ran == ["deploy"]`, durable grants `{"custom:deploy"}`.
  - `test_duplicate_call_ids_run_once`.
  - `test_grant_written_while_paused_keeps_batch_and_deny`: pause on a batch (c1, c2); write a durable grant for c1's tool from outside; resume with c1 `deny`, c2 `allow`; c1 does not run, c2 runs once.
  - `test_grant_from_before_round_still_skips_ask`.
  - `test_grant_revoked_while_paused_is_refused_and_reasked`: revoke c1's grant while paused on c2; the replayed answer is refused (`_MISROUTED`) and nothing runs that the person did not approve.
  - `test_mode_switch_while_paused_does_not_change_round`.
  - `test_grant_from_earlier_pass_of_round_honoured`.
  - `test_no_snapshot_falls_back_to_current_grants`.
  - `test_snapshot_works_with_sqlite_store_in_utc_plus_zone`: `SqliteStore`, `TZ=Asia/Kolkata`; the grant-while-paused case still keeps the deny.
  - `test_max_interrupt_rounds_counts_one_per_batch`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Update `_drive` in the test file to resume through `answer_request`.
- [ ] **Step 4: Run** `tests/test_permission_round_asks.py tests/test_permissions.py tests/test_git_guard.py tests/test_hooks_lifecycle_sites.py tests/test_plugin_shell_blocks.py tests/test_lsp_permission_gate.py tests/test_modes_gate.py tests/test_tool_binding.py tests/test_hooks_tool_round_d78.py tests/test_hooks_tool_node_pr3.py tests/test_reserved_namespaces.py tests/test_lsp_wiring.py`. Expected: PASS. Tests that monkeypatch `request_permission` on the node now patch `request_permissions`.
- [ ] **Step 5: Commit** `feat(permissions): ask every approval of a tool round in one prompt`.

### Task 0.3: Pausing tools come first in their pass

**Files:**
- Modify: `graph/nodes.py` (prefix rule; media and `PostToolBatch` only on the final pass)
- Modify: `clarify/tools.py`, `handoff/tools.py`, `modes/tools.py` (tag the tools)
- Modify: `graph/state.py` (`pass_ended_early: bool`, replace-on-write) and `graph/graph.py` (`_route_after_tools` returns `"tools"` when `pass_ended_early` is set; add `"tools"` to both `tools` edge maps)
- Test: `tests/test_interrupting_tools_round.py`

**Interfaces:**
- Tags (spec 4.2): `INTERRUPTS_KEY = "ziro_interrupts"` in `ziro.graph.nodes`; a tool is interrupting when `(tool.metadata or {}).get(INTERRUPTS_KEY) is True`. Before the gate, the node cuts the pass before the first tagged call after position 0.
- Safety net: a call at position k > 0 within the current pass (never the index in the AIMessage) that raises `GraphInterrupt` (catch exactly that class; let `ParentCommand` and other `GraphBubbleUp` propagate) ends the pass. The node returns the `ToolMessage`s for calls 0..k-1 with `pass_ended_early=True`, and call k runs first in the next pass.
- The gate pass judges only the calls of the current pass, so each call is asked once, in the pass that runs it.
- Prefix rule (spec 4.2).
- `_route_after_tools`: the hook-block `END` check stays first. It returns `"tools"` when `pass_ended_early` is set (the node clears it on its next pass), never by counting missing `ToolMessage`s.
- `PostToolBatch` gets records for every call of the round, from state messages plus this pass.

- [ ] **Step 0: Confirm on ziro's graph.** A review probe showed the safety net works in plain LangGraph 1.2.12 under `sync`, `async` and `exit`. Repeat it once on `build_graph` with `RetainingSqliteSaver` (scratchpad script) and note the result in the PR body.
- [ ] **Step 1: Write the failing tests:**
  - `test_call_before_interrupting_tool_runs_once`
  - `test_untagged_sdk_tool_that_interrupts_runs_first_in_its_pass`: call 0 runs once.
  - `test_parent_command_from_tool_is_not_swallowed`
  - `test_command_result_without_message_does_not_loop`
  - `test_plain_allow_in_pass_one_not_asked_again_in_pass_two`: round `probe`, `ask_user_question`, `probe`; `ran == ["probe#1", "probe#3"]`.
  - `test_post_tool_batch_fires_once_with_all_records`
  - `test_media_message_after_all_tool_messages`
  - In `test_permission_round_asks.py`, tighten `test_grant_does_not_shift_an_answer_given_inside_a_tool` to `ran == ["deploy", "confirm:yes, go ahead"]`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_clarify.py tests/test_hooks_lifecycle_sites.py tests/test_context_graph.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(graph): a tool that pauses no longer re-runs earlier calls of its round`.

### Task 0.4: `sync` durability and child cleanup on cancel

**Files:**
- Modify: `runtime/runner.py` (every root-graph `astream`/`ainvoke` in `TurnRunner`), `queue/worker.py`, `ziro_cli/main.py`
- Modify: `subagents/orchestrator.py`:
  - child `durability`: `"sync"` when a checkpointer exists, else `None`;
  - `except asyncio.CancelledError: await asyncio.shield(_drop_child_thread(...)); raise` around the child `ainvoke`.
- Modify: `AGENTS.md`
- Test: `tests/test_sync_durability.py`

- [ ] **Step 1: Write the failing tests:**
  - `test_root_crash_keeps_user_message`: a subprocess with the real graph, `RetainingSqliteSaver` on a tmp DB, and a tool calling `os._exit(1)`. Relaunch, then assert the first message is `"go"`.
  - `test_cancelled_child_leaves_no_thread`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_checkpoint_retention.py tests/test_background_subagents.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(runtime): save every step so a crash mid-turn keeps the turn`. Open the PR `fix(permissions): F45 phase 0`.

---

# Phase 1: approval queue, child requests, session grants (PR `feat/f45-p1-approval-queue`)

### Task 1.1: `ApprovalQueue` and the root's prompts through it

**Files:**
- Create: `packages/ziro-core/src/ziro/graph/approvals.py`
- Modify: `runtime/runner.py` (a `TurnRunner` owns one queue and starts its consumer when the session opens; `run_turn` answers its interrupts through it; each turn's config carries `ask_human` and `session_id`; `resume_pending()`), `agent.py`, `ziro_cli/cli/run.py` or wherever `print_once` opens `runner.session()`
- Test: `tests/test_approval_queue.py`

**Interfaces:**
- Produces, in `ziro.graph.approvals`:
  - `@dataclass(frozen=True) class Pending` with fields `req: InterruptRequest`, `depth: int`, `lineage: tuple[str, ...]` (run ids from the root down; the root is `()`), `seq: int`, `future: asyncio.Future[InterruptResponse]` and `loop: asyncio.AbstractEventLoop` (the loop that owns the future).
  - `class ApprovalQueue`. All state is guarded by one `threading.Lock`; every method is safe from any thread.
    - `push(req: InterruptRequest, *, depth: int = 0, lineage: tuple[str, ...] = ()) -> Awaitable[InterruptResponse]`. The future belongs to the caller's running loop. Cancelling the awaitable removes the item (this is how a cancelled root turn drops its own requests).
    - `current() -> Pending | None`: the item being shown. Once set, it stays until answered or cancelled; a new push never replaces it.
    - `next() -> Pending | None`: takes the next item by `_key` and makes it current; returns the current one if set.
    - `answer(seq: int, resp: InterruptResponse) -> concurrent.futures.Future[bool]`: resolves that item through `item.loop.call_soon_threadsafe`, clears `current` if it was that item. The future's result is `False` if the item is gone. In phase 1 the future is already done; phase 2 completes it when the row claim finishes (spec 6.4).
      - The resolving callback checks `if not fut.done()`; a `RuntimeError` from `call_soon_threadsafe` on a closed loop is suppressed. Nothing reaches stderr.
    - `cancel_runs(run_ids: set[str]) -> int`: cancels the items pushed by exactly those runs (by the last element of `lineage`), never by prefix: a killed child's background grandchildren keep running and keep their requests. The root's items are never cancelled this way (the cancelled turn removes them).
    - Removing an item that is `current` (cancel or a cancelled push) clears `current` and notifies subscribers, so `next()` never returns a dead item.
    - `subscribe(cb: Callable[[], None]) -> Callable[[], None]`: `cb` runs on the thread that changed the queue, after the lock is released, and must not block. The TUI passes one that does `ui_loop.call_soon_threadsafe(...)`.
    - `__len__`
  - The ordering, which is the algorithm, so it is given in full:

```python
def _key(p: Pending) -> tuple[bool, int]:
    return (p.depth != 0, p.seq)  # the root's own requests first, then arrival order
```

  - `ASK_HUMAN_KEY = "ask_human"` (a live key).
  - `make_ask_human(queue, depth, lineage) -> Callable[[InterruptRequest], Awaitable[InterruptResponse]]`.
  - `async consume(queue, render) -> None`: the loop for front-ends whose `render` is plain. It takes `next()`, renders it, answers its `seq`, and repeats; it sleeps on a change notification while the queue is empty. A sync `render` runs via `asyncio.to_thread`.
- `TurnRunner.open_session(render)` starts `consume` (SDK, headless) once, for the life of the runner, so a background child that asks between turns or during `-p`'s final drain is answered. `print_once` calls it inside its existing `async with runner.session()`. The TUI subscribes instead (Task 1.3); the REPL runs its own session-long consumer (Task 1.4).
- `TurnRunner.resume_pending() -> TurnResult | None` (runs only if this process owns the thread: the threads index records the owner's pid and start time, and another live owner per `procinfo` means skip; phase 2 replaces this with the root-thread lease): on thread open (launch, resume, `/threads` switch, called by the TUI and SDK before the first input), if `(await graph.aget_state(cfg)).interrupts` is non-empty, run the resume loop starting from `ainvoke(None, cfg)` with every interrupt answered through the queue; otherwise return `None`.
- Every root config sets `configurable["session_id"] = thread_id` (here, in `ChatSession` and in the queue worker).
- `run_turn` pushes all split requests of a batch at once (`queue.push_many([...], depth=0, lineage=())`, same ordering and future semantics as `push`), so a background child's prompt can never land between the calls of one root batch.

- [ ] **Step 1: Write the failing tests:**
  - `test_root_request_first_then_arrival_order`: push child `c1`, child `c2`, then root `p`; `next()` gives `p`, `c1`, `c2`.
  - `test_current_never_replaced_by_new_push`: `next()` gives `c1`; push root `p`; `current()` is still `c1`.
  - `test_push_from_another_thread`
  - `test_answer_resolves_on_owning_loop`: push from a second loop in another thread, answer from the main thread; the second loop's awaitable completes.
  - `test_subscriber_called_outside_lock`: a subscriber that calls `len(queue)` does not deadlock.
  - `test_cancel_runs_exact`: cancelling run `r1` leaves its child `r1/r2`'s item queued.
  - `test_cancel_current_clears_it_and_notifies`
  - `test_answer_after_cancel_returns_false_without_stderr`
  - `test_cancelled_push_removes_item`
  - `test_run_turn_answers_through_queue`
  - `test_sync_render_runs_off_loop`
  - `test_headless_background_request_after_turn_gets_default`: `-p` style runner with `auto_reinvoke` on, a background child asks after `run_turn` returns; it gets the headless default during the drain.
  - `test_resume_pending_reasks_root_prompt`: pause the root on a permission prompt, rebuild the runner on the same checkpointer, call `resume_pending()`; the prompt is asked again and answering it completes the turn.
  - `test_root_config_has_session_id`
  - `test_root_batch_calls_stay_together_in_queue`
  - `test_resume_pending_skips_when_another_live_process_owns_thread`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_runner.py tests/test_create_agent.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): one approval queue per process`.

### Task 1.2: Children push their requests

**Files:**
- Modify: `subagents/orchestrator.py`:
  - `run_subagent` and `start_background_subagent`;
  - `child_config` carries `ask_human` (rebuilt with the child's depth and lineage) and `session_id`;
  - a child built with no checkpointer gets a private `InMemorySaver` for the run, so `Command(resume=...)` works (spec 4.3);
  - no failover once the child has been resumed from a request or has run a tool: a model error then returns `status="error"`;
  - the `SubagentStop` continuation uses the same loop.
- Modify: `subagents/models.py` (`SpawnPolicy.max_child_requests: int = 50`)
- Modify: `subagents/tool.py` (the foreground timeout excludes waiting time)
- Test: `tests/test_subagent_asks.py`

**Interfaces:**
- Consumes: `split_request`, `answer_request` (Task 0.1); `ASK_HUMAN_KEY`, `make_ask_human` (Task 1.1).
- Produces:
  - `label_request(req: InterruptRequest, agent_id: str, run_id: str, depth: int) -> InterruptRequest`.
    - `reason=f"[{agent_id}, depth {depth}] {req.reason}"`.
    - `payload["child"] = {"agent_id", "run_id", "depth"}`, kept if already set (a grandchild).
  - `class WaitClock`, with `waited: float`, `open_waits: int`, `parent: WaitClock | None` and `changed: asyncio.Event`.
    - `async timed(aw)` marks a wait open on this clock and every ancestor (`parent` chain), and closes it on exit; each open/close sets `changed`. A grandchild's wait therefore pauses its parent's clock and the root spawn's clock.
    - `running(now) -> float` is time spent with no wait open.
    - One clock per run, created by the caller with the parent run's clock as `parent`, passed into `run_subagent(..., clock=)`, stored on the `BackgroundSubagent` handle.
    - The foreground wait in `tool.py` replaces the single `wait_for(bg.wait(), timeout_s)` with a loop over `asyncio.wait({bg.wait(), clock.changed.wait()}, timeout=...)`: while a wait is open it waits only on `bg` and `changed` (no timeout); otherwise it waits for `timeout_s - running(now)`. It never re-arms with a zero or negative timeout, so it cannot spin.
    - The headless dispatch path (`run_subagents`) has no timeout today and gets no clock.
  - `async _drive_child(child_graph, child_input, child_config, *, durability, label, limit: int, clock: WaitClock) -> tuple[dict, list[str]]`. It returns the final state and the actions applied automatically. The loop:

```python
notes: list[str] = []
asked = 0
final = await child_graph.ainvoke(child_input, child_config, durability=durability)
while (ints := final.get("__interrupt__")):
    resume = {}
    for intr in ints:
        req = label(InterruptRequest(**intr.value))
        async def render(r):
            nonlocal asked
            asked += 1
            ask = child_config["configurable"].get(ASK_HUMAN_KEY)
            if asked > limit:
                notes.append("deny"); return InterruptResponse(action="deny", source="policy")
            if ask is None:
                resp = render_non_interactive(r)
            else:
                resp = await clock.timed(ask(r))
            if resp.source != "human":
                notes.append(resp.action)  # -p's headless consumer, worker jobs, expiry
            return resp
        resume[intr.id] = await answer_request(req, render)
    final = await child_graph.ainvoke(Command(resume=resume), child_config, durability=durability)
return final, notes
```

- The result summary suffix when `notes` is non-empty: `"\n[An approval request from this subagent was answered automatically with '<action>'; no one was asked.]"`, once per distinct action.
- `/stop` and `kill_subagent` call `queue.cancel_runs({run_id, ...})` with exactly the runs they kill.
- A pause never fails over and never drops the thread before the child finishes.

- [ ] **Step 1: Write the failing tests** (real `run_subagent`, scripted child with `ask=["custom:*"]`):
  - `test_child_ask_reaches_queue_labelled`: reason starts `[tester, depth 1]`; after `allow` the tool ran once; status `completed`.
  - `test_deny_keeps_child_running`
  - `test_background_child_asks_through_queue`
  - `test_dispatched_children_ask_one_at_a_time`
  - `test_grandchild_request_keeps_label`
  - `test_no_ask_human_gets_default_and_says_so`
  - `test_waiting_does_not_count_toward_timeout`: `timeout_s=0.5`, the answer comes after 1 s, the child completes.
  - `test_grandchild_wait_pauses_parent_spawn_clock`
  - `test_timeout_loop_does_not_spin_after_deadline`: a child asks after its deadline; the loop makes a bounded number of wakeups while the answer is pending.
  - `test_no_failover_after_resume`
  - `test_child_without_checkpointer_can_be_resumed`
  - `test_dash_p_child_answer_carries_note`
  - `test_request_limit_denies_after_max`
  - `test_stop_cancels_requests_and_leaves_no_child_thread`
  - `test_pause_does_not_fail_over`
  - `test_subagent_stop_continuation_can_ask`
- [ ] **Step 2: Run.** Expected: FAIL (today: `completed` with partial text, the tool never ran).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_background_subagents.py tests/test_background_routing.py tests/test_child_graph_bound_tools.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(subagents): a child's approval request is asked instead of lost`.

### Task 1.3: TUI modal on the queue

**Files:**
- Modify: `ziro_cli/tui/app.py`: replace `_approval_modal` with a queue subscriber. `_approve` and `_approve_cross` stay as thin wrappers over `queue.push(req, depth=0)`, so model-switch (`switch_model(approve=...)`) and pending-macro (`finish_pending_macro(approve=...)`) approvals go through the queue too. Turn end and `/stop` no longer auto-deny or cancel anything themselves: the cancelled turn's awaitables remove the root's items, and killed children are cancelled by Task 1.2.
- Modify: `ziro_cli/tui/modals.py`: the approval, question and handoff modals take a `Pending` and the queue; a counter "1 of N" that updates live; on answer the modal shows `queue.next()` or closes.
- Test: `tests/test_tui.py` (pilot), `tests/test_tui_snapshots.py`

**Interfaces:**
- Consumes: `ApprovalQueue.subscribe/current/next/answer` (Task 1.1).
- The subscriber is `lambda: ui_loop.call_soon_threadsafe(self._on_queue_change)`. Never `call_from_thread`: it blocks the graph thread until the UI handles the message and raises on the UI thread (the freeze `app.py:1146-1160` documents).
- `_on_queue_change` (UI loop):
  - With a modal open whose `seq` is no longer in the queue (cancelled by `/stop` or a killed child), close it at once, without a key press.
  - With a modal open otherwise, only update its counter. Never replace the open modal.
  - With no modal open, no `opening` flag set and a non-empty queue: set `opening = True` synchronously, then start the `@work` worker (F12). The worker is the only place a modal is opened: it shows `queue.next()`, and after each answer shows the next one or clears `opening` and exits.
- A modal answers `queue.answer(self.pending.seq, resp)`, the item it shows, never one read at key-press time. If the result is `False` (the item was cancelled, or in phase 2 the claim lost), the modal closes without effect and the worker shows the next one.

- [ ] **Step 1: Write the failing tests:**
  - `test_one_modal_for_root_and_child_requests`
  - `test_modal_counter_updates_while_open`
  - `test_new_request_waits_until_shown_one_is_answered`: a question modal is open; a root permission request arrives; the question stays on screen; after it is answered, the permission modal opens.
  - `test_typed_answer_kept_when_request_arrives`: type into a question modal, push a request, submit; the typed text is the answer.
  - `test_push_from_graph_thread_does_not_block`: push from a thread while the UI loop is busy; `push` returns at once.
  - `test_background_request_opens_modal_between_turns`
  - `test_stop_keeps_background_request`
  - `test_stop_closes_modal_of_cancelled_item_without_key_press`
  - `test_two_notifications_open_one_modal`
  - `test_model_switch_approval_waits_behind_shown_request`
  - `test_macro_approval_goes_through_queue`
  - snapshot `test_approval_modal_queue`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_tui.py`, and regenerate the snapshots on Linux. Expected: PASS.
- [ ] **Step 5: Commit** `feat(tui): one approval modal fed by the process queue`.

### Task 1.4: REPL and queue worker

**Files:**
- Modify: `ziro_cli/repl_input.py`: `ask()` serves one request at a time in arrival order (a second `ask()` waits on a condition until the first is answered or cancelled, instead of overwriting `self._request`); `ReplInput.cancel_request()`; a `/stop` line read for a request is reported as a stop, not an answer
- Modify: `ziro_cli/commands/session.py` (`ChatSession` owns an `ApprovalQueue`, sets `session_id` and `ask_human` in each turn's config, and starts the consumer when the session starts)
- Modify: `ziro_cli/main.py` (the REPL resume loop answers interrupts through the queue; macro approvals go through it; `resume_pending` on start, as `TurnRunner.resume_pending` does)
- Modify: `ziro_cli/commands/builtins.py` (model-switch approval and command prompts that read through `ReplInput`, such as `/plugins config`, go through the queue as root items)
- Modify: `graph/interrupts.py` (`render_interactive` and `_render_ask_user_question` take `read_line: Callable[[str], str] = input`)
- Modify: `queue/worker.py` (jobs carry no `ask_human`; document it)
- Test: `tests/test_repl_queue.py`

**Interfaces:**
- Consumes: `ApprovalQueue`, `consume`, `make_ask_human` (Task 1.1).
- `ReplInput` (`ziro_cli/repl_input.py`) stays the only terminal reader. Its `ask()` already prints a question while a chat read is in flight and routes the next line to it.
- The REPL consumer is `consume(queue, render)` started with the session and running until it ends, with `render = lambda req: render_interactive(req, read_line=session.repl_input.ask)` run via `asyncio.to_thread`. It is not the prompt loop: the REPL awaits whole turns, so a consumer that only ran between turns would deadlock with a child asking mid-turn.
- `ReplInput.cancel_request()` drops a pending `ask()` when its item is cancelled (wired through the queue's subscriber), so the next typed line goes to chat.
- A `/stop` line read for a request cancels the turn and does not answer the request. Between turns (a background child's request, no turn running) it cancels nothing and the request stays.
- If `render` raises after its item was cancelled, `consume` logs to the file logger and moves on.
- Worker jobs: children get the headless default and the "answered automatically" note (Task 1.2).

- [ ] **Step 1: Write the failing tests:**
  - `test_repl_child_request_shown_mid_turn_without_enter`: a foreground child asks during a turn; the question is printed and answered through `ReplInput.ask` while the producer is blocked in a chat read.
  - `test_repl_cancelled_request_does_not_swallow_next_line`
  - `test_repl_stop_line_during_request_stops_turn`
  - `test_second_ask_waits_for_first`: two concurrent `ReplInput.ask` calls; the first line answers the first, the second line the second.
  - `test_child_question_never_receives_plugin_secret`: `/plugins config` is reading a secret when a background child asks; the typed secret goes to the plugin prompt only.
  - `test_only_repl_input_thread_reads_terminal`: wrap `builtins.input` to record the calling thread; every call comes from the `repl-input` thread.
  - `test_repl_macro_and_model_switch_approvals_use_queue`
  - `test_repl_resume_pending_on_start`
  - `test_worker_child_request_gets_default_and_says_so`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_interrupts.py tests/test_cli*.py tests/test_repl*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(repl): approvals go through the session queue and ReplInput`.

### Task 1.5: Session grants

**Files:**
- Modify: `permissions/store.py`
- Modify: `permissions/policy.py`: move step (4) deny before step (3) grants, so no grant beats a deny rule (requirement 4); `evaluate` gains `session_grants: frozenset[str] = frozenset()`, checked after deny and before ask
- Modify: `permissions/mode.py` (`apply_mode`/`_apply_mode` pass it through; the LSP read rule reads it)
- Modify: `permissions/gate.py` (`check_permission` passes it)
- Modify: `graph/nodes.py`:
  - `_f06_verdict` and the git-commit grant check take it;
  - the gate loads it once per round;
  - the end of the round saves new ones.
- `graph/graph.py` `mcp_hook_access` is unchanged: hooks hold no grants, session grants included (spec 5.2)
- Modify: `subagents/ceiling.py` (`ceiling_withheld` takes `session_grants` as its own argument, not in `thread_grants`) and its caller in `orchestrator.py`
- Modify: `permissions/hook.py`, `memory/checkpointer.py` (`delete_thread` clears), `permissions/models.py` and `graph/interrupts.py` (option `allow_session`), `ziro_cli/tui/modals.py` (label and help text), `render_interactive`
- Test: `tests/test_session_grants.py`

**Interfaces:**
- Produces, in `ziro.permissions.store`:
  - `session_of(configurable) -> str`: `session_id`, else `thread_id` (every root config sets `session_id`, Task 1.1).
  - `load_session_grants(store, session_id) -> set[str]`. A failed load returns `set()`.
  - `save_session_grant(store, session_id, grant_key, granted_by) -> None`
  - `clear_session_grants(store, session_id) -> None`
- Write rule: `resp.action == "allow_session"` and `resp.source == "human"`, never destructive git. `resolve_parent_rights` is unchanged.
- SDK docs (`agent.py` `on_interrupt` docstring and the SDK guide): a handler answering without a person returns `source="policy"`; otherwise its `allow_session` answers become session grants.
- Modal help text: "Allow every call of this tool for this session, all agents. Lasts until this thread is deleted." (The grant key is the qualified tool name, so it covers every call of the tool and lifts the spawn ceiling for it.)
- The agent node's round snapshot (Task 0.2) now includes session grants; the gate intersects it with the current ones.

- [ ] **Step 1: Write the failing tests:**
  - `test_child_allow_session_lifts_root_and_sibling_ask`
  - `test_plain_allow_from_child_does_not_reach_root`
  - `test_headless_default_never_writes_session_grant`
  - `test_deny_rule_beats_session_grant`
  - `test_ceiling_deny_beats_session_grant`
  - `test_ceiling_reads_session_grant`
  - `test_session_grant_not_in_parent_rights`
  - `test_child_allow_always_stays_with_child`
  - `test_session_grants_cleared_with_root_thread`
  - `test_destructive_git_never_session_granted`
  - `test_lsp_sees_session_grants`
  - `test_mcp_hook_access_ignores_session_grants`
  - `test_deny_rule_beats_durable_and_thread_grants` (the reordered `evaluate`)
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permissions.py tests/test_permission_round_asks.py tests/test_git_guard.py tests/test_tui.py tests/test_modes_gate.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): "allow for this session, all agents"`. Open the PR `feat(subagents): F45 phase 1`.

---

# Phase 2: durable mailbox, spawn records, recovery (PR `feat/f45-p2-mailbox`)

New package `packages/ziro-core/src/ziro/mailbox/`:

| File | Responsibility |
|---|---|
| `models.py` | `MailboxRow`, `SpawnRecord`, `JournalEntry` (pydantic, fields exactly the spec 6.1 columns, including `batch_request_id`, `call_id` and `lineage` on `MailboxRow`, and `task_index` and `result` on `SpawnRecord`); `Kind = Literal["permission", "question", "handoff", "plan_approval", "shutdown", "message", "idle"]`; `LIVE_KEYS = frozenset({"lsp_manager", "skill_library", "event_channel", "ask_human", "mailbox", "registry"})` (`registry` is phase 5's live key) |
| `store.py` | `MailboxStore` protocol, plus `open_mailbox(checkpointer) -> MailboxStore` picking SQLite or Postgres |
| `sqlite.py` | `SqliteMailbox`: own aiosqlite connection to `checkpoints.db`, WAL, `busy_timeout=5000`, schema from spec 6.1 |
| `postgres.py` | `PostgresMailbox` plus migration `0001_mailbox.sql` |
| `lease.py` | `owner_id() -> str` (host, pid, process `create_time` from `psutil`, random nonce per process); `owner_is_dead(owner) -> bool`; `boot_clock() -> float`; `LeaseKeeper` (heartbeat 10 s, lease 30 s) |
| `rules.py` | `may_answer(kind: Kind, answerer: Literal["human", "headless", "timeout", "agent"]) -> bool` |
| `recovery.py` | `async recover_thread(root_thread: str, ctx: SpawnContext) -> list[str]` (run ids resumed) |
| `runs.py` | `RunRegistry`: one per process, `run_id -> asyncio.Future[str]` (the child's rendered result). `drive(run_id) -> bool` makes the caller the only driver; `attach(run_id) -> Awaitable[str]` returns the result, from the future or, if the run is `done`, from `SpawnRecord.result` |

### Task 2.1: Mailbox store (SQLite)

**Interfaces:**
- Produces the `MailboxStore` protocol, all async:
  - `post(row: MailboxRow) -> str`
  - `claim_answer(id: str, answer: dict, answered_by: str) -> bool` (`UPDATE ... WHERE status='pending'`, row-count check)
  - `wait(id: str, timeout: float | None) -> MailboxRow`
  - `pending(root_thread: str) -> list[MailboxRow]`
  - `mark_applied(id: str, owner: str) -> bool` (fenced)
  - `cancel_for_run(run_id: str) -> int`
  - `expire_due(now: float) -> list[MailboxRow]`
  - `put_record(rec: SpawnRecord) -> None`
  - `set_result(run_id: str, result: str, owner: str) -> bool` (fenced; also sets `status='done'`)
  - `set_status(run_id: str, status: str, owner: str) -> bool` (fenced: `WHERE owner=?`; `False` means the lease was taken)
  - `records_for_call(parent_thread: str, ai_message_id: str, position: int) -> list[SpawnRecord]` (ordered by `task_index`)
  - `records(root_thread: str, data_dir: str, user_id: str) -> list[SpawnRecord]`
  - `delete_root(root_thread: str) -> None`
  - `journal_get(...)`, `journal_put(...)`
- Waiters are per-row `asyncio.Event`s on the store's loop, set by `claim_answer`. `wait` also polls every 1 s, so an answer written by another process is seen.
- Tests (`tests/test_mailbox_sqlite.py`): `test_claim_is_exclusive`, `test_wait_wakes_on_answer`, `test_wait_sees_answer_from_other_connection`, `test_delete_root_removes_rows_records_journal`, `test_writes_commit_before_wait`.
- Commit: `feat(mailbox): durable request store on the checkpoint database`.

### Task 2.2: Postgres mailbox and retaining saver

- `PostgresMailbox` passes the Task 2.1 tests via the existing Postgres fixture (skip when none is configured).
- `RetainingPostgresSaver.adelete_thread` also deletes `::sub::` threads, as the SQLite saver does.
- Tests: `tests/test_mailbox_postgres.py`, plus `test_postgres_delete_thread_removes_children`.
- Commit: `feat(mailbox): Postgres store and child-thread deletion`.

### Task 2.3: Leases and answer rules

- `owner_id()`: `f"{host}:{pid}:{create_time}:{nonce}"`, `create_time` from `ziro.tools.procinfo.proc_identity(os.getpid())["create_time"]`.
- `owner_is_dead(owner) -> bool`: same host and the process is provably gone: `psutil.Process(pid)` raises `NoSuchProcess`, or its `create_time()` differs from the owner id's. `AccessDenied` and any other error mean alive. (`procinfo.is_alive` returns False on `AccessDenied`, so it is not used here.) Never `os.kill(pid, 0)`: on Windows it terminates the process.
- `boot_clock() -> float`: `time.clock_gettime(time.CLOCK_BOOTTIME)` on Linux, else `time.monotonic()`. It keeps counting during suspend.
- `LeaseKeeper(db_path, owner).hold(run_id)` and `.release(run_id)`.
  - A dedicated daemon thread with its own connection (sqlite; Postgres: its own connection) renews every held record, paused ones included, every 10 s.
  - Each renewal takes `t = boot_clock()` before sending `UPDATE spawn_record SET lease_until=? WHERE run_id=? AND owner=?`, and counts as successful only if exactly one row changed; then `last_ok[run_id] = t`.
  - SQLite sets `lease_until = time.time() + 30`; Postgres sets `lease_until = now() + interval '30 seconds'` on the server.
  - The thread logs only through the file logger; nothing goes to stderr.
- `LeaseKeeper.owns(run_id) -> bool`: the last renewal succeeded and `boot_clock() < last_ok + 30 - 5`. A child checks it before each mutating tool call (in the tool node, when `configurable["mailbox"]` is set) and stops with "This subagent was taken over by another process." if it lost the record. `journal_put` is fenced by owner.
- Takeover: `UPDATE spawn_record SET owner=?, lease_until=? WHERE run_id=? AND (lease_until < now OR owner=?)`, where the last case is passed only when `owner_is_dead(owner)`.
- When `recover_thread` skips a live lease, it schedules one retry with `loop.call_later(max(1.0, lease_until - time.time() + 1))` (wall-clock `lease_until` must not go to `call_at`, which uses `loop.time()`).
- `hold(run_id)` sets `last_ok[run_id] = boot_clock()` when it creates or claims the record, so `owns()` is true from the start.
- The root thread gets a lease row too (`run_id` = root thread id, `depth` 0), held by the process that opened it; `resume_pending()` runs only while holding it.
- `rules.may_answer`: `permission`, `question`, `handoff` and `plan_approval` accept only `human`, `headless` and `timeout`; `shutdown`, `message` and `idle` reject everything until F59.
- `SpawnPolicy.request_timeout_s: float = 1800`. An untrusted project may only lower it, enforced where the policy loads.
- Tests:
  - `test_lease_kept_while_blocking_prompt_open` (a sync renderer sleeping 2 s with a 0.3 s test lease)
  - `test_paused_record_renewed`
  - `test_owns_false_after_suspend_past_lease`: patch `boot_clock` forward past the lease; `owns` turns false before any renewal.
  - `test_renewal_changing_zero_rows_is_not_success`
  - `test_reused_pid_is_a_different_owner`
  - `test_owner_is_dead_never_signals`: patch `os.kill` to fail the test if called.
  - `test_access_denied_owner_counts_as_alive`
  - `test_owns_true_right_after_hold`
  - `test_retry_scheduled_with_call_later`
  - `test_second_process_does_not_resume_root_prompt`
  - `test_child_stops_before_mutating_call_after_takeover`
  - `test_second_owner_cannot_take_live_record`
  - `test_takeover_after_lease_expiry`
  - `test_takeover_when_owner_pid_dead_same_host`
  - `test_fenced_write_rejected_after_takeover`
  - `test_agent_cannot_answer_permission`
  - `test_untrusted_project_cannot_raise_request_timeout`
- Commit: `feat(mailbox): ownership leases and answer rules`.

### Task 2.4: Spawn records and mailbox-backed child requests

**Files:** `subagents/orchestrator.py` (`run_subagent`, `_drive_child`), `subagents/tool.py`, `subagents/models.py`, `graph/approvals.py`.

- Before starting, the spawn tool calls `records_for_call(parent_thread, ai_message_id, position)`. For each task index that already has a record, it does not start a child: it awaits `RunRegistry.attach(run_id)` (or drives the child itself if `drive(run_id)` succeeds and the record is not `done`). A `done` record returns its stored `result`. Either way the result arrives as this spawn call's `ToolMessage`.
- `run_subagent` writes a `SpawnRecord` before the first `ainvoke`: `configurable = {k: v for k, v in child_config["configurable"].items() if k not in LIVE_KEYS}`, `ceiling_rights` = the rights the child was built with, the parent call key with `task_index`. `status` moves `running`, then `paused`, then `done` (with `set_result`) or `error`, all fenced.
- A child's push (`depth > 0`) writes all rows of its batch first (one per call: `request_id`, `batch_request_id`, `call_id`, `lineage`, `child_thread`, `interrupt_id`, `expires_at = now + request_timeout_s`), then shows the first call. The root's own pushes write no row. The push fires no `notification`: the child's `raise_interrupt` already did.
- `ApprovalQueue.answer` now completes its `concurrent.futures.Future[bool]` with the outcome of `claim_answer` (run on the graph loop with `run_coroutine_threadsafe`). The queue's item future resolves from whichever claim wins (the person, expiry, or a recovering process).
- A failing `post` resolves that request to deny, with the notice "An approval request from this subagent could not be stored and was denied."
- Expiry: a task on the graph loop calls `expire_due` every 30 s and resolves rows with the headless default, `answered_by="timeout"`.
- Tests:
  - `test_paused_row_written_with_request_id_and_interrupt_id`
  - `test_batch_rows_all_written_before_first_shown`
  - `test_root_push_writes_no_row`
  - `test_notification_fires_once_per_child_request`
  - `test_record_configurable_is_child_config_minus_live_keys`: build a real `child_config` and compare.
  - `test_respawn_of_same_call_attaches_to_existing_child`
  - `test_dispatch_records_keyed_by_task_index`
  - `test_done_record_returns_stored_result_without_new_child`
  - `test_answer_claimed_elsewhere_is_used`: expiry claims first; the modal's `answer` future returns `False` and the item closes.
  - `test_expired_row_resolves_to_headless_default`
  - `test_mailbox_write_failure_denies_with_notice`
- Commit: `feat(subagents): child requests and runs are stored durably`.

### Task 2.5: Tool journal

**Files:** `graph/nodes.py`, `tools/bootstrap.py` and tool modules (tags), `tools/bootstrap.py` MCP ingest (capture `readOnlyHint`).

- `READ_ONLY_KEY = "ziro_read_only"`, set in tool metadata on: fs reads, rag and skill search, memory reads, web search and fetch, task list reads, `read_subagent`.
- MCP ingest copies `annotations.readOnlyHint` into the same key.
- `spawn_subagent` and `dispatch_subagents` are tagged `REATTACH_KEY = "ziro_reattach"`: a `started` entry re-runs them, and they attach through `records_for_call` (Task 2.4) instead of getting `CUT_OFF`.
- A `finished` entry stores the full result: the `ToolMessage` dump and, for a `Command`, its whole `update`, so a replay restores `subagent_runs`, `todos` and `active_tools` too.
- Run pass, per call: `journal_put(thread_id, ai_message_id, position, qname, read_only, "started")` before invoking. Afterwards it writes `"finished"` with the final `ToolMessage` dump, or `"interrupted"` on `GraphBubbleUp`.
- On `tools` node entry, per call:
  - `finished`: replay the stored message, without running the call.
  - `started` and not read-only: emit `CUT_OFF`.
  - `interrupted` and `started` read-only calls: run normally.
- Copy: `CUT_OFF = "This call was cut off by a crash; whether it took effect is unknown. Check before retrying."`
- The journal is active only when a mailbox store is configured (`configurable["mailbox"]`).
- Tests:
  - `test_finished_call_replayed_not_rerun`
  - `test_started_mutating_call_reports_cut_off`
  - `test_started_read_only_call_reruns`
  - `test_repeated_call_ids_across_rounds_do_not_replay_stale_result`: keyed by `ai_message_id`.
  - `test_mcp_read_only_hint_captured`
  - `test_started_spawn_reattaches_instead_of_cut_off`
  - `test_replayed_command_restores_state_update`
- Commit: `feat(graph): a crashed round never re-runs a call that may have taken effect`.

### Task 2.6: Recovery on thread open, queue restore, step budget, cleanup and stop

**Files:** `mailbox/recovery.py`, `graph/approvals.py` (`restore`), `runtime/runner.py` (on thread open, next to `resume_pending`), `ziro_cli/tui/app.py` and `ziro_cli/commands/session.py` (call the same on `/threads` switch and REPL start), `subagents/orchestrator.py`, `memory/checkpointer.py`, `subagents/tool.py` (`kill_subagent`).

- `ApprovalQueue.restore(rows: list[MailboxRow]) -> list[asyncio.Future]` re-adds children's pending rows in their original order (`seq` from `created_at`, `lineage` from the row), regrouped into one request per `batch_request_id`. Rows already answered keep their answers; only pending calls are shown.
- `recover_thread` takes over (claims the lease of) only records whose lease has expired or whose owner is dead, matching `data_dir` and `user_id`. Records are walked deepest first. For each it calls `RunRegistry.drive(run_id)` and starts one driver task that does what `_drive_child` would have done:
  - Answered and not applied: read the child's pending interrupts (`aget_state(child_config).interrupts`). If an interrupt's `request_id` equals the rows' `batch_request_id` and every call of that batch has an answer, resume once with `batch_resume_value(batch_request_id, answers)` (Task 0.1); a single request (question, handoff, `tool:`) resumes with `resume_value`. Otherwise mark the rows applied and post the child's current request.
  - Pending: `restore` the rows, await their futures, then resume as above.
  - Running: `ainvoke(None, child_config)`; the journal guards its last round.
- It rebuilds the child with `get_child_graph` from the record. The new ceiling verdict is intersected with `ceiling_rights`, so rights only narrow.
- On completion the driver calls `set_result`. It sends a notice to the record's `parent_thread` (the root through `spawn_ctx.on_subagent_done`, a parent that is itself a child when that child resumes) only when the parent's spawn call is already closed: the parent's checkpointed messages hold a `ToolMessage` for the call at `(parent_ai_message_id, parent_position)`. Otherwise the parent's spawn call will re-run and attach, and gets the result as its `ToolMessage` (Task 2.4). The rule reads saved state, not timing, so the result arrives exactly once. `parent_position` is the absolute index in the AIMessage, not the index within a pass.
- A record whose profile is gone becomes `error`, its rows are cancelled, and the parent is notified.
- Step budget: `recursion_limit = policy.child_recursion_count_default - checkpoint.metadata["step"]`, floored at 1.
- `_drop_child_thread`, `adelete_thread(parent)` and the old-DB sweep skip a `paused` record's thread unless `delete_root` is running.
- `kill_subagent` calls `cancel_for_run`. `/stop` cancels the rows of the foreground children it kills.
- Tests, subprocess-based:
  - `test_restart_while_paused_then_answer_notifies_parent` (phase 2 alone: the request is shown again after relaunch and answering it resumes the child)
  - `test_restart_with_two_pending_reopens_in_order`
  - `test_partly_answered_batch_restored_and_resumed_once`
  - `test_restart_mid_step_continues_without_rerunning_mutation`
  - `test_second_process_never_drives_live_children`
  - `test_recovered_plugin_agent_stays_toolless`
  - `test_parent_delete_removes_everything_in_order`
  - `test_recovery_only_for_opened_thread_and_workspace`
  - `test_crash_after_resume_before_applied_does_not_reuse_answer`
  - `test_same_host_restart_recovers_without_lease_wait`
  - `test_recovered_batch_answer_accepted_by_raise_interrupt`
  - `test_grandchild_finished_by_recovery_returned_once_to_reattached_spawn`: a paused grandchild under a paused child; restart; recovery finishes the grandchild first; the child's re-run spawn gets its result as the `ToolMessage`, no notice is sent, and no second grandchild starts.
  - `test_reattached_child_driven_and_reported_once`
  - `test_notice_only_when_parent_spawn_call_closed`
  - `test_recovery_never_reuses_answer_for_repeated_call_id_in_next_round`
- Commit: `feat(subagents): paused and crashed children recover when their thread opens`. Open the PR `feat(subagents): F45 phase 2`.

---


# Phase 3: typing badge and SDK polling (PR `feat/f45-p3-badge-polling`)

Queue restore moved to phase 2 (Task 2.6) and the root's prompt re-ask to phase 1 (Task 1.1), so each phase ships on its own.

### Task 3.1: TUI typing badge

- When the queue becomes non-empty while the input has focus and is non-empty, show a footer badge "N requests (ctrl+r)" instead of opening the modal; `ctrl+r` opens it. With empty input, the modal opens at once.
- Tests (pilot): `test_badge_while_typing`, `test_ctrl_r_opens_modal`; Linux snapshot `test_request_badge`.

### Task 3.2: SDK polling

- `Agent.requests() -> list[PendingRequest]` lists the queue's items (the root's own prompts and children's), not mailbox rows: the root's prompts have no row. `PendingRequest` is a frozen view: `seq`, `req`, `depth`, `lineage`.
- `Agent.answer(seq: int, resp: InterruptResponse) -> bool`; `on_interrupt` keeps receiving every request, labelled.
- Tests: `test_sdk_requests_include_root_prompt`, `test_sdk_poll_and_answer`.
- Commit each task separately. Open the PR `feat(subagents): F45 phase 3`, then run a live check on one provider: a child asks, approve in the TUI, restart while paused, answer after relaunch.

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

- A child's `exit_plan_mode` (preset `readonly`) becomes a `plan_approval` request, answered by the human through `ask_human` or the mailbox, never by the parent agent.
- Map Claude Code values to ziro presets:

| Claude Code value | Ziro preset |
|---|---|
| `default`, `manual` | `passthrough` |
| `plan` | `readonly` |
| `dontAsk` | a flag that turns `ask` into deny |
| `acceptEdits` | `accept_edits`: `fs_write:*` allowed inside the workspace |
| `auto` | `auto` |
| `bypassPermissions` | ignored |

- The parent's `readonly` pins the child. The parent's `auto` gives the child `auto`. Otherwise the child's value applies, else the parent's.
- An untrusted project's value applies only toward stricter.
- Tests: `test_child_plan_approval_goes_to_human`, `test_mode_table`, `test_parent_plan_pins_child`, `test_bypass_ignored`, `test_untrusted_only_stricter`, `test_ceiling_still_limits_accept_edits_child`.

### Task 4.3: Child hook runner

**Files:** `graph/graph.py` (`build_hook_runner`), `hooks/runner.py`, `subagents/orchestrator.py` (`get_child_graph` cache key; `SubagentStop` from file `Stop` hooks).

- `build_hook_runner(profile, *, headless, top_level, child_hooks: HooksConfig | None = None, plugin_gate=None)`. For a child:
  - native `hooks.yaml`;
  - plugin hooks folded with the root's plugin gate and `plugins_headless`;
  - the root profile's `code_hooks`;
  - `child_hooks`.
- Plugin and code hooks in a child fire only for `CHILD_HOOK_EVENTS = frozenset({pre_tool, permission_request, permission_denied, post_tool, post_tool_batch, task_created, task_completed})`. Native hooks keep today's events.
- Hook input carries `agent_id`, `agent_type` and `session_id = session_of(configurable)` (today `hooks/cc.py` sends the child's own thread id).
- Test addition: `test_child_hook_input_session_id_is_root_session`.
- Plugin skill hooks (`register_skill_hooks`) stay root-only.
- The cache key adds:
  - `hooks_digest = sha256(canonical json of child_hooks)`;
  - a digest of the root's plugin gate and `plugin_active_ids`;
  - `plugins_headless`;
  - `id(root_profile.code_hooks)`, so code hooks from two SDK `Agent`s in one process never share a runner.
- The file's `Stop` hooks become `SubagentStop`, fired in `run_subagent` beside today's call and scoped to that child.
- An untrusted project child runs without its `hooks:`, logging one line.
- Tests:
  - `test_plugin_pre_tool_sees_child_call_with_agent_id`
  - `test_plugin_deny_refuses_child_call`
  - `test_code_hook_sees_child_call`
  - `test_gate_denied_plugin_hooks_absent_in_child`
  - `test_headless_child_keeps_plugin_shell_hooks_inert`
  - `test_pre_turn_and_session_start_not_fired_for_child`
  - `test_concurrent_runs_with_different_hook_files_do_not_cross`
  - `test_file_stop_hook_fires_once_per_run`
  - `test_untrusted_project_skips_file_hooks`
  - `test_headless_and_tui_runs_do_not_share_child_runner`
  - `test_two_sdk_agents_do_not_share_code_hooks`
- Commit each task. Open the PR `feat(subagents): F45 phase 4`.

---

# Phase 5: compiled children, SDK only (PR `feat/f45-p5-compiled`)

### Task 5.1: `AgentSpec.compiled`

**Files:** `spec.py`, `sources/subagents.py` (`SubagentLibrary._spec_profile` keeps the graph), `subagents/orchestrator.py` (use the supplied graph instead of `get_child_graph`).

- `AgentSpec.compiled: CompiledStateGraph | None = None`.
- Spawn still applies depth, caps, allowlist and ceiling. The ceiling-filtered registry view goes into `configurable["registry"]`, and the docstring says the graph must use it.
- A HITL-gated parent refuses to spawn a compiled child whose `AgentSpec.tools` declares shell or write tools the ceiling would withhold.
- Its interrupts go through the mailbox like any child's.
- Tests: `test_compiled_child_result_folds_back`, `test_compiled_child_gets_filtered_registry`, `test_hitl_parent_refuses_shell_compiled_child`, `test_compiled_child_request_goes_through_mailbox`.
- Commit, then open the PR `feat(sdk): F45 phase 5 compiled children`.
