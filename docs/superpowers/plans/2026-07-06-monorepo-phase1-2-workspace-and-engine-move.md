# Monorepo Phase 1+2: uv Workspace + Engine Move Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert the repo into a uv workspace and move the whole agent engine out of `app/` into `packages/ziro-core/src/ziro/`, keeping every existing `app.*` import working through shims and the full test suite green.

**Architecture:** Spec = `docs/superpowers/specs/2026-07-06-monorepo-sdk-split-design.md` (phases 1–2). A meta-path finder in `app/__init__.py` aliases moved `app.<pkg>` imports to the identical `ziro.<pkg>` module objects (lazy, single module identity, no torch at import). Frontends (`app/main.py`, `app/tui`, `app/commands`, `app/onboarding`, `app/cli` minus `runner.py`) stay in `app/` until phase 4. `create_agent` (phase 3) and the gateway (phase 5) are separate later plans.

**Tech Stack:** uv workspace, hatchling + hatch-vcs, pytest, mypy.

## Global Constraints

- Python `>=3.11.9`; repo runs on Windows — use the Bash tool (Git Bash) for `git mv`/`sed` steps exactly as written.
- Full `pytest` suite green at the end of every task. `mypy .` green at the end of tasks that say so.
- `import app.main` and `import app.tui.app` must stay torch-free (existing F26 subprocess tests enforce it). `import ziro` must stay torch-free (existing SDK surface tests enforce it).
- No behavior change: same commands, same config files, same data locations in a dev checkout.
- Lockstep versioning: every package takes its version from the root git tag via hatch-vcs.
- Do not publish any wheel mid-migration; the ziro-core wheel is standalone-valid only at the end of this plan.
- Commit at the end of every task (messages given per task).

## Moved-module map (used by several tasks)

`app/X` → `ziro/X` for X in:
`_hf_bootstrap.py, agents/ (data), capabilities/, clarify/, compaction/, core/, flavours/ (data), fs/, graph/, guardrails/, handoff/, hooks/, io/, llm/, memory/, permissions/, queue/, rag/, subagents/, tasks/, tools/, voice/, webfetch/`

Special moves (engine code currently living under frontend packages):

| Old | New | Why |
|---|---|---|
| `app/cli/runner.py` | `ziro/runtime/runner.py` | shared turn core = engine |
| `app/onboarding/env_store.py` | `ziro/state/env_store.py` | `core/config.py` imports it |
| `app/onboarding/threads_index.py` | `ziro/state/threads_index.py` | `core/thread_titles.py`, `memory/checkpointer.py`, `runner.py` import it |
| `app/onboarding/users.py` | `ziro/state/users.py` | `runner.py` imports it |
| `ziro/capabilities.py` (facade file) | `ziro/capabilities/handle.py` | dir/file name collision with moved `app/capabilities/` |

`app/onboarding/{flow,prompts,validate}.py` and everything else in `app/{tui,commands,onboarding,cli,main.py}` stay put (phase 4).

---

### Task 1: uv workspace scaffold + move the SDK facade into ziro-core

**Files:**
- Create: `packages/ziro-core/pyproject.toml`, `packages/ziro-core/README.md`
- Move: `ziro/` (repo root) → `packages/ziro-core/src/ziro/`
- Modify: `pyproject.toml` (root), `.gitignore`

**Interfaces:**
- Produces: workspace member `ziro-core` (dist name) providing import package `ziro`; root dist `ziro` now depends on it. Later tasks put engine code under `packages/ziro-core/src/ziro/`.

- [ ] **Step 1: Move the facade package**

```bash
mkdir -p packages/ziro-core/src
git mv ziro packages/ziro-core/src/ziro
```

- [ ] **Step 2: Create `packages/ziro-core/pyproject.toml`**

```toml
[project]
name = "ziro-core"
dynamic = ["version"]
description = "Ziro SDK — the agent engine (graph, tools, memory, RAG, guardrails, LLM adapters)"
readme = "README.md"
requires-python = ">=3.11.9"
# Engine dependencies move here from the root pyproject in Task 4.
dependencies = []

[build-system]
requires = ["hatchling", "hatch-vcs"]
build-backend = "hatchling.build"

# Lockstep version from the ROOT repo's git tag.
[tool.hatch.version]
source = "vcs"
raw-options = { root = "../.." }

[tool.hatch.build.hooks.vcs]
version-file = "src/ziro/_version.py"

[tool.hatch.build.targets.wheel]
packages = ["src/ziro"]
```

