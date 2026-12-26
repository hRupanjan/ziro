# External harnesses as subagents (F56): design

Status: draft for approval (2026-12-25)
Issue: [#200](https://github.com/hRupanjan/ziro/issues/200) (F56, wave 16).
Builds on: F9 (spawn system), F45 (child approvals, spawn records), F53 phase 1
(`srt` sandbox), all shipped.
Related: F47 [#194](https://github.com/hRupanjan/ziro/issues/194)
([2026-11-15-subagent-steering-design.md](2026-11-15-subagent-steering-design.md);
its stage 2 reuses the seam defined here), F49
([2026-12-25-acp-front-end-design.md](2026-12-25-acp-front-end-design.md), same
protocol, no code dependency), F57
[#196](https://github.com/hRupanjan/ziro/issues/196).
Plan: [F56](../plans/2026-12-25-f56-harness-children.md).

## 1. Goal

`spawn_subagent` can run a child on another agent harness, such as Claude Code,
Codex, Gemini CLI or OpenCode, with the same tool, background handles, caps,
kill and single result as a ziro child. The first version drives them over the
Agent Client Protocol (ACP).

### Requirements

1. One `ChildBackend` seam for every child that is not a graph in this process.
2. The user declares a harness child in a file. The model picks it by name and
   never supplies a command, a binary or an argument.
3. A harness child counts as able to run any shell command and write any file.
   A parent that does not hold both, ungated, cannot spawn it.
4. Off by default. With it on, a sandbox is required by default, and a missing
   sandbox refuses the spawn.
5. Killing the child, cancelling the turn, a timeout that cancels, and session
   end all kill its whole process tree. An interactive foreground timeout still
   detaches the child and returns its handle, as for any child
   (`subagents/tool.py:331-359`).
6. A permission request from the harness is never approved without a human.
7. Ziro children and compiled children behave exactly as before.

### Non-goals

- Controlling what a harness does inside its sandbox. Ziro cannot.
- Steering a harness child, structured output from it, or resuming it after a
  crash.
- Driving headless command lines (`claude -p`, `codex exec`).
- A separate git worktree per child.
- Passing ziro's MCP servers, skills or memory to the harness.

### What would make this a failure

- A gated parent uses a harness child to do what it may not do itself.
- An untrusted repository starts a program on the user's machine.
- An agent process survives the session.
- A provider key reaches a harness that was not given it.
- A sandboxed harness leaves behind a hook or setting that the user's own,
  unsandboxed copy of that harness runs later.

## 2. What exists today

- [`run_subagent`](../../../packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`orchestrator.py:909`) does, in order: depth, allowlist and budget; the
  spawn record; model candidates; the approval path; the rights ceiling; the
  `SubagentStart` hook; then one attempt per model candidate.
- **A second child kind already exists.** Since F45 phase 5 a `CompiledSubAgent`
  runs in place of a ziro graph (`:986`): one candidate, no model, refused when
  the ceiling withholds a tool it declares (`:1109`), and not continued after a
  crash (`:1366`). It is still a LangGraph graph, so it shares the drive loop.
- `BackgroundSubagent` (`:1619`) owns the task, status and result.
  `kill_subagent` cancels that task and the child's pending approvals.
- `child_ask.push(InterruptRequest)` puts a child's prompt in the user's queue,
  labelled with the child ([approvals.py](../../../packages/ziro-core/src/ziro/graph/approvals.py)).
- [`ceiling_withheld`](../../../packages/ziro-core/src/ziro/subagents/ceiling.py)
  (`ceiling.py:82`) returns the risky tools whose verdict for the parent is
  `ask` or `deny`, with modes and grants applied.
- [`core/proctree.py`](../../../packages/ziro-core/src/ziro/core/proctree.py)
  tracks children (`:153`) and kills their trees (`:98`, `:177`).
- The [sandbox](../../../packages/ziro-core/src/ziro/sandbox/policy.py) wraps
  any argv for a `SandboxPolicy`. Today only `run_shell` uses it; F53 stage 1,
  which lands first, adds other spawners and a test that classifies every one.
- `allowed_env()` (`hooks/cc.py:722`) is the scrubbed environment hooks get.
- [`core/trust.py`](../../../packages/ziro-core/src/ziro/core/trust.py) drops
  (`DANGEROUS_KEYS`, `:56`), clamps (`NARROW_KEYS`, `:83`) or allows only the
  tightening value (`TIGHTEN_ONLY_VALUES`, `:66`) of keys from an untrusted
  project.

### Corrections to the issue text

| #200 says | Checked today |
| --- | --- |
| `run_subagent` always calls `build_graph`; there is no other child kind | Stale: compiled children shipped with F45 phase 5. |
| `ChildBackend` has `start`, `read`, `kill`, `result` on a handle | `BackgroundSubagent` already provides read, kill and result for every child. The backend only has to run one conversation (4.2). |
| Today's path becomes `GraphBackend` | Not proposed. The graph path has failover, checkpoints, leases and recovery that no other child has (4.1). |
| `acp:<command>` in the agent file | Refused: a file in a repository would name a program to run. Commands come from policy (4.4). |
| Land before F44 and F45 | Both have shipped. |

## 3. Approaches

| Approach | Trade-off |
| --- | --- |
| **A. A small backend protocol, used by non-graph children; the graph path stays where it is (recommended)** | Least risk to a 1,900-line module that works. Two drive paths, sharing every gate above them. |
| B. Move the graph path behind the same protocol | One path on paper. The protocol must then carry checkpoints, failover and leases, which only one backend uses. |
| C. Wrap a harness as a LangGraph graph and use the compiled-child path | No seam. Needs a fake graph, a fake message list and a checkpointer for a child that has none; kill and progress would be bolted on. |
| D. A `run_harness` tool beside `spawn_subagent` | Skips caps, handles, records and the ceiling, or copies them. |

And for the transport:

| Transport | Trade-off |
| --- | --- |
| **ACP (recommended)** | One client for all four harnesses, structured progress, permission requests and cancel. |
| Headless CLIs | A parser per harness and no way to answer a permission request, so each would need its own bypass flag. |

The public ACP registry (checked 2026-12-25) lists adapters or native support
for all four: `claude-agent-acp`, `codex-acp`, `gemini --acp`, `opencode acp`.

## 4. Design

### 4.1 Where the seam sits

`run_subagent` keeps every gate: depth, allowlist, budget, record, approval
path, ceiling and `SubagentStart`. After them:

```text
child profile has a harness?
  no   today's attempt loop, unchanged
  yes  harness checks (4.3) -> backend.open(job) -> send(task) -> stop hooks -> result
```

### 4.2 `ChildBackend`

In `subagents/backends/base.py`, with no protocol-specific type:

```python
@dataclass(frozen=True)
class ChildJob:
    agent_id: str
    run_id: str
    depth: int
    workspace: Path
    scratch: Path
    ask: LabelledAskHuman | None              # None: nobody can answer
    on_progress: Callable[[str], None]        # one short line, already cleaned

@dataclass(frozen=True)
class ChildReply:
    text: str
    status: Literal["completed", "recursion", "error"]
    transcript: tuple[str, ...]
    tokens: int | None = None
    cost: str | None = None                   # as reported, e.g. "0.42 USD"
    notes: tuple[str, ...] = ()               # e.g. a request answered automatically

class ChildSession(Protocol):
    async def send(self, text: str) -> ChildReply: ...

class ChildBackend(Protocol):
    name: str
    async def refusal(self, job: ChildJob) -> str | None: ...
    def open(self, job: ChildJob) -> AbstractAsyncContextManager[ChildSession]: ...
```

- **Kill is cancellation.** Leaving `open()` for any reason, including
  `CancelledError`, must leave nothing running. That is the whole kill
  contract, and it fits the existing registry.
- `send` may be called again on the same session. That is how a `SubagentStop`
  hook sends the child back to work, up to the same limit as today.
- A backend raises for a transport failure; `run_subagent` turns it into an
  `error` result. There is one attempt and no failover.

**F47 stage 2.** A remote Agent-Protocol child is a second `ChildBackend`: its
`open()` creates the remote thread and cancels the run on exit. F47 adds what
only it needs, an optional `steer` on `ChildSession` and a stored remote id for
recovery. Read, kill and result stay on `BackgroundSubagent`, and the graph path
stays outside the seam, as that spec's section 6 also says.

### 4.3 Checks before a harness child starts

In this order, each with its own readable refusal:

1. `harness_children` is on, else `denied`.
2. The agent file is not from an untrusted project and not from a plugin.
3. The harness id is known, its program is found, and the named profile exists
   (4.4).
4. **Rights:** after the ceiling, the parent still holds `shell:run_shell`,
   `fs_write:write_file` and `fs_write:edit_file`. Otherwise the result is
   `denied` and lists the missing ones. A parent whose shell or writes are on
   `ask` therefore cannot spawn a harness until the user grants them. Plan mode
   refuses it too.
5. A human is there (`attended`, set only by the TUI and the REPL;
   `plugins_headless` is false in `-p` too). Queue jobs and `-p` are
   refused.
6. No `route`, `effort` or `response_format`: a harness chooses its own model
   and has no `submit_result`. An inherited route is ignored.
7. The sandbox is ready when `require_sandbox` is true, on a backend that
   enforces a policy (4.6).

The ceiling is judged at spawn. If the user switches to plan mode later, a
running harness child continues, like a background shell command. The start
notice says so.

### 4.4 Declaring a harness

The agent file, in the usual `.subagents/` directory:

```yaml
---
name: claude-reviewer
description: Second opinion on a diff from Claude Code
backend: harness
harness: claude-code
harness_profile: work        # optional; without it: current
---
Review carefully. Report only defects you can prove.
```

The body is sent as the head of the first message, since not every harness
takes a system prompt. `tools`, `model`, `skills` and `response_format` have no
effect; the doctor warns about each.

What a harness id runs is policy, not part of the agent file:

```yaml
# subagent_policy.yaml
harness_children: true
require_sandbox: true
harnesses:
  claude-code:
    command: [claude-agent-acp]
    allowed_domains: [api.anthropic.com]
    home: ~/.claude                # where `current` lives
    home_env: CLAUDE_CONFIG_DIR    # the variable that moves it
    login: [claude, auth, login]
    logout: [claude, auth, logout]
    status: [claude, auth, status] # exit 0: signed in
    state_dirs: ["{home}"]
    deny_write:
      - "{home}/settings.json"
      - "{home}/settings.local.json"
      - "{home}/hooks/"
      - "{home}/plugins/"
      - "{home}/skills/"
      - "{home}/commands/"
      - "{home}/agents/"
      - "{home}/CLAUDE.md"
```

The paths shown are candidates; plan Task 1 confirms each preset's lists.

- Built-in presets exist for `claude-code`, `codex`, `gemini` and `opencode`. A
  user entry replaces its preset, except that the preset's `deny_write` is
  always kept and the entry's own is added. A new id adds a harness.
- A preset runs an installed program. It never runs `npx`, which would download
  code when the model spawns a child. A missing program gives the install
  command in the refusal.
- From an untrusted project: `harnesses` is dropped, `harness_children` can
  only turn off, `require_sandbox` can only turn on. The three existing tables
  in `core/trust.py` express this.
- The menu marks these children: `[external harness: claude-code, profile work;
  runs its own tools]`.

**Profiles.** Each harness can have several, each with its own sign-in, settings
and history. The agent file names one, so two agent files can use the same harness
with two accounts. The model never chooses a profile. The design follows T3 Code
(owner's request, 2026-12-26): a profile is a name for a home directory, and the
harness's own program does the signing in.

- `current`, the default, is the user's own setup: the directory in `home_env` if
  the user has set that variable, else `home`. No extra sign-in.
- A named profile is an entry in `<user root>/harnesses/profiles.json`: a name and a
  directory. Without `--home` ziro makes `<user root>/harnesses/<id>/<name>/`. With
  it, a directory that the user already signed in with is used as it is, for example
  `~/.claude_personal`. The file is ziro's own and only in the user root, so a
  project cannot add or redirect a profile.

```
ziro harness profile add claude-code work                          # new directory, then sign in
ziro harness profile add claude-code personal --home ~/.claude_personal
ziro harness profile list                                          # name, directory, signed in or not
ziro harness profile login claude-code work                        # again, or with another account
ziro harness profile logout claude-code work
ziro harness profile remove claude-code work
```

**Signing in is the harness's work.** `login` runs the program's own command, such
as `claude auth login`, in the user's terminal with `home_env` set, and waits. The
browser, codes, API keys, single sign-on and storage are all its business. Ziro
passes no code on, reads no credential file and stores nothing; it only looks at the
exit code of `status`. Words after `--` go to the login command, for example
`-- --console` for Claude or `-- --device-auth` for Codex on a remote machine.

- `add` starts the sign-in at once, unless `status` says that the directory is
  signed in already. Without a terminal it prints the `login` command instead.
- `status` runs in the environment a child gets (4.6), so a key exported in the
  user's shell does not count as a sign-in the child will not have.
- A harness without `login` or `status` in its preset shows `unknown`, and `login`
  prints the directory and the variable to use.
- `remove` deletes the entry. It deletes the directory only if ziro made it, and
  asks first; a directory given with `--home` stays.
- `logout` and `remove` refuse `current`: that sign-in belongs to the user's own
  harness. `login` with `current` is allowed.
- Two names for one directory share one sign-in; `list` shows the directory, so this
  is visible. A child that is running when its sign-in changes may fail.
- A name is lower-case letters, digits, `-` and `_`. An unknown profile refuses the
  child and names the `add` command. A harness without `home_env` has only `current`.
- Harness and profile are shown together, for example `claude-code/work`: in the
  menu, in the child's label on every permission prompt, in the record and in the
  trace.

Only `home_env` moves a profile, never `HOME`: a changed `HOME` hides the macOS
keychain. The variable gets the path as it was written, since the keychain entry is
named after it; the sandbox policy uses the resolved one.

### 4.5 The ACP backend

`subagents/backends/acp.py`, using the official SDK. The SDK is the optional
extra `ziro-core[harness]`, imported inside the function; without it the refusal
says what to install.

1. Start the program in its own process group with `core/proctree.track`, in
   the workspace. Its stderr goes to a file of at most 64 KB in the scratch
   directory; the last lines are used in an error.
2. `initialize` with no client capabilities: no `fs`, no `terminal`. The
   harness uses the disk, inside the sandbox. A protocol version other than 1
   is refused. 60 s limit.
3. If it answers "authentication required", the run ends with `<harness>/<profile> is
   not signed in. Run: ziro harness profile login <harness> <profile>`. A child never
   starts a login.
4. `session/new` with the workspace and no MCP servers.
5. `session/prompt`. `agent_message_chunk` text is collected; the text after the
   last tool call is the result. Tool titles become progress lines.
6. On exit: `session/cancel` if a prompt is running, close stdin, wait 5 s, ask it to
   end, then kill the tree and every descendant noted before, also those in a
   session of their own. Session end waits for this.

| Stop reason | Child result |
| --- | --- |
| `end_turn` | `completed` |
| `max_tokens` | `completed`, with a note that the text may be cut |
| `max_turn_requests` | `recursion` |
| `refusal` | `error`, with the harness's text |
| `cancelled` not asked for by ziro | `error` |

**Permission requests.** Each `session/request_permission` becomes a
`tool_permission` request in the user's queue, labelled with the child, showing
the title, kind and redacted input, with two options:

- `allow` selects the harness's `allow_once` option; `deny` its `reject_once`.
- If the harness offers no `allow_once`, the answer is always a rejection.
  Ziro never selects `allow_always`: that would let the harness remember a
  decision ziro cannot see.
- `max_child_requests` applies. Over the cap, on a cancelled run or on any
  error, the answer is `cancelled`.
- No grant is stored in ziro.

All text from the harness (titles, messages, errors) is untrusted: control
characters are stripped before display, and the result reaches the parent as an
ordinary tool result, with the same caps and guards as today.

### 4.6 Sandbox and environment

- **Whose settings.** The spawning parent's `ShellConfig`, carried on
  `SpawnContext`. The child's own profile would give library defaults and lose
  the user's denies. A context without one is refused.
- **Policy.** `build_policy` (`sandbox/policy.py:120`) with a `SandboxConfig`
  made from the parent's: its `deny_read` and `deny_write` are kept and the
  harness's `deny_write` added; the network is an allowlist of the harness's
  `allowed_domains` only; the extra write roots are its `state_dirs` only. Ziro's
  own config, `.git/hooks`, `.git/config` and secret files stay protected. Domains
  match hosts, not accounts: a harness could still send workspace content to
  its own provider, which is what running it means.
- **State directories are the way out of the sandbox.** They are writable, and
  the user's own harness reads them later without a sandbox. The built-in policy
  protects `.claude` only in the workspace (`sandbox/policy.py:155-161`). So each
  preset names the narrowest directories that work, and its `deny_write` covers
  everything there that can run code or steer the harness: settings, hooks,
  plugins, skills, commands, agents, MCP servers and instruction files. It also
  covers that harness's workspace config (`.codex`, `.gemini`, `.opencode`,
  `.mcp.json`). A harness that cannot run with its config read-only gets no preset. A single file outside
  the state directories, such as `~/.claude.json`, is never added as a root.
- **Which profile.** `{home}` is the directory of the chosen profile (4.4). With a
  named one, ziro sets `home_env`, and the policy opens exactly that path, supplied by
  code, also when it lies under the user root. The directories of the harness's other
  profiles and of `current` join `deny_read`, except one that is the same directory, so one account's sign-in does not reach
  the other. With `current`, ziro passes `home_env` on only if the user had set it.
  Every profile directory must pass the checks for state directories.
- **What a directory of the user's costs.** With `current` or `--home`, the user's own
  harness may read that directory later, so a file the deny list misses matters there.
  It does not in a directory that ziro made. The docs say so. If a harness cannot run
  on `current` under these rules, the refusal says to add a profile.
- **Denied paths exist before the start.** Ziro creates the absent ones, empty, and
  refuses to start if one is a symlink. For an absent path `srt` makes a temporary
  stub, and when one of two overlapping sandboxes exits, the other one loses its
  protection.
- **Backends.** Only one with `applies_policy` true (`sandbox/models.py:63`) is
  accepted. The `template` launcher ignores the policy, so it is refused: `The
  configured sandbox launcher does not enforce a policy. Set shell.sandbox.backend
  to srt to run harness children.`
- **Windows** has no backend, so with `require_sandbox: true` a harness child is
  always refused there.
- **`require_sandbox: false`** runs on the host. The doctor reports it as a
  warning, and every start logs it.
- **Nested sandboxes.** Some harnesses sandbox their own commands. Whether that
  works inside `srt` is unknown. Plan Task 1 finds out before anything else is
  built.
- **Environment.** `allowed_env()` plus the names in `env_passthrough`. No
  provider key passes unless named. Harnesses normally use their own login in a
  state directory. A key saved in ziro's encrypted store is not exported to the
  environment, so naming it passes nothing: only an exported variable is copied.

### 4.7 Records, cost and tracing

- The spawn record stores `harness` as the provider and `<id>/<profile>` as the
  model, plus a `harness_child` flag. After a crash the record ends as an error:
  `This subagent ran on an external harness, so its run was not continued.` It
  is never started again, because its work may be half done.
- Cost comes from `usage_update` when sent. Token counts are an unstable ACP
  field, used when present. Both go to the record and the trace, not to the
  parent.
- One Langfuse span per run through the existing callbacks, with the harness id,
  stop reason, tokens and cost.
- `read_subagent` on a running child adds the latest progress line. The
  transcript is stored where other children's are.

### 4.8 Another ziro as a child

**Not supported in this feature.** [#299](https://github.com/hRupanjan/ziro/issues/299) tracks it (owner decision,
2026-12-26). F57 ships `--home`, `ziro homes` and one encrypted store per home,
but three things are missing. `ziro-acp` cannot name a home. The sandbox hides the parent's home, and `<workspace>/.ziro`, where a
project keeps its data, is not writable. And nothing limits depth across
processes.

### 4.9 Tests

A fake ACP agent (a small script on the SDK) replaces the real harnesses.

- Every existing subagent test passes unmodified.
- The seven checks of 4.3, each refused before a process starts.
- An untrusted project can neither define, enable nor unsandbox a harness.
- Result text, progress, transcript, stop reasons, stop-hook continuation.
- Permission: allow, deny, no `allow_once` offered, over the cap, killed while
  waiting. Nothing is ever approved without a human answer.
- Kill, turn cancel, a timeout that cancels, parent exit, and an agent that
  ignores `session/cancel` and starts a grandchild: no process left. An
  interactive foreground timeout returns a handle and the child runs on.
- Under `srt`: every path in each preset's `deny_write` is unwritable, both when
  it exists and when it does not, and the parent's own denies still hold.
- `steer_subagent` and `spawn_teammate` refuse a harness child.
- A provider key in ziro's environment is not in the child's.
- Profiles: two agent files on one harness use two directories, neither can read the
  other, and `current` follows the user's own variable.
- Signing in, with a fake program: it gets the terminal and the right directory, ziro
  opens no file in there, and an exported key does not make a profile signed in.
- Broken agents: exits at once, never answers, prints garbage, sends a 50 MB
  message, wrong protocol version.
- Under `srt` on Linux: a write outside the roots fails and the workspace write
  succeeds.
- One live run per installed harness, by hand, recorded in the PR.

## 5. Risks

- **The ceiling stops at the process boundary.** Inside, only the sandbox holds.
  Rights, sandbox and default off are three separate layers for that reason.
- **Prompt injection.** A harness child reads the repository and its reply goes
  to the parent. This is true of any child, but this one has shell and write.
- **A deny list can miss a file.** A new harness version may read code from a
  path the preset does not list. Narrow state directories limit this; the live
  check repeats per preset update.
- **Cost.** A harness may start agents of its own. Ziro counts it as one spawn
  and can only report the cost it is told.
- **Edits in one workspace.** Parent and harness can change the same file. The
  tool description says to give it separate files or wait for it.
- **Version drift.** Presets name programs, not versions.

## 6. Decisions for the owner

| # | Decision | Recommended default |
| --- | --- | --- |
| 1 | Keep the graph path outside `ChildBackend`? | Yes (approach A) |
| 2 | Harness permission requests when the parent's shell and writes are already ungated | Still ask the human; add an auto-allow setting only if it proves noisy |
| 3 | Queue jobs and `-p` | Refused in the first version, with no setting |
| 4 | `require_sandbox` default | `true`, which leaves Windows out until it has a backend |
| 5 | Headless CLI fallback from the issue | Skip; all four have ACP |
| 6 | A trusted project may define `harnesses` | Yes, as it may already define hooks |
| 7 | If Task 1 shows a harness cannot run inside `srt` | Ship the others; document that one as `require_sandbox: false` only |
| 8 | Another ziro as a child | **Decided 2026-12-26:** not here; [#299](https://github.com/hRupanjan/ziro/issues/299) |
| 9 | Which settings and sign-in does a harness use? | **Decided 2026-12-26:** the user's current ones or a named profile; any number per harness. Modelled on T3 Code: the harness's own program signs in (4.4) |
