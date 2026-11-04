# F45 Child Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A subagent's approval request reaches the human through the root, survives a restart, and is answered by call id. Session grants and session hooks reach every agent of the session.

**Architecture:** Six PRs, one per spec phase, each shippable alone and merged in order:
- Phase 0 finishes the tool-round work #258 started.
- Phase 1 forwards a foreground child's request through the spawn tool's own interrupt, and adds session grants.
- Phase 2 replaces in-memory forwarding with a durable mailbox, spawn records, leases, a tool journal and recovery.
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
- Branches: `feat/f45-p0-batched-asks`, `feat/f45-p1-forwarding`, `feat/f45-p2-mailbox`, `feat/f45-p3-between-turns`, `feat/f45-p4-child-files`, `feat/f45-p5-compiled`. Each branches off master after the previous one merges.

## Review Focus

1. **Parallel dispatch and skill-fork children asking in an interactive session.** Phase 1 forwards only `spawn_subagent` foreground children. A child under `dispatch_subagents` gets the headless default, and its result must say so. Test: Task 1.2 `test_dispatch_child_ask_gets_default_and_says_so`.
2. **A restart while a forwarded prompt is open (phase 1).** On resume, the spawn tool must not start the child again. Test: Task 1.2 `test_forward_lost_on_restart_does_not_respawn`.
3. **Grandchild requests.** A depth-2 request passes through two spawn tools and keeps the innermost child label. Test: Task 1.2 `test_grandchild_request_keeps_inner_label`.
4. **`/stop` while a child's prompt is open.** The TUI auto-denies, the child gets a deny and finishes, and no registry entry is left behind. Test: Task 1.2 `test_deny_after_stop_clears_forward_entry`.
5. **A session grant for a tool the ceiling withholds.** It never adds the tool to a child's registry. Test: Task 1.3 `test_session_grant_does_not_lift_ceiling`.

---

# Phase 0: batched asks, interrupting tools, `sync` (PR `feat/f45-p0-batched-asks`)

#258 already did the gate pass and run pass, saving grants after every answer, the `call_id` echo through `resume_value`, and the git recheck. Tests in `tests/test_permission_round_asks.py` stay green throughout.

