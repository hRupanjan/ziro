# Correctness Follow-ups (#126, #177, #183, #184, #242, #244) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the real defects left in the six issues: a child process that outlives a hangup, a fork that loses its media, a file lock that gives up, tool names that change, and the small items. Record the decisions for the rest.

**Architecture:** Each task is one PR or one commit in a small stack, and none depends on another unless it says so. Fixes go in the shared function (`proctree`, `fileio`, `bound_tools`, the hook matcher), not at the call sites.

**Tech Stack:** Python 3.11, LangGraph, psutil, pytest, mypy. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-25-open-issues-design.md` sections 2, 5.4 to 5.6 and 5.8.

Paths are relative to `packages/ziro-core/src/ziro/` unless they start with `tests/`, `apps/`, `packages/` or `docs/`.

## Global Constraints

- Never write stdout or stderr from the graph background thread. Never call the logger from a signal handler.
- Never use `pthread_sigmask` or `preexec_fn` around a spawn.
- On Windows a child starts suspended, is adopted into a job, then resumed. Keep that order.
- Delete media or transcripts only when no index entry points at them.
- An existing hook matcher or permission rule that matches today still matches.
- `RunnableConfig` annotated exactly. No em-dashes in user-facing text.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- One branch per task, `fix/<short-name>`, off master. Before a push, check that the gh account matches `git config user.email`.

## Review Focus

1. **A signal that is swallowed.** The handler defers while the main thread is spawning, and the spawn then raises. Expected: the signal is sent again on every way out. Test: Task 1 `test_deferred_signal_redelivered_when_spawn_fails`.
2. **Exit blocked by a stuck spawn.** A worker hangs inside the spawn. Expected: the handler goes on after 1 s. Test: Task 1 `test_handler_wait_is_bounded`.
3. **A fork of a thread that was never indexed.** The SDK can fork one, and a rule of "refuse if the entry is missing" would break it. Expected: it still works. Test: Task 2 `test_fork_of_unindexed_thread_still_works`.
4. **A lock wait that hides a real error.** Expected: only contention is retried; a permission error behaves as today. Test: Task 3 `test_non_contention_error_not_retried`.
5. **A tool renamed in the middle of a thread.** History holds calls under the bare name; a second tool that shares it then registers, so `resolve_qualified_name` returns None. Expected: a call under the bare name still runs when exactly one active tool has it, gated on its qualified name. Tests: Task 4 `test_call_under_old_bare_name_still_resolves`, `test_old_bare_name_gated_on_qualified_name`.

---

### Task 1: No child survives a signal during its spawn (#177)

**Files:**
- Modify: `core/proctree.py` (beside `track`), `lsp/process.py:33-66` (`_shutdown_live`, `_kill_live_now`, `_chain_signal`)
- Modify: `plugins/fetchers.py:349-368` and `:683-696`, `hooks/cc.py:872-879`, `plugins/node_deps.py:749-762`, `plugins/monitors.py` (the spawn task and `track` at `:1740`), `tools/mcp_client.py:195-198`, `sandbox/backends/srt.py:85-115`
- Test: `tests/test_proctree_spawning.py`

**Interfaces:**
- Produces: `spawning() -> ContextManager[None]`. It counts spawns in flight per thread under `_LOCK`. A site wraps the spawn, the Windows `adopt`, and `track`, and nothing else.
- Produces: `defer_signal(sig: int) -> bool`: True when the calling thread is inside `spawning()`; it records `sig`. Leaving the outermost `spawning()` of that thread calls `signal.raise_signal(sig)`, from a `finally`. The order matters: lower the count, release `_LOCK`, and only then take and raise the pending signals. Checking first would lose a signal that arrives in between. Test: `test_signal_between_exit_and_check_is_not_lost`.
- Produces: `wait_spawns(timeout: float = 1.0) -> None`: returns when no other thread is spawning, or at the timeout. It polls; it takes no condition variable, because a handler may have interrupted the holder.
- `_chain_signal`'s handler starts with `if proctree.defer_signal(sig): return`.
- `cancel_session()` sets the flag, waits with `wait_spawns()`, then kills. `track` already kills a child that arrives after the flag, so a spawn that ends within the wait is covered.
- The `srt` probe calls `track` and `untrack`. If `track` returns False, treat the probe as failed.

Asyncio sites (`monitors.py`, `mcp_client.py`): the event loop runs other tasks while a spawn is awaited. The count is per thread, so a signal is deferred until that spawn ends, which needs the loop to keep running; it does, since the handler returned. A monitor's `track` may run in a different task from its spawn: put `spawning()` and `track` together inside the spawn task, and keep its cancel callback.

`lsp/server.py` needs it too: `kill_now` sees only `self._proc`, which is set at `:362`, after the spawn at `:352`. Wrap from the spawn through that assignment, and add it to the site test.

- [ ] **Step 1: Write the failing tests.** Each runs a helper script in a child interpreter that resets SIGHUP to the default, installs the hooks, and holds for 1 s between the spawn and `track` through a patched `track`. Use `wait_gone` from `tests/proc_support.py` (CI plan, Task 1); if that has not landed, import it from `tests/test_integration_fix_processes.py`.
  - `test_signal_in_main_thread_mid_spawn_leaves_no_child`, for SIGHUP and SIGTERM.
  - `test_signal_with_worker_mid_spawn_leaves_no_child`, same signals.
  - `test_every_spawn_site_is_guarded`: parametrized over the listed sites; replace the spawn call with one that asserts the thread is inside `spawning()`.
  - `test_deferred_signal_redelivered_when_spawn_fails`: the spawn raises `OSError`; the process still ends by the signal.
  - `test_handler_wait_is_bounded`: a worker stays in `spawning()`; `cancel_session()` returns within 5 s.
  - `test_nested_spawning_redelivers_once`.
- [ ] **Step 2: Run.** Expected: the two "leaves no child" tests FAIL with a live pid.
- [ ] **Step 3: Implement** the helpers, then the sites.
- [ ] **Step 4: Run** the file 30 times, plus `tests/test_integration_fix_processes.py`. Expected: PASS.
- [ ] **Step 5: Windows check.** Run the suite on the Windows job (CI plan, Task 6) or a Windows machine before merging. SIGHUP tests skip there; the site test must run.
- [ ] **Step 6: Commit** `fix(proc): a signal during a spawn leaves no child behind`. Closes #177.

### Task 2: A fork and a delete cannot lose media (#234)

**Files:**
- Modify: `state/threads_index.py:228-260` (`fork_entry`), `state/fork.py:153-195` (`fork_thread`), `memory/checkpointer.py:235-282` (`delete_thread`)
- Test: `tests/test_session_fork.py`, `tests/test_threads_index_fork.py`

**Interfaces:**
- `fork_thread` notes whether the source has an index entry before it reads the checkpoint, and passes `require_source: bool` to `fork_entry`.
- `fork_entry(..., require_source: bool = False)` raises `KeyError(source)` inside `_edit()` when it is required and gone. `fork_thread` turns that into `ForkRefused(UNKNOWN_THREAD.format(...))`, after the existing cleanup of the new checkpoint. `_edit` writes nothing when its body raises.
- `delete_thread` calls `delete_entry(thread_id)` right after it reads `fork_ancestors`, before it reads `fork_sources()`. A fork then either finished first, and is seen in `fork_sources()`, or finds the entry gone, and is refused.
- Its return value stays "whether the entry existed". `load_index()` no longer holds the thread, so the `- {thread_id}` stays harmless.

- [ ] **Step 1: Write the failing tests**
  - `test_fork_refused_when_source_deleted_midway`: delete the source from inside a patched `aput`. The fork raises `ForkRefused`, and neither an entry nor a checkpoint is left.
  - `test_delete_keeps_media_when_fork_lands_first`: run `fork_entry` just before the delete drops the entry; the media stays.
  - `test_fork_of_unindexed_thread_still_works`.
  - `test_delete_return_value_unchanged`: True for an indexed thread, False otherwise.
- [ ] **Step 2: Run.** Expected: the first FAILS.
- [ ] **Step 3: Implement. Step 4: Run** all fork, delete and media tests. Expected: PASS.
- [ ] **Step 5: Commit** `fix(fork): a fork racing a delete is refused, not left without its media`.

### Task 3: The Windows file lock waits (#234)

**Files:**
- Modify: `state/fileio.py:184-203`
- Test: `tests/test_file_lock.py`

**Interfaces:**
- Produces: `_lock_windows(fd: int, locking: Callable[[int, int, int], None], mode: int) -> None`: loops until `locking` succeeds; retries `OSError` with `errno` in `{EDEADLK, EACCES}` (on Windows `EDEADLOCK` is 36, the same value as `errno.EDEADLK` there; confirm on a Windows machine) and raises any other. Passing `locking` in lets Linux test it.
- This matches POSIX, where `flock` blocks with no limit.
- `EACCES` is ambiguous. If a real permission failure can reach this call, on an open descriptor, limit the `EACCES` retries to 60 s.

- `plugins/installer.py:230` has the same fault: it gives up after about 10 s and writes unlocked. Use the helper there too.

- [ ] **Step 1: Write the failing tests** `test_contention_retried_until_acquired` (a fake that fails three times), `test_non_contention_error_not_retried` (`EINVAL` raises at once), and, for Windows only, `test_second_process_waits_past_ten_seconds` (a child holds the lock for 12 s).
- [ ] **Step 2: Run. Step 3: Implement. Step 4: Run** on Linux and Windows. Expected: PASS.
- [ ] **Step 5: Commit** `fix(state): the Windows file lock waits instead of writing unlocked`.

### Task 4: Stable tool names and honest lookups (#229)

**Files:**
- Modify: `graph/nodes.py:77-99` (`bound_tools`), `tools/registry.py:155-160`, `tools/meta_tools.py:70-111`, `hooks/registry.py:36-41` and `matches_ctx`, `HookContext`
- Modify: `apps/docs` hooks page (matcher wording)
- Test: `tests/test_bound_tools.py`, `tests/test_child_graph_bound_tools.py`, the existing hook tests

**Interfaces:**
- `bound_tools` keeps its signature and return type. A loaded tool is aliased when its bare name is a built-in's, or when two or more descriptors in the whole registry share it. If the alias is also taken, append `_2`, `_3` and so on, in the order of qualified names. Work out the aliases over **all** descriptors in the registry, not the active ones; otherwise loading `a:b_c` would take the name `a_b_c` from `a_b:c`, and an old call would reach another tool. Nothing is dropped.
- The name still changes when a server with a clashing tool connects or leaves. So the tool node's alias loop (`graph/nodes.py:1318-1330`) also maps a bare name that is not already in `tool_map` when exactly one ACTIVE tool has it. Fill `tool_map`, `invoke_name_map` and `qualified_name_map` together, so the permission gate (`:1450`) runs on the qualified name. Do not use `registry.resolve_qualified_name` for this: it searches the whole registry and returns None in the very case that caused the rename. Two active tools with the name: leave it unmapped, an error as now. A built-in's bare name is already in `tool_map` and keeps its tool.
- Produces: `ToolRegistry.matches(name: str) -> list[str]`, the qualified names for a raw or qualified input, compared with `descriptor.name`, so a plugin tool (`plug:srv:search`) is found as well. `resolve_qualified_name` uses it and behaves as before.
- `load_tools` adds `Ambiguous (use a qualified name): lookup -> crm:lookup, erp:lookup`. List only names the policy allows. `search_tools` and `unload_tools` resolve names the same way and say the same, instead of "not found".
- Hooks: `matches(tool_name: str | None, qualified_name: str | None = None) -> bool` is true when the called name, the qualified name or the tool's original bare name (`ToolDescriptor.name`, carried in `HookContext`) matches the glob. The third is needed because this task renames more tools: a deny hook on `search` must still stop a tool now offered as `gh_search`. Pass all three from `matches_ctx`. Subscribers need no change: `deciders` and `lifecycle_event` already pass the qualified name (`hooks/events.py:79,214`). Leave the Claude Code branch (`spec.cc`) and `code_hook_matches` alone.

A negated glob such as `[!r]*` can now match through the qualified name where it did not before. Note it in the PR.

- [ ] **Step 1: Write the failing tests**
  - `test_name_stable_when_clashing_tool_loads`: the bound name of `crm:lookup` is the same with and without `erp:lookup` active.
  - `test_unique_tool_keeps_bare_name`.
  - `test_alias_collision_keeps_both`: `a:b_c` and `a_b:c` with aliases that both give `a_b_c`; register a second `b_c` and a second `c` as well, or nothing is aliased. The names are the same with one of them active and with both.
  - `test_call_under_old_bare_name_still_resolves`: `crm:lookup` is active, `erp:lookup` is registered but not active; a call to `lookup` runs the `crm` tool.
  - `test_old_bare_name_gated_on_qualified_name`: the same setup with `deny: ["crm:*"]`; the call is blocked.
  - `test_old_bare_name_with_two_active_tools_refused` and `test_old_name_of_inactive_tool_refused`.
  - `test_load_tools_reports_ambiguous`, the same for `search_tools` and `unload_tools`, and `test_ambiguous_omits_denied_tools`.
  - `test_hooks_yaml_namespace_matcher_fires` (`gh:*`), `test_hooks_yaml_bare_matcher_still_fires`, `test_bare_deny_matcher_fires_on_aliased_tool`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement. Step 4: Run** the suite. Expected: PASS. A changed snapshot of tool names must be explained in the PR.
- [ ] **Step 5: Commit** two commits: `fix(tools): a tool keeps its name when another loads` and `fix(hooks): hooks.yaml matchers accept namespace globs`.

### Task 5: System info and prompt text (#232, #235)

**Files:**
- Modify: `tools/system_info.py:49-62`, `context/env.py:82-85`, `context/render.py:27-33`, `llm/adapter.py:130-131`, `tools/shell.py:82-83`
- Test: `tests/test_system_info.py`, `tests/test_context_env.py`, `tests/test_context_render.py`, `tests/test_shell.py`

**Interfaces:**
- Produces, in `context/env.py`: `os_release() -> str`. On Windows, build 22000 or later gives `11` when `platform.release()` says `10`; the build is the third part of `platform.version()`. Windows Server is left alone. Both callers use it.
- `_shell`: try `relative_to` against the home as written, then against the resolved home, with the path resolved as well. If identity is off and neither matches, keep the path.
- `escape_env`: escape every C0 control character, DEL and C1, not only line breaks. Tab becomes `\t`.
- `_install_salt`: one `logger.warning` naming the path when the fallback is used. `_SALTS` caches the result, so it logs once per home. Check first that a logger call from the graph thread goes to a sink that is not stderr in the TUI; `core/paths.py:261` already logs from shared code.
- `_resolve_bash`: use WSL only when a distro exists. Produces `_wsl_has_distro() -> bool`, `functools.cache`: runs `wsl -l -q` with a 5 s timeout; true when it exits 0 and prints a name after NUL bytes are removed (its output is UTF-16). Otherwise the existing `RuntimeError` applies, with its advice. `shutil.which("bash")` runs first and can return the WSL launcher (`System32\bash.exe`, or one under `WindowsApps`): treat such a path as WSL and make the same check.

- [ ] **Step 1: Write the failing tests** `test_windows_11_reported_as_11`, `test_windows_10_unchanged`, `test_symlinked_home_shown_as_tilde`, `test_escape_env_escapes_control_characters` (parametrized: tab, NUL, ESC, DEL, `\x9b`), `test_unreadable_salt_warns_once`, `test_wsl_without_distro_is_not_bash`, `test_wsl_utf16_listing_parsed`, `test_system32_bash_is_treated_as_wsl`.
- [ ] **Step 2: Run. Step 3: Implement. Step 4: Run.** If the rendered `<env>` text changes for ordinary input, stop: that would break cached prompts for no reason.
- [ ] **Step 5: Commit** `fix(env): Windows 11, symlinked homes, control characters, WSL without a distro`.

### Task 6: Scratch folders (#238)

**Files:**
- Modify: `fs/scratch.py:81-102`, `config_doctor/checks.py`, `config_doctor/__init__.py:48-66`
- Test: `tests/test_scratch.py`, `tests/test_scratch_root_private.py`

**Interfaces:**
- `gc_sweep`: after its threads are swept, `rmdir` the workspace folder and ignore `OSError`; a folder in use is not empty, so it stays. Read the folder's own time before the sweep, because removing a thread folder renews it. Only try it when the folder is older than the cutoff, so a folder just made by another process is not taken before its first thread folder. The return value still counts thread folders only.
- Produces: `check_scratch_root() -> list[Issue]`: one warning when the default root exists and is not a private folder you own, naming the path and saying that each session then uses its own temporary private folder. The doctor is another process and cannot know which one. Read the state with `lstat`; do not call `scratch_root()`, which creates folders. No check on Windows.

- [ ] **Step 1: Write the failing tests** `test_gc_removes_old_empty_workspace_folder`, `test_gc_keeps_recent_empty_workspace_folder`, `test_gc_keeps_folder_with_live_thread`, `test_doctor_reports_squatted_root`, `test_doctor_creates_nothing`.
- [ ] **Step 2: Run. Step 3: Implement. Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(scratch): sweep empty workspace folders; report a squatted root`.

