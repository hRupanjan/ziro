# Child approvals, approval queue and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
restart rules); owner decisions settled 2026-11-04 (section 11). Six review
rounds on 2026-11-04/05 kept finding new ways for LangGraph's positional
replay of resume values to hand an answer to the wrong prompt. On 2026-11-07
the design was changed so a prompt **waits inside the step** instead of
pausing the graph (decision 4), after an experiment on ziro's real graph
(F16). A seventh review the same day found the wiring gaps fixed here: a
stopped turn looked like a crashed one, a re-run asked again for calls that
had run, and nothing cancelled the root's own prompts; a cut-off turn now
continues only when the user says so (decision 7). An eighth review found
gaps in those fixes, fixed here: gate and run records kept apart in the
journal, one turn scope for every host, background children offered on
reopen, and an unfinished round closed from the journal (decision 8). The
phase 0 design is frozen for implementation. Shipped ahead of F45:
[#258](https://github.com/hRupanjan/ziro/pull/258) (gate and run passes,
request ids), [#260](https://github.com/hRupanjan/ziro/pull/260) (a child
raises permission prompts only), [#261](https://github.com/hRupanjan/ziro/pull/261)
(tool-call journal: nothing runs twice).
Issue: [#193](https://github.com/hRupanjan/ziro/issues/193) (F45, wave 14).
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194) (steering;
owns the durable inbox for answers that arrive later), F58
[#197](https://github.com/hRupanjan/ziro/issues/197) (the session queue is the
root's inbox), F55 [#198](https://github.com/hRupanjan/ziro/issues/198), F57
[#196](https://github.com/hRupanjan/ziro/issues/196), agent teams (next
feature, F59 [#259](https://github.com/hRupanjan/ziro/issues/259), section 12).

## 1. Goal and reframe

The issue asked for a per-child `interrupt_on`, per-child `middleware`, and a
`CompiledSubAgent`. Research against Claude Code's and Codex's docs, probes on
ziro's real graph, and six reviews changed the shape:

- **Answers could reach the wrong call (security, F14).** Fixed in #258 with
  request ids. The root cause is LangGraph's replay: on resume the node runs
  again from the top and stored answers are handed back by position, so
  anything that changes the prompts between pause and resume shifts them.
  Each patch closed one variant and the next review found another.
- **Claude Code and Codex never replay.** Both run tool calls in a plain loop;
  a call that needs approval awaits the answer in place, then runs or is
  denied. A crash ends the turn and the user is asked again. Nothing is saved
  mid-prompt and nothing re-runs.
- **ziro adopts that model.** Every prompt (the root's and every child's) is
  pushed to one approval queue and awaited inside the step. No answer is ever
  replayed, so no answer can shift. LangGraph's interrupt stays only for hosts
  that drive the graph themselves without a queue (4.4).
- **A child's approval request is lost today (F10).** `run_subagent` ignores
  the child's `__interrupt__`. With waiting in place the child's prompt goes
  to the root's queue directly from the child's step, labelled with the child.
- **A child raises permission prompts only** (#260, as in Claude Code): no
  `ask_user_question`, `request_handoff` or `exit_plan_mode` in a child.
- **Nothing runs twice** (#261): a per-call journal reuses a finished call's
  result and reports a call cut off mid-run as interrupted.
- `interrupt_on` becomes Claude Code's `permissionMode`; `middleware` becomes
  Claude Code's `hooks:` frontmatter on ziro's hooks.

### Requirements

1. An answer always reaches the call it was given for.
2. A child's permission request reaches a human through the root's front-end,
   labelled with the child; its answer goes back to that child only. A waiting
   child stalls only itself.
3. Only a human (or the configured headless default when no person can be
   asked) answers a permission request; no agent answers one, its own included.
4. "Allow for this session" covers every agent of the session, whichever
   agent asked; "allow always" stays with the agent that asked. No grant of
   any kind overrides a deny rule (today durable and thread grants are
   checked before deny rules; phase 1 moves the deny check first) or lifts a
   tool past the spawn ceiling, and a destructive git approval is for one
   call only.
5. After a crash, no tool call runs twice (#261), nobody is asked again about
   a call already answered, and the user decides whether the cut-off turn
   continues. If it does, a prompt that was open is asked again and a child
   that was running or waiting is driven again from its last step. A turn the
   user stopped, or one that errored, is never continued on its own.
6. The parent spawning children that report back keeps its contract:
   `spawn_subagent` returns one `ToolMessage`.
7. A child file may set `permissionMode` and `hooks:`.
8. An SDK host can register a prebuilt LangGraph graph as a child under the
   same caps.
9. No request means today's behaviour; existing tests pass unmodified except
   those asserting the bugs above.

### Non-goals

- Agent teams themselves (F59, section 12), and the durable mailbox they need.
- Answering a prompt after the asking process has exited (an operator inbox):
  F47's durable inbox, section 12.
- Rolling back a tool's effects after a crash. As in Claude Code and Codex,
  a change a tool made stays; the guarantee is that nothing runs twice.
- Per-child `mcpServers`, `isolation: worktree`.
- Restoring background shells after a restart (#237).
- Auto mode as Claude Code's classifier (F51).

## 2. Findings

Probes live in the session scratchpad (`probe/`, `review*/`, `wip/`); the
real-graph ones use `build_graph`, `dynamic_tool_node`,
`run_subagent`/`get_child_graph` and `RetainingSqliteSaver` with a scripted
model.

| # | Finding | Evidence | Status |
|---|---|---|---|
| F1 | A child paused under `durability="exit"` resumes from a NEW process. | `p1.py` | |
| F2 | A resume re-ran every earlier call of the same round. | `p1.py loop`, `e_grant.py` | fixed by #261 |
| F3 | Under the default `async` durability a crash mid-turn loses the whole turn, the user's message included. | `p4.py`, `p5.py`, `real.py` | phase 0 |
| F4 | Under `sync` a crashed child continues from the step it died in; only that step re-runs. | `real.py` | |
| F5 | `sync` costs about the same as `async` (both write every step); `exit` writes once. | table below | |
| F6 | After a crash during the spawn tool, the next turn does not re-run it unless the step is resumed: the tool node only runs calls on the last message, and the orphan repair (`graph/nodes.py`) patches only what the model is sent. | `p4.py sync`, code | phase 0 resumes the step |
| F7 | Cleanups that would delete a running child: `_drop_child_thread`, `adelete_thread(parent)` (every `::sub::` id), and the one-time sweep on an old DB. | `memory/checkpointer.py` | phase 2 |
| F8 | Foreground spawns run as `BackgroundSubagent` tasks awaited with `policy.timeout_s`; `/stop` cancels the parent turn and the spawn tool then kills a running child. | `subagents/tool.py` | |
| F9 | The TUI renderer `_approve` holds one `_approval_modal`; a turn end or `/stop` auto-denies it. | `tui/app.py` | phase 1 |
| F10 | Lost request through the real `run_subagent`: the child asks before `ops:deploy`; result `completed`, the parent gets `"I will deploy now."`, the tool never ran, the child's checkpoints are deleted. | `a_spawn.py`, `a_nocp.py` | phase 1 |
| F11 | A node pauses at its first `interrupt()`; LangGraph replays resume values by order. | `c_two.py`, `review/idx.py` | only the fallback path (4.4) |
| F12 | A Textual modal opens from a cross-thread post with no turn running, inside a `@work` worker; outside one `push_screen_wait` raises `NoActiveWorker`. | `d_tui.py` | |
| F13 | A child's hook runner holds only native `hooks.yaml`; plugin and SDK code hooks are top-level only, so a plugin's guard hook never sees a child's tool call. Claude Code runs settings and plugin hooks inside subagents. | code | phase 4 |
| F14 | Misrouted answer: allow-always then deny in one round ran both calls and saved both grants. | `e_grant.py` | fixed by #258 |
| F15 | A child's gate reads its own thread's grants keyed by the child's `agent_id`; the spawn ceiling reads the parent's. | code | phase 1 |
| F16 | **Waiting in place works on the real graph.** With the gate's `request_permission` awaiting a queue future instead of `interrupt()`: allow then deny applies per call and the graph never pauses; the event loop keeps running while a prompt is open; a crash while a prompt is open re-asks on reopen under `sync` with nothing run. | `wip/wip.py` | phase 0 |
| F17 | A crash while a call runs re-ran the whole round (`a` ran twice). With the journal: `a` reused its result, `b` reported as interrupted. LangGraph keeps finished tasks only when each call is its own task; ziro's tool node is one task. | `wip/wip.py`, `wip/send_crash.py` | fixed by #261 |
| F18 | No ziro host answers a prompt from another process today: the runner, the REPL and the queue worker answer through a callback in the same call, the queue worker's `__queue__` handoff answers at once, and SDK hosts use `on_interrupt`. All can await. | code | |
| F19 | Claude Code strips `AskUserQuestion`, `EnterPlanMode` and (outside `permissionMode: plan`) `ExitPlanMode` from subagents; a teammate's plan goes to the lead. Codex's `update_plan` asks for nothing. | docs | done in #260 |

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
| 0 | Root prompts wait in place on an approval queue; LangGraph interrupt only as the fallback; gate records in the journal; `sync` durability; a cut-off turn continues only when the user says so | `graph/approvals.py` (new), `runtime/turns.py` (new), `graph/interrupts.py`, `graph/journal.py`, `graph/nodes.py`, `runtime/runner.py`, `state/threads_index.py`, `tools/procinfo.py`, `queue/worker.py`, `agent.py`, `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/main.py`, `ziro_cli/commands/session.py`, `ziro_cli/repl_input.py` |
| 1 | Children's permission prompts on the same queue, labelled; session grants; deny rules before grants | `subagents/orchestrator.py`, `subagents/tool.py`, `permissions/policy.py`, `permissions/store.py`, `graph/nodes.py`, `subagents/ceiling.py` |
| 2 | Spawn records, leases, recovery of running children after a restart, spawn calls that reattach | new `ziro/subagents/records.py`, `subagents/orchestrator.py`, `graph/journal.py`, `memory/checkpointer.py` |
| 3 | Typing badge; SDK polling | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `agent.py` |
| 4 | `permissionMode` and `hooks:` in child files; mode inheritance | `core/agent_profiles.py`, `skills/frontmatter.py`, `permissions/mode.py`, `subagents/orchestrator.py`, `hooks/` |
| 5 | Compiled children (SDK only) | `spec.py`, `sources/subagents.py`, `subagents/orchestrator.py` |


## 4. Phase 0: prompts wait in place, `sync`, a cut-off turn

**Already shipped:**
- #258: the tool node's gate pass (verdicts, hooks, every prompt) and run
  pass; grants saved after the round has run; request ids on every prompt
  (`permission:<call>`, `hook:<call>`, `tool:<call>:<digest>:<n>`), checked
  by `raise_interrupt`; the git summary check.
- #261: the tool-call journal (`graph/journal.py`): `started`, then the
  result or the error, per call in the graph store; a finished call reuses its
  result and a call cut off mid-run is reported as interrupted, on any re-run
  of its round.
- #260: children never hold the root-only prompt tools.

### 4.1 The approval queue

`ApprovalQueue` (`graph/approvals.py`), one per `TurnRunner` (kept across
`/threads` switches), one per `ChatSession` (REPL), one per queue-worker job,
one per SDK `Agent`.

- `push(req) -> concurrent.futures.Future[InterruptResponse]`. A
  `concurrent.futures.Future` because prompts come from two places: the async
  tool node awaits it through `asyncio.wrap_future` (cancelling that await
  cancels the future), and the root-only prompt tools (`ask_user_question`,
  `request_handoff`, `exit_plan_mode`) are sync tools that LangGraph runs in
  an executor thread (probe: off the loop), where they block on
  `fut.result()`.
- `ask_human` in `configurable` is the push side. It is a live object, never
  checkpointed (listed with `lsp_manager`, `event_channel`). Nothing that holds
  `ask_human` can read or answer the queue.
- One consumer, the front-end, answers one request at a time. The shown
  prompt is never replaced: a request that arrives while one is shown joins
  the queue. Order: the root's own requests first, then everyone else's in
  arrival order (5.1 explains why no other priority).
- The queue's state is guarded by a lock. The queue notifies the UI with
  `call_soon_threadsafe` (never `call_from_thread`, which blocks the graph
  thread and froze the TUI before). Answering and cancelling resolve the
  future under the lock and ignore `InvalidStateError`, so an answer racing a
  cancellation from the graph thread is harmless. Nothing reaches stderr from
  the graph thread (AGENTS.md).
- **Every item has a scope**, which decides how it is cancelled:
  - `turn:<id>`: the root's own prompts during a turn. Every host opens a
    turn through one `TurnScope` (4.5): `run_turn`, the REPL's `_process` and
    the queue worker's job loop.
  - `run:<id>`: a child's prompts. A background child's prompt therefore
    survives the end of the turn that spawned it.
  - `session`: root prompts outside any turn (the cut-off-turn prompt of 4.5,
    model-switch and macro approvals).

  The queue keeps a log of answered items by turn, which fills
  `TurnResult.interrupts` and a queue-worker job's `interrupts`, as
  `__interrupt__` does today.
- **How an item ends.** Exactly three ways, no others:
  1. **Answered.** The consumer answers it. If the consumer's render raises
     while the item is still live (an SDK handler throws, the modal errors),
     the item is answered `deny` with `source="policy"` and the note in 5.1,
     so a turn never hangs on a broken front-end. In the REPL, Ctrl-D or
     Ctrl-C while a prompt is shown stops the turn, as `/stop` does.
  2. **Cancelled.** A `turn:` item when its `TurnScope` exits in any way
     (finish, `/stop`, error, step limit); a `run:` item when `/stop` or
     `kill_subagent` kills that exact run (a foreground child is killed with a
     stopped turn; background children are not); any item when the session
     closes (`queue.close()`, after the running turn is cancelled: at the end
     of `TurnRunner.session()`, in `Agent.close`, on REPL exit). Pushes after
     close are cancelled at once, never answered by a default.
  3. **No consumer.** With no consumer attached, an item gets the headless
     default at once, with the note in 5.1: at push time, and for every item
     still queued when the last consumer detaches (a `run_turn(renderer=...)`
     caller's consumer leaves when its turn ends).

  There is no expiry. A prompt a person can see waits until they answer it,
  as in Claude Code; an automatic answer would let a default (or
  `CHAT_ONCE_INTERRUPT_DEFAULT`) allow something while they are away.
- A cancelled wait reaches the waiting code as `asyncio.CancelledError` (a
  `BaseException`): `ask()` re-raises `concurrent.futures.CancelledError`,
  which subclasses `Exception`, as `asyncio.CancelledError`. So a tool's own
  `except Exception` and the run pass's error handling never turn a
  cancellation into a tool failure or a `failed` journal row.

### 4.2 Every prompt asks through `ask()`

`graph/interrupts.py` gains one entry point, `ask(req, config)`:

- With `configurable["ask_human"]` present (the **queue path**): fire
  `notification`, push, wait. The tool node uses `await aask(...)` (through
  `arequest_permission`); sync tools use `ask(...)`. `ask()` raises if it is
  called on a thread that is running an event loop, where blocking would
  deadlock it.
- Without it (the **fallback path**): `raise_interrupt(req)`, today's path
  (4.4).

`request_permission` (async twin `arequest_permission`), `request_handoff`,
`request_ask_user_question` and `request_plan_approval` route through it.
Prompts stay one per call; the front-end shows "1 of N" from the queue
length. The batched prompt planned earlier existed to cut interrupt rounds
and replay risk, and is dropped.

**The two paths differ on purpose.** On the fallback path, the prompts a
re-run raises must match the replayed answers one for one, so anything that
changes which prompts a re-run raises, or when grants are saved, would bring
back the F14 shift. Every such behaviour below is queue-path only, and the
fallback path stays exactly as #258 and #261 leave it:

| Behaviour | Queue path | Fallback path |
|---|---|---|
| Gate records (below) | written as each call is judged | neither written nor read |
| A re-run of the round | follows the re-run order below | asks again; LangGraph replays the stored answers |
| Grants | re-read after each wait; an answer's grant is saved at once | read once per round; saved after the round has run (#258) |
| `notification` hook | fired once per push | deduped across replays, as today |

Why the fallback keeps asking again: a raw `interrupt()` inside a later tool
re-runs the node, and LangGraph hands the stored answers back by position. If
the gate skipped its prompts, the in-tool prompt would receive a gate answer
(`MisroutedAnswer`, #258). On the queue path the gate's prompts are not
interrupts, so the only replayed answer is the in-tool one.

**Two records per call.** The journal keeps the gate's decision apart from
the run's progress, under different keys, so writing one never overwrites the
other:

| Record | States | Written by | Read by |
|---|---|---|---|
| run (`#261`, key and format unchanged) | `started`, `done`, `failed` | the run pass, both paths | both paths |
| gate (new key) | `asked{answer}`, `planned{args, pre_context, git_check}`, `denied{message}` | the gate pass, queue path only | the queue path only |

- `asked` is written right after the person's answer; `planned` once the
  `pre_tool` hooks have finished, holding the final arguments; `denied` after
  a deny or a hook refusal.
- A thread first run with a queue and reopened by a host without one never
  reads gate records, so it behaves exactly as #261.
- Prompt tools (`ask_user_question`, `request_handoff`, `exit_plan_mode`)
  write no `started` row while they wait, so a crash with their prompt open
  asks again.
- A raw in-tool `interrupt()` (`GraphBubbleUp`) deletes only that call's run
  record. Its gate record stays, so the resume neither asks again nor re-fires
  its hooks.

**The re-run order** (queue path), per call:
1. A run record exists: #261's rules, and the gate is skipped. `done` and
   `failed` reuse the outcome; `started` reports the call interrupted (spawn
   tools: interrupted in phase 0, reattach in phase 2, 6.3). A call that
   partly ran is never asked about again.
2. Else gate `denied`: reuse the message.
3. Else gate `planned`: re-check deny rules, the mode and the spawn ceiling
   against current state, without prompting (a deny rule or a readonly mode
   added meanwhile wins); always compare the saved git summary with the tree
   (a changed tree, by an earlier call or by the user while ziro was down,
   refuses the commit with "call it again"); then run.
4. Else gate `asked`: run the `pre_tool` hooks again with the saved answer
   (a hook that asks prompts again), then as 3.
5. Else: the normal gate.

Because nothing replays on the queue path:
- the round snapshot of grants and mode is not needed: grants are re-read
  after each wait, so a grant written by another agent while a prompt is open
  applies to calls not yet asked, and an answer stays with its own call;
- tags on pausing tools and the `GraphInterrupt` safety net are not needed: a
  pausing tool waits in place, and the journal keeps earlier calls from
  re-running (F2, #261);
- content digests in prompt ids are not needed on the queue path.

### 4.3 What the hosts do

| Host | Consumer |
|---|---|
| TUI | One approval modal opened from a worker in its own group (`approvals`, not exclusive), counter "1 of N". It answers the item it shows (by sequence number). It closes when the item it shows leaves the queue (cancelled). One `opening` flag, cleared in the worker's `finally`, which then re-checks the queue, so a cancelled worker never blocks later prompts. `/stop` during a turn that has no turn future (a macro run sets `_turn_active` without one, `app.py:2707`) cancels the turn's worker group (`default`) instead of `workers.cancel_all()` (`app.py:1381`), which would also cancel the modal worker; workers in their own groups (voice setup, memory, side questions) are no longer cancelled by that `/stop`. A modal that opens on its own (a child's request, or a root prompt while the user may be typing) focuses "deny" and ignores Enter for 0.5 s (an injectable clock, so tests can skip the delay). Model-switch and macro approvals (`_approve`, `_approve_cross`) become thin wrappers over a `session` push. |
| REPL | A consumer task for the whole session renders each item with `render_interactive(req, read_line=repl_input.ask)` off the loop (the REPL awaits the whole turn, so a prompt-loop consumer would deadlock). `_process` opens a `TurnScope` per turn. `ReplInput.ask` serves one request at a time, in arrival order. Command prompts (`/plugins config` reads a secret) stay on `ReplInput.ask` directly: its one-at-a-time order already keeps the consumer from asking while a command prompt is open, and the queue cannot carry a secret prompt. Macro and model-switch approvals go through the queue as `session` items. The raw-interrupt branch of the REPL's resume loop (`main.py:451`) pushes through the queue instead of reading stdin. `ReplInput.cancel_request()` drops a pending `ask()` when its item is cancelled. A `/stop` line typed while a prompt is shown stops the turn instead of answering. An answer that matches no option asks again and prints the line back as "not sent to chat". |
| Headless (`-p`) | The consumer answers each item with the headless default (`CHAT_ONCE_INTERRUPT_DEFAULT` or the per-kind default). Starts with the session (`TurnRunner.open_session`). |
| Queue worker | Its job loop opens a `TurnScope`; its consumer applies today's headless rules, including the `__queue__` handoff default. |
| SDK `Agent` | A sync `on_interrupt` runs off the loop (`asyncio.to_thread`) in queue order; an async one is awaited. Raw interrupts in `run_turn`'s resume loop also go through the queue, so the handler sees every request in queue order. Phase 3 adds polling. |
| `run_turn(renderer=...)` callers (`print_once`, `_drain_background`, evals, tests) | `run_turn` attaches a consumer built from `renderer` for the turn when the session has none attached, and detaches it when the turn ends (rule 3 of 4.1 then answers anything left). |
| Host driving the graph itself | No `ask_human`: LangGraph interrupt, unchanged (4.4). |

The resume loops (the runner's `MAX_INTERRUPT_ROUNDS`, the REPL's, the queue
worker's) stay: on the fallback path for every prompt, and on any host for a
raw in-tool `interrupt()`. On a queue host they answer through the queue.

### 4.4 The interrupt fallback

A host that calls `graph.ainvoke` itself (a LangGraph user of `build_graph`,
or a future transport that needs standard interrupts, F47) passes no
`ask_human`. Prompts then raise LangGraph interrupts exactly as after #258,
with request ids guarding the replay. A raw `interrupt()` inside an SDK or
plugin tool also takes this path on any host. For both:
- earlier calls of the round do not re-run (#261);
- a shifted answer fails closed (#258).

No further replay hardening is planned; anything found later in the fallback
path is a fallback-only bug, not a design change.

### 4.5 `sync` durability and a cut-off turn

- Root turns, queue jobs, the REPL and children pass `durability="sync"`
  (F3-F5). Children are still deleted when they finish (#241), and the
  per-turn prune is unchanged. `run_subagent` deletes the child thread on
  `CancelledError` too.
- **`TurnScope`** (`runtime/turns.py`), entered by `run_turn`, the REPL's
  `_process` and the queue worker's job loop: it creates the turn id, writes
  the turn-open marker, and in its `finally` cancels the turn's `turn:` items,
  closes the round if the turn was stopped or errored (below), and clears the
  marker.
- **The turn-open marker.** A pending `next` in the checkpoint does not mean
  a crash: a turn the user stopped, a turn that errored and a step-limited
  turn (routed to `memory_post` or `output_guard`) all leave one too. So the
  marker (thread id, owner pid, process start time, turn id) is written when a
  turn starts and cleared however it ends. A turn was cut off by a crash only
  when the marker is still set **and** its owner is dead. The owner check
  reuses `tools/procinfo.py` (`is_alive`, start times compared within 1.0 s),
  extended so `AccessDenied` counts as alive for this use; never
  `os.kill(pid, 0)`.
  - Where it lives: the threads index (`state/threads_index.py`, written
    under its cross-process file lock) for root threads. Queue-worker job
    threads (`job::...`) are not in the index; there the job's `RUNNING`
    status is the marker.
  - Taking it over is a compare-and-swap on the old turn id inside the
    index's file lock, so of two processes opening the same thread only one
    offers anything.
  - Created at a thread's first turn, released on exit and on a `/threads`
    switch, and dropped from a fork (`fork_entry` copies the entry).
- **Closing a round.** `close_round(thread)` writes ToolMessages for the
  round's calls that have none, from the run records: `done` gets its saved
  result, `started` the interrupted message, and a call that never ran "Not
  run: the turn ended before this call ran". It writes them with
  `aupdate_state(..., as_node="tools")` (probe: the next message then runs
  normally, and the model sees what really ran instead of the orphan repair's
  "did not complete", decision 8). Used by "Leave it", by a stopped turn and
  by a turn that errored.
- **The user decides** (decision 7). `resume_pending()` runs when a thread
  opens (launch, resume, `/threads` switch), after the host's consumer is
  attached (the TUI subscriber, the REPL's consumer task), so the prompt it
  pushes can be answered. It offers one `session` item, kind `RESUME_TURN`,
  when there is a cut-off turn or (phase 2) the root has expired `running`
  child records, such as a background child cut off between turns: "ziro
  stopped while work on this thread was unfinished. Continue it?" with
  "Continue" and "Leave it", listing the finished calls and children.
  - **Continue:** take over the marker; `ainvoke(None)` through a new
    `TurnScope` (a pending interrupt on the fallback path goes through the
    resume loop); phase 2 recovers the children first (6.4). The re-run
    order of 4.2 applies: nothing that ran runs again, nothing answered is
    asked again, a prompt that was open is asked again.
  - **Leave it:** `close_round`, clear the marker; phase 2 abandons the
    children (6.4).
  - **Headless (`-p`):** never continues; "Leave it" applies, and it prints
    "The last turn on this thread was cut off and was not continued".
  - **SDK:** `Agent.resume_cut_off() -> TurnResult | None`, explicit; never
    automatic.
  - **Queue worker:** on start, a `RUNNING` job whose thread has a pending
    step continues with `ainvoke(None)` when `requeue_running_on_start` is on
    (the operator's standing answer), instead of re-sending the job's message,
    which the thread already holds.
- In phase 0 a spawn call cut off by a crash is reported as interrupted
  (#261); phase 2 makes it reattach to its child (6.3).
- Phase 2 replaces the marker's owner check with the root-thread lease; the
  marker itself stays.
- `AGENTS.md`'s line about children running `durability="exit"` is updated.

### 4.6 Tests

- Allow then deny in one round: the allowed call runs, the denied one does
  not, and `aget_state().interrupts` stays empty throughout.
- A grant written by another agent while a prompt is open: the open prompt's
  answer applies to its own call; a later call of the round that the grant
  covers is not asked.
- `ask_user_question`, `request_handoff` and `exit_plan_mode` wait in place
  (sync tools in the executor) and their answers reach the tool.
- Crash tests (subprocess + `os._exit`, relaunch, answer "Continue"):
  - a prompt open: it is asked again, nothing ran;
  - the second of two prompts open: only the second is asked again;
  - an approved call running: it is reported interrupted and its prompt is not
    shown again; a finished call is not re-run or asked about;
  - after `pre_tool` rewrote an approved call's arguments: the saved arguments
    are used and the hook does not fire again;
  - a deny rule added before "Continue" refuses a saved approval;
  - a git commit approved before the crash, tree changed since: refused;
  - an `ask_user_question` prompt open: the question is asked again;
  - mid-turn: the user's message is in the thread.
- A raw in-tool `interrupt()` on a queue host after an approval: on resume
  the approved call is not asked again and its hooks do not re-fire.
- A thread run with a queue, crashed, and reopened by a host without one:
  #261's behaviour exactly.
- "Leave it", `/stop` and an errored turn close the round: a call that ran
  shows its real result to the model on the next message.
- A turn the user stopped, a turn that errored and a step-limited turn are
  never offered; two processes opening one cut-off thread offer it once; a
  fork does not inherit the marker.
- Headless never continues; the worker continues a `RUNNING` job instead of
  re-sending its message.
- Fallback: with no `ask_human`, #258's and #261's tests pass unchanged.
- `/stop` in the TUI, the REPL and the worker cancels the turn's items and
  wakes a sync prompt tool blocked in an executor, which then writes no
  `failed` row; `queue.close()` lets REPL exit and `Agent.close()` return with
  a prompt open; a push after close is cancelled.
- `/stop` during a macro approval leaves the modal worker able to open the
  next prompt.
- An SDK handler that raises answers deny with the note; the turn ends.
- A modal that opens on its own focuses "deny" and ignores Enter for 0.5 s.
- A `run_turn(renderer=...)` caller is answered by its renderer; an item
  still queued when that consumer detaches gets the default with the note; a
  background request between turns with no consumer gets the default at once.
- `TurnResult.interrupts` and a worker job's `interrupts` list the answered
  prompts on the queue path.
- REPL: a second `ReplInput.ask` waits for the first; a prompt never receives
  a line typed into `/plugins config`; an answer matching no option asks again
  and prints the line back.
- A cancelled child leaves no thread.

## 5. Phase 1: children on the queue, session grants

### 5.1 Children's permission prompts

- `run_subagent` puts a labelled push into `child_config["ask_human"]`:
  `labelled(parent_ask_human, agent_id, run_id, depth)`, which adds
  `[agent_id, depth N]` to the reason and a `child` field (agent id, run id,
  lineage) to the request. A grandchild's label is kept. The child's gate
  awaits it in place exactly as the root does (4.2). Nothing in
  `run_subagent` loops on `__interrupt__` for ziro's own prompts.
- **Fallback in a child.** A raw `interrupt()` from an SDK or plugin tool
  still returns `__interrupt__` from the child. `run_subagent` then pushes
  that request (labelled) and resumes the child with
  `Command(resume={id: resume_value(req, answer)})`; #258's ids guard it. A
  child built without a checkpointer cannot be resumed, so its raw interrupt
  resolves to deny with the note below. This closes F10 for every case.
- **Kinds.** A child raises permission prompts only (#260). The rules table
  in `graph/approvals.py` rejects any other kind from a request carrying a
  `child` field.
- **Order.** The root's own requests first, then everyone else's in arrival
  order. No other priority: a foreground parent cannot have a request queued
  while its child runs (the spawn runs inside the parent's tool step, which
  waits for the child), and a priority for children would only reorder
  background children and let a busy one push the root's prompt back
  indefinitely.
- **Who pushes:** the root; every child (foreground, background, dispatched);
  grandchildren through the same queue; later, F59 teammates.
- **Stop.** `/stop` cancels the root turn's items and the items of the exact
  runs it kills (by run id). A killed foreground child's background
  grandchildren keep running and keep their items. Background children's
  items stay.
- **Timing.**
  - Waiting is not a model failure: no failover.
  - No failover once a child has run any tool or waited on an answer: a model
    error then ends the run with `error`, so approved calls are not repeated
    on a fresh thread.
  - `policy.timeout_s` counts only time the child is not waiting. The labelled
    push marks the wait's start and end on the run's clock and every
    ancestor's (clocks travel with the lineage), so a grandchild waiting for
    the person never times out its parent's spawn. The timeout loop waits on
    "deadline or wait-state changed", never a fixed remaining time.
  - A child that asks more than `max_child_requests` times (new
    `subagent_policy.yaml` key, default 50) gets denies from then on.
- **Note on automatic answers.** Whenever a child's request is answered by
  anything other than a person (`resp.source != "human"`: the headless
  consumer, a worker job, the request limit, no consumer attached, a child
  with no checkpointer), the result says so: "An approval request from this subagent
  was answered automatically with '<action>'; no one was asked."
- Children's prompts asked while the process dies are lost with the process;
  phase 2 drives the child again and its gate asks again.

### 5.2 Session grants (requirement 4, F15)

- **Options.** `allow` (this call and, per `remember_default_scope`, the
  asking agent's own thread, as today); `allow_session`, labelled "Allow for
  this session, all agents"; `allow_always` (the asking agent, durable);
  `deny`. Plain `allow` never grants other agents.
- **`session_id`** is set explicitly in every root config (`TurnRunner`,
  `ChatSession`, the queue worker: `configurable["session_id"] = <root thread
  id>`), and `run_subagent` copies it into `child_config`. A team (F59) shares
  one.
- **Storage.** The permissions store, under `("session_grants", session_id)`,
  key `grant_key` (the tool's qualified name), value `{granted_by,
  created_at}` (UTC epoch seconds). Lasts until the root thread is deleted.
  - Only an answer with `source == "human"` writes one; the headless default
    and `CHAT_ONCE_INTERRUPT_DEFAULT` never do. The SDK docs say a handler
    answering without a person must return `source="policy"`.
  - The prompt help text: "Allow every call of this tool for this session,
    all agents. Lasts until this thread is deleted."
- **Order.** `evaluate` moves the deny-rule check before every grant check
  (today durable and thread grants come first, `policy.py`). Session grants
  are a separate input to the gate path (`_f06_verdict`, `apply_mode`,
  `evaluate`), checked after the dangerous defaults and the deny rules, before
  `ask`; the same input reaches the LSP read rule and the git-commit grant
  check.
- **Ceiling.** `ceiling_withheld` takes session grants as the same separate
  input, after deny rules. Never added to `resolve_parent_rights`.
- Session grants do not reach `mcp_hook_access`.
- Allow always stays under the asking agent's `agent_id`. Destructive git
  approvals are never stored.

### 5.3 Tests

- F10 regression: a foreground child's request reaches the front-end
  labelled, and its tool runs once after `allow`.
- A deny keeps the child running.
- A background child's request opens the modal between turns.
- Two dispatched children's requests show one at a time, in arrival order;
  the root's own request goes before earlier background children's.
- A grandchild's request keeps its label.
- A raw `interrupt()` in a child's SDK tool reaches the front-end and resumes
  the child.
- A child request of another kind is rejected.
- `/stop` cancels the root's and killed foreground children's items, leaves
  background ones, and leaves no child thread.
- A child waiting longer than `timeout_s` is not timed out, nor is its
  parent's spawn; the timeout loop does not spin after the deadline.
- A model error after a wait ends the child with `error`.
- The 51st request from one child is denied; an automatic answer carries the
  note.
- `allow_session` from a child lifts the root's and a sibling's next ask;
  plain `allow` does not; a headless default never writes one; a deny rule
  beats it in the gate and the ceiling; it never reaches
  `resolve_parent_rights`; rows go with the root thread.

## 6. Phase 2: spawn records, leases, recovery

Phases 0 and 1 already survive a crash without a wrong answer or a repeated
call: once the user chooses to continue, an open prompt is asked again and
the journal stops re-runs. Phase 2
adds what a restart still loses: children that were running or waiting when
the process died.

### 6.1 Spawn records

A `spawn_record` table beside the checkpoints, through a store with a SQLite
implementation (own `aiosqlite` connection to `checkpoints.db`, WAL,
`busy_timeout`) and a Postgres one with a migration. Production mode also gets
a `RetainingPostgresSaver` that deletes `::sub::` threads, as the SQLite saver
does.

```
spawn_record(run_id, data_dir, user_id, session_id, root_thread,
             parent_thread, parent_ai_message_id, parent_position, task_index,
             parent_agent_id, agent_id, task, depth, attempt, model, provider,
             route, effort, response_format, configurable, ceiling_rights,
             background, continuation_step, result, status, owner,
             lease_until, created_at)
```

- `configurable` stores every key of the child's config except `LIVE_KEYS`
  (`lsp_manager`, `skill_library`, `event_channel`, `ask_human`, phase 5's
  `registry`), which are rebuilt. A test compares the stored keys against the
  real `child_config` minus that list.
- `ceiling_rights` is the set allowed at spawn; recovery re-evaluates the
  ceiling and keeps the intersection, so rights only narrow.
- `parent_ai_message_id`, `parent_position` and `task_index` name the spawn
  call (`task_index` is the task's index for `dispatch_subagents`).
- `result` holds the child's final rendered result once it finishes.
- `status`: `running|done|error`. A child waiting on a prompt is `running`;
  its prompt lives in memory only.
- Writes commit before anything waits on them. All timestamps are UTC epoch
  seconds.
- Deleting a root thread deletes its records, then its checkpoints.

### 6.2 Ownership leases

- **Owner id.** Host, pid, process start time (`psutil` `create_time`), random
  nonce.
- **Heartbeat.** `lease_until = now + 30 s` every 10 s on every record the
  process holds, from a dedicated thread with its own connection (an
  event-loop heartbeat stalled during a blocking prompt in a probe). A renewal
  counts only when its fenced `UPDATE` changed exactly one row. On Postgres,
  `lease_until` comes from the server's `now()`. The thread logs only to the
  file logger.
- **Takeover** only with `UPDATE ... WHERE lease_until < now`, or when the
  owner is provably dead: same host and psutil reports `NoSuchProcess` or a
  different `create_time`. `AccessDenied` or any other error counts as alive.
  Never `os.kill(pid, 0)` (it terminates the process on Windows).
- **Fencing.** Every driver write is `... WHERE run_id=? AND owner=?`. A
  process that slept past its lease stops driving.
- **Ownership check** before each tool call a recovered child runs: a
  successful last renewal less than the lease minus 5 s ago, timed on a clock
  that counts suspend (`CLOCK_BOOTTIME` on Linux, `time.monotonic()`
  elsewhere), the timestamp taken before the `UPDATE` is sent.
- **Root-thread lease.** The same lease covers the root thread (a record with
  `run_id = root thread`) and replaces the turn-open marker's owner check, so
  only the owner offers to continue a cut-off turn (4.5). The marker itself
  stays: it is what tells a crash from a stop.

### 6.3 Spawn calls reattach

- The journal (#261) reports a call cut off mid-run as interrupted, and in
  phase 0 and 1 that includes spawn calls. From phase 2 spawn tools
  (`spawn_subagent`, `dispatch_subagents`) are the exception: a `started`
  spawn call re-runs, looks up its records by `(parent_thread,
  parent_ai_message_id, parent_position, task_index)`, and attaches to the
  existing child instead of starting a new one. A `done` record returns its
  `result` as the `ToolMessage`.
- Each child is driven by exactly one owner in the process, through one
  registry of runs (`run_id -> future of its result`): a re-running spawn call
  attaches to the registry entry when recovery is already driving the child.

### 6.4 Recovery

Runs only after the user answers "Continue" to the prompt of 4.5, for that
thread only, in its own workspace (`data_dir`, `user_id` match), for every
`running` record of the root thread whose lease has expired, whether or not
a turn was cut off: a background child outlives its turn, so one cut off
between turns has no marker, and the prompt is offered for it alone. On
"Leave it", all those records become `error`, their children are cancelled,
and their threads are left to the cleanup of 6.5. It claims
the lease and drives each `running` child with `ainvoke(None, child_config)`
under `sync`: the child's journal stops re-runs and its gate asks again
through the queue. Records are walked deepest first, so a grandchild is
usually being driven when its parent's step resumes and reattaches.

- A foreground child's result reaches its parent through the parent's
  re-running spawn call (4.5 resumes the root's step; a recovered parent child
  resumes its own). No notice is needed.
- A background child's result goes through `on_subagent_done`, as today.
- Children are rebuilt from the record: the ceiling is re-evaluated (rights
  only narrow) and an untrusted project re-applies its trust rules. A record
  whose profile is gone becomes `error`, and the parent gets an error result.
- `recursion_limit` for a recovered child is `child_recursion_count_default`
  minus the steps taken since its current continuation started. Each
  `SubagentStop` continuation gets a fresh budget today, so the record stores
  the checkpoint `step` at which the current continuation began
  (`continuation_step`), and recovery subtracts from that, not from zero.

### 6.5 Cleanup and stop (F7, F8)

`_drop_child_thread`, `adelete_thread(parent)` and the old-DB sweep skip a
`running` child unless its root thread is being deleted. `kill_subagent`
cancels the child's items. `/stop` kills running foreground children (today's
behaviour); background children survive the turn.

### 6.6 Tests

- Restart while a child's prompt is open (subprocess kill, relaunch,
  "Continue"): the child's prompt is asked again, the child finishes, the
  parent's spawn call returns its result once.
- Same, answering "Leave it": the child's record becomes `error`, no child is
  driven, and the next message runs normally.
- A recovered child that had run one `SubagentStop` continuation gets the
  budget left in that continuation, not in its whole run.
- Restart while a child runs mid-step: it continues; a finished call is not
  re-run.
- A cut-off spawn call reattaches and never starts a second child; a `done`
  record returns its result.
- Two processes on one workspace: the second never drives the first's
  children or root.
- A same-host restart recovers without waiting out the lease; a writer whose
  lease was taken has its writes rejected; a renewal that changed zero rows
  does not count; a dead owner on Windows is detected without signalling it.
- A recovered `-p`-spawned plugin agent stays toolless (`plugins_headless`).
- Parent thread delete removes records, journal rows and checkpoints.

## 7. Phase 3: typing badge, SDK polling

- TUI: a footer badge "N requests (ctrl+r)" when a request arrives while the
  user is typing, so the modal opens on the key instead of stealing focus.
- SDK: `Agent.requests()` and `Agent.answer(id, resp)` for hosts that poll
  instead of passing `on_interrupt`; both read the queue.
- Tests: the badge appears while typing and the key opens the modal; SDK poll
  and answer.

## 8. Phase 4: `permissionMode` and `hooks:` in child files

### 8.1 Mode inheritance

Today a child runs with no mode (`permissions/mode.py`, `resolve_spec`). A
child inherits the parent's resolved mode unless its file sets
`permissionMode`:

| Claude Code value | Ziro |
|---|---|
| `default`, `manual` | `passthrough` |
| `plan` | `readonly` for the whole run; a child has no `exit_plan_mode` (#260), so it never leaves it |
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
  hooks.
- The file's `Stop` hooks fire as `SubagentStop` from `run_subagent`, scoped
  to that child.
- Session hooks run inside children, as in Claude Code (F13): the session's
  native `hooks.yaml`, enabled plugin hooks (same trust gate and headless rule
  as the root) and SDK code hooks, plus the file's block. Plugin and code
  hooks fire only tool-level events in a child (`pre_tool`,
  `permission_request`, `permission_denied`, `post_tool`, `post_tool_batch`,
  task events); session-level events stay with the root.
- Hook input inside a child carries `agent_id`, `agent_type` and
  `session_id` (the root's), so a hook can tell a child's call from the
  root's.
- `build_hook_runner(top_level=False)` builds this runner; plugin skill
  frontmatter hooks stay root-only.
- Trust: a project child's hooks need a trusted project; untrusted, the child
  runs without them, with a log line. Plugin children ignore the field.

### 8.3 Tests

Mode table; parent-plan pins child; `bypassPermissions` ignored; two
concurrent runs of one child with different hook files do not cross; a file
`Stop` hook fires once per run; untrusted project skips the file's hooks;
native, plugin and SDK code `pre_tool` hooks see a child's call with
`agent_id`; a plugin `PreToolUse` deny refuses a child's call; an untrusted or
gate-denied plugin's hooks stay out of children; `pre_turn` and
`session_start` do not fire for a child.

## 9. Phase 5: compiled children (SDK only)

- `AgentSpec.compiled: CompiledStateGraph | None` registers a child whose
  graph is supplied.
- Spawn still applies depth, caps, allowlist, ceiling; the supplied graph gets
  the ceiling-filtered registry view in `configurable["registry"]` and must use
  it (documented; ziro cannot inspect a foreign graph).
- A HITL-gated parent cannot spawn a compiled child that declares a shell or
  write tool the ceiling would withhold.
- Its final message folds back as the usual `ToolMessage`. It receives the
  labelled `ask_human` in its config; a raw `interrupt()` takes the fallback
  in 5.1.
- Droppable without touching phases 0-4.

## 10. Security and error handling

| Case | Behaviour |
|---|---|
| An answer applied to another call | Prompts wait in place; nothing is replayed (4.2). On the fallback path, request ids refuse a shifted answer (#258, 4.4) |
| A call running twice after a crash or a pause | The journal reuses a finished call's result and reports a cut-off call as interrupted (#261) |
| A grant written while a prompt is open | Applies to calls not yet asked; the open prompt's answer stays with its call (4.2) |
| A REPL secret reaching a child | `ReplInput.ask` serves one request at a time; command prompts go through the queue (4.3) |
| Two prompts at once | One queue, one consumer; the shown prompt is never replaced (4.1) |
| A child asking a question, handing off or leaving plan mode | Those tools never reach a child (#260); the queue rejects other kinds from a child (5.1) |
| An agent answering its own request | Children hold only the push side |
| A grant reaching further than meant | Only an explicit, human `allow_session` writes a session grant; checked after deny rules; never widens `resolve_parent_rights` (5.2) |
| A plugin hook using a session grant | Session grants never reach `mcp_hook_access` (5.2) |
| A guard hook missing a child's call | Plugin and code hooks run in children (8.2) |
| Two processes resuming the same root or child | The turn-open marker's owner check in phase 0, leases with fenced writes in phase 2 (4.5, 6.2) |
| A stopped or errored turn re-running on reopen | Only a turn whose marker is set and whose owner is dead is offered, and only the user continues it (4.5) |
| A call already answered asked again after a crash | Gate records on the queue path, kept apart from run records; the fallback path keeps replaying (4.2) |
| A saved approval outliving a new deny rule, mode or tree change | The re-run re-checks deny rules, mode, ceiling and the git summary before running (4.2) |
| A prompt left open after `/stop`, or blocking exit | Every item has a scope; `TurnScope` cancels a turn's items in every host; `queue.close()` at session end (4.1, 4.5) |
| A broken front-end hanging a turn | A render that raises answers deny; the last consumer detaching answers what is left with the default (4.1) |
| A cancelled wait recorded as a tool failure | `ask()` re-raises it as `asyncio.CancelledError` (4.1) |
| Two processes continuing one cut-off turn | Compare-and-swap takeover of the marker (4.5) |
| The model redoing a call that ran, after a stop or "Leave it" | `close_round` reports what ran (4.5, decision 8) |
| A background child cut off between turns left running forever | Offered on thread open with the cut-off turn prompt; recovered or abandoned (6.4) |
| Enter pressed while typing approving a prompt | A modal that opens on its own focuses "deny" and ignores Enter for 0.5 s (4.3) |
| Dead-owner check killing or misjudging a live process | Dead only on `NoSuchProcess` or a start-time mismatch; never `os.kill(pid, 0)` (6.2) |
| A re-run spawn call starting a second child | Spawn record keyed by the parent's call; one run registry (6.3) |
| Recovery in the wrong project | Records scoped by `data_dir` and `user_id`; recovery only on thread open |
| Recovered plugin agent gaining tools | All non-live config keys restored, ceiling re-evaluated (6.1, 6.4) |
| Request never answered | Waits, as in Claude Code; ends with its turn, `/stop` or session close; with no consumer attached it gets the headless default at once (4.1) |
| An automated SDK handler writing session grants | Documented: such a handler returns `source="policy"` (5.2) |
| A crash during a call | Not re-run; the model is told its effects may be partial (#261) |

## 11. Owner decisions

1. **Grants** (2026-11-04): an explicit "allow for this session, all agents"
   covers every agent of the session; plain "allow" stays with the asking
   agent's thread; "allow always" stays with the asking agent (5.2).
2. **Hooks** (2026-11-04): session native, plugin and SDK code hooks run
   inside children for tool-level events (8.2), as in Claude Code.
3. **Headless** (2026-11-04): `CHAT_ONCE_INTERRUPT_DEFAULT` (or the per-kind
   default) answers children's requests too.
4. **Prompts wait in place** (2026-11-07): as in Claude Code and Codex, a
   prompt is awaited inside the step; a crash asks again; the interrupt path
   is only a fallback (4.4).
5. **Nothing runs twice, nothing rolls back** (2026-11-07): the tool-call
   journal (#261).
6. **A child raises permission prompts only** (2026-11-07): #260, as in
   Claude Code; routing a child's plan to its parent is F59.
7. **A cut-off turn continues only when the user says so** (2026-11-07): on
   reopen ziro asks "Continue" or "Leave it" (4.5); headless never continues;
   the SDK continues only when the host calls `resume_cut_off()`; the queue
   worker follows `requeue_running_on_start`.
8. **A round that does not finish is closed from the journal** (2026-11-07):
   on "Leave it", on `/stop` and on an error, the round's open calls get
   ToolMessages from the run records (a call that ran shows its result), so
   the model is not told a call that ran "did not complete". This changes
   what the model sees after `/stop` today.

## 12. Forward compatibility with agent teams and F47

| Need | Where it lands | Change needed |
|---|---|---|
| Teammate permission prompts in the lead session | the approval queue, labelled like a child (5.1) | none; the lead keeps working while a teammate waits, because the wait is inside the teammate's step |
| Grants shared across the team | session grants keyed by `session_id` (5.2) | the team shares one `session_id` |
| Plan approval to the lead | F59: a teammate in plan mode gets `exit_plan_mode`, answered by the lead within the lead's ceiling | new kind on the queue, answered by the lead, not the human |
| Messages, shutdown, idle notices between teammates | F59's durable mailbox, delivered at a safe point (F58's steer path) | the mailbox table, receive rights per address |
| A prompt answered after the asking process exits (operator inbox, F47) | F47's durable inbox: the prompt is saved, the process exits, and on return the step re-runs and finds its answer by request id | a queue consumer backed by the inbox; no positional replay |
| Survives restart | `sync`, journal, leases, recovery | teammates get a `team_member` record (long-lived, no depth) instead of `spawn_record` |
| No nested teams | teammates get no team tools | none |

Still owned by the team spec: the shared task list with an atomic claim, and
the `TeammateIdle`, `TaskCreated`, `TaskCompleted` hook events.

## 13. Verification

Each phase: `uv run pytest` and `uv run mypy .` clean. Phase 0: the
subprocess crash tests (prompt open, tool running, mid-turn) and #258's tests
on the fallback path. Phase 2: subprocess crash, restart and two-process
tests. Phase 3: TUI pilot tests and Linux snapshots. A live check on one
provider after phase 3: a child asks, approve in the TUI, kill the process
while a child's prompt is open, relaunch, choose "Continue", answer, and the
parent gets the child's result.
