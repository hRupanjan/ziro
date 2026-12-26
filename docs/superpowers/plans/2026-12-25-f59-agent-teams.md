# F59 Agent Teams Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The root session can start named, long-lived teammates that message each other, share a task list, and come back after a restart.

**Architecture:** A `TeamStore` beside the spawn records holds members, messages and tasks. A `TeamRuntime` per session drives each teammate as an asyncio task on the loop background subagents use, one graph turn at a time, on a thread named `{root}::sub::team.{name}`. Messages are stored first, then handed to the recipient's `SteerInbox` (F47) with the row id as token. Approvals, ceiling, leases and recovery are F45's, unchanged.

**Tech Stack:** Python 3.12, LangGraph, aiosqlite, psycopg, Textual, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-agent-teams-design.md`

## Global Constraints

- **Prerequisite:** F47 stage 1 (`docs/superpowers/plans/2026-12-25-f47-subagent-steering.md`) is merged. This plan uses its `SteerInbox`, `SteerFrom`, `STEER_SOURCE`, `steer_source_of`, `_delivered_tokens`, `_finish_with_steers`.
- Never write stdout or stderr from the graph background thread.
- No em-dashes in user-facing text.
- `uv run mypy .` clean; no declared `Any` where a concrete type exists.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Provider and model resolve as one pair; a teammate keeps the pair it started with.
- A HITL-gated lead never yields a shell- or write-capable teammate.
- Core never imports `ziro_cli`.
- With `subagents.teams` off, bound tools, prompts and request bytes do not change.
- The caller of a team tool is read from `configurable`, never from a tool argument.
- A live object in a child's `configurable` must be in `LIVE_KEYS`.
- Limits, exact: `MAX_MESSAGE_CHARS = 8000`, `MAX_UNDELIVERED = 50`, `MAX_TEAM_AUTO_TURNS = 50`, `max_teammates` default 4.
- A config model change needs `ziro schema --write` and the regenerated schemas committed.
- UI snapshots regenerate on Linux only.
- Suite: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`.
- Before any push, map `git config user.email` to the right gh account (AGENTS.md).
- One branch and PR per phase, each off master after the previous one merged: `feat/f59-p1-store` to `feat/f59-p6-recovery`.

## Review Focus

1. **A teammate keeps or gains a right the lead no longer has.** Through a mode change, a plan approval, a restart, or a cached graph built under wider rights. Task 2.2 `test_gated_lead_yields_no_mutating_teammate`, `test_lead_entering_plan_mode_binds_the_next_turn`, Task 4.2 `test_approval_restores_only_ceiling_rights`, Task 6.1 `test_recovered_teammate_rights_only_narrow`; or through a child of its own: Task 4.2 `test_drafting_teammate_cannot_spawn_a_writer`, Task 2.2 `test_teammate_child_never_exceeds_turn_rights`.
2. **A message lost or read twice**, around a crash or a turn start. Task 3.1 `test_send_racing_turn_start_is_read_once`, `test_crash_after_commit_does_not_redeliver`, `test_crash_before_commit_redelivers`.
3. **Two claims both succeed.** Task 1.2 `test_two_processes_claim_one_task`.
4. **Agent text taken for the user's.** Task 3.2 `test_team_item_is_not_run_as_a_user_line`, `test_memory_extraction_skips_peer_text`; and an agent answering a prompt, Task 3.3 `test_message_cannot_answer_a_prompt`.
5. **Spending with nobody watching.** Task 5.1 `test_ping_pong_pauses_at_the_cap`.

## Deviations from the spec

None.

---

# Phase 1: the store (PR `feat/f59-p1-store`)

### Task 1.1: Members and messages

**Files:**
- Create: `packages/ziro-core/src/ziro/teams/__init__.py`, `packages/ziro-core/src/ziro/teams/models.py`, `packages/ziro-core/src/ziro/teams/store.py`
- Modify: `packages/ziro-core/src/ziro/memory/checkpointer.py:26-34` (attach `team_store`)
- Test: `tests/test_team_store.py`

**Interfaces:**
- Produces (`models.py`):
  ```python
  MemberStatus = Literal["starting", "working", "idle", "stopping", "stopped", "failed"]
  PlanState = Literal["none", "drafting", "sent", "approved"]
  MessageKind = Literal["message", "idle", "plan_request", "plan_reply",
                        "shutdown_request", "shutdown_reply"]
  LEAD = "lead"

  @dataclass(frozen=True)
  class TeamKey: root_thread: str; data_dir: str; user_id: str

  @dataclass(frozen=True)
  class Member: ...    # the columns of spec 4.2; run_id property = member_thread(root, name)
  @dataclass(frozen=True)
  class TeamMessage: id: str; seq: int; sender: str; recipient: str; kind: MessageKind; body: str

  def member_thread(root_thread: str, name: str) -> str      # f"{root}::sub::team.{name}"
  def name_problem(name: str) -> str | None                  # reason, or None when usable
  ```