### Task 0.1: Batched permission interrupt and driver splitting

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/interrupts.py`
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (resume loop near `MAX_INTERRUPT_ROUNDS`), `packages/ziro-core/src/ziro/queue/worker.py` (resume loop), `packages/ziro-cli/src/ziro_cli/main.py` (REPL resume loop)
- Test: `tests/test_interrupt_batch.py`

**Interfaces:**
- Produces, in `ziro.graph.interrupts`:
  - `request_permissions(asks: list[dict[str, Any]]) -> dict[str, InterruptResponse]`. Each ask is `{"call_id", "tool", "args", "reason", "options"}`; the result is keyed by `call_id`.
  - `split_request(req: InterruptRequest) -> list[InterruptRequest]`
  - `async answer_request(req: InterruptRequest, render: Callable[[InterruptRequest], InterruptResponse | Awaitable[InterruptResponse]]) -> dict[str, Any]`. It returns the resume value.
- Payload decision:
  - One interrupt, `kind=TOOL_PERMISSION`, `payload={"calls": asks}`.
  - With exactly one ask, the payload also carries that ask's `tool`, `args` and `call_id` at the top level, and `reason`/`options` come from the ask. With more than one, `reason=f"Approve {n} tool calls"`, `options=["allow", "deny"]`, `default_action="deny"`.
- Resume value: `InterruptResponse(action=<first answer's action>, payload={"answers": {call_id: InterruptResponse.model_dump()}})`.
- `request_permissions` reads `payload["answers"]` when present. Otherwise (an old single-call driver) it maps the single ask to the response, applying the `call_id` mismatch rule from #258. A call with no answer becomes `InterruptResponse(action="deny", source="auto_deny")`.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_batch_into_single_requests():
    req = build_batch([ask("c1", "custom:deploy"), ask("c2", "custom:wipe")])
    parts = split_request(req)
    assert [p.payload["call_id"] for p in parts] == ["c1", "c2"]
    assert all("calls" not in p.payload for p in parts)

def test_single_call_request_keeps_top_level_shape():
    req = build_batch([ask("c1", "custom:deploy")])
    assert req.payload["tool"] == "custom:deploy" and req.payload["call_id"] == "c1"

async def test_answer_request_keys_answers_by_call_id():
    req = build_batch([ask("c1", "a"), ask("c2", "b")])
    answers = iter(["allow_always", "deny"])
    value = await answer_request(req, lambda r: InterruptResponse(action=next(answers)))
    assert value["payload"]["answers"]["c1"]["action"] == "allow_always"
    assert value["payload"]["answers"]["c2"]["action"] == "deny"

async def test_headless_default_applies_per_call(monkeypatch):
    monkeypatch.setenv("CHAT_ONCE_INTERRUPT_DEFAULT", "allow")
    value = await answer_request(build_batch([ask("c1", "a"), ask("c2", "b")]), render_non_interactive)
    assert {a["action"] for a in value["payload"]["answers"].values()} == {"allow"}
```

`build_batch` is a test helper that calls the request builder `request_permissions` uses internally. Expose it as `_permissions_request(asks) -> InterruptRequest`.

- [ ] **Step 2: Run** `uv run pytest tests/test_interrupt_batch.py -q -p no:xdist`. Expected: ImportError.
- [ ] **Step 3: Implement** the three functions. Replace `resume_map[intr.id] = resume_value(req, resp)` in the three drivers with `resume_map[intr.id] = await answer_request(req, renderer)`, and keep `interrupt_log` entries one per answered call. Front-ends (TUI `_approve`, `render_interactive`, SDK `on_interrupt`) stay unchanged and still see one call per prompt. This deliberately departs from spec 4.2, where front-ends loop; splitting in the driver is equivalent and touches no UI.
- [ ] **Step 4: Run** the new tests plus `tests/test_interrupts.py tests/test_runner.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(interrupts): one permission interrupt per round, answered per call id`.

### Task 0.2: Tool node asks once per round

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`make_dynamic_tool_node` gate pass)
- Test: `tests/test_permission_round_asks.py` (extend)

**Interfaces:**
- Consumes: `request_permissions` (Task 0.1).
- Gate-pass order, fixed:
  - **A.** Per call: name checks, F06 verdict, `permission_request` hook. An `ask` call is recorded as pending, with `shown` args, git summary and `grant_key`; nothing is asked yet.
  - **B.** If anything is pending, one `request_permissions(pending)`.
  - **C.** Apply answers in call order: deny messages, and grants collected (durable and thread, as #258 does).
  - **D.** Per surviving call: the `pre_tool` hook. A plugin `hitl` ask is collected.
  - **E.** If any were collected, one more `request_permissions` with `options=["allow", "deny"]`.
  - **F.** Save grants. Then the run pass.
- The old per-call `request_permission` calls in the node are removed. `request_permission` stays exported for other callers.

- [ ] **Step 1: Write the failing tests**

```python
def test_two_asks_in_one_round_raise_one_interrupt():
    graph, _, _ = _setup(PermissionPolicy(ask=["custom:*"]))
    out = asyncio.run(_first_pause(graph))
    assert len(out["__interrupt__"]) == 1
    assert [c["call_id"] for c in out["__interrupt__"][0].value["payload"]["calls"]] == ["c1", "c2"]

def test_batched_answers_apply_per_call():
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:*"]))
    asyncio.run(_answer_batch(graph, {"c1": "allow_always", "c2": "deny"}))
    assert ran == ["deploy"] and load_durable_grants(store, "u", "p") == {"custom:deploy"}
```

Add `_first_pause` and `_answer_batch` helpers beside `_drive`. Update `_drive` to resume through `answer_request`, so the three #258 tests keep passing unchanged in intent.

- [ ] **Step 2: Run** the file. Expected: the two new tests FAIL (two interrupts).
- [ ] **Step 3: Implement** steps A to F.
- [ ] **Step 4: Run** `tests/test_permission_round_asks.py tests/test_permissions.py tests/test_git_guard.py tests/test_hooks_lifecycle_sites.py tests/test_plugin_shell_blocks.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): ask every approval of a tool round in one prompt`.

### Task 0.3: Interrupting tools end the round early

**Files:**
- Modify: `packages/ziro-core/src/ziro/clarify/tools.py`, `handoff/tools.py`, `modes/tools.py` (tag tools)
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (which calls a node run handles)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (`_route_after_tools`, edge map at the `tools` conditional edge)
- Test: `tests/test_interrupting_tools_round.py`

**Interfaces:**
- Produces:
  - `INTERRUPTS_KEY = "ziro_interrupts"` in `ziro.graph.nodes`. A tool is interrupting when `(tool.metadata or {}).get(INTERRUPTS_KEY) is True`.
  - `ask_user_question`, `request_handoff` and `exit_plan_mode` set it. Phase 1 sets it on `spawn_subagent`.
- Rule: let `calls` be the unanswered calls of the last AIMessage, in order.
  - A node run handles `calls[:k]`, where `k` is the index of the first interrupting call after position 0. If none, it handles all of them.
  - So an interrupting call is always the first call its node run handles, and no call before it re-runs when its interrupt resumes.
- `_route_after_tools` returns `"tools"` when the latest AIMessage still has a call with no `ToolMessage`. The hook-block `END` check stays first.

- [ ] **Step 1: Write the failing test**

```python
def test_call_before_interrupting_tool_runs_once():
    # round: run_probe (allowed, records), ask_user_question (interrupts), run_probe again
    graph, ran = _setup_round(["probe", "ask_user_question", "probe"])
    asyncio.run(_drive_answering(graph, answers=[{"answers": {"q": "yes"}}]))
    assert ran == ["probe#1", "probe#3"]
