# Sandbox after phase 1: remaining stages (F53)

Status: draft for approval (2026-12-25). Replaces the outline of 2026-11-15 in this file. Stages 1 to 3 are
ready to build once approved; stages 4 to 7 stay behind a gate.
Issue: [#202](https://github.com/hRupanjan/ziro/issues/202).
Builds on: [2026-11-15-sandbox-phase1-srt-design.md](2026-11-15-sandbox-phase1-srt-design.md), shipped in #284.
Plans: [stages 2 and 3](../plans/2026-12-25-f53-stage2-3-install-usability.md),
[stage 1](../plans/2026-12-25-f53-stage1-other-spawners.md),
[stages 4 to 7](../plans/2026-12-25-f53-later-stages.md).

Paths below are under `packages/ziro-core/src/ziro/` unless they start with `packages/`, `tests/` or `docs/`.
"Measured" means run on 2026-12-25 with `srt` 0.0.83 and Node 24 on one Linux machine. That machine refuses
nested user namespaces, so the measurements ran with `srt`'s seccomp helper switched off
(`allowAllUnixSockets: true`). They show behaviour and cost, not containment. Containment is proved only by the
escape suite in CI.

## 1. Goal

Phase 1 puts `run_shell` and plugin monitors in an OS sandbox on Linux and macOS. Four things are still missing:
a simple install, a usable day-to-day experience, cover for the other programs ziro starts, and other platforms.

## 2. Requirements

- **R1** One command installs a pinned, integrity-checked `srt` for the user, with nothing installed globally.
- **R2** In an interactive session, a command that reaches an unlisted host asks the user while the connection
  waits. With nobody to ask, it is refused.
- **R3** The footer always tells the truth about whether shell commands are sandboxed.
- **R4** The persistent shell session and plugin `bin/` directories work under `srt`.
- **R5** MCP stdio servers, hook commands, LSP servers and plugin installers can each run under the sandbox,
  switched on by surface name and off by default.
- **R6** A surface that is on and cannot be sandboxed does not start. It never falls back to the host.
- **R7** An untrusted project cannot switch a surface off, widen it, or answer a network prompt.
- **R8** Windows, remote execution, `auto` and native backends each have a written entry gate.

**Non-goals:** sandboxing ziro's own process; inspecting traffic to allowed domains; credential masking
(section 6.6); sandboxing in-process file tools; `http` hooks and remote MCP servers, which start no process.

**What would make this a failure (anti-goals):**

- A sandboxed command can approve its own network request.
- A user believes a surface is sandboxed when it is not.
- Turning on one surface silently breaks a server, with no message saying why.
- `srt` becomes a requirement for people who do not use the sandbox.

## 3. What exists today

| Fact | Where |
|---|---|
| `SandboxPolicy`, `Availability`, `Wrapped`, `SandboxBackend` (async `ready`, sync `wrap`, `applies_policy`) | `sandbox/models.py` |
| One policy builder and one `srt` settings renderer, stored by content hash | `sandbox/policy.py` |
| All backend selection | `sandbox/select.py` |
| The one shell branch that calls `ready` and `wrap` | `tools/shell.py:1022-1069` |
| `srt` is looked up with `shutil.which` in four places | `sandbox/select.py`, `sandbox/backends/srt.py` |
| Persistent session runs in host mode only | `tools/shell.py:1342-1347` |
| Plugin `bin/` and `NODE_PATH` skipped in sandbox mode | `tools/shell.py:1149`, `:1159`, `:1315`; `plugins/monitors.py:1316` |
| `sandbox` dropped whole from an untrusted project layer | `core/trust.py:48` |
| Escape suite, required in CI on Ubuntu and macOS | `tests/sandbox/`, `.github/workflows/tests.yml:115` |

Unsandboxed spawn points: MCP `_build_connection` (`tools/mcp_client.py:271`) and its headers helper (`:233`), hooks `run_bounded`
(`hooks/cc.py:865`, called from there and from `hooks/callables.py:101`), LSP `_spawn` (`lsp/server.py:194`), installers `_run_bounded` (`plugins/fetchers.py:337`)
and `_run_manager` (`plugins/node_deps.py:738`).

### Corrections to the outline and to #202

- **Install location.** The outline chose `<user root>/sandbox/node_modules`. `sandbox/` is read-denied, and `srt`
  then fails with `apply-seccomp: No such file or directory` (measured). A sibling directory works. Section 5.
- **Blocked hosts.** The outline expected a `<sandbox_violations>` block. A blocked request produced only the
  tool's own error (`curl: (7) CONNECT tunnel failed, response 403`). There is nothing reliable to parse.
- **Installers.** The outline calls both installers third-party code. npm and bun already run with
  `--ignore-scripts` (`plugins/node_deps.py:127`, `plugins/fetchers.py:1153`). The ones that execute foreign code
  are the command source (`plugins/fetchers.py:1204`) and the headers helper (`:1232`).
- **Monitors** are not a remaining spawner. Phase 1 covers them.
- **User root.** It is not wholly read-denied. `versions`, `bin`, `skills` and `plugins` stay readable.
- #202 names a config loader in `core/config.py` and settings files in scratch. The shipped code uses
  `core/agent_profiles.py:636` and `<user root>/sandbox/`.

## 4. Stages and order

| # | Stage | Size | Gate |
|---|---|---|---|
| 2 | Install `srt` for the user | M | none |
| 3 | Network prompt, badge, persistent session, plugin `bin/` | M | none |
| 1 | Other spawners | L | escape suite extended per surface |
| 4 | Windows | M | section 8.1 |
| 5 | Remote execution | L | section 8.2 |
| 6 | `auto` | S | section 8.3 |
| 7 | Native backends | L per OS | section 8.4 |

The outline's numbers are kept so that old references still work. Stages 2 and 3 go first: stage 1 needs the
shared `srt` lookup from stage 2.

## 5. Stage 2: install

| Approach | For | Against |
|---|---|---|
| A. Print `npm install -g` (today) | no code | global, unpinned dependencies, easy to get wrong |
| **B. Bundled `package.json` and lockfile, `npm ci --ignore-scripts` into the user root. Chosen** | pinned, hash-checked, private, 19 MB, 2 to 4 s (measured) | needs npm, as `srt` needs Node anyway |
| C. Ship `node_modules` in the wheel | works offline | 19 MB for everyone, per-platform helper binaries |

- Target: `<user root>/srt/<version>/`. Install into a temporary sibling, check `srt --version`, then rename, so
  a half-finished install is never used. `srt` joins `USER_ROOT_READABLE`. It stays outside every write root.
- **One lookup, `find_srt()`**, used by every caller: the private copy at the tested version first, then `PATH`.
- **`/capability add sandbox`**. The capability model is pip-shaped, so `Capability` gains one optional field,
  `npm: NpmInstall | None`, and `Step.kind` gains `npm`. A general plugin mechanism is not needed for one user.
- ziro does not install Node, `bubblewrap`, `socat` or `ripgrep`. It prints the command to run.
- `shell.mode: sandbox` is written **only when a real sandboxed command has worked** under this agent's policy, and the live
  shell tool is replaced at once. Otherwise every shell command
  would fail closed right after an apparently successful install. `/capability remove sandbox` sets
  `mode: host` and says in words that commands now run on the host. It leaves the files in place.
- **Both report the mode that is really in effect.** A `shell:` section in the same layer's `settings.yaml` hides the split file
  the capability writes (`core/agent_profiles.py:361-371`), and an untrusted project's `mode: host` is dropped. After writing, the
  capability reads the merged value again. On a mismatch it undoes its write and fails, naming the file that decides.

## 6. Stage 3: usability

### 6.1 Network prompt

| Approach | Result |
|---|---|
| Parse the output for a block | nothing reliable to parse, and the request has already failed |
| `srt --control-fd` | works (measured): a full new config lets the *next* request through. The first one has failed |
| `srt proxy` with an external decider | possible, but ziro would rebuild the bridge that `srt` already owns |
| **A small Node shim over `srt`'s library callback. Chosen** | works (measured): the connection waited 3 s for an answer, then returned 200 |

The shim (`sandbox/shim/ask.mjs`, about 60 lines) loads the settings file, starts the command through `srt`'s
library, and writes one JSON line per question to an inherited file descriptor. It reads one line per answer from
a second one. Measured: the shim accepts the settings shape phase 1 writes, keeps the exit code, and Node does not
pass the extra descriptors to the sandboxed command. A later review showed that this holds only for low descriptor numbers:
with many files open the command did receive them, and could answer for itself through `/proc/self/fd`. So the shim puts
`/dev/null` into both slots when it starts the command, as `srt` does for its own control descriptor. CI holds this with a test.
The shim that runs is a copy under the user root, never the one in the package, which may lie in a writable project.

- Asked only when all are true: `network: allowlist`, an interactive foreground `run_shell`, and the **private**
  `srt` at the tested version (the library interface is less stable than the command line). `network: off` never asks.
- Questions go through `arequest_permission`, so they use the F45 approval queue, and a child's question names
  the child. Options: allow once, allow for this thread, always, deny.
- Answers last for one command unless the user picks more, also in a persistent session. Between commands every question is refused.
- "Always" is offered only for a host name that `srt` accepts in its settings.
- Default is deny: no consumer, no answer in 60 s, end of turn, malformed line, or a dead shim.
- One question per host at a time; a second connection to the same host shares the answer. At most 10 questions per command.
- The command's timeout pauses while a question is open. Otherwise two unanswered questions would use up the default 120 s.
- A command that detaches loses its prompt: ziro closes the channel, and later requests to unlisted hosts are refused.
- The prompt says what the grant covers: "Allow example.com for this thread only." Today both front ends print "Allow every call of
  this tool for this session, all agents" for any such request, which would be false here.
- "Always" adds the host to `allowed_domains` in the **user's** layer, never the project's. It goes into the user's
  agent `settings.yaml` when that has a `sandbox:` section, because the split file is ignored then, and into
  `<user root>/agents/<id>/sandbox_policy.yaml` otherwise. Lists replace each other on merge, so the new list starts from the
  bundled and user layers. A project's hosts are never copied, or they would become allowed in every project. The host is also
  allowed for the current thread at once. If a trusted project's own list replaces the user's, the message says that the
  grant lasts only for the thread there.
- The prompt shows the exact host and port as ASCII (`xn--` stays visible), since the command chose the text.

### 6.2 Badge
The footer shows `sandbox: srt`, `sandbox: template` or `sandbox: off`, and nothing when shell is disabled. It reads
`describe(shell_cfg)`, the same source as `system_info`.

### 6.3 Persistent session
The long-lived bash is wrapped once. `cd` and exports survive between commands (measured). The session restarts
when the policy hash changes, and says so in the tool output, because `cd` and exports are lost.

### 6.4 Plugin `bin/`
Allowed under `srt`, where host paths exist. Still skipped for `template`, whose container hides them.

### 6.5 What the user sees when a command is refused
The tool result keeps the program's own error and adds one line: `[sandbox: network access to <host> was denied]`.

### 6.6 Credential masking
Deferred. F57's `secrets:` grants (#293) already keep undeclared secrets out of a child's environment, except an MCP server
with `inherit_env: true`, which gets the whole environment. `srt`'s
masking would put real values into its proxy, which is a second secret path to review. Revisit on demand.

## 7. Stage 1: other spawners

| Approach | For | Against |
|---|---|---|
| A. One switch for everything | simple | one server that needs the network forces everything off |
| **B. One policy per surface, with extra grants per MCP server. Chosen** | adopt one at a time | more keys |
| C. A full policy per program | exact | nobody maintains it |

```yaml
sandbox:
  network: off
  surfaces:
    mcp:
      enabled: true
      servers:
        github: { network: allowlist, allowed_domains: [api.github.com] }
    hooks: { enabled: false }
```

- A surface inherits the top-level policy. It may set `network`, `allowed_domains`, `extra_write_roots` and
  `allow_read`. `mcp.servers.<name>` may set the same four for one server. This settles the outline's question:
  **both levels, for MCP only**, because MCP servers differ far more than the others do.
- Surfaces need `srt`. `backend: template` with a surface on is an error: a template launcher is written for a shell.
- Surfaces work with `shell.mode: host`. They are separate decisions.
- One function, `wrap_spawn`, is called at every spawn point in section 3. Hooks and installers are synchronous, so the
  check inside `ready()` gets a synchronous form that `ready()` itself uses.
- An unavailable sandbox stops that server, hook or install with the reason. An `on_failure` rule for hooks applies
  as for any failed hook: a hook that could not run is never counted as "allowed".

**F57 rule (#293).** The spawner first builds the environment, grants included, then calls `wrap_spawn`. The
sandbox neither adds nor removes secrets, and no secret reaches a settings file or a command line. A granted secret
is still readable by the server and can be sent to any domain it is allowed to reach. The docs say so.

**Per surface:**

| Surface | Extra access it needs | Decision |
|---|---|---|
| MCP | its own caches (npx, uvx) | a private cache directory per server |
| Hooks | plugin root (already readable), `CLAUDE_PLUGIN_DATA` | that one plugin's data directory becomes writable and readable |
| LSP | caches under `~/.cache`; a plugin's server also its data directory | that directory as for hooks; point `XDG_CACHE_HOME` at a private directory instead of guessing per server; anything else through `extra_write_roots` |
| Installers | the staging directory, the registry | write access to staging only, **not** the workspace |

Private caches live in `<scratch root>/surfaces/<surface>/<name>/`. `CLAUDE_PLUGIN_DATA` is under the user root, where
`policy_refusal` refuses any write root, and so are the installers' staging directories
(`plugins/installer.py:620`). The exception is exact: resolved paths strictly below `<user root>/plugins/`, supplied by
code and never by config. A config entry there is still refused. A project-scope install stages in
`<project>/.ziro/plugins/` instead (`plugins/installer.py:153-160`), where only the one temporary install directory of
that run becomes writable. The rest of `.ziro` stays unwritable.

An npm or bun install needs its registry. Code adds the one registry host ziro already passes to the package manager. No
other host is added.

`git clone` and `git ls-remote` stay on the host (`plugins/fetchers.py:668`). They run no fetched code, and they
need the user's SSH keys and credential helpers, which the sandbox denies.

**Cost (measured).** Starting a wrapped process takes 0.6 to 0.9 s. A long-lived one costs about 90 MB for `srt`
and its bridge. Standard input and output stay byte-exact, so MCP and LSP framing survive. Ending the process group ended everything.
A hook on every tool call would therefore feel slow: the docs and the doctor say so when `hooks` is on.

### Protects, and does not

| Protects | Does not |
|---|---|
| Credentials and ziro state from a rogue server, hook or language server | Secrets the user granted to it |
| `.git/hooks`, `.ziro`, `.claude` from being planted | Workspace files, which stay writable |
| Unlisted hosts | Data sent to a listed host |
| | Remote MCP servers, `http` hooks, `git` |

`SRT_GAPS` says "MCP servers, hooks and LSP servers run on the host". It becomes a function of the config, so
the doctor lists only the surfaces that are really on the host.

## 8. Later stages and their gates

### 8.1 Windows
**Gate:** `srt`'s Windows mode leaves alpha, a trial runs one Git Bash command on `windows-latest`, and the documented bypasses are
fixed or accepted by name. Before it ships, the escape suite passes there.
**Recommendation: document WSL2 as the Windows path now.** The alpha needs an elevated, machine-wide install, can
make most of the user profile readable, breaks Schannel clients, and documents ways around its own network fence.
`sandbox.windows: true` is the planned opt-in.

### 8.2 Remote execution
**Gate:** a user with a named provider and use case. `ExecBackend` is a separate protocol (`execute`,
`upload_files`, `download_files`, `get_or_create`, `delete`), with providers outside this repo found by entry point.
Two former open points now have a recommended answer: the workspace travels **by git** (a clone plus a patch
back that the user reviews; the sandbox is kept until then), and the file tools **must** act remotely, or are not offered.

### 8.3 `auto`
**Gate:** at least two backends usable on one OS, and one recorded security review in `docs/security/` per eligible backend. Until then `auto` is a config
error. A review covers one backend, version and OS. It never resolves to "no sandbox", nor to `template`, which applies no policy. Order: native, `srt`.

### 8.4 Native backends
**Gate:** the same escape suite passes on that OS in CI, plus a review. Linux: `bwrap` with seccomp. macOS: a
Seatbelt profile. **Network `off` only at first.** `srt proxy` was the plan for `allowlist`, but it handles HTTPS only by
decrypting it, and needs a decider and a namespace bridge of its own. Porting a proxy means owning DNS rebinding defence.

## 9. Tests

- Unit tests use the fake toolchain in `tests/srt_support.py` and run everywhere.
- The escape suite gains one class per surface and one for the shim. Each has a case that works, so that a
  sandbox that blocks everything does not pass.
- Most important cases: a command cannot write to the answer descriptor; a surface that is on never spawns on the
  host; a hook can write its own plugin's data and not another's; a secret value appears in no settings file or argv.
- Footer snapshots are regenerated on Linux.

## 10. Risks

| Risk | Answer |
|---|---|
| `srt` changes its library interface | shim runs only with the pinned private copy; `PATH` copies get no prompt |
| A prompt trains users to click allow | one question per host, thread scope offered, never asked for `off` |
| `npx` servers fail offline in the sandbox | the error names the surface and the key to set |
| Startup cost with several servers | off by default, cost in the docs |

## 11. Decisions for the owner

| # | Decision | Recommended |
|---|---|---|
| D1 | Install `srt` privately with a bundled lockfile | yes, in `<user root>/srt/<version>` |
| D2 | Network prompt through a Node shim we own | yes; fall back to plain refusal without the private copy |
| D3 | Where "always" is stored | the user's layer only |
| D4 | Per-server MCP grants as well as the surface | yes, MCP only |
| D5 | Leave `git` on the host | yes, documented |
| D6 | All surfaces off by default | yes; review after one release |
| D7 | Windows | WSL2 documented now, native after alpha |
| D8 | Credential masking | not now |
| D9 | Build order | stages 2 and 3, then 1 |

## 12. Left to the builder
Wording of messages, the shim's internal layout, and file names inside `tests/sandbox/`.
