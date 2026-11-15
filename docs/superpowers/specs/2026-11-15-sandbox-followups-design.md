# Sandbox after phase 1: the remaining stages of F53: design outline

Status: planned ahead on 2026-11-15; not approved for build. Each stage gets
its own review and implementation plan when it is scheduled.
Issue: [#202](https://github.com/hRupanjan/ziro/issues/202).
Builds on: [2026-11-15-sandbox-phase1-srt-design.md](2026-11-15-sandbox-phase1-srt-design.md).

## 1. Purpose

Phase 1 sandboxes `run_shell` with `srt` on Linux and macOS. This document
records everything else #202 asks for, in the order it should be built, with
the decisions that can be made now and the questions that cannot. It exists so
phase 1 does not paint any of these into a corner.

## 2. Stages

| # | Stage | Depends on | Size | Gate before it ships |
|---|---|---|---|---|
| 1 | Other spawners under the sandbox | phase 1 | L | escape suite extended per surface |
| 2 | Install `srt` for the user | phase 1 | M | none |
| 3 | Usability: network prompt, badge, persistent session, plugin `bin/` | phase 1 | M | none |
| 4 | Windows through `srt` | phase 1 | M | escape suite on `windows-latest` |
| 5 | Remote sandbox backends | phase 1 | L | none (opt-in) |
| 6 | `auto` backend choice | 1, 4 | S | security review |
| 7 | Native Python backends | 6 | L per OS | escape suite per OS, security review |

Stages 1 to 5 are independent of each other. 2 and 3 are the cheapest and
remove the most friction, so they go first unless a user need reorders them.

## 3. Stage notes

### Stage 1: other spawners

**What:** MCP stdio servers (`tools/mcp_client.py`), Claude Code hook commands
(`hooks/cc.py`), LSP servers (`lsp/server.py`) and plugin installers
(`plugins/fetchers.py`, `plugins/node_deps.py`) run through
`SandboxBackend.wrap`.

**Decided now:**

- One policy per surface in the `sandbox:` section of `settings.yaml`, under a
  `surfaces:` key (`mcp`, `hooks`, `lsp`, `installers`), each inheriting the
  top-level policy and able to widen the network allowlist or read roots for
  itself. Phase 1's top-level keys stay the shell's policy, so no migration.
  The untrusted-layer rule from phase 1 covers `surfaces:` too.
- Each surface is off by default and turned on by name. An MCP server that
  needs `$HOME` or the network must keep working until the user opts in.
- Plugin installers are added to this stage. #202 lists them as running on the
  host but does not say to route them; they fetch and run third-party code, so
  leaving them out would be the largest remaining hole.

**Open:**

- LSP servers read the whole workspace and often write caches outside it
  (`~/.cache`). Which write roots does each known server need?
- Long-lived processes (MCP, LSP) hold one `srt` proxy each. Cost per process
  and at shutdown is unmeasured.
- Per-server overrides for MCP (a server-level `sandbox:` key) or surface-level
  only?

### Stage 2: install `srt`

**What:** a `sandbox` capability (`/capability add sandbox`) that installs
`srt` at the pinned version and checks the per-OS needs.

**Decided now:**

- Install into `<user root>/sandbox/node_modules` (`~/.ziro` or `$ZIRO_HOME`,
  the same place phase 1 keeps its settings files) with `npm install --prefix`,
  never globally, never under the data directory (which can be inside the
  workspace) and never into a write root. Phase 1 already read-denies the user
  root, and `available()` already refuses an `srt` inside a write root. The
  read deny needs one exception so the sandboxed process can still execute
  `srt`'s own files; check that when this stage is planned.
- The capability does not install Node, `bubblewrap`, `socat` or `ripgrep`. It
  prints the command for the user's package manager.

**Open:** the capability model is built around pip extras
(`extras`, `probe_imports`). It needs an npm-shaped install step; decide
whether that is a general `Capability` field or special to this one.

### Stage 3: usability

- **Network prompt.** A blocked host surfaces as an `ask` through the existing
  approval queue: allow once, for the thread, or always (written to
  `allowed_domains`). `srt` supports this without a restart: `--control-fd`
  takes a full config per line and the proxy applies new network lists on the
  next connection. Filesystem rules cannot change this way.
  **Open:** how ziro learns of the block in time to ask (parse
  `<sandbox_violations>`, or run `srt` as a library-side proxy with a decider).
- **TUI badge.** The footer shows `sandbox: srt` or `sandbox: off`, fed from
  the store like the other footer items. Hidden when the shell is disabled.
- **Persistent bash session under `srt`.** Wrap the long-lived `bash -li`
  itself, so `cd` and virtualenvs survive across calls in sandbox mode.
- **Plugin `bin/` paths under `srt`.** Host paths exist inside `srt`, so the
  phase 1 restriction can be lifted for this backend only (not for `template`,
  where a container hides them).
- **Credential masking.** `srt`'s `credentials` block can withhold or mask
  environment variables and files, with the proxy substituting real values on
  the way out. Evaluate together with F57 (secret store).

### Stage 4: Windows

**What:** enable the `srt` backend on Windows behind
`sandbox.windows_alpha: true`.

**Known now:** `srt`'s Windows mode is alpha. It needs a one-time
`srt windows-install` (machine-wide, elevated), uses a dedicated sandbox user,
a restricted token and firewall filters, and breaks Schannel TLS clients
(PowerShell `Invoke-WebRequest`, NuGet, winget, cargo). Bash-parity mode runs
Git Bash, which must work under the restricted token.

**Open:** whether to wait for `srt` to leave alpha or ship WSL2 as the
documented Windows path first.

### Stage 5: remote sandbox backends

**What:** a second backend kind that runs the command elsewhere, modelled on
LangChain DeepAgents (checked 2026-11-15, `deepagents` 0.7.38): a provider
implements `execute(command, timeout) -> (output, exit_code, truncated)`,
`upload_files` and `download_files`, and is created per thread by
`get_or_create(sandbox_id)` and removed by `delete(sandbox_id)`.

**Decided now:**

- It is a separate protocol (`ExecBackend`), not a `SandboxBackend`: there is
  no argv to wrap. `sandbox/select.py` returns one or the other and
  `run_shell` branches once.
- Providers live outside `ziro-core` (entry points), as DeepAgents does with
  Modal, Daytona, Runloop and Vercel.
- When the backend cannot execute, the tool is not offered to the model (the
  DeepAgents rule), in place of failing at call time.

**Open:**

- Getting the workspace into the sandbox. DeepAgents does not sync the local
  repo. Options: a git clone inside the sandbox, an upload of tracked files, or
  refusing local workspaces.
- The file tools (`read_file`, `edit_file`) operate on the host today. With a
  remote backend they must operate in the sandbox, or the two views diverge.
  This is the larger half of the work.

### Stage 6: `auto`

**What:** `backend: auto` picks the strongest available backend and says which
one in the doctor output and the footer.

**Decided now:**

- `auto` never resolves to "no sandbox". If nothing is available the result is
  the phase 1 fail-closed error.
- Order: native backend (stage 7, once it exists) over `srt` over `template`.
- A backend is eligible for `auto` only after a security review of that
  backend is recorded in `docs/`. Until one is, `auto` is a config error.

### Stage 7: native Python backends

**What:** replace `srt` per OS, removing Node from the sandbox path.

- Linux: `bwrap` plus a seccomp filter. Follow Codex, not Landlock alone
  (Landlock cannot isolate Unix sockets).
- macOS: a generated Seatbelt profile run through `sandbox-exec`. The deny list
  must cover `.git/hooks` and `.git/config` (the Cursor "Beltdown2" escape went
  through a workspace `.git/` path).
- Windows: sandbox users, restricted tokens and firewall rules (Codex's
  `elevated` design), with WSL2 as the fallback.
- A Python port of the domain-allowlist proxy, including the resolved-address
  check against DNS rebinding.

**Decided now:** a native backend replaces `srt` for an OS only after it passes
the same escape suite phase 1 introduces, on that OS, in CI.

**Open:** whether the proxy is worth porting at all, or whether `srt proxy`
(the standalone proxy mode) stays as the one Node piece.

## 4. What phase 1 must not do

These keep the stages above cheap:

- Put backend names in `shell.py`. All selection stays in `sandbox/select.py`.
- Put shell-only assumptions (`bash -lc`) inside `SandboxBackend.wrap`. It
  wraps any argv.
- Use top-level `sandbox:` keys that would clash with `surfaces:`.
- Keep settings files or, later, the `srt` install anywhere but the user root.
- Skip the escape suite on a platform silently. A skipped suite in the CI job
  is a failure.

## 5. Calls I made (not decided by the user)

- The stage order, and that stages 1 to 5 are independent.
- Plugin installers join stage 1.
- `srt` is installed under the user root, not globally.
- Remote backends are a separate protocol with out-of-tree providers.
- `auto` requires a recorded security review per backend.