```

- [ ] **Step 2: Run** it. Expected: FAIL (`probe#1` twice).
- [ ] **Step 3: Implement** the tag, the prefix rule and the route.
- [ ] **Step 4: Run** it plus `tests/test_clarify.py tests/test_context_graph.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(graph): a tool that pauses no longer re-runs earlier calls of its round`.

### Task 0.4: `sync` durability

**Files:**
- Modify: `runtime/runner.py` (`TurnRunner._invoke`, every `astream`/`ainvoke` on the root graph), `queue/worker.py` (`graph.ainvoke`), `ziro_cli/main.py` (REPL invoke), `subagents/orchestrator.py` (child `durability`: `"sync"` when a checkpointer exists, else `None`)
- Modify: `AGENTS.md` (the line saying children run `durability="exit"`)
- Test: `tests/test_sync_durability.py`

- [ ] **Step 1: Write the failing test.** `test_root_crash_keeps_user_message` launches a subprocess that builds the real graph with `RetainingSqliteSaver` on a tmp DB, and a tool that calls `os._exit(1)`. Relaunch, then assert that `graph.aget_state(cfg).values["messages"][0].content == "go"`.
- [ ] **Step 2: Run** it. Expected: FAIL (empty state).
- [ ] **Step 3: Implement** `durability="sync"` at each site.
- [ ] **Step 4: Run** it plus `tests/test_checkpoint_retention.py tests/test_background_subagents.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(runtime): save every step so a crash mid-turn keeps the turn`. Open the PR (title `feat(permissions): F45 phase 0`), link it, and call watch when asked.

---

# Phase 1: foreground forwarding and session grants (PR `feat/f45-p1-forwarding`)

### Task 1.1: `run_subagent` returns a paused result instead of losing the request

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` (`Status` adds `"paused"`; `SubagentRunResult.pending: list[dict[str, Any]] = []`)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`
- Test: `tests/test_subagent_pause.py`

**Interfaces:**
- Produces:
  - `@dataclass class PausedChild` with fields `run_id`, `agent_id`, `child_graph`, `child_config: RunnableConfig`, `requests: list[InterruptRequest]` (each labelled), `interrupt_ids: list[str]`, `applied: int`, and the completion inputs the tail needs (`state`, `config`, `fmt`, `reported`, `shown`, `model`, `parent_thread`, `durability`).
  - `run_subagent(..., forward: bool = False) -> SubagentRunResult | PausedChild`. It returns `PausedChild` only when `forward=True` and the child's result has `__interrupt__`.
  - `async resume_subagent(paused: PausedChild, answer: dict[str, Any]) -> SubagentRunResult | PausedChild`. It resumes with `Command(resume={paused.interrupt_ids[paused.applied]: answer})`.
  - `async _finish_child(...) -> SubagentRunResult`. This is today's tail after a successful `ainvoke` (SubagentStop loop, handoff extraction, transcript, `_drop_child_thread`), shared by both paths.
