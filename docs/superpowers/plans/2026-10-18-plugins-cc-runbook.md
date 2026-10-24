# Unattended run: Claude Code plugin parity (8 stacked PRs)

Runbook for an unattended agent implementing eight plans on a Linux server. Read
this file first, then the spec, then each plan in order. Nobody is available to
answer questions. Every design decision is already made: spec section 13 (D33 to
D104, including the reconciliations in 13.6, 13.7, 13.7b, the hook scope in 13.8 and the user review in 13.9) and section 14 (interface contract) override any earlier wording, and each
plan's "Decisions made where the spec is open" closes the code-level choices. If
something is still not covered, make the smallest choice consistent with the spec,
record it in the run log, and continue (see Stop rules for when not to).

## Documents

| What | Path |
|---|---|
| Spec (decisions D1 to D104, contracts) | `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md` |
| Fix list (evidence, per-PR scope) | `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md` |
| Run log (append) | `docs/superpowers/plans/2026-10-18-plugins-cc-log.md` |
| Impact scan (real install, read-only) | `python scripts/plugins_cc_scan.py --json` (default root `${CLAUDE_CONFIG_DIR:-~/.claude}/plugins`) |

## Order and branches

Strictly sequential. Each PR's branch is cut from the previous PR's branch tip after
that PR's gates are green and its PR is open.

| # | Plan | Branch | Cut from = PR base |
|---|---|---|---|
| 1 | `2026-10-18-plugins-cc-pr1-manifest.md` | `feat/plugins-cc-1-manifest` | `feat/plugins-cc-parity` |
| 2 | `2026-10-18-plugins-cc-pr2-agents-commands.md` | `feat/plugins-cc-2-agents-commands` | `feat/plugins-cc-1-manifest` |
| 3 | `2026-10-18-plugins-cc-pr3-hooks.md` | `feat/plugins-cc-3-hooks` | `feat/plugins-cc-2-agents-commands` |
| 4 | `2026-10-18-plugins-cc-pr4-user-config.md` | `feat/plugins-cc-4-user-config` | `feat/plugins-cc-3-hooks` |
| 5 | `2026-10-18-plugins-cc-pr5-marketplace.md` | `feat/plugins-cc-5-marketplace` | `feat/plugins-cc-4-user-config` |
| 6 | `2026-10-18-plugins-cc-pr6-extras.md` | `feat/plugins-cc-6-extras` | `feat/plugins-cc-5-marketplace` |
| 7 | `2026-10-18-plugins-cc-pr7-validator.md` | `feat/plugins-cc-7-validator` | `feat/plugins-cc-6-extras` |
| 8 | `2026-10-18-plugins-cc-pr8-lsp.md` | `feat/plugins-cc-8-lsp` | `feat/plugins-cc-7-validator` |

All plan files live in `docs/superpowers/plans/`.

## Preconditions (checked before PR 1 starts; stop if any fails)

```bash
git fetch origin
git switch feat/plugins-cc-parity && git pull --ff-only
test -z "$(git status --short)"                       # clean tree
ls docs/superpowers/plans/2026-10-18-plugins-cc-pr{1,2,3,4,5,6,7,8}-*.md
test -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/installed_plugins.json"         # real Claude Code plugins installed
gh auth status                                        # must be logged in
gh repo view --json nameWithOwner -q .nameWithOwner   # must print hRupanjan/ziro
```

`gh` must act as the repo owner's account. If `gh repo view` cannot see the repo,
the operator switches `gh` to an account that can (`gh auth switch`) before starting; the run
never constructs, asks for or prints a token (spec D84). Record `git rev-parse HEAD` as the run start
commit in the log.

## Setup (once)

```bash
uv python install 3.12
uv sync --all-packages --group evals   # evals group keeps mypy green on tests/evals
mkdir -p .nightly && echo ".nightly/" >> .git/info/exclude
uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/baseline.log
grep -E "^(FAILED|ERROR) " .nightly/baseline.log | sed 's/ - .*//' | sort > .nightly/baseline-failures.txt
wc -l < .nightly/baseline-failures.txt
uv run mypy .
python scripts/plugins_cc_scan.py --json > .nightly/scan-baseline.json
```

`.nightly/` is untracked scratch. Pre-existing failures are not yours to fix; a
gate means "no new failures versus baseline". Compare a later run the same way:
write its sorted `FAILED`/`ERROR` ids to a file and run
`comm -13 .nightly/baseline-failures.txt <that file>`; any printed line is new.

## Execution

- Per plan: `superpowers:subagent-driven-development` (fresh implementer per task,
  reviewer per task), or `superpowers:executing-plans` if subagents are unavailable.
- TDD as each plan states: failing test first, see it fail for the stated reason,
  implement, see it pass, commit.
