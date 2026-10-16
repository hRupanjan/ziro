# Nightly run: embeddable sources + context channel

Runbook for an unattended agent implementing six plans on a Linux server.
Read this file first, then each plan in order. Nobody is available to answer
questions: when a plan leaves a choice, make the smallest choice consistent
with its spec and record it in the run log.

## Preconditions

Before the run starts, all six plans, this runbook and both specs are
committed on `spec/embeddable-sources`, and `git status --short` prints
nothing. Plan A Task 1 Step 1 checks this and stops otherwise.

## Branch

Work on `spec/embeddable-sources`, from its current HEAD. Never push, never
open a PR, never merge into `master`, never force-push or rewrite history.

## Order

Strictly sequential. Each plan starts only when the previous one finished with
all gates green.

| # | plan | spec |
|---|---|---|
| 1 | `2026-10-16-embeddable-sources-plan-a.md` | `specs/2026-10-10-embeddable-sources-design.md` |
| 2 | `2026-10-16-context-channel-c1-interfaces.md` | `specs/2026-10-16-context-channel-design.md` |
| 3 | `2026-10-16-context-channel-c2-channel.md` | same |
| 4 | `2026-10-16-context-channel-c3-memory-surface.md` | same |
| 5 | `2026-10-16-embeddable-sources-plan-b.md` | `specs/2026-10-10-embeddable-sources-design.md` |
| 6 | `2026-10-16-context-channel-c4-extraction.md` | `specs/2026-10-16-context-channel-design.md` |

Plan 6 creates `feat/memory-extraction` (branched from the HEAD after plan 5)
and commits all its tasks there. It is never merged back: spec 5.2 gates it on
a cost eval. Its last step switches back to `spec/embeddable-sources` and
commits a log pointer there, so the run ends on the base branch.

## Setup (once)

```bash
uv python install 3.12
uv sync --all-packages
mkdir -p .nightly && echo ".nightly/" >> .git/info/exclude
uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/baseline.log
grep -E "^(FAILED|ERROR) " .nightly/baseline.log | sed 's/ - .*//' | sort > .nightly/baseline-failures.txt
wc -l < .nightly/baseline-failures.txt
uv run mypy .
```

`.nightly/` is untracked scratch (excluded above). Pre-existing failures are
not yours to fix; a plan's gates mean "no new failures versus baseline".
Compare a later run the same way: write its sorted `FAILED`/`ERROR` ids to a
file and run `comm -13 .nightly/baseline-failures.txt <that file>`; any printed
line is a new failure.

Every full-suite run in this runbook and in the plans uses `-m "not e2e"`:
`tests/e2e` drives real models whenever the shell-use CLI and `LANGFUSE_*`
credentials are present, which is a networked, paid run.

## Execution

- Use `superpowers:subagent-driven-development` per plan (fresh implementer
  per task, reviewer per task), or `superpowers:executing-plans` if subagents
  are unavailable.
- TDD as each plan states: failing test first, see it fail for the stated
  reason, implement, see it pass, commit.
- Tick each plan checkbox (`- [x]`) as it completes and include the plan file
  in that task's commit, so a restarted run resumes at the first unticked box.
  Exception for plan 6: its boxes are ticked on `feat/memory-extraction`. On a
  restart, if that branch exists, `git switch feat/memory-extraction` and
  resume at its first unticked box (skip its Task 1); if every box there is
  ticked, only its Task 7 Step 6 (the pointer on the base branch) may remain.
- Commit messages: conventional, ending with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Gates

After every task: the task's own test command.
After every plan:

```bash
uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider   # never -n auto (RAM)
uv run mypy .                                 # green, no new Any
uv run ziro schema --check                    # exit 0
```

If the plan changed a config model, run `uv run ziro schema --write` first and
commit the regenerated `apps/web/public/schemas/v1/*.schema.json`, then
`--check` must pass.

UI snapshot changes: regenerate only the snapshot the plan names, by node id,
for example
`uv run pytest tests/test_tui_snapshots.py::test_resumed_thread_hides_context_messages --snapshot-update -q -p no:cacheprovider`
(this server is Linux, which is required). Never bulk-update a whole snapshot
file. Inspect that the diff is the intended layout change, commit the SVGs.

## Stop rules

Stop the whole run (do not start the next plan) when:

- a task's tests still fail after 3 honest fix attempts;
- a gate fails and the cause is outside the current plan;
- the plan contradicts the code in a way that needs a design decision
  (a missing seam, a wrong signature with no obvious mapping);
- a fix would weaken a security property: the permission ceiling, subagent
  write scopes, the secret detector, path safety.

On stop: commit finished work only (never commit red tests), write the reason
to the run log, end.

## Never

- Run paid or networked evals (`tests/evals`, `tests/e2e -m e2e`). Plans list
  them as manual follow-ups.
- Write stdout or stderr from the graph background thread.
- Skip hooks, use `--no-verify`, or delete or `xfail` existing tests to get
  green. A test changed to a new seam keeps its assertions. Exception: a
  deletion, inversion or rewrite the plan's task explicitly names (its Files
  list or step text) is part of the plan; do it and record it in the run log.
- Use em-dashes in user-facing text.

## Run log

Append to `docs/superpowers/plans/2026-10-16-nightly-log.md` (committed with
each plan's last commit): plan, tasks done, commits, decisions made where a
plan left a choice, deviations from a plan and why, gate results, stop reason
if any, and the manual follow-ups (eval re-baseline after C2, C4 cost eval).
