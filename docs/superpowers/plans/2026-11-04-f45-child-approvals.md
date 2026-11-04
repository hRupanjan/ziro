# F45 Child Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A subagent's approval request reaches the human through the root, survives a restart, and is answered by call id. Session grants and session hooks reach every agent of the session.

**Architecture:** Six PRs, one per spec phase, each shippable alone and merged in order:
- Phase 0 finishes the tool-round work #258 started (request ids on every prompt): one batched prompt per round, pausing tools first in their pass, `sync` saves.
- Phase 1 adds one approval queue per process: the root and every child push requests, one modal (or REPL reader, SDK handler) answers them one at a time, the root's own prompts first and then in arrival order. It also adds session grants.
- Phase 2 backs those requests with a durable mailbox, spawn records, fenced leases, a tool journal and recovery.
- Phase 3 puts children's pending requests back in the queue after a restart, adds a typing badge, and adds SDK polling.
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
- Branches: `feat/f45-p0-batched-asks`, `feat/f45-p1-approval-queue`, `feat/f45-p2-mailbox`, `feat/f45-p3-durable-queue`, `feat/f45-p4-child-files`, `feat/f45-p5-compiled`. Each branches off master after the previous one merges.

## Review Focus

1. **A request arriving while you are answering another.** The shown prompt is never replaced: the new request waits, typed text is kept, and the modal answers the request it shows. Test: Task 1.3 `test_new_request_waits_until_shown_one_is_answered`, `test_typed_answer_kept_when_request_arrives`.
2. **`/stop` while several requests are queued.** It cancels the root's and the killed foreground children's requests, keeps background ones, and leaves no child thread. Test: Task 1.2 `test_stop_cancels_requests_and_leaves_no_child_thread`, Task 1.3 `test_stop_keeps_background_request`.
3. **A user who answers slowly.** A waiting child must not hit `timeout_s`, and a REPL or sync SDK prompt must not lose a phase 2 lease. Test: Task 1.2 `test_waiting_does_not_count_toward_timeout`, Task 2.3 `test_lease_kept_while_blocking_prompt_open`.
4. **A grant written by another agent while the root is paused.** The shifted answer is refused, never applied. #258 covers it (`test_in_tool_answer_for_another_request_is_refused`); Task 0.2 keeps it green with batches.
5. **A quick restart on the same machine (phase 2).** The child is recovered without waiting out the 30 s lease. Test: Task 2.6 `test_same_host_restart_recovers_without_lease_wait`.

---

# Phase 0: batched asks, pausing tools first, `sync` (PR `feat/f45-p0-batched-asks`)

#258 already did these:
- the gate pass and run pass;
- grants saved after the round runs;
- request ids (`permission:<call id>`, `hook:<call id>`, `tool:<call id>:<digest>:<n>`) with `CURRENT_CALL`/`ToolCall` and `MisroutedAnswer`, in `ziro.graph.interrupts`; an answer without an id is refused for a prompt that has one;
- `resume_value`;
- the git recheck.

Keep `tests/test_permission_round_asks.py` green throughout.

