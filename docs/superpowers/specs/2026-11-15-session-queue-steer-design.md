# One session queue and `/steer` (F58): design

Status: approach approved in conversation 2026-11-15; revised after an
independent builder review the same day; revised again 2026-11-16 after review of the implementation plan (section 11
replaces the points it names).
Issue: [#197](https://github.com/hRupanjan/ziro/issues/197) (F58, wave 14).
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194) (steering a
running child, planned in
[2026-11-15-subagent-steering-design.md](2026-11-15-subagent-steering-design.md)), F55 [#198](https://github.com/hRupanjan/ziro/issues/198)
(scheduled wakes become queue items), F59
[#259](https://github.com/hRupanjan/ziro/issues/259) (teammate messages use the
same safe point).

## 1. Goal

While the agent is busy, the user can do two things with what they type:

- **Send a normal message.** It waits and is delivered when the turn ends, as
  today.
- **`/steer <message>`.** It enters the running turn at the next safe point, so
  the model reads it before its next model call. The user corrects course
  without stopping the turn.

Everything waiting is in one ordered queue that the user can see and change.

### Requirements

1. One `SessionQueue` in core, used by the TUI and the REPL.
2. `/steer` reaches the parent's running turn before its next model call.
3. A steer never interrupts a streaming reply, a running tool, or an open
   approval or question.
4. A steer is never lost: late, stopped or failed delivery puts it back at the
   front of the queue.
4a. A delivered steer stays in the conversation like any user message: it is
   in the compaction summary, memory extraction, `/save` and resume replay.
5. `/queue` lists, drops, edits and reorders waiting items in both front-ends.
6. A setting holds typed messages until background subagents finish.
7. Today's ordering rules and tests keep passing unchanged.

### Non-goals

- Steering a running child (`/steer @handle`). That is F47, planned in its own
  doc. Here `/steer` already parses a leading `@<handle>` as an address and
  answers "steering a subagent is not supported yet", so the text is never
  sent to the parent by mistake. Section 4.7 lists what this build keeps open
  for F47.
- A durable queue. It stays in memory for the session, as today.
- `@file` references and attachments inside a steer. A steer is plain text.
- Steer in headless `-p` runs and worker jobs (no interactive input).
- Key bindings for editing the queue in the TUI. Commands only in this pass.

### What would make this a failure

- The model drops its current task and starts over when it reads a steer.
- A steer bypasses the input guardrails.
- Any write to stdout or stderr from the graph thread (AGENTS.md invariant).

## 2. What exists today

- **TUI** ([app.py](../../../packages/ziro-cli/src/ziro_cli/tui/app.py)): three
  lists feed turns: `_pending_input` (typed lines), `_pending_reinvokes`
  (subagent re-invokes) and `_pending_wakes` (monitor wakes). `_drain_pending`
  takes all three and `_drain_seq` runs them in that class order; `_requeue`
  puts back what a failed item left. Two more lists are display-only:
  `_pending_subagent_events` and `_pending_monitor_lines`.
- **REPL** ([main.py](../../../packages/ziro-cli/src/ziro_cli/main.py)):
  `InflightBuffer`, one `asyncio.Queue` per thread with `inflight_max_depth`.
  A producer task reads the terminal; the consumer takes one line per turn
  boundary. `/stop` is intercepted in the producer. The REPL does not use
  `TurnRunner`: it fills `session.config["configurable"]` and calls
  `session.graph.ainvoke` itself (around `main.py:463-478`).
- **`TurnRunner`** ([runner.py](../../../packages/ziro-core/src/ziro/runtime/runner.py))
  starts a turn in two places, each building its own `configurable`:
  `run_turn` and the cut-off resume.
- **Drain order.** `_drain_pending` takes a snapshot of all three lists. A line
  typed while the drain runs waits for the next drain, behind the re-invokes
  and wakes already taken.
- **Commands while busy:** `SAFE_WHILE_BUSY_COMMANDS` in
  [builtins.py](../../../packages/ziro-cli/src/ziro_cli/commands/builtins.py)
  already lets 21 commands run mid-turn in the TUI. (The issue text says only
  `/quit` does; that is out of date.) The REPL has no such path.
- **Approvals** ([approvals.py](../../../packages/ziro-core/src/ziro/graph/approvals.py)):
  a prompt is a future the tool node waits on, so the agent node is not running
  while a prompt is open.
- **Model-call seam:** `agent_node` in
  [nodes.py](../../../packages/ziro-core/src/ziro/graph/nodes.py) builds the
  request once per step and appends request-only notes (`repeat_note`,
  `time_left_note`) at the tail.
- **Child config** is built key by key in `subagents/orchestrator.py`, so a
  new `configurable` key does not reach a child unless added there.

## 3. Approaches

| | Approach | Trade-off |
|---|---|---|
| A | **One core queue with priority classes; steers are items the graph takes at the agent-node seam, persisted as tagged human messages.** | One structure to test; late steers fall out for free (an untaken steer is simply the next item). Touches many call sites in `app.py`. |
| B | Keep the TUI lists and `InflightBuffer`; add a separate steer inbox only. | Smallest diff, but the queue stays invisible and uneditable, and two front-ends keep two implementations. Half the issue is left open. |
| C | Deliver a steer as a request-only tail note (like `time_left_note`). | No state change, but the model forgets the steer after one step and the transcript never shows it. |

**Chosen: A.** B leaves requirements 1 and 5 unmet. C fails the purpose: a
correction has to stay in the conversation.

## 4. Design

### 4.1 `SessionQueue` (`ziro/queue/session.py`)

One instance per session, owned by the front-end. In memory, guarded by one
`threading.Lock` because the graph thread takes steers from it.

```python
Kind = Literal["steer", "message", "reinvoke", "wake"]

@dataclass
class QueueItem:
    id: int                      # short counter, shown to the user
    kind: Kind
    payload: str | HumanMessage  # typed text, or a prepared wake / re-invoke
    created_at: float
    in_flight: bool = False      # a steer the graph took, not yet confirmed
```

Methods (all non-blocking):

- `put(kind, payload) -> QueueItem | None`: `None` when a `message` would pass
  `inflight_max_depth`. Other kinds are not capped.
- `begin_drain() -> int`: returns the newest item id. A drain passes it to
  `pop_next` so it runs only what was waiting when it began, which is today's
  snapshot behaviour.
- `pop_next(upto, *, hold_messages=False) -> QueueItem | None`: the next item
  with `id <= upto`, by class then arrival: `steer`, `message`, `reinvoke`,
  `wake`. This is today's order with late steers in front. A waiting steer is
  returned whatever its id (a correction never waits behind a drain).
  `hold_messages=True` skips `message` items (section 4.5).
- `take_steers() -> list[QueueItem]`: marks every waiting steer `in_flight` and
  returns them. Called from the graph thread. It fires no callback.
- `settle(delivered_ids)`: drops in-flight steers whose id is in
  `delivered_ids` and puts the others back as waiting. Called by the host at
  turn end.
- `clear(kinds)`: for a thread, user or agent switch (section 4.2).
- `items()`, `drop(id)`, `edit(id, text)`, `up(id)`: for `/queue`. `edit` and
  `up` apply to `steer` and `message` items that are not in flight.
- `on_change(callback)`: the TUI panel and status line subscribe. Callbacks
  fire only from the methods the front-end calls on its own thread (`put`,
  `pop_next`, `settle`, `clear`, `drop`, `edit`, `up`), never from
  `take_steers`. So no callback runs on the graph thread, and the REPL's
  `asyncio.Event.set()` is always called on its own loop.

A slash command typed mid-turn that is not safe-while-busy is a `message` item;
the front-end dispatches it as a command when it is popped, as today. There is
no separate `command` kind (my call: the issue lists one, but the text already
says what it is).

`_pending_subagent_events` and `_pending_monitor_lines` stay as they are. They
are display events, not turn inputs.

### 4.2 Front-ends

- **TUI:** `_pending_input`, `_pending_reinvokes` and `_pending_wakes` are
  replaced by the queue. `_drain_seq` becomes
  `upto = begin_drain()` then a loop over `pop_next(upto)`. Because an item
  leaves the queue only when it is about to run, `_requeue` is deleted: a
  failed item is reported and the rest are still queued. The "queued (after
  current turn)" line stays.
