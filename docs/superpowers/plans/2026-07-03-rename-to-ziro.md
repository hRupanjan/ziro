# Rename Project: deepagent / deepagent_test → ziro

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove every trace of `deepagent`/`DeepAgent`/`DEEPAGENT` from the codebase itself and rename the product to `ziro`, without breaking imports, tests, or docker builds. **Out of scope by explicit user decision:** GitHub repo rename and local folder rename — both stay as `deepagent_test` / `hRupanjan/deepagent_test`.

**Architecture:** This is a mechanical rename, not a feature. The Python package itself is called `app` (not `deepagent`) — **no import paths change**. Scope is: distribution metadata, one Python class name (`DeepAgentTUI`), two env var prefixes, banner/wordmark strings, theme-name strings + a home-dir path convention, a Docker image tag, prose in docs. The repo's own folder name and GitHub remote are left untouched.

**Tech Stack:** Python 3.11, pytest, mypy, uv, Docker, Textual (SVG snapshot tests), grep/sed for bulk text.

## Global Constraints

- No behavior change — this is a pure rename. Every test that passes today must pass after, with only the expected string/name changes.
- Casing convention: `Ziro` (PascalCase, e.g. class names, wordmark title-case), `ziro` (lowercase, e.g. package name, theme names, docker tags, env-var-adjacent path segments), `ZIRO` (uppercase, e.g. banner wordmark, env var prefixes). This mirrors the existing `DeepAgent`/`deepagent`/`DEEPAGENT` casing pattern exactly.
- `uv.lock` is generated — never hand-edit it. Regenerate with `uv sync` after `pyproject.toml` changes.
- `tmp/*.json` and `.superpowers/sdd/*-report.md` contain baked-in absolute paths from old runs (scratch/report artifacts, not source) — leave them; they are not part of the codebase and will naturally age out. Do not spend a task "fixing" them.
- Do not touch anything under `.venv/`, `.git/`, `.mypy_cache/`, `.pytest_cache/` — generated/VCS-internal.
- **Do not rename the GitHub remote** (`hRupanjan/deepagent_test` stays as-is) **and do not rename the local project folder** (`D:\Lab\PythonPractice\deepagent_test` stays as-is) — user explicitly excluded both. Path/URL strings that merely *reference* the folder or repo name incidentally (e.g. inside `tmp/`, `.superpowers/sdd/` scratch files) are left alone per the constraint above, not renamed.

---

### Task 1: Package metadata

**Files:**
- Modify: `pyproject.toml:2` (`name = "deepagent-test"`), `pyproject.toml:84-85` (console scripts)
- Modify: `.env.example:7` (`OPENROUTER_APP_TITLE=DeepAgent`)
- Modify: `docs/planning/19-installable-package.md:543` (extras example string `"deepagent-test[guardrails-local,voice-local]"`)

- [ ] **Step 1:** In `pyproject.toml`, change:
  ```toml
  name = "deepagent-test"
  ```
  to:
  ```toml
  name = "ziro"
  ```
- [ ] **Step 2:** In `pyproject.toml`, change:
  ```toml
  [project.scripts]
  deepagent      = "app.main:main"
  deepagent-once = "app.cli.chat_once:main"
  manage-agents  = "app.cli.manage_agents:main"
  ```
  to:
  ```toml
  [project.scripts]
  ziro      = "app.main:main"
  ziro-once = "app.cli.chat_once:main"
  manage-agents  = "app.cli.manage_agents:main"
  ```
- [ ] **Step 3:** In `.env.example`, change `OPENROUTER_APP_TITLE=DeepAgent` to `OPENROUTER_APP_TITLE=Ziro`.
- [ ] **Step 4:** In `docs/planning/19-installable-package.md:543`, change `"deepagent-test[guardrails-local,voice-local]"` to `"ziro[guardrails-local,voice-local]"`.
- [ ] **Step 5:** Commit.
  ```bash
  git add pyproject.toml .env.example docs/planning/19-installable-package.md
  git commit -m "chore: rename package metadata deepagent-test -> ziro"
  ```

