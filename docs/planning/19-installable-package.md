# Installable Package + Project-Based Config Plan

> **⚠ Replan 2026-07-03 — this plan is SPLIT into F19a/b/c; binaries deferred.**
> See [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md)
> for the full audit. Corrections that override this document:
> 1. **Entry point already exists**: `ziro = "app.main:main"` (`pyproject.toml:83-86`).
>    There is no `main_cli`; the "add the console script" premise is stale.
> 2. **F19a Roots & Data comes first**: split `PROJECT_ROOT` into `PACKAGE_ROOT`
>    / `WORKSPACE_ROOT` / `USER_ROOT`. `PROJECT_ROOT` is also the **confinement
>    root** for `app/fs/tools.py:29` and `ShellGate` (`app/tools/shell.py:263`)
>    — installed mode would confine to site-packages; both files join the change
>    set. Repoint the CWD literals this plan misses: `./data/memories.db`
>    (`store.py:93,101`), `./data/checkpoints.db` (`checkpointer.py:19`),
>    `./data/faiss_*` (`retriever.py:36`, `indexer.py:10`), `./skills`
>    (`retriever.py:14`, `skills/loader.py:11`), `models/…` (`startup.py:7,34`),
>    TUI logs (`main.py:436-438`).
> 3. **Data partition**: checkpoints/FAISS/audit/logs → per-project;
>    memories/OAuth tokens (secrets — never in a repo)/`model_catalog.json`/
>    `ui_prefs.json`/`models/` → `~/.ziro`; HF hub cache stays at
>    `~/.cache/huggingface` (`ensure_embeddings`, `startup.py:38-58`). No bulk
>    `migrate-data` copy (checkpoints.db ≈ 378 MB) — dev repo stays in place.
> 4. **F19b adds the folder-trust gate** (locked decision: prompt +
>    narrow-only). Untrusted project layer: MCP stdio commands
>    (`mcp_client.py:72-88`), `hooks.yaml` shell hooks (`callables.py:57`),
>    repo `.env` (`config.py:12` `load_dotenv()`), and permission **widening**
>    are ignored; project config may only narrow.
> 5. **F19c extras**: `voice-local` is a PEP 735 `[dependency-groups]` entry —
>    NOT a pip extra; `guardrails-local` doesn't exist (presidio/llama-cpp/torch
>    are base deps). Create real `[project.optional-dependencies]`; guardrails
>    enabled-with-deps-missing = **fail-closed**. Wheel needs an explicit
>    force-include (none exists) and hatchling **skips dot-dirs** — cover
>    `.subagents/*.agent.md`, YAML, `SKILL.md`.
> 6. **F19d (PyInstaller binaries) DEFERRED**: the spec's
>    `excludes=["torch","transformers"]` breaks base RAG
>    (`embeddings.py:51-55`); `_defer_transformers` (`main.py:459-480`) assumes
>    the package exists. Needs its own design later.

> Plan **19** · Track **G** · **Wave 5** · Hard deps: none · Size: **XL**
> New track **G — Distribution & Packaging**. Soft coordination only:
> [`07-tool-permissions`](.), [`17-mcp-status-panel.md`](17-mcp-status-panel.md),
> [`18-universal-mcp-oauth.md`](18-universal-mcp-oauth.md) all read config through
> `AgentProfile`; this plan lands the layered resolver as an **additive** change so
> their `load_*` calls are unaffected. Roadmap card:
> [`../../ROADMAP.md`](../../ROADMAP.md) **F19** (Track G, Wave 5).

## Context

Ziro today is a **repo-anchored application, not an installable tool**. You
clone it, `uv sync`, and run `python -m app.main --user U` *from the repo root*.
Two facts wire it to that root:

1. **Every filesystem location is computed relative to the source tree.**
   [`app/core/paths.py`](../../app/core/paths.py) derives `PROJECT_ROOT` from the
   module's own location (`Path(__file__).resolve().parents[2]`) and hangs
   `AGENTS_DIR`, `DATA_DIR`, `SKILLS_DIR`, `MODELS_DIR` off it:

   ```python
   # app/core/paths.py:9-18
   PROJECT_ROOT = Path(__file__).resolve().parents[2]
   APP_DIR    = PROJECT_ROOT / "app"
   AGENTS_DIR = APP_DIR / "agents"      # bundled agents
   DATA_DIR   = PROJECT_ROOT / "data"   # checkpoints, memories, audit, logs
   SKILLS_DIR = PROJECT_ROOT / "skills"
   MODELS_DIR = PROJECT_ROOT / "models" # Llama-Guard GGUF, Piper voices
   ```

2. **Per-agent config resolution falls back to the *current directory*, not a
   user/project layer.** [`app/core/agent_profiles.py:88-94`](../../app/core/agent_profiles.py)
   resolves a config file as "the agent folder's copy, else `Path(filename)`" —
   a bare relative path that resolves against `cwd`:

   ```python
   # app/core/agent_profiles.py:88-94
   def _resolve(self, filename: str) -> Path:
       if self.config_dir is not None:
           candidate = self.config_dir / filename
           if candidate.exists():
               return candidate
       return Path(filename)           # ← cwd-relative; accidental, not designed
   ```

This already *almost* supports a project layer (the `Path(filename)` fallback is a
de-facto cwd lookup), but the behavior is unintended, undocumented, single-level,
and produces no isolation: `DATA_DIR` still writes into the source tree no matter
where you run, and agent/skill/subagent **discovery** (`AGENTS_DIR.iterdir()`,
`find_agent_mds(SUBAGENTS_DIR)`, the hard-coded `_SKILLS_DIR = "./skills"` in
[`app/rag/retriever.py:14`](../../app/rag/retriever.py)) only ever looks at the
bundled package.