### Task 0.1: Batched permission interrupt, split by the drivers

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/interrupts.py`
- Modify: the resume loops in `runtime/runner.py` (`run_turn`), `queue/worker.py` and `ziro_cli/main.py` (REPL)
- Test: `tests/test_interrupt_batch.py`

**Interfaces:**
- Produces, in `ziro.graph.interrupts`:
  - `permissions_request(asks: list[dict[str, Any]], stage: str = "permission") -> InterruptRequest`. Each ask is `{"call_id", "tool", "args", "reason", "options"}`.
    - The payload is `{"calls": asks, "request_id": f"{stage}:{','.join(sorted(ids))}"}`.
    - With one ask, the payload also carries `tool`, `args` and `call_id`, and `reason`/`options` come from the ask.
    - With more than one: `reason=f"Approve {n} tool calls"`, `options=["allow", "allow_always", "deny"]`, `default_action="deny"`.
  - `request_permissions(asks, stage="permission") -> dict[str, InterruptResponse]`, keyed by call id.
    - Accepts a replayed answer whose stage matches and whose answered call ids cover every current ask (spec 4.1): a call set that shrank between runs keeps its remaining answers. To allow that, `raise_interrupt` gains `accepts: Callable[[str | None], bool] | None = None`, used instead of the equality check when given; `None` keeps #258's exact match.
    - `MisroutedAnswer` propagates; the node refuses every call of the batch on it.
    - An unanswered call becomes `InterruptResponse(action="deny", source="auto_deny")`. Unknown ids are ignored.
  - `split_request(req: InterruptRequest) -> list[InterruptRequest]`. A batch becomes single-call requests, each with `request_id=f"{stage}:{call_id}"` and the batch's `child` label copied. Any other request comes back as `[req]`.
  - `async answer_request(req, render) -> dict[str, Any]`, the resume value. `render` returns `InterruptResponse` or an awaitable of one.
    - Batch: `{"action": first action, "payload": {"answers": {call_id: dump}, "request_id": req.payload["request_id"]}, "source": first source}`.
    - Otherwise: `resume_value(req, resp)`.
- Drivers replace `resume_value(req, resp)` with `await answer_request(req, renderer)`, and log one `interrupt_log` entry per answered call.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_batch_into_single_requests():
    parts = split_request(permissions_request([ask("c1", "a"), ask("c2", "b")]))
    assert [p.payload["request_id"] for p in parts] == ["permission:c1", "permission:c2"]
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
    assert value["payload"]["request_id"] == "permission:c1,c2"

async def test_sdk_handler_sees_one_call_at_a_time():
    seen = []
    await answer_request(permissions_request([ask("c1", "a"), ask("c2", "b")]),
                         lambda r: seen.append(r) or InterruptResponse(action="allow"))
    assert [r.payload["call_id"] for r in seen] == ["c1", "c2"] and all("calls" not in r.payload for r in seen)

def test_batch_answer_survives_shrunk_call_set():
    # answered for c1,c2; on the re-run c1 was granted elsewhere, so only c2 asks: c2's answer applies
    ...

def test_batch_answer_missing_a_current_call_is_refused():
    ...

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
- On `MisroutedAnswer` at B or E: every call of that batch gets `_MISROUTED`.
- The per-call `request_permission` calls in the node are removed. `request_permission` stays exported.
- "Answered" (calls skipped) and duplicate ids are computed only over messages after the latest AIMessage, by position. A duplicate or empty call id after the first gets an error `ToolMessage`: "Duplicate tool call id; this call was not run."

- [ ] **Step 1: Write the failing tests:**
  - `test_two_asks_in_one_round_raise_one_interrupt`: one `__interrupt__`, and its `payload["request_id"] == "permission:c1,c2"`.
  - `test_batched_answers_apply_per_call`: answers `{"c1": "allow_always", "c2": "deny"}`; `ran == ["deploy"]`, durable grants `{"custom:deploy"}`.
  - `test_duplicate_call_ids_run_once`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Update `_drive` in the test file to resume through `answer_request`.
- [ ] **Step 4: Run** `tests/test_permission_round_asks.py tests/test_permissions.py tests/test_git_guard.py tests/test_hooks_lifecycle_sites.py tests/test_plugin_shell_blocks.py tests/test_lsp_permission_gate.py tests/test_modes_gate.py tests/test_tool_binding.py tests/test_hooks_tool_round_d78.py tests/test_hooks_tool_node_pr3.py tests/test_reserved_namespaces.py tests/test_lsp_wiring.py`. Expected: PASS. Tests that monkeypatch `request_permission` on the node now patch `request_permissions`.
- [ ] **Step 5: Commit** `feat(permissions): ask every approval of a tool round in one prompt`.

### Task 0.3: Pausing tools come first in their pass

**Files:**
- Modify: `graph/nodes.py` (prefix rule; media and `PostToolBatch` only on the final pass)
- Fallback only: `clarify/tools.py`, `handoff/tools.py`, `modes/tools.py` (tag the tools)
- Modify: `graph/graph.py` (`_route_after_tools` returns `"tools"` while calls remain; add `"tools"` to both `tools` edge maps)
- Test: `tests/test_interrupting_tools_round.py`

**Interfaces:**
- Which calls split a pass (spec 4.2). Preferred: a call at position k > 0 that raises `GraphBubbleUp` ends the pass; the node returns the `ToolMessage`s for calls 0..k-1 and routes to `tools`, where call k runs first. Fallback if Step 0's probe fails: `INTERRUPTS_KEY = "ziro_interrupts"` in `ziro.graph.nodes`, a tool is interrupting when `(tool.metadata or {}).get(INTERRUPTS_KEY) is True`, and the pass stops before it.
- The gate pass judges only the calls of the current pass, so each call is asked once, in the pass that runs it.
- Prefix rule (spec 4.2).
- `_route_after_tools`: the hook-block `END` check stays first. It returns `"tools"` while the latest AIMessage has a call with no `ToolMessage` after it.
- `PostToolBatch` gets records for every call of the round, from state messages plus this pass.

- [ ] **Step 0: Probe** in the scratchpad, on the real graph with a checkpointer: a tool at position 1 calls `interrupt()`; the node catches `GraphBubbleUp`, returns call 0's `ToolMessage`, routes back to `tools`; call 1 then interrupts again as position 0, and on resume completes with call 0 run once. Record the result in the PR body and pick the preferred or fallback design.
- [ ] **Step 1: Write the failing tests:**
  - `test_call_before_interrupting_tool_runs_once`
  - `test_untagged_sdk_tool_that_interrupts_runs_first_in_its_pass` (preferred design only)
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
- Modify: `runtime/runner.py` (a `TurnRunner` owns one queue and starts its consumer when the session opens; `run_turn` answers its interrupts through it; each turn's config carries `ask_human`), `agent.py`
- Test: `tests/test_approval_queue.py`

**Interfaces:**
- Produces, in `ziro.graph.approvals`:
  - `@dataclass(frozen=True) class Pending` with fields `req: InterruptRequest`, `depth: int`, `lineage: tuple[str, ...]` (run ids from the root down; the root is `()`), `seq: int`, `future: asyncio.Future[InterruptResponse]` and `loop: asyncio.AbstractEventLoop` (the loop that owns the future).
  - `class ApprovalQueue`. All state is guarded by one `threading.Lock`; every method is safe from any thread.
    - `push(req: InterruptRequest, *, depth: int = 0, lineage: tuple[str, ...] = ()) -> Awaitable[InterruptResponse]`. The future belongs to the caller's running loop. Cancelling the awaitable removes the item (this is how a cancelled root turn drops its own requests).
    - `current() -> Pending | None`: the item being shown. Once set, it stays until answered or cancelled; a new push never replaces it.
    - `next() -> Pending | None`: takes the next item by `_key` and makes it current; returns the current one if set.
    - `answer(seq: int, resp: InterruptResponse) -> bool`: resolves that item through `item.loop.call_soon_threadsafe`, clears `current` if it was that item. `False` if the item is gone.
    - `cancel(lineage_prefix: tuple[str, ...]) -> int`: cancels the items of a killed run's subtree. Asserts the prefix is non-empty: the root's items are never cancelled this way (the cancelled turn removes them, H1 in the third review).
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
- `TurnRunner.open_session(render)` starts `consume` (SDK, headless) once, for the life of the runner, so a background child that asks between turns or during `-p`'s final drain is answered. The TUI subscribes instead (Task 1.3); the REPL uses its reader (Task 1.4).
- `run_turn` sends each split request (Task 0.1) through `queue.push(..., depth=0, lineage=())`.

- [ ] **Step 1: Write the failing tests:**
  - `test_root_request_first_then_arrival_order`: push child `c1`, child `c2`, then root `p`; `next()` gives `p`, `c1`, `c2`.
  - `test_current_never_replaced_by_new_push`: `next()` gives `c1`; push root `p`; `current()` is still `c1`.
  - `test_push_from_another_thread`
  - `test_answer_resolves_on_owning_loop`: push from a second loop in another thread, answer from the main thread; the second loop's awaitable completes.
  - `test_subscriber_called_outside_lock`: a subscriber that calls `len(queue)` does not deadlock.
  - `test_cancel_subtree`
  - `test_cancel_rejects_empty_prefix`
  - `test_cancelled_push_removes_item`
  - `test_run_turn_answers_through_queue`
  - `test_sync_render_runs_off_loop`
  - `test_headless_background_request_after_turn_gets_default`: `-p` style runner, a background child asks after `run_turn` returns; it gets the headless default before drain teardown.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_runner.py tests/test_create_agent.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): one approval queue per process`.

