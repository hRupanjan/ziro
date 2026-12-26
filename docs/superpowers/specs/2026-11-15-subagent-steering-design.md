# Steering a running subagent (F47): design, planned ahead

Status: draft for approval (2026-12-25). First written 2026-11-15 ahead of F58;
updated against the shipped code after F58 (#285) and F45 (#273) merged.
Stage 1 (steering) has a plan:
[2026-12-25-f47-subagent-steering.md](../plans/2026-12-25-f47-subagent-steering.md).
Stage 2 (the Agent Protocol transport) is an outline.
Issue: [#194](https://github.com/hRupanjan/ziro/issues/194) (F47, wave 14).
Builds on: [2026-11-15-session-queue-steer-design.md](2026-11-15-session-queue-steer-design.md)
(F58, shipped). Related: F59 [#259](https://github.com/hRupanjan/ziro/issues/259)
(teammate messages, uses this inbox), F56
[#200](https://github.com/hRupanjan/ziro/issues/200) (external harnesses as
children, owns the backend seam), F45 (shipped: child approvals, spawn records).

**Corrections to issue #194.** The issue predates F45 and F58. It names a new
function `update_background_subagent`: the function is `steer_subagent`, next to
`kill_background_subagent`. It proposes an `async_tasks` state channel: the F45
spawn records already give durable, uniform status, so no channel is added. The
"F-chat-queue pattern" it points at is now `SessionQueue` and the
`SteerSource` seam. A child reads a steer before its next model call, not on
its "next turn": a child has one turn.

## 1. Goal

A running child can be given a new instruction without killing and
respawning it. Two senders:

- **The user:** `/steer @sub_2 only touch the parser, leave the tests`.
- **The parent agent:** a `steer_subagent(handle, message)` tool, ziro's
  equivalent of deepagents' `update_async_task`.

The child reads the instruction before its next model call, as the parent does
for a plain `/steer` in F58.

### Requirements

1. One delivery mechanism for parent and child: the F58 safe point in
   `agent_node`.
2. Works for a child running in the background and for one the parent's turn
   is waiting on.
3. A steer sent to a child that has finished, failed or been killed is refused
   with a clear message. Nothing crashes and nothing is queued.
4. A steer accepted by a running child is acted on: if the child reaches its
   final answer first, it is sent back to work with the steer (bounded, 4.2).
5. A steer can never widen what the child may do. It is text only.

### Non-goals

- Steering a child of a child from the user's prompt. The user addresses the
  root thread's children only; a child steers its own children with the tool.
- A durable steer inbox. An accepted steer that has not been delivered is lost
  if the process dies (delivered steers are in the child's checkpointed thread).
- Steering compiled children (`AgentSpec.compiled`) and, later, external
  harnesses (F56). They do not run `agent_node`. Refused with "this subagent
  cannot be steered".
- Steering a child that has no handle: one started by the headless
  `dispatch_subagents` path (`run_subagents` never registers in `_SUB_BG`), or
  a foreground child recovered after a crash.
- The operator inbox the F45 spec (section 12) mentions under F47: a prompt
  answered after its process exited. It is an approvals feature and needs its
  own spec.
- The Agent Protocol transport (stage 2, outlined in section 6).

### What would make this a failure

- A steer raises the child's rights, timeout or tool-round budget.
- A steer is silently dropped after the sender was told it was accepted.
- The child treats the steer as a new task and discards its work.

## 2. What exists today

- In an interactive session every child, background or awaited, goes through
  `start_background_subagent` in
  [orchestrator.py](../../../packages/ziro-core/src/ziro/subagents/orchestrator.py)
  and is registered as a `BackgroundSubagent` in `_SUB_BG[thread_id][handle]`
  with a `sub_N` handle. That is why `kill_subagent` works on an awaited child.
- Status values: `queued | running | completed | failed | cancelled`.
- The parent's tools ([tool.py](../../../packages/ziro-core/src/ziro/subagents/tool.py)):
  `spawn_subagent`, `dispatch_subagents`, `read_subagent`,
  `get_subagent_transcript`, `kill_subagent`.
- `run_subagent` walks a list of model candidates. Each attempt runs on a
  **fresh** child thread (`<run_id>::m<i>`) with a `child_config` built key by
  key, so a key reaches the child only if added there.
- A ziro child runs the same `agent_node` as the parent. A compiled child runs
  its own graph.
- `_stop_continuations` already sends a finished child back to work on its own
  thread (`graph.ainvoke` with one more message, same `child_config`), used by
  `SubagentStop` hooks.
- F45 gave a child its own approval path (`child_ask`); a child waiting on an
  approval is not in `agent_node`.
- F58, as shipped: `agent_node` (`graph/nodes.py:522`) reads
  `cfg.get("steer_source")`, a `SteerSource` (`graph/steer.py`) with
  `take() -> list[Steer]` and `drop(steer_id)`. For each steer it runs the
  input guard, then the `pre_turn` hook with `event_data["steer"] = True`, then
  builds the message with `steer_message`. A blocked steer is dropped at the
  source. The tokens of the delivered ones are written to the
  `steers_delivered` state channel in the same update as the model's reply, so
  a step that never committed delivered nothing. `SessionQueue.settle(handle,
  tokens)` then removes the delivered ones and restores the rest.
- `Steer.source` already allows `parent` and `peer`, but `STEER_NOTES` holds
  only `user`; a steer from another source is dropped with a notice.
- `/steer @x ...` already parses the address and refuses with
  `SUBAGENT_STEER_REFUSED` (`ziro_cli/commands/queue_cmds.py`).
- A spawn record stores the child's `configurable` minus `LIVE_KEYS`
  (`graph/approvals.py:52`). A key holding a live object that is not in that
  set makes the record unwritable, and a child that cannot be recorded is
  **not started**. `steer_source` is not in the set today.

## 3. Approaches

| | Approach | Trade-off |
|---|---|---|
| A | **Give each child its own steer inbox and wire it to the F58 seam in `agent_node`.** | One delivery path for parent and children; safe points, guard and tagging come for free. Needs F58 first. |
| B | Kill the child and respawn it with the old transcript plus the new instruction. | Works for any child kind, but loses in-flight tool work, costs a full re-read, and changes the handle. |
| C | Deliver the steer as a new run on the child's thread (interrupt the current one). This is how a remote Agent-Protocol child must be steered. | Right for stage 2. For a local child it cancels a running tool, which F58 rules out. |

**Chosen: A** for local ziro children. C is the stage 2 mapping for remote
children. B stays what the user can already do by hand.

## 4. Design (stage 1)

### 4.1 `SteerInbox` (`ziro/queue/steer.py`)

A small thread-safe class holding the steers for one running child:

```python
class SteerInbox:
    def put(self, text: str, source: SteerFrom, *,
            token: str | None = None,
            on_lost: Callable[[str], None] | None = None) -> Steer | None  # None once closed
    def begin_attempt(self) -> AttemptSteers      # the SteerSource of one attempt
    def settle(self, handle: AttemptSteers, delivered: set[str]) -> None
    def requeue_delivered(self) -> None           # failover: the attempt's thread is gone
    def waiting(self) -> bool                     # takes nothing
    def close_if_empty(self) -> bool              # atomic: nothing waits, and nothing more can
    def close(self) -> list[Steer]                # what was never delivered, blocked ones included
```

`SteerFrom` is the `Literal["user", "parent", "peer"]` that `Steer.source`
already has. `AttemptSteers` is what `TurnSteers` is for the session queue:
`take` marks steers in flight, `drop` discards one, and a closed handle returns
nothing, so an attempt that outlives its end takes no steer.

`settle` always comes before `close`: a close that ran first would report
delivered steers as lost. The first `close` fixes the list and runs the
callbacks; a later one returns the same list and runs nothing, so the end of the
run loop and `_finish` can both call it.

`put` after `close` returns `None`. That one rule makes requirement 3
race-free: a steer is accepted before the child ended, or refused.
`close_if_empty` is the same rule at the final answer: either a steer is
waiting and the child goes on, or the inbox is shut and the sender is told.

`SessionQueue` keeps its own steers and does not use this class.

### 4.2 Wiring a child

- `start_background_subagent` decides from the child's profile whether it can
  be steered, creates a `SteerInbox`, stores it on the `BackgroundSubagent`
  (`bg.steers`) and passes it to `run_subagent`. A compiled child gets `None`.
- `run_subagent` puts `steer_source: inbox.begin_attempt()` into each attempt's
  `child_config`. The config is built key by key, so a grandchild never sees
  its grandparent's handle.
- `steer_source` joins `LIVE_KEYS`.
- **After each attempt** `run_subagent` reads `steers_delivered` from the
  child's state, before the child thread is dropped, and settles the handle.
  - Undelivered steers go back to waiting for the next attempt.
  - **Model failover:** the next attempt starts on a fresh thread, so
    `requeue_delivered()` puts the steers the failed attempt had taken back at
    the front. (Failover only happens when no tool ran, so no work is redone.)
- **At the child's final answer**, before the result is built: while a steer is
  waiting, the child is sent back to work on its own thread, at most
  `MAX_STEER_CONTINUATIONS = 2` times. The input is a short fixed message with
  the `STOP_CONTINUE_TAG`, and the steers arrive through `agent_node` like any
  other, so the guard, the hook and the token rule apply. (An empty input would
  not do: `input_guard` reads the last message.) Stop hooks run after the steer
  continuations; if a hook sends the child back and a steer arrives meanwhile,
  the check repeats within the same bound.
- The parent gets the corrected answer only: the summary is built from what follows
  the last steer continuation that produced a reply.
- A steer continuation gets a fresh step budget, at most twice per run. The
  Stop-hook limit is shared across the whole run.
- Each continuation calls `durable.step()` first, as Stop-hook continuations
  do, so a crash resumes with the right step budget.
- **A child killed during a continuation is settled like one killed in its first
  run.** Today `run_subagent` runs `_stop_continuations` after the `try` whose
  `CancelledError` handler saves the result, so a kill there leaves the spawn
  record `running` and the child is offered again after a restart. The
  continuations get the same `CancelledError` and `LeaseLost` handling. This
  also fixes the existing Stop-hook case.
- **A recovered background child** gets a new inbox and handle. A spawn call
  that reattaches to a run already driven elsewhere closes its inbox at once:
  it has no way to reach that run.
- When the run ends for any reason, cancellation included,
  `BackgroundSubagent._finish` closes the inbox. What it returns is reported:
  - `SubagentRunResult.undelivered_steers` holds the texts, and the rendered
    result gains a "steers not delivered (too late or blocked): ..." line;
  - each steer's `on_lost` callback runs, which is how a front-end tells the
    user;
  - a structured result must stay pure JSON, so there only the callback and the
    file log report it.

### 4.3 What the child sees

The same persisted, tagged human message as F58, with a note that names the
sender. Fixed text, not in the system prompt:

- from the user: "[The user sent this while you were working. Take it into
  account and continue the current task. Do not start over.]"
- from the parent: "[The agent that started you sent this while you were
  working. Take it into account and continue the current task. Do not start
  over.]"

The user note is the shipped one. The parent note is new in `STEER_NOTES`. A
steer whose source is not the user also carries that source in its tag, so
code that reads "what the user said" (memory extraction) can tell them apart.
A user steer's message stays byte-identical to F58's.

The input guard and the `pre_turn` hook run on the text in both cases, as in
F58. They run in the child's step, after the sender was answered, so a blocked
steer is reported with the undelivered ones and not by the send itself.

A steer changes nothing else about the run: not the rights ceiling, the
permission policy, the child's timeout (`subagents.timeout_s`), nor its
tool-round budget. It is skipped by turn-boundary scans, as in F58.

### 4.4 Senders

- **Core function** `steer_subagent(thread_id, handle, text, source, *,
  on_lost=None) -> SteerOutcome` in `orchestrator.py`, next to
  `kill_background_subagent`. Outcomes, each with a one-line message:
  `accepted`, `no_such_handle`, `finished` (with the status, or "is finishing"
  when the inbox closed first), `not_steerable` (compiled child, a child without a checkpointer, and a harness
  child once F56 exists: whichever of F47 and F56 lands second adds that refusal
  and its test).
  A `queued` child (waiting on the `max_parallel` semaphore) accepts: the steer
  is delivered at its first step.
- **Tool** `steer_subagent(handle, message)` in `tool.py`, registered with the
  other subagent tools and under the same permission namespace. It returns the
  outcome text and never waits for delivery. It joins `COMPANIONS`
  (`tools/registry.py`), so it is bound wherever a spawn tool is.
- **User** `/steer @<handle> <text>`: both front-ends replace the
  `SUBAGENT_STEER_REFUSED` branch with a call to the core function on the
  current thread. It works while the parent is idle too, since a background
  child may outlive the turn. The transcript shows `steer -> sub_2: <text>`.
  `/tasks` already lists the handles.
- **Completion** for `/steer @`: handles of running children.
- **SDK** `Agent.steer(text, *, handle=None)`: with a handle it steers that
  child and returns `True` only when it accepted.

### 4.5 Awaited children

A child the parent's turn is waiting on is steerable by the user (the parent
model is blocked in the tool call and cannot steer it). No extra code: awaited
children are in `_SUB_BG` too. If the user steers the **parent** while it waits
on a child, F58 already delivers that at the parent's next safe point, which
is after the child returns.

## 5. Tests and build order

The build order is the plan's.

Tests (fake models throughout):

- a steer sent during a child's tool round is in the child's next request;
- a steer sent to a completed, failed, cancelled or unknown handle is refused
  with the right outcome and queues nothing;
- a child with a steer inbox still writes its spawn record (`LIVE_KEYS`);
- a steer accepted just before the final answer causes exactly one
  continuation, and the returned result reflects it;
- after two continuations the leftover steer is reported, not looped on;
- failover: a steer delivered to attempt 1 is delivered again to attempt 2;
- a steer sent while the child waits on an approval is delivered after the
  answer;
- a steer the guard blocks is listed in the result as not delivered;
- a recovered background child takes a steer;
- a steer left at the cap is in the result, and a delivered one is never
  reported as lost;
- a child killed during a steer or Stop-hook continuation has a settled record;
- a compiled child returns `not_steerable`;
- an awaited child is steerable by `/steer @handle`;
- the child's rights, timeout and tool-round count are unchanged by a steer;
- a `put` racing `close` is either accepted and delivered or refused, never
  accepted and lost (run the pair in a loop);
- `uv run pytest` and `uv run mypy .` clean.

## 6. Stage 2 outline: Agent-Protocol transport

**What:** a child that runs in another process or server, started, checked,
steered, cancelled and listed over the Agent Protocol against a `graph_id` and
`url`.

**Decided now:**

- It is a second backend behind F56's `ChildBackend` seam
  ([harness children](2026-12-25-harness-children-design.md), section 4.2), not
  a protocol of its own. In that draft the graph path stays outside the seam,
  so local children keep the inbox of section 4, and the remote backend adds
  what only it needs: an optional `steer` on its session and a stored remote id.
  `steer_subagent` calls the session's `steer` for a child that has one.
- A remote child is declared in the subagent's `*.agent.md` (`graph_id`, `url`,
  `headers`). Header values follow the MCP secret-scrub rules and are never
  shown to the model.