The goal of F19 is to make `ziro` behave like Claude Code: install it once
(`pipx install ziro`), then run `ziro` **from any directory** and have it
pick up that directory's `./.ziro/` config — its own agents, subagents,
skills, policies, and data — falling back to a per-user `~/.ziro/` and finally
to the agents/skills **bundled inside the installed wheel**. Most-specific layer
wins; an unset file inherits from the next layer down.

### Locked decisions (do not relitigate)

| # | Decision | Choice |
|---|---|---|
| 1 | Distribution | **Both.** pipx/PyPI (console entry point + wheel) is **primary**; standalone single-file binaries for Linux/Windows/macOS are a **second artifact** built in CI. |
| 2 | Config discovery | **Layered.** `./.ziro/` (project, cwd) → `~/.ziro/` (user) → bundled package defaults. Most-specific wins; unset files inherit downward. |
| 3 | Resolver shape | **Additive.** A new `resolve_config_layers() -> list[Path]` feeds a layer-walking `_resolve`. Existing single-arg `load_*` signatures are untouched, so F17/F18 keep working. |
| 4 | Binary scope | The frozen binary ships the **text core only**. Native ML/audio deps (torch, faster-whisper, spaCy, llama-cpp) stay **optional extras**, never frozen into the base binary. |
| 5 | Data dir | Project data lives under `./.ziro/data/`; existing `./data/` users get a back-compat shim. |
| 6 | Dev back-compat | Running from the repo root must still work — the **repo root becomes the bundled-defaults layer** in a dev checkout. |

### How it relates to existing work

- **The per-file fallback pattern is the seam.** Every policy loader already takes
  an optional path and degrades to defaults when the file is missing
  (`load_tool_policy`, `load_shell_config`, `load_webfetch_config`, … in
  [`app/core/config.py`](../../app/core/config.py)). F19 changes only **which path
  `AgentProfile._resolve` hands them** — from a single cwd fallback to a walk down
  the layer chain. The loaders themselves do not change.
- **No graph / driver-loop / TUI change.** This is a foundation + packaging
  feature. `build_graph`, `AgentState`, the F12 `TurnRunner`, and the Textual TUI
  are untouched. The only runtime-behavior change is *where files are read and
  written*.
- **MCP path-token interpolation already exists.** `load_mcp_config`
  ([`app/core/config.py:46-67`](../../app/core/config.py)) expands
  `${PROJECT_ROOT}`, `${AGENTS_DIR}`, `${SKILLS_DIR}`, `${DATA_DIR}` in server
  declarations. Those tokens must resolve to the **layer-aware** values after F19
  (a project's `mcp_servers.yaml` expecting `${DATA_DIR}` should get the project
  data dir), so the token map is repointed at the new resolved dirs — one change,
  every MCP consumer benefits.

### Forward compatibility — Track H (F20–F23) builds directly on this plan

