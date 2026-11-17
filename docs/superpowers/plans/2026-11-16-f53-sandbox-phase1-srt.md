# F53 Sandbox Phase 1 (`srt` for `run_shell`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With `shell.mode: sandbox` on Linux or macOS, every `run_shell` command, background shell and plugin monitor runs inside `srt` (filesystem and network boundary) or does not run at all.

**Architecture:** A new `ziro/sandbox/` package holds a `SandboxBackend` protocol, a `SandboxPolicy` value, a `template` backend (today's launcher code, moved) and an `srt` backend. A `sandbox:` section in `settings.yaml` is attached to the `ShellConfig` that `spawn_with_config` already receives, so the one spawn seam asks `select.resolve_backend` and never branches on backend names. A backend that is not ready raises, and the shell returns a fixed error without spawning.

**Tech Stack:** Python 3.11, pydantic, asyncio subprocesses, `@anthropic-ai/sandbox-runtime` (`srt`) 0.0.83 on Node >= 22.12, bubblewrap/socat/ripgrep on Linux, Seatbelt on macOS, pytest, mypy, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-15-sandbox-phase1-srt-design.md` (cited as "spec N.M"). Read it with this plan. Later stages: `docs/superpowers/specs/2026-11-15-sandbox-followups-design.md` (not in this plan).

## Global Constraints

- Fail closed: in `mode: sandbox` a command never falls back to the host. The error is exactly `Error: sandbox unavailable (<reason>). The command was not run.`
- Never write stdout or stderr from the graph background thread; a startup notice goes through the existing notices channel.
- Tested `srt` minimum `0.0.83`; Node minimum `22.12`. A newer `srt` passes with a doctor warning `newer than tested`.
- Default `network: off`. `network: on` under `srt` is refused with reason `srt cannot run with open network; use allowlist`.
- The `srt` settings file lives at `<user root>/sandbox/<sha256 of content>.json` (`resolve_user_root()`), never in scratch or the data directory.
- An untrusted project layer, including a flavour defined in it, cannot set anything under `sandbox:`, nor `shell.sandbox_launcher`, `shell.sandbox_image`, `shell.workdir` or `shell.env_passthrough`. It may set `shell.mode` only to `sandbox` (tightening); any other value is dropped. A `sandbox` key inside the `shell:` section or a flavour override is ignored everywhere (the only source is the `sandbox:` section).
- A `sandbox:` or `shell:` section that fails to load or validate fails closed in sandbox mode, for `run_shell` and monitors alike; it never falls back to defaults.
- `template` behaviour is byte-identical to today for configs with `sandbox_launcher`.
- No em-dashes in user-facing text. `uv run mypy .` clean; `RunnableConfig` annotated exactly.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Branch `feat/f53-sandbox-srt` off master. Before any push or PR, `gh auth switch -u hRupanjan` and confirm with `gh api user -q .login`.

## Deviations from the spec (decided here, flag in the PR)

- The protocol gains `async def ready(self, policy, *, root, scratch, env) -> Availability`: the static checks plus, for `srt`, the live probe (spec 4.3). `available()` stays the static, side-effect-free check used by the doctor and `system_info`.
- The audit hook gets the backend name from `sandbox_name(agent_id)` in `select.py`, which loads that agent's `ShellConfig` on each call (not cached: a rebuild can change it). The hook context carries `agent_id` but not the config object.
- `ready()` probes the real rendered settings file of the command's policy, not a minimal one, so policy-specific failures (glob expansion, deny targets, the allowlist proxy) refuse before the command runs instead of surfacing as a non-zero exit audited as `ran`. Successes are cached by the settings file's content hash; failures are not cached, so every later command re-checks and refuses again, and installing `srt` mid-session works without a restart. The containment checks and the `network: on` refusal run on every call.
- The user root is not read-denied as a whole: installed releases and bundled skill scripts live under `~/.ziro/versions/<v>` and must stay readable. Every other child of the user root is read-denied: the children present when the policy is built, plus a fixed list for ones that may appear later (`USER_ROOT_DENY`, Task 3). `versions/`, `bin/` and `skills/` (user-layer skills, `paths.py:311`) stay readable, and so does `plugins/` (plugin scripts run through `run_shell`) except `plugins/data` (`${CLAUDE_PLUGIN_DATA}`, `plugins/vars.py:41-42`, where unsandboxed hooks, monitors and MCP servers keep state that may include tokens) and `plugins/config.json*` (it holds no secrets, those go to the keyring, `user_config.py:312,579-584`, but it and its `.bad` copy, `:392`, describe the user's setup). The whole user root stays outside every write root, so the policy file still cannot be replaced.

## Review Focus

1. **The command runs on the host while reported as sandboxed.** Any spawn path in `mode: sandbox` that skips `resolve_backend` (bash interpreter branch, `use_shell`, Windows job path, persistent session). Expected: there is none. Test: Task 4 `test_every_spawn_path_goes_through_backend` (patch the backend's `wrap` to raise; every path in sandbox mode fails closed, none reaches `create_subprocess_*` with the bare command).
2. **The sandboxed process edits its own policy or `srt`.** A user root or `srt` path inside a write root, including `ZIRO_HOME` set to a workspace subdirectory. Expected: `ready()` refuses with a reason naming the path. Tests: Task 3 `test_user_root_inside_workspace_unavailable`, `test_srt_inside_workspace_unavailable`; Task 5 escape case for overwriting a settings file.
3. **Relative or symlinked paths in the policy.** A `deny_write` given workspace-relative, a workspace that is a symlink, a cwd in a subdirectory. Expected: every path in the rendered JSON is absolute and resolved. Tests: Task 3 `test_rendered_paths_absolute_and_resolved`; Task 5 escape cases from a subdirectory cwd and from scratch.
4. **An untrusted cloned repo widens its sandbox.** `.ziro/agents/<id>/settings.yaml` in an untrusted project sets `sandbox: {network: on, extra_write_roots: [/]}`, or `shell: {mode: host}`, `shell: {sandbox_launcher: env}`, `shell: {workdir: /}`, `shell: {env_passthrough: [...]}`, `shell: {sandbox: {network: on}}`, or the same through an untrusted `.ziro/flavours/<name>/flavour.yaml` that shadows a bundled flavour. Expected: all ignored, while an untrusted `shell: {mode: sandbox}` is honoured (it only tightens). Tests: Task 2 `test_untrusted_layer_sandbox_ignored`, `test_untrusted_layer_shell_keys_ignored` (parametrized over the `shell:` vectors), `test_untrusted_flavour_shell_keys_ignored`, `test_untrusted_mode_sandbox_honoured`.
5. **The probe fails once, then a later command runs on the host; or one policy's result leaks to another.** Expected: after a failure every later call probes again and refuses until it passes; a success for one policy's settings file says nothing about another's. Tests: Task 4 `test_probe_failure_never_runs_command`, Task 3 `test_ready_checks_each_policy`, `test_probe_uses_real_policy_file`.
6. **Broken config.** A relative `extra_write_roots` or `template` without a launcher. Expected: sandbox mode refuses; a monitor does not fall back to `ShellConfig(enabled=True)`. Test: Task 4 `test_monitor_bad_config_refuses`.

---

### Task 1: Package skeleton, `template` backend, `select` (no behaviour change)

**Files:**
- Create: `packages/ziro-core/src/ziro/sandbox/__init__.py`, `models.py`, `select.py`, `backends/__init__.py`, `backends/template.py`
- Modify: `packages/ziro-core/src/ziro/tools/shell.py:997-1027` (the `if cfg.mode == "sandbox"` branch of `_spawn_shell`)
- Test: `tests/test_sandbox_template.py`; existing `tests/test_shell.py`, `tests/test_shell_sandbox_scratch.py`, `tests/test_shell_plugin_path.py`, `tests/test_plugin_pr6_fb12_security.py` unchanged

**Interfaces:**
- Produces, in `ziro.sandbox.models`: `SandboxPolicy`, `Availability`, `Wrapped`, `SandboxBackend` exactly as spec 4.1, plus `async def ready(self, policy: SandboxPolicy, *, root: Path, scratch: str, env: dict[str, str]) -> Availability` (template: always ok) on the protocol, and `class SandboxUnavailable(RuntimeError)` whose `str()` is the reason.
- Produces, in `ziro.sandbox.backends.template`: `TemplateBackend(launcher: str, image: str | None)`, `name = "template"`; `available()` is always ok with `gaps=("launcher-defined",)`; `wrap` returns `shlex.split(launcher.format(workdir=root, cwd=cwd, image=image, scratch=scratch), posix=os.name != "nt") + argv` and `env` unchanged.
- Produces, in `ziro.sandbox.select`: `resolve_backend(shell_cfg: ShellConfig) -> SandboxBackend` (this task: always `TemplateBackend`; Task 3 adds `srt`).
- `_spawn_shell` sandbox branch becomes: `backend = resolve_backend(cfg)`, `w = backend.wrap(["bash", "-lc", command], policy, root=root, cwd=cwd, scratch=scratch, env=env)`, one `create_subprocess_exec(*w.argv, env=w.env, ...)`. For `template` the policy argument is an empty `SandboxPolicy` (the template ignores it).

- [ ] **Step 1: Write the failing test** `test_template_argv_identical_to_today`: for the launcher strings used in the existing launcher tests (with `{workdir}`, `{cwd}`, `{image}`, `{scratch}`), `TemplateBackend(...).wrap(["bash","-lc","echo hi"], ...).argv == [*shlex.split(formatted), "bash", "-lc", "echo hi"]`.
- [ ] **Step 2: Run** `uv run pytest tests/test_sandbox_template.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the package and move the branch.
- [ ] **Step 4: Run** the new test plus the four existing shell test files, the suite, mypy. Expected: PASS, no existing test edited.
- [ ] **Step 5: Commit** `refactor(sandbox): backend interface; the launcher moves to a template backend`.

### Task 2: The `sandbox:` section

**Files:**
- Create: `packages/ziro-core/src/ziro/sandbox/config.py`
- Modify: `packages/ziro-core/src/ziro/tools/shell_models.py:39-155` (new field; validator)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:597-606` (`load_shell_config` attaches the section)
- Modify: `packages/ziro-core/src/ziro/core/trust.py:47-54` (add `"sandbox"` to `DANGEROUS_SECTIONS`; add `DANGEROUS_KEYS["shell"] = frozenset({"sandbox_launcher", "sandbox_image", "workdir", "env_passthrough"})`; add `TIGHTEN_ONLY_VALUES: dict[str, dict[str, object]] = {"shell": {"mode": "sandbox"}}`, applied in `AgentProfile._section` (`agent_profiles.py:313-340`) next to `DANGEROUS_KEYS`: from an untrusted layer such a key is kept only when it equals that value. `NARROW_KEYS` is not reused: `narrow_untrusted` reads `SpawnPolicy` fields, `trust.py:82-88`)
- Modify: `packages/ziro-core/src/ziro/core/config.py:641` (`load_shell_config` takes `sandbox: SandboxConfig` and passes it into the `ShellConfig(...)` constructor so `_check` sees it; it drops a `sandbox` key from the merged `shell:` dict and from flavour overrides)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` `load_shell_config` (`:597-606`): when the active flavour's source layer is inside `_untrusted_project_ziro()` (`all_flavours` walks every layer with no trust check, `:1001-1011`; overrides come from `flavour_overrides`, `flavour_runtime.py:37-58`), drop `DANGEROUS_KEYS["shell"]` from the overrides and apply `TIGHTEN_ONLY_VALUES` to them
- Modify: `packages/ziro-core/src/ziro/schemas/sections.py:33` (add `"sandbox": "ziro.sandbox.config:SandboxConfig"`; exclude `ShellConfig.sandbox` from the `shell` schema), regenerate the JSON schema with the repo's existing schema build script
- Modify: `packages/ziro-core/src/ziro/config_doctor/checks.py` (section validation like the others)
- Modify: `packages/ziro-core/src/ziro/agents/default/settings.yaml` (a `sandbox:` section with the spec 4.2 defaults; registry domains as a YAML comment)
- Test: `tests/test_sandbox_config.py`

**Interfaces:**
- Produces: `class SandboxConfig(BaseModel)`: `backend: Literal["srt", "template"] | None = None`, `network: Literal["off", "allowlist", "on"] = "off"`, `allowed_domains: list[str] = []`, `deny_read: list[str] = []`, `deny_write: list[str] = []`, `extra_write_roots: list[str] = []`. `extra_write_roots` entries must be absolute (validator error otherwise).
- Produces: `ShellConfig.sandbox: SandboxConfig = Field(default_factory=SandboxConfig, exclude=True)`; `AgentProfile.load_shell_config` always sets it from `self._section("sandbox")`, passed into the constructor (never attached afterwards: `_check` runs at construction, and `model_copy` at `monitors.py:1446` skips validation). The `_check` validator requires `sandbox_launcher` only when `sandbox.backend == "template"`; `backend: null` with no launcher is valid (it will resolve to `srt`).
- Produces: `select.resolve_backend` now resolves `backend: null` to `template` when `sandbox_launcher` is set, else `srt` (the `srt` class arrives in Task 3; until then this branch raises `SandboxUnavailable("srt backend not built")`, which no released config reaches).
- Doctor: `checks.py:151-157` reports keys dropped from an untrusted layer from `DANGEROUS_KEYS` and `NARROW_KEYS` only; add `TIGHTEN_ONLY_VALUES` so an untrusted `shell.mode: host` is reported as dropped. That check is key-based (`:157-161`); add a value-based branch. `check_agent` passes only `"subagents"` (`:186`), so a single-file `settings.yaml` gets no report; pass `"shell"` too. A flavour with `source_layer is None` (built in code, `flavours.py:38`) counts as trusted.
- Doctor: a warning when the backend resolves to `template` and any of `network`, `allowed_domains`, `deny_read`, `deny_write`, `extra_write_roots` differs from its default: `sandbox: <key> has no effect with the template backend`.

- [ ] **Step 1: Write the failing tests:** `test_section_layers_deep_merge`, `test_untrusted_layer_shell_keys_ignored` (mode host, launcher, image, workdir, env_passthrough), `test_untrusted_mode_sandbox_honoured`, `test_untrusted_flavour_shell_keys_ignored`, `test_trusted_flavour_shell_keys_apply`, `test_shell_section_sandbox_key_ignored`, `test_flavour_override_cannot_set_sandbox`, `test_untrusted_layer_sandbox_ignored` (an untrusted project `settings.yaml` with `sandbox: {network: on, extra_write_roots: ["/"]}` yields the defaults), `test_mode_sandbox_without_launcher_is_valid`, `test_template_requires_launcher`, `test_old_launcher_config_resolves_template`, `test_relative_extra_write_root_rejected`, `test_doctor_warns_template_with_sandbox_keys`, `test_doctor_reports_untrusted_mode_host_dropped` (both split-file and `settings.yaml` routes), `test_shell_schema_has_no_sandbox_key`.
- [ ] **Step 2: Run** `uv run pytest tests/test_sandbox_config.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, `tests/test_config_doctor*.py`, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sandbox): sandbox section in settings.yaml; untrusted layers cannot set it`.

### Task 3: The `srt` backend

**Files:**
- Create: `packages/ziro-core/src/ziro/sandbox/policy.py`, `packages/ziro-core/src/ziro/sandbox/backends/srt.py`
- Modify: `packages/ziro-core/src/ziro/sandbox/select.py`
- Test: `tests/test_sandbox_srt.py` (unit; `shutil.which`, version commands and the platform are faked)

**Interfaces:**
- Produces, in `ziro.sandbox.policy`: `build_policy(cfg: SandboxConfig, *, root: Path, scratch: Path | None, data_dir: Path, user_root: Path, home: Path) -> SandboxPolicy`, all paths `resolve()`d and absolute. `data_dir` is `resolve_workspace_data_dir()` (`core/paths.py:319`). The shell passes `scratch=None` when it has no thread scratch (`shell.py:1159` uses `""`; never `Path("")`, which resolves to the cwd):
  - `write_roots = (root, *([scratch] if scratch else []), *extra_write_roots)`
  - `deny_write = (root/".git/hooks", root/".git/config", root/".github", root/".ziro", data_dir if inside a write root, *cfg.deny_write resolved against root)`
  - `deny_read = (home/".ssh", home/".aws", home/".gnupg", home/".netrc", home/".kube", home/".docker/config.json", home/".config/gh", *(user_root/n for n in (existing children of user_root, sorted, skipping names matching `*.tmp` or `*.lock`, which the two globs cover so new temp and lock files do not change the hash | USER_ROOT_DENY) - USER_ROOT_READABLE), user_root/"plugins/data", user_root/"plugins/config.json*", user_root/"*.tmp", user_root/"*.lock", root/"**/.env", root/"**/.env.*", root/"**/*.pem", root/"**/*.key", root/"**/id_rsa*", root/"**/id_ed25519*", *cfg.deny_read)`
  - `network`, `allowed_domains` copied.
  - `USER_ROOT_DENY = frozenset({".env", "sandbox", "trusted.json", "custom_providers.json", "cache_salt", "data", "agents", "settings.yaml", "sessions", "projects", "projects.json", "users.json", "models"})`; `USER_ROOT_READABLE = frozenset({"versions", "bin", "skills", "plugins"})`.
  - In sandbox mode the shell always has a scratch: the thread's, or, with no thread, `tempfile.mkdtemp(dir=scratch_root(), prefix="sandbox-")` created once per process (`scratch_root()` already checks ownership, `paths.py:228-256`; a predictable name in a shared `/tmp` could be pre-created by another user and would become a write root). So `scratch` is never `None` when `srt` wraps, and `TMPDIR=<scratch>/tmp` is always defined.
- Produces: `render_srt_settings(policy: SandboxPolicy) -> dict` (keys `network.allowedDomains`, `filesystem.allowWrite`, `filesystem.denyWrite` as `{"path": p, "literal": True}` entries, `filesystem.denyRead` as globs; `network: off` renders `[]`) and `write_settings(settings: dict, user_root: Path) -> Path` (content-addressed, written once via a temp file and `os.replace`, `0600`; files older than 7 days are removed at most once per process).
- Produces: `SrtBackend(user_root: Path)`, `name = "srt"`:
  - `available() -> Availability` (sync, for the doctor and `system_info`; every subprocess call has a 5 s timeout) checks, each with a one-line reason that includes the fix: Windows; `srt` or `node` missing; Node `< 22.12`; `srt --version` `< 0.0.83`; on Linux `bwrap`, `socat` or `rg` missing; `gaps` = the five gaps in spec 4.4, verbatim.
  - `ready(policy, *, root, scratch, env) -> Availability`: (a) every call: refuse when the `srt` path or `self.user_root` resolves inside any `policy.write_roots`, then refuse `network == "on"`. (b) render and write the policy's settings file; if its content hash is in the success cache, return ok (skipping (c) and (d) is safe: if `srt` has disappeared, spawning it fails and nothing runs on the host). (c) `available()` via `asyncio.to_thread`. (d) probe `[srt, "--settings", <that file>, "--", "true"]` with `cwd=root`, the wrapped env, and a 15 s timeout. Expect one probe per thread and per child (scratch is in the policy, cwd is not). Only successes are cached (by hash); a failure is returned and the next call tries again.
  - `wrap(argv, policy, *, root, cwd, scratch, env)`: `[srt, "--settings", write_settings(render_srt_settings(policy), self.user_root), "--", *argv]`; `env` plus `TMPDIR=<scratch>/tmp` (directory created).
- `select.resolve_backend` caches `SrtBackend` instances keyed on `(resolve_user_root(), shutil.which("srt"))`, so a changed `ZIRO_HOME` (tests under `-n 8`) or a newly installed `srt` gets a fresh backend.

- [ ] **Step 1: Write the failing tests:** `test_render_settings_shape` (exact dict for a fixed policy), `test_rendered_paths_absolute_and_resolved` (relative `deny_write`, symlinked root), `test_data_dir_inside_root_denied_write`, `test_network_off_renders_empty_allowlist`, `test_network_on_refused`, one test per `available()` failure reason (`test_unavailable_<case>` for windows, missing_srt, missing_node, old_node, old_srt, missing_bwrap, missing_socat, missing_rg), `test_newer_srt_passes`, `test_user_root_inside_workspace_unavailable`, `test_srt_inside_workspace_unavailable`, `test_settings_file_content_addressed_and_not_rewritten`, `test_ready_checks_each_policy` (policy A ok, then policy B with `extra_write_roots=[user_root]` refused, then A ok again; a `network: on` refusal does not block a later `off` policy), `test_no_scratch_is_not_cwd`, `test_no_thread_gets_process_scratch`, `test_probe_uses_real_policy_file`, `test_probe_success_cached_by_hash`, `test_backend_cache_keyed_on_user_root`, `test_user_root_children_denied_except_readable`, `test_user_skill_script_readable`, `test_plugin_data_denied`, `test_plugin_config_json_and_bad_denied`, `test_user_root_tmp_files_denied_without_hash_change`, `test_no_thread_scratch_not_predictable`, `test_cached_hash_skips_available`, `test_user_root_versions_readable`, `test_wrap_argv_and_tmpdir`.
- [ ] **Step 2: Run** `uv run pytest tests/test_sandbox_srt.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** First confirm the flag form (`--settings <file> --`) and `srt --version` output against `srt` 0.0.83 by running it; if either differs, change only `wrap` and the version parser, and note it in the commit body.
- [ ] **Step 4: Run** the file, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sandbox): srt backend with policy rendering, availability checks and a live probe`.

### Task 4: Fail closed, `system_info`, audit, doctor

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py:997-1027` (`await backend.ready(policy, root=root, scratch=scratch, env=env)` before `wrap`; `policy = build_policy(...)` per command), `:1048-1059` and `:1163` (the single caller of `_spawn`: catch `SandboxUnavailable` before the generic `except Exception` and return the exact error text, not `[error: ...]`)
- Modify: `packages/ziro-core/src/ziro/plugins/monitors.py:1440-1443` (a shell config that fails to load is a refusal, not `ShellConfig(enabled=True)`) and `:1608` (refuse to start with the same text)
- Modify: `packages/ziro-core/src/ziro/tools/system_info.py:112`
- Modify: `packages/ziro-core/src/ziro/tools/shell_audit.py:96-150` (`sandbox` field on both records; `_classify` at `:110` maps text starting `Error: sandbox unavailable` to outcome `sandbox_unavailable`)
- Modify: `packages/ziro-core/src/ziro/sandbox/select.py` (`sandbox_name(agent_id: str | None) -> str | None`, `describe(shell_cfg) -> str`)
- Modify: `packages/ziro-core/src/ziro/config_doctor/checks.py` (one sandbox check)
- Test: `tests/test_sandbox_fail_closed.py`, additions to `tests/test_system_info.py`, `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: `resolve_backend`, `build_policy`, `SandboxUnavailable` (Tasks 1-3); `resolve_user_root`, `resolve_workspace_data_dir` (`core/paths.py:319`).
- Produces: `describe(shell_cfg)` returns `none` (host mode), `srt (network: <mode>)`, or `template (launcher-defined)`; `system_info`'s `sandbox` section returns it. The audit records gain `"sandbox": sandbox_name(agent_id)` (`"srt"`, `"template"` or `None`). The doctor check prints the resolved backend, `available()`'s reason when not ok, `gaps`, and the three limits of spec 4.2 for `srt`.

- [ ] **Step 1: Write the failing tests:** `test_unavailable_returns_error_and_spawns_nothing` (exact error text; `create_subprocess_exec` not called), `test_probe_failure_never_runs_command`, `test_background_shell_refuses`, `test_monitor_refuses`, `test_every_spawn_path_goes_through_backend` (sandbox mode with `interpreter: bash`, `use_shell: true`, `own_job`, `session: persistent`: none spawns without `wrap`), `test_monitor_bad_config_refuses`, `test_audit_outcome_sandbox_unavailable`, `test_system_info_reports_backend` (three cases), `test_audit_records_sandbox_name`, `test_doctor_sandbox_check_lists_gaps`.
- [ ] **Step 2: Run** `uv run pytest tests/test_sandbox_fail_closed.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, `tests/test_system_info.py`, `tests/test_config_doctor.py`, the suite, mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sandbox): fail closed; report the backend in system_info, the audit log and the doctor`.

### Task 5: Escape suite and CI

**Files:**
- Create: `tests/sandbox/__init__.py`, `tests/sandbox/conftest.py`, `tests/sandbox/test_escape.py`
- Modify: `.github/workflows/tests.yml` (a `sandbox` job), `pyproject.toml` pytest markers (`network`)

**Interfaces:**
- Consumes: the real `run_shell` tool built for a temp workspace with `shell.mode: sandbox`, `sandbox.backend: srt`, a fake `HOME` holding `.ssh/id_rsa`, `ZIRO_HOME` under the fake home.
- `conftest.py`: skip the module with the `SrtBackend().available().reason` when not ok, unless `ZIRO_REQUIRE_SANDBOX=1`, in which case fail.

- [ ] **Step 1: Write the tests** (each asserts on the host filesystem afterwards, not only the exit code): `test_write_outside_workspace_fails`; `test_write_git_hooks_config_and_ziro_fail` parametrized over cwd root, a subdirectory and scratch, and over targets that exist and targets that do not yet exist (a fresh tree with no `.git/hooks`, `.github`, `.ziro`), asserting no stray file or directory is left on the host; `test_write_git_modules_hooks_fails` (`<root>/.git/modules/<name>/hooks`, add it to `deny_write` in Task 3 if this fails); `test_read_env_and_nested_env_fail`; `test_overwrite_env_leaves_host_file_unchanged`; `test_overwrite_user_root_settings_fails`; `test_read_fake_ssh_key_fails`; `test_curl_blocked_host_fails`; `@pytest.mark.network test_curl_allowed_host_works`; `test_git_status_python_and_pytest_pass`; `test_background_shell_is_wrapped`; `test_plugin_monitor_is_wrapped`.
- [ ] **Step 2: Run locally** with `srt` installed: `ZIRO_REQUIRE_SANDBOX=1 uv run pytest tests/sandbox -q`. Expected: PASS. Any failure here is a sandbox gap: fix the policy in Task 3's code, never relax the test. Record how `srt` treats a write to a read-denied file (spec 11, unverified) in the test's docstring. Also record in the doctor's limits: in a git worktree `.git` is a file, so the deny entries under `.git/` do not apply and the worktree's real git dir is outside the write roots (commits fail).
- [ ] **Step 3: Add the CI job:** matrix `ubuntu-latest`, `macos-latest`; Node 22 via `actions/setup-node`; `npm install -g @anthropic-ai/sandbox-runtime@0.0.83`; on Linux `apt-get install -y bubblewrap socat ripgrep` and `sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`; run with `ZIRO_REQUIRE_SANDBOX=1` so a skip fails the job.
- [ ] **Step 4: Push the branch and confirm** both matrix legs pass in the Actions run (read it with `gh run view`).
- [ ] **Step 5: Commit** `test(sandbox): escape suite through run_shell; CI on Linux and macOS`.

### Task 6: Docs

**Files:**
- Modify: `docs/audit-log.md` (the `sandbox` field), `AGENTS.md` (map entry for `ziro/sandbox/`), `README.md` safety section, the `configuring-ziro-agents` skill (the `sandbox:` keys, the install line `npm install -g @anthropic-ai/sandbox-runtime`, the protects / does-not-protect table of spec 5)

- [ ] **Step 1: Write the docs.** Copy the table from spec 5 and the three limits from spec 4.2; no em-dashes.
- [ ] **Step 2: Run** `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals -k "doc or skill"` and `grep -rn "—" docs/audit-log.md README.md AGENTS.md` (expected: no new hits).
- [ ] **Step 3: Commit** `docs(sandbox): audit field, safety section, agent config skill`.