### Task 7: Finished jobs are reaped with their media (#239)

`QueueConfig.result_ttl_days` (`queue/models.py:88`, default 7) says it reaps finished job rows, but no code reads it. Job rows, checkpoints and media all stay.

`JobRegistry.list` (`queue/worker.py:90-91`) calls `store.search` with no limit, and the default is 10. SQLite returns the newest first, so the old rows are the ones missed. `recover` uses the same call, so after a restart it can also miss queued and orphaned jobs. The scheduler (F55) relies on this fix too.

**Files:**
- Modify: `queue/worker.py:66-111` (`JobRegistry.mark`, `list`, and the new `reap`) and `WorkerPool.start` (`:390`)
- Test: the existing queue tests, plus `tests/test_queue_reap.py`

**Interfaces:**
- `JobRegistry.list(user_id)` keeps its signature and returns every row: page with `limit=100` and `offset` until a page is empty. Another process can write between pages and shift the order, so drop a repeated `job_id`; otherwise `recover` would queue that job twice. Return the rows oldest first by `created_at`, so recovery keeps submission order. `chat_once.py:152` in the CLI then lists all jobs as well.
- `recover` can now find more jobs than the queue holds. `start` already marks the overflow REJECTED; with the order above, the newest are the ones refused. Leave one slot free when the pool serves `chat_once --submit`, or the job the user is adding now is the one refused.
- `mark` also stamps `finished_at` for REJECTED. Rows rejected before this change have none, so `reap` uses `finished_at or created_at` for a terminal row.
- Produces: `async def reap(self, cfg: QueueConfig, user_id: str) -> int` on `JobRegistry`, called once from `WorkerPool.start` after `recover`. For each DONE, ERROR or REJECTED row whose time, as above, is older than the TTL: if `thread_id` starts with `job::`, call `delete_thread` with the pool's checkpointer and store, then delete the row and its cache entry. A job run on a caller's own thread loses only its row.
- Check that `delete_thread` works for an id containing `::`, which is never indexed: `clear_thread` must remove `thread_dir(thread_id)`.
- Read the setting with `job_setting(cfg, "result_ttl_days")`; the documented key is `resources.jobs.result_ttl_days`. Add `("jobs", "result_ttl_days")` to `UNTRUSTED_IGNORED_RESOURCES` (`core/resources.py:161`) and update the doctor's effect. Otherwise a cloned repo could set 1 day and delete the user's finished jobs.
- Rows are per user, but checkpoints and media are per workspace. Reap only rows whose `workspace` is the current one. A row without a workspace is left alone.
- `submit(thread_id=...)` accepts an existing `job::` id. Skip `delete_thread` while any row that is kept names the same thread.
- `result_ttl_days <= 0` means never reap.
- One failed delete never stops the others or the start of the pool.

