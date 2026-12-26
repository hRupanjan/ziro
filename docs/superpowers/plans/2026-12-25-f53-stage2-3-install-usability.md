# F53 stages 2 and 3: install srt, network prompt, badge, session, plugin bin

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/capability add sandbox` gives a user a pinned private `srt`, and sandbox mode becomes comfortable: a live network prompt, a footer badge, a persistent session and plugin `bin/`.

**Architecture:** One `find_srt()` replaces every `which("srt")`. The shell's sandbox branch becomes one function that both the one-shot and the persistent path call. A small Node shim turns `srt`'s ask callback into JSON lines, and Python answers through the F45 approval queue.

**Tech Stack:** Python 3.11+, pydantic 2, Node 22.12+, `@anthropic-ai/sandbox-runtime` 0.0.83, Textual.

**Spec:** `docs/superpowers/specs/2026-11-15-sandbox-followups-design.md`, sections 5 and 6 (cited as "spec N").

## Global Constraints

- Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/` or `tests/`.
- Fail closed: any doubt about a network question is a deny, any doubt about the backend is `SandboxUnavailable`.
- Nothing is installed globally. Nothing is installed without the user running the capability command.
- The user root stays outside every sandbox write root.
- No stdout or stderr from the graph background thread. `RunnableConfig` is annotated exactly `RunnableConfig`.
- Tests: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`. Types: `uv run mypy .`.
- Snapshots are regenerated on Linux only. No em-dashes in user-facing text.
- The escape suite needs a kernel that allows nested user namespaces. If the local machine refuses, CI is the proof; say so in the PR.

## Review Focus

1. The sandboxed command answers its own question (Task 5, `test_command_cannot_reach_the_ask_channel`).
2. A question left hanging holds the command or the turn forever (Task 6, `test_unanswered_question_is_denied_after_the_deadline`).
3. The mode flips to `sandbox` when `bwrap` is missing, or a mode is reported that is not in effect (Task 3, `test_mode_is_not_flipped_when_unavailable`, `test_hidden_flip_is_a_failed_step`).
4. One caller still uses the `PATH` copy while another uses the private one (Task 1, `test_no_other_module_looks_up_srt`).
5. "Always" lands in a project file, or an untrusted project supplies it, or a project's hosts leak into the user layer (Task 6, `test_always_never_copies_project_domains`).

---

### Task 1: One `srt` lookup

**Files:** Create `sandbox/locate.py`. Modify `sandbox/select.py`, `sandbox/backends/srt.py`, `sandbox/policy.py`. Test `tests/test_sandbox_locate.py`, `tests/test_sandbox_srt.py`.

**Interfaces:**
- Produces: `TESTED_SRT: str` (moved here, re-exported by the backend); `private_srt_dir(user_root: Path) -> Path` = `<user root>/srt/<TESTED_SRT>`; `private_srt(user_root: Path) -> Path | None` (the executable at `node_modules/.bin/srt`, or `None`); `find_srt(user_root: Path) -> str | None`.

- [ ] **Step 1: failing tests**
  - `test_private_copy_wins_over_path`: both exist, `find_srt` returns the private one.
  - `test_falls_back_to_path`, `test_none_when_neither_exists`.
  - `test_a_private_copy_that_is_not_executable_is_ignored`.
  - `test_user_root_srt_dir_is_readable_in_the_policy`: `build_policy` with a `srt/` child does not list it in `deny_read`, and still lists `sandbox`.
  - `test_no_other_module_looks_up_srt`: scan the `ziro` sources; the text `which("srt")` occurs only in `sandbox/locate.py`.
  - `test_an_install_during_the_session_is_picked_up`: no `srt`, then create the private copy; `resolve_backend(cfg)` returns a backend whose `available()` is ok, without a cache reset.
- [ ] **Step 2:** `uv run pytest tests/test_sandbox_locate.py -q`. Expect FAIL (module missing).
- [ ] **Step 3: implement.** Replace the four lookups. Add `"srt"` to `USER_ROOT_READABLE`. `policy_refusal` keeps refusing an `srt` inside a write root.
- [ ] **Step 4:** the new tests and `tests/test_sandbox_*.py` PASS.
- [ ] **Step 5:** commit `feat(sandbox): one srt lookup that prefers a private install (F53)`.

### Task 2: Pinned private install

**Files:** Create `sandbox/srt_pkg/package.json`, `sandbox/srt_pkg/package-lock.json`, `sandbox/install.py`. Modify `.github/workflows/tests.yml`, `tests/srt_support.py`, `tests/sandbox/conftest.py`, `tests/sandbox/test_escape.py`. Test `tests/test_sandbox_install.py`.

**Interfaces:**
- Consumes: Task 1.
- Produces: `class SrtInstallError(RuntimeError)`; `install_srt(user_root: Path, *, timeout_s: float = 180) -> Path` (blocking, idempotent); `missing_os_tools() -> list[str]`; `os_install_hint(missing: list[str]) -> str`.

- [ ] **Step 1: failing tests** (a fake `npm` script in the style of `tests/srt_support.py`)
  - `test_runs_npm_ci_with_ignore_scripts`: argv is `npm ci --ignore-scripts --no-audit --no-fund`; cwd is a temporary sibling of the target.
  - `test_target_appears_only_after_the_version_check`: the fake `srt` prints the wrong version; raises, and the target does not exist.
  - `test_failed_npm_leaves_no_partial_install`: non-zero exit; raises with the last stderr lines; temporary directory removed.
  - `test_existing_good_install_is_kept`: a second call starts no process.
  - `test_two_installs_at_once_end_with_one_good_copy`: two threads; both return the same path.
  - `test_npm_environment_has_no_ziro_secrets`: `ANTHROPIC_API_KEY` set in the parent is absent in the child.
  - `test_lockfile_pins_the_tested_version`: version in the lockfile equals `TESTED_SRT`, and every package has `integrity`.
  - `test_package_data_is_in_the_wheel`: `importlib.resources.files("ziro.sandbox")` finds both JSON files.
  - `test_hint_names_only_missing_tools`: missing `socat` on Debian gives `sudo apt-get install socat`; Fedora `dnf`, Arch `pacman`, macOS needs none of the three; unknown distribution gives the package names alone.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** Reuse the allowlisted environment that `plugins/node_deps.py` builds for npm, and its process-group kill on timeout. Read the distribution from `/etc/os-release` `ID` and `ID_LIKE`. The rename handles "target already exists" by keeping the existing copy.
- [ ] **Step 4:** PASS. Build the wheel with `uv build --package ziro-core` and list it to confirm the JSON files.
- [ ] **Step 5:** in the CI `sandbox` job, replace the global `npm install -g` with a call to `install_srt` into a directory under `RUNNER_TEMP`, and export that directory as `ZIRO_TEST_SRT_ROOT`. Every escape test has a fresh user root, so `find_srt` would find nothing there. Add `place_private_srt(user_root: Path) -> None` to `tests/srt_support.py`: when the variable is set, it recreates `<that dir>/srt/<TESTED_SRT>` under `user_root` with `shutil.copytree(symlinks=True)`, hard links first, a plain copy across file systems; when unset it does nothing, and a developer's `PATH` copy is used. Call it in `_probe()` in `conftest.py` (for its `user-root`) and in `_harness()` in `test_escape.py`.
  - `test_suite_runs_the_private_copy` (escape suite): with the variable set, `find_srt(user_root)` is below that test's user root, and a sandboxed `true` returns `exit_code=0`. The CI job has no global `srt`, so a missed fixture fails.
- [ ] **Step 6:** commit `feat(sandbox): install a pinned srt under the user root (F53)`.

### Task 3: The `sandbox` capability

**Files:** Modify `capabilities/models.py`, `capabilities/manager.py`, `capabilities/builtins.py`, `sandbox/backends/srt.py` (install text), `config_doctor/checks.py`, `packages/ziro-cli/src/ziro_cli/commands/builtins.py:239-256` (`_fmt_steps` prints only the step's kind; print its text too, and guided steps also when nothing is pending). Test `tests/test_capability_sandbox.py`.

**Interfaces:**
- Produces: `NpmInstall(package: str, version: str, install: Callable[[Path], Path], present: Callable[[Path], bool])`, frozen; `Capability.npm: NpmInstall | None = None`; `Capability.ready_check: Callable[[CapabilityContext], str | None] | None = None` (a reason means do not flip the policy). For `SANDBOX` it runs the live `ready()` probe with this agent's real policy: `available()` only looks for programs, and on Ubuntu 24.04 it passes while every command fails; `Step.kind` gains `"npm"`; `PolicyPatch.effective: Callable[[AgentProfile], object] | None = None` (reads the value the runtime will use; `None` keeps today's behaviour); `deciding_file(profile, section: str, key: str) -> Path | None` in `capabilities/manager.py`; `SANDBOX` with policy target `PolicyPatch("shell_policy.yaml", "mode", "sandbox", "host", effective=lambda p: p.load_shell_config().mode)`.

- [ ] **Step 1: failing tests**
  - `test_add_installs_then_flips_the_mode`: steps are `npm`, `policy`, `hotload` in that order; `shell.mode` is `sandbox`.
  - `test_mode_is_not_flipped_when_unavailable`: `ready_check` returns "bwrap is not installed"; no `policy` step; one `guided` step with the OS command; `shell.mode` unchanged.
  - `test_static_check_passes_but_the_probe_fails`: no flip, and the reason is shown.
  - `test_add_and_remove_change_the_live_shell`: on one live registry, the next command after `add` runs under `srt` and the next one after `remove` on the host.
  - `test_command_output_shows_step_texts`.
  - `test_missing_node_is_guided_not_an_exception`.
  - `test_install_failure_is_a_failed_step_and_no_flip`.
  - `test_remove_sets_host_and_says_so`: mode is `host`; a step text contains `commands now run on the host`; the files remain.
  - `test_hidden_flip_is_a_failed_step`: the same layer's `agents/<id>/settings.yaml` has a `shell:` section with `mode: host`; `add` returns a `policy` step with `ok=False` that names that file; the split file is back to its earlier content (or absent).
  - `test_remove_in_an_untrusted_project_reports_the_real_mode`: the user layer says `sandbox`, the project is untrusted; `mode: host` is dropped by `TIGHTEN_ONLY_VALUES`; the step fails, names the user file, and no text says that commands run on the host.
  - `test_flavour_override_is_named`: a flavour sets `mode`; the failed step names the flavour's file.
  - `test_windows_points_to_wsl`: a `guided` step mentions WSL2; nothing is installed.
  - `test_other_capabilities_are_unchanged`: existing capability tests pass unedited.
  - `test_unavailable_message_names_the_capability`: the "not installed" reason says `run /capability add sandbox`.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** `detect()` counts npm presence in `deps_present`. `_apply_policy` with `effective` set writes, re-reads, and compares. On a mismatch it restores the file, so a hidden value cannot take effect later, and returns a failed step: `shell.mode is still <mode>: <file> decides it. Change it there.` The "now run on the host" text is added only after a match. The live `run_shell` keeps the config it was made with (`tools/shell.py:1086`), and `register_optional_tool` skips a namespace that is present. So `SANDBOX` has `_on_enable` and `_on_disable`: each unregisters `shell`, registers it again and closes the thread's bash session. Without that the footer would say `srt` while commands still run on the host. #255 (merged) changed only the environment gate in `capabilities/manager.py`; keep it.
- [ ] **Step 4:** PASS, plus the capability and doctor suites. `uv run mypy .`.
- [ ] **Step 5:** commit `feat(capabilities): add the sandbox capability (F53)`.

### Task 4: One wrapping function; plugin `bin/`; persistent session

**Files:** Modify `tools/shell.py`, `sandbox/select.py`, `plugins/monitors.py`. Test `tests/test_shell_sandbox_session.py`, `tests/test_sandbox_fail_closed.py`, `tests/sandbox/test_escape.py`.

**Interfaces:**
- Produces: `PreparedSpawn(argv: list[str], env: dict[str, str], policy_key: str, pass_fds: tuple[int, ...] = ())`; `async prepare_sandboxed(cfg: ShellConfig, argv: list[str], *, root: Path, cwd: str | None, scratch: str, env: dict[str, str]) -> PreparedSpawn` in `tools/shell.py`, holding what is now lines 1022 to 1069; `host_paths_visible(cfg: ShellConfig) -> bool` in `sandbox/select.py` (host mode, or backend `srt`); `PersistentBashSession(..., prepared: PreparedSpawn | None = None)`; `matches(env, policy_key: str = "")`.

- [ ] **Step 1: failing tests**
  - `test_one_shot_argv_is_unchanged`: the argv for a sandboxed one-shot command equals the phase 1 argv, byte for byte.
  - `test_persistent_session_is_wrapped`: the spawned argv starts with the `srt` path and ends with `bash -l`.
  - `test_cd_and_export_survive_under_srt` (escape suite).
  - `test_policy_change_restarts_the_session_and_says_so`: change `allowed_domains`; new process; output contains `sandbox settings changed`.
  - `test_template_backend_keeps_one_shot`: with `backend: template`, no persistent session.
  - `test_unavailable_backend_never_starts_a_session`: raises `SandboxUnavailable`; no process; no entry in `_SESSIONS`.
  - `test_session_cannot_write_outside` and `test_session_cannot_read_ssh` (escape suite).
  - `test_plugin_bin_on_path_under_srt` (also with a login profile that resets `PATH`), `test_plugin_bin_skipped_under_template`, and both again for monitors.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** Extract first and run the phase 1 tests before adding anything. Then replace the four `mode == "sandbox"` path checks with `host_paths_visible`, and a fifth in `_path_export` (`tools/shell.py:161`); the sandbox branch must also wrap the command with `_plugin_path_command`, as the host branch does. `policy_key` is the settings file hash.
- [ ] **Step 4:** PASS.
- [ ] **Step 5:** commit `feat(sandbox): persistent session and plugin bin under srt (F53)`.

### Task 5: The ask shim

The `paths` filters in `.github/workflows/tests.yml` list no `.json` or `.mjs`. In the first PR that adds the lockfile or the shim, add `packages/**/sandbox/**` to both filters, or a change to them skips the escape suite.

**Files:** Create `sandbox/shim/ask.mjs`, `sandbox/ask.py`. Test `tests/test_sandbox_ask.py`, `tests/sandbox/test_ask_escape.py`.

**Interfaces:**
- Shim command line: `node ask.mjs <srt dist/index.js> <settings.json> <question fd> <answer fd> -- <argv...>`.
- Question line: `{"id": int, "host": str, "port": int}`. Answer line: `{"id": int, "allow": bool}`.
- Produces: `Decider = Callable[[str, int], Awaitable[bool]]`; `class AskChannel` with `argv(srt_root: Path, settings: Path, inner: list[str]) -> list[str]`, `begin(decide: Decider) -> None` and `end() -> None` around each command (`begin` clears the answers, the count and `denied`; between them every question is denied), `pass_fds: tuple[int, int]`, `async serve(decide: Decider) -> None`, `close() -> None` (denies what is pending and everything later; safe to call twice); `denied: list[str]` of refused hosts.
- `ask_supported(user_root: Path) -> bool`: true only for the private copy at `TESTED_SRT`, on POSIX.

- [ ] **Step 1: failing tests**
  - `test_answer_reaches_the_matching_question`: two ids answered in reverse order.
  - `test_malformed_question_is_ignored_and_the_channel_survives`; `test_oversized_line_closes_the_channel` (64 KiB).
  - `test_shim_outside_every_write_root`: ziro installed inside the workspace (a project `.venv`); the shim that runs is the copy under the user root, and it is replaced when it differs from the packaged one.
  - `test_background_leftover_cannot_ask_between_commands`; `test_allow_once_ends_with_its_command`: both on a persistent session.
  - `test_decider_exception_is_a_deny`.
  - `test_same_host_asked_twice_calls_the_decider_once`.
  - `test_closing_the_channel_denies_what_is_pending`.
  - `test_questions_after_close_are_denied_and_the_command_lives` (real shim): close the channel while the command runs; its next request is refused at once, and the command still exits normally.
  - `test_not_supported_with_a_path_copy`.
  - Escape suite: `test_command_cannot_reach_the_ask_channel` (with 30 descriptors already open in the parent, so the channel gets high numbers; the command lists its descriptors and tries to write an allow line to each number from 3 to 64 and to `/proc/self/fd/<n>`; the request stays refused); `test_allow_lets_the_same_request_through` (a local HTTP server, `curl --noproxy '' http://localhost:<port>`; no skip in CI); `test_shim_applies_the_same_filesystem_rules` (one phase 1 write escape and one read escape, run through the shim); `test_exit_code_and_signals_pass_through` (exit 7 gives 7; killing the group leaves no child).
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** The shim calls `SandboxManager.initialize(settings, callback)`, `wrapWithSandboxArgv(quoted command)`, spawns the command, then calls `reset()`. **The spawn's `stdio` array puts a `/dev/null` descriptor into both channel slots**, as `srt`'s own `sandboxedStdio` does. Leaving them out is not enough: Node stops closing descriptors at the first gap above 15, so a command in a busy process inherits the channel and can approve itself through `/proc/self/fd`. The shim checks the settings with `SandboxRuntimeConfigSchema.parse`, as the command line does. `install_srt` copies the shim to `<user root>/srt/<version>/`, and `argv` uses only that copy: the packaged file can lie in a write root, where one command could rewrite what the next one runs on the host. End of file on the answer descriptor, or a failed write to the question descriptor, resolves every pending and every later question to `false`; it never ends the command. It prints nothing itself. Quote argv with `srt`'s own quoting module as its CLI does.
- [ ] **Step 4:** PASS. State in the PR which escape tests ran only in CI.
- [ ] **Step 5:** commit `feat(sandbox): ask shim over the srt library (F53)`.

### Task 6: Wire the prompt into `run_shell`

**Files:** Create `core/wait_clock.py`. Modify `tools/shell.py`, `sandbox/ask.py`, `sandbox/select.py`, `graph/interrupts.py`, `packages/ziro-cli/src/ziro_cli/tui/modals.py` (:177-182), `subagents/orchestrator.py`. Test `tests/test_shell_network_prompt.py`, `tests/test_interrupts.py`, `tests/test_tui.py`.

**Interfaces:**
- Consumes: `prepare_sandboxed`, `AskChannel`, `arequest_permission` (`graph/interrupts.py:309`).
- Produces: `make_decider(config: RunnableConfig, agent_id: str, thread_id: str, *, deadline_s: float = 60) -> Decider`; `thread_domains(thread_id: str) -> set[str]`; `clear_thread_domains(thread_id: str) -> None` (called where the bash session of a thread is closed); `persist_allowed_domain(agent_id: str, host: str) -> Path` (the file written). `prepare_sandboxed` gains `channel: AskChannel | None = None`.
- `InterruptRequest.session_hint: str | None = None`; `arequest_permission(..., session_hint: str | None = None)`. Both renderers show it in place of the fixed "Allow every call of this tool" sentence; `None` keeps that sentence.
- `core/wait_clock.py`: `WaitClock` moved from `subagents/orchestrator.py:82` (re-exported there), and `async wait_active(done: Awaitable[object], clock: WaitClock, timeout_s: float) -> bool`, the loop that `await_with_wait_clock` (:1696) now holds and then calls. `True` means the time ran out; `done` is not cancelled.

- [ ] **Step 1: failing tests**
  - `test_asks_only_with_allowlist_and_interactive`: parametrized over `off`, headless, background command, monitor, `PATH` copy: no channel in any of them.
  - `test_request_text_shows_host_port_and_command`; `test_unicode_host_is_shown_as_ascii`.
  - `test_allow_once_asks_again_on_the_next_command`; `test_allow_session_does_not_ask_again_in_the_thread`; `test_another_thread_still_asks`.
  - `test_always_writes_the_user_file_in_effect`: parametrized. With a `sandbox:` section in `<user root>/agents/<id>/settings.yaml`, the host is added there, other sections keep their values, and no split file appears. Without one, `sandbox_policy.yaml` beside it is written. In both cases a freshly loaded profile outside any project allows the host, and it is listed once.
  - `test_always_never_copies_project_domains`: a trusted project lists `internal.example`; after "always" for `pypi.org` the user file has `pypi.org` and not `internal.example`; project files are byte-identical.
  - `test_always_applies_in_this_session`: the next command reaches the host without a question, with the same tool object and no rebuild.
  - `test_session_hint_replaces_the_all_calls_text`: in the TUI modal and in `render_interactive`, the text is `Allow example.com for this thread only.` and `Allow every call of this tool` is absent; a request without a hint shows the old text.
  - `test_always_overridden_by_a_project_layer_falls_back_to_the_thread`: the host is allowed for the thread and the result text says why it was not permanent.
  - `test_unanswered_question_is_denied_after_the_deadline`; `test_turn_cancel_denies_at_once`.
  - `test_open_question_does_not_use_the_command_timeout`: `timeout_s` 1, a question answered after 2 s; the one-shot command finishes and is not detached. The same for a persistent session, which is still the same process afterwards.
  - `test_time_before_and_after_a_question_still_counts`: the command times out once its active time passes `timeout_s`.
  - `test_question_limit_per_command`: the 11th host in one command is denied without a prompt, so a command cannot hold off its timeout forever.
  - `test_detach_closes_the_ask_channel`: a one-shot command times out and detaches; a later request is refused at once, no prompt appears, the command keeps running, and the notice says that new hosts will be refused.
  - `test_killed_command_closes_its_channel`: no descriptor and no pending question is left.
  - `test_child_question_names_the_child`: the queue item has `depth == 1`.
  - `test_denied_host_is_named_in_the_result`: contains `[sandbox: network access to example.com was denied]`.
  - `test_cancelled_persistent_command_starts_a_fresh_session`: cancel a sandboxed command; the next one starts with new descriptors.
  - `test_only_a_human_answer_allows`: no consumer and `CHAT_ONCE_INTERRUPT_DEFAULT=allow` gives a deny.
  - `test_always_not_offered_for_a_host_srt_rejects`: `intranet`, `2852039166`; `Example.com.` is stored as `example.com`. One bad entry makes `srt` refuse the whole file, and every later command with it.
  - `test_first_always_does_not_restart_the_session`.
  - `test_persistent_session_uses_the_current_calls_decider`: a question in the second command goes to the second call's config.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** Tool name in the request is `shell:network`, with args `{host, port, command}`. Normalise the host (lower case, no trailing dot) and validate it with one strict pattern before it is shown or stored; offer `allow_always` only for a host that `srt`'s own `isValidAllowedDomainEntry` accepts. Accept an answer only when its `source` is `human`. A sandboxed session leaves `_SESSIONS` on any `BaseException`: after a cancel it would restart with closed descriptors. Add `locks` to `USER_ROOT_DENY`, or the first write of a setting changes the policy hash.
  - `persist_allowed_domain`: merge the `sandbox` lists of the layers below the project (bundled and user), add the host, and write to the user file in effect: `settings_io.write_section` when the user's agent `settings.yaml` has a `sandbox` section (it keeps values but drops comments, like every config writer here), else the split file. Then load a fresh profile; if the host is missing from the merged list, a higher layer replaces it, and the result text names that.
  - "Always" also adds the host to `thread_domains`. That is what makes it work now: `run_shell` closes over its config, and no cache clearing would change that. The decider checks `thread_domains` first.
  - `run_shell` creates one `WaitClock` per command. The decider opens it when a question goes out and closes it in `finally`. `wait_active` replaces `asyncio.wait_for` for the one-shot wait (`tools/shell.py`, after `_register`) and in `PersistentBashSession._run_locked`; both cancel their reader on timeout as today.
  - Whoever sets `bg.detached = True` closes the channel first. At most 10 questions per command.
- [ ] **Step 4:** PASS, plus `tests/test_sandbox_*.py` and the approval queue tests. `uv run mypy .`.
- [ ] **Step 5:** commit `feat(sandbox): ask before reaching an unlisted host (F53)`.

### Task 7: Footer badge

**Files:** Modify `packages/ziro-cli/src/ziro_cli/tui/store.py`, `packages/ziro-cli/src/ziro_cli/tui/widgets.py` (`StatusFooter`, :915), the call site that fills the session fields, `sandbox/select.py`. Test the footer test module and its snapshots.

**Interfaces:** Produces `badge(shell_cfg: ShellConfig | None) -> str` in `sandbox/select.py`: `""`, `"sandbox: off"`, `"sandbox: srt"` or `"sandbox: template"`; `UIStore.sandbox: reactive[str]`.

- [ ] **Step 1: failing tests**
  - `test_badge_values`: parametrized; shell disabled gives `""`.
  - `test_footer_updates_when_the_agent_changes`.
  - `test_footer_updates_after_capability_add`.
  - `test_narrow_footer_drops_the_model_before_the_badge`: at 60 columns the badge is still visible.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement**, then regenerate snapshots on Linux and look at the diff.
- [ ] **Step 4:** PASS. Commit `feat(tui): show the sandbox state in the footer (F53)`.

### Task 8: Docs and release check

**Files:** Modify `README.md`, `AGENTS.md`, the shipped `configuring-ziro-agents` skill.

- [ ] Document: the install command, what it does not install, the four prompt answers, where "always" is stored, WSL2 for Windows, and that a `PATH` copy gives no prompt.
- [ ] Full test command and `uv run mypy .` pass. Then drive one real session: install, blocked host, allow for thread, second request without a question, `/capability remove sandbox`.
- [ ] Commit `docs: sandbox install and network prompt (F53)`.

## Deviations from the spec
None planned. If the escape suite shows that the shim is weaker than the `srt` command line in any case, stop after Task 4, ship Tasks 1 to 4 and 7, and report: the prompt is the only part that depends on the shim.
