# Child approvals, durable mailbox and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
mailbox, restart rules); pending written-spec review.
Issue: [#193](https://github.com/hRupanjan/ziro/issues/193) (F45, wave 14).
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194) (steering uses
the mailbox), F58 [#197](https://github.com/hRupanjan/ziro/issues/197) (the
session queue is the root's inbox), F55 [#198](https://github.com/hRupanjan/ziro/issues/198)
(a wakeup is a dated message), F57 [#196](https://github.com/hRupanjan/ziro/issues/196)
(row signing key), agent teams (next feature, section 10).

## 1. Goal and reframe

The issue asked for three things: a per-child `interrupt_on`, per-child
`middleware`, and a `CompiledSubAgent`. Research against Claude Code's
subagent, permission-mode, hooks, Agent SDK and agent-teams docs, plus probes
on ziro's real graph, changed the shape:

- **A child's approval request is lost today.** A child that hits an `ask` gate
  returns `__interrupt__` from its own `ainvoke` instead of raising.
  `run_subagent` catches only a raised `GraphBubbleUp`
  (`subagents/orchestrator.py:812`), so it treats the paused child as finished,
  folds its partial text back as the result, and deletes its thread. Nobody is
  asked.
- **Claude Code's model fits ziro**: the parent's rules are the ceiling, a
  child's prompts surface in the main session labelled with the child, an Esc
  denies one call without stopping the child, and no agent message counts as a
  human approval. So `interrupt_on` becomes Claude Code's `permissionMode`, and
  `middleware` becomes Claude Code's `hooks:` frontmatter on ziro's existing
  hook system.
- **Requests travel through a durable mailbox**, one per root session, so a
  paused or crashed child survives a restart, and the same table carries the
  agent-team messages that come next.

### Requirements

1. A child's approval request (permission, question, handoff) reaches a human
   through the root's front-end, labelled with the child, and its answer goes
   back to that child only. A paused child stalls only itself.
2. Only a human answers a permission or question request; no agent, child or
   teammate can answer one, its own included.
3. A paused child survives a process restart and resumes after the answer.
4. A child that crashes mid-turn continues from its last step, without
   re-running a mutating tool call whose outcome is unknown.
5. The parent spawning children that report back (today's route) keeps its
   contract: `spawn_subagent` returns one `ToolMessage`.
6. A child file may set `permissionMode` and `hooks:` with Claude Code's rules.
7. An SDK host can register a prebuilt LangGraph graph as a child under the
   same caps.
8. No request means exactly today's behaviour; existing tests pass unmodified
   except those that assert the lost-request bug.

### Non-goals

- Agent teams themselves (peer messages, shared task list, shutdown, idle
  notices): a separate spec; this one only keeps the table ready (section 10).
- Per-child `mcpServers` and `isolation: worktree`.
- Bringing background children back after a restart while they hold no open
  request and are not mid-step-saved (they are re-runnable; #237 tracks the
  shell equivalent).
- Auto mode as Claude Code's classifier (F51).

## 2. Findings that shaped the design

All probes live in the session scratchpad (`probe/`); the real-graph ones use
`build_graph`, `dynamic_tool_node` and `RetainingSqliteSaver` with a scripted
model.

| # | Finding | Evidence |
|---|---|---|
| F1 | A child paused under `durability="exit"` resumes from a NEW process with the same interrupt id. | `p1.py loop/send` |
| F2 | A resume re-runs every earlier tool call of the same round: `dynamic_tool_node` runs a round's calls in one graph step. True for the root today (an allowed `run_shell` before an ask-gated call runs twice). | `p1.py loop`: `shell:A ran` twice |
| F3 | Under the default `async` durability a crash mid-turn loses the whole turn, the user's message included. | `p4.py`, `p5.py`, `real.py` |
| F4 | Under `sync` a crashed child continues from the step it died in; only that step re-runs. On the real graph: round 2's two calls re-ran, round 1 did not. | `real.py`: `2a, 2b` ran twice; `1a, 1b` once |
| F5 | `sync` costs the same as `async` within noise; both write every step. `exit` writes once. | table below |
| F6 | After a crash during the spawn tool, the next turn does not re-run it; the orphan repair (`graph/nodes.py:395`) closes the call. | `p4.py sync` |
| F7 | Three cleanups would delete a paused child: `_drop_child_thread`, `adelete_thread(parent)` (every `::sub::` id), the one-time launch sweep. | `memory/checkpointer.py:96,135` |
| F8 | Foreground spawns already run as `BackgroundSubagent` tasks awaited with `policy.timeout_s` (`subagents/tool.py:306`), so one child path serves both. | code |
| F9 | The TUI renderer `_approve` is a standalone coroutine, but it holds one `_approval_modal` slot and `/stop` or a turn end auto-denies it (`_close_approval_modal`). | `tui/app.py:3589,3617` |
| F10 | The lost request, reproduced through the real `run_subagent` + `get_child_graph`: a child whose own policy asks before `ops:deploy` returns `status="completed"`, the parent receives `"I will deploy now."`, the tool never ran, nobody was asked, and the child's checkpoints are deleted. Same with `checkpointer=None`. | `a_spawn.py`, `a_nocp.py` |
| F11 | A node pauses at its FIRST `interrupt()`: two asks in one node come out one per pause, and the node re-runs from the top on each resume. | `c_two.py`: gate pass ran 3 times for 2 asks |
| F12 | A Textual modal opens from a message posted by another thread with no turn running, and its answer routes back, when shown from a `@work` worker. `push_screen_wait` outside a worker raises `NoActiveWorker`. | `d_tui.py` |
| F13 | A child's hook runner holds only the native `hooks.yaml` layer; plugin hooks and SDK code hooks are deliberately not inherited (`build_hook_runner(top_level=False)`, `graph/graph.py:402`). Claude Code applies settings, managed and plugin hooks inside subagents. | code |

Real graph, scripted model, two calls per round, ms per graph step (two runs each):

| Rounds, payload | `exit` | `async` | `sync` | rows (`async`/`sync`) | checkpoint bytes |
|---|---|---|---|---|---|
| 20, 2 KB | 13-15 | 15-16 | 16-18 | 49 | 3.3 MB |
| 60, 2 KB | 17-18 | 22-23 | 23 | 129 | 26 MB |
| 60, 8 KB | 19-23 | 27-32 | 30-32 | 129 | 94 MB |

`sync` adds at most about 3 ms per step over `async`, against model calls that
take seconds. The disk cost is from per-step checkpoints, which `async` already
pays for the root; children pay it only while running (their thread is deleted
when they finish).

## 3. Delivery

One spec, five phases, one PR each, in order. Each phase ships alone.

| Phase | Delivers | Main files |
|---|---|---|
| 1 | Durability groundwork: gate pass before run pass, `sync` for root and children, tool-call journal | `graph/nodes.py`, `runtime/runner.py`, `queue/worker.py`, `subagents/orchestrator.py`, `memory/checkpointer.py` |
| 2 | Mailbox + child approvals + spawn records + launch recovery | new `ziro/mailbox/`, `subagents/orchestrator.py`, `subagents/tool.py`, `memory/checkpointer.py` |
| 3 | Front-ends: TUI request queue, REPL, headless, SDK | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/repl*`, `agent.py` |
| 4 | `permissionMode` and `hooks:` in child files; mode inheritance | `core/agent_profiles.py`, `skills/frontmatter.py`, `permissions/mode.py`, `subagents/ceiling.py`, `hooks/` |
| 5 | Compiled children (SDK only) | `spec.py`, `sources/subagents.py`, `subagents/orchestrator.py` |

Phase 1 fixes bugs that exist today and is worth shipping even if the rest
waits.

## 4. Phase 1: durability groundwork

### 4.1 Gate pass, then run pass (F2)

`dynamic_tool_node` today evaluates the F06 gate, the git overlay and the
`pre_tool` hooks per call, right before running that call. Split the loop in
two:

1. **Gate pass** over every unanswered call of the round: resolve the qualified
   name, F06 + mode + git overlay, `permission_request` and `pre_tool` hooks.
   Every `ask` raises its interrupt here, before any call runs. LangGraph pauses
   a node at its first interrupt (F11), so a round with two asks prompts twice,
   one after the other; on each resume the gate pass re-runs, earlier answers
   are replayed by LangGraph, and the next ask pauses. No call runs until every
   ask of the round is answered.
2. **Run pass**: execute the allowed calls in order, `post_tool` hooks, results.

A resume re-runs only the gate pass, which has no side effects (hooks are
re-run today too; the existing note that a resume replays
`permission_request`/`pre_tool` hooks stays true). In-tool interrupts (a tool
that calls `ask_user_question` or `request_handoff` mid-run, a plugin hook
answering `ask` from inside a tool) still re-run their round; the journal in
4.3 replays the calls that already finished instead of running them again.

### 4.2 `sync` durability (F3, F4, F5)

- Root turns (`TurnRunner._invoke`), queue jobs (`queue/worker.py`) and
  children (`run_subagent`, today `"exit"`) all pass `durability="sync"`.
- Children keep being deleted when they finish (#241); the per-turn prune in
  `RetainingSqliteSaver.aput` is unchanged and already trims a thread on each
  new input, which is what a long-lived teammate's messages will be.
- A one-line `AGENTS.md` note replaces "Subagent children run
  `durability="exit"`".

### 4.3 Tool-call journal (requirement 4)

A table in the checkpoint database:

```
tool_journal(thread_id TEXT, call_id TEXT, qname TEXT, mutating INTEGER,
             state TEXT CHECK(state IN ('started','finished')),
             result TEXT, started_at REAL, PRIMARY KEY(thread_id, call_id))
```

- Before a call runs: insert `started` (committed). After it returns: set
  `finished` and store its final `ToolMessage` (serialized, already capped by
  `max_tool_message_tokens`). Deleted with the thread (same delete paths as
  checkpoints).
- On a run pass, a call already `finished` is not run again: its stored
  `ToolMessage` is replayed. This also covers the in-tool interrupts 4.1 leaves
  open, since a round that re-runs after a resume replays its finished calls.
- A call found `started` but not `finished` (the process died during it):
  - **mutating** (matches `mutating_globs` or `dangerous_default_deny`, the
    same test the spawn ceiling uses, `subagents/ceiling.py:103`): not re-run.
    Its result is `ToolMessage("This call was cut off by a crash; whether it
    took effect is unknown. Check before retrying.", status="error")`.
  - **non-mutating**: re-run.
- Cost: two small writes per mutating call; non-mutating calls are journaled
  too (needed to tell "never started" from "started").

### 4.4 Tests

- A round of `shell:run_shell` + an ask-gated call: approve; the shell tool ran
  once (fails today).
- Two ask-gated calls and one allowed mutating call in one round: two prompts
  in turn; the allowed call runs once, only after both are answered.
- Crash during a mutating call under `sync` (subprocess + `os._exit`, as in
  `real.py`): new process continues; the call is not re-run; the model sees the
  crash notice; a non-mutating call in the same round is re-run.
- Root crash mid-turn: the user's message is in the thread on relaunch.

## 5. Phase 2: mailbox and child approvals

### 5.1 Storage

Two tables in the checkpoint database, on the saver's connection and lock
(SQLite) or the same Postgres database in production mode. One database means a
thread delete removes its rows in the same transaction.

```
mailbox(id TEXT PRIMARY KEY, root_thread TEXT, sender TEXT, recipient TEXT,
        kind TEXT, payload TEXT, status TEXT, answer TEXT, answered_by TEXT,
        child_thread TEXT, interrupt_id TEXT, created_at REAL, expires_at REAL,
        applied INTEGER DEFAULT 0)
spawn_record(run_id TEXT PRIMARY KEY, root_thread TEXT, parent_thread TEXT,
             agent_id TEXT, task TEXT, depth INTEGER, attempt INTEGER,
             model TEXT, provider TEXT, route TEXT, effort TEXT,
             response_format TEXT, rights TEXT, steps_used INTEGER,
             background INTEGER, status TEXT, created_at REAL)
```

- `sender`/`recipient` are agent addresses: `root`, or a child `run_id`.
- `kind`: `permission`, `question`, `handoff` in this spec; `plan_approval`,
  `message`, `shutdown`, `idle` reserved for teams (section 10).
- `status`: `pending`, `answered`, `expired`, `cancelled`.
- Writes are committed before anything waits on them (Claude Code's rule: a
  send counts only once written).
- Claims use `UPDATE ... WHERE status='pending'` and check the row count, so
  two readers of one workspace (the TUI and a `ziro -p` run) never both answer.

### 5.2 Who may answer

One table of rules, enforced in `ziro/mailbox/rules.py`, never by the caller:

| Kind | Answered by |
|---|---|
| `permission`, `question`, `handoff` | a human, through the root front-end (`answered_by="human"`), or the headless default (`"auto_deny"`), or expiry (`"timeout"`) |
| `plan_approval` (teams) | the lead agent or a human |
| `shutdown` (teams) | the addressed teammate |
| `message` (teams) | not answerable; never counts as approval |

Children get a handle with `send()` only. The answer API lives on the root's
`MailboxConsumer`, which only `TurnRunner` and the SDK hold.

### 5.3 A child asks

1. The child's graph raises its interrupt as today (a real LangGraph pause; its
   thread is checkpointed under `sync`).
2. `run_subagent` reads `__interrupt__` from the child's result (today it is
   ignored). For each interrupt it writes a `mailbox` row with the child's
   thread id and interrupt id, and sets the spawn record `status='paused'`.
3. It fires the `notification` hook from the root's runner (the child's
   context-var runner may not exist after a restart).
4. It waits on the rows: an `asyncio.Event` per row, set by the consumer in the
   same process; after a restart, launch recovery (5.6) resumes instead.
5. On the answers it resumes the child: `ainvoke(Command(resume={id:
   answer}), child_config, durability="sync")` on the same attempt thread
   (`::m{i}`) and model. Marks the rows `applied`.
6. The run continues to its normal finish (5.4).

The parent's turn is never interrupted by a child request. A foreground parent
sits in `bg.wait()` as today.

### 5.4 Split `run_subagent`

`run_subagent` becomes `start_child` (gates, rights, ceiling, route, candidates,
`SubagentStart` hook, spawn record) and `drive_child` (invoke, handle pauses,
failover, `SubagentStop` continuations, structured result, transcript, delete
thread, result). `drive_child` takes a spawn record, so recovery runs the same
finish as a live spawn.

- A pause is not a model failure: no failover, no `_drop_child_thread`.
- The step budget carries across restarts: `recursion_limit =
  child_recursion_count_default - steps_used`, `steps_used` updated on each
  pause and recovery.
- `policy.timeout_s` stops counting while a child waits on a request
  (`bg.wait()` is re-armed when the request is answered). A request has its
  own expiry (5.5).

### 5.5 Expiry

- `expires_at = created_at + request_timeout_s` (new `subagent_policy.yaml`
  key, default 1800 s; untrusted projects may only lower it).
- An in-session timer and launch recovery both expire due rows: the answer is
  the request's `default_action` (deny for permissions), `answered_by="timeout"`,
  and the child resumes with it.
- Headless (`plugins_headless` / `chat_once`): rows are answered at once with
  the default, as `render_non_interactive` does today.

### 5.6 Launch recovery

At engine start, after the checkpointer opens, for this workspace's root
threads:

1. Expire due rows.
2. For each spawn record with `status` in `paused`/`running` whose root thread
   still exists:
   - answered, not applied: resume the child with the answer;
   - pending: keep waiting (the front-end shows it, phase 3);
   - `running` (crashed mid-step): `ainvoke(None, child_config)` continues it
     (F4); the journal (4.3) guards its last round.
3. A recovered child's result goes to the parent's inbox as a notice, the same
   path `on_subagent_done` uses for background children today (F6: the parent's
   original spawn call was closed by the orphan repair, so the result cannot
   return as that `ToolMessage`).

Children are rebuilt from the spawn record, never from a saved config: the live
objects (`lsp_manager`, `skill_library`, `event_channel`) are recreated, the
ceiling and rights are re-evaluated and may only narrow, and an untrusted
project re-applies its trust rules.

### 5.7 Cleanup (F7)

`_drop_child_thread`, `adelete_thread(parent)` and the launch sweep skip a
child whose spawn record is `paused`, or cancel its rows first when the parent
thread itself is being deleted (a deleted thread takes its children, its rows
and its journal with it). `kill_subagent` cancels the child's pending rows.

### 5.8 Grants

A "for this session" answer to a child's permission request goes to the root
thread's `tool_permissions`, and an "always" answer goes to the root agent's
durable grants (user id + root agent id), as Claude Code applies a child's
grant to the whole session. A grant only lifts an `ask`; a `deny` in the
child's own policy still wins, and the spawn ceiling still withholds what the
parent would have asked about at spawn time (re-evaluated at each spawn, so a
new grant widens only later spawns).

### 5.9 Forks and side questions

A fork (`state/fork.py`) copies neither rows nor spawn records; `/side` never
reads the mailbox.

### 5.10 Tests

- The lost-request bug: a child hits an `ask`; the request reaches the consumer
  and the parent's result is the child's post-approval answer (fails today).
- Deny one call: the child gets the deny `ToolMessage` and keeps running.
- Two parallel children ask at once: both rows pending, each answer reaches
  only its child.
- Restart while paused: kill the process, relaunch, answer, child finishes,
  parent gets the notice.
- Restart while running mid-step: child continues; a mutating call is not
  re-run.
- Expiry resolves to deny; headless answers at once.
- A child cannot call the answer API (no handle); a forged `answered_by` row
  from a child's shell is a known limit (section 9).
- `kill_subagent` cancels pending rows; parent thread delete removes rows,
  records and journal.

## 6. Phase 3: front-ends

### 6.1 TUI

- A `MailboxRequest` Textual message, posted from any thread like
  `SubagentDone`.
- A request queue in the app: one modal at a time, the rest wait in order. The
  modal title names the asking child (`agent_id`, depth) as Claude Code does.
- The modal runs in a worker (`push_screen_wait` must not run outside one) and
  does not take focus while the user is typing: a footer badge (`1 approval
  waiting`) plus a key opens it.
- `_close_approval_modal` (turn end, `/stop`) closes only root requests; a
  child's request stays open across turns.
- Root interrupts keep today's path (`_approve`) but go through the same queue,
  so all approvals appear in one place.

### 6.2 REPL

Pending child requests are shown at the prompt before input is read, like
`SubagentDone` today; answered inline with `render_interactive`.

### 6.3 Headless and SDK

- Headless: auto-deny at once (5.5).
- SDK: `Agent.requests()` lists pending rows; `Agent.answer(id, response)`
  answers one; `Agent.on_request(fn)` registers a callback. The existing
  `EventChannel` deciders stay code-only hook deciders and are not reused for
  human answers.

### 6.4 Bound

Child requests never count toward `MAX_INTERRUPT_ROUNDS`, which stays the
root loop's bound.

### 6.5 Tests

TUI pilot tests: a child request between turns opens the badge and modal; two
requests queue; `/stop` leaves a child request open; denying one keeps the
child running. Snapshots regenerated on Linux.

## 7. Phase 4: `permissionMode` and `hooks:` in child files

### 7.1 Mode inheritance

Today every child runs with no mode (`permissions/mode.py:94`,
`"scoped_skills"` short-circuit). Change: a child inherits the parent's
resolved mode unless its file sets `permissionMode`, with Claude Code's rules
mapped onto ziro's presets:

| Claude Code value | Ziro preset |
|---|---|
| `default`, `manual` | `passthrough` |
| `plan` | `readonly` |
| `dontAsk` | `ask` resolves to deny (the headless rule) |
| `acceptEdits` | new preset `accept_edits`: `fs_write:*` allowed inside the workspace, shell still gated |
| `auto` | `auto` (ziro's preset; Claude Code's classifier is F51) |
| `bypassPermissions` | ignored (never applied, as Claude Code since v2.1.267) |

- Parent in `readonly`/plan: the child stays `readonly` whatever it sets.
- Parent in `auto`: the child runs `auto` and its own value is ignored.
- Otherwise the child's value applies. The spawn ceiling stays the hard limit.
- Plugin children ignore `permissionMode` (Claude Code's rule; ziro's plugin
  import already drops it).

### 7.2 `hooks:` frontmatter

- Parsed with the existing `skills/frontmatter.py::_hooks`, converted by
  `hooks/cc.py` as skill hooks are.
- Registered on the child's runner when it starts and removed when it ends;
  `Stop` becomes `SubagentStop`.
- Session hooks inside children (F13): keep ziro's rule. A child gets the native
  `hooks.yaml` layer plus its own `hooks:` block; plugin and SDK code hooks stay
  top-level only. This is stricter than Claude Code (which runs plugin hooks in
  subagents) and is listed as an owner decision; switching later only means
  passing the session runner's plugin and code hooks to the child build.
- Trust: a project child's hooks run only when the project is trusted; an
  untrusted project's child still runs, without them, with a log line. User
  and bundled children need no trust. Plugin children ignore the field.

### 7.3 Tests

Mode table cases; parent-plan pins child; `bypassPermissions` ignored; hooks
fire only during the child; untrusted project skips hooks; a native
`hooks.yaml` `pre_tool` hook sees a child's call and an SDK code hook does not.

## 8. Phase 5: compiled children (SDK only)

- `AgentSpec.compiled: CompiledStateGraph | None`; a spec with it registers a
  child whose graph is supplied instead of built.
- `start_child` still applies depth, spawn cap, allowlist, parallel and
  background caps, and the ceiling; the supplied graph receives the
  ceiling-filtered registry view through `configurable["registry"]` and must
  use it (documented; ziro cannot inspect a foreign graph's tools).
- A HITL-gated parent cannot spawn a compiled child that declares
  (`AgentSpec.tools`) a shell or write tool the ceiling would withhold:
  refused at spawn.
- Its final message folds back as the usual `ToolMessage`; its interrupts go
  through the mailbox like any child.
- Not offered through files. Can be dropped from the release without touching
  phases 1-4.

## 9. Security and error handling

| Case | Behaviour |
|---|---|
| Child tries to answer a request | No API for it; rules table rejects any non-human answer for human kinds |
| Child with shell writes a forged answer row | Known limit, same as the durable grants store today; closed later by signing rows with a key in the F57 store, or by the F53 sandbox |
| Agent message claims approval | `message` kind is never an answer (teams) |
| Request never answered | Expires to `default_action` |
| Mailbox write fails | The child's request resolves to deny with a notice; never a hang |
| Recovery finds a record whose profile is gone | Record `status='error'`, rows cancelled, parent gets an error notice |
| Untrusted project | `request_timeout_s` may only lower; child `hooks:` skipped; `permissionMode` honoured only toward stricter |
| Crash during a mutating call | Not re-run; model told the outcome is unknown |

## 10. Forward compatibility with agent teams

The next feature (Claude Code agent teams) uses the same pieces:

| Team need | Where it lands |
|---|---|
| Teammate permission prompts in the lead session | `permission` rows, phase 3 queue |
| Plan approval to the lead | `plan_approval` kind, answered by the lead |
| Teammates messaging each other by name | `message` rows addressed to a teammate's inbox, delivered at a safe point (F58's steer path) |
| Shutdown request and reply | `shutdown` kind, answered by the teammate |
| Idle notice with the final answer | `idle` row to the lead |
| Survives restart | spawn records + `sync` + journal (phases 1-2) |
| No nested teams | teammates get no team tools |

Two things the team spec still owns: a shared task list with an atomic claim
(same database, `UPDATE ... WHERE status`), and the `TeammateIdle`,
`TaskCreated`, `TaskCompleted` hook events.

## 11. Verification

Each phase: `uv run pytest` and `uv run mypy .` clean; phase 3 adds TUI pilot
tests and Linux snapshots; phase 2 adds the subprocess crash tests; a live
check on one provider (child asks, approve in the TUI, restart while paused,
answer after relaunch).
