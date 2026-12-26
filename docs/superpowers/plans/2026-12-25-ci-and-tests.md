# CI and Test Reliability (#137, #175, #176, #181, #185) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every PR is tested on Linux, macOS and Windows and against the hermetic e2e layer, and no test fails only because the runner is slow.

**Architecture:** Tests first, jobs second: a shared liveness helper and the timing fixes land before the Windows job, so the job starts from a quiet suite. New jobs start advisory and become required on evidence.

**Tech Stack:** GitHub Actions, pytest with xdist, uv, psutil, `tui-test` 0.1.0.

**Spec:** `docs/superpowers/specs/2026-12-25-open-issues-design.md` sections 5.2 and 5.3.

## Global Constraints

- No product code changes. A product bug found here gets its own issue or goes to the correctness plan.
- Never fix a timing test with a longer sleep or a rerun plugin.
- Every rewritten guard must still fail when the bug it guards is put back. Prove it once by hand and say so in the PR.
- UI snapshots stay Linux-only.
- No paid live tests in CI. No new repository secrets.
- Third-party binaries are pinned by version and SHA-256.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Branch `test/ci-reliability` off master. Before a push, check that the gh account matches `git config user.email`.

## Review Focus

1. **A guard that can no longer fail.** Counting the wrong operation, or a bound above the injected hang. Expected: putting the bug back fails the test. Check: Tasks 2 and 3, the revert step.
2. **A liveness helper that says "gone" for a live process.** An unreadable `/proc`, or macOS and Windows with no `/proc`. Expected: only a zombie or a missing process is gone. Test: Task 1 `test_alive_live_child`.
3. **A job that is green because it ran nothing.** Expected: zero collected tests, or skipped TUI tests in the TUI step, fail the job. Check: Tasks 5 and 6.
4. **A required check that never reports.** The workflow uses `paths` filters, so a docs-only PR never starts it, and a required check then stays pending. Expected: the owner sees this before making a check required. Check: Task 7.
5. **The temp root change breaks tests that rely on `/tmp`.** Expected: `tmp_path` stays where pytest puts it. Test: Task 4 `test_scratch_root_is_isolated`.

---

### Task 1: One liveness helper

**Files:**
- Create: `tests/proc_support.py`
- Modify: `tests/test_integration_fix_processes.py:27-45` (move `_alive`, `_wait_gone` out), `tests/monitor_support.py:48-57`, `tests/test_hooks_runner_pr3.py:255`, `tests/test_plugins_cc_pr6_acceptance.py:259`, `tests/test_monitor_wiring.py:153`, `tests/test_sandbox_srt.py:986`, `tests/test_plugin_node_deps.py:749`, `tests/test_hooks_cc_command.py:331-335`, `tests/test_hooks_parallel.py:183-189`, `tests/test_plugin_monitors.py:375,474,503`, `tests/test_plugin_fetchers_git_hardening.py:16`
- Test: `tests/test_proc_support.py`

**Interfaces:**
- Produces: `alive(pid: int) -> bool` (False for a missing process or a zombie; True when it exists but may not be signalled) and `wait_gone(pid: int, seconds: float = 10.0) -> bool` (polls every 50 ms, returns as soon as it is gone).
- Use `psutil.Process(pid).status()`, already a dependency of `core/proctree.py`, so one path covers all three systems.
- More copies to move: `tests/test_lsp_wiring.py:55`, `tests/test_lsp_proc.py:11`, `tests/test_lsp_server.py:35`, `tests/test_lsp_manager.py:43`. `psutil.pid_exists` has the same zombie fault: `tests/test_plugin_monitors.py:1105,1108`, `tests/test_windows_compat.py:219-224,304-307`; add it to the grep in Step 4. `tests/test_plugin_audit_fixes_b.py:139` and `tests/test_plugin_pr6_fb12_review.py:177` import `_alive` through `test_plugin_monitors`: point them at the new module.

