# Child approvals, durable mailbox and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
mailbox, restart rules); revised after an independent review on 2026-11-04;
owner decisions settled 2026-11-04 (section 11); revised again after a
three more independent reviews on 2026-11-04: request ids on
every prompt (shipped in #258, no separate approval node), one approval queue
per process answered first come first served with the shown prompt never
replaced, session grant order, fenced leases renewed from a thread; and
after the fourth and fifth reviews on 2026-11-05: tagged pausing tools with a
runtime safety net, a deny that always applies, content digests in prompt
ids, `resume_pending()` for the root, queue restore moved to phase 2, the
REPL on `ReplInput`, and a Windows-safe dead-owner check. The F14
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
   agent asked; "allow always" stays with the agent that asked. No grant of
   any kind overrides a deny rule (today durable and thread grants are
   checked before deny rules; phase 1 moves the deny check first) or lifts a
   tool past the spawn ceiling, and a destructive git approval is for one
   call only.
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
| 2 | Durable mailbox, spawn records, leases, journal, recovery, queue restore after restart | new `ziro/mailbox/`, `subagents/orchestrator.py`, `memory/checkpointer.py`, `graph/nodes.py` |
| 3 | Typing badge; SDK polling | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/repl*`, `agent.py` |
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

Together these make any shift of replayed answers fail closed: a grant written by another agent while a turn is paused, or two prompts for one call. Phase 0 adds a content digest to the `permission:` and `hook:` ids (4.1), so a hook that rewrites a call's arguments differently on the re-run also fails closed instead of approving arguments the person never saw. No separate approval node is needed. A rare race costs the model one retry, never a wrong answer.

### 4.1 One batched interrupt per stage, answered by call id

- The gate pass collects every `ask` of the round into one interrupt, `kind=TOOL_PERMISSION`, `payload={"calls": [{call_id, tool, args (redacted), reason, options, git?, ask_id}...], "request_id": <batch id>}`. Plugin `hitl` asks from `pre_tool` form a second batch with stage `hook`.
- **Id format.** Each ask has `ask_id = "<stage>:<call id>:<digest>"`; the digest is a short sha256 over `(ai_message_id, position, tool, args as shown, reason, options)`. Including the round's `ai_message_id` and the call's position means a later round that repeats a call id with the same arguments (providers repeat ids) never matches an old answer. The batch id is `"<stage>-batch:" + sha256(sorted ask_ids)`; a batch of one uses its single `ask_id` as the batch id, so it equals what `request_permission` produces for the same call.
- A batch of one keeps today's top-level `tool`, `args`, `call_id`, `reason`, `options`.
- Drivers (`TurnRunner.run_turn`, the queue worker, the REPL loop) split a batch into single-call requests, ask each through their renderer, and resume with `{"answers": {call_id: InterruptResponse}, "request_id": ...}`. Front-ends keep seeing one call at a time. Headless applies its default per call.
- The node maps answers by call id. A call with no answer is denied.
- **The gate's inputs are a snapshot taken when the round starts.** When the agent node produces an AIMessage with tool calls, it stores `round_snapshot = {ai_message_id, grants, mode}` in state (replaced each round, so only the latest is kept): `grants` is the asking agent's durable grants plus the session's grants (phase 1), `mode` the resolved permission mode. No timestamps are involved: store timestamps are second-precision, reset on re-save, and on Postgres come from another clock.
  - The gate uses `snapshot.grants ∩ current grants`, plus thread grants from state and any grant this round wrote itself in an earlier pass. A grant added since the round started (by another agent, or on a child's prompt) is ignored for this round, so the set of calls that ask is the same on every re-run of a pass, a replayed batch answer matches its batch exactly, and a `deny` the person gave is never lost. A grant revoked since the round started is honoured at once: its call starts asking, the batch changes, and the request id check refuses the replayed answer, so the model calls again and is asked (fail closed).
  - The gate uses `snapshot.mode`, so switching mode (shift+tab) while a prompt is open cannot change which calls ask in this round; it applies from the next round.
  - A `permission_request` or `pre_tool` hook's verdict is not snapshotted. Hooks must answer the same way on a re-run (documented); if one does not, the content digest or the batch id changes and the replayed answer is refused.
  - A thread with no snapshot for the current AIMessage (paused before the upgrade) uses the current grants and mode, as today.
  - Applying replayed denies to calls that no longer ask cannot work instead: when every call of a batch was granted meanwhile, no prompt runs on the re-run and the stored answers are never read.
  - The cost: a prompt already shown stays asked even if a grant arrived while it waited.
  - All stored timestamps in F45's own tables and values are UTC (epoch seconds); front-ends convert to local time for display.
- **Ids bind content and round** (format above). A hook that rewrites the arguments on the re-run changes the digest, so the replayed answer is refused.
- **One resume-value builder.** `batch_resume_value(batch_request_id, answers)` builds the batch resume value with the ids inside `payload` (`{"action", "payload": {"answers": {call_id: response}, "request_id": ...}, "source"}`), the shape `raise_interrupt` reads. Drivers and phase 2 recovery both use it; nothing builds the shape by hand.
- A replayed batch answer is accepted only when its id matches the batch exactly (stage, call ids and per-call digests). Matching reads the resume value's `answers`, never a parsed id string (call ids may contain commas).
- `MAX_INTERRUPT_ROUNDS` counts one per batch.
- Behaviour change: two calls to the same tool in one round are both in the batch and both asked. Today the second is skipped after a thread-scoped allow of the first (`nodes.py` gate loop). The batch shows them together, so the cost is one more answer in the same prompt.
- The batch offers `allow`, `allow_always` and `deny`. `allow_session` arrives in phase 1.

### 4.2 Pausing tools come first in their pass

- A tool-node pass handles calls up to, not including, the first interrupting call after position 0, then routes back to the tool node for the rest. An interrupting call is therefore always first in its pass, and no earlier call re-runs when it resumes (fixes F2).
- **Which calls interrupt: tags.** `ask_user_question`, `request_handoff` and `exit_plan_mode` are tagged interrupting at registration (tool metadata `ziro_interrupts: True`). Before the gate runs, the node computes the pass from the tags: calls up to, not including, the first tagged call after position 0. The gate then judges exactly the calls of that pass.
- **Safety net for untagged tools.** An SDK or plugin tool can call `interrupt()` without a tag. If the call at position k > 0 **within the current pass** raises `GraphInterrupt` (only that class; `ParentCommand` and other `GraphBubbleUp` signals propagate unchanged), the node keeps the results of the pass's calls before it, drops the interrupt, and routes back to `tools`, where that call is first (position 0) of the next pass. A review probe confirmed LangGraph 1.2.12 accepts this under `sync`, `async` and `exit`, with earlier calls run once. The costs: calls after an untagged pausing tool were already gated in the first pass and are gated again in the next, so they may be asked twice; and the untagged tool's own code before its `interrupt()` runs three times instead of two. Never a wrong answer or a repeated action of an earlier call.
- The node ends a pass early by setting an explicit flag in its update (`pass_ended_early`), and `_route_after_tools` routes back to `tools` on that flag. It does not infer "calls remain" from missing `ToolMessage`s, which would loop to the recursion limit on a tool that returns a `Command` with no message.
- The approval gate judges only the calls of the current pass. Each call is asked once, in the pass that runs it, so a plain `allow` from pass 1 is never asked again in pass 2 (except after an untagged pausing tool, above).
- The media follow-up message and `PostToolBatch` run only on the pass that answers the round's last call.
- "Unanswered" means no `ToolMessage` after the latest AIMessage, matched by position, because providers repeat call ids. A round whose AIMessage has duplicate or empty call ids answers the duplicates with an error and runs only the first of each.
- Step budget: each extra pass is one graph step. A pass is added only by an interrupting call, so ordinary rounds cost what they do today.

### 4.3 `sync` durability

- Root turns (`TurnRunner._invoke`), queue jobs, the REPL and children pass `durability="sync"` (F3-F5).
- Children are still deleted when they finish (#241), and the per-turn prune is unchanged.
- A child built without a checkpointer cannot be resumed (`Command(resume=...)` raises `RuntimeError` without one; review probe). From phase 1, `run_subagent` gives such a child a private `InMemorySaver` for the life of the run, so its requests can be resumed in-process; it is not durable.
- `run_subagent` deletes the child thread on `CancelledError` too, since under `sync` a cancelled child would otherwise leave its thread behind.
- `AGENTS.md`'s line about children running `durability="exit"` is updated.

### 4.4 Tests

- #258's tests stay green except two that phase 0 rewrites on purpose: `test_in_tool_answer_for_another_request_is_refused` (with the snapshot the grant written while paused no longer shifts anything, so the call runs once with its own answer) and `test_grant_does_not_shift_an_answer_given_inside_a_tool` (tightened: `deploy` runs once).
- `MAX_INTERRUPT_ROUNDS` counts one per batch.
- Two asks in one round raise one interrupt; answers apply by call id.
- A call before an interrupting tool runs once, and `test_grant_does_not_shift_an_answer_given_inside_a_tool` asserts `deploy` ran once.
- Media and `PostToolBatch` fire once per round.
- Duplicate call ids in one AIMessage never run twice.
- Headless default applies per call; an SDK handler sees one call at a time.
- A grant written by another agent while the root is paused does not change which calls of the round ask; the replayed answers, including a deny, apply to their calls.
- A hook that rewrites a call's arguments on the re-run gets its replayed approval refused.
- An untagged SDK tool that interrupts at position 1: call 0 runs once.
- A tool returning a `Command` with no message does not loop.
- Git commit after a write in the same round is refused when the summary changed.
- Root crash mid-turn (subprocess + `os._exit`): the user's message is in the thread on relaunch.
- A cancelled child leaves no thread.

## 5. Phase 1: the approval queue, child requests, session grants

### 5.1 One approval queue per process

This is the event queue from section 1. Every agent pushes requests; one consumer, the root's front-end, answers them.

Naming: the queue belongs to the running process (one `TurnRunner`, kept across `/threads` switches). Session grants (5.2) belong to a `session_id`, which is the root thread. F59 keeps the two names apart.

`session_id` is set explicitly in every root config: `TurnRunner`, `ChatSession` (REPL) and the queue worker put `configurable["session_id"] = <root thread id>`, and `run_subagent` copies it into `child_config`. There is no fallback key beyond `thread_id`.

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
  - It closes when the queue is empty, and also when the item it shows leaves the queue (cancelled by `/stop` or a killed child): `_on_queue_change` closes an open modal whose `seq` is no longer queued, without a key press, as today's `_close_approval_modal` does for a stopped turn.
  - Cancelling the current item clears `current` and notifies subscribers, so the next `next()` never hands back a dead item.
  - One opener: `_on_queue_change` sets an `opening` flag synchronously before starting the `@work` worker, and the worker is the only place a modal is opened (including after an answer). Two quick notifications never open two modals.
  - Model-switch and pending-macro approvals (`switch_model(approve=...)`, `finish_pending_macro(approve=...)`) go through the queue too: `_approve` and `_approve_cross` stay as thin wrappers over `queue.push(req, depth=0)`, so nothing in the TUI can open a second approval modal.
  - Threads: requests are pushed from the graph thread and from child tasks; the modal runs on the UI loop. The queue's state is guarded by a lock. The queue notifies the UI with `call_soon_threadsafe` (never `call_from_thread`, which blocks the graph thread and froze the TUI before, `app.py:1146-1160`), and each answer resolves its future on the loop that owns that future.
  - Resolving a future checks `if not fut.done()` inside the callback, and `call_soon_threadsafe` on a closed loop (`RuntimeError`) is suppressed, as `_on_event_cross` does (`app.py:1159`). Neither may reach stderr from the graph thread (AGENTS.md).
  - `/stop` cancels exactly the root turn's requests (the cancelled turn removes its own pending pushes) and the requests of the exact runs it kills (by run id, not by lineage prefix). A killed foreground child's background grandchildren keep running (they are registered under the child's thread), so their requests stay. Background children's requests stay.
- **REPL.** `ReplInput` (`ziro_cli/repl_input.py`) is already the REPL's only terminal reader and has an `ask()` path that prints a question while a chat read is in flight and routes the next line to it. The REPL reuses it:
  - A consumer task runs for the whole session (started with the session, like headless), rendering each request with `render_interactive(req, read_line=repl_input.ask)` off the loop. It cannot be the prompt loop: the REPL awaits the whole turn (`main.py`), so a child asking mid-turn would deadlock against a consumer that only runs between turns.
  - `ReplInput.ask` serves one request at a time, in arrival order: a second `ask()` waits until the first is answered or cancelled, instead of overwriting it. Today a background child's question could take the line typed into `/plugins config`'s secret prompt (review probe), sending a secret into the model's context and leaving the command blocked.
  - Command prompts that read through `ReplInput` (`/plugins config` and other `builtins.py` prompts) also go through the `ApprovalQueue` (as root items), so the consumer never asks while a command prompt is open.
  - `ReplInput.cancel_request()` drops a pending `ask()` when its item is cancelled, so the next typed line goes to chat.
  - A `/stop` line typed while a background child's request is shown between turns cancels nothing (there is no turn) and is not taken as an answer; the request stays.
  - If a render raises after its item was cancelled, the consumer drops the error (logged to the file) and moves on.
  - A `/stop` line typed while a request is shown stops the turn (cancels it) instead of answering the request.
  - Macro approvals (`main.py`) and model-switch approvals (`builtins.py`) also go through the queue, so nothing else calls `console.input` while `ReplInput` reads.
- **SDK.** A sync `on_interrupt` runs off the loop (`asyncio.to_thread`) in queue order; an async one is awaited.
- **Headless.** The consumer answers each request with the headless default. It starts when the session opens (`TurnRunner.open_session`, inside the existing `async with runner.session()` in `print_once`), not per turn. A background child that asks after the turn ends gets the default while `-p` drains background work; that drain runs only with `auto_reinvoke` on (`runner.py`), otherwise teardown kills background children as today.
- **Queue worker.** Jobs run without a front-end and carry no `ask_human`; their children get the headless default, reported in the result as below.
- **Child loop.** `run_subagent` loops while its child returns `__interrupt__`. It splits each request (4.1), labels it (`[agent_id, depth N] reason`, plus a `child` field with agent id, run id and depth; a grandchild's label is kept), awaits `ask_human`, and resumes the child with `Command(resume={interrupt id: answer})`. The child's own request ids (4.1) guard its replay.
- **Note on automatic answers.** Whenever a child's request is answered by anything other than a person (`resp.source != "human"`: no `ask_human`, the headless consumer, a worker job, the request limit, expiry), the result says so: "An approval request from this subagent was answered automatically with '<action>'; no one was asked." This covers `-p`, where children do have an `ask_human` but its consumer is the headless default.
- **Timing:**
  - A pause is not a model failure: no failover, no `_drop_child_thread`.
  - No failover after a resume: once a child has been resumed from a request (or has run any tool), a model error ends the run with `error` instead of failing over to a fresh thread, which would re-run calls the person already approved.
  - `policy.timeout_s` counts only time the child is not waiting for an answer.
    - Each run has a clock; a wait pauses its own clock and every ancestor's, since the clocks travel with the lineage. A grandchild waiting for the person therefore never times out its parent's spawn at the root.
    - The foreground timeout loop waits on a "deadline or wait-state changed" event, never a fixed remaining time, so it cannot spin when the deadline has passed while a wait is open.
    - The headless dispatch path (`run_subagents`) has no timeout today and gets no clock.
  - The `SubagentStop` continuation runs through the same loop.
  - A child that asks more than `max_child_requests` times (new `subagent_policy.yaml` key, default 50) gets denies from then on.
- **Restart.**
  - A restart in phase 1 loses running and waiting children, as today (F6). Phase 2 recovers them.
  - The root's own pending prompt is re-asked: `TurnRunner.resume_pending()` runs when a thread opens (launch, resume, `/threads` switch). If the root graph's `aget_state().interrupts` is non-empty, it runs the resume loop from `ainvoke(None)` through the queue before accepting input. A review probe confirmed `ainvoke(None)` re-raises the pending interrupt; without this, the next message silently drops the pending prompt. `ChatSession` (REPL) does the same on start.
  - Only the process that owns the root thread re-asks. Phase 1 has no cross-process lock, so it re-asks only when no other live ziro process has the thread open (the threads index records the owning process's id and start time, checked with the same dead-owner test as 6.2, where an unreadable process counts as alive). Phase 2 replaces this with a root-thread lease (6.2), so two processes never answer and resume the same prompt.

### 5.2 Session grants (requirement 4, F15)

- **Options.**
  - `allow`: this call and, per `remember_default_scope`, the asking agent's own thread, as today.
  - `allow_session`, labelled "Allow for this session, all agents".
  - `allow_always`: the asking agent, durable.
  - `deny`.

  Plain `allow` never grants other agents.
- **Storage.** The permissions store, under `("session_grants", session_id)`, key `grant_key`, value `{granted_by, created_at}`.
  - `session_id` is `configurable["session_id"]` (set explicitly, 5.1). Children inherit it, and a team (F59) shares one.
  - Only an answer with `source == "human"` writes one; the headless default and `CHAT_ONCE_INTERRUPT_DEFAULT` never do.
  - An SDK `on_interrupt` handler reports its own `source`, and `InterruptResponse` defaults to `"human"`. The SDK docs say that a handler answering without a person must return `source="policy"`, or its `allow_session` answers become session grants. ziro cannot tell a person from code in a host's handler.
  - A grant lasts until the root thread is deleted (it survives restarts).
  - The grant key is the tool's qualified name (`grant_key`, as today's thread grants), so one `allow_session` covers every call of that tool by every agent, and lifts the spawn ceiling for that tool. The prompt help text says so: "Allow every call of this tool for this session, all agents. Lasts until this thread is deleted."
- **Order.** `evaluate` moves the deny-rule check before every grant check (today durable and thread grants come first, `policy.py`), so no grant beats a deny rule (requirement 4). Session grants are a separate input to the gate path (`_f06_verdict`, then `apply_mode`/`_apply_mode`, then `evaluate`), checked after the dangerous defaults and the deny rules, before `ask`. The same input reaches the LSP read rule (`permissions/mode.py`) and the git-commit grant check in `_f06_verdict`.
- **Ceiling.** The spawn ceiling (`ceiling_withheld`) takes session grants as the same separate input, checked after deny rules. A session grant can let a later child hold a tool a HITL-gated parent would otherwise withhold, exactly as if the root had granted it, but never past a deny. Session grants are never added to `resolve_parent_rights`.
- Session grants do not reach `mcp_hook_access`. A hook holds no grants by design (`graph.py`), and a session grant is a person's approval for agents, not for plugin hooks.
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
- **Review fixes:**
  - A shown item cancelled by `/stop` closes its modal without a key press; the next `next()` never returns it.
  - Two queue notifications in a row open one modal.
  - A model-switch approval while a child's request is shown waits its turn instead of opening a second modal.
  - REPL: a child asking mid-turn is shown through `ReplInput` without pressing Enter first; `/stop` typed during a prompt stops the turn.
  - Root restart: a pending root prompt is re-asked on thread open, and answering it completes the turn.
  - A grandchild waiting for the person does not time out its parent's spawn; the timeout loop does not spin after the deadline.
  - A model error after a resume ends the child with `error`, without re-running approved calls.
  - A child built without a checkpointer can be resumed in-process.
  - In `-p`, a child's automatically answered request carries the note.
- **Snapshot and REPL:**
  - A grant written by another agent while the root is paused is ignored for that round; a deny on the paused batch still applies.
  - A grant revoked while the root is paused applies at once: the replayed answer is refused and the call is asked again.
  - A mode switch while a prompt is open does not change that round's prompts.
  - A second `ReplInput.ask` waits for the first; a background child's question never receives a line typed into `/plugins config`.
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
        answered_by, child_thread, interrupt_id, lineage, created_at, expires_at,
        applied)
spawn_record(run_id, data_dir, user_id, session_id, root_thread,
             parent_thread, parent_ai_message_id, parent_position, task_index,
             parent_agent_id, agent_id, task, depth, attempt, model, provider,
             route, effort, response_format, configurable, ceiling_rights, result,
             status, owner, lease_until, created_at)
tool_journal(thread_id, ai_message_id, position, qname, read_only, state,
             result, started_at)
```

- `configurable` stores every key of the child's config except an explicit
  list of live objects (`LIVE_KEYS`: `lsp_manager`, `skill_library`,
  `event_channel`, `ask_human`, `mailbox`, and phase 5's `registry`), which
  are rebuilt. A test compares the stored keys against the real
  `child_config` minus that list, so a new key is never silently dropped.
- `ceiling_rights` is the set the child was allowed at spawn; recovery
  re-evaluates the ceiling and keeps the intersection, so rights only narrow.
- `parent_ai_message_id`, `parent_position` and `task_index` name the spawn
  call (`task_index` is 0 for `spawn_subagent`, the task's index for
  `dispatch_subagents`, which starts N children from one call). A spawn tool
  that re-runs (a resumed parent, an SDK host resuming after a restart) looks
  up its records before starting and attaches to the existing children
  instead of starting new ones.
- `result` holds the child's final rendered result once it finishes. A
  re-running spawn call that finds a `done` record returns that result as
  its `ToolMessage` instead of starting a new child.
- `lineage` on a row (the run ids from the root down) lets `restore` and
  `cancel` find a grandchild's requests.
- A batch is stored as one row per call: `request_id` is the split request's
  id (`permission:<call id>:<digest>`), `batch_request_id` the child's
  interrupt id, `call_id` the call. Recovery matches
  `batch_request_id` against the child's pending interrupt and resumes once
  every call of the batch has an answer.
- All rows of a batch are written before the first call of it is shown. On
  restore, a partly answered batch keeps its answered rows and puts only the
  pending calls back in the queue; the child resumes once, when the last call
  is answered.
- Rows back the phase 1 `ApprovalQueue` for children's requests: every push
  from a child writes its rows first, and those rows are put back in the
  queue on restart. The root's own prompts get no row: they live in the root
  graph's checkpoint, and `resume_pending()` (5.1) re-asks them when the
  thread opens. There is one consumer, so a request is never shown twice.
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

- **Owner id.** Each process has an owner id: host, pid, the process start
  time (`create_time`, from `psutil`), and a random nonce. The start time
  makes a reused pid a different owner; no boot id is needed.
- **Heartbeat.** The process renews `lease_until = now + 30 s` every 10 s on
  every record it holds, paused records included.
  - It runs on a dedicated thread with its own database connection, never on
    the event loop. Probe: with a blocking prompt (REPL `input()`, a sync SDK
    handler) an event-loop heartbeat stalled for the whole 1.5 s answer and
    lost a 0.3 s lease; a thread heartbeat kept a gap of 0.10 s.
  - A renewal counts as successful only when its fenced `UPDATE` changed
    exactly one row.
  - On Postgres, `lease_until` comes from the server's `now()`, so clock
    drift between hosts cannot extend or cut a lease. SQLite is one host, so
    local time is fine.
  - The thread logs only to the file logger, never stderr (AGENTS.md).
- **Takeover.** Another process may take over a record only with
  `UPDATE ... WHERE lease_until < now`, or when the owner is dead: same host,
  and the owner's process provably gone, meaning psutil reports
  `NoSuchProcess` for the pid or a `create_time` different from the owner
  id's. `AccessDenied` or any other error counts as alive (an elevated and a
  normal process on Windows, or containers sharing a hostname, cannot see
  each other). `os.kill(pid, 0)` is never used: on Windows it terminates the
  process. A quick restart therefore does not wait out the lease.
- **Fencing.** Every write by the driver is fenced: `... WHERE run_id=? AND
  owner=?`. A process that slept past its lease finds its writes rejected,
  stops driving, and leaves the child to the new owner through its row.
- **Ownership check.** Before each mutating tool call a child checks that its
  process still owns the record, and stops before the call if not (journal
  writes are fenced the same way). Ownership requires a successful last
  renewal and less than the lease minus a 5 s margin since that renewal.
  - The timestamp of a renewal is taken before its `UPDATE` is sent.
  - The clock counts time spent suspended (`CLOCK_BOOTTIME` on Linux;
    `time.monotonic()` elsewhere, where it already does). On Linux
    `time.monotonic()` stops during a laptop sleep, so a process waking past
    its lease would otherwise still believe it owns the record.
- **Root-thread lease.** The same lease covers the root thread itself (a
  `spawn_record`-like row with `run_id = root thread`), so only the owning
  process runs `resume_pending()` and drives the root (5.1).
- A second TUI or a `ziro -p` run on the same workspace therefore never
  drives or auto-denies a live session's children. When recovery skips a
  record because its lease is live, it schedules one retry for when the lease
  runs out.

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
   reads the row. `claim_answer` is async and runs on the graph loop, so
   `ApprovalQueue.answer(seq, resp)` returns a `concurrent.futures.Future[bool]`
   with the claim's outcome; a front-end whose claim lost (expiry got there
   first) closes the item and shows the next one.
