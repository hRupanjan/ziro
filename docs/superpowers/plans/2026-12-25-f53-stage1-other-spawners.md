# F53 stage 1: MCP, hooks, LSP and installers under the sandbox

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A user can switch on the sandbox for MCP stdio servers, hook commands, LSP servers and plugin installers, one surface at a time.

**Architecture:** `sandbox.surfaces.<name>` in config, one function `wrap_spawn` that turns an argv and environment into a sandboxed argv or raises, and one call to it at each spawn point, after that spawn point has built its environment.

**Tech Stack:** Python 3.11+, pydantic 2, `srt` 0.0.83.

**Spec:** `docs/superpowers/specs/2026-11-15-sandbox-followups-design.md`, section 7 (cited as "spec 7").

**Depends on:** Task 1 of the stages 2 and 3 plan (`find_srt`). For MCP, build on F57's `_child_env` (#293, merged).

## Global Constraints

- Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/` or `tests/`.
- A disabled surface is byte-identical to today: same argv, same environment, no extra process, no probe.
- An enabled surface never falls back to the host.
- The environment is built first, F57 grants included, then wrapped. `wrap_spawn` adds, removes and logs no variable value.
- No stdout or stderr from the graph background thread. `uv run mypy .` stays green.
- Tests: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`. Config changes: `ziro schema --write` and `tests/test_config_schemas.py`.

## Review Focus

1. A second spawn path of the same surface is missed: reconnect, restart, headers helper (Task 2 `test_reconnect_is_wrapped_too`; Task 6 `test_every_spawn_site_is_classified`).
2. A security hook that cannot start is treated as "no objection" (Task 3, `test_unavailable_sandbox_follows_on_failure`).
3. The exception under the user root is wider than one path (Task 1, `test_exempt_path_must_be_code_supplied_and_below_plugins` and `test_project_staging_is_the_only_project_path`).
4. A secret value reaches a settings file, an argv or a log (Task 2, `test_granted_secret_only_in_env`).
5. Process teardown kills `srt` and leaves the server (Task 4, `test_stop_leaves_no_process`, escape suite).

---

### Task 1: Config, policy and `wrap_spawn`

**Files:** Create `sandbox/surface.py`. Modify `sandbox/config.py`, `sandbox/models.py`, `sandbox/policy.py`, `sandbox/backends/srt.py`, `sandbox/select.py`, the schemas. Test `tests/test_sandbox_surface.py`.

**Interfaces (produces):**

```python
class SurfaceGrant(BaseModel):          # sandbox/config.py; None means "inherit"
    network: NetworkLevel | None = None
    allowed_domains: list[str] = []     # added to the inherited list
    extra_write_roots: list[str] = []   # absolute, added
    allow_read: list[str] = []          # re-opens part of a built-in read deny
class SurfaceConfig(SurfaceGrant): enabled: bool = False
class McpSurfaceConfig(SurfaceConfig): servers: dict[str, SurfaceGrant] = {}
class SurfacesConfig(BaseModel): mcp: McpSurfaceConfig; hooks: SurfaceConfig; lsp: SurfaceConfig; installers: SurfaceConfig
# SandboxConfig.surfaces: SurfacesConfig

Surface = Literal["mcp", "hooks", "lsp", "installers"]
@dataclass(frozen=True)
class SpawnScope:                       # what CODE grants for one spawn
    surface: Surface
    name: str                           # server, plugin or package name
    workspace: Path | None              # None: the workspace is not writable
    own_paths: tuple[Path, ...] = ()    # see "allowed own_paths" below
    domains: tuple[str, ...] = ()

def surface_enabled(cfg: SandboxConfig, surface: Surface) -> bool
def wrap_spawn(cfg: SandboxConfig, scope: SpawnScope, argv: Sequence[str], env: Mapping[str, str], *, cwd: Path | None) -> Wrapped
async def awrap_spawn(...same...) -> Wrapped      # to_thread(wrap_spawn)
def private_cache(surface: Surface, name: str) -> Path
```

