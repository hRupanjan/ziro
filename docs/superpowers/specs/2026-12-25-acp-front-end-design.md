# ACP front-end (F49) and client delegation (F50): design

Status: draft for approval (2026-12-25)
Issues: [#199](https://github.com/hRupanjan/ziro/issues/199) (F49, wave 16),
[#206](https://github.com/hRupanjan/ziro/issues/206) (F50, backlog).
Builds on: F48 (workspace split, shipped), F45 (approval queue, shipped).
Related: F56 [#200](https://github.com/hRupanjan/ziro/issues/200)
([2026-12-25-harness-children-design.md](2026-12-25-harness-children-design.md),
the client side of the same protocol), F57
[#196](https://github.com/hRupanjan/ziro/issues/196) (secret store).
Plans: [F49](../plans/2026-12-25-f49-acp-front-end.md),
[F50](../plans/2026-12-25-f50-acp-client-delegation.md).

## 1. Goal

An editor that speaks the Agent Client Protocol (ACP) can run ziro as its
agent. It launches `ziro-acp`, talks JSON-RPC over stdio, and gets streaming
answers, visible tool calls, permission prompts in its own UI, and resumable
sessions. No TUI is involved and the engine is the same.

### Requirements

1. `ziro-acp` is a third distribution that depends on `ziro-core` and never on
   `ziro-cli`.
2. Every ACP v1 baseline method works: `initialize`, `session/new`,
   `session/prompt`, `session/cancel`, `session/update`.
3. Nothing but protocol messages ever reaches the protocol pipe, whatever the
   engine, a library or a child process prints.
4. A ziro permission `ask` is decided by the human in the editor. No answer,
   an unknown answer or a lost connection means deny.
5. A session survives a restart: `session/load` replays it.
6. The session runs in the workspace that the client's `cwd` belongs to, found as
   the CLI finds it, or is refused. It never runs somewhere else.
7. Closing one session does not stop another session's shells or subagents.

### Non-goals

- Remote ACP (HTTP or WebSocket) and serving more than one OS user.
- ACP v2. It is a preview; section 4.9 keeps the door open.
- The built-in slash commands (`/model`, `/doctor`, ...). They live in
  `ziro_cli`.
- Exposing child sessions through the optional `subagents` capability.
- A trust prompt in the editor (section 4.8).
- Plugin monitors.

### What would make this a failure

- A permission is granted because a reply was malformed, late or missing.
- "Allow once" in the editor allows more than that one call.
- A session continues under another agent's or flavour's rules or memory.
- The user sees a tool run in the wrong project.
- One stray `print` kills the editor connection.
- Queue jobs, the TUI or `-p` behave differently after this lands.

## 2. What exists today

- [`TurnRunner`](../../../packages/ziro-core/src/ziro/runtime/runner.py)
  (`runner.py:283`) already drives a turn for any front-end:
  `session()` (`:909`), `run_turn(human, renderer=, on_event=)` (`:1562`),
  `resume_pending` (`:1741`), `switch_model` (`:1060`), `switch_effort`
  (`:1110`), `set_mode` (`:592`), `get_state_messages` (`:1451`).
- `on_event` receives `{"type": "token"}` and `{"type": "state"}` dicts
  (`:1841`). [`TurnStream`](../../../packages/ziro-core/src/ziro/io/turn_stream.py)
  turns those into `reasoning | answer | tool_start | tool_end | notice`
  events with redacted arguments.
- The renderer is a sync or async `InterruptRequest -> InterruptResponse`
  function. Since F45, prompts wait in place on an `ApprovalQueue`
  ([approvals.py](../../../packages/ziro-core/src/ziro/graph/approvals.py)),
  and `run_turn` attaches a consumer if there is none.
- The threads index
  ([threads_index.py](../../../packages/ziro-core/src/ziro/state/threads_index.py))
  records user, agent, title, times, provider, model and mode. It has no
  workspace.
- The workspace is process-wide. `WORKSPACE_ROOT` is frozen when
  [`core/paths.py`](../../../packages/ziro-core/src/ziro/core/paths.py) is
  imported (`:356`), and the file tools use that constant.
- `TurnRunner.session()` teardown calls `close_all_bash_sessions()` and
  `close_all_subagent_bg()`, which stop those of every session in the process.

### Corrections to the issue text

| #199 or #206 says | Checked today |
| --- | --- |
| Prompts ride LangGraph interrupts and the resume loop | Stale since F45: they wait on the approval queue. The renderer seam is unchanged. |
| Advertise thin reads of `CommandRegistry` | `CommandRegistry` is in `ziro_cli/commands/registry.py:102`, which `ziro-acp` may not import. Core has only plugin commands and skills (`plugins/invocables.py:100`). |
| The console script goes in the root `pyproject.toml` | The root is a virtual workspace. The script goes in `packages/ziro-acp/pyproject.toml`. |
| Handoff rides `session/request_permission` | A handoff takes free text and has no options. It fits `elicitation/create`, not a permission request. |
| #206: `fs/*` goes through "the same validator seam" | There is no such object. Path checks are `_resolve` (`fs/tools.py:193`) and the reads and writes are inline. |

## 3. ACP facts this design relies on

Checked on 2026-12-25 against the published documentation, the v2 migration
guide, the v2 filesystem and terminal RFD, and the SDK's 1.1.0 wheel.

- Protocol version 1 is stable. Version 2 is a preview: ready to build on, not
  frozen. The version is one integer negotiated in `initialize`.
- **Version 2 removes `fs/read_text_file`, `fs/write_text_file` and every
  client `terminal/*` method**, with their capabilities. The RFD's reason is
  that few clients and agents adopted them. This decides F50 (section 5).
- `session/new` carries an absolute `cwd` that "MUST be used for the session
  regardless of where the Agent subprocess was spawned", and stdio MCP servers
  every agent must accept.
- `session/load` must replay the conversation as `session/update`
  notifications before it answers. `session/resume` must not replay.
- `session/request_permission` offers `options` of kind `allow_once`,
  `allow_always`, `reject_once` or `reject_always`, and returns
  `{outcome: "selected", optionId}` or `{outcome: "cancelled"}`.
- Stop reasons: `end_turn`, `max_tokens`, `max_turn_requests`, `refusal`,
  `cancelled`. After `session/cancel` the pending prompt must return
  `cancelled`.
- Session modes are deprecated in favour of config options. An agent may offer
  both.
- Transport: newline-delimited JSON-RPC in UTF-8 on stdio. Logs may go to
  stderr.
- **An official Python SDK exists**: `agent-client-protocol` on PyPI, in the
  protocol's own GitHub organisation, stable 1.1.0 (2026-11-26). It needs
  Python 3.10 to 3.15 and only pydantic. It has typed models for both sides,
  the agent and client connections, and an experimental v2 router.

## 4. F49 design

### 4.1 Approaches

| Approach | Trade-off |
| --- | --- |
| **A. New dist on the official SDK, one process per workspace (recommended)** | Least code and typed messages. A client that opens two projects on one connection has the second refused. |
| B. Same, plus a router that starts one worker process per `cwd` | No refusal. Adds process supervision and message routing before anyone has shown they need it. |
| C. Hand-written JSON-RPC and types | No dependency, but we would track the schema ourselves and write the same models twice (server here, client in F56). |
| D. `ziro --acp` inside `ziro-cli` | No new distribution. Installs Textual for every editor user and breaks the F48 rule. |

A first. B can be added in front of A later without changing a session.

### 4.2 Package and where the wire types live

```text
packages/ziro-acp/src/ziro_acp/
  __init__.py    configure_hf_offline() only
  __main__.py    entry point: stdio takeover, then the server
  stdio.py       private protocol descriptors and the writer
  server.py      the acp.Agent implementation; imports no engine module at top level
  session.py     one live session: worker task, turn, cancel, close
  translate.py   pure functions, ziro events to ACP updates
  prompts.py     InterruptRequest to permission or elicitation, and back
```

Dependencies: `ziro-core`, `agent-client-protocol>=1.1,<2`, `loguru`.

**The wire types live in the SDK package.** `ziro-acp` depends on it directly.
F56's ACP client lives in `ziro-core` behind an optional extra
(`ziro-core[harness]`) and imports the SDK inside the function that uses it.
There is no shared ziro module of ACP types, and neither side imports the
other.

### 4.3 Protecting the protocol pipe

Core has `print` calls (`rag/retriever.py:181`, `rag/indexer.py`,
`skills/loader.py`), libraries warn, and a child process can inherit stdout.
Discipline is not enough, so the pipe is moved before the engine is imported:

1. `os.dup(1)` keeps a private descriptor for the protocol; it is not
   inheritable.
2. `os.dup2(2, 1)` points descriptor 1 at stderr, so a child that inherits
   stdout writes to stderr. `sys.stdout` becomes `sys.stderr`.
3. The same for stdin: a private copy, and descriptor 0 becomes the null
   device, so no child eats protocol bytes.
4. The SDK gets a reader and writer built on the private descriptors
   (`acp.run_agent(agent, input_stream=, output_stream=)`). On Windows the
   SDK's own writer uses `sys.stdout.buffer` at every write, so `stdio.py` has
   a small writer of its own.

Logs go to stderr at `WARNING`, or to `ZIRO_ACP_LOG_FILE`.

### 4.4 Workspace and lazy import

`initialize` is answered without importing the engine, so the editor sees an
agent at once. The first `session/new`, `session/load` or `session/resume`
**binds** the process: it checks that `cwd` is an absolute existing directory,
changes directory, then imports the engine off the event loop. Order matters
because `WORKSPACE_ROOT` and `ziro.core.config` freeze at import. For the same
reason the path stays fixed once that import has begun, even if the session then
fails, for example on an unknown flavour.

The workspace is found as the CLI finds it. In a subfolder of a project it is the
project: one workspace, with the project's rules, hooks and threads. The subfolder
does not become a workspace of its own. That would drop the project's deny rules
and hooks, and leave a second `.ziro` behind, which the CLI would then take for a
project too. The agent can therefore reach the whole project, as in the CLI, and not
only the folder the editor opened; `docs/acp.md` says so. Only when the result is
neither `cwd` nor a parent of it, as in a source checkout of ziro, does binding set
`ZIRO_WORKSPACE` to `cwd`.

A later session is accepted when its `cwd` belongs to the same workspace, so two
subfolders of one project work side by side. Any other is refused with `-32602` and
`This ziro-acp process already serves <path>. Start another one for <other>.`
`additionalDirectories` is not advertised.

### 4.5 Sessions

- `sessionId` is the ziro `thread_id`. For a new session the agent, model and
  mode are resolved as they are for a new CLI thread. `ziro-acp --agent NAME`
  and `--user ID` choose agent and user at launch.
- **One flavour per process.** Building a `TurnRunner` sets the process-wide
  flavour (`runner.py:107`), the system prompt reads that global
  (`graph/nodes.py:387`), and memory is keyed by flavour
  (`memory/scopes.py:51`), so two sessions cannot differ. It is resolved once at
  binding with the headless CLI rule: `--flavour`, else the user's last one, else
  the only one configured, else none. Every runner gets that value. An unknown
  name fails the session with the list of names.
- **A thread keeps its flavour and agent.** `record_turn` overwrites both on
  every turn (`threads_index.py:208`), so opening a thread under the wrong ones
  would also relabel it. `session/list` shows only threads of the process's
  flavour, compared exactly (none matches only none). Loading or resuming another
  one is refused: `This session belongs to flavour <x>. Start ziro-acp with
  --flavour <x>.` A loaded session runs its stored agent, whatever `--agent`
  says. If that agent is gone, or no longer in the flavour, the load is refused
  rather than moved to another agent.
- Each session owns one worker task that opens `TurnRunner.session()`, runs its
  turns and closes it, because the context manager must be entered and left by
  the same task. The runner is `interactive=True`, `monitors=False`.
- One prompt at a time per session. A second `session/prompt` is refused with
  `-32600`. The F58 queue is not used: the editor has its own.
- `session/cancel` cancels the turn task, cancels its pending approvals through
  the existing scope rule, and the prompt returns `cancelled`.
- `session/close` cancels and closes the runner. It succeeds for an unknown
  session. End of input closes all sessions, then kills tracked process trees.
- At most 8 live sessions (`ZIRO_ACP_MAX_SESSIONS`). The oldest idle one is
  closed to make room; it can be loaded again. If all are busy, the new one is
  refused.
- **Engine fix:** teardown stops only this thread's shells and subagents while
  another runner is open in the process, and everything when the last one
  closes. A CLI process has one runner, so nothing changes there.
- `session/list` needs a workspace per thread. `record_turn` gains a
  `workspace` field, and the entry is written when a turn starts, so a thread whose
  first turn was cut off can still be loaded. An entry without one is listed only when the data
  directory is inside the bound workspace, where every thread belongs to it.
  Before binding, the list needs a `cwd` and binds to it; without one it is
  empty.
- `session/load` replays from `get_state_messages()`, skipping synthetic
  messages (`graph/state.py:114`), then emits the same tool-call shapes as a
  live turn. A thread of another user or workspace, or an unknown one, is
  `-32002`.

### 4.6 Translation

| ziro | ACP |
| --- | --- |
| `answer` event | `agent_message_chunk` |
| `reasoning` event | `agent_thought_chunk` |
| `tool_start` | `tool_call`: id, title, `kind`, `in_progress`, redacted `rawInput`, `locations` when the arguments name a path |
| `tool_end` | `tool_call_update`: `completed` or `failed`, preview as text content |
| `notice` event, `TurnResult.notices` | `notice` if the client advertised it, else a thought chunk |
| Todo list changed in a `state` event | `plan` with the full list; every entry `medium` |
| Mode changed (including after a plan is approved) | `current_mode_update` and `config_option_update` |
| Title set | `session_info_update` |
| Plugin commands and skills | `available_commands_update` |
| Normal end | `end_turn` |
| Cancelled | `cancelled` |
| `recursion_limited` | `max_turn_requests` |
| `guardrail_blocked` | the guard's reply as a message, then `refusal` |
| Provider or engine error | JSON-RPC `-32603` with the short error text, no traceback |

Tool `kind` comes from the namespace: `fs` is `read` (`grep` and `glob_files`
are `search`), `fs_write` is `edit`, `shell` is `execute`, `webfetch` is
`fetch`, `websearch` is `search`, `exit_plan_mode` is `switch_mode`, the rest
`other`.

Prompt blocks: `text` and `resource_link` always; `image` and
`embeddedContext` are advertised. An embedded resource is wrapped as quoted
data with its URI, never as instructions. A `file://` link inside the workspace
becomes an `@path` reference, so the existing reference rules decide whether it
is read; any other link is passed as text and never fetched.

A `diff` content block for writes is left out of the first version; the
redacted arguments already show the change.

### 4.7 Prompts to the human

| ziro request | How it is asked | No usable answer |
| --- | --- | --- |
| `tool_permission` | `request_permission` with the options below | deny |
| `plan_approval` | `request_permission`, tool kind `switch_mode`, plan as content | reject |
| `resume_turn` | `request_permission` with the request's options | the request's default |
| `ask_user_question` | `elicitation/create` form when the client advertises it | `__best_effort__`, the existing default |
| `handoff` | `elicitation/create` with one text field when advertised | the `render_non_interactive` answer |
| `validation` | as `handoff` | the `render_non_interactive` answer |

**Permission options.** Ziro's `allow` is not a one-time answer: by default it
saves a grant for the whole thread (`graph/nodes.py:1673`, and `:1533` after a
restart). Showing it as ACP's `allow_once` would let every later shell command
run unasked. So core gets one new answer, `allow_once`, which approves this call
and saves no grant.

| Shown as | ACP kind | Answer to ziro | Offered when |
| --- | --- | --- | --- |
| `Allow once` | `allow_once` | `allow_once` | the request offers `allow_session` (the ordinary gate) |
| `Allow once` | `allow_once` | `allow` | it offers only `allow` and `deny` (destructive git, a plugin hook's question), where `allow` saves nothing |
| `Allow <tool> for this session` | `allow_always` | `allow_session` | the request offers it |
| `Always allow <tool> for this agent` | `allow_always` | `allow_always` | the request offers it |
| `Deny` | `reject_once` | `deny` | always |

Ziro's thread-wide `allow` is not shown: an ACP session is one thread, so the
session option already covers it. The CLI's own prompts do not change.

- The editor is asked for the whole session, not only during a turn, because a
  background child may ask between turns. If it cannot be reached, the answer is
  deny.
- An `optionId` that was not offered counts as deny.
- A child's prompt has the child's name in the title.
- Arguments are redacted with `redact_args` (`permissions/gate.py:39`).
- The SDK marks elicitation as unstable, so it is behind one function.

### 4.8 Config, MCP, trust and secrets

- **Config options.** `mode`, `model` and `thought_level`, as selects.
  `modes` is also sent for older clients. Changing one calls `set_mode`,
  `switch_model` or `switch_effort`; during a turn it is refused with `-32600`.
  A model value carries `provider/model` as one string, because the pair
  resolves together.
- **Client MCP servers.** `TurnRunner` gets `extra_mcp_servers`, merged after
  the agent's own in `_rebuild` (`runner.py:713`). A configured server keeps
  its name; a clashing client server is dropped with a notice. The usual MCP
  permission rules apply. `http` and `sse` are advertised.
- **Trust.** Recorded trust is used (`core/trust.py:201`). An untrusted project
  runs with today's fail-closed limits and one notice per session:
  `This project is not trusted. Run ziro in it once to review and trust it.`
- **Secrets.** Core reads every provider key through its `SecretStore` protocol
  (`ziro/secrets.py`) and does not know where values live. `ziro-acp` is a host,
  so it supplies the store, as the CLI does. The encrypted store stays in
  `ziro_cli`; the `ziro` package publishes it as the entry point `file` in the
  existing group `ziro.secret_stores`, and `ziro-acp` loads it by name without
  importing `ziro_cli` itself. The order is the CLI's: the environment (the
  editor's `env`), then the sources in `ZIRO_SECRET_STORES`, default `file`. With
  no `ziro` in the same environment, only variables work. It never prompts for a
  passphrase: there is no terminal. Logs pass through `ziro.redact`. Sensitive
  plugin options stay unavailable in v1. A missing key makes
  `session/new` fail with a message naming the variable, not the value.

### 4.9 Version 2 later

`translate.py` and `prompts.py` return SDK v1 models from plain ziro values and
hold no connection. A v2 front would add a second translator and use the SDK's
router. Nothing in v1 is built on the removed methods.

### 4.10 Security

- The client is the local user's own process with their rights. `clientInfo` is
  self-reported and is only logged.
- Editor content is user input: it passes the same input guard as typed text.
- The permission gate stays in ziro. The editor only answers questions the gate
  asks; it cannot pre-approve anything.
- No local file is read because a link asked for it, except through the `@path`
  rules.

### 4.11 Release

`release.yml` runs `uv build --all-packages`, so the new distribution would be
published by the next tag. The owner must first register `ziro-acp` as a
trusted publisher on PyPI and TestPyPI. `ziro upgrade` moves only `ziro` and
`ziro-core` (`ziro_cli/cli/upgrade.py:45`); it must include `ziro-acp` when it
is installed beside them.

### 4.12 Tests

- **Pipe:** a subprocess test with a scripted model where a tool prints, a
  child process writes to stdout and a warning fires. Every stdout line parses
  as JSON-RPC.
- **Import guards:** `ziro_acp.server` imports neither `ziro_cli` nor
  `textual`, and no engine module before the first session; `ziro` imports
  neither `acp` nor `ziro_acp`.
- **Permission matrix:** every request kind against selected, cancelled,
  unknown option, client error and disconnect.
- **Allow once:** the same tool asks again on its next call, also after a
  restart.
- **Flavours:** two sessions share the launch flavour, a thread of another
  flavour is neither listed nor loaded, and a loaded thread keeps its agent.
- **Cancel** mid-stream, mid-tool and with a prompt open: `cancelled` returned,
  no tool process left.
- **Two sessions:** closing one leaves the other's shell alive.
- **Restart:** a new process loads a session, replays it in order, and
  continues it.
- **Workspace:** a subfolder uses its project and gets no `.ziro`; a `cwd` of
  another workspace is refused and no file outside the first is
  read.
- **Conformance:** the protocol's own test kit (`acp-tck`, experimental) at a
  pinned tag, reported but not gating.

## 5. F50: client delegation, a second stage behind a security review

### 5.1 What changed since the issue was written

#206 routes file reads and writes and shell output through the editor. ACP v2
removes all of those methods. Whatever we build on them works only with v1
clients that advertise them, and is thrown away when clients move. For unsaved
text the v2 guide names a replacement: the client exposes it through an MCP server
in `mcpServers`, which F49 accepts.

| Approach | Trade-off |
| --- | --- |
| **A. Do not build it now; close #206 as overtaken, with the review recorded (recommended)** | No dead code. Ziro sees the saved file, not an unsaved buffer. |
| B. Reads only, opt-in | Gives the one real benefit, unsaved buffers, for v1 clients. Small. The F50 plan covers this. |
| C. Reads and writes | The editor's buffer and the disk can diverge during an edit, and every write check needs a second path. |
| D. Everything, including terminals | Commands would run in the editor, outside ziro's sandbox, process tracking and environment scrub. |

If the owner wants buffers, take B. C and D are not recommended in any case.
Shell output already reaches the editor as tool-call content (4.6).

### 5.2 Security review: questions and proposed answers

The review must be answered and signed by the owner before any code. It is
Task 1 of the F50 plan.

1. **Which checks run, and where?** All of today's, in ziro, on the resolved
   path, before the client is asked: confinement, the deny list, gitignore,
   regular file. The byte limit, binary check and line window run again on what
   comes back.
2. **Can the client be asked for a denied path?** No. Not asked, so the client
   never learns that ziro wanted it.
3. **What if the client returns another file's content?** It can: it is the
   user's own process and could read the file itself. The content is treated as
   file data, with the same redaction and guards.
4. **Symlinks, and a path that changes between check and read?** Ziro resolves
   the path and sends the resolved one. A swap after the check is possible, as
   it is on disk today. The client runs as the same user, so nothing new is
   reachable, except that a sandboxed ziro process could read through an
   unsandboxed editor. So delegation is off when the process itself is
   sandboxed. Nothing tells ziro that today, so the review defines a signal or
   accepts the risk.
5. **What if the call fails or times out?** Read the disk after 2 seconds, and
   say so in the tool result. A read is never retried through the client in the
   same turn after a timeout.
6. **Does an edit see the buffer?** `edit_file` reads and writes the disk. It asks
   the editor at edit time, also after an earlier read timed out. If the buffer
   differs from the disk, the edit is refused with `the editor's copy differs from the saved file; save
   or reload it first`. Otherwise the edit would silently lose one side. A buffer
   equal to the text ziro itself last replaced is out of date, not unsaved, so the
   disk counts. If the editor does not answer, the disk is edited and the result
   says so. If the user cancelled meanwhile, nothing is written.
7. **Do grep, glob and git diff see the buffer?** No. They read the disk, and
   the read result says when a buffer differs.
8. **Who turns it on?** The user, in their own config or in a project they have
   trusted. Never an untrusted project, and never the client: the capability
   alone is not consent.
9. **What does `ZIRO_STRICT_SECURITY` do?** Turns it off.
10. **Do subagents use it?** Yes, with their own file policy, because the check
    is in the tool. Queue jobs and other front-ends have no client, so they read
    the disk.
11. **Terminals?** Refused. They would bypass the F53 sandbox, the environment
    scrub and `core/proctree.py`.
12. **Writes?** Refused in this stage, for the reason in question 6.

### 5.3 Shape of the read-only stage

One optional callable in `configurable`, `read_text_override`, set by
`ziro-acp` when the client advertises `fs.readTextFile` and the setting is on.
`_read_text` (`fs/tools.py:332`) calls it after its checks in place of
`target.read_bytes()`. No backend class and no plugin point.

### 5.4 Tests

- a denied, ignored or escaping path never reaches the client;
- an oversized or binary reply is cut or refused as a disk file would be;
- timeout and error fall back to disk and say so;
- an edit after a differing buffer read is refused;
- strict mode, a headless run and a client without the capability read the
  disk.

## 6. Risks

- **The last-used flavour can change** between editor launches, which hides the
  other flavour's sessions. The docs tell flavour users to set `--flavour` in
  the editor's configuration.
- **Two projects on one connection.** Whether common editors do this was not
  checked against a real one. The refusal names the workspace, and approach B
  is the way out.
- **SDK churn.** 1.1.0 is a month old. The range is pinned below 2 and only
  `ziro_acp` and one F56 module import it.
- **Startup.** The first session pays the engine import, several seconds. It is
  after `initialize`, so an editor's connection timeout is not affected; a
  `session/new` timeout could be.
- **Shared process state.** Several runners in one process is new outside the
  tests. The cap and the teardown test cover what was found; a leak in another
  module-level table is possible.

## 7. Decisions for the owner

| # | Decision | Recommended default |
| --- | --- | --- |
| 1 | Depend on the official SDK? | Yes, `>=1.1,<2` |
| 2 | A `cwd` of another workspace on one connection | Refuse in the first version; add the router if a real client needs it |
| 3 | Publish `ziro-acp` on PyPI from the first release? | Yes, after you register the trusted publisher |
| 4 | Secrets for ACP users | **Decided 2026-12-26:** through core's `SecretStore` protocol. The encrypted store never moves to core; `ziro` publishes it as an entry point (4.8) |
| 5 | Untrusted project | Limited run plus a notice; no trust prompt in the editor |
| 6 | F50 | Do not build; close #206 with a link here. If unsaved buffers matter, build reads only |
| 7 | ACP v2 | Wait until it is stable |
| 8 | An editor opens a subfolder of a ziro project | The project is the workspace, as in the CLI (4.4). Changed on 2026-12-26 after the owner asked whether a second workspace is needed: it is not |