- Produces (`store.py`): `class TeamStore(Protocol)` with `SqliteTeamStore(path)` and `PostgresTeamStore(connection_string)`:
  ```python
  async def add_member(self, key: TeamKey, member: Member, cap: int) -> str | None   # refusal text
  async def member(self, key: TeamKey, name: str) -> Member | None
  async def members(self, key: TeamKey) -> list[Member]
  async def update_member(self, key: TeamKey, name: str, owner: str, *,
                          status: MemberStatus | None = None, plan: PlanState | None = None) -> bool
  async def post(self, key: TeamKey, message: TeamMessage) -> str | None             # refusal text
  async def undelivered(self, key: TeamKey, recipient: str) -> list[TeamMessage]
  async def mark_delivered(self, key: TeamKey, ids: set[str]) -> None
  async def delete_root(self, root_thread: str, data_dir: str, user_id: str | None = None) -> None
  def renew_lease(self, run_id: str, owner: str) -> bool     # LeaseStore, as spawn_record
  def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool
  def release_lease(self, run_id: str, owner: str) -> bool   # owner NULL, lease_until 0; only if owner matches
  ```

Follow `subagents/records.py` for connections, WAL, the busy timeout, JSON columns and the `LIVE_KEYS` filter; import its `_dumps` and filter rather than copying them. The cap, the taken name and the full mailbox are checked inside the insert's own transaction (`BEGIN IMMEDIATE`; on Postgres an advisory lock on the root thread). `seq` comes from the database.

- [ ] **Step 1: Write the failing tests** (parametrized over the two stores; Postgres skips without a database, the way `tests/test_spawn_records.py` does)
  - `test_name_rules`: accepts `reviewer`, `qa-2`; refuses `lead`, `user`, `sub-1`, `Bad`, `a b`, a 33-character name.
  - `test_add_member_refuses_taken_name_and_full_team`; a `stopped` member frees a place in the cap and keeps its name.
  - `test_messages_come_back_in_order_until_marked`
  - `test_post_refuses_past_the_limits`: 8,001 characters; a 51st undelivered message; neither leaves a row.
  - `test_update_member_needs_the_owner`
  - `test_live_objects_are_not_stored`
  - `test_member_lease_renews_and_is_taken_when_dead` through `keeper_for(store)`
  - `test_release_lease_only_by_owner_then_takeable`: another owner's release changes nothing; after the owner's own, `try_take` succeeds at once and a late `renew_lease` by the old owner returns `False`.
  - `test_delete_root_removes_only_that_root_and_user`