- Allowed `own_paths`, after resolving: `<user root>/plugins/data/<plugin>` for `hooks`, `lsp` and `mcp`; a staging or install directory below `<user root>/plugins/` for `installers` (never `plugins/data` itself or `installed.json`); a private temp dir (owned by the user, mode 0700, directly below the temp or scratch root); or, for `installers` only, one of the two temporary directories of a project-scope install: `<project>/.ziro/plugins/.staging-*` (`plugins/installer.py:153-160`, `:620`) or `<project>/.ziro/plugins/.versions/<slot>/.node-install-*` (`node_deps.INSTALL_DIR_PREFIX`, `:875`). Anything else raises.
- With `workspace=None` the policy has no workspace write root and leaves out the built-in workspace write denies. Otherwise the `.ziro` deny (`sandbox/policy.py`) would override the project staging directory. Nothing else in the workspace becomes writable, because `build_policy` also drops every inherited write root that contains, equals or lies inside the workspace. Read denies stay.
- `SandboxPolicy` gains `allow_read: tuple[str, ...] = ()` and `exempt_write: tuple[str, ...] = ()`. `render_srt_settings` emits `allowRead` only when it is not empty, so existing settings hashes do not change.
- `SrtBackend.check(policy, *, root, scratch, env) -> Availability` is the blocking body of `ready`; `ready` awaits it in a thread.

- [ ] **Step 1: failing tests**
  - `test_disabled_surface_returns_the_input`: same argv and environment; the fake `srt` was never run.
  - `test_enabled_surface_argv`: starts with the `srt` path, ends with the original argv.
  - `test_unavailable_raises`: message names the surface and `/capability add sandbox`.
  - `test_grant_merging`: top-level `network: off` with a server grant of `allowlist` and one domain gives exactly that domain for that server, and `off` for another.
  - `test_unknown_server_name_in_config_is_harmless`; the doctor names it, since its grant does nothing.
  - `test_no_workspace_means_not_writable`: with `workspace=None`, an inherited `extra_write_roots` that contains, equals or lies inside the workspace is dropped.
  - `test_code_domains_work_under_network_off`: `SpawnScope.domains` with `off` gives `allowlist` with exactly those domains and none of the dormant `allowed_domains`; with `allowlist` they are added.
  - `test_private_cache_survives_the_scratch_sweep`: older than 7 days but used today.
  - `test_template_backend_with_a_surface_is_refused`: at runtime and in the doctor.
  - `test_exempt_path_must_be_code_supplied_and_below_plugins`: `<user root>/plugins/data/x` through `own_paths` is accepted; the same path in `extra_write_roots` is refused; `<user root>/plugins` itself, `<user root>`, `<user root>/agents`, and a symlink from `plugins/data/x` to the user root are refused.
  - `test_project_staging_is_the_only_project_path`: for `installers`, `<project>/.ziro/plugins/.staging-1-ab` and `<project>/.ziro/plugins/.versions/x/.node-install-ab` are each accepted: a write root with no write deny above it; `<project>/.ziro`, `<project>/.ziro/plugins`, `<project>/.ziro/plugins/other`, a `.staging-*` symlink that leaves the directory, and the same staging path for `hooks` are refused.
  - `test_allow_read_never_reopens_ziro_state`: `allow_read: [<user root>/.env]` or a parent of it is refused with a reason.
  - `test_shell_settings_hash_is_unchanged`: a golden hash for a phase 1 policy.
  - `test_untrusted_project_cannot_set_surfaces`: through `AgentProfile._section`.
  - `test_env_values_are_not_in_settings_or_argv`.
  - `test_private_cache_is_0700_and_name_is_safe`: name `../../x` stays inside the root.
