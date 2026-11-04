# Child approvals, durable mailbox and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
mailbox, restart rules); revised after an independent review on 2026-11-04;
owner decisions settled 2026-11-04 (section 11); revised again after a
second independent review on 2026-11-04 (approval node, direct waiting for
child requests, session grant order, request ids, fenced leases). The F14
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
| 0 | Rest of the security fix (#258 shipped the first part): approval node and run node, one batched ask per round, pausing tools first in their pass; `sync` durability | `graph/nodes.py`, `graph/interrupts.py`, `runtime/runner.py`, `queue/worker.py`, front-end renderers |
| 1 | A foreground child's requests are asked directly by the waiting spawn tool; session grants shared by every agent | `subagents/orchestrator.py`, `subagents/tool.py`, `permissions/store.py` |
| 2 | Durable mailbox, spawn records, leases, journal, recovery | new `ziro/mailbox/`, `subagents/orchestrator.py`, `memory/checkpointer.py`, `graph/nodes.py` |
| 3 | Between-turn and background requests in the TUI, REPL, SDK | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/repl*`, `agent.py` |
| 4 | `permissionMode` and `hooks:` in child files; mode inheritance | `core/agent_profiles.py`, `skills/frontmatter.py`, `permissions/mode.py`, `subagents/orchestrator.py`, `hooks/` |
| 5 | Compiled children (SDK only) | `spec.py`, `sources/subagents.py`, `subagents/orchestrator.py` |

Phase 0 is urgent and independent of F45.

## 4. Phase 0: an approval node, one batched ask per round, `sync`

**Shipped in #258:** a gate pass and a run pass inside the tool node, grants
saved after the round has run, the call id on each prompt echoed back by
every driver (`resume_value`; an answer for another call refuses the call),
and the git summary check (a changed tree refuses the commit with "call it
again"). Prompts are still one per call. #258 leaves two gaps the review
found (C1): an in-tool interrupt after an approval still re-runs the gate on
resume, so a grant written meanwhile by another agent shifts its answer; and
a pausing tool re-runs earlier calls of its round (F2).

### 4.1 Approval node and run node

The tool step becomes two graph nodes:

1. **`tool_gate`** judges every unanswered call of the latest AIMessage: name
   checks, F06 + mode + git overlay, `permission_request` hook, `pre_tool`
   hook (args may change; recheck as today). Every call whose verdict is
   `ask` goes into **one** interrupt (4.2); a plugin hook's `hitl` ask from
   `pre_tool` goes into a second batch after it. It applies the answers by
   call id, saves grants once at its end, and writes one decision per call
   to state:

   ```
   round_decisions: {"ai_message_id": str,
                     "calls": {call_id: {"run": bool, "args": dict,
                                         "message": str | None,
                                         "pre_context": str | None,
                                         "git_check": [path, summary] | None}}}
   ```

   Denied and refused calls get their error `ToolMessage` here.
2. **`tools`** runs only calls whose decision says `run`, in call order, with
   the stored args. It never re-checks permissions, so nothing written by
   another agent while the turn is paused can change what it runs.

Because the gate's decisions are checkpointed when `tool_gate` finishes, a
resume of an in-tool interrupt re-runs only `tools`, never the gate (fixes
C1). The git recheck (#258) moves to `tools`.

**Pausing tools.** A tool is tagged interrupting at registration
(`ask_user_question`, `request_handoff`, `exit_plan_mode`). A `tools` pass
handles calls up to, not including, the first interrupting call after
position 0, then routes back to `tools` for the rest. An interrupting call is
therefore always first in its pass and no earlier call re-runs when it
resumes (fixes F2). The media follow-up message and `PostToolBatch` run only
on the pass that answers the round's last call. "Unanswered" means no
`ToolMessage` after the latest AIMessage, keyed by `ai_message_id` and
position, since providers repeat call ids.

### 4.2 One batched interrupt, answered by call id

- One interrupt per batch, `kind=TOOL_PERMISSION`,
  `payload={"calls": [{call_id, tool, args (redacted), reason, options,
  git?}...]}`. A batch of one also keeps today's top-level `tool`, `args`,
  `call_id`, `reason`, `options`.
- Drivers (`TurnRunner.run_turn`, the queue worker, the REPL loop) split a
  batch into single-call requests, ask each through their renderer, and
  resume with `{"answers": {call_id: InterruptResponse}}`. Front-ends (TUI
  `_approve`, `render_interactive`, SDK `on_interrupt`) keep seeing one call
  at a time. Headless applies its default per call.
- The node maps answers by call id; a call with no answer is denied. An
  answer set that names calls the batch did not ask is ignored.
- Every interrupt payload carries `call_ids` (the batch's calls, or the
  running call for an in-tool interrupt, from a context variable the tool
  node sets around each invoke). Phase 2 uses it to check a stored answer
  still matches the child's pending interrupt.

`MAX_INTERRUPT_ROUNDS` counts one per batch.

### 4.3 `sync` durability

Root turns (`TurnRunner._invoke`), queue jobs, the REPL and children pass
`durability="sync"` (F3-F5). Children are still deleted when they finish
(#241); the per-turn prune is unchanged. `AGENTS.md`'s line about children
running `durability="exit"` is updated.

### 4.4 Tests

- #258's tests stay green; `test_grant_does_not_shift_an_answer_given_inside_a_tool`
  also asserts `deploy` ran once.
- Two asks in one round raise one interrupt; answers apply by call id.
- A session grant written while the root is paused on an in-tool interrupt
  does not change what runs on resume.
- A call before an interrupting tool runs once; media and `PostToolBatch`
  fire once per round.
- Git commit after a write in the same round: refused with "call it again"
  when the summary changed.
- Headless default applies per call; an SDK handler sees one call at a time.
- Root crash mid-turn (subprocess + `os._exit`): the user's message is in the
  thread on relaunch.

## 5. Phase 1: a child's request is asked directly, session grants

### 5.1 The spawn tool waits for the answer

No interrupt crosses the parent's graph. A child's request is a function
call the waiting parent makes:

- `TurnRunner.run_turn` (and the queue worker, the REPL, the SDK) puts an
  `ask_human` callable in the turn's config: `async (InterruptRequest) ->
  InterruptResponse`, wrapping the same renderer the turn uses (TUI
  `_approve_cross`, `render_interactive` off the loop, SDK `on_interrupt`,
  or `render_non_interactive`). It holds one lock per root session, so
  concurrent children ask one at a time. Cancelling the call closes the
  prompt it opened.
- `run_subagent` loops while its child returns `__interrupt__`: it splits
  each request (4.2), labels it (`[agent_id, depth N] reason`, plus a
  `child` field with agent id, run id, depth; a grandchild's label is kept),
  awaits `ask_human` for each, and resumes the child with
  `Command(resume={interrupt id: answer})`. The child's own graph replays
  its own interrupts by id, as at the root.
- Children pass `ask_human` to their children, so a grandchild's request
  reaches the same human.
- With no `ask_human` (background children until phase 3, skill forks,
  headless), each request gets the headless default, and the result says so:
  "An approval request from this subagent was answered automatically with
  '<action>'; no one was asked."
- A pause is not a model failure: no failover, no `_drop_child_thread`.
- `policy.timeout_s` counts only time the child is not waiting for an
  answer. A foreground child that times out and moves to the background
  stops using `ask_human` from then on (headless default until phase 3).
- The `SubagentStop` continuation runs through the same loop.
- `/stop` cancels the spawn tool, which cancels the `ask_human` await (its
  prompt closes) and kills the child, as today.
- Child requests never count toward `MAX_INTERRUPT_ROUNDS`; a child that
  asks more than `max_child_requests` times (new `subagent_policy.yaml` key,
  default 50) gets denies from then on.
- A restart in phase 1 loses a running or waiting foreground child, as today
  (F6); phase 2 recovers it.

This is the event queue from section 1 in its first form: children push
requests, the root's consumer answers, and nothing nests in the parent's
graph, which is also how a team lead must work (section 12).

### 5.2 Session grants (requirement 4, F15)

- **Options.** Approval prompts offer `allow` (this call and, per
  `remember_default_scope`, the asking agent's own thread, as today),
  `allow_session` ("Allow for this session, all agents"), `allow_always`
  (the asking agent, durable) and `deny`. Plain `allow` never grants other
  agents.
- **Session grants.** Stored in the permissions store under
  `("session_grants", session_id)`, key `grant_key`, value `{granted_by,
  created_at}`. `session_id` is `configurable["session_id"]`, defaulting to
  the root thread id; children inherit it, and a team (F59) shares one. Only
  an answer with `source == "human"` writes one; the headless default and
  `CHAT_ONCE_INTERRUPT_DEFAULT` never do. Deleted with the root thread.
- **Order.** `check_permission` takes session grants as their own argument
  and checks them after deny rules and the dangerous defaults, before `ask`.
  Durable and thread grants keep today's place (they come from the asking
  agent's own policy).
- **Ceiling.** The spawn ceiling reads session grants as part of its
  `thread_grants` input, so a session grant can let a later child hold a tool
  a HITL-gated parent would otherwise withhold, exactly as if the root had
  granted it. Session grants are never added to `resolve_parent_rights`, so
  they never widen what a child or grandchild may hold beyond its parent.
- **Allow always** stays under the asking agent's own `agent_id`.
- Destructive git approvals are never stored.

### 5.3 Tests

Lost-request regression (F10, fails today); a foreground child's request
reaches the root renderer labelled and its tool runs once after `allow`;
deny keeps the child running; two dispatched children asking at once are
shown one at a time; a grandchild's request keeps its label; `/stop` closes
the prompt and leaves no child thread; a child waiting longer than
`timeout_s` is not timed out; a background child gets the headless default
and its result says so; 51 requests from one child: the 51st is denied;
`allow_session` from a child lifts the root's and a sibling's next ask;
plain `allow` from a child does not; a headless default never writes a
session grant; a deny rule beats a session grant; a session grant never
reaches `resolve_parent_rights`; rows are dropped with the root thread.

## 6. Phase 2: durable mailbox, spawn records, recovery

### 6.1 Storage

New tables beside the checkpoints, through a `MailboxStore` with a SQLite
implementation (own `aiosqlite` connection to `checkpoints.db`, WAL mode,
`busy_timeout`) and a Postgres implementation with a migration. Production
mode also gets a `RetainingPostgresSaver` that deletes `::sub::` threads, as
the SQLite saver does.

```
mailbox(id, data_dir, user_id, session_id, root_thread, sender, recipient,
        kind, payload, call_ids, status, answer, answered_by, surface,
        child_thread, interrupt_id, created_at, expires_at, applied)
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
- `call_ids` (4.2) lets recovery check that a stored answer still matches
  the child's pending interrupt.
- `surface` is `inline` while a waiting spawn tool shows the request through
  `ask_human`, `queue` otherwise; phase 3 lists only `queue` rows, so a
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

Each process has an owner id (host, pid, boot id). It heartbeats
`lease_until = now + 30 s` on the records it drives every 10 s. Another
process may take over a record only with `UPDATE ... WHERE lease_until <
now`, or when the owner is on the same host and boot and its pid is gone, so
a quick restart does not wait out the lease. Every write by the driver is
fenced: `... WHERE run_id=? AND owner=?`; a process that slept past its lease
finds its writes rejected and stops driving. A second TUI or a `ziro -p` run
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
2. `run_subagent` writes one mailbox row per request (child thread,
   interrupt id, `call_ids`), sets the record `paused`, fires `notification`
   from the root's runner.
3. A foreground child's spawn tool shows it through `ask_human` (row
   `surface=inline`) and claims the answer onto the row; a background child
   waits on the row (phase 3 shows it). Whichever answer claims the row first
   wins; the other side reads the row.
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