- [ ] **Step 1: Write the failing tests** `test_alive_live_child`, `test_alive_false_for_zombie` (POSIX: a child that exited and was not waited for), `test_alive_false_for_missing`, `test_wait_gone_returns_early`.
- [ ] **Step 2: Run** `uv run pytest tests/test_proc_support.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement**, then replace each listed copy. A fixed sleep followed by `os.kill(pid, 0)` becomes `assert wait_gone(pid)`.
- [ ] **Step 4: Check** `grep -rn "os.kill(.*, 0)" tests --include=*.py`. Expected: only the helper, the Windows shim in `tests/conftest.py`, and lines with a stated reason.
- [ ] **Step 5: Run** the touched files, then the suite. Expected: PASS.
- [ ] **Step 6: Commit** `test: one zombie-aware liveness helper`.

### Task 2: Complexity guards count work, not seconds

**Files:**
- Modify: `tests/test_lsp_server.py:257,498,691`, `tests/test_lsp_tools.py:470,478`, `tests/test_hooks_events.py:46,143`, `tests/test_hooks_cc_match.py:63,95`, `tests/test_plugin_validate_hostile.py:130,141`, `tests/test_plugin_extract_hardening.py:37`, `tests/test_plugin_cc_marketplace_policy.py:194`, `tests/test_fs_tools.py:682`

**Interfaces:**
- Follow the pattern already in `tests/test_plugin_activation_order.py`: wrap the costly step, count calls, and assert a bound tied to the input size.
- For a slice-before-work guard (`test_a_huge_diagnostics_list_is_sliced_before_structuring`), count how many of the 300,000 items are structured. Assert it is at most the cap of 200.
- For a regex guard there is no operation to count. Compare two sizes instead: the best of three runs at `4n` takes less than 10 times the best of three at `n`. Quadratic work gives about 16.
- If a file in the list turns out to test a bounded wait, move it to Task 3.

- Three guards need another method, because their patterns backtrack exponentially and `hooks/cc.py:160` remembers a slow matcher, so a repeat measures the cache. Regex timeouts (`tests/test_hooks_cc_match.py:63`): assert that the search is called with `timeout=_REGEX_TIMEOUT`, and that a `TimeoutError` means no match. Literal grammar (`tests/test_plugin_cc_marketplace_policy.py:194`): assert that `_regex_matches` is never called. Glob (`tests/test_fs_tools.py:682`): run it in a child process that is killed after 20 s.
- Also here, since the bug takes only 10 to 20 s: `tests/test_plugin_pr7_fixbatch2.py:195`, and `tests/test_plugin_pr7_fixbatch3.py:245` (assert `_archive_sha256` is not called).

- [ ] **Step 1:** For each guard, read the commit that added it (`git log -S`) and note the bug in one line of the PR.
- [ ] **Step 2: Rewrite** the assertion. Keep the test name.
- [ ] **Step 3: Prove it:** put the old bug back locally. Expected: FAIL. Restore. Expected: PASS.
- [ ] **Step 4: Run** the files at `-n 8` while a second suite runs. Expected: PASS five times.
- [ ] **Step 5: Commit** `test: complexity guards count work instead of time`.

### Task 3: Bounded waits get room

**Files:**
- Modify: `tests/test_lsp_server.py:108,171`, `tests/test_lsp_node_seam.py:148,240,252,298,320`, `tests/test_lsp_manager.py:116,131,303,586`, `tests/test_tui_session_queue.py:404`, `tests/test_hooks_parallel.py:170,213`, `tests/test_plugin_downloads_hardening.py:104,114,131`, `tests/test_hooks_cc_handlers.py:114,125,170,520`, `tests/test_hooks_cc_command.py:108`, `tests/test_integration_fix_processes.py:170,188`, `tests/test_sandbox_srt.py:981`, and `tests/test_hooks_runner_pr3.py:290`, `tests/test_clear_compact.py:254`, `tests/test_lsp_manager.py:575`, `tests/test_plugin_validate_messages.py:179`, `tests/test_plugin_hooks.py:165`, `tests/test_hooks_cc_command.py:325`

**Interfaces:**
- Rule: injected hang at least 60 s, bound at most 20 s and at least ten times the configured timeout. The hang must be interruptible (an `Event`, or a child that the code kills), so a pass never waits for it.
- The bound must also be shorter than the test takes with the bug present. Where the bug costs only a few seconds, count instead: `tests/test_lsp_node_seam.py:298` ("one budget, not four") and `:320` count server calls, and their servers keep a short start-up delay. `tests/test_lsp_manager.py:586` sets `shutdownTimeout` to 60 s.
- Where the test sleeps before checking a state, wait on the event or poll the state up to the bound.
- A test that asserts something did NOT happen may keep a short sleep. It gives a false pass on a slow runner, never a false failure. Add a one-line comment.

- [ ] **Step 1: Rewrite** each site by the rule.
- [ ] **Step 2: Prove it** for every rewritten test: disable the timeout under test. Expected: FAIL in about 20 s.
- [ ] **Step 2b:** List short sleeps that come before a positive assertion (`grep -rnE "sleep\(0?\.[0-9]+\)" tests`, about 240 hits outside e2e and evals) and turn those into polls. #181 asks for this sweep.
- [ ] **Step 3: Run** the files under load, as in Task 2. Expected: PASS five times, with no growth in total time.
- [ ] **Step 4: Commit** `test: bounded-wait tests tolerate a slow runner`.

### Task 4: Tests stop leaving temp folders (#238)

**Files:**
- Modify: `tests/conftest.py:50-58`
- Test: `tests/test_temp_isolation.py`

**Interfaces:**
- At import, before anything reads the temp root: keep pytest's own folder in place with `os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", <original temp dir>)`, make a short `mkdtemp(prefix="zt-")`, set `TMPDIR`, `TEMP` and `TMP` to it, and set `tempfile.tempdir`. Remove it in `pytest_sessionfinish`. Keep the prefix short: macOS limits a Unix socket path to 104 bytes.
- tiktoken keeps its vocabulary in `<temp>/data-gym-cache`, and the hermetic harness seeds from there (`tests/e2e/hermetic/harness.py:135`). Before the redirect, unless `TIKTOKEN_CACHE_DIR` or `DATA_GYM_CACHE_DIR` is set, set `TIKTOKEN_CACHE_DIR` to that folder under the original temp root. Otherwise every session downloads it again, or fails offline. Test: `test_tiktoken_cache_survives_the_redirect`.
- Child processes inherit it, so scratch roots and `ziro-git-home-*` go with it even when an `atexit` hook never ran.

