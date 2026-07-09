# PyPI publishing for `ziro-core` — design

**Date:** 2026-07-06
**Status:** approved
**Branch:** feature/monorepo-restructure

## Problem

The monorepo restructure moved the engine into `packages/ziro-core` (its own
wheel, import package `ziro`), and the root `ziro` distribution now **depends
on `ziro-core`**. The release workflow (`.github/workflows/release.yml`) still
builds only the root package (`uv build`), so `ziro-core` never reaches PyPI —
meaning the *next* `ziro` release would be uninstallable from PyPI (its
`ziro-core` dependency would not resolve). Independently, the user wants
`ziro-core` usable as an SDK in any project (`pip install ziro-core`).

## Decisions (from brainstorm)

- **Coupling:** lockstep, same tag. One `v*` tag publishes both `ziro` and
  `ziro-core` at the same version. Matches the existing hatch-vcs config —
  `packages/ziro-core/pyproject.toml` already reads the root repo tag via
  `raw-options = { root = "../.." }`.
- **PyPI state:** `ziro` is already published with Trusted Publishing set up;
  only a **pending publisher for `ziro-core`** needs registering (PyPI +
  TestPyPI).
- **Metadata:** polish both pyprojects (license, authors, urls, classifiers,
  keywords) so the PyPI pages aren't bare.
- **License:** MIT. No LICENSE file exists yet; add one.
- **Scaling:** chosen approach scales to future members (`ziro-gateway`, …)
  for free — `uv build --all-packages` picks up every workspace member; the
  only per-package cost is a one-time pending-publisher registration. If a
  future member must stay private, exclude it at that point (explicit
  `--package` flags, or the `Private :: Do Not Upload` classifier as a
  server-side backstop). If independent release cadence is ever needed,
  migrate to per-package tags then (YAGNI now).

## Design

### 1. Workflow change (`.github/workflows/release.yml`)

Build step: `uv build` → `uv build --all-packages`. One `dist/` then holds
four artifacts — `ziro` and `ziro-core`, sdist + wheel each. The two publish
jobs (`testpypi` on tag push, `pypi` on GitHub Release) are unchanged:
`pypa/gh-action-pypi-publish` uploads every file in `dist/`, so both projects
publish from the same job under the same GitHub environments.

Failure-ordering note: if the `ziro-core` upload were rejected mid-publish,
`ziro` could land with an unresolvable dep — the TestPyPI stage exists to
catch exactly that class of failure before production.

### 2. LICENSE

MIT text at the repo root, `Copyright (c) 2026 hRupanjan`. A copy also goes at
`packages/ziro-core/LICENSE`: hatchling's `license-files` cannot reference
files outside the project directory, so the core wheel needs its own copy
(static text; sync cost ~zero).

### 3. Metadata (both `pyproject.toml`s)

- `license = "MIT"` (PEP 639 SPDX expression) + `license-files = ["LICENSE"]`
- `authors = [{ name = "hRupanjan", email = "hrupanjan@gmail.com" }]`
- `[project.urls]` — `Repository = "https://github.com/hRupanjan/ziro"`,
  `Issues = "https://github.com/hRupanjan/ziro/issues"`
- `classifiers` — Development Status :: 4 - Beta; Intended Audience ::
  Developers; Programming Language :: Python :: 3.11 / 3.12 / 3.13; Topic ::
  Scientific/Engineering :: Artificial Intelligence. **No** `License ::`
  classifier — mixing license classifiers with a PEP 639 SPDX expression is
  rejected by current hatchling.
- `keywords` — core: agent, llm, langgraph, rag, memory; root: the same plus
  tui, cli.

### 4. Docs (`docs/RELEASING.md`)

- One-time setup: pending-publisher rows for project name `ziro-core` on both
  pypi.org and test.pypi.org — same owner (`hRupanjan`), repository (`ziro`),
  workflow (`release.yml`), and environment names (`pypi` / `testpypi`) as the
  existing `ziro` publishers.
- Smoke test gains a core check: `pip install ziro-core==X` from TestPyPI
  (with the real-PyPI extra index) → `python -c "import ziro"`.
- Note that the `ziro` wheel depends on `ziro-core`, so the core publish is
  mandatory for every release from now on.
- Note for future members: `--all-packages` publishes everything; keep a
  member private via explicit `--package` flags or the
  `Private :: Do Not Upload` classifier.

### 5. Verification

- Local `uv build --all-packages` → exactly 4 artifacts, `ziro` and
  `ziro-core` versions identical (both derived from the same root tag).
- `uvx twine check dist/*` passes (metadata renders, license recognized).
- Install the built `ziro-core` wheel into a scratch venv → `python -c
  "import ziro"` succeeds.

## Manual step (user, one-time)

Register the pending publisher for `ziro-core` on
https://pypi.org/manage/account/publishing/ and
https://test.pypi.org/manage/account/publishing/ (fields per §4). Cannot be
automated — web form behind the user's PyPI account.

## Out of scope

- Per-package tags / independent versioning (revisit if cadence diverges).
- Publishing any package other than `ziro` and `ziro-core`.
- Changing the dependency split between root and core (already done in prior
  commits on this branch).