- [ ] **Step 3: Create `packages/ziro-core/README.md`**

```markdown
# ziro-core

The Ziro SDK: the agent engine (LangGraph graph, progressive tools, memory,
RAG, guardrails, compaction, LLM adapters). Import package: `ziro`.

`pip install ziro` (the meta package) for the full TUI experience;
`pip install ziro-core` for the embeddable SDK alone.
```

- [ ] **Step 4: Edit the root `pyproject.toml`**

Apply exactly these changes (leave everything else untouched):

```toml
# 1. In [project] dependencies, ADD (keep all existing entries for now):
    "ziro-core",

# 2. REPLACE the wheel packages line:
[tool.hatch.build.targets.wheel]
packages = ["app", "skills"]

# 3. DELETE these two sections entirely (ziro-core owns them now):
[tool.hatch.build.targets.wheel.force-include]
"ziro/py.typed" = "ziro/py.typed"

[tool.hatch.build.hooks.vcs]
version-file = "ziro/_version.py"

# 4. ADD at the end of the [tool.uv] section area:
[tool.uv.workspace]
members = ["packages/*"]

[tool.uv.sources]
ziro-core = { workspace = true }
```

- [ ] **Step 5: Update `.gitignore`**

Replace the line `ziro/_version.py` (if present; search for `_version.py`) with:

```
packages/ziro-core/src/ziro/_version.py
```

- [ ] **Step 6: Sync and verify imports**

```bash
uv sync
uv run python -c "import ziro; print(ziro.__version__); import sys; assert 'torch' not in sys.modules"
```

Expected: a dev version string prints; no assertion error.

- [ ] **Step 7: Run the SDK surface tests + smoke subset**

```bash
uv run pytest tests/test_sdk_surface.py tests/test_init.py -q
```

Expected: PASS.

- [ ] **Step 8: Run the full suite**

```bash
uv run pytest -q
```

Expected: same pass/fail set as on the base commit (run `git stash && uv run pytest -q` first if you need the baseline; unstash after).

- [ ] **Step 9: Commit**

```bash
git add -A
git commit -m "build: uv workspace + ziro-core member; move SDK facade to packages/ziro-core"
```

---

### Task 2: `app.*` → `ziro.*` alias finder + pilot move (`app/fs`)

Prove the aliasing pattern on the smallest, stdlib-only engine package before the bulk move.

**Files:**
- Modify: `app/__init__.py`
- Move: `app/fs/` → `packages/ziro-core/src/ziro/fs/`
- Test: `tests/test_app_alias.py` (new)

**Interfaces:**
- Produces: `_ZiroAliasFinder` + `_MOVED` set in `app/__init__.py`. Task 3 extends `_MOVED`. Contract: for any name in `_MOVED`, `import app.<name>[.sub]` returns the **same module object** as `import ziro.<name>[.sub]`.

- [ ] **Step 1: Write the failing test** — `tests/test_app_alias.py`:

```python
"""The app.* legacy namespace aliases moved engine modules to ziro.* —
same module object (no double execution), lazy (no torch at import app)."""
import importlib
import subprocess
import sys


def test_moved_module_identity():
    import app.fs.tools as legacy
    import ziro.fs.tools as real

    assert legacy is real


def test_moved_package_identity():
    import app.fs as legacy
    import ziro.fs as real

    assert legacy is real


def test_import_app_stays_torch_free():
    code = "import app; import sys; assert 'torch' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_unmoved_modules_untouched():
    import app.onboarding.flow as flow

    assert flow.__name__ == "app.onboarding.flow"
```

- [ ] **Step 2: Run it to verify it fails**

```bash
uv run pytest tests/test_app_alias.py -q
```

Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.fs'` (and identity asserts fail).

- [ ] **Step 3: Move the pilot package and rewrite its internal imports**

```bash
git mv app/fs packages/ziro-core/src/ziro/fs
grep -rl "\bapp\.fs\b" packages/ziro-core/src/ziro/fs --include="*.py" | \
  xargs -r sed -i "s/\bapp\.fs\b/ziro.fs/g"
```