- Steering a remote child is approach C: a new run on the same remote thread.
  It interrupts the remote run, so the tool description says so for remote
  children.
- Rights and caps are checked at dispatch on the ziro side, as for local
  children. What the remote graph does with its own tools is outside ziro's
  permission layer; the doctor and the spawn menu label remote children as
  such.
- Listing and reading use the F45 spawn records, extended with a `remote`
  field. No new `async_tasks` state channel: the issue proposes one, but the
  spawn records already give durable, uniform status for local children, and
  a second source of truth would have to be kept in step with them.

**Open:**

- The exact Agent-Protocol calls and the multitask option that steering maps
  to. Verify against the current protocol and the `deepagents` async-subagents
  code before planning; nothing here was checked against them.
- Whether a remote child's approvals can reach the user through F45's queue, or
  remote children must run without `ask` rules.
- Streaming a remote child's progress into the event channel.

## 7. The F58 contract this rests on (shipped, checked 2026-12-25)

1. `agent_node` reads steers only through `cfg.get("steer_source")` and knows
   nothing about the queue, the front-end or the sender.
2. The note is chosen from `Steer.source`; an unknown source is dropped, never
   a crash.
3. The tag, the guard, the hook and the turn-boundary rule apply to any thread.
4. `parse_steer` splits a leading `@<handle>` off, so `/steer @x ...` is never
   sent to the parent as text.