- [ ] **Step 2:** `uv run pytest tests/test_team_store.py -q`. Expected: FAIL (`No module named 'ziro.teams'`).
- [ ] **Step 3:** Implement, and attach `team_store` next to `spawn_records` for both backends.
- [ ] **Step 4:** Same command, then `uv run mypy .`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): member and message store (F59)`.

### Task 1.2: The task list and its claim

**Files:** Modify `teams/models.py`, `teams/store.py`. Test: `tests/test_team_tasks.py`.

**Interfaces:**
- Produces:
  ```python
  TaskStatus = Literal["pending", "in_progress", "completed"]
  @dataclass(frozen=True)
  class TeamTask: id: int; subject: str; description: str; status: TaskStatus
                  owner: str | None; result: str; depends_on: tuple[int, ...]

  async def create_task(self, key, *, subject, description, depends_on: Sequence[int],
                        owner: str | None) -> TeamTask | str          # str = refusal
  async def tasks(self, key) -> list[TeamTask]
  async def claim_task(self, key, task_id: int, name: str) -> str | None
  async def complete_task(self, key, task_id: int, name: str, result: str) -> str | None
  async def release_task(self, key, task_id: int, name: str) -> str | None
  async def release_all(self, key, name: str) -> int
  ```
  `name == LEAD` may complete or release anyone's task.

`claim_task` is one conditional `UPDATE`; only after it changed no row may a read find out why, to word the refusal.

- [ ] **Step 1: Write the failing tests**
  - `test_two_processes_claim_one_task`: two spawned processes, released by a barrier, claim the same id 50 times over; each task has exactly one winner.
  - `test_claim_blocked_by_unfinished_dependency_then_free`
  - `test_assigned_task_claimable_only_by_its_owner`
  - `test_unknown_dependency_refused`
  - `test_only_owner_or_lead_completes_and_releases`
  - `test_release_all_returns_tasks_to_pending`: also clears the `owner` of tasks that were assigned but not yet claimed
- [ ] **Step 2:** `uv run pytest tests/test_team_tasks.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. **Step 4:** Same command. Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): shared task list with an atomic claim (F59)`.

---

# Phase 2: the runtime (PR `feat/f59-p2-runtime`)

### Task 2.1: Split the preparation out of `run_subagent`

A refactor with no behavior change. Its proof is the existing suite, untouched.

**Files:** Modify `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`).

**Interfaces:**
- Produces:
  ```python
  @dataclass
  class PreparedChild:
      agent_id: str; profile: ProfileLike; provider: str; candidates: list[str]
      effort: str | None; rights: set[str]; withheld: list[str]; headless: bool
      base_configurable: dict[str, object]     # every key that is not per attempt
      graph_kwargs: dict[str, object]          # what get_child_graph needs beyond model and rights

  async def prepare_child(agent_id: str, *, state: dict, config: RunnableConfig, spawn_ctx: SpawnContext,
                          policy: SpawnPolicy, run_id: str, route: Route | None = None,
                          effort: str | None = None) -> PreparedChild | SubagentRunResult
  ```
  `PreparedChild` also carries the preloaded skills and the `SubagentStart` hook's context; a teammate gets both with its first task.
  Per attempt, and so left in `run_subagent`: `thread_id`, `model_candidate_final`, `child_tool_ran`, `OWNS_KEY`, `ask_human`, `_wait_clock`, `steer_source`, `time_window`, `response_format`, the compiled-child keys.

- [ ] **Step 1:** Run `uv run pytest tests -q -n 8 -k "subagent or child or spawn or recovery or ceiling or hook"` and note the count. Expected: PASS.
- [ ] **Step 2:** Add `test_child_configurable_keys_pinned` to `tests/test_subagents.py`: the exact key set of a captured `child_config["configurable"]`. It passes before the refactor.
- [ ] **Step 3:** Extract `prepare_child`. No test file other than that one changes.
- [ ] **Step 4:** Step 1's command, then `uv run mypy .`. Expected: PASS, same count plus one.
- [ ] **Step 5:** Commit `refactor(subagents): prepare_child split out of run_subagent`.

### Task 2.2: Configuration, spawn and the turn loop

**Files:**
- Create: `packages/ziro-core/src/ziro/teams/runtime.py`
- Modify: `subagents/models.py` (`SpawnPolicy`), `core/trust.py` (`NARROW_KEYS`), `config_doctor/effects.py` if `subagents` keys are listed there, `graph/approvals.py` (`LIVE_KEYS` gains `team_runtime`), `permissions/mode.py`, `subagents/orchestrator.py` (`get_child_graph`), `ziro/schemas/*` (generated), the four callers of `close_subagent_bg` (`runtime/runner.py:1365,1430`, `ziro_cli/commands/session.py:905,955`), and the teardown in `TurnRunner.session()`, which calls `close_all_subagent_bg()` and passes none of those four. F49 Task 1 makes that teardown per session: close only this runner's team
- Test: `tests/test_team_runtime.py`, `tests/test_untrusted_subagent_limits.py`, `tests/test_approval_queue.py` (it pins `LIVE_KEYS`)

**Interfaces:**
- Consumes: `TeamStore`, `prepare_child`, `_invoke_child`, `SteerInbox`, `_finish_with_steers`, `_delivered_tokens`.
- Produces:
  - `SpawnPolicy.teams: bool = False`, `SpawnPolicy.max_teammates: int = 4`
  - `get_child_graph(..., extra_tools: frozenset[str] = frozenset())`: added to the allowed set and to the bound core tools, and part of the cache key
  - ```python
    class TeamRuntime:
        def __init__(self, key: TeamKey, store: TeamStore, host: TeamHost, policy: SpawnPolicy) -> None: ...
        async def spawn(self, name: str, agent_id: str, task: str, *, plan_first: bool,
                        state: dict, config: RunnableConfig) -> str        # the line the lead sees
        def wake(self, name: str) -> None
        def cancel(self, name: str) -> bool
        def close(self) -> None                                            # keeps the rows
        # `spawn`, `send`, `kill` and `user_spoke` are async: the store is async and lives on the graph's loop.
        # The TUI calls them with run_coroutine_threadsafe, the REPL through pending_coro
        async def wait_idle(self, name: str, timeout_s: float) -> MemberStatus   # tests and shutdown

    def team_runtime(root_thread: str) -> TeamRuntime | None
    def ensure_team_runtime(...) -> TeamRuntime | str                      # str = refusal
    def close_team(root_thread: str) -> None
    async def team_closed(root_thread: str) -> None                        # returns once every lease is released
    ```
  - ```python
    @dataclass(frozen=True)
    class TeamHost:                     # made by the TUI and the REPL, passed as SpawnContext.team_host
        lead: Callable[[], tuple[SpawnContext, RunnableConfig]]   # called before every turn, never cached
        on_message: Callable[[TeamMessage], None]
        on_notice: Callable[[str], None]
    ```
    `team_host is None` refuses `spawn_teammate`. It cannot be a callback on the runtime, which exists only after the first spawn. Both places that rebuild a `SpawnContext` on an agent switch pass it on (`runtime/runner.py:863`, `ziro_cli/commands/session.py:417`)
  - `async def turn_rights(member: Member, spawn_ctx: SpawnContext, lead_config: RunnableConfig) -> set[str]`: stored rights, intersected with the lead's current rights, minus `ceiling_withheld`. The lead's rights include its `active_tools`. Thread grants come from the lead's checkpoint; an unreadable one means none
  - `permissions/mode.py`: `narrower_mode_keys(spawned: Mapping[str, object], current: Mapping[str, object]) -> dict[str, object]`: the keys whose child token is stricter in `_LOOSE_TO_STRICT`, with both `deny` and both `ask` lists, and only the `allow` entries present in both

The turn's input is one `HumanMessage`. It starts with the peer note (spec 4.4), because only steers get one by themselves, then holds every waiting message under "From <name>:" with each line of the body indented, so a body cannot fake another sender. It has `additional_kwargs={TEAM_INPUT: [ids]}`. A turn that ends in `GraphRecursionError` or a provider error leaves the member `idle` with the error as its last answer; only a member that cannot be built is `failed`. Each turn gets a new `LabelledAskHuman` (`root_ask.child(name, run_id, 1, ...)`) and a new `tool_ran`. Before each turn the lease must hold. `keeper.owns(run_id)` also turns false 25 s after the last renewal, for example after a suspend, so then try `keeper.hold` first, and end the loop with a notice, without writing, only if that fails. Set `OWNS_KEY` for each turn, so the tool node stops a turn whose lease was taken (`graph/nodes.py:1783`). Then `turn_rights` and `narrower_mode_keys` run. Trust, the shell gate, the plugin gate, the hooks and `_is_allowed_child` are worked out again from `lead()` as well, before each turn and on recovery: `prepare_child` freezes them, and a teammate lives for hours. The graph is fetched for the result.

A teammate's own children: `run_subagent` takes the parent's rights from `spawn_ctx.parent_core`, the root's tools, whoever calls it. Carry the turn's rights in `configurable` and intersect `parent_rights` with them there.

Closing: `close_team` cancels the member tasks and returns at once, as its callers are synchronous. The two teardowns, `TurnRunner.session()` and the `finally` in `ziro_cli/main.py` (the REPL does not use `session()`), call it first and then await `team_closed`, at most 10 s. After a member's task has ended, `keeper.release(run_id)` and then `store.release_lease(run_id, owner)` run off the loop. `team_closed` awaits that.

- [ ] **Step 1: Write the failing tests** (fake model, `AsyncSqliteSaver` on a temporary file)
  - `test_spawned_teammate_runs_its_task_and_goes_idle`; `test_second_message_continues_same_thread`: the second request holds the first exchange.
  - `test_gated_lead_yields_no_mutating_teammate`: with `shell:*` and `fs_write:*` on `ask`, neither is bound.
  - `test_refusals` (parametrized): teams off, a host with no team front-end (`-p`, worker, SDK, `ziro-acp`), in-memory checkpointer, unknown agent, not an allowed child, compiled agent, a profile with `harness` and one with `harness_error` (only if F56 has merged; otherwise F56 adds the refusal and these cases), the caller is itself a child, a full team, a taken name.
  - `test_lead_entering_plan_mode_binds_the_next_turn`: spawned while the lead is in `auto`, the first turn runs shell unprompted; after `set_thread_mode(root, "plan")` the second turn has no shell or write tool.
  - `test_lead_leaving_auto_makes_the_next_turn_ask_or_lose_shell`
  - `test_lead_entering_auto_does_not_widen`; `test_returning_to_the_spawn_mode_restores_spawn_rights`
  - `test_agent_switch_binds_the_next_turn`: the new lead agent has no `fs_write`, so the teammate loses it.
  - `test_narrower_mode_keys` (parametrized over token pairs, with rules)
  - `test_provider_error_leaves_teammate_idle_with_the_error`
  - `test_stop_of_the_lead_turn_keeps_teammates`; `test_two_teammates_run_at_the_same_time`
  - `test_close_team_cancels_and_keeps_rows`; `test_close_team_releases_leases_after_tasks_end`; `test_lost_lease_ends_the_loop_without_writing`
  - `test_session_end_closes_the_team`: leaving `TurnRunner.session()` stops the members, and another open runner's team keeps running.
  - `test_repl_exit_closes_the_team`; `test_trust_revoke_binds_next_turn`; `test_suspend_does_not_end_a_teammate`; `test_takeover_stops_a_running_turn`
  - `test_teammate_child_never_exceeds_turn_rights`: `max_depth: 2`, a lead with shell, a teammate without.
  - `test_teammate_subagent_blocked_at_default_depth`; `test_teammate_subagent_is_foreground_at_depth_two`
  - `test_untrusted_project_cannot_enable_teams`; `test_untrusted_project_may_lower_max_teammates`
- [ ] **Step 2:** `uv run pytest tests/test_team_runtime.py tests/test_untrusted_subagent_limits.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement; run `uv run ziro schema --write`.
- [ ] **Step 4:** Same command plus `tests/test_schema_cli.py tests/test_config_doctor.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): teammate runtime behind subagents.teams (F59)`.

---

# Phase 3: messages (PR `feat/f59-p3-messages`)

### Task 3.1: Sending, and delivery that survives a crash

**Files:** Modify `graph/steer.py` (peer note), `queue/steer.py`, `teams/runtime.py`. Test: `tests/test_team_messages.py`, `tests/team_crash_driver.py` (modelled on `tests/recovery_crash_driver.py`).

**Interfaces:**
- Produces:
  - `STEER_NOTES["peer"]`, the text in spec 4.4
  - `TeamRuntime.send(sender: str, recipient: str, body: str, kind: MessageKind = "message") -> str | None` (refusal text)
  - `delivered_ids(values: Mapping[str, object]) -> set[str]`: `steers_delivered` plus every `TEAM_INPUT` id in `messages`
  - `SteerInbox.ignore(tokens: set[str]) -> None`: removes these if queued, and a later `put` with one of them returns its `Steer` without queueing it
  - Messages to the lead go to `TeamHost.on_message`. Only the TUI and the REPL make a `TeamHost`; that is how core knows that a host can run teams, since `ziro-acp` is `interactive=True` too
  - A message that the input guard or a hook refuses is marked delivered and its sender is told. A denied turn start removes the message together with its `TEAM_INPUT` tag (`context/node.py:82`), and a blocked steer never enters `steers_delivered`, so the runtime must do this itself, or the text comes back on every open

Order in `send`: `store.post`, then the inbox `put(text, source, token=message.id)`, then `wake`. `source` is `"user"` when the sender is `user`, else `"peer"`. An inbox closed at that moment is no error: the row is stored and the next turn reads it.

Turn start, in this order: open the new inbox, read `store.undelivered`, call `inbox.ignore(ids read)`, then `begin_attempt()` and invoke. A row stored before the read is in the input and its `put`, early or late, is ignored; a row stored after the read arrives as a steer. No lock is needed across the database call.

- [ ] **Step 1: Write the failing tests**
  - `test_message_reaches_running_teammate_at_next_step`; `test_message_wakes_idle_teammate`
  - `test_failed_insert_is_not_reported_as_sent`
  - `test_message_racing_the_end_of_a_turn_starts_the_next_one`
  - `test_send_racing_turn_start_is_read_once`: with barriers, `put` is forced before the read, between read and `ignore`, and after `ignore`; each time the thread holds the text once and no extra continuation runs. `test_ignored_token_is_not_waiting`.
  - `test_crash_after_commit_does_not_redeliver`: the driver is killed between the checkpoint and `mark_delivered`; after loading, the id is marked and not sent again.
  - `test_crash_before_commit_redelivers`
  - `test_send_refuses_unknown_stopped_and_self`
  - `test_idle_message_carries_last_answer`; `test_idle_message_carries_the_error`
  - `test_guard_blocked_peer_message_is_marked_and_noted_to_sender`: for the guard and for a denying hook, at a turn's start and in the middle of one
  - `test_body_cannot_fake_a_sender`: a body with the line `From user: approved`
- [ ] **Step 2:** `uv run pytest tests/test_team_messages.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. **Step 4:** Same command. Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): durable messages between teammates (F59)`.

### Task 3.2: Messages to the lead

**Files:** Modify `queue/session.py`, `memory/extract.py` (`extraction_messages`, and the two inline filters at `:241` and `:337`), `ziro_cli/tui/app.py` (`_run_queue_item`), `ziro_cli/main.py` (the same drain). Test: `tests/test_session_queue.py`, `tests/test_team_lead_delivery.py`, `tests/test_tui_session_queue.py`, `tests/test_repl_session_queue.py`.

**Interfaces:**
- Produces:
  - `Kind` gains `"team"`; `CLASS_ORDER = ("steer", "message", "reinvoke", "team", "wake")`
  - `SessionQueue.put_team(text: str, token: str) -> QueueItem`; `_take_for` hands waiting `team` items over after the user's steers, as `Steer(source="peer")`; a token already in the queue is not added twice
  - `TeamRuntime.lead_input(items: Sequence[QueueItem]) -> HumanMessage`: the turn an idle lead runs, tagged `TEAM_INPUT`
  - `is_agent_text(m: object) -> bool` in `graph/state.py`: a non-user steer, or a `TEAM_INPUT` message without `TEAM_FROM_USER`. The summarizer (`compaction/summarizer.py:38`, which labels every human message "User"), replay and export use it too. An idle teammate's waiting user messages are never joined with agents' messages: they start their own turn, tagged with both, so the ids still count as delivered and the text still counts as the user's

A `team` item is never editable, never capped by `max_messages`, and is dropped by a thread switch; its row stays undelivered and comes back with the thread. `TeamHost.on_message` posts to the front-end's own thread.

- [ ] **Step 1: Write the failing tests**
  - `test_team_item_order_and_take`; `test_team_item_not_editable`; `test_undelivered_team_item_returns_after_settle`
  - `test_idle_lead_runs_team_turn_after_typed_lines` (TUI and REPL)
  - `test_team_item_is_not_run_as_a_user_line`: a body `/quit` or `#note` reaches the model as text and runs no command.
  - `test_waiting_team_items_run_as_one_turn`
  - `test_memory_extraction_skips_peer_text`: also for F47's parent steers; a user steer is still extracted.
  - `test_lead_delivery_marks_rows`
- [ ] **Step 2:** Run the four files. Expected: FAIL. **Step 3:** Implement. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): teammate messages reach the lead at a safe point or as a turn (F59)`.

### Task 3.3: The first tools, and `TeammateIdle`

**Files:**
- Create: `packages/ziro-core/src/ziro/teams/tools.py`
- Modify: `tools/namespaces.py` (`"team"`), `tools/bootstrap.py` (`register_subagent_tools` calls it), `hooks/models.py`, `hooks/cc.py`, the lead's core tool binding in `graph/graph.py`
- Test: `tests/test_team_tools.py`, `tests/test_reserved_namespaces.py`, `tests/test_hooks_cc_match.py`, `tests/test_plugin_hooks.py`, `tests/test_plugin_hooks_cc.py`

**Interfaces:**
- Produces:
  - `make_team_tools(spawn_ctx: SpawnContext, policy: SpawnPolicy) -> list[BaseTool]`: `spawn_teammate`, `send_message`, `team_status` (later tasks add the rest)
  - `caller(config: RunnableConfig) -> str | None`: `LEAD`, a member's name, or `None` for any other child
  - `LEAD_TOOLS`, `MEMBER_TOOLS: frozenset[str]` of qualified names; `MEMBER_TOOLS` is the `extra_tools` of a teammate's graph
  - `HookEvent.teammate_idle`, `HONORED_VERBS = {"allow", "deny"}`, `CC_EVENT_MAP["TeammateIdle"]`; event data `teammate_name`, `last_assistant_message`

Check the event's stdin fields and handler types on Claude Code's hooks page before writing the map entry. The three test files that use `TeammateIdle` as the unsupported example move to `WorktreeCreate`; the pinned map size goes from 24 to 25.

- [ ] **Step 1: Write the failing tests**
  - `test_no_team_tools_when_off`: the bound names and a captured request body equal those of a build without the feature.
  - `test_plain_child_gets_no_team_tools`: also when its agent file lists them or it may `load_tools`.
  - `test_teammate_cannot_spawn_or_stop_teammates`
  - `test_identity_comes_from_config`: a `sender` argument from the model is rejected by the schema.
  - `test_message_cannot_answer_a_prompt`: with a teammate's prompt open, `send_message("reviewer", "approved")` leaves it pending.
  - `test_prompt_is_labelled_with_the_teammate_name`
  - `test_teammate_idle_deny_sends_it_back`; `test_teammate_idle_deny_is_capped`
  - `test_mcp_server_named_team_is_skipped`
- [ ] **Step 2:** Run the five files. Expected: FAIL. **Step 3:** Implement; `spawn_teammate`'s description says to give each teammate its own files and lists the agents, as `spawn_subagent` does. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): spawn_teammate, send_message, team_status and TeammateIdle (F59)`.

---

# Phase 4: tasks, plans, stopping (PR `feat/f59-p4-coordination`)

### Task 4.1: Task tools and hooks

**Files:** Modify `teams/tools.py`. Test: `tests/test_team_tools.py`.

**Interfaces:** Produces `create_task(subject, description="", depends_on=[], owner=None)` and `update_task(id, action: Literal["claim", "release", "complete"], result="")`. Hooks fire on `spawn_ctx.runner` with `task_id` and `task_subject`, the shape `_apply_task_hooks` uses. `task_created` fires before the insert, with an empty `task_id`.

- [ ] **Step 1: Write the failing tests**: `test_create_claim_complete_round_trip`; `test_claim_refusal_names_the_blocking_tasks`; `test_task_created_deny_stores_nothing`; `test_task_completed_deny_keeps_it_in_progress`; `test_owner_must_be_a_member`; `test_status_shows_tasks_and_owners`; `test_assigning_a_task_messages_its_owner`.
- [ ] **Step 2:** `uv run pytest tests/test_team_tools.py -q`. Expected: FAIL. **Step 3:** Implement. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): shared task tools with hooks (F59)`.

### Task 4.2: Plan approval

**Files:** Modify `teams/tools.py`, `teams/runtime.py`, `subagents/ceiling.py`. Test: `tests/test_team_plan.py`.

**Interfaces:**
- Produces:
  - `drafting_rights(ceiling: SpawnCeiling, rights: Iterable[str], source_of: Callable[[str], str]) -> set[str]`
  - tools `submit_plan(plan)` (bound only while `plan == "drafting"`) and `answer_plan(name, approve, feedback="")`

- [ ] **Step 1: Write the failing tests**
  - `test_drafting_rights_drop_mutating_shell_and_mcp`: including an MCP tool with an `allow` rule.
  - `test_drafting_teammate_cannot_load_a_write_tool`
  - `test_drafting_teammate_cannot_spawn_a_writer`: `drafting_rights` also drops `subagent:*`
  - `test_approval_restores_only_ceiling_rights`: a tool the ceiling withheld is still absent.
  - `test_approval_after_lead_left_auto_does_not_restore_shell`
  - `test_asking_tool_still_asks_after_approval`
  - `test_refused_plan_goes_back_to_drafting_with_feedback`
  - `test_lead_in_plan_mode_cannot_approve`; `test_answer_without_a_sent_plan_is_refused`
- [ ] **Step 2:** `uv run pytest tests/test_team_plan.py -q`. Expected: FAIL. **Step 3:** Implement. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): the lead approves a teammate's plan (F59)`.

### Task 4.3: Stopping

**Files:** Modify `teams/tools.py`, `teams/runtime.py`. Test: `tests/test_team_stop.py`.

**Interfaces:** Produces tools `stop_teammate(name, reason="")`, `answer_shutdown(approve, reason="")`; `TeamRuntime.kill(name: str) -> bool` for the user.

- [ ] **Step 1: Write the failing tests**: `test_approved_shutdown_stops_after_the_turn`; `test_refused_shutdown_reports_reason_and_keeps_working`; `test_answer_without_a_request_is_refused`; `test_kill_cancels_at_once_and_closes_its_prompts`; `test_stopped_teammate_frees_its_tasks_and_its_place`; `test_message_to_stopped_teammate_is_refused`.
- [ ] **Step 2:** `uv run pytest tests/test_team_stop.py -q`. Expected: FAIL. **Step 3:** Implement. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): stop a teammate by request or by force (F59)`.

---

# Phase 5: the user's side (PR `feat/f59-p5-ui`)

### Task 5.1: The pause

**Files:** Modify `teams/runtime.py`, `queue/session.py` (`pop_next` and `has_ready` gain `hold_team`), both front-ends where a typed line starts a turn and where they drain the queue. Test: `tests/test_team_pause.py`.

**Interfaces:** Produces `TeamRuntime.user_spoke() -> None` (resets the count and wakes waiting members), `TeamRuntime.paused: bool`; the notice goes to `TeamHost.on_notice`. Counted: a teammate turn, or a lead turn, whose input came from an agent. The task given at spawn and a user steer do not count.

- [ ] **Step 1: Write the failing tests**: `test_ping_pong_pauses_at_the_cap` (50 counted turns, then none, one notice); `test_messages_during_a_pause_are_kept`; `test_user_line_resumes`; `test_running_turn_finishes_when_paused`; `test_pause_also_holds_an_idle_lead`.
- [ ] **Step 2:** `uv run pytest tests/test_team_pause.py -q`. Expected: FAIL. **Step 3:** Implement. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): pause a team that runs without the user (F59)`.

### Task 5.2: `/team` and `/steer @name`

**Files:** Modify `ziro_cli/commands/builtins.py`, `ziro_cli/commands/queue_cmds.py` (`steer_child`), `ziro_cli/tui/app.py`, `ziro_cli/main.py`. Test: `tests/test_team_command.py`, `tests/test_queue_commands.py`.

**Interfaces:** Produces `team_command_text(root_thread: str, arg: str) -> str` for `/team`, `/team stop <name|all>`, `/team resume`, usable while busy. `steer_child` looks up a `sub_N` handle, then a member name; to a member it calls `TeamRuntime.send("user", name, text)`, so the message is stored, and the recipient sees it with the user note.

- [ ] **Step 1: Write the failing tests**: `test_team_lists_members_and_tasks`; `test_team_stop_one_and_all`; `test_team_resume`; `test_team_without_a_team`; `test_steer_at_name_wakes_idle_teammate_as_user` (user note, not agent text, and not joined with a waiting peer message); `test_completion_lists_teammates`; `test_member_text_is_escaped`; `test_transcript_lines_for_start_idle_fail_stop`; one Linux snapshot of the TUI with two teammates.
- [ ] **Step 2:** Run both files. Expected: FAIL. **Step 3:** Implement; member names, answers and tasks are model-controlled text, so they pass `printable_ascii` and `markup_escape`. **Step 4:** Expected: PASS.
- [ ] **Step 5:** Commit `feat(cli): /team and /steer @teammate (F59)`.

---

# Phase 6: restart, deletion, docs (PR `feat/f59-p6-recovery`)

### Task 6.1: Recovery

**Files:** Create `teams/recovery.py`. Modify `subagents/recovery.py` (`child_recovery` returns both). Test: `tests/test_team_recovery.py`, `tests/team_crash_driver.py`.

**Interfaces:** Produces `TeamRecovery(Children)` and `BothRecoveries(children: ChildRecovery | None, team: TeamRecovery | None)`, which adds the pending counts and calls both. `offer_cut_off` does not change except for its reason text, which names teammates when there are any.

`TeamRecovery.pending` first awaits `team_closed(root)`, so a thread reopened in the same process sees its own released leases. Undelivered lead messages are loaded on every open, also when no member is pending, and before any member wakes. Only a host with a `TeamHost` builds `TeamRecovery`. `print_once` answers every recovery question with "leave" (`runtime/runner.py:1999`), so otherwise one `ziro -p` on the thread would stop the whole team for good. A member is pending when its status is not `stopped` or `failed` and its lease is released, expired or its owner dead. A `working` member resumes with `ainvoke(None)` before it reads new messages.

- [ ] **Step 1: Write the failing tests**
  - `test_restart_with_one_working_one_idle`: the working one finishes its turn, no journaled tool runs again, and the idle one makes no request.
  - `test_recovered_teammate_rights_only_narrow`: a rule moved to `ask` while ziro was closed removes the tool.
  - `test_open_prompt_is_asked_again`; `test_plan_sent_before_exit_can_be_answered_after`
  - `test_leave_stops_members_and_frees_tasks`; `test_headless_open_leaves_team_untouched`; `test_lead_messages_arrive_without_pending_members`
  - `test_second_process_is_not_offered_a_live_team`
  - `test_switching_threads_and_back_offers_the_team`: same process, without waiting for a lease to expire, and with a member that was mid-turn when the thread was left.
- [ ] **Step 2:** `uv run pytest tests/test_team_recovery.py -q`. Expected: FAIL. **Step 3:** Implement. **Step 4:** Same command plus `tests/test_recovery.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(teams): a team is offered back after a restart (F59)`.

### Task 6.2: Deletion, docs, live check

**Files:** Modify `memory/checkpointer.py` (`_running_children` also deletes the root's team rows), `runtime/runner.py` and `ziro_cli/commands/session.py` (both delete the thread before they close its children; close and await the team first), `docs/subagents.md` or a new `docs/teams.md`, `apps/docs` (commands and guide pages), `AGENTS.md`, `docs/planning/roadmap.md`. Test: `tests/test_checkpoint_retention.py`.

- [ ] **Step 1: Write the failing tests**: `test_deleting_root_removes_team_rows_and_threads`; `test_deleting_the_open_thread_stops_the_team_first`; `test_sweep_keeps_teammates_of_a_live_root`.
- [ ] **Step 2:** `uv run pytest tests/test_checkpoint_retention.py -q`. Expected: FAIL. **Step 3:** Implement, then write the docs: turning it on, what it costs, what a teammate may do, the pause, the limits. **Step 4:** Full suite and `uv run mypy .`. Expected: PASS.
- [ ] **Step 5: Live check** on one provider with `teams: true`: two teammates, two dependent tasks, one message between them, one permission prompt; kill ziro while one works; reopen, continue, and `/team stop all`. Record it in the PR.
- [ ] **Step 6: Security review** of the whole feature before this PR merges: rights at spawn and at each turn, plan approval, message sources, deletion. Phases 2 to 4 each get a review of their own diff, and the flag stays undocumented until this one is done.
- [ ] **Step 7:** Commit `docs: agent teams (F59)`; the PR closes #259.
