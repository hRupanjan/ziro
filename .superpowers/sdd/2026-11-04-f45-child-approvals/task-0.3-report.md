# Task 0.3 implementation report

## What was built

- Added `ask()` and `aask()` in `ziro.graph.interrupts`. Configured `ask_human` requests wait on the approval future; calls without it retain the LangGraph interrupt fallback. Sync `ask()` refuses to block an event-loop thread and maps cancelled futures to `asyncio.CancelledError`.
- Added `arequest_permission()` for async gate callers. The graph permission and hook-confirmation paths use it when an approval queue is configured, while retaining the original sync fallback call when no queue is configured.
- Routed clarify, handoff, and plan approval tools through `ask()` by passing their injected `RunnableConfig`.
- Added distinct gate-key helpers and `asked`/`planned`/`denied` write methods to `CallJournal`. Prompt tools skip the `started` write. Queue-path permission approvals write an answer record, planned calls write a plan record, and allow-always grants are saved immediately.
- Added `tests/test_ask_in_place.py` with a real `build_graph` test for permission allow/deny waiting in place and a no-queue fallback test.

## Design decisions

- Kept no-queue graph gating on the existing synchronous `request_permission` path to preserve the fallback call pattern and existing patched callers. Queue-backed calls use the async variant so the graph event loop is not blocked.
- Kept the gate record key domain separate from run records with a distinct digest input prefix.
- Did not modify `tests/test_permission_round_asks.py` or `tests/test_tool_call_journal.py`.

## Deviations and concerns

- The implementation is incomplete against the full brief. Gate records are written, but queue-path re-run recovery does not yet read `asked`, `planned`, or `denied` entries in the specified order, re-evaluate saved plans, or preserve the answer through a crash. Gate journaling is therefore not yet sufficient for the specified crash/replay behavior.
- The test file covers only the basic in-place allow/deny flow and the interrupt fallback. It does not yet contain the other listed tests, including queue grants, prompt tool behavior, cancellation, notification counts, journal replay/crash cases, or git revalidation.
- The full suite reported 18 failures, all TUI/onboarding snapshot assertions (`test_onboarding_snapshots.py` and `test_tui_snapshots.py`), with 8,490 passed and 22 skipped. The project guidance says UI snapshots are Linux-only; this run was Linux. No failure was reported for the noted background-shell flake, so it was not rerun alone.
- Tests emitted three existing `langchain-community` deprecation warnings.

## Verification

- RED: initial `uv run pytest tests/test_ask_in_place.py -q` failed first because the test tools lacked descriptions. After fixing the test setup, the queue test failed because the graph returned interrupts instead of waiting in place; the no-queue fallback test passed.
- Targeted: `uv run pytest tests/test_ask_in_place.py tests/test_permission_round_asks.py tests/test_tool_call_journal.py tests/test_clarify.py tests/test_interrupts.py tests/test_modes_gate.py tests/test_git_guard.py -q -n 8` -> **244 passed, 3 warnings**.
- Types: `uv run mypy .` -> **Success: no issues found in 864 source files**.
- Full suite: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` -> **18 failed, 8490 passed, 22 skipped, 57 warnings**. Failures were the 18 snapshot assertions listed above.
- `git diff --check` -> clean.

## Fix round 1

### Findings addressed

- **Critical: gate records were written but never read.** Queue-path tool calls now follow the requested recovery order: reuse run records first; reuse saved denials; recheck saved plans against current F06 deny/mode policy and the saved git tree without rerunning `pre_tool`; and resume an `asked` record using its saved answer before rerunning `pre_tool` and writing a plan. A raw in-tool interrupt still clears only the run record, so the planned gate entry survives its resume. The fallback path opens no gate journal and ignores these records.
- Fixed portable git-check storage by persisting the path as a string and rebuilding it as a `Path` when loading a planned record.
- Queue prompt tools now omit `started` rows even when a test or custom profile exposes the reserved prompt tool under its short name. They still write the completed result after returning.
- Queue responses are journaled immediately, durable grants are reloaded after the wait, and `allow_always` is persisted before the next tool call can be judged.
- Expanded `tests/test_ask_in_place.py` to cover planned/asked/denied replay, current deny rules, stale git state, run-started recovery, queue and fallback interrupts, prompt tool waiting, cancellation, clarify/handoff/plan prompts, grant refresh, and per-push notification behavior. The existing round-ask and tool-journal tests remain unmodified.

### Verification

- RED: `uv run pytest tests/test_ask_in_place.py::test_planned_call_runs_with_saved_args_without_prompt -q` failed because the saved planned gate record was ignored and a prompt was raised.
- Targeted command: `uv run pytest tests/test_ask_in_place.py tests/test_permission_round_asks.py tests/test_tool_call_journal.py tests/test_clarify.py tests/test_interrupts.py tests/test_modes_gate.py tests/test_git_guard.py -q -n 8`

  Output tail: **262 passed, 5 warnings in 18.50s**.

- Type check: `uv run mypy .`

  Output tail: **Success: no issues found in 864 source files**.

- `git diff --check` -> clean. `tests/test_permission_round_asks.py` and `tests/test_tool_call_journal.py` have no changes.