---

### Task 2: Env var prefixes (`DEEPAGENT_*` → `ZIRO_*`)

**Files:**
- Modify: `app/_hf_bootstrap.py:60,66` (`DEEPAGENT_EMBEDDINGS_OFFLINE`)
- Modify: `app/cli/runner.py:68,150` (`DEEPAGENT_RECURSION_LIMIT`)
- Modify: `tests/test_startup_perf.py:28,86` (`DEEPAGENT_EMBEDDINGS_OFFLINE`)
- Modify: `CLAUDE.md` (prose mention of `DEEPAGENT_EMBEDDINGS_OFFLINE=1` under F24)

**Interfaces:**
- Produces: env var names `ZIRO_EMBEDDINGS_OFFLINE`, `ZIRO_RECURSION_LIMIT` — anyone setting the old names in their shell/`.env` must switch (call this out to the user after the rename lands; it is a breaking env-var rename for existing local setups).

- [ ] **Step 1:** In `app/_hf_bootstrap.py`, replace both occurrences of `DEEPAGENT_EMBEDDINGS_OFFLINE` with `ZIRO_EMBEDDINGS_OFFLINE` (docstring at line 60, `os.environ.get(...)` at line 66).
- [ ] **Step 2:** In `app/cli/runner.py`, replace both occurrences of `DEEPAGENT_RECURSION_LIMIT` with `ZIRO_RECURSION_LIMIT` (the `os.environ.get(...)` call at line 68 and the comment at line 150).
- [ ] **Step 3:** In `tests/test_startup_perf.py`, replace both occurrences of `DEEPAGENT_EMBEDDINGS_OFFLINE` with `ZIRO_EMBEDDINGS_OFFLINE` (the monkeypatch delenv tuple at line 28, `monkeypatch.setenv` at line 86).
- [ ] **Step 4:** In `CLAUDE.md`, update the F24 section's mention of ``DEEPAGENT_EMBEDDINGS_OFFLINE=1`` to ``ZIRO_EMBEDDINGS_OFFLINE=1``.
- [ ] **Step 5:** Run the affected test to verify the rename didn't break it:
  ```bash
  pytest tests/test_startup_perf.py -v
  ```
  Expected: PASS
- [ ] **Step 6:** Commit.
  ```bash
  git add app/_hf_bootstrap.py app/cli/runner.py tests/test_startup_perf.py CLAUDE.md
  git commit -m "chore: rename DEEPAGENT_* env vars to ZIRO_*"
  ```

---

### Task 3: `DeepAgentTUI` → `ZiroTUI` class rename

**Files:**
- Modify: `app/tui/app.py:62-63` (class def + docstring), `:1094` (`__main__` block)
- Modify: `app/tui/__init__.py:36,38,47,49`
- Modify: `app/tui/demo.py:18,92,93`
- Modify: `app/main.py:492,514`
- Modify: `app/tui/mcp_panel.py:12,43` (comments referencing `DeepAgentTUI._submit`)
- Modify: `app/tui/skills_panel.py:3` (comment referencing `DeepAgentTUI.action_open_skills`)
- Modify: `app/commands/builtins.py:258,315` (comments referencing `DeepAgentTUI.action_open_mcp` / `action_open_skills`)
- Modify: every test file referencing `DeepAgentTUI` (import + instantiation): `tests/test_context_meter.py`, `tests/test_instant_tui.py`, `tests/test_mcp_panel.py`, `tests/test_thinking.py`, `tests/test_tui.py`, `tests/test_tui_reactive.py`, `tests/test_tui_snapshots.py`, `tests/test_tui_theme.py`

**Interfaces:**
- Produces: `class ZiroTUI(App)` in `app/tui/app.py` — the only public rename; every other file only imports/instantiates it.

- [ ] **Step 1:** In `app/tui/app.py`, rename the class:
  ```python
  class ZiroTUI(App):
      """The Ziro Textual application."""
  ```
  and update the `if __name__ == "__main__":` block's `ZiroTUI(runner).run()`.