- [ ] **Step 1: Write the failing tests**, on the SQLite store: `test_list_returns_more_than_ten_jobs` (25 jobs), `test_list_drops_row_repeated_across_pages`, `test_recover_requeues_more_than_ten_jobs_oldest_first` (25 queued), `test_reap_removes_old_rows_behind_many_new_ones` (15 old, 15 new), `test_rejected_job_gets_finish_time`, `test_old_rejected_row_without_finish_time_reaped`, `test_old_done_job_and_media_removed`, `test_recent_job_kept`, `test_running_and_queued_never_reaped`, `test_job_on_host_thread_keeps_thread`, `test_other_users_jobs_untouched`, `test_ttl_zero_keeps_everything`, `test_untrusted_project_cannot_change_job_ttl`, `test_documented_ttl_setting_is_used`, `test_other_workspaces_jobs_untouched`, `test_thread_shared_with_a_recent_job_is_kept`, `test_reap_failure_does_not_block_start`.
- [ ] **Step 2: Run. Step 3: Implement. Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Docs:** state in the queue page that finished jobs are deleted after `result_ttl_days`. It is new behaviour for anyone with old rows, so it goes in the release notes.
- [ ] **Step 6: Commit** two commits: `fix(queue): list and recover every job, not the newest ten` and `fix(queue): reap finished jobs and their media after result_ttl_days`.