- [ ] **Step 1: Write the failing tests** `test_scratch_root_is_isolated` (`scratch_root()` is under the session folder, and `tmp_path` is not) and `test_child_process_inherits_temp_root`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Confirm it works under xdist, where each worker imports conftest.
- [ ] **Step 4: Measure:** count the entries of the real scratch root before and after a full run. Expected: equal.
- [ ] **Step 5: Commit** `test: keep temp folders inside the session`. Do not delete the folders already on a developer's machine; mention them in the PR.

### Task 5: Hermetic job on PRs, with the TUI (#176)

**Files:**
- Modify: `.github/workflows/tests.yml` (job `hermetic`: its comment, its `if:` and its steps)
- Modify: `tests/e2e/hermetic/test_g5_lifecycle.py:147-152` (drop the non-strict `xfail` on `sighup`)

**Interfaces:**
- Remove `if: github.event_name != 'pull_request'`.
- Install `tui-test` 0.1.0 from the release tarball with the amd64 hash in `.devcontainer/Dockerfile:18-20`, into a folder added to `$GITHUB_PATH`. A comment in each file points at the other.
- Two steps. First the 68 tests that run today, required, before `tui-test` is installed. Then the install and the TUI tests, with `continue-on-error: true` and their own junit file.
- The TUI step fails if any TUI test is skipped: check `skipped` in the junit file.

- `continue-on-error` does not cover the job's own `timeout-minutes: 30`. Give the TUI step `timeout-minutes: 12`, or a hung TUI run turns the job red.

- [ ] **Step 1:** Remove the `xfail`. It xpassed in all 15 sampled nightly runs. Run `uv run pytest tests/e2e/hermetic/test_g5_lifecycle.py -n 4` ten times. Expected: PASS.
- [ ] **Step 2:** Find how the TUI tests are selected. If only `requires_tui_test` marks them, let that decorator also apply a marker, `e2e_tui`, and register it.
- [ ] **Step 3:** Edit the workflow and rewrite the job comment, which says it never gates a PR.
- [ ] **Step 4:** Push a scratch branch with one deliberate failure in each step. Expected: the first turns the job red; the second shows a failed step in a green job. Remove both.
- [ ] **Step 5: Commit** `ci: run the hermetic e2e layer on pull requests`.

### Task 6: Windows job and macOS coverage (#175)

