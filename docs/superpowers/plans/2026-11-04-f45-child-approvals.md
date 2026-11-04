# F45 Child Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A subagent's approval request reaches the human through the root, survives a restart, and is answered by call id. Session grants and session hooks reach every agent of the session.

**Architecture:** Six PRs, one per spec phase, each shippable alone and merged in order:
- Phase 0 finishes the tool-round work #258 started: approvals move to their own `tool_gate` node, so a resume never re-gates.
- Phase 1 has the waiting spawn tool ask the human directly through an `ask_human` function in the turn config (no interrupt crosses the parent's graph), and adds session grants.
- Phase 2 backs those requests with a durable mailbox, spawn records, fenced leases, a tool journal and recovery.
- Phase 3 handles requests between turns and from background children.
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
- Branches: `feat/f45-p0-approval-node`, `feat/f45-p1-child-asks`, `feat/f45-p2-mailbox`, `feat/f45-p3-between-turns`, `feat/f45-p4-child-files`, `feat/f45-p5-compiled`. Each branches off master after the previous one merges.

## Review Focus

1. **Several dispatched children asking at once in the TUI.** `dispatch_subagents` runs children concurrently; their prompts must appear one at a time and each answer must reach its own child. Test: Task 1.1 `test_concurrent_asks_are_serialized`, plus Task 1.2 `test_dispatched_children_ask_one_at_a_time`.
2. **`/stop` while a child's prompt is open.** The prompt closes, the child is killed, and no child thread or prompt is left. Test: Task 1.2 `test_stop_while_asking_leaves_no_child_thread`, Task 1.1 `test_cancelled_approval_closes_modal`.
3. **A user who answers slowly.** A child waiting for an answer must not hit `timeout_s` and be escalated or cancelled. Test: Task 1.2 `test_waiting_does_not_count_toward_timeout`.
4. **Another agent granting while the root is paused.** It must not change what the paused round runs. Test: Task 0.2 `test_grant_written_while_paused_does_not_change_what_runs`.
5. **A quick restart on the same machine (phase 2).** The child is recovered without waiting out the 30 s lease. Test: Task 2.6 `test_same_host_restart_recovers_without_lease_wait`.

---

# Phase 0: approval node, batched asks, `sync` (PR `feat/f45-p0-approval-node`)

#258 already did these: a gate pass and run pass inside one node, grants saved after the round runs, the `call_id` echo through `resume_value`, and the git recheck. Keep `tests/test_permission_round_asks.py` green throughout.

### Task 0.1: Batched permission interrupt, split by the drivers

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/interrupts.py`
- Modify: the resume loops in `runtime/runner.py` (`run_turn`), `queue/worker.py` and `ziro_cli/main.py` (REPL)
- Test: `tests/test_interrupt_batch.py`

**Interfaces:**
- Produces, in `ziro.graph.interrupts`:
  - `permissions_request(asks: list[dict[str, Any]]) -> InterruptRequest`. Each ask is `{"call_id", "tool", "args", "reason", "options"}`.
    - The payload is `{"calls": asks, "call_ids": [...]}`.
    - With one ask, the payload also carries `tool`, `args` and `call_id`, and `reason`/`options` come from the ask.
    - With more than one: `reason=f"Approve {n} tool calls"`, `options=["allow", "allow_session", "allow_always", "deny"]`, `default_action="deny"`.
  - `request_permissions(asks) -> dict[str, InterruptResponse]`, keyed by `call_id`.
    - It calls `raise_interrupt(permissions_request(asks))` and reads `resp.payload["answers"]`.
    - With no `answers` key (an old single-call driver), the response maps to the single ask, using #258's mismatch rule.
    - An unanswered call becomes `InterruptResponse(action="deny", source="auto_deny")`. Answers for unknown ids are ignored.
  - `split_request(req: InterruptRequest) -> list[InterruptRequest]`.
    - A batch becomes single-call requests, each copying the batch's `child` label if present.
    - Any other request comes back as `[req]`.
  - `async answer_request(req, render) -> dict[str, Any]`, the resume value.
    - `render` returns `InterruptResponse` or an awaitable of one.
    - For a batch: `{"action": first action, "payload": {"answers": {call_id: dump}}, "source": first source}`.
    - Otherwise: `resume_value(req, resp)`.
  - `CURRENT_CALL: ContextVar[str | None]`. `raise_interrupt` adds `payload["call_ids"] = [CURRENT_CALL.get()]` when the payload has no `call_ids` and the var is set.
- Drivers replace `resume_value(req, resp)` with `await answer_request(req, renderer)`. They log one `interrupt_log` entry per answered call.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_batch_into_single_requests():
    parts = split_request(permissions_request([ask("c1", "a"), ask("c2", "b")]))
    assert [p.payload["call_id"] for p in parts] == ["c1", "c2"]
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

async def test_headless_default_applies_per_call(monkeypatch):
    monkeypatch.setenv("CHAT_ONCE_INTERRUPT_DEFAULT", "allow")
    value = await answer_request(permissions_request([ask("c1", "a"), ask("c2", "b")]), render_non_interactive)
    assert {a["action"] for a in value["payload"]["answers"].values()} == {"allow"}

def test_raise_interrupt_stamps_current_call(monkeypatch):
    seen = {}
    monkeypatch.setattr(interrupts, "interrupt", lambda v: seen.setdefault("v", v) and {"action": "x"})
    token = CURRENT_CALL.set("c9")
    try:
        raise_interrupt(InterruptRequest(kind=InterruptKind.HANDOFF, reason="r"))
    finally:
        CURRENT_CALL.reset(token)
    assert seen["v"]["payload"]["call_ids"] == ["c9"]
```

- [ ] **Step 2: Run** `uv run pytest tests/test_interrupt_batch.py -q -p no:xdist`. Expected: ImportError.
- [ ] **Step 3: Implement** the functions and update the drivers.
- [ ] **Step 4: Run** the new tests plus `tests/test_interrupts.py tests/test_runner.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(interrupts): batched permission requests, answered per call id`.

### Task 0.2: Separate `tool_gate` and `tools` nodes

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py`. Split `make_dynamic_tool_node` into `make_tool_gate_node(...)` and `make_dynamic_tool_node(...)`, with the same build arguments.
- Modify: `packages/ziro-core/src/ziro/graph/state.py` (`AgentState.round_decisions: dict`, replace-on-write)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py`. Every edge into `tools` now goes to `tool_gate`; add `tool_gate -> tools`. `tools` routes through `_route_after_tools`, whose two edge maps both gain `"tools"` (Task 0.3).
- Test: `tests/test_permission_round_asks.py` (extend), `tests/test_tool_gate_node.py`

**Interfaces:**
- `tool_gate` writes `round_decisions` exactly as in spec 4.1. It also returns the error `ToolMessage`s for denied and refused calls, saves durable grants and the `tool_permissions` update at its end, and records `notices`.
- Asks go through `request_permissions` (Task 0.1): one batch after the F06 and `permission_request` steps, then one batch for plugin `hitl` asks after `pre_tool`.
- `tools` reads `round_decisions` and runs only calls that have `run: True` and no `ToolMessage` after the latest AIMessage. It invokes with the stored args, inside `CURRENT_CALL.set(call_id)`. It never calls `_f06_verdict`. The git recheck from #258 moves here.
- If `round_decisions["ai_message_id"]` is not the latest AIMessage's id, `tools` answers every call with an error `ToolMessage`: "Tool call was not approved in this round; call it again." This is fail-closed and should never happen.
- "Answered" is computed only over messages after the latest AIMessage (M2).

- [ ] **Step 1: Write the failing tests**

```python
def test_two_asks_in_one_round_raise_one_interrupt():
    graph, _, _ = _setup(PermissionPolicy(ask=["custom:*"]))
    out = asyncio.run(_first_pause(graph))
    assert len(out["__interrupt__"]) == 1
    assert out["__interrupt__"][0].value["payload"]["call_ids"] == ["c1", "c2"]

def test_grant_written_while_paused_does_not_change_what_runs():
    # deploy approved once; confirm pauses in tools; another agent grants wipe meanwhile
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:*"]), pausing=True)
    asyncio.run(_drive(graph, ["allow", "yes"], between_second=lambda: save_session_grant(store, "t", "custom:deploy", "x")))
    assert ran == ["deploy", "confirm:yes"]

def test_grant_does_not_shift_an_answer_given_inside_a_tool():   # existing, tightened
    ...
    assert ran == ["deploy", "confirm:yes, go ahead"]
```

  `save_session_grant` comes from Task 1.3. Until then, write a durable grant in this test instead, and switch it to the session grant in Task 1.3.
- [ ] **Step 2: Run** the files. Expected: FAIL (two interrupts; `deploy` runs twice).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_permission_round_asks.py tests/test_tool_gate_node.py tests/test_permissions.py tests/test_git_guard.py tests/test_hooks_lifecycle_sites.py tests/test_plugin_shell_blocks.py tests/test_lsp_permission_gate.py tests/test_context_graph.py`. Expected: PASS. Tests that call `make_dynamic_tool_node` directly with a policy now need the gate node first: add a `_gate_then_run(policy, registry, store, state, config)` helper to `tests/test_permissions.py` and use it in place of `_make_node(...)(...)`.
- [ ] **Step 5: Commit** `fix(graph): decide approvals in their own node so a resume never re-gates`.

### Task 0.3: Pausing tools come first in their pass

**Files:**
- Modify: `clarify/tools.py`, `handoff/tools.py`, `modes/tools.py` (tag the tools)
- Modify: `graph/nodes.py` (`tools` pass prefix rule; media and `PostToolBatch` only on the final pass)
- Modify: `graph/graph.py` (`_route_after_tools` returns `"tools"` while calls remain)
- Test: `tests/test_interrupting_tools_round.py`

**Interfaces:**
- `INTERRUPTS_KEY = "ziro_interrupts"` in `ziro.graph.nodes`. A tool is interrupting when `(tool.metadata or {}).get(INTERRUPTS_KEY) is True`.
- Prefix rule (spec 4.1): of the calls still to run, a pass handles them up to (not including) the first interrupting call after position 0.
- `_route_after_tools`: the hook-block `END` check stays first. It returns `"tools"` while the latest AIMessage has a call with no `ToolMessage` after it, otherwise `"agent"` (or its `otherwise`).
- The media follow-up `HumanMessage` and `PostToolBatch` run only on the pass that leaves no call unanswered. `PostToolBatch` gets records for every call of the round, read from state messages plus this pass.

- [ ] **Step 1: Write the failing tests**
  - `test_call_before_interrupting_tool_runs_once`: round `probe`, `ask_user_question`, `probe`; `ran == ["probe#1", "probe#3"]`.
  - `test_post_tool_batch_fires_once_with_all_records`
  - `test_media_message_after_all_tool_messages`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_clarify.py tests/test_hooks_lifecycle_sites.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(graph): a tool that pauses no longer re-runs earlier calls of its round`.

### Task 0.4: `sync` durability

**Files:**
- Modify: `runtime/runner.py` (every root-graph `astream`/`ainvoke` in `TurnRunner`), `queue/worker.py`, `ziro_cli/main.py`
- Modify: `subagents/orchestrator.py` (child `durability`: `"sync"` when a checkpointer exists, else `None`)
- Modify: `AGENTS.md` (the children-run-`exit` line)
- Test: `tests/test_sync_durability.py`

- [ ] **Step 1: Write the failing test.** `test_root_crash_keeps_user_message` runs a subprocess with the real graph, a `RetainingSqliteSaver` on a tmp DB, and a tool calling `os._exit(1)`. Relaunch and assert that `(await graph.aget_state(cfg)).values["messages"][0].content == "go"`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it plus `tests/test_checkpoint_retention.py tests/test_background_subagents.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(runtime): save every step so a crash mid-turn keeps the turn`. Open the PR (title `fix(permissions): F45 phase 0`).

---

# Phase 1: a child's request is asked directly, session grants (PR `feat/f45-p1-child-asks`)

### Task 1.1: `ask_human` in the turn config

**Files:**
- Modify: `runtime/runner.py` (`run_turn` sets it), `queue/worker.py`, `ziro_cli/main.py`, `agent.py` (SDK), `ziro_cli/tui/app.py` (`_approve` closes its modal when the awaiting future is cancelled)
- Create: `packages/ziro-core/src/ziro/graph/ask.py`
- Test: `tests/test_ask_human.py`

**Interfaces:**
- Produces, in `ziro.graph.ask`:
  - `AskHuman = Callable[[InterruptRequest], Awaitable[InterruptResponse]]`
  - `make_ask_human(render: Callable[[InterruptRequest], InterruptResponse | Awaitable[InterruptResponse]]) -> AskHuman`. It serializes calls with one `asyncio.Lock`, runs a sync `render` via `asyncio.to_thread`, and propagates cancellation to an awaitable render.
  - `ASK_HUMAN_KEY = "ask_human"`, the `configurable` key. It is a live object, never stored.
- `run_turn` builds one `AskHuman` per `TurnRunner` from its `renderer`, and puts it in the turn config. The queue worker and headless runs use `render_non_interactive`, so children of headless runs get the default.

- [ ] **Step 1: Write the failing tests:**
  - `test_concurrent_asks_are_serialized`: two tasks; render records enter and exit with no overlap.
  - `test_sync_render_runs_off_loop`
  - `test_cancel_propagates_to_render`
  - `test_run_turn_puts_ask_human_in_config`
  - TUI pilot `test_cancelled_approval_closes_modal`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_tui.py tests/test_runner.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(runtime): a turn carries its ask-the-human function`.

### Task 1.2: `run_subagent` asks through `ask_human`

**Files:**
- Modify: `subagents/orchestrator.py` (`run_subagent`; `child_config` passes `ask_human` and `session_id` through; the `SubagentStop` continuation uses the same loop), `subagents/models.py` (`SpawnPolicy.max_child_requests: int = 50`), `subagents/tool.py` (the foreground timer excludes waiting; escalation clears `ask_human`)
- Test: `tests/test_subagent_asks.py`

**Interfaces:**
- Consumes: `split_request`, `answer_request` (Task 0.1); `ASK_HUMAN_KEY` (Task 1.1).
- Produces:
  - `label_request(req: InterruptRequest, agent_id: str, run_id: str, depth: int) -> InterruptRequest`, in `orchestrator.py`.
    - `reason=f"[{agent_id}, depth {depth}] {req.reason}"`.
    - `payload["child"] = {"agent_id", "run_id", "depth"}`, kept if already present (a grandchild).
  - `async _drive_child(child_graph, child_input, child_config, *, ask: AskHuman | None, label: Callable[[InterruptRequest], InterruptRequest], limit: int, waiting: _WaitClock) -> tuple[dict, list[str]]`. It returns the final state and the notes for automatically answered requests. The loop:

```python
final = await child_graph.ainvoke(child_input, child_config, durability=durability)
asked = 0
while (ints := final.get("__interrupt__")):
    resume = {}
    for intr in ints:
        req = label(InterruptRequest(**intr.value))
        def render(r):
            nonlocal asked
            asked += 1
            if ask is None or asked > limit:
                resp = render_non_interactive(r) if asked <= limit else InterruptResponse(action="deny", source="policy")
                notes.append(resp.action); return resp
            return waiting.timed(ask(r))          # pauses the spawn timer while awaited
        resume[intr.id] = await answer_request(req, render)
    final = await child_graph.ainvoke(Command(resume=resume), child_config, durability=durability)
```

  - `_WaitClock`: a small class with `waited: float` and `async timed(aw)`, which adds the awaited time. The foreground spawn tool's timeout loop extends its deadline by `waited`.
  - Result summary suffix when `notes` is non-empty: `"\n[An approval request from this subagent was answered automatically with '<action>'; no one was asked.]"`, once per distinct action.
- A pause never fails over or drops the thread before the child finishes.
- On escalation to background (`bg.detached = True`), set `bg.ask = None`; `_drive_child` reads `ask` through the handle on each request.

- [ ] **Step 1: Write the failing tests** (real `run_subagent`, scripted child with `ask=["custom:*"]`):
  - `test_child_ask_reaches_ask_human_labelled`: reason starts `[tester, depth 1]`; after `allow` the tool ran once; status `completed`.
  - `test_deny_keeps_child_running`
  - `test_no_ask_human_gets_default_and_says_so`
  - `test_grandchild_request_keeps_inner_label`
  - `test_waiting_does_not_count_toward_timeout`: `timeout_s=0.5`, ask_human sleeps 1 s, child completes.
  - `test_escalated_child_stops_asking`
  - `test_request_limit_denies_after_max`: limit 2, third request denied.
  - `test_stop_while_asking_leaves_no_child_thread`: cancel the spawn; ask_human sees `CancelledError`; checkpointer has no `::sub::` thread.
  - `test_pause_does_not_fail_over`
  - `test_dispatched_children_ask_one_at_a_time`
  - `test_subagent_stop_continuation_can_ask`
- [ ] **Step 2: Run.** Expected: FAIL (today: `completed` with partial text, tool never ran).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_background_subagents.py tests/test_background_routing.py tests/test_child_graph_bound_tools.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(subagents): a child's approval request is asked instead of lost`.

### Task 1.3: Session grants

**Files:**
- Modify: `permissions/store.py`, `permissions/policy.py` (`check_permission` gains `session_grants: set[str] = frozenset()` after deny rules), `permissions/gate.py` / `graph/nodes.py` `_f06_verdict` (pass session grants; `tool_gate` saves them), `permissions/models.py` (option `allow_session`), `graph/interrupts.py` (`request_permission` default options add `allow_session`), `subagents/ceiling.py` caller in `orchestrator.py:681` (thread_grants union session grants), `permissions/hook.py:38`, `memory/checkpointer.py` (`delete_thread` clears them), `ziro_cli/tui/modals.py` (button label "Allow for this session, all agents"), `render_interactive` (accept `allow_session`)
- Test: `tests/test_session_grants.py`

**Interfaces:**
- Produces, in `ziro.permissions.store`:
  - `session_of(configurable: Mapping[str, Any]) -> str`, which returns `configurable.get("session_id") or configurable.get("root_thread_id") or configurable["thread_id"]`
  - `load_session_grants(store, session_id) -> set[str]`. A failed load returns `set()`.
  - `save_session_grant(store, session_id, grant_key, granted_by) -> None`
  - `clear_session_grants(store, session_id) -> None`
- `run_subagent` adds `"session_id": session_of(cfg)` to `child_config`.
- Write rule: only `resp.action == "allow_session"` with `resp.source == "human"`, and never for destructive git. `resolve_parent_rights` is unchanged.

- [ ] **Step 1: Write the failing tests:**
  - `test_child_allow_session_lifts_root_and_sibling_ask`
  - `test_plain_allow_from_child_does_not_reach_root`
  - `test_headless_default_never_writes_session_grant`
  - `test_deny_rule_beats_session_grant`: a child policy with `deny=["custom:wipe"]` and a session grant for `custom:wipe`; the call is denied.
  - `test_session_grant_not_in_parent_rights`: `resolve_parent_rights` excludes it.
  - `test_ceiling_reads_session_grant`
  - `test_child_allow_always_stays_with_child`
  - `test_session_grants_cleared_with_root_thread`
  - `test_destructive_git_never_session_granted`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permissions.py tests/test_permission_round_asks.py tests/test_git_guard.py tests/test_tui.py`, and regenerate the approval modal snapshot on Linux (`tests/test_tui_snapshots.py --snapshot-update -k approval`). Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): "allow for this session, all agents"`. Open the PR `feat(subagents): F45 phase 1`.

---

# Phase 2: durable mailbox, spawn records, recovery (PR `feat/f45-p2-mailbox`)

New package `packages/ziro-core/src/ziro/mailbox/`:

| File | Responsibility |
|---|---|
| `models.py` | `MailboxRow`, `SpawnRecord`, `JournalEntry` (pydantic, fields exactly the spec 6.1 columns); `Kind = Literal["permission", "question", "handoff", "plan_approval", "shutdown", "message", "idle"]`; `LIVE_KEYS = frozenset({"lsp_manager", "skill_library", "event_channel", "ask_human", "mailbox"})` |
| `store.py` | `MailboxStore` protocol, plus `open_mailbox(checkpointer) -> MailboxStore` picking SQLite or Postgres |
| `sqlite.py` | `SqliteMailbox`: own aiosqlite connection to `checkpoints.db`, WAL, `busy_timeout=5000`, schema from spec 6.1 |
| `postgres.py` | `PostgresMailbox` plus migration `0001_mailbox.sql` |
| `lease.py` | `owner_id() -> str` (host, pid, boot id); `LeaseKeeper` (heartbeat 10 s, lease 30 s) |
| `rules.py` | `may_answer(kind: Kind, answerer: Literal["human", "headless", "timeout", "agent"]) -> bool` |
| `recovery.py` | `async recover_thread(root_thread: str, ctx: SpawnContext) -> list[str]` (run ids resumed) |

### Task 2.1: Mailbox store (SQLite)

**Interfaces:**
- Produces the `MailboxStore` protocol, all async:
  - `post(row: MailboxRow) -> str`
  - `claim_answer(id: str, answer: dict, answered_by: str) -> bool` (`UPDATE ... WHERE status='pending'`, row-count check)
  - `wait(id: str, timeout: float | None) -> MailboxRow`
  - `pending(root_thread: str, surface: str = "queue") -> list[MailboxRow]`
  - `set_surface(id: str, surface: Literal["inline", "queue"]) -> None`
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

- `LeaseKeeper(store, owner).hold(run_id)` and `.release(run_id)`. A background task renews `lease_until = now + 30` every 10 s.
- Takeover is `UPDATE spawn_record SET owner=?, lease_until=? WHERE run_id=? AND (lease_until < now OR owner=?)`. The last case is passed only when `owner_is_dead(owner)` holds: same host and boot id, and `os.kill(pid, 0)` raises `ProcessLookupError`.
- When `recover_thread` skips a live lease, it schedules one retry at `lease_until + 1 s` with `loop.call_at`.
- `rules.may_answer`: `permission`, `question`, `handoff` and `plan_approval` accept only `human`, `headless` and `timeout`; `shutdown`, `message` and `idle` reject everything until F59.
- `SpawnPolicy.request_timeout_s: float = 1800`. An untrusted project may only lower it, enforced where the policy loads.
- Tests: `test_second_owner_cannot_take_live_record`, `test_takeover_after_lease_expiry`, `test_takeover_when_owner_pid_dead_same_host`, `test_fenced_write_rejected_after_takeover`, `test_agent_cannot_answer_permission`, `test_untrusted_project_cannot_raise_request_timeout`.
- Commit: `feat(mailbox): ownership leases and answer rules`.

### Task 2.4: Spawn records and mailbox-backed child requests

**Files:** `subagents/orchestrator.py` (`run_subagent`, `_drive_child`), `subagents/tool.py`, `subagents/models.py`.

- Before starting, the spawn tool calls `record_for_call(parent_thread, ai_message_id, position)`. If a record exists and is not `done`, it attaches to that child (waits for it, through recovery) instead of starting a second one.
- `run_subagent` writes a `SpawnRecord` before the first `ainvoke`: `configurable = {k: v for k, v in child_config["configurable"].items() if k not in LIVE_KEYS}`, `ceiling_rights` = the rights the child was built with, and the parent call key. `status` moves `running`, then `paused`, then `done`/`error`, all fenced.
- In `_drive_child`, each split request is first posted as a `MailboxRow` (`call_ids`, `child_thread`, `interrupt_id`, `expires_at = now + request_timeout_s`), with a `notification` hook fired from the root's runner. Then:
  - With `ask_human`: `set_surface(id, "inline")`, await `ask_human`, then `claim_answer`. If the claim fails, the row was answered elsewhere; use the row's answer.
  - Without it: `wait` on the row. Until phase 3 merges, rows without a front-end are answered at once with the headless default (`_DEFERRED_UI = True`, removed in Task 3.1).
- A failing `post` resolves that request to deny, adding the notice "An approval request from this subagent could not be stored and was denied."
- Expiry: a task on the graph loop calls `expire_due` every 30 s and resolves rows with the headless default, `answered_by="timeout"`.
- Tests:
  - `test_paused_row_written_with_call_ids_and_interrupt_id`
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
- Commit: `feat(graph): a crashed round never re-runs a call that may have taken effect`.

### Task 2.6: Recovery on thread open, step budget, cleanup and stop

**Files:** `mailbox/recovery.py`, `runtime/runner.py` (on thread open), `ziro_cli/tui/app.py` (`/threads` switch calls the same), `subagents/orchestrator.py`, `memory/checkpointer.py`, `subagents/tool.py` (`kill_subagent`).

- `recover_thread` takes over only records whose lease has expired, matching `data_dir` and `user_id`:
  - answered and not applied: read the child's pending interrupts (`aget_state(child_config).interrupts`). If their `call_ids` equal the row's, resume with the answer. Otherwise mark the row applied and post the child's current request;
  - pending: left for the front-end;
  - `running`: `ainvoke(None, child_config)`.
- It rebuilds the child with `get_child_graph` from the record. The new ceiling verdict is intersected with `ceiling_rights`, so rights only narrow.
- The result goes to the parent through `spawn_ctx.on_subagent_done`.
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
- Commit: `feat(subagents): paused and crashed children recover when their thread opens`. Open the PR `feat(subagents): F45 phase 2`.

---

# Phase 3: between-turn and background requests (PR `feat/f45-p3-between-turns`)

### Task 3.1: Engine consumer API

- `TurnRunner.pending_requests() -> list[MailboxRow]` and `TurnRunner.answer(row_id: str, resp: InterruptResponse) -> bool`. They claim via `may_answer("human")`; access from the TUI goes through `run_coroutine_threadsafe` onto the graph loop.
- `on_mailbox_request: Callable[[MailboxRow], None] | None` on `SpawnContext`, called when a row is posted.
- Remove `_DEFERRED_UI`.
- `pending_requests` lists only `surface="queue"` rows, so an inline prompt is never shown twice.
- Tests: `test_pending_lists_background_child_request`, `test_answer_resumes_child`, `test_inline_request_not_in_pending`.

### Task 3.2: TUI

**Files:** `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`.

- A `MailboxRequest(Message)` is posted from `on_mailbox_request` via `call_from_thread`.
- A request queue shows one modal at a time, from a `@work` worker (F12). The modal title names the child and depth.
- A footer badge `"N requests (ctrl+r)"` is shown while a request is queued and the user is typing, so a modal never steals focus mid-typing.
- `_close_approval_modal` auto-denies only root requests.
- Tests (pilot):
  - `test_request_between_turns_opens_modal`
  - `test_two_requests_queue`
  - `test_stop_leaves_background_request_open`
  - `test_deny_keeps_child_running`
  - one Linux snapshot `test_child_request_modal`.

### Task 3.3: REPL and SDK

- REPL: before reading input, show `pending_requests()` and prompt for each through `render_interactive`.
- SDK: `Agent(on_interrupt=...)` also receives child requests (labelled); `Agent.requests() -> list[MailboxRow]` and `Agent.answer(id, resp) -> bool`.
- Tests: `test_repl_shows_pending_before_prompt`, `test_sdk_handler_gets_child_request`, `test_sdk_poll_and_answer`.
- Commit each task separately. Open the PR `feat(tui): F45 phase 3`, then run a live check on one provider: a child asks, approve in the TUI, restart while paused, answer after relaunch.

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