- **REPL:** the producer calls `put`; the consumer awaits an `asyncio.Event`
  set by `on_change`, then pops one item. `InflightBuffer` is deleted. A full
  queue prints "queue full (16), line not queued" in place of blocking the
  producer (behaviour change, my call: the TUI cannot block, and one rule for
  both is simpler).
- **Busy commands, TUI:** add `steer` and `queue` to `SAFE_WHILE_BUSY_COMMANDS`.
- **Busy commands, REPL:** the producer runs only `/stop` (today), `/steer` and
  `/queue` at once. It must not run the rest of `SAFE_WHILE_BUSY_COMMANDS`:
  that list was built for TUI handlers, and `/agent`, `/model`, `/new`,
  `/thread` and `/fork` would swap `session.graph` or the thread while
  `ainvoke` is in flight.
- **"A turn is running"** means: in the TUI, `_busy or _turn_scheduled`; in the
  REPL, a flag set around the `ainvoke` loop. `/steer` queues a steer item in
  that state and otherwise dispatches a normal message. A steer queued in the
  gap between two drained items is popped first and runs as a normal message.
- **Switching thread, user or agent** (`/thread`, `/new`, `/user`, `/agent`,
  `/fork`): `clear({"steer", "reinvoke", "wake"})`, since those belong to the
  old thread; the transcript says how many steers were dropped. Typed messages
  keep whatever `_pending_input` does today at each of those points.

