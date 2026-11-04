# Child approvals, durable mailbox and per-subagent hooks (F45): design

Status: approved in conversation 2026-11-01/04 (framing, Claude Code parity,
mailbox, restart rules); revised after an independent review on 2026-11-04;
owner decisions settled 2026-11-04 (section 11). The F14 misrouting fix
shipped ahead of F45 in [#258](https://github.com/hRupanjan/ziro/pull/258).
Issue: [#193](https://github.com/hRupanjan/ziro/issues/193) (F45, wave 14).
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194) (steering uses
the mailbox), F58 [#197](https://github.com/hRupanjan/ziro/issues/197) (the
session queue is the root's inbox), F55 [#198](https://github.com/hRupanjan/ziro/issues/198)
(a wakeup is a dated message), F57 [#196](https://github.com/hRupanjan/ziro/issues/196)
(row signing key), agent teams (next feature, section 10).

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

- Agent teams themselves (section 10 keeps the tables ready).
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
| 0 | Rest of the security fix (#258 shipped the gate/run split): one batched ask per tool round, in-tool interrupts end the round; `sync` durability | `graph/nodes.py`, `graph/interrupts.py`, `runtime/runner.py`, `queue/worker.py`, front-end renderers |
| 1 | Child requests reach the human in-turn (foreground); session grants shared by every agent | `subagents/orchestrator.py`, `subagents/tool.py`, `permissions/store.py` |
| 2 | Durable mailbox, spawn records, leases, journal, recovery | new `ziro/mailbox/`, `subagents/orchestrator.py`, `memory/checkpointer.py`, `graph/nodes.py` |
| 3 | Between-turn and background requests in the TUI, REPL, SDK | `ziro_cli/tui/app.py`, `ziro_cli/tui/modals.py`, `ziro_cli/repl*`, `agent.py` |
| 4 | `permissionMode` and `hooks:` in child files; mode inheritance | `core/agent_profiles.py`, `skills/frontmatter.py`, `permissions/mode.py`, `subagents/orchestrator.py`, `hooks/` |
| 5 | Compiled children (SDK only) | `spec.py`, `sources/subagents.py`, `subagents/orchestrator.py` |

Phase 0 is urgent and independent of F45.

## 4. Phase 0: one batched ask per round

**Shipped in #258:** the gate pass and run pass (4.1 steps 1, 3, 4), grants
saved once after every answer, the call id on each prompt echoed back by
every driver (`resume_value`; a mismatched answer refuses the call), and the
git summary check (a changed tree refuses the commit with "call it again"
instead of asking again). Prompts are still one per call. **Left for phase
0:** the single batched interrupt (step 2) and its front-ends (4.2), the
`interrupts` tag for in-tool interrupts, `sync` durability (4.3), and the
tests in 4.4 not already in `tests/test_permission_round_asks.py`.

### 4.1 Gate pass, one interrupt, run pass

`dynamic_tool_node` splits its per-call loop:

1. **Gate pass** over every unanswered call of the round: qualified name, F06
   + mode + git overlay, `permission_request` and `pre_tool` hooks. Collect
   every call whose verdict is `ask` into one list. Nothing is saved and
   nothing runs.
2. **One interrupt** for the round, `InterruptKind.TOOL_PERMISSION` with
   `payload={"calls": [{call_id, qname, args (redacted), reason, options,
   git?}...]}`. The answer is `{call_id: InterruptResponse}`. Requests with a
   single call keep today's payload shape plus `call_id`, so a front-end that
   renders one call still works.
3. **Apply answers**: deny, allow once, allow for the thread, allow always,
   per call id. Grants are saved here, once, after every answer is in.
4. **Run pass**: execute the allowed calls in order, `post_tool` hooks,
   results.

Consequences:

- An answer is matched by call id, never by position (fixes F14).
- A resume re-runs only the gate pass, once (fixes F2 for permission asks).
- `MAX_INTERRUPT_ROUNDS` counts one per round, not one per ask.
- Hooks in the gate pass run at most twice per round (before the pause and on
  resume), as `permission_request`/`pre_tool` already re-run on resume today.
  `pre_tool` arg rewrites are recomputed on resume; hooks must be
  deterministic (documented).
- **Git commit summary**: the prompt's `change_summary` is computed in the
  gate pass, before earlier calls of the round run. In the run pass, a
  git-commit call recomputes it; if it differs, the call is asked again on
  its own (a second interrupt, allowed because nothing after it has run).
- In-tool interrupts (`ask_user_question`, `request_handoff`,
  `exit_plan_mode`, a plugin hook answering `ask` from inside a tool) keep
  their own interrupt. To stop them re-running earlier calls, the run pass
  ends the round at an in-tool-interrupting call: calls before it run, its
  own interrupt fires, and calls after it run on resume. Each tool is tagged
  `interrupts: bool` at registration (the three built-ins above; plugin hook
  asks come from `pre_tool`, already in the gate pass).

### 4.2 Front-ends

`render_interactive`, the TUI `_approve` and the REPL loop over
`payload["calls"]`, one prompt per call, and return the map. Headless
(`render_non_interactive`) applies its default (deny, or
`CHAT_ONCE_INTERRUPT_DEFAULT` if set) per call. The SDK `on_interrupt` handler
receives the batch.

### 4.3 `sync` durability

Root turns (`TurnRunner._invoke`), queue jobs and children pass
`durability="sync"` (F3-F5). Children are still deleted when they finish
(#241); the per-turn prune is unchanged. `AGENTS.md` line about children
running `durability="exit"` is updated.

### 4.4 Tests

- F14 regression: `allow_always` then `deny` in one round; the denied call
  does not run and gets no grant; the first runs once (fails today).
- `run_shell` (allowed) + an ask-gated call: approve; `run_shell` ran once
  (fails today).
- Git commit after a write in the same round: summary recomputed; asked again
  when it changed.
- A tool tagged `interrupts` mid-round: earlier calls run once.
- Headless default applies per call; an SDK handler gets the batch.
- Root crash mid-turn (subprocess + `os._exit`): the user's message is in the
  thread on relaunch.

## 5. Phase 1: child requests in-turn, child grants

### 5.1 Surfacing

`run_subagent` reads `__interrupt__` from its child's result. Until phase 2,
for a foreground child, it forwards the request to the root's renderer
through the existing interrupt path: the spawn tool raises the child's
request as its own interrupt (payload labelled with child `agent_id`, run id,
depth), the root loop renders it, and on resume the spawn tool resumes the
child with the answer (`Command(resume=...)` on the same attempt thread,
model and config). A background child in phase 1 answers with the headless
default and logs it. This makes phase 1 strictly better than today with no
new UI.

- A pause is not a model failure: no failover, no `_drop_child_thread`.
- `policy.timeout_s` stops counting while the child waits for an answer.

### 5.2 Session grants (requirement 4, F15)

Grants follow Claude Code's split:

- **"Allow for this session"** applies to every agent of the session, root
  and children, whichever agent asked. A table
  `session_grants(root_thread, grant_key, granted_by, created_at)` in the
  permissions store holds them; `granted_by` is the asking agent's id, for
  the audit log only. Every gate whose `root_thread` matches reads it, next
  to its own thread's `tool_permissions`. A root prompt answered "for this
  session" writes a row as well as the root's `tool_permissions`, so a child
  stops asking for what the root was already granted. Rows go with the root
  thread (`adelete_thread`, retention prune).
- **"Allow always"**: the existing durable store under the asking agent's
  own `agent_id` (what its gate already reads). A child's "always" never
  reaches the root's durable grants, and the root's never reaches a child's.
- **Limits that no grant lifts**: deny rules and the dangerous defaults are
  checked before grants (`check_permission` order, unchanged); a session
  grant skips a question, it does not add a tool to a child's registry, so
  the spawn ceiling still decides what a child holds. The ceiling reads
  session grants as it reads the root's thread grants today, so a shell grant
  given "for this session" from a child's prompt lets later children hold
  shell, as it would had the root asked. Destructive git approvals are never
  stored.
- `grant_key` is the same key the gate already computes (qualified name, or
  the shell command pattern), so the root and its children share one key
  space.

### 5.3 Tests

Lost-request regression (F10, fails today); deny one call and the child keeps
running; "for this session" from a child's prompt lifts the root's next ask
and a sibling's; a root session grant lifts a child's ask; an "always" grant
for `tester` leaves `default`'s gate asking and survives no other agent; a
deny rule still refuses a session-granted tool; a session grant does not add
a tool past the spawn ceiling; rows are dropped with the root thread;
background child gets the headless default.

## 6. Phase 2: durable mailbox, spawn records, recovery

### 6.1 Storage

New tables beside the checkpoints, through a `MailboxStore` with a SQLite
implementation (own `aiosqlite` connection to `checkpoints.db`, WAL mode,
`busy_timeout`) and a Postgres implementation with a migration. Production
mode also gets a `RetainingPostgresSaver` that deletes `::sub::` threads, as
the SQLite saver does.

```
mailbox(id, data_dir, user_id, root_thread, sender, recipient, kind, payload,
        status, answer, answered_by, child_thread, interrupt_id,
        created_at, expires_at, applied)
spawn_record(run_id, data_dir, user_id, root_thread, parent_thread,
             parent_agent_id, agent_id, task, depth, attempt, model, provider,
             route, effort, response_format, configurable, status,
             owner, lease_until, created_at)
tool_journal(thread_id, ai_message_id, position, qname, read_only, state,
             result, started_at)
```

- `configurable` stores every non-live key of the child's config:
  `memory_write_kinds`, `plugins_headless`, `turn_exclude_tools`,
  `scoped_skills`, `plugin_active_ids`, `agent_memory`, `workspace`,
  `omit_agents_md`, `reasoning_effort`, `route`. Live objects
  (`lsp_manager`, `skill_library`, `event_channel`) are rebuilt.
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
now`. A second TUI or a `ziro -p` run on the same workspace therefore never
drives or auto-denies a live session's children.

### 6.3 Who may answer

| Kind | Answered by |
|---|---|
| `permission`, `question`, `handoff` | a human via the root front-end; the headless default (deny, or `CHAT_ONCE_INTERRUPT_DEFAULT`); or expiry |
| `plan_approval`, `shutdown`, `message`, `idle` | reserved for teams (section 10) |

Enforced in `ziro/mailbox/rules.py`. Children hold no answer API; it lives on
the root's consumer (`TurnRunner`, the SDK).

### 6.4 A child asks (replaces phase 1's forwarding)

1. The child pauses on its own checkpointed thread (`sync`).
2. `run_subagent` writes one mailbox row per request (child thread and
   interrupt id), sets the record `paused`, fires `notification` from the
   root's runner.
3. It waits on an in-process waiter per row; the root front-end shows the
   request (phase 1's path for foreground in-turn requests; phase 3 for the
   rest).
4. On the answer it resumes the child (`Command(resume={child interrupt id:
   answer})`; the child's own interrupts are now one per round, phase 0) and
   marks the row `applied`.

### 6.5 Expiry

`expires_at = created_at + request_timeout_s` (new `subagent_policy.yaml`
key, default 1800 s; untrusted projects may only lower it). Expired rows
resolve to the headless default with `answered_by="timeout"`.

### 6.6 Recovery

Recovery runs when a root thread is opened (launch, resume, `/threads`
switch), for that thread only, in its own workspace (`data_dir`, `user_id`
match), and only for records whose lease has expired:

- answered, not applied: resume the child with the answer;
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
result.

## 7. Phase 3: between-turn and background requests

- TUI: a `MailboxRequest` message posted from any thread; a request queue (one
  modal at a time, title names the child and depth); the modal shown from a
  `@work` worker (F12); a footer badge plus a key, so a request never steals
  focus while typing; `_close_approval_modal` closes only root requests.
- REPL: pending requests shown at the prompt before input is read.
- SDK: `Agent(on_interrupt=...)` also receives child requests, labelled with
  the child; `Agent.requests()` / `Agent.answer(id, resp)` for hosts that poll.
- Child requests never count toward `MAX_INTERRUPT_ROUNDS`.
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
- Built into the child's runner at compile time; a digest of the child's hooks
  joins the `get_child_graph` cache key, so concurrent runs never add or remove
  hooks on a shared runner.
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
| Answer for one call applied to another | Impossible: answers keyed by call id (phase 0) |
| A grant reaching further than meant | Session grants cover the session only and never beat a deny rule or the ceiling; "always" grants stay with the asking agent (5.2) |
| A guard hook missing a child's call | Plugin and code hooks run in children (8.2) |
| Child answering a request | No answer API in a child; rules table rejects agents for human kinds |
| Child with shell forging an answer row | Known limit, as for the durable grants store today; closed later by signing rows with an F57-held key or by the F53 sandbox |
| Second process on the same workspace | Leases (6.2) |
| Recovery in the wrong project | Rows scoped by `data_dir` and `user_id`; recovery only on thread open |
| Recovered plugin agent gaining tools | All non-live config keys restored (6.1) |
| Request never answered | Expires to the headless default |
| Mailbox write fails | The request resolves to deny with a notice |
| Crash during a non-read-only call | Not re-run; the model is told the outcome is unknown |

## 11. Owner decisions

Settled 2026-11-04:

1. **Grants**: "allow for this session" covers every agent of the session,
   whichever agent asked; "allow always" stays with the asking agent (5.2).
   Matches Claude Code.
2. **Hooks**: session native, plugin and SDK code hooks run inside children
   for tool-level events (8.2). Matches Claude Code; replaces the root-only
   rule from #169.
3. **Headless**: `CHAT_ONCE_INTERRUPT_DEFAULT` (or the per-kind default when
   unset) answers children's requests too, one rule for every agent (4.2,
   6.3).

## 12. Forward compatibility with agent teams

| Team need | Where it lands | Change needed |
|---|---|---|
| Teammate permission prompts in the lead session | `permission` rows, phase 3 queue | none |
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