5. Delivery is confirmed by token from `steers_delivered`, never by scanning
   messages.

## 8. Risks

- **The continuation makes a child run longer than its window.** It runs inside
  the same timeout, so a late steer near the deadline may time the child out.
  Accepted; the result says so.
- **A parent that steers in a loop.** `steer_subagent` counts as a tool round
  for the parent, so the tool-round budget and the repeat guard bound it.
- **Prompt injection through a parent steer.** The same exposure as the spawn
  task text; the child's rights ceiling is unchanged, and the guard runs.
- **Failover re-delivery repeats a steer the first attempt already acted on.**
  Accepted: the first attempt's work is discarded with its thread.

- **A steer that gets blocked at the final answer costs one model step.** The
  continuation message is already in the thread when the guard drops the steer.
  Accepted: it is rare and bounded.

## 9. Decisions for the owner

| # | Decision | Recommended default |
|---|---|---|
| 1 | Who can the user steer? | The current thread's own children only. A nested child is steered by its parent. |
| 2 | What happens to a steer accepted just before the final answer? | The child continues, at most 2 times; then the steer is reported as not delivered. |
| 3 | Does a `queued` child accept steers? | Yes; it reads them at its first step. |
| 4 | Does an undelivered steer survive a crash? | No, the inbox is in memory. F59's mailbox is durable. |
| 5 | May the parent model steer without a permission prompt? | Yes, like `kill_subagent`: text only, and the child's rights do not change. |
| 6 | When is stage 2 built? | After F56 phase 1, on its `ChildBackend`. #194 closes with stage 1 and stage 2 gets its own issue. |

## 10. Not verified

- Nothing was run for this update: claims come from reading the code at
  45dd7e01.
- The Agent Protocol calls in section 6 are unchecked.