### Task 8: Small cleanups (#228, #236, #230)

**Files:**
- Modify: `core/resources.py:135-139`, `tests/test_settings_reader.py:145-160`, `core/trust.py:202-218`, `subagents/orchestrator.py:174-183`, `core/config.py:181`, `tools/namespaces.py:19-26`
- Modify: `fs/tools.py:178-188` (`_denied_component`) and the grep and glob walks
- Test: `tests/test_settings_reader.py`, the trust tests, `tests/test_reserved_namespaces.py`

**Interfaces:**
- Delete `load_resources_config`. Point its test at the reader the product uses, with the same assertions.
- Produces, in `trust.py`: `trusted_hash(project_dir: Path) -> str`: the config hash when trusted, else `""`, hashed once. `is_trusted` keeps its early exits (`ZIRO_TRUST_ALL`, dev checkout). `_project_trust_key` uses `trusted_hash`.
- `ModelsConfig`: wrap its dict fields in `MappingProxyType` where the config is built. Skip this if a field is pickled or passed to `json.dumps`; then leave it and say so on the issue.
- `reserved_namespace_fix(server_name, *, plugin: bool)`: the three callers (`tools/mcp_manager.py:228`, `tools/bootstrap.py:234`, `config_doctor/checks.py:658`) say whether the server came from a plugin. A user's own server with a colon gets `rename the server`.
- The deny floor holds name patterns that are matched against each path component (`fs/tools.py:178-188`), so an absolute path in it would never match. Add a check on the resolved path to `_denied_component`, which the grep and glob walks must use too: deny anything under the resolved user root when it lies inside the workspace and is not named `.ziro` or `.ziro-*`, which are denied already. Without this, `ZIRO_HOME=./state` leaves its files readable by the agent. Confirm which folders of a home the agent must still read, such as skills, before denying the whole of it; if there are any, deny the other children by name.