- Tick each plan checkbox (`- [x]`) as it completes and include the plan file in
  that task's commit, so a restarted run resumes at the first unticked box. On a
  restart: find the highest-numbered PR branch that exists (`git branch -r --list
  'origin/feat/plugins-cc-*'` and local branches), switch to it, resume at its plan's
  first unticked box. If all its boxes are ticked but its PR is not open, run only the
  plan's final push/PR steps.
- Commit messages: conventional, ending with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Before each PR's first task: `git switch -c <branch> <cut-from branch>`.

## Gates

After every task: the task's own test command.

After every plan (before push):

```bash
uv run pytest tests -n 4 -q -m "not e2e" -p no:cacheprovider   # never -n auto (RAM)
uv run mypy .                                                  # green, no new declared Any
uv run ziro schema --check                                     # exit 0
python scripts/plugins_cc_scan.py --json > .nightly/scan-pr<N>.json
```

Scan pairs: before is `.nightly/scan-pr<N-1>.json` (`.nightly/scan-baseline.json` for
PR 1), after is `.nightly/scan-pr<N>.json`. The PR body shows their diff.

If the plan changed a config model, run `uv run ziro schema --write` first and
commit the regenerated `apps/web/public/schemas/v1/*.schema.json`, then `--check`
must pass. UI snapshot changes: regenerate only the snapshot the plan names, by node
id (this server is Linux, which snapshots require); never bulk-update a snapshot
file; inspect the SVG diff is the intended change; commit it.

## Review gate (every PR, before push)

1. One code-review subagent over `git diff <cut-from branch>...HEAD` (correctness
   and contract adherence against spec sections 13 and 14).
2. For PR 1, 3, 5, 6, 7 and 8 (they touch trust, code execution, paths, archives or downloads),
   a second security-review subagent over the same diff: path traversal and symlinks,
   trust gates (`plugin_dangerous_allowed`, strict and headless), subprocess argument
   handling, SSRF and redirect guards, secret handling, the spawn ceilings.
3. Fix every finding rated important or higher, with a test where it is a behavior
   bug; record lower findings in the PR body under "Known follow-ups". Re-run the
   gates after fixes.

## Push and PR (every PR)

```bash
git push -u origin <branch>
gh pr create --base <cut-from branch> --head <branch> \
  --title "<conventional title from the plan>" --body-file .nightly/pr<N>-body.md
```

PR body (written to `.nightly/pr<N>-body.md`, never committed): summary; decisions
implemented, by D-number; impact scan before and after (diff of the two JSON files);
test counts and gate results; review findings fixed and any left as follow-ups;
manual follow-ups (live checks not run). End the body with:

```
🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Record the PR URL in the log with one follow-up commit (`docs(plugins-cc): record PR <N> URL`), pushed normally. Never merge a PR, never push to
`feat/plugins-cc-parity` or `master`, never force-push (a restarted run that finds
its branch already pushed pushes new commits normally).

## Live checks (allowed, optional)

Live model calls and network access are allowed for the optional live steps the
plans mark as such (for example a `-p` smoke with the server's real plugins, a real public marketplace install, `pyright-langserver` for PR 8). They use
the model configured in the server's `.env`. A failing live check never blocks a PR:
record it in the PR body and the log. `tests/e2e -m e2e` may be run at the end of
PR 8 once, results recorded; it is not a gate.

## Stop rules

Stop the whole run (do not start the next PR) when:

- a task's tests still fail after 3 honest fix attempts;
- a gate fails and the cause is outside the current plan;
- the plan contradicts the code in a way no spec decision covers and the smallest
  consistent choice would change a public contract in spec section 14;
- a fix would weaken a security property: plugin trust gates, strict or headless
  inertness, the spawn ceilings, path containment, the secret detector, SSRF guards.

On stop: commit finished work only (never commit red tests), push the branch,
open the PR as a draft (`gh pr create --draft ...`) so the work is visible, write
the reason to the log, end.

## Never

- Write stdout or stderr from the graph background thread.
- Read or write the real `~/.claude` in tests (the conftest empty-registry seed
  stays; pass `claude_code_dir=` explicitly).
- Skip hooks, use `--no-verify`, or delete or `xfail` existing tests to get green.
  A test changed to a new seam keeps its assertions. Exception: a deletion,
  inversion or rewrite a plan task explicitly names; do it and record it in the log.
- Use `-n auto` for pytest.
- Use em-dashes in user-facing text.
- Print, log or commit a token or secret.

## Run log

Append to `docs/superpowers/plans/2026-10-18-plugins-cc-log.md`, committed with each
PR's last commit before push: PR, tasks done, commits, decisions made where a plan
still left a choice, deviations from a plan and why, gate results, review findings,
scan before/after, PR URL, stop reason if any, manual follow-ups. After PR 8, add a
final section: all eight PR URLs in merge order and the user's merge procedure from
spec section 9.
