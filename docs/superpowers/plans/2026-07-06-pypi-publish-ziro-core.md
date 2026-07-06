# PyPI Publishing for ziro-core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish `ziro-core` to PyPI in lockstep with `ziro` — same `v*` tag, same release workflow — with proper license + metadata on both packages.

**Architecture:** The release workflow's build step switches from `uv build` (root only) to `uv build --all-packages` (every workspace member), so one `dist/` holds both packages' sdists + wheels and the existing TestPyPI/PyPI publish jobs upload both. LICENSE + PEP 639 metadata land in both `pyproject.toml`s. `docs/RELEASING.md` gains the ziro-core one-time setup + smoke test.

**Tech Stack:** uv workspaces, hatchling + hatch-vcs, GitHub Actions, pypa/gh-action-pypi-publish (Trusted Publishing/OIDC), twine (check only).

**Spec:** `docs/superpowers/specs/2026-07-06-pypi-publish-ziro-core-design.md`

## Global Constraints

- License is MIT, copyright line exactly: `Copyright (c) 2026 hRupanjan`
- Author metadata exactly: `name = "hRupanjan"`, `email = "hrupanjan@gmail.com"`
- Use PEP 639 SPDX `license = "MIT"`; do NOT add any `License ::` classifier (hatchling rejects mixing them)
- Lockstep versioning: both packages derive version from the root repo `v*` tag (already configured; do not touch `[tool.hatch.version]`)
- No behavior/code changes — config, docs, and CI only; `mypy`/`pytest` runs not required
- This repo is on Windows; run verification commands via Git Bash (the Bash tool)

---

### Task 1: LICENSE files

**Files:**
- Create: `LICENSE` (repo root)
- Create: `packages/ziro-core/LICENSE` (identical copy — hatchling `license-files` cannot reference outside the project dir)

**Interfaces:**
- Produces: `LICENSE` files that Task 2 and Task 3 reference via `license-files = ["LICENSE"]`

- [ ] **Step 1: Write `LICENSE` at repo root**

Exact content (standard MIT):

```text
MIT License

Copyright (c) 2026 hRupanjan

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

- [ ] **Step 2: Copy to `packages/ziro-core/LICENSE`**

Write the identical content to `packages/ziro-core/LICENSE` (byte-for-byte same text).

- [ ] **Step 3: Verify both files exist and match**

Run: `diff LICENSE packages/ziro-core/LICENSE && echo IDENTICAL`
Expected: `IDENTICAL` (no diff output)

- [ ] **Step 4: Commit**

```bash
git add LICENSE packages/ziro-core/LICENSE
git commit -m "chore: add MIT LICENSE (root + ziro-core copy for wheel inclusion)"
```

---

### Task 2: ziro-core metadata polish

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` (the `[project]` table, lines 1–6 region)

**Interfaces:**
- Consumes: `packages/ziro-core/LICENSE` from Task 1
- Produces: valid PEP 639 metadata that Task 6's `twine check` validates

- [ ] **Step 1: Add metadata fields to `[project]`**

In `packages/ziro-core/pyproject.toml`, after the `readme = "README.md"` line and before `requires-python`, insert:

```toml
license = "MIT"
license-files = ["LICENSE"]
authors = [{ name = "hRupanjan", email = "hrupanjan@gmail.com" }]
keywords = ["agent", "llm", "langgraph", "rag", "memory"]
classifiers = [
    "Development Status :: 4 - Beta",
    "Intended Audience :: Developers",
    "Programming Language :: Python :: 3.11",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
    "Topic :: Scientific/Engineering :: Artificial Intelligence",
]
```

And at the end of the file (after `[tool.hatch.build.targets.wheel]` section), add:

```toml
[project.urls]
Repository = "https://github.com/hRupanjan/ziro"
Issues = "https://github.com/hRupanjan/ziro/issues"
```

Note: `[project.urls]` is a sub-table of `[project]` in TOML but may appear anywhere; placing it after the tool tables is valid. If preferred, place it directly after the `all = [...]` optional-dependencies line — either position parses identically. IMPORTANT: do NOT add a `License :: OSI Approved :: MIT License` classifier — hatchling rejects license classifiers when the SPDX `license` expression is set.

- [ ] **Step 2: Verify the package still builds**