**Files:**
- Modify: `.github/workflows/tests.yml` (new job `windows`; one step in `sandbox`)

**Interfaces:**
- `windows`: `runs-on: windows-latest`, `continue-on-error: true`, `timeout-minutes: 45`, `if: github.event_name != 'schedule'`, Python 3.12, `uv sync --all-packages`, then `uv run pytest tests -n logical -m "not e2e and not e2e_hermetic" --ignore=tests/e2e --ignore=tests/evals --junitxml=junit-windows.xml`, and upload the junit file. No coverage.
- `sandbox`, macOS only, after the escape suite, with `if: ${{ !cancelled() }}` and `continue-on-error: true` until Task 7 (these tests have never run there, and a failure must not skip the security suite): `uv run pytest tests/test_context_env.py` plus the scratch and media test files. List them by name; find them with `ls tests | grep -E "scratch|media"`.
- The last local Windows run used Python 3.11. A failure that appears only on 3.12 is a real finding.

- [ ] **Step 1:** Add the job and dispatch it on the branch.
- [ ] **Step 2:** Sort each failure: a test assumption (fix here), a product bug (new issue, skip with its link), or a slow runner (Task 3 rule). Never skip without a link.
- [ ] **Step 3:** Confirm the passed count is near the Linux count less the known Windows skips. Put both in the PR.
- [ ] **Step 4:** If the job takes more than 30 minutes, split it in two shards by file.
- [ ] **Step 5: Commit** `ci: run the suite on Windows; env, scratch and media tests on macOS`.

### Task 7: Move from advisory to required

**Files:**
- Modify: `.github/workflows/tests.yml` (remove `continue-on-error`), `CONTRIBUTING.md` (what runs where)

This task waits for evidence: ten green runs in a row on different commits.

- [ ] **Step 1:** List the runs in the PR.
- [ ] **Step 2:** Remove `continue-on-error` from the TUI step, the macOS step, and separately from the Windows job.
- [ ] **Step 3 (after #286 makes the repo public, or on a paid plan):** GitHub offers no rulesets for this private repo. Until then the jobs only show red. Ask the owner to mark the checks required in branch protection. Warn them first: a PR that touches only docs does not start this workflow, so a required check would wait for ever. Either leave the checks unrequired, or add a small always-running job that reports the result, and require that one.
- [ ] **Step 4: Commit** `ci: Windows and TUI e2e now gate pull requests`.

### Task 8: A real language server, and the remaining live gaps (#185, #137)

**Files:**
- Create: `tests/test_lsp_real_server.py`, `tests/test_mcp_real_stdio.py`

**Interfaces:**
- LSP: `skipif(shutil.which("pyright-langserver") is None)`. Start the real server through the same manager the LSP tests use, open a file with a type error, and assert that one diagnostic names the right line. Wait up to 60 s, by polling.
- MCP: a stdio server of about ten lines written to `tmp_path`, run with `sys.executable` and the installed `mcp` package. Connect with `McpManager.connect` (`tools/mcp_manager.py:123`), list one tool, call it, `aclose()`, and assert `wait_gone(pid)`; `tools/mcp_client.py` alone has no close. No network and no key, so it always runs. `tests/e2e/hermetic/test_g2_hooks_mcp.py` drives a real stdio server too, but checks the stop only under `tui-test`.
- No CI job has pyright, so the LSP test always skips there. Install a pinned `pyright` in the `test` job.

- [ ] **Step 1: Write both tests.** Expected: PASS at once, since they cover existing behaviour. A failure is a finding: file it.
- [ ] **Step 2:** Change the expected line, or the tool result. Expected: FAIL. Restore.
- [ ] **Step 3: Commit** `test: exercise a real language server and a real stdio MCP server`.
- [ ] **Step 4 (owner, paid):** Run the feature-creation e2e test once with keys. If green, close #137 with the output.
- [ ] **Step 5 (owner):** On #185, record what is left: the four lifecycle failures seen under a 41-minute load run (rerun them once after Tasks 1 to 4; file what still fails), long monitor runs, Windows console windows, and the decision to keep paid e2e manual.

## Order and dependencies

Tasks 1 to 4 are independent of each other. Task 6 follows 1 to 4. Task 5 can land at any time. Task 7 waits for ten runs. The spawn work in the correctness plan uses `proc_support` from Task 1.