- Labelling, `label_request(req, agent_id, run_id, depth) -> InterruptRequest`:
  - `reason=f"[{agent_id}, depth {depth}] {req.reason}"`.
  - `payload={**req.payload, "child": {"agent_id", "run_id", "depth"}}`. An existing `payload["child"]` (a grandchild) is kept, not replaced.
- With `forward=False` (background, dispatch, skill forks), a paused child is answered in place:
  - Each request is answered with `render_non_interactive`, at most `MAX_INTERRUPT_ROUNDS` times.
  - Each answer is logged at info level with the child label.
  - The result summary gets the suffix `"\n[An approval request from this subagent was answered automatically with '<action>'; no one was asked.]"`.
- A pause never fails over and never drops the child thread.

- [ ] **Step 1: Write the failing tests:**
  - `test_child_ask_returns_paused_when_forwarding`
  - `test_child_ask_answered_by_default_when_not_forwarding`: assert that the summary contains `answered automatically with 'deny'` and the tool did not run.
  - `test_resume_subagent_completes_after_allow`: the tool ran once, status `completed`, child thread deleted.
  - `test_pause_does_not_fail_over`

  Build these from the scripted-model probe `a_spawn.py`: a child with `ask=["custom:*"]` and the real `run_subagent`.
- [ ] **Step 2: Run** them. Expected: FAIL. Today's behaviour is `completed` with partial text.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_background_subagents.py tests/test_child_graph_bound_tools.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(subagents): a child's approval request is no longer lost`.

### Task 1.2: The spawn tool forwards a paused child's request

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` (foreground path of `spawn_subagent`; tag it with `INTERRUPTS_KEY`)
- Modify: `start_background_subagent` in `packages/ziro-core/src/ziro/subagents/orchestrator.py`, which takes `forward: bool = False` and passes it to `run_subagent`
- Test: `tests/test_subagent_forwarding.py`

**Interfaces:**
- Consumes: `PausedChild`, `resume_subagent`, `label_request` (Task 1.1); `raise_interrupt`, `resume_value`.
- Produces:
  - `_FORWARDS: dict[str, PausedChild]`, keyed by `f"{thread_id}:{tool_call_id}"`.
  - The store marker namespace `("subagent_forwards", parent_thread)`, key `tool_call_id`, value `{"run_id", "child_thread"}`. It is written when a forward starts and deleted when it ends.
- Forwarding loop. It is the algorithm, so it is spelled out:

```python
paused = _FORWARDS.get(key)
if paused is None and marker_exists(store, thread_id, tool_call_id):
    delete marker and child thread
    return ToolMessage(LOST_ON_RESTART)          # never respawn
if paused is None:
    result = <today's foreground start, with forward=True>
    if not isinstance(result, PausedChild): return <today's render>
    paused = result; _FORWARDS[key] = paused; write marker
try:
    j = 0
    while isinstance(paused, PausedChild):
        answer = resume_value(paused.requests[j], raise_interrupt(paused.requests[j]))  # replays on re-run
        if j == paused.applied:
            paused = await asyncio.wait_for(resume_subagent(paused, answer), policy.timeout_s)
            if isinstance(paused, PausedChild): _FORWARDS[key] = paused
        j += 1
finally (on any non-GraphInterrupt exit): pop _FORWARDS[key], delete marker
return <render paused (now a SubagentRunResult)>
```

  `resume_subagent` appends each new labelled request to `requests` and increments `applied`, so the replay index `j` lines up across re-runs.
- Copy: `LOST_ON_RESTART = "The subagent paused for approval and the session restarted before it was answered; its progress was not kept. Anything it did before the pause may have taken effect. Spawn it again if needed."`
- `dispatch_subagents` and skill forks keep `forward=False`.