4. It resumes the child (`Command(resume={child interrupt id: answer})`) and
   marks the row `applied`.

### 6.5 Expiry

`expires_at = created_at + request_timeout_s` (new `subagent_policy.yaml`
key, default 1800 s; untrusted projects may only lower it). Expired rows
resolve to the headless default with `answered_by="timeout"`.

### 6.6 Recovery

Recovery runs when a root thread is opened (launch, resume, `/threads`
switch), for that thread only, in its own workspace (`data_dir`, `user_id`
match), and only for records whose lease has expired. It takes over the
records (claims the lease) and starts one driver task per child; that task
does what `_drive_child` would have done had the process not died. This is
why queue restore lives in phase 2, not phase 3: without it a child paused
across a restart has no one waiting for its answer.

- Pending rows go back in the `ApprovalQueue` (`restore`, in their original
  order and regrouped by `batch_request_id`), and the driver awaits their
  futures, then resumes the child.

- Answered, not applied: read the child's pending interrupt; if its request
  id equals the rows' `batch_request_id` and every call of the batch is
  answered, resume once with all the answers, built with
  `batch_resume_value` (4.1); a single request (question, handoff, `tool:`)
  resumes through `resume_value`. Otherwise the child had already
  moved on, so mark the rows `applied` and post its new request. Interrupt
  ids alone cannot tell two requests of one node apart (F11);