- [ ] **Step 1: Write the failing tests** `test_trust_key_hashes_once` (count calls), `test_trust_key_empty_after_revoke`, `test_user_server_with_colon_says_rename`, `test_plugin_server_wording_unchanged`, `test_home_inside_workspace_denied` (through `read_file`, `write_file`, `grep` and `glob_files`), `test_folder_with_the_same_name_elsewhere_is_readable`, `test_home_outside_workspace_not_added`.
- [ ] **Step 2: Run. Step 3: Implement. Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** one commit per bullet.

### Task 9: References on Gemini 3 (#126)

**Files:**
- Modify, by outcome: `apps/docs/interfaces/file-references.mdx:102-108`; or `graph/refs_node.py:105-114` with its call at `graph/graph.py:703`
- Test: the existing refs tests

- [ ] **Step 1 (owner, paid, two short runs):** on OpenRouter with a Gemini 3 model: (a) `@README.md summarise`, and (b) a prompt that needs two tool rounds in one turn. Save both responses.
- [ ] **Step 2, both work:** remove the warning. Commit `docs: references work on Gemini 3`. Close #126.
- [ ] **Step 2, only (a) fails:** add `inline_only: bool = False` to `make_expand_refs_node`; when set, every reference uses the `REF_INLINE` form. Set it from the model id in `graph.py`. Tests: `test_inline_only_adds_no_tool_call` and `test_default_unchanged`. A turn can move to a fallback model, so choose inline if any candidate model needs it.
- [ ] **Step 2, only (b) fails:** the same as both failing; references are not the cause.
- [ ] **Step 2, both fail:** open an issue titled "Gemini 3 rejects tool rounds without thought signatures" with both responses. Change the warning to say Gemini 3 is not supported with tools. Close #126 in favour of it.

