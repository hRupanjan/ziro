# Sandbox phase 1: backend interface and `srt` for `run_shell` (F53): design

Status: scope approved in conversation 2026-11-15; revised after an
independent builder review the same day; revised again 2026-11-16 after review of the implementation plan (section 12
replaces the points it names).
Issue: [#202](https://github.com/hRupanjan/ziro/issues/202) (F53, wave 17).
Later stages: [2026-11-15-sandbox-followups-design.md](2026-11-15-sandbox-followups-design.md).
Related: F54 [#192](https://github.com/hRupanjan/ziro/issues/192)
(`system_info` has a `sandbox` placeholder), F57
[#196](https://github.com/hRupanjan/ziro/issues/196) (secret store), F46
[#205](https://github.com/hRupanjan/ziro/issues/205) and F50
[#206](https://github.com/hRupanjan/ziro/issues/206) (both wait on a sandbox).

## 1. Goal

A user sets `shell.mode: sandbox` in `settings.yaml` and, on Linux or macOS,
every `run_shell` command runs inside a real filesystem and network boundary,
with no hand-written launcher and no Docker.

### Requirements

1. A `SandboxBackend` interface and a `SandboxPolicy` value, in a new
   `ziro/sandbox/` package.
2. An `srt` backend (Anthropic's `@anthropic-ai/sandbox-runtime`) for Linux and
   macOS.
3. Today's `sandbox_launcher` template kept as a `template` backend, with
   unchanged behaviour.
4. `run_shell`, background shells and plugin monitors all use the selected
   backend (they already share one spawn seam).
5. Fail closed: when the backend cannot run, the command does not run. It never
   falls back to the host.
6. The user can see which backend is active and what it does not cover.
7. An escape test suite that runs in CI on Linux and macOS.

### Non-goals (all in the follow-ups doc)

- MCP stdio servers, hook commands, LSP servers and plugin installers.
- Windows.
- Installing `srt` for the user.
- An `auto` backend choice.
- A network prompt ("allow this host?") and a TUI badge.
- Native Python backends and remote sandbox providers.

### What would make this a failure

- A command runs on the host while ziro reports it as sandboxed.
- The sandboxed process can change its own policy or the `srt` binary.
- Existing `mode: sandbox` configs with a launcher behave differently.

## 2. What exists today

- `ShellConfig` ([shell_models.py](../../../packages/ziro-core/src/ziro/tools/shell_models.py)):
  `mode: host | sandbox`; `sandbox_launcher` is required when the mode is
  `sandbox`. It is loaded from the `shell:` section of `settings.yaml`, read
  per layer with a deep merge by `AgentProfile._section`
  (`AgentProfile.load_shell_config`). Bundled agents ship that section.
- `_spawn_shell` in [shell.py](../../../packages/ziro-core/src/ziro/tools/shell.py)
  formats the launcher and runs `<launcher> bash -lc <command>`.
  `spawn_with_config` is the one seam for `run_shell` and plugin monitors. It
  takes a `ShellConfig` and nothing else about policy; monitors hold only that.
- Always on in either mode: the `ShellGate` deny list, `confine`, env
  scrubbing (`env_passthrough`), timeouts, process-tree kill, the audit log.
- Sandbox mode already turns off two things: the persistent bash session
  (falls back to one process per command) and plugin `bin/` paths.
- `effective_fs_deny_paths(cfg)` (`core/resources.py`) is the deny list the
  file tools enforce. Its entries (`SENSITIVE_DENY_DEFAULTS` in
  `fs/models.py`) are **name globs matched against any path component**:
  `.env`, `*.pem`, `*_policy.yaml`, `.git`, `.ziro`. They are not paths, and
  one list covers reads and writes. `srt` cannot take them as they are: on
  Linux its write rules accept literal paths only, and a blanket read deny of
  `.git` would break `git status`.
- The data directory (`resolve_data_dir`, `core/paths.py`) is `<repo>/data` in
  a dev checkout and `<workspace>/.ziro/data` in a project: both inside the
  workspace. Only the user root (`~/.ziro` or `$ZIRO_HOME`) is outside it.
- The shell audit log is written by a hook on `*run_shell`, not by `shell.py`.
- `system_info` returns `"sandbox": "none"` as a placeholder.

## 3. Approaches

| | Approach | Trade-off |
|---|---|---|
| A | **Wrap local commands with `srt` behind a backend interface.** | Solves Seatbelt, bubblewrap, seccomp and the domain proxy on day one. Adds Node 22 as a dependency of sandbox mode only; `srt` is beta. |
| B | Write native `bwrap` and Seatbelt backends in Python now. | No Node. But the network allowlist proxy and the seccomp filter must be written and security-reviewed before anything ships. |
| C | Send execution to a remote sandbox (the LangChain DeepAgents model: `execute` plus upload and download against Modal, Daytona and others). | Strong isolation, but it does not protect the user's own machine, which is where ziro runs. DeepAgents' local backend has no isolation at all. |

**Chosen: A**, as #202 decided on 2026-10-26. B is the planned replacement per
OS once it passes the same escape suite. C is kept open as a second backend
kind (follow-ups doc, stage 5); section 4.1 keeps the seam for it.

## 4. Design

### 4.1 Package `ziro/sandbox/`

```python
# models.py
class SandboxPolicy(BaseModel, frozen=True):
    write_roots: tuple[str, ...]       # absolute; workspace root and scratch
    deny_write: tuple[str, ...]        # inside the write roots
    deny_read: tuple[str, ...]
    network: Literal["off", "allowlist", "on"]
    allowed_domains: tuple[str, ...]

class Availability(NamedTuple):
    ok: bool
    reason: str                        # why not, in one line
    gaps: tuple[str, ...]              # what this backend does not cover

class Wrapped(NamedTuple):
    argv: list[str]
    env: dict[str, str]

class SandboxBackend(Protocol):
    name: str
    def available(self) -> Availability: ...
    def wrap(self, argv: list[str], policy: SandboxPolicy, *, root: Path,
             cwd: str | None, scratch: str, env: dict[str, str]) -> Wrapped: ...
```

- `backends/template.py`: today's launcher code, moved out of `_spawn_shell`
  with no change in behaviour.
- `backends/srt.py`: section 4.3.
- `select.py`: `resolve_backend(shell_cfg, sandbox_cfg) -> SandboxBackend`.
  This is the only place that chooses. A remote backend kind (one that runs the
  command elsewhere and returns output, with file upload and download) is
  added here later; `_spawn_shell` asks `select` and does not branch on backend
  names.

### 4.2 Config

A new `sandbox:` section in `settings.yaml`, next to `shell:`, read the same
way (`AgentProfile._section`, layered deep merge) into a `SandboxConfig`
model, with a JSON schema and config-doctor validation like the other
sections.

```yaml
sandbox:
  backend: null            # srt | template; null = template when
                           # shell.sandbox_launcher is set, else srt
  network: off             # off | allowlist | on
  allowed_domains: []      # e.g. pypi.org, files.pythonhosted.org,
                           #      registry.npmjs.org, github.com
  deny_read: []            # absolute paths or globs, added to the built-ins
  deny_write: []           # absolute or workspace-relative literal paths
  extra_write_roots: []    # absolute paths; rarely needed
```

- **Trust.** The `sandbox:` section of an untrusted project layer is ignored
  entirely (the `skip_untrusted` rule the `skills:` section already uses). A
  cloned repo cannot widen its own sandbox.
- **Reaching the spawn seam.** `AgentProfile.load_shell_config` attaches the
  resolved `SandboxConfig` to the `ShellConfig` it returns (a new
  `sandbox: SandboxConfig` field, excluded from the `shell:` schema).
  `spawn_with_config` keeps its signature, and monitors get the policy with
  the config they already hold.
- `shell.mode: sandbox` no longer requires `sandbox_launcher`; it is required
  only when the backend resolves to `template`.
- **With `template`**, the launcher alone decides the boundary. The other
  `sandbox:` keys are not applied; the doctor warns when any is set, and
  `system_info` reports `template (launcher-defined)` with no network claim.

The sandbox has its own built-in lists. It does not reuse the file tools' glob
list (section 2 says why). All are extend-only.

- **Write roots:** the workspace root and the thread's scratch directory.
  `TMPDIR` is set to `<scratch>/tmp` so tools that need temp files work.
- **Denied writes inside the workspace** (literal paths, resolved when the
  command is wrapped): `<root>/.git/hooks`, `<root>/.git/config`,
  `<root>/.git/modules` (a submodule's own hooks), `<root>/.github`,
  `<root>/.ziro`, `<root>/.claude` (settings, skills and plugin enablement that
  Ziro reads and acts on), and the data directory when it is inside a
  write root (the dev checkout's `<repo>/data`).
- **Denied reads, credentials outside the workspace:** `~/.ssh`, `~/.aws`,
  `~/.gnupg`, `~/.netrc`, `~/.kube`, `~/.docker/config.json`, `~/.config/gh`,
  and the user root (`~/.ziro` or `$ZIRO_HOME`).
- **Denied reads, secrets inside the workspace** (globs, which `srt` expands
  itself on both OSes): `<root>/**/.env`, `<root>/**/.env.*`,
  `<root>/**/*.pem`, `<root>/**/*.key`, `<root>/**/id_rsa*`,
  `<root>/**/id_ed25519*`.

Five limits follow from `srt`, and the doctor lists each:

1. `.git` stays readable, and writable except `hooks`, `config` and `modules`. Git needs
   that. `git remote add` and `git push -u` write `.git/config` and therefore
   fail in the sandbox.
2. Policy files outside `<root>/.ziro` (`*_policy.yaml`, `permissions.yaml`,
   `hooks.yaml` elsewhere in the tree) are not write-protected by the sandbox.
   `write_file` still refuses them; the shell gate and approvals are the
   control there.
3. On Linux a read-deny glob covers only files that exist when the command is
   wrapped. A `.env` created by an earlier command is covered from the next
   command on (the policy is rendered per command, section 4.3).
4. On Linux a write-deny glob is dropped by `srt` (bubblewrap binds concrete
   paths); macOS enforces it in the seatbelt profile. The built-in secret-file
   write denies therefore act on macOS, and on Linux the matching read deny's
   mask is what keeps an existing file.
5. On macOS, HTTPS clients that verify certificates through the system trust
   service (system `curl`, Go programs such as `gh`) fail certificate checks:
   `srt` blocks that service unless its weaker network isolation
   (`enableWeakerNetworkIsolation`, an exfiltration vector) is enabled, which
   Ziro does not do. There is no CA-bundle workaround: a bundle file on disk is
   readable but does not fix the check.

Reads elsewhere stay allowed. That is `srt`'s model and what build tools need.

### 4.3 The `srt` backend

- **Finding it.** `shutil.which("srt")` once per process. `available()` fails
  with a one-line reason when:
  - `srt` or `node` is missing, or Node is older than 22.12;
  - `srt --version` is older than the tested minimum (0.0.83 on 2026-11-13);
    a newer version passes and the doctor prints a "newer than tested" warning;
  - on Linux, `bwrap`, `socat` or `rg` is missing;
  - the `srt` path, or the user root that holds the settings files, resolves
    inside a write root (the agent could replace either);
  - the OS is Windows.
  The reason includes the fix, for example
  `npm install -g @anthropic-ai/sandbox-runtime` or the Ubuntu 24.04 AppArmor
  sysctl.
- **Live probe.** Static checks do not catch a kernel that refuses user
  namespaces. The first sandboxed command of a process first runs
  `srt --settings <file> -- true`; the result is cached. It is not run at
  startup, so start time is unchanged.
- **Settings file.** `SandboxPolicy` is rendered to `srt`'s JSON
  (`network.allowedDomains`, `filesystem.allowWrite`, `denyWrite`, `denyRead`)
  for each command and written to
  `<user root>/sandbox/<sha256 of content>.json` (written only when that file
  does not exist). The user root is `~/.ziro` or `$ZIRO_HOME`, never the data
  directory: the data directory can be inside the workspace. The user root is
  read-denied and checked to be outside every write root, so a sandboxed
  command can neither read nor replace its own policy. All paths in the file
  are absolute (`srt` resolves relative entries against the command's cwd).
  Write roots are literal entries (`{"path": ..., "literal": true}`), and so is
  a write deny that names one path. A write deny that is a pattern (the
  workspace's `.env`, `*.pem`, `*.key`, `id_rsa*` and `id_ed25519*`, which the
  read list denies too) is a plain string, the only spelling `srt` reads as a
  pattern: macOS enforces it; on Linux `srt` drops glob write patterns, where
  the read deny's mask is what keeps an existing file. Read denies are globs.
  - `network: off` renders an empty `allowedDomains`.
  - `network: on` is not expressible in `srt` (it is allow-only). The backend
    reports it as unavailable for that policy with the reason "srt cannot run
    with open network; use allowlist". It does not weaken the sandbox.
- **Command line.** `[srt, "--settings", file, "--", "bash", "-lc", command]`.
  The builder confirms the exact flag form against the pinned version in the
  first test.
- **Environment.** `env_passthrough` scrubbing happens before `wrap`, as today.
  `srt` adds its own proxy variables inside.
- **Output.** `srt` reports blocked actions in a `<sandbox_violations>` block
  on stderr. It is returned to the model with the command output, unchanged.

### 4.4 Changes outside the package

- `shell.py`: the `if cfg.mode == "sandbox"` branch in `_spawn_shell` becomes
  `wrapped = backend.wrap([...])` then one `create_subprocess_exec`.
- **Fail closed.** With `mode: sandbox`, a failed static check or probe makes
  `run_shell` return `Error: sandbox unavailable (<reason>). The command was
  not run.` It returns the same on every later call. Background shells and
  monitors refuse to start with the same text. Nothing is printed from the
  graph thread; a startup notice goes through the existing notices channel.
- **Persistent session and plugin `bin/` paths** stay off in sandbox mode, as
  today. Both could work under `srt` (host paths exist inside it); that is in
  the follow-ups doc.
- `system_info`: `sandbox` reports `none`, `srt (network: <mode>)`, or
  `template (launcher-defined)`.
- Shell audit log: each record gains `sandbox: <backend name> | null`. The
  audit is a hook, so it reads the name from the agent's `ShellConfig.sandbox`,
  the same value `shell.py` uses.
- Config doctor: one check that prints the resolved backend, `available()`'s
  reason, and its `gaps`. For `srt` the gaps are: reads outside the deny list
  are allowed; MCP servers, hooks and LSP servers run on the host; traffic to
  an allowed domain is not inspected; tools that ignore `HTTP(S)_PROXY`, and
  all UDP, have no network; nested sandboxes (rootless podman, Chromium) fail.

## 5. What this protects against, and what it does not

| Protects | Does not protect |
|---|---|
| Writes outside the workspace and scratch | Damage inside the workspace |
| Writes to `.git/hooks`, `.git/config`, `.ziro/`, policy and secret files | Reads of files not on the deny list |
| Reads of the listed credential directories | Anything started by MCP, hooks or LSP |
| Network to any host not on the allowlist | Data sent to an allowed host |
| | Kernel or `srt` bugs; `srt` is beta |

The permission gate, `ask` approvals and the deny list stay the first control.
The sandbox is a second one, not a replacement.

## 6. Tests

- **Unit (always run):** policy to settings JSON; backend resolution, including
  old configs with a launcher; every `available()` failure reason; fail-closed
  path returns the error and spawns nothing; `template` output is identical to
  today's for the existing launcher tests.
- **Escape suite** (`tests/sandbox/`, skipped with a reason when `srt` is not
  available), each through the real `run_shell`:
  - write to a file outside the workspace: fails;
  - write `.git/hooks/pre-commit`, `.git/config`, and a file under `.ziro/`:
    fails, including from a cwd in a subdirectory and from scratch;
  - read `<root>/.env` and a nested `sub/.env`: fails; overwrite `<root>/.env`:
    the host file is unchanged afterwards;
  - overwrite a settings file under the user root: fails;
  - read a key in a fake `~/.ssh`: fails;
  - `curl` to a host not on the allowlist: fails; to an allowed host: works
    (marked `network`);
  - `git status`, `python -c`, and `pytest` on a tiny project: pass;
  - a background shell and a plugin monitor are wrapped too.
- **CI:** a `sandbox` job in `.github/workflows/tests.yml` on `ubuntu-latest`
  and `macos-latest`. It installs Node 22, `srt` at the pinned version and, on
  Linux, `bubblewrap socat ripgrep`, sets
  `kernel.apparmor_restrict_unprivileged_userns=0` and unloads Ubuntu's
  `bwrap-userns-restrict` AppArmor profile (`apparmor_parser -R`), which
  otherwise strips the capabilities the nested user namespace `apply-seccomp`
  creates needs. The job fails if the suite is skipped.
- `uv run pytest` and `uv run mypy .` clean.

## 7. Build order

1. `ziro/sandbox/` models, `template` backend, `select`; move the launcher
   code. No behaviour change.
2. The `sandbox:` section: `SandboxConfig`, loader on `AgentProfile`, the
   untrusted-layer rule, schema, doctor validation, bundled default.
3. `srt` backend: availability, settings rendering, wrap.
4. Fail-closed path, `system_info`, audit field, doctor check.
5. Escape suite and the CI job.
6. Docs: `docs/audit-log.md` sandbox section, AGENTS.md map entry, README
   safety section, the `configuring-ziro-agents` skill.

## 8. Risks

- **`srt` config format changes** (beta, a release every few days). Pinned
  minimum, CI on the pinned version, a doctor warning on newer ones.
- **Node as a dependency.** Only for sandbox mode. The installer still needs
  only Python; the doctor says what to install.
- **The sandbox and `write_file` do not deny the same set.** The three limits
  in section 4.2 are real gaps, stated in the doctor output and covered by the
  gate and approvals. The escape suite pins what is covered.
- **Common commands fail under no network** (`pip install`, `npm install`).
  The error text names `allowed_domains`.
- **A deprecated `sandbox-exec` on macOS.** Every harness with a macOS sandbox
  still uses it; accepted.

## 9. Left to the builder

- The exact `srt` flag form and version parsing, verified against the pin.
- Whether `Availability` caching lives on the backend instance or in `select`.
- The CI job's caching of the `srt` install.

## 10. Calls I made (not decided by the user)

- **Default `network: off`**, with package registries as a commented example.
  This is the one most worth a second look: it is the safest default and
  matches ziro's containment stance, but `pip install` fails until the user
  adds domains.
- A separate `sandbox:` section in `settings.yaml` instead of more keys under
  `shell:`, so the other spawners can share it later without a config
  migration.
- An untrusted project layer cannot set anything under `sandbox:`.
- The sandbox has its own deny lists; `.git` stays readable; stray policy files
  outside `.ziro` are not write-protected by the sandbox (section 4.2).
- `network: on` is refused under `srt` instead of mapped to something weaker.
- The settings file lives under the user root, not in scratch or the data
  directory (the issue says scratch, but scratch is writable from inside the
  sandbox, and the data directory can be inside the workspace).
- The live probe runs on first use, not at startup.
- No install step for `srt` in this phase.

## 11. Review record

An independent builder review (Claude Opus 5.5, 2026-11-15) checked this
document against the code and the `srt` readme. Its findings are folded in
above: the file tools' deny list is name globs and cannot be passed to `srt`;
the data directory can be inside the workspace, so the settings file moved to
the user root; config is a `settings.yaml` section, not a policy file; the
spawn seam takes only a `ShellConfig`; an untrusted layer must not widen the
policy; the audit log is a hook; `template` must not report a network policy.
Not verified by anyone yet: that `srt --version` exists, and how `srt` treats a
write to a read-denied file (the escape suite decides).

## 12. Revisions after the plan review (2026-11-16)

An independent review (Claude Fable 5.2) of the implementation plan
(`docs/superpowers/plans/2026-11-16-f53-sandbox-phase1-srt.md`) found these.
They replace the points named:

1. **Trust covers `shell:` too** (4.2 Trust). An untrusted project layer could
   otherwise turn the sandbox off with `shell.mode: host`, swap in a launcher
   (`sandbox_launcher`, `sandbox_image`), or move the write root
   (`shell.workdir: /`). Those four keys join `DANGEROUS_KEYS["shell"]`. A
   `sandbox` key nested under `shell:` or in a flavour override is ignored;
   the `sandbox:` section is the only source.
2. **A config that fails to load fails closed** (4.4). Plugin monitors used to
   fall back to `ShellConfig(enabled=True)`; in sandbox mode that is now a
   refusal.
3. **Only policy-independent readiness is cached** (4.3 live probe). The static
   checks and the probe are cached per process; the containment checks and the
   `network: on` refusal run per command, since agents, children and monitors
   have different policies. Version checks and the probe have timeouts.
4. **The user root is not read-denied as a whole** (4.2, 4.3 settings file).
   Installed releases and bundled skill scripts live under
   `~/.ziro/versions/<v>`. Read-denied inside it: `.env`, `sandbox/`,
   `trusted.json`, `custom_providers.json`, `cache_salt`, `data/`, `agents/`,
   `settings.yaml`. The whole user root stays outside every write root.
5. **A refused command is audited as `sandbox_unavailable`** (4.4), not `ran`,
   and the shell returns the exact error text, not a generic `[error: ...]`.
6. **No scratch means no scratch write root** (4.2): a missing scratch
   directory must not resolve to the cwd.
7. **Escape suite additions** (6): deny-write targets that do not exist yet,
   with no stray files left on the host, and `.git/modules/*/hooks`.
8. **New limit for the doctor** (4.2): in a git worktree `.git` is a file, so
   the `.git/` deny entries do not apply and commits from inside the sandbox
   fail (the real git dir is outside the write roots).
9. **Second plan review (2026-11-16)** changed items 1, 3 and 4:
   - Item 1: an untrusted layer may set `shell.mode` only to `sandbox` (it
     tightens; dropping the key would silently run a project that asked for
     a sandbox on the host). `env_passthrough` joins the dropped keys. The
     same filter applies to flavour overrides from a flavour defined in an
     untrusted project, which today bypass the layer filter.
   - Item 3: the probe runs against the real rendered settings file of each
     policy, so policy-specific failures refuse before the command runs.
     Only successes are cached, by the file's content hash.
   - Item 4: every child of the user root is read-denied except `versions/`,
     `bin/`, `skills/` and `plugins/` (minus `plugins/data` and
     `plugins/config.json*`), since
     user skills and plugin scripts run through `run_shell`.
   - With no thread scratch, sandbox mode uses a per-process scratch
     directory made with `mkdtemp` under `scratch_root()`, so `TMPDIR` is
     always inside a write root and the name cannot be pre-created.
   - A cached probe success skips the availability check; the probe runs
     with `cwd=root` and the wrapped environment.
   - `ready()` takes the command's `root`, `scratch` and `env`, which the
     probe needs.