F19 is the **substrate** for the Embeddability & Extensibility track. Land these
seams so Track H is additive, not a rework. Full design:
[`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md).

- **The optional extras ARE the capability-install targets (F21).** The
  `guardrails-local` / `voice-local` extras defined here are what the F21
  `CapabilityManager` pip-installs at runtime
  (`python -m pip install ziro[voice-local]`). Keep the extra **names stable**
  and keep the heavy deps out of base `dependencies` (Phase 3) — the capability
  manager's "managed install" path depends on both. A capability descriptor's
  `extras` field references these by name.
- **The layered policy resolver is the capability on/off switch (F21).** The F21
  manager flips a capability by writing `enabled: true` into the **project layer**
  (`./.ziro/agents/<id>/<policy>.yaml`) — exactly the per-file override this
  plan enables (§ "Project override of a single policy"). No new switch mechanism;
  the manager writes the same file a user would hand-edit.
- **`resolve_models_dir()` is where capability models land (F21).** The manager
  downloads Whisper/Piper/Llama-Guard artifacts to the resolved models dir this
  plan introduces — reusing the `startup.py` download repoint (§ startup.py).
- **`ziro init` gains `--flavour` (F22).** The scaffolder here
  (`app/cli/init.py`) is extended by F22 to seed from a flavour manifest and run a
  managed capability `add` per listed capability. Keep `init_project` factored so a
  `flavour=` parameter slots in without restructuring.
- **`main_cli` subcommand router gains `capability` / `flavour` verbs (F23/F22).**
  The router added here (`init`, `agents`) is where `ziro capability …` and
  `ziro flavour …` register. Keep the dispatch table open for new verbs.
- **The importable `ziro` package name is reserved here (F20).** This plan
  ships the console **script** `ziro`; F20 adds the importable **package**
  `ziro` (the public SDK). They coexist (script ≠ import name). Reserve the
  name and the `packages` list slot now (see the pyproject note) so F20 is purely
  additive.
- **`manage_agents --layer` and capability writes share the project layer.** Both
  default to writing the project layer; the `--layer user|bundled` override this
  plan adds is the same control surface the capability manager honors.

## Key abstractions

Two new pieces, one renamed mental model.

### 1. `resolve_config_layers() -> list[Path]` — the ordered search roots

A single function in [`app/core/paths.py`](../../app/core/paths.py) returns the
config roots **most-specific first**:

```
[ <cwd>/.ziro ,  ~/.ziro ,  <bundled package dir> ]
   project layer        user layer        defaults layer
   (if it exists)       (if it exists)    (always present)
```

- The **project layer** is the nearest ancestor of `cwd` that contains a
  `.ziro/` directory (walk up like git finds `.git`), so running in a
  subdirectory of a project still finds it.
- The **user layer** is `~/.ziro/` (`Path.home()`), present only if it exists.
- The **defaults layer** is the bundled package: in an installed wheel this is the
  directory containing the `app/` package; in a dev checkout it is `PROJECT_ROOT`.
  This layer is **always** the last entry, so there is always a complete config.

Every config consumer that previously reached for "the bundled file" now walks this
list and takes the first hit. The resolver is **pure** (no I/O beyond `exists()`),
cached per process, and overridable via an env var (`ZIRO_HOME`) and the
walk-up root (`ZIRO_PROJECT`) for tests and power users.

### 2. Layer-aware `AgentProfile._resolve` — generalize "folder → root" to "folder → chain"

Today `_resolve(filename)` is two-level (agent folder, then cwd). It becomes:

```
agent folder (config_dir/filename, if set)        ← unchanged, highest priority
   → project   .ziro/agents/<id>/filename  or  .ziro/<filename>
   → user      ~/.ziro/agents/<id>/filename or ~/.ziro/<filename>
   → bundled   <pkg>/app/agents/<id>/filename    or  <pkg>/<filename>
   → built-in defaults (loader returns these when no file is found anywhere)
```

A project can therefore ship a *whole* `agents/<id>/` folder, or override **just
one policy file** (e.g. drop a `shell_policy.yaml` that flips shell on for this
project only) while inheriting everything else from the user or bundled layer.

### 3. Discovery becomes a merged, layered view

`all_agent_profiles()`, `all_subagent_profiles()`, and skill discovery stop reading
a single `AGENTS_DIR` / `SUBAGENTS_DIR` / `./skills` and instead **merge across the
layer chain**, most-specific winning on `agent_id`/skill-name collisions. A project
`.ziro/agents/researcher/` *shadows* the bundled `researcher`; a project
`.ziro/agents/myagent/` *adds* one.

## Architecture

```
                         ziro  (installed console script → app.main:main_cli)
                                          │
                                          ▼
                       ┌──────────────────────────────────────────────┐
                       │ resolve_config_layers()  (app/core/paths.py)  │
                       │   walk cwd→ancestors for .ziro/          │
                       │   + ~/.ziro/ + bundled package dir       │
                       └──────────────────────────────────────────────┘
                                          │ ordered roots
            ┌──────────────────────────┬──┴───────────────────────┬─────────────────────┐
            ▼                          ▼                          ▼                     ▼
   layered data dirs           AgentProfile._resolve      discovery (merge)      MCP token map
   DATA_DIR/MODELS_DIR         (file: first layer hit)    agents/subagents/      ${DATA_DIR}=…
   → .ziro/data/          per-agent + per-file       skills across layers   ${SKILLS_DIR}=…
            │                          │                          │                     │
            └──────────────────────────┴──────────┬───────────────┴─────────────────────┘
                                                   ▼
                          UNCHANGED downstream:  load_* loaders, build_local_registry,
                          build_graph, TurnRunner, TUI, store/checkpointer
```

The dispatch is entirely upstream of any graph work — exactly the discipline F12
used (argparse → dispatch, then a shared core). F19 inserts a *resolver* layer
under the existing path/profile reads; nothing downstream of "which file did we
open" changes.

```
  Layout shipped INSIDE the wheel (the "bundled defaults" layer):
     <site-packages>/app/agents/...        (registry.yaml, default/, researcher/, .subagents/)
     <site-packages>/skills/...            (SKILL.md files)

  Layout a USER may create (the "user" layer):
     ~/.ziro/
        agents/<id>/...                     overrides or adds agents
        .subagents/<id>.agent.md            overrides or adds subagents
        skills/<name>/SKILL.md              overrides or adds skills
        <policy>.yaml                       root-level policy fallbacks
        data/                               default per-user data dir

  Layout a PROJECT may create (the "project" layer, via `ziro init`):
     ./.ziro/
        agents/myagent/meta.yaml + policies
        .subagents/scout.agent.md
        skills/...
        shell_policy.yaml                   project-only opt-ins
        data/                               project-local checkpoints/memories
```

## File-level changes

```
app/core/paths.py             # CHANGED — resolve_config_layers(), bundled-dir detection,
                              #           layer-aware DATA_DIR / MODELS_DIR / SKILLS_DIR (callables)
app/core/agent_profiles.py    # CHANGED — _resolve walks the layer chain; discovery merges layers
app/rag/retriever.py          # CHANGED — _SKILLS_DIR → layered skill resolution (drop the literal)
app/core/config.py            # CHANGED — MCP path-token map points at the resolved (layered) dirs
app/cli/init.py               # NEW — `ziro init` scaffolds ./.ziro/
app/cli/startup.py            # CHANGED — model downloads land under the resolved MODELS_DIR/DATA_DIR
app/main.py                   # CHANGED — add main_cli() console wrapper + top-level subcommand router
app/cli/manage_agents.py      # CHANGED — write/scaffold into the chosen layer (default: project)
pyproject.toml                # CHANGED — entry points, package-data, optional extras (PyPI mirror of groups)
packaging/ziro.spec      # NEW — PyInstaller spec for the standalone binary (text core)
.github/workflows/release.yml # NEW — wheel publish + 3-OS binary build matrix
docs/distribution.md          # NEW — install methods, layer model, data-dir migration
tests/test_config_layers.py   # NEW — resolver + profile-layer + discovery-merge unit tests
tests/test_init.py            # NEW — `ziro init` scaffolding
```

### `app/core/paths.py` (changed) — the resolver + bundled-dir detection

The big shift: `DATA_DIR`, `MODELS_DIR`, and the skills root stop being **module
constants** computed at import and become **resolved values** that honor the layer
chain. Keep the legacy names as module-level values for back-compat (they resolve
to the project/user data dir at import), but add explicit resolver functions that
the dynamic call sites use.

```python
"""Filesystem locations — layer-aware (project → user → bundled defaults)."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

# The bundled defaults layer: the dir that *contains* the `app/` package. In a wheel
# this is site-packages; in a dev checkout it is the repo root. parents[2] is the
# same value the old PROJECT_ROOT used, so dev behavior is identical.
PROJECT_ROOT = Path(__file__).resolve().parents[2]   # kept: == the bundled-defaults root
APP_DIR = PROJECT_ROOT / "app"
BUNDLED_AGENTS_DIR = APP_DIR / "agents"              # agents shipped in the package
BUNDLED_SKILLS_DIR = PROJECT_ROOT / "skills"

CONFIG_DIRNAME = ".ziro"


def _find_project_root(start: Path | None = None) -> Path | None:
    """Nearest ancestor of cwd containing a `.ziro/` dir (git-style walk-up).
    Overridable with ZIRO_PROJECT for tests / explicit selection."""
    override = os.environ.get("ZIRO_PROJECT")
    if override:
        return Path(override).resolve()
    cur = (start or Path.cwd()).resolve()
    for d in (cur, *cur.parents):
        if (d / CONFIG_DIRNAME).is_dir():
            return d
    return None


def _user_home() -> Path:
    """The user layer root (~/.ziro), overridable with ZIRO_HOME."""
    override = os.environ.get("ZIRO_HOME")
    return Path(override).resolve() if override else (Path.home() / CONFIG_DIRNAME)


@lru_cache(maxsize=1)
def resolve_config_layers() -> list[Path]:
    """Ordered config roots, most-specific first. The last entry (bundled package
    root) is ALWAYS present, so there is always a complete config to fall back to."""
    layers: list[Path] = []
    proj = _find_project_root()
    if proj is not None:
        layers.append(proj / CONFIG_DIRNAME)         # ./.ziro
    user = _user_home()
    if user.is_dir():
        layers.append(user)                          # ~/.ziro
    layers.append(PROJECT_ROOT)                      # bundled defaults (dev: repo root)
    return layers


def resolve_data_dir() -> Path:
    """Where checkpoints / memories / audit / logs live. Project layer if present,
    else user layer, else (dev) the repo-root ./data. Created on first use."""
    proj = _find_project_root()
    if proj is not None:
        return proj / CONFIG_DIRNAME / "data"
    user = _user_home()
    if user.exists() or os.environ.get("ZIRO_HOME"):
        return user / "data"
    return PROJECT_ROOT / "data"                     # dev back-compat


def resolve_models_dir() -> Path:
    # Models are large + user-global by nature → prefer the user layer, then dev root.
    user = _user_home()
    if user.exists() or os.environ.get("ZIRO_HOME"):
        return user / "models"
    return PROJECT_ROOT / "models"


# Back-compat module constants. Existing importers (startup.py, ui_prefs.py,
# shell_audit.py, the MCP token map, the plan-18 OAuth dir) keep working: these
# resolve to the layered dir at import. Hot, cwd-sensitive call sites (a daemon that
# changes dir) should call resolve_*_dir() instead — audited per § Integration.
DATA_DIR = resolve_data_dir()
MODELS_DIR = resolve_models_dir()
SKILLS_DIR = BUNDLED_SKILLS_DIR        # discovery now merges layers; this is the base
AGENTS_DIR = BUNDLED_AGENTS_DIR        # discovery now merges layers; this is the base
```

> **Why keep `PROJECT_ROOT`?** A grep finds it referenced in 26 files
> (config.py, agent_profiles.py, startup.py, shell tools, retriever, plus the
> 17/18 plans and docs). Repointing it is high-risk. Instead `PROJECT_ROOT` keeps
> its exact dev meaning (the bundled-defaults root) and the *new* behavior rides on
> *new* names (`resolve_config_layers`, `resolve_data_dir`). **Audit every consumer
> before changing the meaning of any existing constant** — the plan deliberately
> adds rather than repoints. Constants that were data sinks (`DATA_DIR`,
> `MODELS_DIR`) change their *value* but not their *name*, and a migration shim
> (below) covers the value change for existing users.

### `app/core/agent_profiles.py` (changed) — layer-walking `_resolve` + merged discovery

`_resolve` gains a chain walk. The `config_dir` (the explicit per-agent folder)
stays highest priority; below it, the same `filename` is searched in each layer,
first hit wins. Two lookup shapes per layer: an `agents/<id>/` subfolder (so a
layer can override one agent's files) and a layer-root file (the "root default"
the docstring already promises).

```python
from app.core.paths import resolve_config_layers

def _resolve(self, filename: str) -> Path:
    """First existing copy of `filename`, searching:
       config_dir → each layer's agents/<id>/ → each layer's root → bundled.
    Returns a path that may not exist (the loader then yields built-in defaults)."""
    # 1) the explicit per-agent folder wins (unchanged behavior).
    if self.config_dir is not None:
        cand = self.config_dir / filename
        if cand.exists():
            return cand
    # 2) walk the layer chain, agent-scoped then layer-root.
    for layer in resolve_config_layers():
        scoped = layer / "agents" / self.agent_id / filename
        if scoped.exists():
            return scoped
        root = layer / filename
        if root.exists():
            return root
    # 3) nothing found → a cwd-relative path; the loader degrades to defaults.
    return Path(filename)
```

Discovery merges layers, most-specific first, de-duping on id:

```python
def all_agent_profiles() -> list[AgentProfile]:
    """Every agent across all layers; a higher layer's <id> shadows a lower one."""
    seen: dict[str, AgentProfile] = {}
    for layer in resolve_config_layers():
        agents_root = (layer / "agents") if layer not in (PROJECT_ROOT,) else BUNDLED_AGENTS_DIR
        if not agents_root.exists():
            continue
        for child in sorted(agents_root.iterdir()):
            if child.is_dir() and not child.name.startswith((".", "_")):
                if child.name not in seen:            # first (most-specific) wins
                    seen[child.name] = _load_profile_dir(child)
    if not seen:
        return [_root_fallback_profile()]
    return list(seen.values())
```

`all_subagent_profiles()` gets the identical treatment over each layer's
`.subagents/` dir (`find_agent_mds` already enumerates a dir; call it per layer and
merge). `MANIFEST` (the `registry.yaml` default-agent pointer) is resolved through
the chain too, so a project can pick its own default agent.

> The `_load_profile_dir` / `_load_subagent_md` builders are unchanged — they take a
> concrete dir/file. Only the *enumeration* changes. This keeps the diff small and
> the merge logic in one place.

### `app/rag/retriever.py` (changed) — layered skill files

The hard-coded literal becomes a resolver. `search_skills` indexes from the merged
view; `load_skill_ref` finds a skill file by walking layers (the realpath
containment check in [`retriever.py:170`](../../app/rag/retriever.py) is applied
against the *resolved* skill root, not a fixed `./skills`).

```python
# was: _SKILLS_DIR = "./skills"
from app.core.paths import resolve_config_layers, BUNDLED_SKILLS_DIR

def _skill_roots() -> list[Path]:
    roots = [layer / "skills" for layer in resolve_config_layers()]
    roots.append(BUNDLED_SKILLS_DIR)
    return [r for r in roots if r.exists()]

def _resolve_skill_dir(skill_name: str) -> Path | None:
    for root in _skill_roots():
        cand = root / skill_name
        if cand.is_dir():
            return cand
    return None
```

### `app/cli/init.py` (new) — `ziro init`

Scaffolds a minimal, runnable `./.ziro/` in the cwd: a single starter agent,
its `meta.yaml`, a couple of permissive policy stubs, and the data dir. It seeds
from the bundled `default` agent (the same "copy the default" move
`manage_agents add` already makes) but writes into the **project** layer.

```python
"""`ziro init` — scaffold a project-local ./.ziro/ in the cwd."""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from app.core.paths import CONFIG_DIRNAME, BUNDLED_AGENTS_DIR


def init_project(target: Path, *, agent_id: str = "assistant", force: bool = False) -> Path:
    root = target / CONFIG_DIRNAME
    if root.exists() and not force:
        raise FileExistsError(f"{root} already exists (use --force to overwrite).")
    (root / "agents" / agent_id).mkdir(parents=True, exist_ok=True)
    (root / ".subagents").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)

    # Seed the starter agent from the bundled default (meta + the split policy files).
    src = BUNDLED_AGENTS_DIR / "default"
    for f in src.glob("*.yaml"):
        shutil.copy(f, root / "agents" / agent_id / f.name)
    _write_meta(root / "agents" / agent_id / "meta.yaml", agent_id)
    _write_registry(root / "agents" / "registry.yaml", agent_id)
    (root / ".gitignore").write_text("data/\n")     # don't commit checkpoints/memories
    return root