Rewrite ONLY the `app.fs` self-references here. `ziro/fs` also imports `app.core.*` — leave those: `app/core` is still the real package until Task 3 (whose bulk sed flips them to `ziro.core`).

- [ ] **Step 4: Rewrite `app/__init__.py` with the alias finder**

```python
"""Ziro legacy namespace.

Engine packages moved to ``ziro.*`` (packages/ziro-core). A meta-path finder
aliases every moved ``app.<pkg>`` import to the SAME module object under
``ziro.<pkg>`` — one identity, no double execution, lazy (``import app`` pulls
no torch). Frontend packages (main, tui, commands, onboarding, cli) still live
here for real and are untouched by the finder.

F24: configure HuggingFace offline mode first — before any submodule import can
pull in ``transformers``/``huggingface_hub`` (offline flag frozen at import).
"""
import importlib
import importlib.abc
import importlib.util
import sys

# Moved top-level engine packages/modules. Task 3 extends this set.
_MOVED = {
    "fs",
}


class _ZiroAliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Redirect ``app.<moved>`` (any depth) to the identical ``ziro.<moved>``."""

    @staticmethod
    def _target(fullname: str) -> str:
        return "ziro." + fullname.split(".", 1)[1]

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("app."):
            return None
        head = fullname.split(".", 2)[1]
        if head not in _MOVED:
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return importlib.import_module(self._target(spec.name))

    def exec_module(self, module):  # module already executed under its ziro name
        pass

    def is_package(self, fullname):
        return hasattr(importlib.import_module(self._target(fullname)), "__path__")


if not any(isinstance(f, _ZiroAliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _ZiroAliasFinder())

# HF offline bootstrap: lives in ziro once Task 3 moves it; until then in app.
try:
    from ziro._hf_bootstrap import configure_hf_offline
except ImportError:
    from app._hf_bootstrap import configure_hf_offline

configure_hf_offline()
```

- [ ] **Step 5: Run the new test**

```bash
uv run pytest tests/test_app_alias.py -q
```

Expected: PASS (4 tests).

- [ ] **Step 6: Run the fs tool tests through the OLD import path + full suite**

```bash
uv run pytest tests/test_fs_tools.py tests/test_fs_config.py tests/test_fs_registration.py -q
uv run pytest -q
```

Expected: PASS / baseline-green. The fs tests still say `from app.fs...` — that is the point.

- [ ] **Step 7: Commit**

```bash
git add -A
git commit -m "refactor: app->ziro alias finder + pilot move of app/fs to ziro-core"
```

---

### Task 3: Bulk engine move

Mechanical repetition of the Task 2 recipe for everything else in the moved-module map.

**Files:**
- Move: all remaining moved-map entries into `packages/ziro-core/src/ziro/`
- Create: `packages/ziro-core/src/ziro/runtime/__init__.py`, `packages/ziro-core/src/ziro/state/__init__.py`, shim files `app/cli/runner.py`, `app/onboarding/{env_store,threads_index,users}.py`, `packages/ziro-core/src/ziro/capabilities/handle.py`
- Modify: `app/__init__.py` (`_MOVED`), `packages/ziro-core/src/ziro/__init__.py`, `packages/ziro-core/src/ziro/agent.py`

**Interfaces:**
- Consumes: `_ZiroAliasFinder` / `_MOVED` from Task 2.
- Produces: full engine importable as `ziro.*`; `ziro.runtime.runner.TurnRunner`; `ziro.state.{env_store,threads_index,users}`; `ziro.capabilities.handle.CapabilitiesHandle` (re-exported from `ziro.capabilities`). Tasks 4–7 and later plans build on these names.

- [ ] **Step 1: Move the top-level packages**