### 4.3 Steer delivery

1. `/steer <text>` while a turn runs: `queue.put("steer", text)`, and the
   transcript shows `steer queued: <text>`. With no turn running it is
   dispatched as a normal message at once.
2. Whoever starts an interactive turn puts `take_steers` in `configurable`,
   next to `ask_human`. That is three places: `TurnRunner.run_turn`, the
   runner's cut-off resume, and the REPL's own `configurable.update` in
   `main.py`. Headless runs, worker jobs, `/side` and children do not get it
   (the child config is built key by key).
3. At the top of `agent_node`, before the retry loop:
   `items = cfg.get("take_steers", list)()`. For each item:
   - run the input guard on the text (`evaluator.evaluate_input`). A blocked
     steer is dropped and reported through `turn_notices`
     ("steer blocked: <reason>").
   - otherwise build
     `HumanMessage(content=STEER_NOTE + text, additional_kwargs={STEER: item.id})`.
4. The steer messages go into the request after the history and before the
   request-only tail, and into the node's update **before** the response:
   `{"messages": [*steers, response]}`. They are persisted, so later steps and
   resumed threads see them, and the cached prefix only grows.
5. At turn end (normal, failed or stopped) the host reads the thread's state,
   collects the `STEER` ids present in its messages, and calls
   `settle(ids)`. A steer taken by a step that never committed is not in state,
   so it goes back to the front of the queue. There is no mid-stream confirm,
   so the TUI and the REPL (which has no stream) use the same rule.
6. A steer still waiting at turn end is the first item `pop_next` returns. It
   runs as a normal message, without the note.

`STEER_NOTE` is fixed text in the message, not in the system prompt, so the
system prompt stays byte-identical:

> [The user sent this while you were working. Take it into account and continue
> the current task. Do not start over.]

`STEER` (`"ziro_steer"`) is a new tag in
[state.py](../../../packages/ziro-core/src/ziro/graph/state.py). It does
**not** join `_SYNTHETIC_HUMAN_TAGS`: `is_synthetic_human` is also what drops a
message from the compaction summary (`compaction/summarizer.py:44`), memory
extraction (`memory/extract.py:179`), `/save` and the TUI's resume replay, and
a steer must stay in all of those (requirement 4a). The rule for each caller
of `is_synthetic_human`:

- **Turn-boundary scans skip a steer** (it is not a new turn): `is_turn_start`,
  and the "latest real user message" scans in `nodes.py` (the reprompt scan
  near line 312, `turn_from` in `agent_node`) and anything that resets a
  per-turn budget. Otherwise `pre_turn` hooks re-fire and the tool-round budget
  resets mid-turn.
- **Content scans keep a steer**: compaction, memory extraction, export,
  resume replay, thread titles.

The builder classifies every caller under this rule and adds
`is_turn_boundary_human(m)` (a real human message that is not a steer) for the
first group. Transcripts render a steer as a user line marked "steer", with
the note stripped.

**Safe points.** The top of `agent_node` is the only one. It runs after every
tool round and after compaction, and never while a tool, a stream or an
approval is in progress. A steer typed while an approval modal is open is
therefore delivered after the answer, with no extra code.

### 4.4 `/queue`

```
/queue                 list waiting items: id, kind, first 60 characters
/queue drop <id|all>   remove
/queue edit <id> <text>
/queue up <id>         move to the front of its class
```