def main() -> None:
    p = argparse.ArgumentParser(description="Scaffold a project-local .ziro/")
    p.add_argument("--agent", default="assistant", help="Starter agent id.")
    p.add_argument("--force", action="store_true", help="Overwrite an existing .ziro/.")
    args = p.parse_args()
    root = init_project(Path.cwd(), agent_id=args.agent, force=args.force)
    print(f"Initialized {root}. Run `ziro --user you` in this directory.")
```

### `app/cli/startup.py` (changed) — downloads land under the resolved dirs

Model downloads currently target `./models` (the `GGUF_PATH` literal) and
`DATA_DIR / "voices"`. Repoint both at the resolved dirs so a `ziro` installed
globally downloads into the user (or project) layer, not into site-packages:

```python
from app.core.paths import resolve_models_dir, resolve_data_dir

MODELS_DIR = resolve_models_dir()
GGUF_PATH  = MODELS_DIR / "Llama-Guard-3-1B.Q4_K_M.gguf"
VOICES_DIR = resolve_data_dir() / "voices"
# ...mkdir(parents=True, exist_ok=True) before each download; pass str(MODELS_DIR)
# to huggingface-cli --local-dir instead of the hard-coded "./models".
```

### `app/main.py` (changed) — `main_cli()` wrapper + subcommand router

The console script needs one stable callable. Add `main_cli()` that routes a small
set of subcommands (`init`, `agents`, …) and otherwise delegates to the existing
`main()` (the chat entry point, unchanged). Argparse with a subparser; bare
`ziro --user U` keeps launching the TUI/REPL exactly as today.

```python
def main_cli() -> None:
    """Console-script entry point. `ziro <subcommand>` routes to a CLI;
    anything else (the common case) is the chat session = today's main()."""
    import sys
    argv = sys.argv[1:]
    sub = argv[0] if argv else ""
    if sub == "init":
        from app.cli.init import main as init_main
        sys.argv = ["ziro init", *argv[1:]]
        return init_main()
    if sub == "agents":
        from app.cli.manage_agents import main as agents_main
        sys.argv = ["ziro agents", *argv[1:]]
        return agents_main()
    # default: the chat session (TUI / REPL / -p), unchanged.
    return main()