- [ ] **Step 1: Write the failing tests:**
  - `test_foreground_child_request_reaches_root_renderer`: the root's renderer sees the reason starting `[tester, depth 1]`; the answer is `allow`; the child's tool ran once; the spawn result is `completed`.
  - `test_deny_keeps_child_running`
  - `test_two_sequential_child_asks_forwarded_in_order`
  - `test_grandchild_request_keeps_inner_label`
  - `test_forward_lost_on_restart_does_not_respawn`: clear `_FORWARDS` between pause and resume; the child tool count stays 0 and the result is `LOST_ON_RESTART`.
  - `test_deny_after_stop_clears_forward_entry`
  - `test_dispatch_child_ask_gets_default_and_says_so`

  Run these through the real root graph and `TurnRunner.run_turn` with a scripted renderer.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_background_routing.py tests/test_background_subagents.py tests/test_tui.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(subagents): a foreground child's approval request is asked at the root`.

### Task 1.3: Session grants shared by every agent

**Files:**
- Modify: `packages/ziro-core/src/ziro/permissions/store.py`
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (load at node start beside durable grants; save after the gate pass)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`:
  - add `"root_thread_id"` to `child_config`;
  - union session grants into `resolve_parent_rights` (around line 169) and into the ceiling's `thread_grants` (around line 681).
- Modify: `packages/ziro-core/src/ziro/permissions/hook.py:38` (union session grants with thread grants)
- Modify: `packages/ziro-core/src/ziro/memory/checkpointer.py` (`delete_thread` calls `clear_session_grants`)
- Test: `tests/test_session_grants.py`

**Interfaces:**
- Produces, in `ziro.permissions.store`:
  - `root_thread_of(configurable: Mapping[str, Any]) -> str`, which returns `configurable.get("root_thread_id") or configurable["thread_id"]`
  - `load_session_grants(store: BaseStore, root_thread: str) -> set[str]`
  - `save_session_grant(store: BaseStore, root_thread: str, grant_key: str, granted_by: str) -> None`
  - `clear_session_grants(store: BaseStore, root_thread: str) -> None`
- Namespace `("session_grants", root_thread)`, key `grant_key`, value `{"granted_by", "created_at"}`. A failed load yields `set()`, which means more prompts, never fewer.
- Write rule: an approval whose `decision.scope == "thread"` (not destructive git) saves a session grant after the gate pass, in addition to today's `tool_permissions` update. `granted_by` is the asking agent's `agent_id`.

- [ ] **Step 1: Write the failing tests:**
  - `test_child_session_grant_lifts_root_and_sibling_ask`
  - `test_root_session_grant_lifts_child_ask`
  - `test_child_allow_always_stays_with_child`: `load_durable_grants(store, "u", "default")` is empty.
  - `test_deny_rule_beats_session_grant`
  - `test_session_grant_does_not_lift_ceiling`: a HITL-gated parent with a session grant for `shell:*`, a child declaring shell; the child's registry has no shell when the ceiling withholds it on mode or policy grounds. Assert against `ceiling_withheld`.
  - `test_session_grants_cleared_with_root_thread`
  - `test_destructive_git_never_session_granted`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_permissions.py tests/test_permission_round_asks.py tests/test_git_guard.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(permissions): "allow for this session" covers every agent of the session`. Open the PR `feat(subagents): F45 phase 1`.

---

# Phase 2: durable mailbox, spawn records, recovery (PR `feat/f45-p2-mailbox`)

New package `packages/ziro-core/src/ziro/mailbox/`:

| File | Responsibility |
|---|---|
| `models.py` | `MailboxRow`, `SpawnRecord`, `JournalEntry` (pydantic); `Kind = Literal["permission", "question", "handoff", "plan_approval", "shutdown", "message", "idle"]` |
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
  - `pending(root_thread: str) -> list[MailboxRow]`
  - `mark_applied(id: str) -> None`
  - `cancel_for_run(run_id: str) -> int`
  - `expire_due(now: float) -> list[MailboxRow]`
  - `put_record(rec: SpawnRecord) -> None`
  - `set_status(run_id: str, status: str) -> None`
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
- Takeover is `UPDATE spawn_record SET owner=?, lease_until=? WHERE run_id=? AND lease_until < now`.
- `rules.may_answer`: `permission`, `question` and `handoff` accept only `human`, `headless` and `timeout`; the team kinds reject everything until the teams spec.
- `SpawnPolicy.request_timeout_s: float = 1800`. An untrusted project may only lower it, enforced where the policy loads.
- Tests: `test_second_owner_cannot_take_live_record`, `test_takeover_after_lease_expiry`, `test_agent_cannot_answer_permission`, `test_untrusted_project_cannot_raise_request_timeout`.
- Commit: `feat(mailbox): ownership leases and answer rules`.

