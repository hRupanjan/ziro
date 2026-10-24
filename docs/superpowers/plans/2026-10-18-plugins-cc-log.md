# Unattended run log: Claude Code plugin parity

Appended by the run (see `2026-10-18-plugins-cc-runbook.md`, section "Run log").
One section per PR, in order.

## PR 1: manifest parser, path variables, headersHelper

- Plan: `2026-10-18-plugins-cc-pr1-manifest.md`; branch `feat/plugins-cc-1-manifest` from `feat/plugins-cc-parity` (`038b418`).
- Tasks done: 1 to 18 (Task 18 Steps 1 to 7; the push and PR are Step 8).
- Commits: 30 on top of the base (`git log --oneline feat/plugins-cc-parity..HEAD`): 17 task commits plus review-fix commits 6083fad, 5f3f83f, 12458a1, 4fa4cd2, 8c3966d, 425e5bd, 9328daa, fc18078, c50a4d7, 978d6e4, e3c7891, 4bcd542, a596feb, and the Task 18 docs commit.
- Decisions made where the plan left a choice: SKILL.md body located as the stripped tail via `split_frontmatter` + `rfind`; slot regex `[A-Za-z0-9_-][A-Za-z0-9._-]*` with reserved `data`, `.staging`, `installed.json`; `_rmtree` deletes only a strict child of its root; data-dir name capped at 100 chars plus an 8-char sha256 suffix; headersHelper runs shell=False (`shlex.split` on POSIX); Textual targets use `escape_markup(printable_ascii(v))`, Rich consoles `rich.markup.escape(printable_ascii(v))`; stat-only failures are a silent skip, listings give notes.
- Deviations: Task 4 Step 3 stub skipped (Task 5 creates the function); Task 17 had no red phase; Task 8 test used a second tmp manifest; Task 15 shell=False versus Decision 20 (plan text updated); review fixes went beyond the plan.
- Gates: full suite 3995 passed, 0 failed, 3 skipped (baseline 3774 passed, 0 failed, 3 skipped; no new failures); `mypy .` Success (608 files); `ziro schema --check` clean; no em-dashes added; no new declared `Any`.
- Review findings: see `.nightly/pr1-*-review.md`; all fixed in the commits above except the follow-ups listed in the PR body (trust hash not covering the CC marketplace entry, deferred to PR 5; headersHelper process-group kill; minors).
- Scan before/after: `scripts/plugins_cc_scan.py --json` identical (total 26, author_object 22, manifest.skills 1, manifest.hooks 1, mcp_no_wrapper 2, md_plugin_root 4). Import before: components {agent 14, command 16, hook 23, mcp_server 1, skill 42}, with_components 20, author_dict_repr 22. After: {agent 14, command 16, hook 26, lsp_server 3, mcp_server 4, skill 69}, with_components 26, author_dict_repr 0, plugins_with_notes 2. No plugin lost a kind. Splitter differences on the install: 0.
- PR URL: https://github.com/hRupanjan/ziro/pull/152
- Stop reason: none.
- Manual follow-ups: optional live check of a trusted http server with a real `headersHelper`; env-var expansion in plugin MCP config is not done (decision 15); `user_config_schema` and `dependencies` land in PR 4.