```

This gives the packaged CLI Claude-Code-shaped verbs while leaving the
battle-tested `main()` dispatch (TUI / `-p` / REPL) intact.

### `pyproject.toml` (changed) — entry points, package data, extras

```toml
[project.scripts]
ziro      = "app.main:main_cli"          # the OS-wide CLI (NEW wrapper)
ziro-once = "app.cli.chat_once:main"     # kept
manage-agents  = "app.cli.manage_agents:main" # kept

# PyPI optional extras mirror the existing uv dependency-groups so a `pipx install
# ziro` is text-core only; heavy native deps are opt-in.
[project.optional-dependencies]
guardrails-local = ["presidio-analyzer>=2.2", "llama-cpp-python>=0.3",
                    "en_core_web_lg @ https://github.com/explosion/spacy-models/..."]
voice-local      = ["faster-whisper>=1.0", "piper-tts>=1.2", "sounddevice>=0.4"]
all              = ["ziro[guardrails-local,voice-local]"]

# Ship the bundled defaults layer INSIDE the wheel: agents (incl. .subagents, all
# YAML/MD) and the skills tree. hatchling already packages the `app` + `skills`
# dirs; force-include the non-.py data so config files survive the build.
# NOTE (Track H / F20): the importable SDK package `ziro` is ALSO shipped here
# (packages = ["app", "ziro", "skills"]). The console-script name `ziro`
# (a [project.scripts] entry) and the import name `ziro` (a package) coexist —
# the script is an installed executable, the package is what `import ziro`
# resolves. F20 adds the package; this plan only reserves the name.
[tool.hatch.build.targets.wheel]
packages = ["app", "skills"]    # F20 appends "ziro"

