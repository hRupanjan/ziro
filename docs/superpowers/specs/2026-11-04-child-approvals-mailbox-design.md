# Child approvals, durable mailbox and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
mailbox, restart rules); revised after an independent review on 2026-11-04;
owner decisions settled 2026-11-04 (section 11); revised again after a
three more independent reviews on 2026-11-04: request ids on
every prompt (shipped in #258, no separate approval node), one approval queue
per process answered first come first served with the shown prompt never
replaced, session grant order, fenced leases renewed from a thread. The F14
misrouting fix shipped ahead of F45 in
[#258](https://github.com/hRupanjan/ziro/pull/258).
Issue: [#193](https://github.com/hRupanjan/ziro/issues/193) (F45, wave 14).
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194) (steering uses
the mailbox), F58 [#197](https://github.com/hRupanjan/ziro/issues/197) (the
session queue is the root's inbox), F55 [#198](https://github.com/hRupanjan/ziro/issues/198)
(a wakeup is a dated message), F57 [#196](https://github.com/hRupanjan/ziro/issues/196)
(row signing key), agent teams (next feature, F59 [#259](https://github.com/hRupanjan/ziro/issues/259), section 12).

## 1. Goal and reframe

The issue asked for a per-child `interrupt_on`, per-child `middleware`, and a
`CompiledSubAgent`. Research against Claude Code's subagent, permission-mode,
hooks, Agent SDK and agent-teams docs, probes on ziro's real graph, and a
review changed the shape:

- **Approval answers can go to the wrong call today (security).** In one tool
  round with two ask-gated calls, answering "allow always" to the first and
  "deny" to the second runs the denied call and saves a durable grant for it
  (F14). Fixed ahead of F45 in #258; phase 0 finishes the job.
- **A child's approval request is lost today.** `run_subagent` ignores the
  `__interrupt__` its child returns, folds the child's partial text back as the
  result and deletes the child's thread; nobody is asked (F10).
- **Claude Code's model fits ziro**: the parent's rules are the ceiling, a
  child's prompts surface in the main session labelled with the child, a deny
  refuses one call without stopping the child, and no agent message counts as a
  human approval. `interrupt_on` becomes Claude Code's `permissionMode`;
  `middleware` becomes Claude Code's `hooks:` frontmatter on ziro's hooks.
- **Requests travel through a durable mailbox**, so a paused or crashed child
  survives a restart, and the same tables carry the agent-team messages that
  come next.

### Requirements

1. An answer always reaches the call it was given for.
2. A child's approval request (permission, question, handoff) reaches a human
   through the root's front-end, labelled with the child; its answer goes back
   to that child only. A paused child stalls only itself.
3. Only a human (or the configured headless default, or expiry) answers a
   permission, question or handoff request; no agent answers one, its own
   included.
4. "Allow for this session" covers every agent of the session, whichever
   agent asked; "allow always" stays with the agent that asked. No grant
   overrides a deny rule or lifts a tool past the spawn ceiling, and a
   destructive git approval is for one call only.
5. A paused child survives a restart and resumes after the answer; a child that
   crashes mid-turn continues from its last step without re-running a call that
   is not known to be read-only.
6. The parent spawning children that report back keeps its contract:
   `spawn_subagent` returns one `ToolMessage`.
7. A child file may set `permissionMode` and `hooks:`.
8. An SDK host can register a prebuilt LangGraph graph as a child under the
   same caps.
9. No request means today's behaviour; existing tests pass unmodified except
   those asserting the two bugs above.

### Non-goals

- Agent teams themselves (F59; section 12 keeps the tables ready).
- Per-child `mcpServers`, `isolation: worktree`.
- Restoring background shells after a restart (#237).
- Auto mode as Claude Code's classifier (F51).

## 2. Findings

Probes live in the session scratchpad (`probe/`, `review/`); the real-graph
ones use `build_graph`, `dynamic_tool_node`, `run_subagent`/`get_child_graph`
and `RetainingSqliteSaver` with a scripted model.

| # | Finding | Evidence |
|---|---|---|
| F1 | A child paused under `durability="exit"` resumes from a NEW process. | `p1.py` |
| F2 | A resume re-runs every earlier call of the same round (`dynamic_tool_node` runs a round in one graph step): an allowed `run_shell` before an ask-gated call runs twice. Root, today. | `p1.py loop`, `e_grant.py` (`deploy` ran twice) |
| F3 | Under the default `async` durability a crash mid-turn loses the whole turn, the user's message included. | `p4.py`, `p5.py`, `real.py` |
| F4 | Under `sync` a crashed child continues from the step it died in; only that step re-runs. | `real.py` |
| F5 | `sync` costs about the same as `async` (both write every step); `exit` writes once. | table below |
| F6 | After a crash during the spawn tool, the next turn does not re-run it: the tool node only runs calls on the last message, and the orphan repair (`graph/nodes.py:395`) patches what the model is sent. | `p4.py sync`, code |
| F7 | Cleanups that would delete a paused child: `_drop_child_thread`, `adelete_thread(parent)` (every `::sub::` id), and the one-time sweep on an old DB. `adelete_thread` commits before its prefix delete. | `memory/checkpointer.py:96-104,135` |
| F8 | Foreground spawns run as `BackgroundSubagent` tasks awaited with `policy.timeout_s`; `/stop` cancels the parent turn and the spawn tool then kills a running child. | `subagents/tool.py:306,333` |
| F9 | The TUI renderer `_approve` holds one `_approval_modal`; a turn end or `/stop` auto-denies it. | `tui/app.py:3589,3617` |
| F10 | Lost request through the real `run_subagent`: child asks before `ops:deploy`; result `completed`, parent gets `"I will deploy now."`, tool never ran, child checkpoints deleted. Same with `checkpointer=None`. | `a_spawn.py`, `a_nocp.py` |
| F11 | A node pauses at its first `interrupt()`; all interrupts in one node share one id; LangGraph replays resume values by order. | `c_two.py`, `review/idx.py` |
| F12 | A Textual modal opens from a cross-thread post with no turn running, inside a `@work` worker; outside one `push_screen_wait` raises `NoActiveWorker`. | `d_tui.py` |
| F13 | A child's hook runner holds only native `hooks.yaml`; plugin and SDK code hooks are top-level only (`graph/graph.py:402`), so a plugin's guard hook never sees a child's tool call. Claude Code runs settings and plugin hooks inside subagents, with `agent_id`/`agent_type` in the input. Child graphs and runners are cached and shared by concurrent runs; `SubagentStop` fires on the parent's runner (`orchestrator.py:829`). | code |
| F14 | **Misrouted answer, root, today.** Two ask-gated calls in one round; answer `allow_always`, then `deny`. Both ran (`deploy` twice), and durable grants now hold `custom:deploy` AND `custom:wipe`. Cause: grants load once at node start (`nodes.py:1199`) and save immediately (`:1385`); on resume the first call no longer asks, so the second call's `interrupt()` receives the first answer (F11). | `e_grant.py` |
| F15 | A child's gate reads its own thread's `tool_permissions` and durable grants keyed by the child's `agent_id` (`nodes.py:1190-1199`); the spawn ceiling reads the parent's. | code |

Cost on the real graph, scripted model, two calls per round, ms per step:

| Rounds, payload | `exit` | `async` | `sync` | rows | checkpoint bytes |
|---|---|---|---|---|---|
| 20, 2 KB | 13-15 | 15-16 | 16-18 | 49 | 3.3 MB |
| 60, 2 KB | 17-18 | 22-23 | 23 | 129 | 26 MB |
| 60, 8 KB | 19-23 | 27-32 | 30-32 | 129 | 94 MB |

## 3. Delivery

Six phases, one PR each, in order. Each ships alone.

| Phase | Delivers | Main files |
|---|---|---|
| 0 | Rest of the security fix (#258 shipped request ids and the gate/run split): one batched ask per round, pausing tools first in their pass; `sync` durability | `graph/nodes.py`, `graph/interrupts.py`, `runtime/runner.py`, `queue/worker.py`, front-end renderers |
| 1 | One approval queue per process (root and every child push, one modal answers); session grants shared by every agent | `graph/approvals.py` (new), `runtime/runner.py`, `subagents/orchestrator.py`, `subagents/tool.py`, `permissions/store.py`, `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/main.py`, `ziro_cli/commands/session.py` |
| 2 | Durable mailbox, spawn records, leases, journal, recovery | new `ziro/mailbox/`, `subagents/orchestrator.py`, `memory/checkpointer.py`, `graph/nodes.py` |
| 3 | Queue survives restart; typing badge; SDK polling | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/repl*`, `agent.py` |
| 4 | `permissionMode` and `hooks:` in child files; mode inheritance | `core/agent_profiles.py`, `skills/frontmatter.py`, `permissions/mode.py`, `subagents/orchestrator.py`, `hooks/` |
| 5 | Compiled children (SDK only) | `spec.py`, `sources/subagents.py`, `subagents/orchestrator.py` |

Phase 0 is urgent and independent of F45.

## 4. Phase 0: batched asks, pausing tools first, `sync`

**Shipped in #258:**
- a gate pass and a run pass inside the tool node;
- grants saved after the round has run;
- a **request id** on every prompt, echoed back by every driver through `resume_value`:
  - `permission:<call id>` and `hook:<call id>` for the tool node's own prompts;
  - `tool:<call id>:<digest>:<n>` for an interrupt raised inside a tool, named through a context variable the tool node sets. The digest hashes the prompt's content and `n` counts repeats of the same prompt, so two prompts from one call never share an id, and dropping an earlier prompt on a re-run cannot renumber a later one;
- `raise_interrupt` raises `MisroutedAnswer` when a replayed answer carries another request's id, or no id at all for a prompt that has one, and the node refuses that call with "call it again";
- the git summary check (a changed tree refuses the commit with "call it again").

Together these make any shift of replayed answers fail closed: a grant written by another agent while a turn is paused, a hook answering differently on the re-run, or two prompts for one call. No separate approval node is needed. A rare race costs the model one retry, never a wrong answer.

### 4.1 One batched interrupt per stage, answered by call id

- The gate pass collects every `ask` of the round into one interrupt, `kind=TOOL_PERMISSION`, `payload={"calls": [{call_id, tool, args (redacted), reason, options, git?}...], "request_id": "permission:<sorted call ids>"}`. Plugin `hitl` asks from `pre_tool` form a second batch with stage `hook`.
- A batch of one keeps today's top-level `tool`, `args`, `call_id`, `reason`, `options`.
- Drivers (`TurnRunner.run_turn`, the queue worker, the REPL loop) split a batch into single-call requests, ask each through their renderer, and resume with `{"answers": {call_id: InterruptResponse}, "request_id": ...}`. Front-ends keep seeing one call at a time. Headless applies its default per call.
- The node maps answers by call id. A call with no answer is denied, and answers for calls the batch did not ask are ignored.
- A replayed batch answer is accepted when its stage matches and its call ids cover every call the batch asks now. A call set can shrink between runs (a session grant from a child arrived while the root was paused, phase 1), and the answers for the calls still asking are kept. Answers are keyed by call id, so no answer can reach another call. A replayed answer that misses a call now asking is refused.
- `MAX_INTERRUPT_ROUNDS` counts one per batch.
- The batch offers `allow`, `allow_always` and `deny`. `allow_session` arrives in phase 1.

### 4.2 Pausing tools come first in their pass

- A tool-node pass handles calls up to, not including, the first interrupting call after position 0, then routes back to the tool node for the rest. An interrupting call is therefore always first in its pass, and no earlier call re-runs when it resumes (fixes F2).
- Which calls interrupt: preferred, any call that raises `GraphBubbleUp` at position k > 0 of a pass. The node keeps the results of calls 0..k-1, drops the interrupt, and routes back to `tools`, where call k runs first in the next pass. This covers SDK and plugin tools that interrupt without a tag. It depends on LangGraph accepting a swallowed interrupt, which the plan probes first. Fallback, if the probe fails: tag `ask_user_question`, `request_handoff` and `exit_plan_mode` at registration and split before them.
- The approval gate judges only the calls of the current pass. Each call is asked once, in the pass that runs it, so a plain `allow` from pass 1 is never asked again in pass 2.
- The media follow-up message and `PostToolBatch` run only on the pass that answers the round's last call.
- "Unanswered" means no `ToolMessage` after the latest AIMessage, matched by position, because providers repeat call ids. A round whose AIMessage has duplicate or empty call ids answers the duplicates with an error and runs only the first of each.
- Step budget: each extra pass is one graph step. A pass is added only by an interrupting call, so ordinary rounds cost what they do today.

### 4.3 `sync` durability

- Root turns (`TurnRunner._invoke`), queue jobs, the REPL and children pass `durability="sync"` (F3-F5).
- Children are still deleted when they finish (#241), and the per-turn prune is unchanged.
- `run_subagent` deletes the child thread on `CancelledError` too, since under `sync` a cancelled child would otherwise leave its thread behind.
- `AGENTS.md`'s line about children running `durability="exit"` is updated.

### 4.4 Tests

- #258's tests stay green.
- Two asks in one round raise one interrupt; answers apply by call id.
- A call before an interrupting tool runs once, and `test_grant_does_not_shift_an_answer_given_inside_a_tool` asserts `deploy` ran once.
- Media and `PostToolBatch` fire once per round.
- Duplicate call ids in one AIMessage never run twice.
- Headless default applies per call; an SDK handler sees one call at a time.
- A batch answer replayed after one of its calls was granted elsewhere still applies to the remaining calls.
- Git commit after a write in the same round is refused when the summary changed.
- Root crash mid-turn (subprocess + `os._exit`): the user's message is in the thread on relaunch.
- A cancelled child leaves no thread.

## 5. Phase 1: the approval queue, child requests, session grants

### 5.1 One approval queue per process

This is the event queue from section 1. Every agent pushes requests; one consumer, the root's front-end, answers them.

Naming: the queue belongs to the running process (one `TurnRunner`, kept across `/threads` switches). Session grants (5.2) belong to a `session_id`, which is the root thread. F59 keeps the two names apart.

- **Queue.** `ApprovalQueue`, one per `TurnRunner`, outliving turns. `push(req) -> Future[InterruptResponse]` adds a labelled request. The front-end consumes it.
- **Who pushes:**
  - the root's own prompts (`run_turn` sends its interrupts through the queue instead of calling the renderer directly);
  - every child: foreground, background and dispatched;
  - grandchildren, through the same queue;
  - later, F59 teammates.

  Children reach it through `ask_human = queue.push`, put in each turn's config and passed on to children. A child holds only the push side; nothing in a child can read or answer the queue.
- **Order.** The root's own requests first, then everyone else's in arrival order. No other priority applies:
  - A foreground parent cannot have a request queued while its child runs, because the spawn runs inside the parent's tool step, which waits for the child. So the parent-after-child order needs no rule.
  - A priority for children would only ever reorder background children's requests, and would let a busy background child (or an F59 teammate) push the root's prompt back indefinitely.
- **One prompt at a time.** The prompt on screen is never replaced. A request that arrives while one is shown joins the queue; the order above only decides which request comes *next*, after the shown one is answered or cancelled. This matters because one modal serves approvals, `ask_user_question` and handoff: replacing a question the user is typing into would drop their text, and a key press meant for the old prompt could answer the new one.
- **TUI.** One approval modal, with a counter "1 of N".
  - It opens from a `@work` worker (F12), so a background child's request between turns opens it too.
  - It answers the request it shows (by its sequence number), never whatever is first in the queue at the moment a key is pressed.
  - It closes when the queue is empty.
  - Threads: requests are pushed from the graph thread and from child tasks; the modal runs on the UI loop. The queue's state is guarded by a lock. The queue notifies the UI with `call_soon_threadsafe` (never `call_from_thread`, which blocks the graph thread and froze the TUI before, `app.py:1146-1160`), and each answer resolves its future on the loop that owns that future.
  - `/stop` cancels exactly the root turn's requests (the cancelled turn removes its own pending pushes) and those of the foreground children it kills. Background children's requests stay.
- **REPL.** `ChatSession` gets the queue and one shared line source: a single stdin reader thread that feeds both chat input and answers. `render_interactive` and the question prompt read from that source instead of calling `input()`, so a cancelled request never leaves an `input()` blocked and two threads never read stdin.
- **SDK.** A sync `on_interrupt` runs off the loop (`asyncio.to_thread`) in queue order; an async one is awaited.
- **Headless.** The consumer answers each request with the headless default. It starts when the session opens, not per turn, so a background child that asks after the turn ends (while `-p` drains background work) gets the default instead of waiting until teardown kills it.
- **Queue worker.** Jobs run without a front-end and carry no `ask_human`; their children get the headless default, reported in the result as below.
- **Child loop.** `run_subagent` loops while its child returns `__interrupt__`. It splits each request (4.1), labels it (`[agent_id, depth N] reason`, plus a `child` field with agent id, run id and depth; a grandchild's label is kept), awaits `ask_human`, and resumes the child with `Command(resume={interrupt id: answer})`. The child's own request ids (4.1) guard its replay.
- **No `ask_human`** (no front-end, or an SDK host without a handler): each request gets the headless default, and the result says so: "An approval request from this subagent was answered automatically with '<action>'; no one was asked."
- **Timing:**
  - A pause is not a model failure: no failover, no `_drop_child_thread`.
  - `policy.timeout_s` counts only time the child is not waiting for an answer. The run's clock records when a wait started, and the timeout loop re-arms on the remaining running time, so a request still open at the deadline does not count. The headless dispatch path (`run_subagents`) carries the same clock.
  - The `SubagentStop` continuation runs through the same loop.
  - A child that asks more than `max_child_requests` times (new `subagent_policy.yaml` key, default 50) gets denies from then on.
- **Restart.** A restart in phase 1 loses running and waiting children, as today (F6). Phase 2 recovers them.

### 5.2 Session grants (requirement 4, F15)

- **Options.**
  - `allow`: this call and, per `remember_default_scope`, the asking agent's own thread, as today.
  - `allow_session`, labelled "Allow for this session, all agents".
  - `allow_always`: the asking agent, durable.
  - `deny`.

  Plain `allow` never grants other agents.
- **Storage.** The permissions store, under `("session_grants", session_id)`, key `grant_key`, value `{granted_by, created_at}`.
  - `session_id` is `configurable["session_id"]`, defaulting to the root thread id. Children inherit it, and a team (F59) shares one.
  - Only an answer with `source == "human"` writes one; the headless default and `CHAT_ONCE_INTERRUPT_DEFAULT` never do.
  - An SDK `on_interrupt` handler reports its own `source`, and `InterruptResponse` defaults to `"human"`. The SDK docs say that a handler answering without a person must return `source="policy"`, or its `allow_session` answers become session grants. ziro cannot tell a person from code in a host's handler.
  - A grant lasts until the root thread is deleted (it survives restarts), and the prompt help text says so.
- **Order.** Session grants are a separate input to the gate path: `_f06_verdict`, then `apply_mode`/`_apply_mode`, then `evaluate`. `evaluate` checks them after the dangerous defaults and the deny rules, before `ask`. Durable and thread grants keep today's place, since they come from the asking agent's own policy. The same input reaches the LSP read rule (`permissions/mode.py`), the git-commit grant check in `_f06_verdict`, and `mcp_hook_access`.
- **Ceiling.** The spawn ceiling (`ceiling_withheld`) takes session grants as the same separate input, checked after deny rules. A session grant can let a later child hold a tool a HITL-gated parent would otherwise withhold, exactly as if the root had granted it, but never past a deny. Session grants are never added to `resolve_parent_rights`.
- **Allow always** stays under the asking agent's own `agent_id`.
- Destructive git approvals are never stored.

### 5.3 Tests

- **Lost request:** the F10 regression (fails today).
- **Child requests:**
  - A foreground child's request reaches the modal labelled, and its tool runs once after `allow`.
  - A deny keeps the child running.
  - A background child's request opens the modal between turns.
  - Two dispatched children's requests show one at a time, in arrival order.
  - A grandchild's request keeps its label.
  - The root's own request is shown before earlier background children's requests.
  - A request arriving while another is shown waits; the shown prompt stays, and text typed into a question is not lost.
  - Pushing from the graph thread while the modal is open does not block the graph thread.
- **Stop and limits:**
  - `/stop` cancels the root's and killed foreground children's requests, leaves background ones, and leaves no child thread.
  - A child waiting longer than `timeout_s` is not timed out, including when the request is still open at the deadline.
  - In `-p`, a background child that asks after the turn ends gets the headless default.
  - REPL children's requests are asked through the shared line source.
  - With no `ask_human`, the result says the default was used.
  - The 51st request from one child is denied.
  - A cancelled REPL request does not swallow the next input line.
- **Session grants:**
  - `allow_session` from a child lifts the root's and a sibling's next ask; plain `allow` does not.
  - A headless default never writes a session grant.
  - A deny rule beats a session grant, in the gate and in the ceiling.
  - A session grant never reaches `resolve_parent_rights`.
  - Rows are dropped with the root thread.

## 6. Phase 2: durable mailbox, spawn records, recovery

### 6.1 Storage

New tables beside the checkpoints, through a `MailboxStore` with a SQLite
implementation (own `aiosqlite` connection to `checkpoints.db`, WAL mode,
`busy_timeout`) and a Postgres implementation with a migration. Production
mode also gets a `RetainingPostgresSaver` that deletes `::sub::` threads, as
the SQLite saver does.

```
mailbox(id, data_dir, user_id, session_id, root_thread, sender, recipient,
        kind, payload, request_id, batch_request_id, call_id, status, answer,
        answered_by, child_thread, interrupt_id, created_at, expires_at,
        applied)
spawn_record(run_id, data_dir, user_id, session_id, root_thread,
             parent_thread, parent_ai_message_id, parent_position,
             parent_agent_id, agent_id, task, depth, attempt, model, provider,
             route, effort, response_format, configurable, ceiling_rights,
             status, owner, lease_until, created_at)
tool_journal(thread_id, ai_message_id, position, qname, read_only, state,
             result, started_at)
```

- `configurable` stores every key of the child's config except an explicit
  list of live objects (`lsp_manager`, `skill_library`, `event_channel`,
  `ask_human`, `mailbox`), which are rebuilt. A test compares the stored keys
  against the real `child_config` minus that list, so a new key is never
  silently dropped.
- `ceiling_rights` is the set the child was allowed at spawn; recovery
  re-evaluates the ceiling and keeps the intersection, so rights only narrow.
- `parent_ai_message_id` and `parent_position` name the spawn call. A spawn
  tool that re-runs (an SDK host resuming after a restart) looks up its
  record before starting and attaches to the existing child instead of
  starting a second one.
- A batch is stored as one row per call: `request_id` is the split request's
  id (`permission:<call id>`), `batch_request_id` the child's interrupt id
  (`permission:<sorted call ids>`), `call_id` the call. Recovery matches
  `batch_request_id` against the child's pending interrupt and resumes once
  every call of the batch has an answer.
- Rows back the phase 1 `ApprovalQueue` for children's requests: every push
  from a child writes a row first, and those rows are put back in the queue on
  restart. The root's own prompts get no row: after a restart the root's turn
  is re-run from its checkpoint and asks again. There is one consumer, so a
  request is never shown twice.
- `status`: mailbox `pending|answered|expired|cancelled`; spawn
  `running|paused|done|error`.
- Writes commit before anything waits on them. Claims are `UPDATE ... WHERE
  status='pending'` with a row-count check.
- Deleting a root thread deletes its rows, records and journal entries, then
  its checkpoints, in that order, so a crash in between leaves no paused child
  without its thread.
- Access from the TUI's loop goes through `run_coroutine_threadsafe` onto the
  graph loop (the store's connection and the per-row waiters belong to it),
  as other TUI calls into the engine do.

### 6.2 Ownership leases

Each process has an owner id (host, pid, boot id, and a random nonce, so a
reused pid never matches an old owner). It heartbeats
`lease_until = now + 30 s` on the records it drives every 10 s. Another
process may take over a record only with `UPDATE ... WHERE lease_until <
now`, or when the owner is on the same host and boot and its pid is gone, so
a quick restart does not wait out the lease. Every write by the driver is
fenced: `... WHERE run_id=? AND owner=?`; a process that slept past its lease
finds its writes rejected, stops driving, and leaves the child to the new
owner through its row.
- The heartbeat runs on a dedicated thread with its own database
  connection, not on the event loop. Probe: with a blocking prompt (REPL
  `input()`, a sync SDK handler) an event-loop heartbeat stalled for the
  whole 1.5 s answer and lost a 0.3 s lease; a thread heartbeat kept a gap
  of 0.10 s.
- Paused records are renewed like running ones.
- Before each mutating tool call a child checks that its process still owns
  the record; if not it stops before the call (journal writes are fenced
  the same way). Ownership requires both a successful last renewal and less
  than the lease minus a margin since that renewal, measured on the monotonic
  clock, so a process that was suspended past its lease does not trust a
  stale result. A second TUI or a `ziro -p` run
on the same workspace therefore never drives or auto-denies a live session's
children. When recovery skips a record because its lease is live, it
schedules one retry for when the lease runs out.

### 6.3 Who may answer

| Kind | Answered by |
|---|---|
| `permission`, `question`, `handoff`, `plan_approval` | a human via the root front-end; the headless default (deny, reject, or `CHAT_ONCE_INTERRUPT_DEFAULT`); or expiry. A child's `exit_plan_mode` (phase 4 `permissionMode: plan`) is a `plan_approval` row answered by the human until teams |
| `shutdown`, `message`, `idle` | reserved for teams (section 12) |

Enforced in `ziro/mailbox/rules.py`. Children hold no answer API; it lives on
the root's consumer (`TurnRunner`, the SDK).

### 6.4 A child asks (on top of phase 1)

1. The child pauses on its own checkpointed thread (`sync`).
2. `run_subagent` writes one mailbox row per call (child thread, interrupt
   id, `batch_request_id`, `call_id`) and sets the record `paused`. The
   child's own `raise_interrupt` already fired `notification`, so the push
   does not fire it again.
3. The request goes through the session's `ApprovalQueue` (5.1), now backed
   by the row. The answer is claimed onto the row; whichever answer claims it
   first wins (the human, expiry, or a recovering process), and the waiter
   reads the row.
4. It resumes the child (`Command(resume={child interrupt id: answer})`) and
   marks the row `applied`.

### 6.5 Expiry

`expires_at = created_at + request_timeout_s` (new `subagent_policy.yaml`
key, default 1800 s; untrusted projects may only lower it). Expired rows
resolve to the headless default with `answered_by="timeout"`.

### 6.6 Recovery

Recovery runs when a root thread is opened (launch, resume, `/threads`
switch), for that thread only, in its own workspace (`data_dir`, `user_id`
match), and only for records whose lease has expired:

- answered, not applied: read the child's pending interrupt; if its request
  id equals the rows' `batch_request_id` and every call of the batch is
  answered, resume once with all the answers; otherwise the child had already
  moved on, so mark the rows `applied` and post its new request. Interrupt
  ids alone cannot tell two requests of one node apart (F11);
- pending: keep waiting; the front-end shows it;
- `running`: continue with `ainvoke(None, child_config)`; the journal guards
  its last round.

Each child is driven by exactly one owner in the process, through one
registry of runs: if its parent is being resumed and its spawn call re-runs,
that spawn call reattaches to the child (6.1) and receives its result as the
tool result; otherwise recovery drives it and delivers a notice. Never both.
Recovery walks records deepest first, so a reattaching parent finds its child
already registered.

A child that recovery drives sends its result to its own parent thread
(`spawn_record.parent_thread`) as a notice for that thread's next step: the
root through the `on_subagent_done` path, a parent that is itself a child
when that child resumes (F6: the original spawn call was closed). Children are
rebuilt from the record: the ceiling is re-evaluated (rights only narrow) and
an untrusted project re-applies its trust rules. A record whose profile is gone
becomes `error`, its rows are cancelled and the parent gets an error notice.

### 6.7 Journal (moved here from phase 0)

- Key: `(thread_id, ai_message_id, position)`; providers repeat call ids.
- Before a call runs: `started`; after: `finished` plus its final
  `ToolMessage`. A tool that raises an interrupt: `interrupted`.
- On a re-run of a round: `finished` calls replay their stored result;
  `interrupted` calls run again (LangGraph resumes them);
  `started` calls (the process died during them) re-run only if known
  read-only, otherwise get `"This call was cut off by a crash; whether it took
  effect is unknown. Check before retrying."`.
- Known read-only: built-ins tagged `read_only=True` at registration (fs
  reads, rag and skill search, memory reads, web search and fetch, task list
  reads, `read_subagent`), and MCP tools whose `readOnlyHint` is true (captured
  at MCP ingest; not stored today). Everything else, including memory writes, is
  treated as mutating.
- `spawn_subagent` and `dispatch_subagents` are re-runnable: a `started`
  spawn re-runs and attaches to its existing child through the spawn record
  (6.1) instead of getting the cut-off message.
- A `finished` entry stores the call's full result: the `ToolMessage` and,
  for a `Command` result, its whole `update` (`subagent_runs`, `todos`,
  `active_tools`), so a replay restores state as well as text.

### 6.8 Step budget

`recursion_limit` for a resumed or recovered child is
`child_recursion_count_default` minus the steps already taken, read from the
child checkpoint's `step` metadata.

### 6.9 Cleanup and stop (F7, F8)

`_drop_child_thread`, `adelete_thread(parent)` and the old-DB sweep skip a
`paused` child unless its root thread is being deleted. `kill_subagent`
cancels the child's rows. `/stop` kills running foreground children (today's
behaviour) and cancels their rows; background children and their open
requests survive the turn.

### 6.10 Tests

Restart while paused (subprocess kill, relaunch, answer, parent notice);
restart while running mid-step (continues; a non-read-only call is not
re-run); two processes on one workspace (the second never drives or answers
the first's children); expiry; parent thread delete removes rows, records,
journal, checkpoints; a recovered `-p`-spawned plugin agent stays toolless
(`plugins_headless`); repeated call ids across rounds do not replay a stale
result; a crash between resuming a child and `mark_applied` never resumes the
child's next prompt with the old answer; a same-host restart recovers without
waiting out the lease; a writer whose lease was taken has its writes
rejected; an SDK resume after a restart attaches to the existing child.

## 7. Phase 3: restart-durable queue, SDK polling, between-turn polish

Phase 1 already shows every request, root and child, through one queue and
one modal. Phase 3 adds:

- After a restart, children's pending rows (6.1) go back in the queue and the
  modal opens for them when the thread is opened. The root re-asks its own
  prompts by resuming its turn.
- TUI: a footer badge "N requests (ctrl+r)" when a request arrives while the
  user is typing, so the modal opens on the key instead of stealing focus.
- REPL: pending requests from before a restart are shown at the prompt before
  input is read.
- SDK: `Agent.requests()` and `Agent.answer(id, resp)` for hosts that poll
  instead of passing `on_interrupt`.
- Tests: restart with two pending requests reopens them in order; the badge
  appears while typing and the key opens the modal; SDK poll and answer.

## 8. Phase 4: `permissionMode` and `hooks:` in child files

### 8.1 Mode inheritance

Today a child runs with no mode (`permissions/mode.py:94`). A child inherits
the parent's resolved mode unless its file sets `permissionMode`:

| Claude Code value | Ziro |
|---|---|
| `default`, `manual` | `passthrough` |
| `plan` | `readonly` |
| `dontAsk` | an `ask` resolves to deny |
| `acceptEdits` | new preset `accept_edits`: `fs_write:*` allowed inside the workspace, shell still gated |
| `auto` | `auto` |
| `bypassPermissions` | ignored |

Parent in `readonly`: the child stays `readonly`. Parent in `auto`: the child
runs `auto`. Otherwise the child's value applies; the spawn ceiling stays the
hard limit. Plugin children ignore the field; an untrusted project's value is
honoured only toward stricter.

### 8.2 `hooks:` frontmatter

- Parsed by `skills/frontmatter.py::_hooks`, converted by `hooks/cc.py`.
- Built into the child's runner at compile time. The `get_child_graph` cache
  key gains a digest of the child's hooks, the root's plugin gate and active
  plugin ids, `plugins_headless`, and the identity of the root profile's code
  hooks, so concurrent runs, a headless run beside a TUI run, or two SDK
  `Agent`s in one process never share a runner with the wrong hooks.
- The file's `Stop` hooks fire as `SubagentStop` from `run_subagent` (where
  `SubagentStop` fires today), scoped to that child.
- Session hooks run inside children, as in Claude Code (F13). The child's
  runner gets the session's native `hooks.yaml`, enabled plugin hooks (same
  trust gate and headless rule as the root: `_fold_plugin_hooks` with the
  root's plugin gate and `plugins_headless`) and SDK code hooks, plus its own
  block. Plugin and code hooks fire only tool-level events in a child:
  `pre_tool`, `permission_request`, `permission_denied`, `post_tool`,
  `post_tool_batch` (and the task events); native hooks keep the events they
  fire in a child today. Session-level events stay with the root:
  `session_start`, `session_end`, `pre_turn`, `post_turn`, `pre_compact`,
  `post_compact`, `notification`; a child's start and end fire
  `subagent_start`/`subagent_stop` on the parent, as today.
- Hook input inside a child carries `agent_id` and `agent_type` (D51), so a
  hook can tell a child's call from the root's.
- `build_hook_runner(top_level=False)` builds this runner; plugin skill
  frontmatter hooks (D35) stay root-only, since they belong to a thread.
- An SDK code hook is called from the child's turn the same way as from the
  root's; the deciding-subscriber loop rule (`hooks/events.py`) already covers
  a child running on the root's loop.
- Cost: one hook process per matching child tool call, as in Claude Code.
- Trust: a project child's hooks need a trusted project; untrusted: the child
  runs without them, with a log line. Plugin children ignore the field.

### 8.3 Tests

Mode table; parent-plan pins child; `bypassPermissions` ignored; two
concurrent runs of one child with different hook files do not cross; a file
`Stop` hook fires once per run; untrusted project skips the file's hooks;
native, plugin and SDK code `pre_tool` hooks see a child's call with
`agent_id`; a plugin `PreToolUse` deny refuses a child's call; an untrusted
or gate-denied plugin's hooks stay out of children; headless keeps plugin
shell hooks inert in children; `pre_turn` and `session_start` do not fire for
a child.

## 9. Phase 5: compiled children (SDK only)

- `AgentSpec.compiled: CompiledStateGraph | None` registers a child whose
  graph is supplied.
- Spawn still applies depth, caps, allowlist, ceiling; the supplied graph gets
  the ceiling-filtered registry view in `configurable["registry"]` and must use
  it (documented; ziro cannot inspect a foreign graph).
- A HITL-gated parent cannot spawn a compiled child that declares a shell or
  write tool the ceiling would withhold.
- Its final message folds back as the usual `ToolMessage`; its interrupts go
  through the mailbox.
- Droppable without touching phases 0-4.

## 10. Security and error handling

| Case | Behaviour |
|---|---|
| Answer for one call applied to another | Batches answered by call id; every replayed answer checked against its request id (section 4), a mismatch or a missing id refuses the call (#258, 4.1) |
| A grant written while a turn is paused | Shifts replayed answers; caught by the request id check, the call is refused and retried |
| Two prompts at once | One queue, one modal; the shown prompt is never replaced (5.1) |
| An agent answering its own request | Children hold only the queue's push side |
| A grant reaching further than meant | Only an explicit, human `allow_session` writes a session grant; it is checked after deny rules, never widens `resolve_parent_rights`, and "always" grants stay with the asking agent (5.2) |
| A guard hook missing a child's call | Plugin and code hooks run in children (8.2) |
| Child answering a request | No answer API in a child; rules table rejects agents for human kinds |
| Child with shell forging an answer row | Known limit, as for the durable grants store today; closed later by signing rows with an F57-held key or by the F53 sandbox |
| Second process on the same workspace | Leases with fenced writes (6.2) |
| Recovery resuming with a stale answer | `batch_request_id` checked against the child's pending interrupt (6.6) |
| A recovered child driven twice | One run registry: reattach or recovery, never both (6.6) |
| An automated SDK handler writing session grants | Documented: such a handler returns `source="policy"` (5.2) |
| A re-run spawn tool starting a second child | Spawn record keyed by the parent's call (6.1) |
| Recovery in the wrong project | Rows scoped by `data_dir` and `user_id`; recovery only on thread open |
| Recovered plugin agent gaining tools | All non-live config keys restored (6.1) |
| Request never answered | Expires to the headless default |
| Mailbox write fails | The request resolves to deny with a notice |
| Crash during a non-read-only call | Not re-run; the model is told the outcome is unknown |

## 11. Owner decisions

Settled 2026-11-04:

1. **Grants**: an explicit "allow for this session, all agents" covers every
   agent of the session, whichever agent asked; plain "allow" stays with the
   asking agent's thread; "allow always" stays with the asking agent (5.2).
   Close to Claude Code, with the session-wide scope made explicit.
2. **Hooks**: session native, plugin and SDK code hooks run inside children
   for tool-level events (8.2). Matches Claude Code; replaces the root-only
   rule from #169.
3. **Headless**: `CHAT_ONCE_INTERRUPT_DEFAULT` (or the per-kind default when
   unset) answers children's requests too, one rule for every agent (4.2,
   6.3).

## 12. Forward compatibility with agent teams

| Team need | Where it lands | Change needed |
|---|---|---|
| Teammate permission prompts in the lead session | `permission` rows, the phase 1 queue | none; the lead keeps working while a teammate waits, because no request nests in the lead's graph, and the lead's own prompts go first (5.1) |
| Grants shared across the team | session grants keyed by `session_id` (5.2) | the team shares one `session_id`; the queue (per process) and the grant scope (per `session_id`) get distinct names |
| Plan approval to the lead | `plan_approval` kind | capped by the lead's ceiling: `exit_plan_mode` (`modes/tools.py:88-96`) grants no right the lead could not approve itself; a plan that needs more goes to the human |
| Messages between teammates | `message` rows to a teammate's address, delivered at a safe point (F58's steer path) | receive rights per address, replacing "only the root consumer reads" |
| Shutdown | `shutdown` kind, answered by the addressed teammate | as above |
| Idle notice with the final answer | `idle` row to the lead | none |
| Survives restart | `sync`, leases, journal, recovery | teammates get a `team_member` table (long-lived, no depth or single task) instead of `spawn_record` |
| No nested teams | teammates get no team tools | none |

Still owned by the team spec: the shared task list with an atomic claim, and
the `TeammateIdle`, `TaskCreated`, `TaskCompleted` hook events.

## 13. Verification

Each phase: `uv run pytest` and `uv run mypy .` clean. Phase 0: the F14 and F2
regressions plus the subprocess root-crash test. Phase 2: subprocess crash,
restart and two-process tests. Phase 3: TUI pilot tests and Linux snapshots.
A live check on one provider after phase 3: a child asks, approve in the TUI,
restart while paused, answer after relaunch.