Run: `uv build --package ziro-core`
Expected: exits 0; `dist/` gains `ziro_core-<version>.tar.gz` and `ziro_core-<version>-py3-none-any.whl` (version will be a dev version like `0.2.1.dev<N>+g<sha>` on an untagged tree — that's correct)

- [ ] **Step 3: Verify LICENSE landed in the wheel**

Run: `unzip -l dist/ziro_core-*.whl | grep -i license`
Expected: a line showing `ziro_core-<version>.dist-info/licenses/LICENSE`

- [ ] **Step 4: Commit**

```bash
git add packages/ziro-core/pyproject.toml
git commit -m "chore(ziro-core): PyPI metadata — license, authors, urls, classifiers, keywords"
```

---

### Task 3: root ziro metadata polish

**Files:**
- Modify: `pyproject.toml` (repo root, `[project]` table)

**Interfaces:**
- Consumes: root `LICENSE` from Task 1
- Produces: valid PEP 639 metadata that Task 6's `twine check` validates

- [ ] **Step 1: Add metadata fields to `[project]`**

In root `pyproject.toml`, after the `readme = "README.md"` line and before `requires-python`, insert:

```toml
license = "MIT"
license-files = ["LICENSE"]
authors = [{ name = "hRupanjan", email = "hrupanjan@gmail.com" }]
keywords = ["agent", "llm", "langgraph", "rag", "memory", "tui", "cli"]
classifiers = [
    "Development Status :: 4 - Beta",
    "Intended Audience :: Developers",
    "Programming Language :: Python :: 3.11",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
    "Topic :: Scientific/Engineering :: Artificial Intelligence",
]
```

And add (e.g. directly above the `[project.scripts]` section at the end):

```toml
[project.urls]
Repository = "https://github.com/hRupanjan/ziro"
Issues = "https://github.com/hRupanjan/ziro/issues"
```

Same rule: NO `License ::` classifier.

- [ ] **Step 2: Verify the root package still builds**

Run: `uv build`
Expected: exits 0; `dist/` gains `ziro-<version>.tar.gz` + `ziro-<version>-py3-none-any.whl`

- [ ] **Step 3: Commit**

```bash
git add pyproject.toml
git commit -m "chore: PyPI metadata on root ziro — license, authors, urls, classifiers, keywords"
```

---

### Task 4: release workflow builds all workspace packages

**Files:**
- Modify: `.github/workflows/release.yml:31` (the `Build` step)

**Interfaces:**
- Consumes: nothing from earlier tasks (independent)
- Produces: a `dist/` artifact containing all four files that both publish jobs upload

- [ ] **Step 1: Change the build command**

In `.github/workflows/release.yml`, replace:

```yaml
      - name: Build
        run: uv build          # -> dist/ziro-<version>.tar.gz + .whl
```

with:

```yaml
      - name: Build
        run: uv build --all-packages   # -> dist/: ziro + ziro-core, sdist + wheel each
```

The `testpypi` and `pypi` jobs need no change — `pypa/gh-action-pypi-publish` uploads every file in `dist/`, and each PyPI project trusts this same workflow + environment.

- [ ] **Step 2: Verify the command locally (mirrors CI)**

Run: `rm -rf dist && uv build --all-packages && ls dist/`
Expected: exactly 4 files — `ziro-<V>.tar.gz`, `ziro-<V>-py3-none-any.whl`, `ziro_core-<V>.tar.gz`, `ziro_core-<V>-py3-none-any.whl` — with the SAME `<V>` on all four

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/release.yml
git commit -m "ci: release builds all workspace packages (ziro + ziro-core) into one dist/"
```

---

### Task 5: RELEASING.md — ziro-core setup, smoke test, notes

**Files:**
- Modify: `docs/RELEASING.md`

**Interfaces:**
- Consumes: workflow behavior from Task 4 (what CI now publishes)
- Produces: the runbook the user follows for the next release; documents the manual pending-publisher step

- [ ] **Step 1: Title + intro reflect two packages**

Change the H1 and first paragraph. Replace:

```markdown
# Releasing `ziro`

The CLI ships to PyPI so anyone can `pipx install ziro`. Version is **derived
```

with:

```markdown
# Releasing `ziro` + `ziro-core`

Every release publishes **two packages in lockstep** from the same `v*` tag:
`ziro` (the CLI/TUI frontend) and `ziro-core` (the engine SDK, `pip install
ziro-core`). The `ziro` wheel **depends on** `ziro-core`, so the core publish
is mandatory — never skip it. Version is **derived
```

- [ ] **Step 2: Add the ziro-core pending-publisher rows**

In the "Register the Trusted Publisher" section, after the existing PyPI table (which ends with `| Environment name | \`pypi\` |`), insert:

```markdown
**ziro-core** (one-time, same page) — repeat *Add a pending publisher* with the
identical Owner/Repository/Workflow/Environment values but
**PyPI Project Name = `ziro-core`**. Do the same on TestPyPI (environment
`testpypi`). Each PyPI project needs its own publisher entry even though they
share one workflow.
```

- [ ] **Step 3: Extend the smoke test**

After the existing `pipx install ... ziro==0.2.0 / ziro --help / pipx uninstall ziro` block, add:

```markdown
**Smoke-test `ziro-core` as an SDK** (same TestPyPI index trick):

```bash
uv run --isolated --no-project \
  --index https://test.pypi.org/simple/ \
  --default-index https://pypi.org/simple/ \
  --with ziro-core==0.2.0 \
  python -c "import ziro; print('ziro-core OK')"
```
```

(Nested fence note: when editing, use a 4-backtick outer fence or place the bash block as a sibling — the file already uses plain triple-fenced blocks, so just add the paragraph then the triple-fenced bash block.)

- [ ] **Step 4: Add the future-packages note**

At the end of the "Versioning notes (hatch-vcs)" section, append:

```markdown

## Adding more workspace packages later

`uv build --all-packages` builds **every** `packages/*` member, and the publish
jobs upload everything in `dist/` — so a new package (e.g. `ziro-gateway`)
ships automatically on the next tag. Per new package, the only one-time step is
registering its pending publisher on PyPI + TestPyPI (same table as above, new
project name). To keep a member **private**, either switch the build step to
explicit `--package` flags, or give the member the
`Private :: Do Not Upload` trove classifier so PyPI rejects it server-side.
```

- [ ] **Step 5: Verify rendering**

Run: `grep -n "ziro-core" docs/RELEASING.md | head -20`
Expected: hits in title/intro, pending-publisher section, smoke test, future-packages note

- [ ] **Step 6: Commit**

```bash
git add docs/RELEASING.md
git commit -m "docs: RELEASING covers ziro-core — publisher setup, SDK smoke test, future packages"
```

---

### Task 6: End-to-end verification

**Files:**
- No file changes — verification only (plus checkbox updates in this plan)

**Interfaces:**
- Consumes: everything from Tasks 1–5

- [ ] **Step 1: Clean build of all packages**

Run: `rm -rf dist && uv build --all-packages && ls dist/`
Expected: 4 artifacts, identical version on all (dev version on untagged tree is correct)

- [ ] **Step 2: twine metadata check**

Run: `uvx twine check dist/*`
Expected: `PASSED` for all 4 files (warnings OK, no errors). Validates the PEP 639 license expression + README rendering.

- [ ] **Step 3: Install built ziro-core wheel in isolated env, import it**

Run (Git Bash; heavy deps resolve from the warm uv cache):

```bash
uv run --isolated --no-project --with "$(ls dist/ziro_core-*.whl)" python -c "import ziro; import ziro.rag, ziro.tools; print('ziro-core import OK')"
```

Expected: `ziro-core import OK`

- [ ] **Step 4: Confirm versions match across both packages**

Run: `ls dist/ | sed -E 's/^(ziro_core|ziro)-([^-]+).*/\2/' | sort -u`
Expected: exactly ONE version string printed

- [ ] **Step 5: Remind the user of the manual step**

Tell the user: register the pending publisher for `ziro-core` on
https://pypi.org/manage/account/publishing/ AND
https://test.pypi.org/manage/account/publishing/ — Owner `hRupanjan`, Repository
`ziro`, Workflow `release.yml`, Environment `pypi` (resp. `testpypi`). Must be
done BEFORE pushing the next `v*` tag, or the TestPyPI job fails for ziro-core.

- [ ] **Step 6: Final commit (plan checkboxes)**

```bash
git add docs/superpowers/plans/2026-07-06-pypi-publish-ziro-core.md
git commit -m "docs: check off ziro-core PyPI publishing plan"
```