[tool.hatch.build.targets.wheel.force-include]
"app/agents" = "app/agents"     # registry.yaml, meta.yaml, *_policy.yaml, .subagents/*.agent.md
"skills"     = "skills"         # SKILL.md + reference files
# F22 adds: "flavours" = "flavours"   (bundled flavour manifests)
```

> **Critical packaging note:** torch + spaCy + presidio + llama-cpp currently sit
> in the **base** `dependencies`. For the binary (and a lean `pipx install`) these
> must move to the `guardrails-local` / `voice-local` extras, and the guardrail/
> voice backends must already import them **function-locally** (the voice package
> already does — F11 note in CLAUDE.md). The base install then carries only the
> LangChain/LangGraph text core + FAISS + sqlite + rich/textual. The graph must run
> with guardrails *disabled by default* when the extra is absent (the policy
> loaders already degrade to permissive defaults).

### `packaging/ziro.spec` (new) — PyInstaller, text core only

```python
# PyInstaller spec — single-file `ziro` binary, TEXT CORE ONLY.
# Excludes the heavy native ML/audio deps; they remain pip/pipx extras.
a = Analysis(
    ["packaging/_entry.py"],            # tiny shim: from app.main import main_cli; main_cli()
    datas=[("app/agents", "app/agents"), ("skills", "skills")],   # bundle defaults layer
    hiddenimports=["app.cli.init", "app.cli.manage_agents"],
    excludes=["torch", "transformers", "presidio_analyzer", "spacy",
              "llama_cpp", "faster_whisper", "piper", "sounddevice"],
)
# ...EXE(..., name="ziro", console=True, onefile=True)
```

The frozen binary's bundled-defaults layer is the PyInstaller `_MEIPASS` temp dir;
`PROJECT_ROOT` detection must recognize the frozen case (`getattr(sys, "frozen",
False)` → use `sys._MEIPASS`). That single branch in `paths.py` makes the binary's
bundled layer resolve correctly while the user/project layers still come from
`~/.ziro` and the cwd.

### `.github/workflows/release.yml` (new) — wheel + 3-OS binary matrix

- Job **`wheel`**: `python -m build` → `twine upload` (PyPI) on a tag.
- Job **`binary`**: `strategy.matrix.os: [ubuntu-latest, windows-latest, macos-latest]`,
  each installing the **base** extras only, running PyInstaller against the spec,
  smoke-testing `ziro --user ci -p "hi"`, and uploading the artifact to the
  GitHub Release.

## Config examples

**`ziro init` output (`./.ziro/`):**

```
./.ziro/
├── .gitignore                 # data/
├── agents/
│   ├── registry.yaml          # default: assistant
│   └── assistant/
│       ├── meta.yaml          # name, description, enabled: true, model: null
│       ├── agent_config.yaml  # persona (seeded from bundled default)
│       ├── tool_policy.yaml
│       └── compaction_policy.yaml
├── .subagents/                # (empty; drop <id>.agent.md here)
├── skills/                    # (empty; drop <name>/SKILL.md here)
└── data/                      # project-local checkpoints, memories, audit, logs
```

**Project override of a single policy** — flip shell on for *this* project only,
inheriting everything else from the bundled `researcher`:

```yaml
# ./.ziro/agents/researcher/shell_policy.yaml   (the ONLY file present)
enabled: true
mode: host
```

Running `ziro --user me --agent researcher` here uses the bundled
`researcher`'s persona, tool policy, and guardrails, but **this** shell policy.

**User-global default agent** (`~/.ziro/agents/registry.yaml`):

```yaml
default: my-everyday-agent
```

## Integration points

| Where | Today | Change |
|---|---|---|
| [`app/core/paths.py:9-18`](../../app/core/paths.py) | constants off `PROJECT_ROOT` | add `resolve_config_layers` / `resolve_data_dir` / `resolve_models_dir`; `DATA_DIR`/`MODELS_DIR` resolve layered; `PROJECT_ROOT` keeps its dev meaning |
| [`app/core/agent_profiles.py:88-94`](../../app/core/agent_profiles.py) `_resolve` | agent folder → cwd | agent folder → layer chain (agent-scoped + layer-root) |
| [`app/core/agent_profiles.py:240-250`](../../app/core/agent_profiles.py) `all_agent_profiles` | one `AGENTS_DIR` | merge `agents/` across layers, id-shadow |
| [`app/core/agent_profiles.py:305-309`](../../app/core/agent_profiles.py) `all_subagent_profiles` | one `SUBAGENTS_DIR` | merge `.subagents/` across layers |
| [`app/core/agent_profiles.py:55,198-202`](../../app/core/agent_profiles.py) `MANIFEST` | bundled `registry.yaml` | resolve via the chain (project default agent) |
| [`app/rag/retriever.py:14,57,170-172`](../../app/rag/retriever.py) `_SKILLS_DIR` | `"./skills"` literal | layered skill roots; realpath check vs resolved root |
| [`app/core/config.py:62-67`](../../app/core/config.py) MCP token map | `${DATA_DIR}` etc → constants | point at `resolve_data_dir()` / merged skills so project tokens resolve |
| [`app/cli/startup.py:7,12,30-35,50`](../../app/cli/startup.py) | `./models`, `DATA_DIR/voices` | `resolve_models_dir()` / `resolve_data_dir()`; mkdir before download |
| [`app/core/ui_prefs.py:13`](../../app/core/ui_prefs.py) `PREFS_PATH = DATA_DIR/…` | repo data | rides the layered `DATA_DIR` automatically |
| [`app/tools/shell_audit.py:35`](../../app/tools/shell_audit.py) `_AUDIT_DIR = DATA_DIR/audit` | repo data | rides layered `DATA_DIR` automatically |
| [`app/cli/manage_agents.py:58,77,…`](../../app/cli/manage_agents.py) | writes to `AGENTS_DIR` | target the **project** layer by default (`--layer user|bundled` to override) |
| [`app/memory/store.py`](../../app/memory/store.py) / [`checkpointer.py`](../../app/memory/checkpointer.py) | `./data/*.db` | open under `resolve_data_dir()` (the `DATABASE_URL` prod path is unaffected) |
| [`pyproject.toml:7-52,74-84`](../../pyproject.toml) | base deps + scripts | extras split, `main_cli`, package-data force-include |

**The audit rule (locked):** before any constant changes meaning, grep its
importers (`PROJECT_ROOT`, `DATA_DIR`, `AGENTS_DIR`, `SKILLS_DIR`, `MODELS_DIR` —
26 files today) and confirm each either (a) is fine with the layered value, or (b)
is repointed to a `resolve_*` call. The plan adds names rather than repointing
`PROJECT_ROOT`, precisely to keep this audit tractable.

## Risks

- **`PROJECT_ROOT` is referenced widely (26 files).** Repointing it would ripple
  through config, profiles, shell tools, RAG, and two downstream plans (17/18).
  *Mitigation:* keep `PROJECT_ROOT` == the bundled-defaults root (its current dev
  value); put all new behavior on new names; audit every importer before touching
  any constant's meaning.
- **Frozen binary + native deps bloat/break.** torch/spaCy/llama-cpp/faster-whisper
  are huge, platform-specific, and hostile to PyInstaller. *Mitigation:* the binary
  ships the **text core only** (extras excluded in the spec); guardrails/voice are
  pip extras that the binary user adds in a venv, not the binary. Backends import
  ML libs function-locally and the graph degrades to permissive defaults when they
  are absent.
- **`lru_cache` on the resolver vs. a process that changes cwd.** A long-lived
  daemon (or tests using `monkeypatch.chdir`) would see a stale layer list.
  *Mitigation:* cache is process-lifetime for the normal one-shot/CLI case; expose
  `resolve_config_layers.cache_clear()` and have tests / any `chdir` path call it.
  Hot, cwd-sensitive call sites use the `resolve_*()` functions, not the cached
  module constants.
- **Windows/macOS path & permission quirks.** `Path.home()`, case-insensitive
  shadowing, and writing into `~/.ziro` on locked-down machines. *Mitigation:*
  `ZIRO_HOME` override; create dirs lazily with `parents=True, exist_ok=True`;
  reuse the existing Windows-safe console/encoding work in `main.py`; CI smoke on
  all three OSes.
- **Data-dir migration for existing `./data/` users.** After F19 a dev checkout's
  `DATA_DIR` may resolve to `./.ziro/data` if a `.ziro/` exists.
  *Mitigation:* a one-time back-compat shim — if the resolved data dir is empty
  *and* a legacy `./data` exists, log a clear migration hint (and optionally copy on
  an explicit `ziro migrate-data`); never silently abandon a populated `./data`.
- **Discovery collisions surprise users.** A project `researcher` silently shadows
  the bundled one. *Mitigation:* `ziro agents list` annotates each agent with
  its source layer; document shadowing in `docs/distribution.md`.
- **Soft-coordination with 17/18.** Both read MCP config via `AgentProfile`.
  *Mitigation:* the resolver is purely additive — `load_mcp_config` and the token
  map keep their signatures; only the resolved *values* change, which is exactly
  what those plans want (project-local MCP servers + OAuth caches).

## Acceptance criteria

1. **pipx install works on all three OSes.** `pipx install ziro` (or from the
   built wheel) yields a `ziro` on PATH that launches a chat session on
   Linux, Windows, and macOS with only the base (text-core) deps installed.
2. **Project layer wins.** In a folder containing `./.ziro/` with its own
   `agents/`, `.subagents/`, `skills/`, and policy YAMLs, `ziro` uses **that
   folder's** agents/policies/skills/subagents, falling back to `~/.ziro/`
   then to the bundled defaults for anything unset.
3. **Per-file inheritance.** A project that ships only one overriding file (e.g.
   `shell_policy.yaml`) gets that file from the project layer and every other file
   from the lower layers — no need to copy a whole agent.
4. **`ziro init` scaffolds a project.** Running it in an empty dir creates a
   runnable `./.ziro/` (starter agent + policies + data dir + `.gitignore`);
   `ziro --user U` then runs against it.
5. **Standalone binary launches the text core.** The PyInstaller artifact runs
   `ziro --user ci -p "hi"` and a basic chat with **no host Python** and no
   guardrail/voice extras; its bundled-defaults layer resolves from `_MEIPASS`.
6. **Dev repo-root run still works.** From the repo root with no `.ziro/`,
   `python -m app.main --user U` and `ziro --user U` behave exactly as before
   (repo root = bundled-defaults layer; `./data` is the data dir).
7. **Data isolation.** Checkpoints, memories, audit logs, and UI prefs for a
   project land under `./.ziro/data/`; for a global run, under
   `~/.ziro/data/`; an existing `./data` is never silently abandoned.
8. **Extras parity.** `pipx install "ziro[guardrails-local]"` /
   `[voice-local]` enable the same backends the `uv sync --group` workflow does;
   the base install carries no torch/spaCy/llama-cpp/audio weight.
9. **No regression.** `mypy .` clean; `AgentState`, `build_graph`, `TurnRunner`,
   and the TUI are byte-identical; the existing test suite passes with the resolver
   defaulting to the bundled layer.

## Testing

Resolver and discovery logic are pure path math — test them with `tmp_path` +
`monkeypatch.setenv("ZIRO_HOME"/"ZIRO_PROJECT")` and
`resolve_config_layers.cache_clear()`, no graph or process needed.

- **Layer order:** with a fake project `.ziro/`, a fake `~/.ziro/`, and
  the bundled root, `resolve_config_layers()` returns exactly
  `[project, user, bundled]`; with no project dir → `[user, bundled]`; with neither
  → `[bundled]`.
- **Walk-up:** running from a nested subdir finds the ancestor `.ziro/`.
- **`_resolve` precedence:** a file present in project, user, and bundled returns
  the project copy; present only in user returns the user copy; absent everywhere
  returns the cwd-relative path (loader then yields built-in defaults). Agent-scoped
  (`agents/<id>/file`) beats layer-root (`file`) within a layer.
- **Discovery merge:** a project `researcher` shadows the bundled `researcher`
  (same id, project persona wins); a project `myagent` is *added*; subagents merge
  identically over `.subagents/`.
- **Skill layering:** `_resolve_skill_dir` finds a project skill over a bundled one;
  the realpath containment check is applied against the resolved root (no escape).
- **Data/models dir:** `resolve_data_dir()` → project `.ziro/data` when a
  project exists, else user, else dev `./data`; `startup.py` downloads target the
  resolved dir (assert the path passed to the downloader, no real download).
- **`ziro init`:** scaffolds the tree, seeds the starter agent from the bundled
  default, writes `registry.yaml` + `.gitignore`, refuses to clobber without
  `--force`; a subsequent `all_agent_profiles()` (with `ZIRO_PROJECT` set to
  the tmp dir) lists the starter agent.
- **`main_cli` routing:** `init` / `agents` subcommands dispatch to their mains;
  bare `--user U …` falls through to `main()` (mock the chat launcher).
- **Frozen-path branch:** with `sys.frozen` + `sys._MEIPASS` monkeypatched, the
  bundled-defaults layer resolves to `_MEIPASS`.
- **Packaging smoke (CI):** the wheel installs into a clean venv with base extras
  only and `ziro --user ci -p "hi"` returns a reply; the PyInstaller binary
  passes the same smoke on each OS in the matrix.
- **Verification gate:** `mypy .` clean; full suite green with the resolver
  defaulting to bundled; manual cross-OS smoke (Windows Terminal, macOS, Linux).

## Phased task checklist

- [ ] **Phase 1 — Layer resolver + paths/profile refactor (full back-compat, no packaging).**
  - [ ] `app/core/paths.py` — `CONFIG_DIRNAME`, `_find_project_root` (walk-up +
        `ZIRO_PROJECT`), `_user_home` (`ZIRO_HOME`), cached
        `resolve_config_layers()`, `resolve_data_dir()`, `resolve_models_dir()`,
        frozen-binary branch; keep `PROJECT_ROOT` meaning; `DATA_DIR`/`MODELS_DIR`
        resolve layered.
  - [ ] `app/core/agent_profiles.py` — layer-walking `_resolve`; merged
        `all_agent_profiles` / `all_subagent_profiles`; layered `MANIFEST`.
  - [ ] `app/rag/retriever.py` — drop the `./skills` literal; layered skill roots +
        containment check.
  - [ ] `app/core/config.py` — point the MCP path-token map at the resolved dirs.
  - [ ] `app/cli/startup.py` — downloads under `resolve_models_dir()` /
        `resolve_data_dir()`.
  - [ ] **Audit** every `PROJECT_ROOT`/`DATA_DIR`/`AGENTS_DIR`/`SKILLS_DIR`/
        `MODELS_DIR` importer (the 26 files) — confirm each is layer-safe or
        repointed to a `resolve_*` call.
  - [ ] `tests/test_config_layers.py` — resolver order, walk-up, `_resolve`
        precedence, discovery merge, skill layering, data-dir resolution.

- [ ] **Phase 2 — Console entry point + wheel + package-data + `ziro init`.**
  - [ ] `app/main.py` — `main_cli()` wrapper + subcommand router (`init`,
        `agents`); bare invocation unchanged.
  - [ ] `app/cli/init.py` — `init_project` + `main` (scaffold `./.ziro/`,
        seed starter agent, `registry.yaml`, `.gitignore`).
  - [ ] `app/cli/manage_agents.py` — write/scaffold into the project layer by
        default (`--layer` override).
  - [ ] `pyproject.toml` — `[project.scripts] ziro = "app.main:main_cli"`;
        package-data force-include for `app/agents` + `skills`.
  - [ ] `tests/test_init.py` — scaffolding + clobber guard + discovery via
        `ZIRO_PROJECT`.
  - [ ] `docs/distribution.md` — install methods + the three-layer model + layer
        shadowing.

- [ ] **Phase 3 — Standalone-binary build matrix + optional-extras split.**
  - [ ] `pyproject.toml` — move torch/spaCy/presidio/llama-cpp/audio out of base
        `dependencies` into `[project.optional-dependencies]`
        (`guardrails-local`, `voice-local`, `all`); confirm backends import them
        function-locally and the graph degrades when absent.
  - [ ] `packaging/ziro.spec` + `packaging/_entry.py` — text-core PyInstaller
        spec (excludes the heavy deps; bundles the defaults layer).
  - [ ] `.github/workflows/release.yml` — wheel publish job + 3-OS binary matrix
        with per-OS smoke (`ziro --user ci -p "hi"`).
  - [ ] Binary-path test (frozen `_MEIPASS` bundled layer).

- [ ] **Phase 4 — Cross-OS tests + data-dir migration.**
  - [ ] Data-dir back-compat shim: detect a populated legacy `./data` against an
        empty resolved data dir; log a migration hint; optional
        `ziro migrate-data`.
  - [ ] Cross-OS path/permission hardening (`Path.home`, case-insensitive shadow,
        `ZIRO_HOME` lockdown fallback); reuse the Windows console/encoding
        safeguards.
  - [ ] `pipx install` smoke + binary launch smoke on Windows, macOS, Linux.
  - [ ] `ziro agents list` annotates each agent with its source layer;
        document shadowing. `mypy .` clean; full suite green.
