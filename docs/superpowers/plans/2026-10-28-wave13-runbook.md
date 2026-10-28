# Unattended run: wave 13 (F43, F54, F44; 9 stacked PRs)

Runbook for an unattended agent implementing three plans on a Linux server.
Read this file first, then each spec, then each plan in order. Nobody is
available to answer questions. Every design decision is already made in the
specs; each plan's "Decisions made where the spec is open" closes the
code-level choices. If something is still not covered, make the smallest
choice consistent with the spec, record it in the run log, and continue (see
Stop rules for when not to).

## Documents

| Feature | Spec | Plan |
|---|---|---|
| F43 routes, tiers, capabilities ([#190](https://github.com/hRupanjan/ziro/issues/190)) | `docs/superpowers/specs/2026-10-28-subagent-routes-design.md` | `docs/superpowers/plans/2026-10-28-wave13-f43-subagent-routes.md` |
| F54 `<env>`, `system_info`, cache hints ([#192](https://github.com/hRupanjan/ziro/issues/192)) | `docs/superpowers/specs/2026-10-28-system-info-env-block-design.md` | `docs/superpowers/plans/2026-10-28-wave13-f54-system-info.md` |
| F44 fork, `response_format`, `/side` ([#191](https://github.com/hRupanjan/ziro/issues/191)) | `docs/superpowers/specs/2026-10-28-session-fork-side-structured-results-design.md` | `docs/superpowers/plans/2026-10-28-wave13-f44-fork-side-structured.md` |
| Run log (append) | | `docs/superpowers/plans/2026-10-28-wave13-log.md` |

## Order and branches

Strictly sequential: F43, then F54 (needs F43's `models.yaml` loader), then F44
(needs F43's capability record and F54's `env` pin and `fork_root`). Each
branch is cut from the previous branch's tip after that PR's gates are green
and its PR is open. Where a plan says "merged to master", read "present on the
base branch": nothing in this run is merged.

| # | Plan section | Branch | Cut from = PR base |
|---|---|---|---|
| 1 | F43 PR 1 | `feat/wave13-f43-1-capabilities` | `feat/wave13` |
| 2 | F43 PR 2 | `feat/wave13-f43-2-tiers` | `feat/wave13-f43-1-capabilities` |
| 3 | F43 PR 3 | `feat/wave13-f43-3-routes` | `feat/wave13-f43-2-tiers` |
| 4 | F54 PR 1 | `feat/wave13-f54-1-env` | `feat/wave13-f43-3-routes` |
| 5 | F54 PR 2 | `feat/wave13-f54-2-system-info` | `feat/wave13-f54-1-env` |
| 6 | F54 PR 3 | `feat/wave13-f54-3-cache-hints` | `feat/wave13-f54-2-system-info` |
| 7 | F44 PR A | `feat/wave13-f44-a-fork` | `feat/wave13-f54-3-cache-hints` |
| 8 | F44 PR B | `feat/wave13-f44-b-structured` | `feat/wave13-f44-a-fork` |
| 9 | F44 PR C | `feat/wave13-f44-c-side` | `feat/wave13-f44-b-structured` |

`feat/wave13` is the integration base, created once in Setup and pushed. It is
never committed to by this run after creation.

## Preconditions (stop if any fails)

```bash
git fetch origin
test -z "$(git status --short)"                       # clean tree
gh auth status                                        # logged in
gh repo view --json nameWithOwner -q .nameWithOwner   # must print hRupanjan/ziro
```

`gh` must act as the repo owner's account; if it cannot see the repo, the
operator switches accounts (`gh auth switch`) before starting. The run never
constructs, asks for or prints a token.

## Setup (once)

```bash
# Base: master if PR #189 (specs + plans) is merged, else its branch.
if git merge-base --is-ancestor origin/docs/architecture-roadmap-f52-f53 origin/master; then
  BASE=origin/master; else BASE=origin/docs/architecture-roadmap-f52-f53; fi
git switch -c feat/wave13 "$BASE" && git push -u origin feat/wave13
ls docs/superpowers/plans/2026-10-28-wave13-{f43,f54,f44}-*.md   # all three present
uv python install 3.12
uv sync --all-packages --group evals
mkdir -p .nightly && echo ".nightly/" >> .git/info/exclude
uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/baseline.log
grep -E "^(FAILED|ERROR) " .nightly/baseline.log | sed 's/ - .*//' | sort > .nightly/baseline-failures.txt
uv run mypy .
```

Record `git rev-parse HEAD` and `$BASE` as the run start in the log. A gate
means "no new failures versus baseline": write a later run's sorted
`FAILED`/`ERROR` ids to a file and run `comm -13 .nightly/baseline-failures.txt
<that file>`; any printed line is new.

## Execution

- Per plan section: `superpowers:subagent-driven-development` (fresh
  implementer per task, reviewer per task), or `superpowers:executing-plans` if
  subagents are unavailable.
- TDD as each plan states: failing test first, see it fail for the stated
  reason, implement, see it pass, commit.
- Locate code by symbol, never by line number: line numbers in the plans were
  taken on master and move as earlier PRs land.
- Tick each plan checkbox (`- [x]`) as it completes and include the plan file
  in that task's commit, so a restarted run resumes at the first unticked box.
  On restart: find the highest-numbered `feat/wave13-*` branch (local or
  `origin`), switch to it, resume at its section's first unticked box; if all
  are ticked but its PR is not open, run only the push/PR steps.
- Commit messages: conventional, ending with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Before each PR's first task: `git switch -c <branch> <cut-from branch>`.

## Gates

After every task: the task's own test command.

After every PR (before push):

```bash
uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider   # never -n auto (RAM)
uv run mypy .                                                  # green, no new declared Any
uv run ziro schema --check                                     # exit 0
```

If a PR changed a config model, run `uv run ziro schema --write` first and
commit the regenerated `apps/web/public/schemas/v1/*.schema.json`. UI snapshot
changes (F44 picker and `/side` overlay): regenerate only the snapshot the plan
names, by node id (this server is Linux, which snapshots require); never
bulk-update a snapshot file; check the SVG diff is the intended change; commit
it. After F44 PR A and PR C also run `uv run pytest tests/e2e/hermetic -q -n 4`
(skips without tui-test; record the result, not a gate).

## Review gate (every PR, before push)

1. One code-review subagent over `git diff <cut-from branch>...HEAD`:
   correctness and adherence to the spec and the plan's decisions.
2. A second security-review subagent for F43 PR 3 (routes: rights must not
   widen, other homes unreachable, untrusted `models.yaml` cannot widen),
   F44 PR A (checkpoint copy, media deletion), F44 PR B (schema limits, no
   remote `$ref`), F54 PR 2 (no env vars or identity leak, path disclosure)
   and F54 PR 3 (headers sent to arbitrary gateways).
3. Fix every finding rated important or higher, with a test where it is a
   behaviour bug; record lower findings in the PR body under "Known
   follow-ups". Re-run the gates after fixes.

## Push and PR (every PR)

```bash
git push -u origin <branch>
gh pr create --base <cut-from branch> --head <branch> \
  --title "<conventional title from the plan>" --body-file .nightly/pr<N>-body.md
```

PR body (written to `.nightly/pr<N>-body.md`, never committed): summary; issue
reference (`Part of #190` / `#192` / `#191`, `Closes #<n>` only on the last PR
of that feature); spec sections implemented; plan decisions taken and any
deviations; test counts and gate results; review findings fixed and any left
as follow-ups; manual follow-ups (live checks not run). End with:

```
🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Record the PR URL in the log with one follow-up commit
(`docs(wave13): record PR <N> URL`), pushed normally. Never merge a PR, never
push to `master`, `feat/wave13` (after Setup) or
`docs/architecture-roadmap-f52-f53`, never force-push.

## Live checks (allowed, optional)

Live model calls are allowed for steps a plan marks optional (for example an
F43 route smoke from an OpenRouter parent to `anthropic:planning`, or an F54
check that OpenAI reports cached tokens on turn 2). They use the model
configured in the server's `.env`. A failing live check never blocks a PR:
record it in the PR body and the log.

## Stop rules

Stop the whole run (do not start the next PR) when:

- a task's tests still fail after 3 honest fix attempts;
- a gate fails and the cause is outside the current plan;
- the plan contradicts the code in a way no spec or plan decision covers and
  the smallest consistent choice would change a public interface another
  plan's Interfaces block depends on;
- a fix would weaken a security property: the spawn ceiling and
  rights-intersection, other-home isolation, untrusted-layer limits, secret
  and identity redaction, schema limits.

On stop: commit finished work only (never commit red tests), push the branch,
open the PR as a draft (`gh pr create --draft ...`), write the reason to the
log, end.

## Never

- Write stdout or stderr from the graph background thread.
- Read or write the real `~/.ziro` or `~/.claude` in tests (conftest isolates
  `ZIRO_HOME`; keep it that way).
- Skip hooks, use `--no-verify`, or delete or `xfail` existing tests to get
  green. A test moved to a new seam keeps its assertions. Exception: a change a
  plan task explicitly names; do it and record it in the log.
- Use `-n auto` for pytest.
- Use em-dashes in user-facing text.
- Print, log or commit a token or secret.

## Run log

Append to `docs/superpowers/plans/2026-10-28-wave13-log.md`, committed with
each PR's last commit before push: PR, tasks done, commits, decisions made
where a plan still left a choice, deviations and why, gate results, review
findings, PR URL, stop reason if any, manual follow-ups. After PR 9, add a
final section listing all nine PR URLs in merge order (1 to 9; each PR's base
is the previous one, so merge bottom-up, retargeting each next PR to
`master` after its base merges, or squash the stack into `feat/wave13` and
open one PR from it to `master`).