First resolve the name collision: `ziro/capabilities.py` (the facade's `CapabilitiesHandle` file) blocks moving the `app/capabilities/` DIR to the same name. Convert file → package member:

```bash
cd /d/Lab/PythonPractice/deepagent_test
mkdir -p tmp_hold
git mv packages/ziro-core/src/ziro/capabilities.py tmp_hold/handle.py
git mv app/capabilities packages/ziro-core/src/ziro/capabilities
git mv tmp_hold/handle.py packages/ziro-core/src/ziro/capabilities/handle.py
rmdir tmp_hold
```

Then the rest:

```bash
for m in _hf_bootstrap.py agents clarify compaction core flavours \
         graph guardrails handoff hooks io llm memory permissions queue rag \
         subagents tasks tools voice webfetch; do
  git mv "app/$m" "packages/ziro-core/src/ziro/$m"
done
```

- [ ] **Step 2: Move the special files**

```bash
mkdir -p packages/ziro-core/src/ziro/runtime packages/ziro-core/src/ziro/state
git mv app/cli/runner.py packages/ziro-core/src/ziro/runtime/runner.py
git mv app/onboarding/env_store.py     packages/ziro-core/src/ziro/state/env_store.py
git mv app/onboarding/threads_index.py packages/ziro-core/src/ziro/state/threads_index.py
git mv app/onboarding/users.py         packages/ziro-core/src/ziro/state/users.py
```

Create `packages/ziro-core/src/ziro/runtime/__init__.py`:

```python
"""The shared turn core — TurnRunner + the one bounded resume loop."""
from ziro.runtime.runner import TurnResult, TurnRunner, print_once

__all__ = ["TurnRunner", "TurnResult", "print_once"]
```

Create `packages/ziro-core/src/ziro/state/__init__.py`:

```python
"""Session-state files: layered .env, MRU users registry, per-workspace
thread metadata. Torch-free and config-free (see app/onboarding docstring)."""
```

- [ ] **Step 3: Re-export the capabilities handle**

Append to `packages/ziro-core/src/ziro/capabilities/__init__.py`:

```python
from ziro.capabilities.handle import CapabilitiesHandle  # SDK facade handle (F20)
```

And fix the two facade imports:

```bash
sed -i "s/from ziro.capabilities import CapabilitiesHandle/from ziro.capabilities.handle import CapabilitiesHandle/" \
  packages/ziro-core/src/ziro/__init__.py packages/ziro-core/src/ziro/agent.py packages/ziro-core/src/ziro/capabilities/handle.py 2>/dev/null; true
grep -rn "ziro.capabilities" packages/ziro-core/src/ziro/__init__.py
```

In `packages/ziro-core/src/ziro/__init__.py` the lazy `__getattr__` branch for `CapabilitiesHandle` must import `from ziro.capabilities.handle import CapabilitiesHandle`.

- [ ] **Step 4: Rewrite internal imports inside ziro-core**

```bash
SRC=packages/ziro-core/src/ziro
FILES=$(grep -rl "\bapp\." $SRC --include="*.py")
for m in _hf_bootstrap agents capabilities clarify compaction core flavours fs \
         graph guardrails handoff hooks io llm memory permissions queue rag \
         subagents tasks tools voice webfetch; do
  echo "$FILES" | xargs -r sed -i "s/\bapp\.$m\b/ziro.$m/g"
done
echo "$FILES" | xargs -r sed -i \
  -e "s/\bapp\.cli\.runner\b/ziro.runtime.runner/g" \
  -e "s/\bapp\.onboarding\.env_store\b/ziro.state.env_store/g" \
  -e "s/\bapp\.onboarding\.threads_index\b/ziro.state.threads_index/g" \
  -e "s/\bapp\.onboarding\.users\b/ziro.state.users/g"
# Also flip the Task-2 pilot's temporarily reverted app.core imports:
grep -rl "\bapp\.core\b" $SRC/fs --include="*.py" | xargs -r sed -i "s/\bapp\.core\b/ziro.core/g"
# Verify: no python imports of app.* remain in ziro-core
grep -rn "^\s*\(from\|import\) app\b" $SRC --include="*.py"
```

Expected for the final grep: **no output**. (String literals like `"python -m app.main"` in help text may remain; only import statements must be clean.)

- [ ] **Step 5: Extend `_MOVED` in `app/__init__.py`**

```python
_MOVED = {
    "_hf_bootstrap", "capabilities", "clarify", "compaction", "core",
    "fs", "graph", "guardrails", "handoff", "hooks", "io", "llm",
    "memory", "permissions", "queue", "rag", "subagents", "tasks",
    "tools", "voice", "webfetch",
}
```

(`agents/` and `flavours/` are data dirs, not python packages — no alias entry.)

- [ ] **Step 6: Create the file shims** (sys.modules replacement — preserves private names)

`app/cli/runner.py`:

```python
"""Moved to ziro.runtime.runner — this shim keeps `app.cli.runner` imports alive."""
import sys

from ziro.runtime import runner as _runner

sys.modules[__name__] = _runner
```

`app/onboarding/env_store.py`:

```python
"""Moved to ziro.state.env_store — shim."""
import sys

from ziro.state import env_store as _m

sys.modules[__name__] = _m
```

`app/onboarding/threads_index.py` and `app/onboarding/users.py`: same pattern with `threads_index` / `users`.

- [ ] **Step 7: Fix data-dir references that named `app/`**

The agents/flavours data moved to `ziro/agents`, `ziro/flavours`. Until Task 5 reworks `paths.py` properly, patch the two constants in `packages/ziro-core/src/ziro/core/paths.py`:

```python
# app/core/paths.py -> ziro/core/paths.py: parents[1] is now the ziro package dir
PACKAGE_ROOT = Path(__file__).resolve().parents[2]   # TEMP: src/ dir; Task 5 fixes semantics
PROJECT_ROOT = PACKAGE_ROOT
APP_DIR = Path(__file__).resolve().parents[1]        # the ziro package dir (bundled data root)
```

Then run the paths tests to see what breaks and DO NOT deep-fix here — Task 5 owns it. If `tests/test_paths_roots.py` fails on dev-checkout invariants, mark progress by fixing only via the Task 5 design below if trivial; otherwise proceed to Task 5 immediately before running the full suite (Tasks 3+5 may land as one commit in that case — note it in the commit message).

- [ ] **Step 8: Full suite**

```bash
uv run pytest -q
```

Expected: baseline-green (paths tests possibly deferred to Task 5 — see Step 7).

- [ ] **Step 9: Commit**

```bash
git add -A
git commit -m "refactor: move engine packages to ziro-core (alias shims keep app.* imports working)"
```

---

### Task 4: Dependency split (ziro-core owns engine deps)

**Files:**
- Modify: `packages/ziro-core/pyproject.toml`, `pyproject.toml` (root)

**Interfaces:**
- Produces: `ziro-core` installable with correct deps; root dist `ziro` = thin over ziro-core + frontend deps. Extras `ziro-core[guardrails-local]`, `ziro-core[voice-local]` and root forwards `ziro[guardrails-local]` etc.

- [ ] **Step 1: Move engine dependencies into `packages/ziro-core/pyproject.toml`**

Set its `dependencies` to (copied verbatim from the root, minus the frontend-only libs):

```toml
dependencies = [
    "langchain~=1.3.8",
    "langchain-core~=1.4.6",
    "langgraph~=1.2.4",
    "langsmith~=0.8.15",
    "langchain-openai~=1.3.0",
    "langchain-huggingface~=1.2.2",
    "sentence-transformers~=5.5.1",
    "transformers~=5.12.0",
    "torch~=2.12.0",
    "langchain-community~=0.4.2",
    "langchain-postgres~=0.0.17",
    "faiss-cpu~=1.14.2",
    "langchain-text-splitters~=1.1.2",
    "pypdf~=6.13.2",
    "aiosqlite~=0.22.1",
    "langgraph-checkpoint-sqlite~=3.1.0",
    "psycopg[binary]~=3.3.4",
    "langgraph-checkpoint-postgres~=3.1.0",
    "langchain-mcp-adapters~=0.3.0",
    "langfuse~=4.12.0",
    "httpx~=0.28.1",
    "python-dotenv~=1.2.2",
    "loguru~=0.7.3",
    "rich~=15.0.0",
]

[project.optional-dependencies]
guardrails-local = [
    "presidio-analyzer~=2.2.362",
    "llama-cpp-python~=0.3.29",
]
voice-local = [
    "faster-whisper~=1.2.1",
    "piper-tts~=1.4.2",
    "sounddevice~=0.5.5",
]
all = ["ziro-core[guardrails-local,voice-local]"]
```

(`rich` stays in core: `runner.py`/`print_once` and REPL rendering paths use it. `textual` does NOT move — TUI-only.)

- [ ] **Step 2: Slim the root `pyproject.toml`**

`[project] dependencies` becomes:

```toml
dependencies = [
    "ziro-core",
    "textual~=8.2.7",
    "rich~=15.0.0",
    "python-dotenv~=1.2.2",
    "loguru~=0.7.3",
    "httpx~=0.28.1",
]
```

`[project.optional-dependencies]` becomes forwards:

```toml
[project.optional-dependencies]
guardrails-local = ["ziro-core[guardrails-local]"]
voice-local = ["ziro-core[voice-local]"]
all = ["ziro-core[all]"]
```

Leave `[dependency-groups]` (dev + local mirrors) and `[tool.uv] default-groups` at the root unchanged — dev groups are a workspace-level concern.

- [ ] **Step 3: Re-lock and verify**

```bash
uv sync
uv run python -c "import ziro, app; print('ok')"
uv run pytest -q
```

Expected: `ok`; suite baseline-green.

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "build: ziro-core owns engine deps; root ziro dist slims to frontend deps + forwards extras"
```

---

### Task 5: `paths.py` src-layout rework

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/paths.py`
- Test: `tests/test_paths_roots.py` (extend)

**Interfaces:**
- Consumes: Task 3's temporary constants patch.
- Produces: `ZIRO_PKG_DIR` (new), stable semantics for `PACKAGE_ROOT`/`PROJECT_ROOT`/`APP_DIR`/`AGENTS_DIR`/`BUNDLED_SKILLS_DIR`/`BUNDLED_FLAVOURS_DIR` in dev checkout AND installed wheel. All `resolve_*()` functions unchanged in behavior.

- [ ] **Step 1: Write the failing tests** — append to `tests/test_paths_roots.py`:

```python
def test_pkg_dir_is_the_ziro_package():
    from ziro.core import paths

    assert paths.ZIRO_PKG_DIR.name == "ziro"
    assert (paths.ZIRO_PKG_DIR / "core" / "paths.py").is_file()


def test_dev_checkout_roots_collapse_to_repo_root():
    from ziro.core import paths

    # Dev invariant: PACKAGE_ROOT is the workspace repo root (holds skills/).
    assert (paths.PACKAGE_ROOT / "pyproject.toml").is_file()
    assert (paths.PACKAGE_ROOT / "skills").is_dir()
    assert paths.BUNDLED_SKILLS_DIR == paths.PACKAGE_ROOT / "skills"


def test_bundled_data_lives_inside_the_package():
    from ziro.core import paths

    assert paths.AGENTS_DIR == paths.ZIRO_PKG_DIR / "agents"
    assert (paths.AGENTS_DIR / "registry.yaml").is_file()
    assert paths.BUNDLED_FLAVOURS_DIR == paths.ZIRO_PKG_DIR / "flavours"
```

- [ ] **Step 2: Run to verify failure**

```bash
uv run pytest tests/test_paths_roots.py -q
```

Expected: the three new tests FAIL (no `ZIRO_PKG_DIR`; `PACKAGE_ROOT` currently points at `src/`).

- [ ] **Step 3: Rework the top of `paths.py`**

Replace the block from the `PACKAGE_ROOT =` line through the `BUNDLED_FLAVOURS_DIR =` line with:

```python
# ziro/core/paths.py -> parents[0]=core parents[1]=ziro (the package dir)
ZIRO_PKG_DIR = Path(__file__).resolve().parents[1]


def _find_repo_root() -> Path | None:
    """The monorepo root when running from a source checkout: the nearest
    ancestor holding both a ``pyproject.toml`` and a ``packages/`` dir.
    Installed wheels (site-packages) find nothing and return None."""
    for d in ZIRO_PKG_DIR.parents:
        if (d / "pyproject.toml").is_file() and (d / "packages").is_dir():
            return d
    return None


_REPO_ROOT = _find_repo_root()

# The bundled-defaults root: the monorepo root in a dev checkout (skills/ etc.
# live there), site-packages when installed (the root dist ships skills/ there).
PACKAGE_ROOT = _REPO_ROOT if _REPO_ROOT is not None else ZIRO_PKG_DIR.parent
# Back-compat alias — many importers still reference PROJECT_ROOT.
PROJECT_ROOT = PACKAGE_ROOT

# Back-compat alias: the bundled data root (was the app/ dir; data moved into
# the ziro package itself).
APP_DIR = ZIRO_PKG_DIR

# Bundled defaults.
AGENTS_DIR = ZIRO_PKG_DIR / "agents"
BUNDLED_AGENTS_DIR = AGENTS_DIR
BUNDLED_SKILLS_DIR = PACKAGE_ROOT / "skills"
SKILLS_DIR = BUNDLED_SKILLS_DIR
BUNDLED_FLAVOURS_DIR = ZIRO_PKG_DIR / "flavours"
```

And replace `_is_dev_checkout` with:

```python
def _is_dev_checkout() -> bool:
    """True when running from the monorepo source checkout."""
    return _REPO_ROOT is not None
```

- [ ] **Step 4: Run the paths tests, then the full suite**

```bash
uv run pytest tests/test_paths_roots.py -q
uv run pytest -q
```

Expected: PASS / baseline-green (this also clears any Task 3 Step 7 deferrals).

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "refactor(paths): src-layout roots — ZIRO_PKG_DIR + repo-root discovery, bundled data in-package"
```

---

### Task 6: config env-freeze accessors

`config.py` freezes `OPENROUTER_MODEL` / `OPENROUTER_REASONING_EFFORT` / `DATABASE_URL` into constants at import (the `get_api_key()` / langfuse creds already re-read env). SDK consumers (phase 3) need call-time resolution.

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py`
- Test: `tests/test_config.py` (extend)

**Interfaces:**
- Produces: `get_default_model() -> str`, `get_reasoning_effort_default() -> str`, `get_database_url() -> str`, `use_production() -> bool` in `ziro.core.config`. Constants stay (back-compat). Phase-3 `create_agent` defaults use these.

- [ ] **Step 1: Write the failing tests** — append to `tests/test_config.py`:

```python
def test_env_accessors_re_read_environment(monkeypatch):
    from ziro.core import config

    monkeypatch.setenv("OPENROUTER_MODEL", "test/model-x")
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "low")
    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")

    assert config.get_default_model() == "test/model-x"
    assert config.get_reasoning_effort_default() == "low"
    assert config.get_database_url() == "postgresql://x/y"
    assert config.use_production() is True

    monkeypatch.delenv("DATABASE_URL")
    assert config.use_production() is bool(config.DATABASE_URL)  # falls back to frozen default
```

- [ ] **Step 2: Run to verify failure**

```bash
uv run pytest tests/test_config.py -q
```

Expected: FAIL — `AttributeError: ... has no attribute 'get_default_model'`.

- [ ] **Step 3: Add the accessors** right below the constants they shadow in `config.py`:

```python
def get_default_model() -> str:
    """The CURRENT default model — re-read from os.environ so an in-session
    change (/settings) takes effect without process restart."""
    return os.getenv("OPENROUTER_MODEL", OPENROUTER_MODEL)


def get_reasoning_effort_default() -> str:
    return os.getenv("OPENROUTER_REASONING_EFFORT", OPENROUTER_REASONING_EFFORT)


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", DATABASE_URL)


def use_production() -> bool:
    return bool(get_database_url())
```

- [ ] **Step 4: Switch internal call sites**

```bash
grep -rn "USE_PRODUCTION\|\bDATABASE_URL\b\|OPENROUTER_MODEL\b\|OPENROUTER_REASONING_EFFORT\b" \
  packages/ziro-core/src/ziro --include="*.py" | grep -v "core/config.py"
```

For each hit that READS the value at call time (store/checkpointer selection, `get_llm` default resolution), replace the constant read with the accessor call (e.g. `config.USE_PRODUCTION` → `config.use_production()`, `model or OPENROUTER_MODEL` → `model or get_default_model()`). Leave hits that merely re-export or log at import time.

- [ ] **Step 5: Run config + full suite**

```bash
uv run pytest tests/test_config.py -q && uv run pytest -q
```

Expected: PASS / baseline-green.

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "refactor(config): call-time env accessors for model/effort/database (SDK-ready)"
```

---

### Task 7: Test-import rewrite, wheel verification, docs

**Files:**
- Modify: `tests/*.py` (mechanical import rewrite), `CLAUDE.md`, `docs/folder-architecture.md` (if the paths it names changed)
- Verify: built `ziro-core` wheel

**Interfaces:**
- Consumes: everything above.
- Produces: tests import moved modules via `ziro.*` (real paths, shims exercised only by `tests/test_app_alias.py`); verified standalone ziro-core wheel.

- [ ] **Step 1: Rewrite test imports for moved modules**

```bash
FILES=$(grep -rl "\bapp\." tests --include="*.py")
for m in _hf_bootstrap capabilities clarify compaction core fs graph guardrails \
         handoff hooks io llm memory permissions queue rag subagents tasks \
         tools voice webfetch; do
  echo "$FILES" | xargs -r sed -i "s/\bapp\.$m\b/ziro.$m/g"
done
echo "$FILES" | xargs -r sed -i \
  -e "s/\bapp\.cli\.runner\b/ziro.runtime.runner/g" \
  -e "s/\bapp\.onboarding\.env_store\b/ziro.state.env_store/g" \
  -e "s/\bapp\.onboarding\.threads_index\b/ziro.state.threads_index/g" \
  -e "s/\bapp\.onboarding\.users\b/ziro.state.users/g"
```

**Exception:** revert `tests/test_app_alias.py` (it must keep using `app.fs` — that's what it tests):

```bash
git checkout -- tests/test_app_alias.py
```

Subprocess-based torch-free guards that literally run `import app.main` / `import app.tui.app` keep those strings — they test the frontend, which didn't move. Check them:

```bash
grep -rn "import app" tests/test_instant_tui.py tests/test_init.py
```

- [ ] **Step 2: Full suite + mypy**

```bash
uv run pytest -q
uv run mypy .
```

Expected: baseline-green both.

- [ ] **Step 3: Build and inspect the ziro-core wheel**

```bash
uv build packages/ziro-core
python - <<'EOF'
import glob, zipfile
whl = sorted(glob.glob("packages/ziro-core/dist/ziro_core-*.whl"))[-1]
names = zipfile.ZipFile(whl).namelist()
assert any(n.endswith("ziro/agents/registry.yaml") for n in names), "agents data missing"
assert any("ziro/agents/.subagents/" in n for n in names), "subagent .agent.md missing"
assert any("ziro/flavours/" in n for n in names), "flavours missing"
assert any(n.endswith("ziro/py.typed") for n in names), "py.typed missing"
assert not any(n.startswith("app/") for n in names), "app/ leaked into ziro-core wheel"
print("wheel ok:", whl)
EOF
```

Expected: `wheel ok: ...`.

- [ ] **Step 4: Verify no engine imports of app remain**

```bash
grep -rn "^\s*\(from\|import\) app\b" packages/ziro-core/src/ziro --include="*.py"
```

Expected: no output.

- [ ] **Step 5: Update docs**

- `CLAUDE.md` commands: `python -m app.rag.indexer` → `python -m ziro.rag.indexer`; `python -m app.tools.indexer` → `python -m ziro.tools.indexer` (`python -m app.<moved>` no longer executes `__main__` blocks through the alias). Add one Architecture paragraph: monorepo layout (`packages/ziro-core` = engine, import `ziro`; `app/` = frontends until phase 4; alias finder keeps `app.*` engine imports working).
- `docs/folder-architecture.md`: same layout note.
- Note in both: hooks.yaml dotted paths (`app.tools.shell_audit.log_intent`) still resolve through the alias finder — rewrite to `ziro.tools.shell_audit.*` in agent hooks.yaml files as part of this step and keep alias support for user-authored configs.

```bash
grep -rln "app\.tools\.shell_audit" packages/ziro-core/src/ziro/agents | \
  xargs -r sed -i "s/app\.tools\.shell_audit/ziro.tools.shell_audit/g"
```

- [ ] **Step 6: Full suite one last time + commit**

```bash
uv run pytest -q
git add -A
git commit -m "test+docs: tests import ziro.* directly; verify standalone ziro-core wheel; docs for monorepo layout"
```

---

## Deviations from the spec (intentional, noted for later plans)

- `interrupts.py` stays at `ziro/graph/interrupts.py` (graph nodes import it); the spec's `runtime/` groups it conceptually — phase-3 SDK re-exports it from `ziro.runtime` if the public surface needs it.
- `app/onboarding/{flow,prompts,validate}.py` stay in `app/` (UI-side); only the three state-file modules moved (as `ziro/state/`) because the engine imports them. Phase 4 moves the rest to ziro-tui.
- Unit-test files stay physically in root `tests/` (imports rewritten to `ziro.*`); the physical move to `packages/*/tests` happens in phase 4 when conftest/frontends split.
