# F53 stages 4 to 7: Windows, remote, `auto`, native backends

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record, for each later stage, what must be true before it starts, and the tasks as far as today's facts fix them.

**Architecture:** Each stage is a separate project with its own gate. **Do not start a stage because this file exists.** When its gate passes, re-check the facts marked "open", then expand that stage into its own plan.

**Tech Stack:** as phase 1; per stage below.

**Spec:** `docs/superpowers/specs/2026-11-15-sandbox-followups-design.md`, section 8.

## Global Constraints

- Backend selection stays in `sandbox/select.py`. No backend name appears in `tools/shell.py`.
- A backend that is unavailable fails closed. No stage adds a path to the host.
- The escape suite in `tests/sandbox/` is the acceptance test. A backend may not skip a case; it may only document a stricter result.
- Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/` or `tests/`.
- Tests: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`; `uv run mypy .`.

## Review Focus

1. Windows reports "sandboxed" while a documented bypass is open (Stage 4, `test_gaps_name_every_known_bypass`).
2. File tools and shell see two different workspaces (Stage 5, `test_file_tools_and_shell_see_one_tree`).
3. `auto` resolves to a weaker backend without saying so (Stage 6, `test_auto_names_its_choice`).
4. A native backend passes because everything is blocked (Stage 7, the positive cases of the escape suite).
5. A remote sandbox outlives its thread and keeps costing money (Stage 5, `test_thread_deletion_deletes_the_sandbox`), or is deleted with work the user has not seen (`test_thread_switch_keeps_the_sandbox`).

---

## Stage 4: Windows through `srt`

**Entry gate, all of:**
- [ ] `srt`'s documentation no longer calls the Windows mode alpha.
- [ ] A trial on `windows-latest` runs `srt windows-install` unattended, and one Git Bash command works.
- [ ] The documented fence bypasses are fixed, or the owner accepts each by name.

**Do now, before the gate (one small docs change):**
- [ ] Document WSL2 as the Windows path: install WSL2, install ziro inside it, `/capability add sandbox`. Check the steps on a real Windows machine. The "not supported on Windows" message already points to WSL.

**Tasks fixed today:**

- [ ] **4.1 Opt-in.** `SandboxConfig.windows: bool = False` (by then it is no longer an alpha). Pass it to `SrtBackend` and to its cache key, or one agent's choice leaks to another. On Windows start `node <srt>/dist/cli.js`, never the npm `srt.cmd`: `cmd.exe` parses a batch file's arguments again, so part of a command's text could run on the host. Test: `test_windows_command_metacharacters_stay_inside`. `SrtBackend._available` on `win32` refuses without it. The `sandbox` section is already dropped from untrusted projects. Tests: `test_windows_refused_without_opt_in`; `test_opt_in_does_nothing_on_linux`; `test_untrusted_project_cannot_opt_in`.
- [ ] **4.2 Gaps.** `srt_gaps` returns a Windows list. Test: `test_gaps_name_every_known_bypass`, against a list kept next to the tested version.
- [ ] **4.3 CI.** Add `windows-latest` to the `sandbox` job. 4.1 is not released until the escape suite passes there.

**Cannot be fixed until the gate passes:**
- Who runs the elevated install, and how ziro detects a stale one after an `srt` upgrade.
- Whether the profile-wide read grant is needed, and so what `deny_read` means there.
- The spawn shape. Phase 1 uses process groups; Windows uses suspended creation and job objects (`tools/shell.py`), and `srt`'s service-side process may sit outside the job.
- The ask shim: descriptor passing differs on Windows. Assume no network prompt in the first version.

## Stage 5: remote execution

**Entry gate, all of:**
- [ ] One named user need and one named provider with a test account.
- [ ] The owner approves workspace transfer by git (spec 8.2).
- [ ] An answer to "who pays for a sandbox that is left running?"

**Interfaces fixed today** (`sandbox/remote.py`):

```python
class ExecResult(NamedTuple): output: str; exit_code: int | None; truncated: bool
class ExecBackend(Protocol):
    name: str
    async def execute(self, command: str, *, cwd: str | None, env: Mapping[str, str], timeout: float) -> ExecResult: ...
    # cwd is a remote path; cancelling the call ends the remote command
    async def upload_files(self, files: Sequence[tuple[str, bytes]]) -> None: ...
    async def download_files(self, paths: Sequence[str]) -> list[tuple[str, bytes]]: ...
    async def delete(self) -> None: ...
class ExecProvider(Protocol):
    async def get_or_create(self, sandbox_id: str) -> ExecBackend: ...
    async def delete(self, sandbox_id: str) -> None: ...   # clean up without starting it again
# entry point group "ziro.exec_backends"; config: sandbox.backend: remote, sandbox.remote.provider: <name>
```

**Tasks fixed today:**