- [ ] **Step 2:** `uv run pytest tests/test_sandbox_surface.py -q`. Expect FAIL.
- [ ] **Step 3: implement.** `build_policy` gains the optional scope; there is still one builder. The scratch for a surface is `private_cache`. `gc_sweep` (`fs/scratch.py:81`) deletes `<scratch root>/*/*` after 7 days without a change, which would take the cache from under a running server: make it skip `surfaces`, touch the directory in `wrap_spawn`, and age each `<surface>/<name>` by that. Set `XDG_CACHE_HOME`, `npm_config_cache` and `UV_CACHE_DIR` to it on the inner argv through the existing `env` prefix (paths only, no secrets), and only where the spawn environment does not set them.
- [ ] **Step 4:** PASS, plus phase 1 sandbox tests, the schema test and `uv run mypy .`.
- [ ] **Step 5:** commit `feat(sandbox): per-surface policy and one spawn wrapper (F53)`.

### Task 2: MCP stdio servers

**Files:** Modify `tools/mcp_client.py` (`_build_connection` :271, `_run_headers_helper` near :233), `tools/mcp_manager.py` (:236), and the callers that build an `McpManager` (`runtime/runner.py:749`, `queue/worker.py:309`, `packages/ziro-cli/src/ziro_cli/commands/session.py:509`) or call `build_mcp_tools` (`packages/ziro-cli/src/ziro_cli/cli/run_scenarios.py:140`). Test `tests/test_mcp_sandbox.py`, `tests/sandbox/test_surface_escape.py`.

**Interfaces:** `_build_connection(cfg, *, sandbox: SandboxConfig | None = None)`; `McpManager(registry, mcp_cfg, *, sandbox: SandboxConfig | None = None)`. `None` means no surface is on.

- [ ] **Step 1: failing tests**
  - `test_stdio_connection_is_wrapped`: `command` is `srt`; the original command and arguments follow in order; `cwd` unchanged.
  - `test_http_transports_are_untouched`.
  - `test_headers_helper_is_wrapped`.
  - `test_bundle_is_verified_before_wrapping`: a changed bundle fails with the bundle error.
  - `test_granted_secret_only_in_env`: with an F57 `secrets: [TOKEN]` grant, the value is in `env`, and not in `args`, the settings file, or captured logs.
  - `test_reconnect_is_wrapped_too`: kill the server; the second spawn is wrapped.
  - `test_unavailable_sandbox_marks_the_server_failed`: status text holds the reason; other servers connect; nothing was spawned. Run it for `McpManager` and for `build_mcp_tools`, which today catches only `KeyError` and `ValueError` (`tools/mcp_client.py:455`).
  - `test_plugin_server_gets_only_its_own_data_dir`.
  - `test_every_mcp_builder_passes_the_sandbox`: parametrized over the four call sites, `surfaces.mcp.enabled` reaches `_build_connection`.
  - Escape suite: a tiny real stdio server that offers `read(path)` and `write(path)`. Initialize and list tools work; reading `~/.ssh/x` and `<user root>/.env` fails; writing `.git/hooks/x` fails; writing a workspace file works.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** Pass the bound agent's `load_shell_config().sandbox`. Check that `tools/mcp_client.py`'s own process-group teardown still ends the inner server.
- [ ] **Step 4:** PASS, plus the MCP suite.
- [ ] **Step 5:** commit `feat(mcp): run stdio servers under the sandbox when asked (F53)`.

### Task 3: Hook commands

**Files:** Modify `hooks/cc.py` (`_run_command` :930), `hooks/callables.py:101` (`_run_shell`, the second path: every `shell:` hook calls `run_bounded` itself), `hooks/runner.py:484`. Test `tests/test_cc_hooks_sandbox.py`, escape suite.

**Interfaces:** `_hook_scope(spec: HookSpec, ctx: HookContext) -> SpawnScope`. The agent comes from `ctx.config["agent_id"]`. `run_bounded` itself does not change.