### Task 2.4: Spawn records and mailbox-backed forwarding

**Files:** `subagents/orchestrator.py`, `subagents/tool.py`, `subagents/models.py`.

- `run_subagent` writes a `SpawnRecord` before the first `ainvoke`. Its `configurable` holds every non-live key in spec 6.1. `status` moves through `running`, `paused` and `done`/`error`.
- On a pause, each labelled request becomes a `MailboxRow` with `child_thread`, `interrupt_id`, `expires_at = now + request_timeout_s`, and a `notification` hook fired from the root's runner.
- `PausedChild` gains `row_ids: list[str]`. `_FORWARDS` and the store marker from Task 1.2 are removed.
- The spawn tool still raises the forwarded interrupt for foreground children; the answer is `claim_answer`ed onto the row before `resume_subagent`. A replay finds the row already answered.
- Background and dispatch children: no longer the headless default. They `wait` on the row; phase 3 shows it to the user. Until phase 3 merges, keep `forward=False` behaviour behind `_DEFERRED_UI = True`, removed in Task 3.1.
- Expiry: a task on the graph loop calls `expire_due` every 30 s and resolves rows with the headless default, `answered_by="timeout"`.
- Tests:
  - `test_paused_row_written_with_child_thread_and_interrupt_id`
  - `test_record_configurable_has_every_non_live_key`: compare against the spec list.
  - `test_expired_row_resolves_to_headless_default`
  - `test_replayed_forward_finds_answered_row`
  - `test_mailbox_write_failure_denies_with_notice`: a failing `post` resolves the request to deny, and the parent sees a notice (spec 10).
- Commit: `feat(subagents): child requests and runs are stored durably`.

### Task 2.5: Tool journal

**Files:** `graph/nodes.py`, `tools/bootstrap.py` and tool modules (tags), `tools/bootstrap.py` MCP ingest (capture `readOnlyHint`).

- `READ_ONLY_KEY = "ziro_read_only"`, set in tool metadata on: fs reads, rag and skill search, memory reads, web search and fetch, task list reads, `read_subagent`.
- MCP ingest copies `annotations.readOnlyHint` into the same key.
- Run pass, per call: `journal_put(thread_id, ai_message_id, position, qname, read_only, "started")` before invoking. Afterwards it writes `"finished"` with the final `ToolMessage` dump, or `"interrupted"` on `GraphBubbleUp`.
- Gate-pass entry, per call:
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
  - answered and not applied: `resume_subagent` with the answer;
  - pending: left for the front-end;
  - `running`: `ainvoke(None, child_config)`.
- It rebuilds the child with `get_child_graph` from the record, re-evaluating the ceiling (rights only narrow).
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
- Commit: `feat(subagents): paused and crashed children recover when their thread opens`. Open the PR `feat(subagents): F45 phase 2`.

---

# Phase 3: between-turn and background requests (PR `feat/f45-p3-between-turns`)

### Task 3.1: Engine consumer API

- `TurnRunner.pending_requests() -> list[MailboxRow]` and `TurnRunner.answer(row_id: str, resp: InterruptResponse) -> bool`. They claim via `may_answer("human")`; access from the TUI goes through `run_coroutine_threadsafe` onto the graph loop.
- `on_mailbox_request: Callable[[MailboxRow], None] | None` on `SpawnContext`, called when a row is posted.
- Remove `_DEFERRED_UI`.
- Child requests never count toward `MAX_INTERRUPT_ROUNDS`.
- Tests: `test_pending_lists_background_child_request`, `test_answer_resumes_child`, `test_child_requests_do_not_use_interrupt_rounds`.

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
- Tests: `test_mode_table`, `test_parent_plan_pins_child`, `test_bypass_ignored`, `test_untrusted_only_stricter`, `test_ceiling_still_limits_accept_edits_child`.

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
- The cache key adds `hooks_digest = sha256(canonical json of child_hooks)`.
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