- [ ] **Step 2:** Update `app/tui/app.py`'s module docstring line 1 (`"""DeepAgent terminal UI (Textual) — F12.`) to `"""Ziro terminal UI (Textual) — F12.`.
- [ ] **Step 3:** In `app/tui/__init__.py`, replace all 4 occurrences of `DeepAgentTUI` with `ZiroTUI`; update the module docstring (`"""DeepAgent Textual TUI front-end (F12).`) to `"""Ziro Textual TUI front-end (F12).`.
- [ ] **Step 4:** In `app/tui/demo.py`, replace the import and both usages of `DeepAgentTUI` with `ZiroTUI`.
- [ ] **Step 5:** In `app/main.py`, replace both occurrences (`from app.tui.app import ZiroTUI`, `app = ZiroTUI(`).
- [ ] **Step 6:** In `app/tui/mcp_panel.py`, `app/tui/skills_panel.py`, `app/commands/builtins.py`: update the comments referencing `DeepAgentTUI.<method>` to `ZiroTUI.<method>`.
- [ ] **Step 7:** In each test file listed above, replace every `DeepAgentTUI` (import and call sites) with `ZiroTUI`. Use a targeted search-replace per file — these are mechanical 1:1 substitutions, e.g.:
  ```bash
  for f in tests/test_context_meter.py tests/test_instant_tui.py tests/test_mcp_panel.py \
           tests/test_thinking.py tests/test_tui.py tests/test_tui_reactive.py \
           tests/test_tui_snapshots.py tests/test_tui_theme.py; do
    sed -i 's/DeepAgentTUI/ZiroTUI/g' "$f"
  done
  ```