- [ ] **Step 1: failing tests**
  - `test_enabled_wraps_the_hook_argv`; `test_disabled_is_unchanged`; `test_shell_hook_is_wrapped`, for a user's and a plugin's hook; an unavailable sandbox gives `on_error`.
  - `test_unavailable_sandbox_follows_on_failure`: a `PreToolUse` hook that fails closed blocks the call; the result has `error` set and no exit code, never exit code 0.
  - `test_stdin_json_and_exit_code_2_survive`.
  - `test_timeout_counts_the_command_not_the_first_probe`: a slow first probe does not use up the hook's own timeout. Drive it through the hook runner, which stops waiting at the timeout plus 5 s while the probe may take 15 s.
  - `test_cancel_kills_the_whole_group`.
  - `test_unknown_agent_uses_the_default_agents_policy`.
  - `test_http_and_prompt_hooks_are_untouched`.
  - Escape suite: `test_hook_writes_its_own_plugin_data`; `test_hook_cannot_touch_another_plugins_data`; `test_hook_cannot_read_credentials`.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** `own_paths` is `plugin_data_dir(plugin_id)`, created before the spawn, because a write root must exist. For a hook with no plugin there is no such path. In `_run_shell` wrap after `env` is built (`None` means the full environment). Run the probe when the hooks are built, not inside the first call.
- [ ] **Step 4:** PASS, plus the hook suite.
- [ ] **Step 5:** commit `feat(hooks): run command hooks under the sandbox when asked (F53)`.

### Task 4: LSP servers

**Files:** Modify `lsp/server.py` (`_boot`, call at :352), `lsp/manager.py`, `lsp/wiring.py` (:68). Test `tests/test_lsp_sandbox.py`, escape suite.

**Interfaces:** `LspManager(workspace=, fs_cfg=, headless=, sandbox: SandboxConfig | None = None)` and `set_sandbox(cfg)`, next to `set_fs_cfg`; the config joins the `synced_stamp` tuple, but a new stamp only calls `configure`, which keeps servers whose spec is equal. So `set_sandbox` with a different value retires every server. `sync_session_lsp` gains a `sandbox` parameter; its callers are `runtime/runner.py:1244` and `packages/ziro-cli/src/ziro_cli/commands/session.py:796`.

- [ ] **Step 1: failing tests**
  - `test_server_argv_is_wrapped_after_verification`: `verify_spec_at_spawn` runs first.
  - `test_content_length_framing_round_trips`: the fake LSP server from the existing suite, through a fake `srt` that execs its arguments.
  - `test_cache_home_is_private`: the server sees `XDG_CACHE_HOME` below `private_cache("lsp", name)`; a value set by the server's own spec wins.
  - `test_wrapped_server_gets_no_process_id`: `initialize` sends `process_id=None`. `srt` gives the server its own process namespace, where ziro's id does not exist; pyright checks it every 3 s and exits.
  - `test_plugin_server_reaches_its_own_data_dir_only`: `own_paths` holds `plugin_data_dir(spec.plugin_id)`.
  - Escape suite: `test_server_that_watches_its_parent_stays_alive` for 5 s.
  - `test_policy_change_restarts_the_server`; `test_unavailable_reports_and_does_not_retry_in_a_loop`.
  - Escape suite: `test_stop_leaves_no_process`: after stop and after a crash of `srt`, no process with the server's marker argument remains.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.**
- [ ] **Step 4:** PASS, plus the LSP suite. Then try two real servers in CI or by hand (`pyright`, `typescript-language-server`) and list in the docs any `extra_write_roots` they needed.
- [ ] **Step 5:** commit `feat(lsp): run language servers under the sandbox when asked (F53)`.

### Task 5: Plugin installers

**Files:** Modify `plugins/fetchers.py` (:1153, :1204, :1232), `plugins/node_deps.py` (:888). Test `tests/test_installer_sandbox.py`, escape suite.

**Interfaces:** `installer_scope(name: str, *, staging: Path, registry: str | None = None) -> SpawnScope` with `workspace=None`. Installers have no bound agent, so they read the default agent's `sandbox` section.