### Task 10: Record the decisions (#183, #184, #242, and the rest of #244)

Do this after the owner answers section 7 of the spec. The text below assumes the recommended defaults.

**Files:**
- Modify: `apps/docs/guides/plugins.mdx` (marketplace section), `apps/docs/guides/providers.mdx:164-166`, `apps/docs/reference/environment.mdx`, `docs/superpowers/specs/2026-10-28-subagent-routes-design.md` (section 4.5, `:326`, `:347`), `core/trust.py` near `:613` (comment)

- [ ] **Step 1: Blocklist (#184).** Document `strictKnownMarketplaces` and `blockedMarketplaces`: an entry without `ref` or `path` blocks every ref and path of that source; adding one narrows the block; this is stricter than Claude Code. Check each sentence against a case in the existing blocklist tests. Close #184.
- [ ] **Step 2: Trust cost (#183).** Say in the plugins guide that on Windows a trusted plugin is hashed at each check, and that a large tree costs time. Put the two rejected methods in the code comment, one line each. Close #183.
- [ ] **Step 3: Key order (#242).** In the environment reference: an exported key wins over the home's stored key; unset it to use the stored one.
- [ ] **Step 4: Tier pins (#242).** Change the three places in the routes spec to say an untrusted project's tier pins are always ignored. No code change. Confirm that a test covers a listed model from an untrusted layer; add `test_untrusted_listed_tier_ignored` if none does.
- [ ] **Step 5: Legacy media (#239).** Extend the `shortcut:` comment in `io/media_store.py:58` with the agreed date.
- [ ] **Step 6 (owner):** Tick the settled boxes on #242 and #244, each with one line of reason. Leave the two unverified ones open: the live Anthropic route and the `tui.log` callback error.
- [ ] **Step 7: Commit** `docs: record the open-issue decisions`.

## Order

1. Tasks 1, 2 and 3 first: each can lose a process or data.
2. Task 4 before #209, which needs stable tool names.
3. Tasks 5 to 7 in any order.
4. Task 8 and Task 10 step 3 at any time; F57 has merged.
5. Tasks 9 and 10 when the owner has answered.