- answered, not applied: read the child's pending interrupt; if its
  `call_ids` match the row's, resume with the answer; otherwise the child had
  already moved on, so mark the row `applied` and post its new request;
- pending: keep waiting; the front-end shows it;
- `running`: continue with `ainvoke(None, child_config)`; the journal guards
  its last round.

A recovered child's result goes to the parent's inbox as a notice through the
`on_subagent_done` path (F6: the original spawn call was closed). Children are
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
  at MCP ingest; not stored today). Everything else, including `spawn_subagent`
  and memory writes, is treated as mutating.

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

## 7. Phase 3: between-turn and background requests

- TUI: a `MailboxRequest` message posted from any thread; a request queue (one
  modal at a time, title names the child and depth); the modal shown from a
  `@work` worker (F12); a footer badge plus a key, so a request never steals
  focus while typing; `_close_approval_modal` closes only root requests.
- REPL: pending requests shown at the prompt before input is read.
- SDK: `Agent(on_interrupt=...)` also receives child requests, labelled with
  the child; `Agent.requests()` / `Agent.answer(id, resp)` for hosts that poll.
- The pending list holds only `surface=queue` rows (6.1).
- Tests: TUI pilot (request between turns, two queued, `/stop` leaves a
  background child's request open, deny keeps the child running); Linux
  snapshots.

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
| Answer for one call applied to another | Answers keyed by call id; approvals decided in their own node, so a resume never re-gates (phase 0) |
| A grant written while a turn is paused | Cannot change what the paused turn runs (4.1) |
| A grant reaching further than meant | Only an explicit, human `allow_session` writes a session grant; it is checked after deny rules, never widens `resolve_parent_rights`, and "always" grants stay with the asking agent (5.2) |
| A guard hook missing a child's call | Plugin and code hooks run in children (8.2) |
| Child answering a request | No answer API in a child; rules table rejects agents for human kinds |
| Child with shell forging an answer row | Known limit, as for the durable grants store today; closed later by signing rows with an F57-held key or by the F53 sandbox |
| Second process on the same workspace | Leases with fenced writes (6.2) |
| Recovery resuming with a stale answer | `call_ids` checked against the child's pending interrupt (6.6) |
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
| Teammate permission prompts in the lead session | `permission` rows, phase 3 queue | none; the lead keeps working while a teammate waits, because no request nests in the lead's graph (5.1) |
| Grants shared across the team | session grants keyed by `session_id` (5.2) | the team shares one `session_id` |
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