- [ ] **Step 1: failing tests**
  - `test_command_source_is_wrapped`; `test_headers_helper_is_wrapped`; `test_npm_pack_is_wrapped`; `test_npm_ci_and_bun_are_wrapped`.
  - `test_workspace_is_not_a_write_root`.
  - `test_project_scope_install_works_with_the_surface_on`: `installer.stage` with project scope; the staging path from `plugins/installer.py` reaches `own_paths` unchanged, and the install completes. The same for a project plugin's node dependencies.
  - Escape suite: `test_command_source_can_write_mcp_json_into_staging`.
  - `test_registry_host_is_the_only_added_domain`; `test_command_source_gets_no_added_domain`.
  - `test_unavailable_aborts_the_install`: `FetchError` with the reason; no staging left; an existing plugin version is untouched.
  - `test_git_stays_on_the_host`: `run_git` argv is unchanged with the surface on.
  - `test_helper_output_is_never_logged`: also when wrapped.
  - Escape suite: a command source that writes to staging succeeds, and one that writes to the workspace or reads `~/.ssh` fails. Both again for a project-scope install, where a write to `<project>/.ziro/settings.yaml` must also fail.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** `srt` refuses writes to `.mcp.json`, `.vscode`, `.idea`, `.claude/commands` and `.claude/agents` in its own working directory, and a plugin may contain them. So start `srt` in an empty private directory and enter staging inside it: `sh -c 'cd "$1" && shift && exec "$@"' sh <staging> <argv>`. `installer_scope` accepts `staging=None` for the headers helper, which has none. `SandboxUnavailable` becomes the module's own `FetchError` or `_failed(...)`.
- [ ] **Step 4:** PASS, plus the plugin suite.
- [ ] **Step 5:** commit `feat(plugins): run installers under the sandbox when asked (F53)`.

### Task 6: Honest reporting, a guard, and docs

**Files:** Modify `sandbox/backends/srt.py` (`SRT_GAPS`), `sandbox/select.py` (`describe`), `config_doctor/checks.py` (:683), `tools/system_info.py` (:113), `README.md`, `AGENTS.md`. Test `tests/test_sandbox_reporting.py`, `tests/test_spawn_sites.py`.

**Interfaces:** `srt_gaps(cfg: SandboxConfig) -> tuple[str, ...]`; `surfaces_line(cfg: SandboxConfig) -> str`, for example `sandboxed: shell, mcp; on the host: hooks, lsp, installers, git`.

- [ ] **Step 1: failing tests**
  - `test_gaps_list_only_host_surfaces`; `test_system_info_shows_the_surfaces_line`.
  - `test_doctor_reports_a_surface_that_cannot_start`; `test_doctor_mentions_hook_cost_when_hooks_is_on`.
  - `test_doctor_flags_a_granted_secret_with_open_domains`: a notice, not an error, for a server with `secrets:` and `network: allowlist`.
  - `test_doctor_flags_inherit_env_under_the_mcp_sandbox`: a server with `inherit_env: true` still gets every variable, so the sandbox does not protect them.
  - `test_every_spawn_site_is_classified`: scan the sources for `Popen(`, `create_subprocess_exec(`, `create_subprocess_shell(`, `subprocess.run(` and `check_call(`, and for calls of the shared helpers `run_bounded(`, `_run_bounded(`, `_run_manager(` and `_build_connection(`; each file must be in a table in the test as `wrapped`, `host: <reason>` or `probe`. A new spawn site fails the test until someone classifies it.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** Docs state: 0.6 to 0.9 s per hook run, about 90 MB per long-lived server, what a granted secret can still do, and one worked `npx` server example.
- [ ] **Step 4:** the full test command and `uv run mypy .` PASS.
- [ ] **Step 5:** commit `feat(sandbox): report which surfaces run on the host (F53)`.

## Deviations from the spec
None planned. Tasks 2 to 5 are independent after Task 1 and can be separate PRs. Task 6 goes last.