- [ ] **5.1 Protocol and discovery.** Tests: `test_provider_found_by_entry_point`; `test_unknown_provider_fails_closed`; `test_untrusted_project_cannot_choose_a_provider`; `test_backend_kind_remote_never_reaches_wrap`. Today `resolve_backend` returns `srt` for every kind but `template`; an unknown kind must raise.
- [ ] **5.2 In-memory provider for tests**, in `tests/`, used by everything below.
- [ ] **5.3 `run_shell` over `execute`.** One branch in `run_shell`, after `_prep` and before `_register`; `_spawn_shell` must return a process, so it cannot sit there. Host paths map to remote ones in one function. Monitors and the stage 1 surfaces are refused with a remote backend, and `describe` and the doctor say so. Test: `test_monitor_is_refused_not_run_locally`. Tests: `test_exit_code_output_and_truncation_map`; `test_timeout_reports_and_leaves_the_sandbox_usable`; `test_background_and_persistent_are_refused_with_a_reason`; `test_permission_gate_runs_before_execute`.
- [ ] **5.4 Lifecycle.** Sandbox id derived from the **root** thread's id, so a child works in its parent's tree. The sandbox holds the only copy of the edits until the user has reviewed the patch. So delete it only when the thread is deleted for good or after an idle limit the owner set, and never while a patch is unreviewed. Switching threads, quitting and a crash keep it, and the next start lists it. Tests: `test_resume_finds_the_same_sandbox`; `test_thread_switch_keeps_the_sandbox`; `test_thread_deletion_deletes_the_sandbox`; `test_crash_leaves_a_record_that_the_next_start_lists`; `test_unreviewed_patch_blocks_deletion`; `test_child_shares_the_roots_sandbox`; `test_cancel_ends_the_remote_command`.
- [ ] **5.5 Credentials.** The provider's own key stays in ziro. F57 grants are the only secrets that may be sent, and only in `env`, never in the command text or a file. Test: `test_only_granted_secrets_are_uploaded`.

**Cannot be fixed until the gate passes:**
- The file tools. `read_file`, `edit_file`, `grep` and `glob_files` use host paths, fences and snapshots. The remote version depends on whether the provider offers a file API or only `execute`. Required test whatever the answer: `test_file_tools_and_shell_see_one_tree`. Until it passes, these tools are not offered with a remote backend.
- How uncommitted and ignored files travel, and the review step for the patch that comes back.
- Checkpoints and `/undo`, which today snapshot the host tree.

## Stage 6: `auto`

**Entry gate:**
- [ ] At least two backends are usable on one OS. With one, `auto` is only another name for it.
- [ ] A security review per eligible backend in `docs/security/sandbox-<backend>.md`: version, date, reviewer, cases run, accepted gaps.

**Tasks (all fixed today):**

- [ ] **6.1 Eligibility.** `REVIEWED: dict[tuple[str, str], ReviewRecord]`, keyed by backend and OS, in `sandbox/select.py`; `ReviewRecord(version: str, date: str, doc: str)`. Tests: `test_auto_is_a_config_error_without_a_review`; `test_unreviewed_version_or_os_is_not_eligible`; `test_review_doc_exists_for_every_record`.
- [ ] **6.2 Resolution.** `resolve_auto(cfg: ShellConfig) -> SandboxBackend`, order native, then `srt`. Never `template`: it applies no policy, so `network: off` would silently stop working. Resolve once per session, off the event loop, through the live `ready()` probe, and store the choice; `describe` reads it and never probes. Tests: `test_strongest_available_wins`; `test_unavailable_falls_to_the_next_reviewed_one`; `test_none_available_fails_closed`; `test_choice_is_stable_within_a_session`: a backend that breaks later is an error, not a silent change.
- [ ] **6.3 Reporting.** Test: `test_auto_names_its_choice` in the footer, `system_info` and the doctor, for example `sandbox: srt (auto)`.

`backend: null` keeps its phase 1 meaning. Making `auto` the default is a separate owner decision.

## Stage 7: native backends

**Entry gate per OS, all of:**
- [ ] A reason that `srt` cannot meet: users who cannot have Node, or `srt` is abandoned.
- [ ] A named maintainer for that OS.
- [ ] The escape suite accepts a backend parameter (task 7.0).

**Tasks fixed today:**

- [ ] **7.0 Parametrize the escape suite** by backend: `ZIRO_SANDBOX_BACKENDS=srt,native`. Useful for stage 4 as well. Test: the `srt` results do not change.
- [ ] **7.1 Shared pieces.** `sandbox/backends/native_linux.py` and `native_macos.py` implement `SandboxBackend` with `applies_policy = True`, from the same `SandboxPolicy`. Backend names are `bwrap` and `seatbelt`.
- [ ] **7.2 Linux.** `bwrap_argv(policy, *, root, cwd, scratch, inner) -> list[str]`: read-only root, write binds, empty mounts over read denies, new network, PID and IPC namespaces, `--die-with-parent`, plus a seccomp filter against new Unix sockets. Landlock alone is not enough. Tests, golden argv: `test_deny_inside_a_write_root_comes_after_the_bind`; `test_missing_deny_target_is_still_blocked`; `test_symlinked_write_root_is_resolved_first`.
- [ ] **7.3 macOS.** `seatbelt_profile(policy) -> str`, run by `/usr/bin/sandbox-exec`. Tests: `test_paths_are_quoted_against_injection`; `test_git_hooks_and_config_are_denied_through_symlinks`.
- [ ] **7.4 Network.** `off` first, needing no proxy. Ship `off` only; `allowlist` is in the open list below.
- [ ] **7.5 Review and CI.** The suite runs on that OS as a required job for one release while the backend is opt-in. Then stage 6 may list it.

**Cannot be fixed until the gate passes:**
- How the seccomp filter is built and shipped (a compiled filter per architecture, or a Python binding), and its licence.
- Whether Apple still ships `sandbox-exec`, which it has long marked as deprecated.
- Windows. Codex's approach needs separate users and firewall rules, so it needs its own spec. WSL2 stays the answer until then.
- `allowlist`. `srt proxy` is no ready answer: it needs a separate decider, speaks HTTP only, refuses every `CONNECT` unless it is given a CA and then decrypts the traffic (a non-goal, spec 2), and needs a bridge into the new network namespace.
- Globs such as `**/.env` in the read denies, which `bwrap` cannot bind: who expands them, and who removes mount points made for missing targets.
- `test_overwrite_user_root_settings_fails` for a backend that has no settings file.
- A Python port of the proxy. It has to defend against DNS rebinding and needs its own threat model.

## Deviations from the spec
7.4 ships `off` only (spec 8.4 is updated). Stage 7.0 may be done early, because stage 4 also benefits.
