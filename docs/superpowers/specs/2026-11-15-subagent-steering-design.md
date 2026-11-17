# Steering a running subagent (F47): design, planned ahead

Status: planned ahead on 2026-11-15 so F58 leaves room for it; not approved for
build. Stage 1 (steering) is written to be planned from; stage 2 (the
Agent-Protocol transport) is an outline.
Issue: [#194](https://github.com/hRupanjan/ziro/issues/194) (F47, wave 14).
Builds on: [2026-11-15-session-queue-steer-design.md](2026-11-15-session-queue-steer-design.md)
(F58). Related: F59 [#259](https://github.com/hRupanjan/ziro/issues/259)
(teammate messages), F56 [#200](https://github.com/hRupanjan/ziro/issues/200)
(external harnesses as children), F45 (shipped: child approvals, spawn records).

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
   final answer first, it is sent back to work once with the steer.
5. A steer can never widen what the child may do. It is text only.

### Non-goals

- Steering a child of a child from the user's prompt. The user addresses the
  root thread's children only; a child steers its own children with the tool.
- A durable steer inbox. An accepted steer that has not been delivered is lost
  if the process dies (delivered steers are in the child's checkpointed thread).
- Steering compiled children (`CompiledSubAgent`) and, later, external
  harnesses (F56). They do not run `agent_node`. Refused with "this subagent
  cannot be steered".
- The Agent-Protocol transport (stage 2, outlined in section 6).

### What would make this a failure

- A steer raises the child's rights, timeout or tool-round budget.
- A steer is silently dropped after the sender was told it was accepted.
- The child treats the steer as a new task and discards its work.

## 2. What exists today

- Every child, background or awaited, goes through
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
- After F58: `agent_node` calls `cfg["take_steers"]()` at the top of each step
  and turns each item into a persisted, tagged human message; the host settles
  what was delivered at turn end.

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

A small thread-safe class holding steer items for one running agent:

```python
@dataclass
class SteerItem:
    id: int
    text: str
    source: Literal["user", "parent", "peer"]   # "peer" is reserved for F59
    in_flight: bool = False

class SteerInbox:
    def put(self, text: str, source: str) -> SteerItem | None   # None when closed
    def take(self) -> list[SteerItem]         # graph thread; marks in_flight
    def settle(self, delivered_ids: set[int]) -> list[SteerItem]  # returns the undelivered
    def close(self) -> list[SteerItem]        # no more puts; returns what was waiting
```

`put` after `close` returns `None`. That one rule is what makes requirement 3
race-free: a steer is either accepted before the child ended or refused.

F58's `SessionQueue` keeps its own steer items; it does not have to use this
class. What F58 must keep is the contract in section 7.

### 4.2 Wiring a child

- `start_background_subagent` creates a `SteerInbox`, stores it on the
  `BackgroundSubagent` (`bg.steers`), and passes it to `run_subagent`.
- `run_subagent` puts `take_steers: inbox.take` into each attempt's
  `child_config`. A compiled child gets none, and `bg.steers` is `None`.
- **After each attempt** `run_subagent` reads the child thread's messages and
  calls `inbox.settle(ids found)`.
  - Undelivered and in-flight steers stay for the next step or attempt.
  - **Model failover:** the next attempt starts on a fresh thread, so steers
    delivered to the failed attempt are gone with it. `run_subagent` puts
    every steer delivered so far back at the front of the inbox before the
    next attempt starts.
- **At the child's final answer**, before the result is built: if the inbox has
  waiting steers, the child is continued once on its own thread, with the
  steers as the message, using the same `graph.ainvoke` call
  `_stop_continuations` uses. At most `MAX_STEER_CONTINUATIONS = 2` rounds;
  after that the remaining steers are reported as not delivered.
- When the run ends for any reason (`BackgroundSubagent._finish`, `cancel`),
  `inbox.close()`. Steers still waiting are returned to the sender's side: the
  completion notice the parent already receives gains a line
  "not delivered: <text>".

### 4.3 What the child sees

The same persisted, tagged human message as F58, with a note that names the
sender. Fixed text, not in the system prompt:

- from the user: "[The user sent this while you were working. Take it into
  account and continue the current task. Do not start over.]"
- from the parent: "[The agent that started you sent this while you were
  working. Take it into account and continue the current task. Do not start
  over.]"

The input guard runs on the text in both cases, as in F58. A blocked steer is
dropped and reported to the sender.

A steer changes nothing else about the run: not the rights ceiling, the
permission policy, the child's timeout (`subagents.timeout_s`), nor its
tool-round budget. It is skipped by turn-boundary scans, as in F58.

### 4.4 Senders

- **Core function** `steer_subagent(thread_id, handle, text, source) ->
  SteerOutcome` in `orchestrator.py`, next to `kill_background_subagent`.
  Outcomes, each with a one-line message: `accepted`, `no_such_handle`,
  `finished` (with the status), `not_steerable` (compiled child), `blocked`
  (guard).
  A `queued` child (waiting on the `max_parallel` semaphore) accepts: the steer
  is delivered at its first step.
- **Tool** `steer_subagent(handle, message)` in `tool.py`, registered with the
  other subagent tools and under the same permission namespace. It returns the
  outcome text and never waits for delivery.
- **User** `/steer @<handle> <text>`: F58's command parses the handle and calls
  the core function with the root thread id. The transcript shows
  `steer -> sub_2: <text>`, and the child's event channel shows it on the
  child's row. `/tasks` already lists the handles.
- **Completion** for `/steer @`: handles of running children.
- **SDK** `Agent.steer(text, *, handle=None)`: with a handle it steers that
  child and returns the same bool rule as F58.

### 4.5 Awaited children

A child the parent's turn is waiting on is steerable by the user (the parent
model is blocked in the tool call and cannot steer it). No extra code: awaited
children are in `_SUB_BG` too. If the user steers the **parent** while it waits
on a child, F58 already delivers that at the parent's next safe point, which
is after the child returns.

## 5. Tests and build order

Build order, each step green:

1. `SteerInbox` with unit tests (accept, close then refuse, settle, thread
   safety).
2. Wire the inbox into `start_background_subagent`, `run_subagent` and the
   child config; settle per attempt; re-deliver on failover.
3. The final-answer continuation and `close` on finish and cancel.
4. `steer_subagent` core function and tool.
5. `/steer @handle`, completion, transcript and event-channel lines,
   `Agent.steer(handle=...)`.
6. Docs: `docs/subagents.md`, AGENTS.md map entry, the `/steer` help text.

Tests (fake models throughout):

- a steer sent during a child's tool round is in the child's next request;
- a steer sent to a completed, failed, cancelled or unknown handle is refused
  with the right outcome and queues nothing;
- a steer accepted just before the final answer causes exactly one
  continuation, and the returned result reflects it;
- after two continuations the leftover steer is reported, not looped on;
- failover: a steer delivered to attempt 1 is delivered again to attempt 2;
- a steer sent while the child waits on an approval is delivered after the
  answer;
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

- A `ChildRun` protocol (`status`, `result`, `steer`, `cancel`, `wait`) that
  `BackgroundSubagent` already satisfies after stage 1. `_SUB_BG` holds
  `ChildRun`s; the tools and `/tasks` do not care which kind.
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
- Overlap with F56 (external harnesses as children). Both add a non-ziro child
  kind behind the same seam. Decide whether they are one adapter interface with
  two implementations before building either.
- Whether a remote child's approvals can reach the user through F45's queue, or
  remote children must run without `ask` rules.
- Streaming a remote child's progress into the event channel.

## 7. What F58 must keep for this to ship cleanly

These are small, and the F58 spec states them:

1. `agent_node` reads steers only through `cfg.get("take_steers")`. It knows
   nothing about the session queue, the TUI or who the sender is.
2. An item returned by `take_steers` has `id`, `text` and an optional `source`
   (default `user`); the note is chosen from `source`.
3. The steer tag, the guard step and the turn-boundary rule live in core and
   apply to any thread, not only the root.
4. `/steer` parses a leading `@<handle>` as an address, so `/steer @x ...` is
   never sent to the parent as text.
5. Reading "which steer ids are in this thread's messages" is one core helper,
   used by the host at turn end (F58) and by `run_subagent` per attempt (F47).

## 8. Risks

- **The continuation makes a child run longer than its window.** It runs inside
  the same timeout, so a late steer near the deadline may time the child out.
  Accepted; the outcome says so in the completion notice.
- **A parent that steers in a loop.** `steer_subagent` counts as a tool round
  for the parent, so the tool-round budget and the repeat guard bound it.
- **Prompt injection through a parent steer.** The same exposure as the spawn
  task text; the child's rights ceiling is unchanged, and the guard runs.
- **Failover re-delivery repeats a steer the first attempt already acted on.**
  Accepted: the first attempt's work is discarded with its thread.

## 9. Left to the builder

- Where the per-attempt settle sits relative to `_stop_continuations`.
- The exact wording of each outcome message.
- How the event channel renders a steer on a child's row.

## 10. Calls I made (not decided by the user)

- The user can steer only the root's children; nested children are steered by
  their own parent.
- A steer accepted before the child's final answer triggers up to two
  continuations in place of being reported as late.
- A `queued` child accepts steers.
- The inbox is in memory; an undelivered steer does not survive a crash.
- Stage 2 uses spawn records, not a new `async_tasks` state channel.
- `source: peer` is reserved so F59's teammate messages can use the same inbox.

Not verified: this document was not put through an independent review, and
its claims about `run_subagent` internals come from reading
`orchestrator.py` around the spawn, failover and stop-continuation code only.

## Revisions after the F58 plan review (2026-11-16)

F58's seam changed (F58 spec section 11); this design follows it:

- The child config carries `steer_source`, not `take_steers`, and its value is
  a per-attempt handle from `SteerInbox.begin_attempt()`. The handle
  implements `take() -> list[Steer]` and `drop(id)`; the inbox closes it
  before that attempt's steers are settled.
- Delivery is confirmed from the child's `steers_delivered` state channel
  (tokens), not by scanning its messages for ids. `settle(handle,
  delivered_tokens: set[str])` replaces `settle(delivered_ids: set[int])`, and re-delivery on
  failover uses the same tokens.
- `Steer.source` already includes `parent` and `peer`; F47 adds the `parent`
  note text to `STEER_NOTES`.