The TUI shows a read-only panel above the input when the queue is not empty:
up to three items and "+N more". It is hidden when the queue is empty, so
existing UI snapshots do not change.

### 4.5 Waiting for background subagents

`queue_policy` gains `deliver_when: turn_end | all_idle` (default `turn_end`,
today's behaviour). With `all_idle`, the front-end calls
`pop_next(hold_messages=bool(list_background_subagents(thread)))`: typed
messages wait, while re-invokes and wakes still run. The status line shows
"queued: 2, waiting for 1 subagent". A subagent finishing triggers a drain, as
it does today.

### 4.6 SDK

`Agent.steer(text: str) -> bool` in
[agent.py](../../../packages/ziro-core/src/ziro/agent.py): `True` when a turn
is running and the steer was queued for it, `False` otherwise (the embedder
sends a normal message). The `Agent` owns a `SessionQueue` used for steers
only. It has no consumer for late steers, so at turn end any steer that was
not delivered is removed and returned in `TurnResult.undelivered_steers:
list[str]`; the embedder decides whether to send it as a message.

### 4.7 Kept open for F47 (child steering)

1. `agent_node` reads steers only through `cfg.get("take_steers")`. It knows
   nothing about the session queue, the front-end or the sender.
2. An item returned by `take_steers` has `id`, `text` and an optional `source`
   (default `user`). `STEER_NOTE` is chosen from `source`, so F47 can add a
   "from the agent that started you" note without touching the seam.
3. The tag, the guard step and the turn-boundary rule live in core and apply
   to any thread, not only the root.
4. "Which steer ids are in this thread's messages" is one core helper. The
   host uses it at turn end; F47 uses it per child attempt.

## 5. Build order

Each step lands green on its own.

1. `SessionQueue` with unit tests. Port the ordering cases from
   `tests/test_queue.py`, `tests/test_tui.py`, `tests/test_instant_tui.py` and
   `tests/test_monitor_wake.py` to it first.
2. TUI onto the queue. No behaviour change; existing TUI tests pass untouched.
3. REPL onto the queue; delete `InflightBuffer`.
4. Steer in the graph: tag, note, `agent_node` seam, guard, confirm and restore.
5. `/steer` and `/queue` commands, the TUI panel, the busy allowlist.
6. `deliver_when`.
7. `Agent.steer`, docs, AGENTS.md map entry.

Step 2 is not parallel-safe: it rewrites about 50 references in `tui/app.py`.
Land it on a quiet tree.

## 6. Tests

- Queue: class order, FIFO within a class, cap on messages only, edit, drop,
  up, `settle` restore, `clear` by kind, thread safety under concurrent `put`
  and `take_steers`, and no callback fired by `take_steers`.
- Drain: a line typed while a drain runs does not jump ahead of the re-invokes
  and wakes that drain already holds (today's snapshot behaviour).
- Tag: a steer is in the compaction summary input and the memory-extraction
  input, and does not make `is_turn_start` true.
- Graph (fake model): a steer queued during a tool round is in the next
  request and in state before the reply; two steers keep their order; a
  blocked steer is dropped with a notice; a steer taken by a failing step is
  restored; a child's config has no `take_steers`.
- Hosts: a steer queued after the last model call started runs as the next
  message, ahead of other queued lines; a turn started by the cut-off resume
  takes steers; the REPL takes steers and settles them without a stream.
- REPL: `/agent` typed mid-turn is queued, not run.
- SDK: a late steer comes back in `undelivered_steers`.
- Approval: a steer queued while a prompt is open is delivered after the answer.
- Front-ends: `/steer` and `/queue` run mid-turn in the TUI and the REPL;
  `deliver_when: all_idle` holds typed lines and still runs re-invokes.
- `uv run pytest` and `uv run mypy .` clean. UI snapshots regenerated on Linux
  only if the panel is visible in a snapshot.

## 7. Risks

- **The model restarts the task.** Mitigated by the note. Check on a real model
  in one eval scenario (a long tool loop steered once) before calling it done.
- **Ordering regressions in the TUI.** Mitigated by porting the tests before
  the swap (step 1 before step 2).
- **A steer inside a turn that is about to hit its tool-round budget.** The
  steer does not reset the budget. Accepted: the user can send a normal message.
- **Guard latency.** The local guard runs on the graph thread before the model
  call, as it does at turn start. A steer adds one check.

## 8. Left to the builder

- How each host reads the thread's state at turn end, including after a
  failure or `/stop`.
- Where `agent_node` gets the guard evaluator (the graph builder has both).
- The panel's styling, within the existing theme tokens.

## 9. Calls I made (not decided by the user)

- No `command` item kind.
- A full queue rejects the line in the REPL where it used to block.
- TUI queue editing is commands only; no key bindings.
- A steer keeps its place in compaction, memory, export and replay, and is
  skipped only by turn-boundary scans.
- A steer always pops first, even ahead of a drain already in progress.
- A thread, user or agent switch drops waiting steers, re-invokes and wakes.
- In the REPL only `/stop`, `/steer` and `/queue` run mid-turn.
- `Agent.steer` returns a bool and never sends a message itself; a late steer
  comes back in `TurnResult.undelivered_steers`.

## 10. Review record

An independent builder review (Claude Opus 5.5, 2026-11-15) checked this
document against the code. Its findings are folded in above: the REPL does not
use the runner; the drain is a snapshot; the synthetic tag would have dropped
steers from compaction and memory; callbacks must not fire on the graph
thread; the REPL must not run the TUI's busy allowlist; the cut-off resume
path; the SDK's late steer; clearing on a thread switch.

## 11. Revisions after the plan review (2026-11-16)

An independent review (Claude Fable 5.2) of the implementation plan
(`docs/superpowers/plans/2026-11-16-f58-session-queue-steer.md`) found that
two delivery rules above lose or duplicate steers. These replace them:

1. **The seam is `steer_source`, not `take_steers`** (4.3 item 2, 4.7 item 1).
   It is an object with `take() -> list[Steer]` and `drop(id)`. `drop` lets
   the node discard a steer the guard blocked, so it is not restored and sent
   again. A `Steer` has `id` (display), `token` (uuid), `text` and `source`
   (`user`, `parent` or `peer`).
2. **One handle per turn** (4.1 `take_steers`, 4.3 item 5). The front-end
   calls `queue.begin_turn()` and passes the handle as `steer_source`. At turn
   end it calls `close_turn(handle)` first, so an `agent_node` that outlives
   `/stop` on its executor thread cannot take a steer afterwards.
3. **Delivery is a state channel, not a message scan** (4.3 item 5, 4.7
   item 4). The node writes the tokens it delivered to `steers_delivered` in
   the same update as the steer messages; the channel resets at turn start
   like `turn_notices`. `settle(handle, tokens)` removes those and restores the
   rest. Scanning the thread for ids matched old steers after a resume and
   missed steers compacted mid-turn. The message tag holds the token.
4. **`collect_turn_reply` is a turn-boundary scan** (4.3), so the reply text
   before a steer is kept.
5. **A failed queued item stops the drain** and leaves the rest queued (4.2);
   the next drain runs them.
6. **The TUI gains the message cap** (4.1 `put`): a full queue shows
   `queue full (<n>), line not queued` and keeps the text in the input.
7. **`deliver_when: all_idle` in the REPL polls** once a second (4.5); the
   REPL has no subagent-done push.
8. **`Agent.steer` also works during `astream`** (4.6).
9. **Settle runs before any deferred thread or agent switch**, and the clear
   on a switch is one call where the thread id changes (4.2).
10. **`all_idle` counts running children only** (4.5): finished runs stay in
    `list_background_subagents` until read. A subagent finishing triggers a
    drain even with completion notices off, and the drain reschedules only
    when an item can run, so held messages cannot spin it.
11. **Tokens are read after the turn has really ended** (4.3 item 5): the
    runner reads `steers_delivered` on the graph loop once the graph task has
    unwound, and the front-end settles after that, unconditionally. Reading
    while a stopped turn is still unwinding could restore a steer that was
    delivered and run it twice. The end is marked by the graph-loop task's
    done callback, and the wait is bounded (5 s, then settle as undelivered)
    so a tool that ignores cancellation cannot stall the queue. On a timeout the
    tokens are read once more (2 s bound); only a step that commits after
    that read can still duplicate one steer, which is accepted and logged. A
    second `/stop` during the wait only reports that the turn is stopping.
12. **An agent switch clears steers too** (4.2): `/agent` keeps the thread
    id, so the clear keys on thread or agent changing.
