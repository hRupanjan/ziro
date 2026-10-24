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

## PR 2: agent tools, # skills and commands, shell steps

- Plan: `2026-10-18-plugins-cc-pr2-agents-commands.md`; branch `feat/plugins-cc-2-agents-commands` from `feat/plugins-cc-1-manifest` (`f0474b7`).
- Tasks done: 1 to 13, plus Task 14 Steps 1 to 6 (the push and PR are Step 7, the push of this log Step 8).
- Commits: 37 on top of the base (`git log --oneline f0474b7..HEAD`): the task commits plus 8 review fix batches (10d1c34, 612b26d, f598e25, d2c4107, 1340be1, 44cc682, c7e26e8, ce59589, d25044a, 3164785, 88bee8b, 86ba9b4, 4b854b1, af6dba2, cc8816a, fe3f5bf, cd703b9, e7f74f6), the untrack commit 8146872 and the Task 14 docs commit.
- Decisions made where the plan left a choice: plan decisions 1 to 36 in the plan file. Added during review: quote state scan (`skills/frontmatter.py::inside_quote`) replaces the adjacent-quote check; fork output is returned as framed, fenced data; plugin agents without `memory:` run with the `project` agent scope only; `CompactionConfig.window_cap` carries the `autoCompactWindow` clamp (floor 8000); `trust.plugin_trust_hash(plugin_dir, entry=None)` binds the CC marketplace entry (PR 5 absorbs it); `_LAST_KW` is a TypedDict; a blocking fork honors `policy.timeout_s` and the spawn ledger.
- Deviations: scratch file committed then untracked (f598e25, 8146872); the Task 5 assertion a worker deleted was restored in 1340be1; trust hash now binds the CC marketplace entry (new surface, PR 5 must absorb); `/plugins trust <x>` no longer confirms a pending install (bare `trust` and `trust safe` do); several workers wrote implementation before the red run (shared tree).
- Gates: full suite 4256 passed, 0 failed, 3 skipped (baseline failures file empty, `comm -13` empty); `mypy .` Success (636 files); `ziro schema --check` up to date; `tests/test_config_schemas.py`, `tests/test_agents_md*.py` pass; no em-dashes added; no new declared `Any` (the diff's only `Any` text is a `Coroutine[Any, Any, None]` return type matching the file's existing form).
- Review findings: see `.nightly/pr2-*-review.md` and `.nightly/review-pr2-code.md`; all important findings fixed in the commits above; unfixed minors are listed under "Known follow-ups" in the PR body.
- Scan before/after: `scripts/plugins_cc_scan.py --json` identical (total 26, agent_tools_fm 3, agent_model_alias 5, cmd_allowed_tools 8). Acceptance against the real install (`~/.claude-alt/plugins` is a symlink to `~/.claude/plugins`): 26 plugins, 14 plugin agents (7 with mapped tools, 7 inheriting, 7 with a model tier), 0 trusted, 85 `#` entries (69 skills, 16 commands), 0 fork entries, 4 with shell steps, 37 `permission_widen` grants, 0 shadowed commands, 0 hidden skills leaked to the catalog; `ziro plugin info anthropic-plugin-directory/feature-dev` shows the `agent ...: tools ...` lines and `permission_widen x3`.
- PR URL: https://github.com/hRupanjan/ziro/pull/153
- Stop reason: none.
- Manual follow-ups: optional live check (trust feature-dev, spawn `feature-dev:code-explorer`, confirm `read_file`/`grep` in `/tasks`) skipped: it needs a paid model call; PR 3 registers skill `payload["hooks"]` and maps matchers with `ziro_to_cc`; PR 5 absorbs the trust-hash entry binding; PR 7 reports `validate_open_standard` warnings and owns the name-versus-folder warning.