- [ ] **Step 8:** Run the TUI test suite:
  ```bash
  pytest tests/test_tui.py tests/test_tui_reactive.py tests/test_tui_theme.py \
         tests/test_context_meter.py tests/test_instant_tui.py tests/test_mcp_panel.py \
         tests/test_thinking.py -v
  ```
  Expected: PASS (SVG snapshot tests are handled separately in Task 8 — `test_tui_snapshots.py` will still fail on the *title* string inside the `.raw` baselines until then; that's expected here).
- [ ] **Step 9:** Commit.
  ```bash
  git add app/tui/app.py app/tui/__init__.py app/tui/demo.py app/main.py app/tui/mcp_panel.py \
          app/tui/skills_panel.py app/commands/builtins.py tests/test_context_meter.py \
          tests/test_instant_tui.py tests/test_mcp_panel.py tests/test_thinking.py tests/test_tui.py \
          tests/test_tui_reactive.py tests/test_tui_snapshots.py tests/test_tui_theme.py
  git commit -m "refactor: rename DeepAgentTUI class to ZiroTUI"
  ```

---

### Task 4: Banner / wordmark / default app-title strings

**Files:**
- Modify: `app/main.py:37,43` (REPL banner wordmark)
- Modify: `app/tui/widgets.py:84,110` (TUI `HeaderBar` wordmark)
- Modify: `app/core/config.py:26` (`OPENROUTER_APP_TITLE` default)
- Modify: `tests/test_repl_banner.py:24`, `tests/test_tui_theme.py:69,83`

- [ ] **Step 1:** In `app/main.py`, change the docstring `"""The REPL startup banner: amber rule, DEEPAGENT wordmark, dim session lines.` to say `ZIRO wordmark`, and change:
  ```python
  head.append("DEEPAGENT", style="wordmark")
  ```
  to:
  ```python
  head.append("ZIRO", style="wordmark")
  ```
- [ ] **Step 2:** In `app/tui/widgets.py`, update the `HeaderBar` docstring (`"""Top identity strip: ``DEEPAGENT`` wordmark...`) to say ``ZIRO`` wordmark, and change:
  ```python
  f"[b]DEEPAGENT[/b]    "
  ```
  to:
  ```python
  f"[b]ZIRO[/b]    "
  ```
- [ ] **Step 3:** In `app/core/config.py:26`, change:
  ```python
  OPENROUTER_APP_TITLE = os.getenv("OPENROUTER_APP_TITLE", "DeepAgent")
  ```
  to:
  ```python
  OPENROUTER_APP_TITLE = os.getenv("OPENROUTER_APP_TITLE", "Ziro")
  ```
- [ ] **Step 4:** In `tests/test_repl_banner.py:24`, change `assert "DEEPAGENT" in out` to `assert "ZIRO" in out`.
- [ ] **Step 5:** In `tests/test_tui_theme.py:69,83`, change both `assert "DEEPAGENT" in ...` to `assert "ZIRO" in ...`.
- [ ] **Step 6:** Run:
  ```bash
  pytest tests/test_repl_banner.py tests/test_tui_theme.py -v
  ```
  Expected: PASS
- [ ] **Step 7:** Commit.
  ```bash
  git add app/main.py app/tui/widgets.py app/core/config.py tests/test_repl_banner.py tests/test_tui_theme.py
  git commit -m "chore: rename DEEPAGENT wordmark/banner strings to ZIRO"
  ```

---

### Task 5: Theme naming (`deepagent-{name}`) + home-dir path (`~/.deepagent/themes`)

**Files:**
- Modify: `app/tui/theme.py:90,117`
- Modify: `tests/test_themes.py:34,46,152,167`
- Modify: `tests/test_tui_theme.py:26,56,85,131,136,148`
- Modify: `app/tui/themes/README.md:10`

- [ ] **Step 1:** In `app/tui/theme.py`, change:
  ```python
  theme = Theme(
      name=f"deepagent-{p.name}",
  ```
  to:
  ```python
  theme = Theme(
      name=f"ziro-{p.name}",
  ```
- [ ] **Step 2:** In `app/tui/theme.py:117`, change:
  ```python
  HOME_THEMES = Path.home() / ".deepagent" / "themes"
  ```
  to:
  ```python
  HOME_THEMES = Path.home() / ".ziro" / "themes"
  ```
- [ ] **Step 3:** In `tests/test_themes.py`, replace all `"deepagent-carbon"` → `"ziro-carbon"`, `"deepagent-nordtest"` → `"ziro-nordtest"`, `"deepagent-gruvbox"` → `"ziro-gruvbox"` (lines 34, 46, 152, 167).
- [ ] **Step 4:** In `tests/test_tui_theme.py`, replace all `"deepagent-carbon"` → `"ziro-carbon"` (lines 26, 56, 85) and `"deepagent-nord"` → `"ziro-nord"` (lines 131, 136).
- [ ] **Step 5:** In `app/tui/themes/README.md:10`, change `~/.deepagent/themes/` to `~/.ziro/themes/`.
- [ ] **Step 6:** Run:
  ```bash
  pytest tests/test_themes.py tests/test_tui_theme.py -v
  ```
  Expected: PASS
- [ ] **Step 7:** Note for the user (not a code step): anyone with existing personal themes under `~/.deepagent/themes/` must move them to `~/.ziro/themes/` after this ships — the old path is no longer read.
- [ ] **Step 8:** Commit.
  ```bash
  git add app/tui/theme.py tests/test_themes.py tests/test_tui_theme.py app/tui/themes/README.md
  git commit -m "chore: rename deepagent-* theme names and ~/.deepagent home dir to ziro"
  ```

---

### Task 6: Docker / sandbox image tag (`deepagent-pdf` → `ziro-pdf`)

**Files:**
- Modify: `docker-compose.yml:20,23`
- Modify: `docker/pdf-sandbox/Dockerfile:4`
- Modify: `app/agents/researcher_docker/shell_policy.yaml:27`

- [ ] **Step 1:** In `docker-compose.yml`, change the comment `#   docker compose build pdf-sandbox      (tags deepagent-pdf:latest)` to reference `ziro-pdf:latest`, and change `image: deepagent-pdf:latest` to `image: ziro-pdf:latest`.
- [ ] **Step 2:** In `docker/pdf-sandbox/Dockerfile:4`, change the comment `# Build:  docker build -t deepagent-pdf:latest docker/pdf-sandbox` to `# Build:  docker build -t ziro-pdf:latest docker/pdf-sandbox`.
- [ ] **Step 3:** In `app/agents/researcher_docker/shell_policy.yaml:27`, change `sandbox_image: "deepagent-pdf:latest"` to `sandbox_image: "ziro-pdf:latest"`.
- [ ] **Step 4:** Rebuild the image under the new tag and confirm it builds:
  ```bash
  docker compose build pdf-sandbox
  docker images | grep ziro-pdf
  ```
  Expected: `ziro-pdf   latest   ...` present. (Confirm with the user before running `docker compose up`/removing the old `deepagent-pdf:latest` image — that's a local Docker state change, not just a repo edit.)
- [ ] **Step 5:** Commit.
  ```bash
  git add docker-compose.yml docker/pdf-sandbox/Dockerfile app/agents/researcher_docker/shell_policy.yaml
  git commit -m "chore: rename deepagent-pdf docker image tag to ziro-pdf"
  ```

---

### Task 7: Remaining misc code strings/comments

**Files:**
- Modify: `app/webfetch/models.py:22` (`user_agent` default)
- Modify: `app/main.py:549` (thread name `"deepagent-graph"`), `:564` (argparse `description`)
- Modify: `app/cli/chat_once.py:131` (argparse `description`)
- Modify: `app/cli/manage_agents.py:327` (argparse `description`)
- Modify: `app/cli/runner.py:1` (module docstring "every DeepAgent front-end")
- Modify: `app/__init__.py:1` (package docstring `"""DeepAgent package.`)
- Modify: `app/agents/researcher/hooks.yaml:57`, `app/agents/researcher_docker/hooks.yaml:57` (commented-out example: `logger -t deepagent-hook`)
- Modify: `tests/test_launch_sync.py:36,77` (`"DeepAgent: Run (pick agent)"` fixture string — see Task 8, this one is code not `.vscode/launch.json` prose, so it's listed here to keep in lockstep with Task 8's `.vscode/launch.json` edit)

- [ ] **Step 1:** In `app/webfetch/models.py:22`, change:
  ```python
  user_agent: str = "deepagent-webfetch/1.0 (+https://example.invalid/bot)"
  ```
  to:
  ```python
  user_agent: str = "ziro-webfetch/1.0 (+https://example.invalid/bot)"
  ```
- [ ] **Step 2:** In `app/main.py:549`, change `threading.Thread(target=_bg, name="deepagent-graph", daemon=True)` to `name="ziro-graph"`. Change line 564's `description="DeepAgent — LangGraph conversational agent"` to `description="Ziro — LangGraph conversational agent"`.
- [ ] **Step 3:** In `app/cli/chat_once.py:131`, change `description="DeepAgent — single-shot LLM-operable invocation"` to `description="Ziro — single-shot LLM-operable invocation"`.
- [ ] **Step 4:** In `app/cli/manage_agents.py:327`, change `description="Manage DeepAgent multi-agent profiles"` to `description="Manage Ziro multi-agent profiles"`.
- [ ] **Step 5:** In `app/cli/runner.py:1`, change the module docstring `"""Shared run-one-turn core for every DeepAgent front-end (TUI, ``-p`` headless,` to say `every Ziro front-end`.
- [ ] **Step 6:** In `app/__init__.py:1`, change `"""DeepAgent package.` to `"""Ziro package.`.
- [ ] **Step 7:** In `app/agents/researcher/hooks.yaml:57` and `app/agents/researcher_docker/hooks.yaml:57`, change the commented example `#     shell: "logger -t deepagent-hook 'pre {tool} {args_json}'"` to `logger -t ziro-hook`.
- [ ] **Step 8:** In `tests/test_launch_sync.py:36,77`, change `"DeepAgent: Run (pick agent)"` to `"Ziro: Run (pick agent)"` (must match Task 8's `.vscode/launch.json` edit exactly, or this test breaks).
- [ ] **Step 9:** Run:
  ```bash
  pytest tests/test_launch_sync.py -v
  ```
  Expected: FAIL at this point if Task 8 hasn't run yet (the fixture string won't match `.vscode/launch.json` until Task 8 lands) — note the dependency and do Task 8 immediately after, then re-run to confirm PASS.
- [ ] **Step 10:** Commit.
  ```bash
  git add app/webfetch/models.py app/main.py app/cli/chat_once.py app/cli/manage_agents.py \
          app/cli/runner.py app/__init__.py app/agents/researcher/hooks.yaml \
          app/agents/researcher_docker/hooks.yaml tests/test_launch_sync.py
  git commit -m "chore: rename remaining deepagent strings in code/comments to ziro"
  ```

---

### Task 8: `.vscode/` labels + prose docs bulk pass (README, CLAUDE.md, ROADMAP.md, docs/**)

**Files:**
- Modify: `.vscode/launch.json` (6 config `"name"` fields: `"DeepAgent: Run (pick agent)"`, `"DeepAgent: Run (interactive picker)"`, `"DeepAgent: Run Life Coach (default)"`, `"DeepAgent: Run Researcher"`, `"DeepAgent: chat_once (single-shot)"`, `"DeepAgent: manage agents (list)"`), plus its leading comment `// --- DeepAgent TUI rendering in the integrated terminal ---`
- Modify: `.vscode/settings.json` (comment mention)
- Modify: `README.md` (4 hits, incl. title `# DeepAgent`), `CLAUDE.md` (remaining prose hits beyond Task 2's env var), `ROADMAP.md` (32 hits, incl. title `# DeepAgent Feature Roadmap`), `docs/folder-architecture.md` (2 hits), `docs/audit-log.md`, and all 21 files under `docs/planning/*.md` + all files under `docs/superpowers/plans/*.md` and `docs/superpowers/specs/*.md` that matched the grep

**Interfaces:**
- Consumes: nothing from earlier tasks except Task 7's `tests/test_launch_sync.py` string, which this task's `.vscode/launch.json` edit must match exactly.

- [ ] **Step 1:** Edit `.vscode/launch.json` — rename all 6 `"name"` fields and the header comment from `DeepAgent` to `Ziro`, e.g. `"DeepAgent: Run (pick agent)"` → `"Ziro: Run (pick agent)"`. Keep the rest of each config (program args, env) unchanged.
- [ ] **Step 2:** Edit `.vscode/settings.json` — same `DeepAgent` → `Ziro` swap in its comment.
- [ ] **Step 3:** Run the full prose bulk-replace across docs (case-sensitive, three passes so casing is preserved: `DeepAgent`→`Ziro`, `DEEPAGENT`→`ZIRO`, `deepagent`→`ziro`). Scope it to the doc/prose files only — code files were already hand-edited in Tasks 1-7, and re-running this over them is harmless (idempotent) but keep the file list tight to avoid touching `tmp/` or `.superpowers/sdd/` report artifacts. **Exclude this plan file itself** (`docs/superpowers/plans/2026-07-03-rename-to-ziro.md`) — it's the only doc that intentionally spells out `deepagent_test` as the thing being *kept*, and a blind sed would corrupt that sentence into nonsense:
  ```bash
  FILES="README.md CLAUDE.md ROADMAP.md docs/folder-architecture.md docs/audit-log.md"
  FILES="$FILES $(ls docs/planning/*.md)"
  FILES="$FILES $(ls docs/superpowers/plans/*.md 2>/dev/null | grep -v 2026-07-03-rename-to-ziro.md)"
  FILES="$FILES $(ls docs/superpowers/specs/*.md 2>/dev/null)"
  for f in $FILES; do
    sed -i 's/DeepAgent/Ziro/g; s/DEEPAGENT/ZIRO/g; s/deepagent/ziro/g' "$f"
  done
  ```
- [ ] **Step 4:** Spot-check the title lines landed correctly:
  ```bash
  head -1 README.md ROADMAP.md
  ```
  Expected: `# Ziro` and `# Ziro Feature Roadmap`.
- [ ] **Step 5:** Confirm no stray `deepagent` remains in the scoped doc set (case-insensitive):
  ```bash
  grep -il deepagent README.md CLAUDE.md ROADMAP.md docs/folder-architecture.md docs/audit-log.md docs/planning/*.md docs/superpowers/plans/*.md docs/superpowers/specs/*.md
  ```
  Expected: no output.
- [ ] **Step 6:** Run:
  ```bash
  pytest tests/test_launch_sync.py -v
  ```
  Expected: PASS (this closes the dependency noted in Task 7 Step 9).
- [ ] **Step 7:** Commit.
  ```bash
  git add .vscode/launch.json .vscode/settings.json README.md CLAUDE.md ROADMAP.md \
          docs/folder-architecture.md docs/audit-log.md docs/planning docs/superpowers
  git commit -m "docs: rename deepagent references to ziro across docs and vscode configs"
  ```

---

### Task 9: Regenerate `uv.lock`, full verification sweep

**Files:**
- Modify: `uv.lock` (regenerated, not hand-edited)

- [ ] **Step 1:** Regenerate the lockfile against the new `pyproject.toml` name:
  ```bash
  uv sync
  ```
  Expected: resolves and installs cleanly under the new project name `ziro`.
- [ ] **Step 2:** Type-check:
  ```bash
  mypy .
  ```
  Expected: no new errors vs. pre-rename baseline.
- [ ] **Step 3:** Regenerate the TUI SVG snapshot baselines (they bake in the old `DeepAgentTUI` app title, per the earlier grep hits in `tests/__snapshots__/test_tui_snapshots/*.raw`):
  ```bash
  pytest tests/test_tui_snapshots.py --snapshot-update
  ```
- [ ] **Step 4:** Run the full test suite:
  ```bash
  pytest
  ```
  Expected: PASS (aside from any pre-existing unrelated flakiness — compare against a pre-rename baseline run if unsure).
- [ ] **Step 5:** Final residual-string sweep over the whole tracked tree (excludes generated/VCS dirs and the known scratch artifacts called out in Global Constraints):
  ```bash
  git ls-files | xargs grep -il deepagent 2>/dev/null
  ```
  Expected: only `tmp/test-75.json`, `.superpowers/sdd/task-*-report.md` (if tracked), and this plan file itself (`docs/superpowers/plans/2026-07-03-rename-to-ziro.md`, which intentionally documents the kept `deepagent_test` name/remote) — everything else must be empty. Investigate and fix anything else that shows up.
- [ ] **Step 6:** Commit.
  ```bash
  git add uv.lock tests/__snapshots__
  git commit -m "chore: regenerate uv.lock and TUI snapshots after ziro rename"
  ```

---

## Explicitly Out of Scope

Per user decision, this plan does **not**:
- Rename the GitHub repo (`hRupanjan/deepagent_test` stays as the remote/URL).
- Rename the local project folder (`D:\Lab\PythonPractice\deepagent_test` stays as the working directory).

Everything else — package name, console scripts, the `DeepAgentTUI` class, env vars, banner/theme strings, docker tag, all docs prose — is renamed to `ziro`/`Ziro`/`ZIRO`.

## Self-Review Notes

- **Spec coverage:** package metadata (Task 1), env vars (Task 2), the one Python class name (Task 3), banner/title strings (Task 4), theme names + home dir (Task 5), docker tag (Task 6), remaining code strings (Task 7), `.vscode` + all prose docs (Task 8), lockfile/snapshot/verification (Task 9) — every file the initial repo-wide grep surfaced is accounted for in exactly one task, except the two known scratch/report artifacts and this plan file itself, all explicitly excluded in Global Constraints.
- **Ordering dependency:** Task 7 Step 8 (`tests/test_launch_sync.py`) and Task 8 Step 1 (`.vscode/launch.json`) must land together — Task 7 calls this out and Task 8 Step 6 re-confirms the test passes once both are in.
- **Casing consistency:** `ZiroTUI` (Task 3) is referenced identically in Tasks 3's own comment-updates and nowhere else redefined under a different spelling.