- Running: continue with `ainvoke(None, child_config)`; the journal guards
  its last round.

Each child is driven by exactly one owner in the process, through one
registry of runs (`run_id -> future of its result`). Recovery walks records
deepest first, so it is usually already driving a grandchild when that
grandchild's parent resumes:
- A parent's re-running spawn call attaches to the registry entry and gets
  the child's result as its `ToolMessage`, whether recovery is still driving
  the child or has finished it (the record's `result`, 6.1).
- When a child finishes, a notice goes to its parent thread only when the
  parent's spawn call is already closed, that is the parent's checkpointed
  messages hold a `ToolMessage` for `(parent_ai_message_id,
  parent_position)` (the F6 case: the call was patched by the orphan repair
  before the restart). Otherwise the parent's spawn call is still open and
  will re-run and attach (or has attached), and the result arrives as its
  `ToolMessage`. The rule reads saved state, not timing, so a result arrives
  exactly once and a `done` record never starts a second child.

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
rejected; an SDK resume after a restart attaches to the existing child; a
child paused across a restart with phase 2 alone is answered after relaunch
and resumes; a grandchild finished by recovery before its parent resumes is
returned to the parent's spawn call once, with no notice and no second run;
a renewal that changed zero rows does not count; a dead owner on Windows is
detected without signalling it; a recovered batch answer is accepted by
`raise_interrupt`.

## 7. Phase 3: typing badge, SDK polling

Phase 1 shows every request, root and child, through one queue and one modal,
and re-asks the root's pending prompt after a restart (5.1). Phase 2 puts
children's pending requests back in the queue after a restart (6.6). Phase 3
adds:

- TUI: a footer badge "N requests (ctrl+r)" when a request arrives while the
  user is typing, so the modal opens on the key instead of stealing focus.
- REPL: pending requests from before a restart are shown at the prompt before
  input is read.
- SDK: `Agent.requests()` and `Agent.answer(id, resp)` for hosts that poll
  instead of passing `on_interrupt`. `requests()` lists the queue's items
  (the root's own prompts and children's), not mailbox rows, since the
  root's prompts have no row.
- Tests: the badge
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
- Hook input inside a child carries `agent_id`, `agent_type` (D51) and `session_id` from `session_of(configurable)`, not the child's own thread id (`hooks/cc.py` today), so a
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
| A grant written while a turn is paused | Ignored for that round: the gate reads the round's grant snapshot intersected with current grants, so the batch and a deny stay intact; a revoked grant applies at once and fails closed (4.1) |
| A REPL secret reaching a child | `ReplInput.ask` serves one request at a time; command prompts go through the queue (5.1) |
| A plugin hook using a session grant | Session grants never reach `mcp_hook_access` (5.2) |
| Two processes resuming the same root prompt | Only the owning process re-asks; phase 2 root-thread lease (5.1, 6.2) |
| A hook rewriting a call's arguments on the re-run | The content digest in the id changes; the replayed approval is refused (4.1) |
| Two prompts at once | One queue, one modal; the shown prompt is never replaced (5.1) |
| An agent answering its own request | Children hold only the queue's push side |
| A grant reaching further than meant | Only an explicit, human `allow_session` writes a session grant; it is checked after deny rules, never widens `resolve_parent_rights`, and "always" grants stay with the asking agent (5.2) |
| A guard hook missing a child's call | Plugin and code hooks run in children (8.2) |
| Child answering a request | No answer API in a child; rules table rejects agents for human kinds |
| Child with shell forging an answer row | Known limit, as for the durable grants store today; closed later by signing rows with an F57-held key or by the F53 sandbox |
| Second process on the same workspace | Leases with fenced writes (6.2) |
| Dead-owner check killing or misjudging a live process | Dead only on `NoSuchProcess` or a start-time mismatch; `AccessDenied` counts as alive; never `os.kill(pid, 0)` (6.2) |
| A recovered grandchild run or reported twice | Result stored on the record; a re-run spawn call attaches; no notice when one attached (6.6) |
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