### Task 1.2: Children push their requests

**Files:**
- Modify: `subagents/orchestrator.py`:
  - `run_subagent` and `start_background_subagent`;
  - `child_config` carries `ask_human` (rebuilt with the child's depth and lineage) and `session_id`;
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
  - `class WaitClock`, with `waited: float`, `waiting_since: float | None` and `async timed(aw)` (sets `waiting_since` on entry, adds to `waited` and clears it on exit). `running(now) -> float` is time spent not waiting, counting an open wait as waiting.
    - One clock per run, created by the caller and passed into `run_subagent(..., clock=)`; it is stored on the `BackgroundSubagent` handle.
    - The foreground wait in `tool.py` replaces the single `wait_for(bg.wait(), timeout_s)` with a loop: wait for `timeout_s - clock.running(now)`; on timeout, if a wait is open or the running time is under `timeout_s`, wait again.
    - The headless dispatch path (`run_subagents`, `orchestrator.py:878`) creates and passes a clock the same way.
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
                resp = render_non_interactive(r); notes.append(resp.action); return resp
            return await clock.timed(ask(r))
        resume[intr.id] = await answer_request(req, render)
    final = await child_graph.ainvoke(Command(resume=resume), child_config, durability=durability)
return final, notes
```

- The result summary suffix when `notes` is non-empty: `"\n[An approval request from this subagent was answered automatically with '<action>'; no one was asked.]"`, once per distinct action.
- `/stop` and `kill_subagent` call `queue.cancel(lineage)` for each killed child run (never `()`).
- A pause never fails over and never drops the thread before the child finishes.

- [ ] **Step 1: Write the failing tests** (real `run_subagent`, scripted child with `ask=["custom:*"]`):
  - `test_child_ask_reaches_queue_labelled`: reason starts `[tester, depth 1]`; after `allow` the tool ran once; status `completed`.
  - `test_deny_keeps_child_running`
  - `test_background_child_asks_through_queue`
  - `test_dispatched_children_ask_one_at_a_time`
  - `test_grandchild_request_keeps_label`
  - `test_no_ask_human_gets_default_and_says_so`
  - `test_waiting_does_not_count_toward_timeout`: `timeout_s=0.5`, the answer comes after 1 s, the child completes.
  - `test_headless_dispatch_wait_does_not_count_toward_timeout`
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
- Modify: `ziro_cli/tui/app.py`: replace `_approve`/`_approve_cross`/`_approval_modal` with a queue subscriber. Turn end and `/stop` no longer auto-deny or cancel anything themselves: the cancelled turn's awaitables remove the root's items, and killed children are cancelled by Task 1.2.
- Modify: `ziro_cli/tui/modals.py`: the approval, question and handoff modals take a `Pending` and the queue; a counter "1 of N" that updates live; on answer the modal shows `queue.next()` or closes.
- Test: `tests/test_tui.py` (pilot), `tests/test_tui_snapshots.py`

**Interfaces:**
- Consumes: `ApprovalQueue.subscribe/current/next/answer` (Task 1.1).
- The subscriber is `lambda: ui_loop.call_soon_threadsafe(self._on_queue_change)`. Never `call_from_thread`: it blocks the graph thread until the UI handles the message and raises on the UI thread (the freeze `app.py:1146-1160` documents).
- `_on_queue_change` (UI loop): with no modal open and a non-empty queue, open the modal for `queue.next()` from a `@work` worker (F12). With a modal open, only update its counter. Never replace the open modal.
- A modal answers `queue.answer(self.pending.seq, resp)`, the item it shows, never one read at key-press time. If `answer` returns `False` (the item was cancelled), the modal closes without effect and the next one opens.

- [ ] **Step 1: Write the failing tests:**
  - `test_one_modal_for_root_and_child_requests`
  - `test_modal_counter_updates_while_open`
  - `test_new_request_waits_until_shown_one_is_answered`: a question modal is open; a root permission request arrives; the question stays on screen; after it is answered, the permission modal opens.
  - `test_typed_answer_kept_when_request_arrives`: type into a question modal, push a request, submit; the typed text is the answer.
  - `test_push_from_graph_thread_does_not_block`: push from a thread while the UI loop is busy; `push` returns at once.
  - `test_background_request_opens_modal_between_turns`
  - `test_stop_keeps_background_request`
  - snapshot `test_approval_modal_queue`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_tui.py`, and regenerate the snapshots on Linux. Expected: PASS.
- [ ] **Step 5: Commit** `feat(tui): one approval modal fed by the process queue`.

### Task 1.4: REPL and queue worker

**Files:**
- Modify: `ziro_cli/commands/session.py` (`ChatSession` holds the runner's queue, or its own when built without a `TurnRunner`, and puts `ask_human` in each turn's config)
- Modify: `ziro_cli/main.py` (the REPL loop at `main.py:417-453` answers interrupts through the queue; one stdin reader)
- Modify: `graph/interrupts.py` (`render_interactive` and `_render_ask_user_question` take `read_line: Callable[[str], str] = input`)
- Modify: `queue/worker.py` (jobs carry no `ask_human`; document it)
- Test: `tests/test_repl_queue.py`

**Interfaces:**
- `ReplReader`: one daemon thread reading stdin lines into an `asyncio.Queue` on the REPL loop (`call_soon_threadsafe`). It is the only stdin reader.
- The prompt loop takes `queue.next()` when the approval queue is non-empty and renders it with `read_line` bound to the reader; otherwise it reads chat input from the same reader. A cancelled item moves on; no `input()` is left blocked.
- Worker jobs: children get the headless default and the "answered automatically" note (Task 1.2).

- [ ] **Step 1: Write the failing tests:**
  - `test_repl_child_request_asked_through_reader`
  - `test_repl_cancelled_request_does_not_swallow_next_line`
  - `test_only_one_stdin_reader`: patch `builtins.input` to fail; a REPL turn with a child request still completes.
  - `test_worker_child_request_gets_default_and_says_so`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_interrupts.py tests/test_cli*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(repl): approvals and chat input share one reader`.

### Task 1.5: Session grants

**Files:**
- Modify: `permissions/store.py`
- Modify: `permissions/policy.py` (`evaluate` gains `session_grants: frozenset[str] = frozenset()`, checked after step (4) deny and before (5) ask)
- Modify: `permissions/mode.py` (`apply_mode`/`_apply_mode` pass it through; the LSP read rule reads it)
- Modify: `permissions/gate.py` (`check_permission` passes it)
- Modify: `graph/nodes.py`:
  - `_f06_verdict` and the git-commit grant check take it;
  - the gate loads it once per round;
  - the end of the round saves new ones.
- Modify: `graph/graph.py` (`mcp_hook_access` passes it)
- Modify: `subagents/ceiling.py` (`ceiling_withheld` takes `session_grants` as its own argument, not in `thread_grants`) and its caller in `orchestrator.py`
- Modify: `permissions/hook.py`, `memory/checkpointer.py` (`delete_thread` clears), `permissions/models.py` and `graph/interrupts.py` (option `allow_session`), `ziro_cli/tui/modals.py` (label and help text), `render_interactive`
- Test: `tests/test_session_grants.py`

**Interfaces:**
- Produces, in `ziro.permissions.store`:
  - `session_of(configurable) -> str`: `session_id`, else `root_thread_id`, else `thread_id`.
  - `load_session_grants(store, session_id) -> set[str]`. A failed load returns `set()`.
  - `save_session_grant(store, session_id, grant_key, granted_by) -> None`
  - `clear_session_grants(store, session_id) -> None`
- Write rule: `resp.action == "allow_session"` and `resp.source == "human"`, never destructive git. `resolve_parent_rights` is unchanged.
- SDK docs (`agent.py` `on_interrupt` docstring and the SDK guide): a handler answering without a person returns `source="policy"`; otherwise its `allow_session` answers become session grants.
- Modal help text: "Allow for this session, all agents. Lasts until this thread is deleted."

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
  - `test_lsp_and_mcp_hook_access_see_session_grants`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permissions.py tests/test_permission_round_asks.py tests/test_git_guard.py tests/test_tui.py tests/test_modes_gate.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): "allow for this session, all agents"`. Open the PR `feat(subagents): F45 phase 1`.

---

# Phase 2: durable mailbox, spawn records, recovery (PR `feat/f45-p2-mailbox`)

New package `packages/ziro-core/src/ziro/mailbox/`:

| File | Responsibility |
|---|---|
| `models.py` | `MailboxRow`, `SpawnRecord`, `JournalEntry` (pydantic, fields exactly the spec 6.1 columns, including `batch_request_id` and `call_id` on `MailboxRow`); `Kind = Literal["permission", "question", "handoff", "plan_approval", "shutdown", "message", "idle"]`; `LIVE_KEYS = frozenset({"lsp_manager", "skill_library", "event_channel", "ask_human", "mailbox"})` |
| `store.py` | `MailboxStore` protocol, plus `open_mailbox(checkpointer) -> MailboxStore` picking SQLite or Postgres |
| `sqlite.py` | `SqliteMailbox`: own aiosqlite connection to `checkpoints.db`, WAL, `busy_timeout=5000`, schema from spec 6.1 |
| `postgres.py` | `PostgresMailbox` plus migration `0001_mailbox.sql` |
| `lease.py` | `owner_id() -> str` (host, pid, boot id, random nonce per process); `LeaseKeeper` (heartbeat 10 s, lease 30 s) |
| `rules.py` | `may_answer(kind: Kind, answerer: Literal["human", "headless", "timeout", "agent"]) -> bool` |
| `recovery.py` | `async recover_thread(root_thread: str, ctx: SpawnContext) -> list[str]` (run ids resumed) |
| `runs.py` | `RunRegistry`: one per process, `run_id -> asyncio.Future[str]` (the child's result). `claim(run_id) -> bool` makes the caller the only driver; `attach(run_id)` awaits the driver's result |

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
  - `set_status(run_id: str, status: str, owner: str) -> bool` (fenced: `WHERE owner=?`; `False` means the lease was taken)
  - `record_for_call(parent_thread: str, ai_message_id: str, position: int) -> SpawnRecord | None`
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

- `LeaseKeeper(db_path, owner).hold(run_id)` and `.release(run_id)`. A dedicated daemon thread with its own sqlite connection (Postgres: its own connection) renews `lease_until = now + 30` every 10 s for every held record, paused ones included. It never touches the event loop; a probe showed a loop heartbeat stalls for the whole answer under a blocking prompt.
- `LeaseKeeper.owns(run_id) -> bool` is true only when the last renewal succeeded and `time.monotonic() < last_ok + lease_s - margin_s` (margin 5 s), so a process suspended past its lease never trusts a stale result. A child checks it before each mutating tool call (in the tool node, when `configurable["mailbox"]` is set) and stops with "This subagent was taken over by another process." if it lost the record. `journal_put` is fenced by owner.
- Takeover is `UPDATE spawn_record SET owner=?, lease_until=? WHERE run_id=? AND (lease_until < now OR owner=?)`. The last case is passed only when `owner_is_dead(owner)` holds: same host and boot id, and `os.kill(pid, 0)` raises `ProcessLookupError`.
- When `recover_thread` skips a live lease, it schedules one retry at `lease_until + 1 s` with `loop.call_at`.
- `rules.may_answer`: `permission`, `question`, `handoff` and `plan_approval` accept only `human`, `headless` and `timeout`; `shutdown`, `message` and `idle` reject everything until F59.
- `SpawnPolicy.request_timeout_s: float = 1800`. An untrusted project may only lower it, enforced where the policy loads.
- Tests: `test_lease_kept_while_blocking_prompt_open` (a sync renderer sleeping 2 s with a 0.3 s test lease), `test_paused_record_renewed`, `test_owns_false_after_suspend_past_lease` (freeze the keeper thread past the lease; `owns` turns false before any renewal), `test_reused_pid_is_a_different_owner`, `test_child_stops_before_mutating_call_after_takeover`, `test_second_owner_cannot_take_live_record`, `test_takeover_after_lease_expiry`, `test_takeover_when_owner_pid_dead_same_host`, `test_fenced_write_rejected_after_takeover`, `test_agent_cannot_answer_permission`, `test_untrusted_project_cannot_raise_request_timeout`.
- Commit: `feat(mailbox): ownership leases and answer rules`.

### Task 2.4: Spawn records and mailbox-backed child requests

**Files:** `subagents/orchestrator.py` (`run_subagent`, `_drive_child`), `subagents/tool.py`, `subagents/models.py`.

- Before starting, the spawn tool calls `record_for_call(parent_thread, ai_message_id, position)`. If a record exists and is not `done`, it attaches to that child through `RunRegistry`: it becomes the driver if `claim(run_id)` succeeds, otherwise it awaits `attach(run_id)`. Either way the result arrives as this spawn call's `ToolMessage`, and no notice is sent.
- `run_subagent` writes a `SpawnRecord` before the first `ainvoke`: `configurable = {k: v for k, v in child_config["configurable"].items() if k not in LIVE_KEYS}`, `ceiling_rights` = the rights the child was built with, and the parent call key. `status` moves `running`, then `paused`, then `done`/`error`, all fenced.
- A child's push (`depth > 0`) writes one `MailboxRow` per call first (`request_id`, `batch_request_id`, `call_id`, `child_thread`, `interrupt_id`, `expires_at = now + request_timeout_s`). The root's own pushes write no row. The push fires no `notification`: the child's `raise_interrupt` already did. The queue's future resolves from `claim_answer`, whoever claims first (the human, expiry, or a recovering process).
- A failing `post` resolves that request to deny, adding the notice "An approval request from this subagent could not be stored and was denied."
- Expiry: a task on the graph loop calls `expire_due` every 30 s and resolves rows with the headless default, `answered_by="timeout"`.
- Tests:
  - `test_paused_row_written_with_request_id_and_interrupt_id`
  - `test_batch_written_as_one_row_per_call`
  - `test_root_push_writes_no_row`
  - `test_notification_fires_once_per_child_request`
  - `test_record_configurable_is_child_config_minus_live_keys`: build a real `child_config` and compare.
  - `test_respawn_of_same_call_attaches_to_existing_child`
  - `test_answer_claimed_elsewhere_is_used`
  - `test_expired_row_resolves_to_headless_default`
  - `test_mailbox_write_failure_denies_with_notice`
- Commit: `feat(subagents): child requests and runs are stored durably`.

### Task 2.5: Tool journal

**Files:** `graph/nodes.py`, `tools/bootstrap.py` and tool modules (tags), `tools/bootstrap.py` MCP ingest (capture `readOnlyHint`).

- `READ_ONLY_KEY = "ziro_read_only"`, set in tool metadata on: fs reads, rag and skill search, memory reads, web search and fetch, task list reads, `read_subagent`.
- MCP ingest copies `annotations.readOnlyHint` into the same key.
- `spawn_subagent` and `dispatch_subagents` are tagged `REATTACH_KEY = "ziro_reattach"`: a `started` entry re-runs them, and they attach through `record_for_call` (Task 2.4) instead of getting `CUT_OFF`.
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

### Task 2.6: Recovery on thread open, step budget, cleanup and stop

**Files:** `mailbox/recovery.py`, `runtime/runner.py` (on thread open), `ziro_cli/tui/app.py` (`/threads` switch calls the same), `subagents/orchestrator.py`, `memory/checkpointer.py`, `subagents/tool.py` (`kill_subagent`).

- `recover_thread` takes over only records whose lease has expired, matching `data_dir` and `user_id`:
  - answered and not applied: read the child's pending interrupts (`aget_state(child_config).interrupts`). If an interrupt's `request_id` equals the rows' `batch_request_id` and every call of that batch has an answer, resume once with `{"answers": {call_id: answer}, "request_id": batch_request_id}`. Otherwise mark the rows applied and post the child's current request;
  - pending: left for the front-end;
  - `running`: `ainvoke(None, child_config)`.
- Records are walked deepest first. Recovery drives a record only if `RunRegistry.claim(run_id)` succeeds; a parent resumed meanwhile whose spawn call re-runs then attaches (Task 2.4) instead of driving it a second time. A record a reattached spawn drives gets no notice.
- It rebuilds the child with `get_child_graph` from the record. The new ceiling verdict is intersected with `ceiling_rights`, so rights only narrow.
- The result goes to the record's `parent_thread` as a notice for that thread's next step: the root through `spawn_ctx.on_subagent_done`, a parent that is itself a child when that child resumes.
- A record whose profile is gone becomes `error`, its rows are cancelled, and the parent is notified.
- Step budget: `recursion_limit = policy.child_recursion_count_default - checkpoint.metadata["step"]`, floored at 1.
- `_drop_child_thread`, `adelete_thread(parent)` and the old-DB sweep skip a `paused` record's thread unless `delete_root` is running.
- `kill_subagent` calls `cancel_for_run`. `/stop` cancels the rows of foreground children it kills.
- Tests, subprocess-based:
  - `test_restart_while_paused_then_answer_notifies_parent`
  - `test_restart_mid_step_continues_without_rerunning_mutation`
  - `test_second_process_never_drives_live_children`
  - `test_recovered_plugin_agent_stays_toolless`
  - `test_parent_delete_removes_everything_in_order`
  - `test_recovery_only_for_opened_thread_and_workspace`
  - `test_crash_after_resume_before_applied_does_not_reuse_answer`
  - `test_same_host_restart_recovers_without_lease_wait`
  - `test_reattached_child_driven_and_reported_once`: a paused grandchild under a paused child; restart; the child's spawn re-runs and attaches; the grandchild runs once and its result arrives once, as the spawn's `ToolMessage`.
  - `test_batch_rows_resume_once_all_calls_answered`
- Commit: `feat(subagents): paused and crashed children recover when their thread opens`. Open the PR `feat(subagents): F45 phase 2`.

---

# Phase 3: restart-durable queue, SDK polling, typing badge (PR `feat/f45-p3-durable-queue`)

### Task 3.1: Queue rebuilt from rows

- `ApprovalQueue.restore(rows: list[MailboxRow]) -> None` re-adds children's pending rows in their original order (`depth`, `lineage` from the row's `child` label, `seq` from `created_at`), regrouped into one request per `batch_request_id`. The root re-asks its own prompts by resuming its turn. It is called by `recover_thread` (Task 2.6) when a thread opens. The TUI subscriber then opens the modal.
- Tests: `test_restart_with_two_pending_reopens_in_order`, `test_restored_answer_resumes_child`.

### Task 3.2: TUI typing badge

- When the queue becomes non-empty while the input has focus and is non-empty, show a footer badge "N requests (ctrl+r)" instead of opening the modal; `ctrl+r` opens it. With empty input, the modal opens at once.
- Tests (pilot): `test_badge_while_typing`, `test_ctrl_r_opens_modal`; Linux snapshot `test_request_badge`.

### Task 3.3: REPL and SDK

- REPL: requests restored after a restart are shown before the first prompt.
- SDK: `Agent.requests() -> list[MailboxRow]` and `Agent.answer(id: str, resp: InterruptResponse) -> bool` for hosts that poll; `on_interrupt` keeps receiving every request, labelled.
- Tests: `test_repl_shows_restored_requests_first`, `test_sdk_poll_and_answer`.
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
- Hook input carries `agent_id` and `agent_type`.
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
