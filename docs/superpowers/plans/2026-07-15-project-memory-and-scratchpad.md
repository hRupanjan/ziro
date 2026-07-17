# Project Memory + Workspace Scratchpad Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give ziro two new location kinds keyed by a workspace key — durable file-based project memory at `~/.ziro/projects/<key>/memory/`, and a thread-scoped ephemeral scratchpad in platform temp reached via a `tmp://` virtual path — both outside the repo and designed for a future multi-workspace gateway.

**Architecture:** A `workspace_key()` + three resolver functions in `paths.py` (each taking `workspace` as a parameter, never reading process cwd) are the shared seam. Project memory is a directory of one-fact-per-file Markdown, read through a worktree-aware layer chain, with a derived (never-stored) index injected into the system prompt. Scratch is a `<temp>/ziro/<key>/<thread>/` dir the fs tools reach through a `tmp://` prefix branch in the existing `_resolve` confinement helper.

**Tech Stack:** Python 3.12, pydantic v2, LangChain/LangGraph tools (`@tool`, `InjectedToolArg`), pytest. Pure stdlib for path/hash/temp — no new dependencies.

## Global Constraints

- **Every new resolver takes `workspace: Path | None = None`.** `None` → `resolve_workspace_root()`. The parameter is the contract; the gateway passes it explicitly. Never read `Path.cwd()` or the import-time `WORKSPACE_ROOT` snapshot inside a new function.
- **Torch-free.** Both new modules (`project_memory.py`, `scratch.py`, `projects_index.py`, the `paths.py` additions) must import with no heavy deps. No `git` subprocess — parse `.git` files directly.
- **Tolerant, never source of truth.** Corrupt/missing files degrade to empty and warn once; a load/parse failure never breaks a turn. Match `ziro/state/fileio.py`'s stance.
- **Windows-first.** No `fcntl`, no symlink/junction requirement, no `MAX_PATH` risk. Reuse `ziro/state/fileio.py::atomic_write_text` / `atomic_write_json` for all writes.
- **Zero behavior change for existing paths.** Do not touch `resolve_workspace_data_dir()`, checkpoints, FAISS, or `threads.json` locations.
- **Workspace key format (verbatim):** `<basename>-<sha256(realpath)[:8]>`, e.g. `deepagent-test-a3f9c2e1`. Derived from the resolved real path.
- **Existing `save_memory` call sites must behave identically** — the new `scope` arg defaults to `"user"`.
- **SDK stays hermetic (D8):** `SpecProfile.load_memory_config()` returns `project_memory_enabled=False` unless the spec's `MemoryConfig` explicitly enables it.

---

## Phases

- **Phase 1 (Tasks 1–3): Foundation.** `workspace_key`, the three resolvers, and `projects.json`. Prerequisite for both features.
- **Phase 2 (Tasks 4–9): Project memory.** Independent of Phase 3 after Phase 1.
- **Phase 3 (Tasks 10–15): Scratchpad.** Independent of Phase 2 after Phase 1.

---

## Phase 1 — Foundation

### Task 1: `workspace_key()` in paths.py

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/paths.py` (add after `resolve_workspace_root`, ~line 126)
- Test: `tests/test_workspace_key.py` (create)

**Interfaces:**
- Produces: `workspace_key(workspace: Path | None = None) -> str` — `<basename>-<8hexhash>`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_workspace_key.py
from pathlib import Path

import ziro.core.paths as paths


def test_key_is_basename_plus_8_hex(tmp_path: Path):
    d = tmp_path / "MyProj"
    d.mkdir()
    key = paths.workspace_key(d)
    base, _, h = key.rpartition("-")
    assert base == "MyProj"
    assert len(h) == 8 and all(c in "0123456789abcdef" for c in h)


def test_key_is_stable(tmp_path: Path):
    d = tmp_path / "p"
    d.mkdir()
    assert paths.workspace_key(d) == paths.workspace_key(d)


def test_distinct_paths_same_basename_do_not_collide(tmp_path: Path):
    a = tmp_path / "a" / "api"
    b = tmp_path / "b" / "api"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert paths.workspace_key(a) != paths.workspace_key(b)


def test_symlink_normalizes_to_real_path(tmp_path: Path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        import pytest

        pytest.skip("symlinks unavailable on this host")
    assert paths.workspace_key(link) == paths.workspace_key(real)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_workspace_key.py -q`
Expected: FAIL — `AttributeError: module 'ziro.core.paths' has no attribute 'workspace_key'`

- [ ] **Step 3: Add the implementation**

Add `import hashlib` to the imports at the top of `paths.py` (alongside `import os`), then add after `resolve_workspace_root()`:

```python
def workspace_key(workspace: Path | None = None) -> str:
    """A stable, filesystem-safe key naming a workspace: ``<basename>-<8hex>``
    where the hash is ``sha256`` of the resolved real path. Readable under
    ``ls``, bounded (no MAX_PATH risk), collision-free across two repos that
    share a basename. Symlinks normalize (the real path is hashed). This is the
    primary key for per-project memory and per-workspace scratch, and the join
    key a gateway uses to enumerate projects."""
    root = (workspace or resolve_workspace_root()).resolve()
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:8]
    return f"{root.name}-{digest}"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_workspace_key.py -q`
Expected: PASS (4 passed, or 3 passed + 1 skipped if symlinks unavailable)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/paths.py tests/test_workspace_key.py
git commit -m "feat(paths): workspace_key — basename + short path hash"
```

---

### Task 2: `projects.json` index

**Files:**
- Create: `packages/ziro-core/src/ziro/state/projects_index.py`
- Test: `tests/test_projects_index.py`

**Interfaces:**
- Consumes: `ziro.core.paths.workspace_key`, `resolve_user_root`; `ziro.state.fileio.{load_json, atomic_write_json, monotonic_now}`.
- Produces:
  - `register_project(workspace: Path) -> str` — upserts `{key: {path, last_seen}}`, returns the key.
  - `lookup_path(key: str) -> str | None`
  - `list_projects() -> list[dict]` — `[{key, path, last_seen}]`, most-recent first.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_projects_index.py
from pathlib import Path

import pytest

import ziro.state.projects_index as pidx


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_register_returns_key_and_persists(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    key = pidx.register_project(ws)
    assert pidx.lookup_path(key) == str(ws.resolve())


def test_register_is_idempotent(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    k1 = pidx.register_project(ws)
    k2 = pidx.register_project(ws)
    assert k1 == k2
    assert len([p for p in pidx.list_projects() if p["key"] == k1]) == 1


def test_list_projects_most_recent_first(tmp_path: Path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    pidx.register_project(a)
    kb = pidx.register_project(b)
    assert pidx.list_projects()[0]["key"] == kb


def test_corrupt_index_recovers_empty(tmp_path: Path, monkeypatch):
    from ziro.core.paths import resolve_user_root

    idx = resolve_user_root() / "projects.json"
    idx.parent.mkdir(parents=True, exist_ok=True)
    idx.write_text("{ not json", encoding="utf-8")
    assert pidx.list_projects() == []
    ws = tmp_path / "p"
    ws.mkdir()
    key = pidx.register_project(ws)  # still writable after corruption
    assert pidx.lookup_path(key) == str(ws.resolve())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_projects_index.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.state.projects_index'`

- [ ] **Step 3: Write the implementation**

```python
# packages/ziro-core/src/ziro/state/projects_index.py
"""The projects index (``~/.ziro/projects.json``): ``key -> {path, last_seen}``.

Two jobs: heal an orphaned memory dir when a repo moves (path gone, key still
known), and serve as a gateway's ``GET /projects`` source. Rebuildable
metadata, never a source of truth — a corrupt file reads as empty. Mirrors
``ziro/state/threads_index.py``; all writes go through the atomic helpers in
``ziro/state/fileio.py``.
"""
from __future__ import annotations

from pathlib import Path

from ziro.core.paths import resolve_user_root, workspace_key
from ziro.state.fileio import atomic_write_json, load_json, monotonic_now


def _index_path() -> Path:
    return resolve_user_root() / "projects.json"


def _load() -> dict:
    data = load_json(_index_path())
    projects = data.get("projects")
    return projects if isinstance(projects, dict) else {}


def register_project(workspace: Path) -> str:
    """Upsert this workspace into the index and return its key."""
    key = workspace_key(workspace)
    projects = _load()
    projects[key] = {
        "path": str(workspace.resolve()),
        "last_seen": monotonic_now(),
    }
    atomic_write_json(_index_path(), {"projects": projects})
    return key


def lookup_path(key: str) -> str | None:
    entry = _load().get(key)
    return entry.get("path") if isinstance(entry, dict) else None


def list_projects() -> list[dict]:
    """All known projects, most-recently-seen first."""
    out = [{"key": k, **v} for k, v in _load().items() if isinstance(v, dict)]
    out.sort(key=lambda p: p.get("last_seen", ""), reverse=True)
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_projects_index.py -q`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/projects_index.py tests/test_projects_index.py
git commit -m "feat(state): projects.json index — key -> {path, last_seen}"
```

---

### Task 3: memory & scratch dir resolvers + worktree layer chain

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/paths.py` (add after `workspace_key`)
- Test: `tests/test_project_dirs.py`

**Interfaces:**
- Consumes: `workspace_key`, `resolve_user_root`, `resolve_workspace_root`.
- Produces:
  - `resolve_project_dir(workspace: Path | None = None) -> Path` → `~/.ziro/projects/<key>`.
  - `memory_layers(workspace: Path | None = None) -> list[Path]` — most-specific-first memory dirs; a git worktree adds its main repo as a lower layer.
  - `resolve_scratch_dir(thread_id: str, workspace: Path | None = None) -> Path` → `<temp>/ziro/<key>/<sanitized-thread>`.
  - `_git_main_worktree(root: Path) -> Path | None` — parse `.git`, return the main repo path for a linked worktree, else None.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_project_dirs.py
import tempfile
from pathlib import Path

import pytest

import ziro.core.paths as paths


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_project_dir_under_user_root(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    pd = paths.resolve_project_dir(ws)
    assert pd == paths.resolve_user_root() / "projects" / paths.workspace_key(ws)


def test_scratch_dir_under_temp_and_thread_scoped(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    sd = paths.resolve_scratch_dir("thread-abc", ws)
    assert sd.parts[-1] == "thread-abc"
    assert sd.parts[-2] == paths.workspace_key(ws)
    assert str(sd).startswith(str(Path(tempfile.gettempdir()) / "ziro"))


def test_scratch_sanitizes_subagent_thread(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    sd = paths.resolve_scratch_dir("t1::sub::scout::0", ws)
    assert "::" not in sd.parts[-1]
    assert sd.parts[-1] == "t1--sub--scout--0"


def test_plain_dir_has_single_memory_layer(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    layers = paths.memory_layers(ws)
    assert layers == [paths.resolve_project_dir(ws) / "memory"]


def test_worktree_adds_parent_layer(tmp_path: Path):
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()  # a real repo: .git is a directory
    wt = tmp_path / "repo-feature"
    wt.mkdir()
    # a linked worktree's .git is a FILE pointing at the main repo's gitdir
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'feature'}\n", encoding="utf-8"
    )
    layers = paths.memory_layers(wt)
    assert layers == [
        paths.resolve_project_dir(wt) / "memory",
        paths.resolve_project_dir(main) / "memory",
    ]


def test_unparseable_git_file_single_layer(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / ".git").write_text("garbage\n", encoding="utf-8")
    assert paths.memory_layers(ws) == [paths.resolve_project_dir(ws) / "memory"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_project_dirs.py -q`
Expected: FAIL — `AttributeError: module 'ziro.core.paths' has no attribute 'resolve_project_dir'`

- [ ] **Step 3: Write the implementation**

Add `import re` and `import tempfile` to the top-of-file imports, then add after `workspace_key`:

```python
def resolve_project_dir(workspace: Path | None = None) -> Path:
    """The per-project state root outside the repo: ``~/.ziro/projects/<key>``.
    Holds project memory today; the gateway migration moves checkpoints / FAISS
    here later via this same seam."""
    root = workspace or resolve_workspace_root()
    return resolve_user_root() / "projects" / workspace_key(root)


def _git_main_worktree(root: Path) -> Path | None:
    """If ``root`` is a linked git worktree, return its MAIN repo working dir;
    else None. A worktree's ``.git`` is a FILE ``gitdir: <main>/.git/worktrees/
    <name>`` — the main working tree is the grandparent-of-``worktrees`` parent.
    Never shells out to git (torch-free, off the startup path); any parse
    failure yields None (→ no inheritance)."""
    gitfile = root / ".git"
    if not gitfile.is_file():
        return None  # a real repo (.git dir) or no repo → no parent to inherit
    try:
        text = gitfile.read_text("utf-8").strip()
        m = re.match(r"gitdir:\s*(.+)$", text)
        if not m:
            return None
        gitdir = Path(m.group(1).strip())
        # .../<main>/.git/worktrees/<name>  → main working dir is gitdir.parents[2]
        parts = gitdir.parts
        if "worktrees" not in parts or gitdir.name == "":
            return None
        git_root = gitdir.parent.parent  # the <main>/.git dir
        if git_root.name != ".git":
            return None
        return git_root.parent
    except OSError:
        return None


def memory_layers(workspace: Path | None = None) -> list[Path]:
    """Project-memory directories, most-specific first. A plain dir or a main
    repo → one layer. A linked git worktree → its own layer, then the main
    repo's as an inherited lower layer (reads merge, child shadows; writes
    always target layer 0)."""
    root = (workspace or resolve_workspace_root()).resolve()
    layers = [resolve_project_dir(root) / "memory"]
    main = _git_main_worktree(root)
    if main is not None and main.resolve() != root:
        layers.append(resolve_project_dir(main) / "memory")
    return layers


def resolve_scratch_dir(thread_id: str, workspace: Path | None = None) -> Path:
    """Per-thread scratch under platform temp: ``<temp>/ziro/<key>/<thread>``.
    ``::`` in namespaced subagent thread ids is sanitized to ``--`` so the path
    is filesystem-legal. Created lazily by callers, not here."""
    root = workspace or resolve_workspace_root()
    safe = thread_id.replace("::", "--")
    return Path(tempfile.gettempdir()) / "ziro" / workspace_key(root) / safe
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_project_dirs.py -q`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/paths.py tests/test_project_dirs.py
git commit -m "feat(paths): project dir, scratch dir, worktree memory layers"
```

---

## Phase 2 — Project Memory

### Task 4: MemoryConfig gains the project-memory fields

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/models.py:73-104` (`MemoryConfig`)
- Test: `tests/test_memory_config_project_fields.py`

**Interfaces:**
- Produces: `MemoryConfig.project_memory_enabled: bool = True`, `MemoryConfig.max_index_tokens: int = 2000`, `MemoryConfig.inherit_from_parent: bool = True`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_memory_config_project_fields.py
from ziro.memory.models import MemoryConfig


def test_defaults():
    c = MemoryConfig()
    assert c.project_memory_enabled is True
    assert c.max_index_tokens == 2000
    assert c.inherit_from_parent is True


def test_max_index_tokens_must_be_positive():
    import pytest

    with pytest.raises(ValueError):
        MemoryConfig(max_index_tokens=0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_memory_config_project_fields.py -q`
Expected: FAIL — `AttributeError: 'MemoryConfig' object has no attribute 'project_memory_enabled'`

- [ ] **Step 3: Add the fields**

In `MemoryConfig` (after the `hard_prune` line, before `_check`):

```python
    # --- Project memory (file-based, per-project, ~/.ziro/projects/<key>/memory) ---
    project_memory_enabled: bool = True  # SpecProfile forces False for the SDK (D8)
    max_index_tokens: int = 2000  # cap on the injected name — description index
    inherit_from_parent: bool = True  # a worktree reads its main repo's memory too
```

In `_check`, add before `return self`:

```python
        if self.max_index_tokens < 1:
            raise ValueError("max_index_tokens must be >= 1")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_memory_config_project_fields.py -q`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/memory/models.py tests/test_memory_config_project_fields.py
git commit -m "feat(memory): MemoryConfig project-memory fields"
```

---

### Task 5: project_memory module — write, read/merge, index

**Files:**
- Create: `packages/ziro-core/src/ziro/memory/project_memory.py`
- Test: `tests/test_project_memory.py`

**Interfaces:**
- Consumes: `ziro.core.paths.memory_layers`; `ziro.state.fileio.atomic_write_text`.
- Produces:
  - `Fact` dataclass: `name: str`, `description: str`, `type: str`, `body: str`, `layer: int`.
  - `write_fact(name, description, body, type_="convention", *, workspace=None) -> Path` — writes `<name>.md` to layer 0.
  - `read_facts(workspace=None, *, inherit=True) -> list[Fact]` — merged across layers, child shadows parent by `name`.
  - `render_index(facts, max_tokens) -> str` — `- name — description` lines, capped.
  - `load_fact_body(name, workspace=None, *, inherit=True) -> str | None`.
  - `forget_fact(name, workspace=None) -> bool` — delete `<name>.md` from layer 0 only.
  - `_slug(name) -> str` — filesystem-safe filename stem.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_project_memory.py
from pathlib import Path

import pytest

import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "proj"
    ws.mkdir()
    return ws


def test_write_then_read_roundtrip(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("uses-uv", "deps via uv", "`uv sync` installs.", workspace=ws)
    facts = pm.read_facts(ws)
    assert len(facts) == 1
    assert facts[0].name == "uses-uv"
    assert facts[0].description == "deps via uv"
    assert facts[0].type == "convention"
    assert "uv sync" in facts[0].body


def test_write_lands_in_layer_zero(tmp_path: Path):
    ws = _ws(tmp_path)
    p = pm.write_fact("x", "d", "b", workspace=ws)
    from ziro.core.paths import memory_layers

    assert p.parent == memory_layers(ws)[0]


def test_corrupt_file_skipped(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("good", "d", "b", workspace=ws)
    from ziro.core.paths import memory_layers

    (memory_layers(ws)[0] / "bad.md").write_text("no frontmatter here", encoding="utf-8")
    facts = pm.read_facts(ws)
    assert [f.name for f in facts] == ["good"]


def test_render_index_lines(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("a", "first", "b", workspace=ws)
    pm.write_fact("b", "second", "b", workspace=ws)
    idx = pm.render_index(pm.read_facts(ws), 2000)
    assert "- a — first" in idx
    assert "- b — second" in idx


def test_index_respects_token_cap(tmp_path: Path):
    ws = _ws(tmp_path)
    for i in range(50):
        pm.write_fact(f"fact{i}", "x" * 40, "b", workspace=ws)
    idx = pm.render_index(pm.read_facts(ws), 20)  # ~80 chars budget
    assert len(idx) // 4 <= 20 + 5  # chars/4 proxy, small slop


def test_load_fact_body(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("n", "d", "the full body", workspace=ws)
    assert pm.load_fact_body("n", ws) == "the full body"
    assert pm.load_fact_body("missing", ws) is None


def test_forget_only_layer_zero(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("n", "d", "b", workspace=ws)
    assert pm.forget_fact("n", ws) is True
    assert pm.read_facts(ws) == []
    assert pm.forget_fact("n", ws) is False  # already gone


def test_child_shadows_parent(tmp_path: Path):
    # Build a fake worktree: child .git file → parent repo
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    wt = tmp_path / "repo-wt"
    wt.mkdir()
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8"
    )
    pm.write_fact("tests", "parent value", "b", workspace=main)
    pm.write_fact("tests", "child value", "b", workspace=wt)
    facts = {f.name: f for f in pm.read_facts(wt)}
    assert facts["tests"].description == "child value"
    assert facts["tests"].layer == 0


def test_inherit_false_isolates(tmp_path: Path):
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    wt = tmp_path / "repo-wt"
    wt.mkdir()
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8"
    )
    pm.write_fact("only-parent", "d", "b", workspace=main)
    assert pm.read_facts(wt, inherit=False) == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_project_memory.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.memory.project_memory'`

- [ ] **Step 3: Write the implementation**

```python
# packages/ziro-core/src/ziro/memory/project_memory.py
"""File-based, per-project memory: one fact per Markdown file with YAML
frontmatter, at ``~/.ziro/projects/<key>/memory/<name>.md``.

Read across a most-specific-first layer chain (a git worktree inherits its main
repo, D4); writes always land in layer 0, so a branch never pollutes the main
repo's facts. The index injected into the prompt is DERIVED here (D5) — there is
no stored ``MEMORY.md``, so no shared mutable file, so no lock and no
lost-update race between concurrent clients. Tolerant: a corrupt file is skipped
with a one-time warning; nothing here raises into a turn.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.core.paths import memory_layers
from ziro.state.fileio import atomic_write_text

_VALID_TYPES = {"convention", "constraint", "goal", "reference"}
_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)


@dataclass
class Fact:
    name: str
    description: str
    type: str
    body: str
    layer: int  # 0 = most specific (own workspace)


def _slug(name: str) -> str:
    """Filesystem-safe stem from a fact name (also the on-disk identity)."""
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-").lower()
    return s or "fact"


def _parse(path: Path, layer: int) -> Fact | None:
    try:
        text = path.read_text("utf-8", "replace")
    except OSError:
        return None
    m = _FRONTMATTER.match(text)
    if not m:
        logger.warning("project memory: skipping malformed file {}", path)
        return None
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    name = meta.get("name") or path.stem
    typ = meta.get("type", "convention")
    if typ not in _VALID_TYPES:
        typ = "convention"
    return Fact(
        name=name,
        description=meta.get("description", ""),
        type=typ,
        body=m.group(2).strip(),
        layer=layer,
    )


def write_fact(
    name: str,
    description: str,
    body: str,
    type_: str = "convention",
    *,
    workspace: Path | None = None,
) -> Path:
    """Write ``<slug(name)>.md`` to layer 0 (the session's own workspace)."""
    if type_ not in _VALID_TYPES:
        type_ = "convention"
    layer0 = memory_layers(workspace)[0]
    path = layer0 / f"{_slug(name)}.md"
    doc = (
        f"---\nname: {name}\ndescription: {description}\ntype: {type_}\n---\n{body}\n"
    )
    atomic_write_text(path, doc)
    return path


def read_facts(workspace: Path | None = None, *, inherit: bool = True) -> list[Fact]:
    """All facts, most-specific-first, child shadowing parent by ``name``."""
    layers = memory_layers(workspace)
    if not inherit:
        layers = layers[:1]
    by_name: dict[str, Fact] = {}
    for idx, layer in enumerate(layers):
        if not layer.is_dir():
            continue
        for f in sorted(layer.glob("*.md")):
            fact = _parse(f, idx)
            if fact is None:
                continue
            by_name.setdefault(fact.name, fact)  # first (most specific) wins
    return sorted(by_name.values(), key=lambda f: f.name)


def render_index(facts: list[Fact], max_tokens: int) -> str:
    """``- name — description`` lines, capped at ~``max_tokens`` (chars/4 proxy)."""
    budget = max_tokens * 4
    lines: list[str] = []
    used = 0
    for f in facts:
        line = f"- {f.name} — {f.description}" if f.description else f"- {f.name}"
        if used + len(line) + 1 > budget:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def load_fact_body(
    name: str, workspace: Path | None = None, *, inherit: bool = True
) -> str | None:
    for f in read_facts(workspace, inherit=inherit):
        if f.name == name:
            return f.body
    return None


def forget_fact(name: str, workspace: Path | None = None) -> bool:
    """Delete a fact from layer 0 only (never an inherited parent layer)."""
    path = memory_layers(workspace)[0] / f"{_slug(name)}.md"
    if path.is_file():
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_project_memory.py -q`
Expected: PASS (9 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/memory/project_memory.py tests/test_project_memory.py
git commit -m "feat(memory): project_memory — file-based layered facts + derived index"
```

---

### Task 6: `save_memory` tool gains `scope`, plus a `load_project_memory` tool

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py:754-777` (`make_memory_tools`)
- Test: `tests/test_save_memory_scope.py`

**Interfaces:**
- Consumes: `ziro.memory.project_memory.{write_fact, load_fact_body}`; the `RunnableConfig` `configurable["workspace"]` (may be absent → `None` → resolver default) and `configurable["user_id"]`.
- Produces: `save_memory(content, scope="user", name=None, description=None, config=...)`; `load_project_memory(name, config=...)`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_save_memory_scope.py
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

import ziro.graph.nodes as nodes
import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


class _FakeStore:  # save_memory(scope="user") must still reach the store
    def __init__(self):
        self.puts = []

    def search(self, ns, query=None, limit=None):
        return []

    def put(self, ns, key, value):
        self.puts.append((ns, key, value))


def _tools(store):
    return {t.name: t for t in nodes.make_memory_tools(store)}


def test_user_scope_hits_store(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    _tools(store)["save_memory"].invoke(
        {"content": "I like terse replies", "config": cfg}
    )
    assert store.puts  # went to the store, not a file
    assert pm.read_facts(ws) == []


def test_project_scope_writes_file(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    _tools(store)["save_memory"].invoke(
        {
            "content": "uv sync installs deps",
            "scope": "project",
            "name": "uses-uv",
            "description": "deps via uv",
            "config": cfg,
        }
    )
    facts = pm.read_facts(ws)
    assert [f.name for f in facts] == ["uses-uv"]
    assert not store.puts  # did NOT touch the store


def test_load_project_memory_tool(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("n", "d", "the body", workspace=ws)
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    out = _tools(store)["load_project_memory"].invoke({"name": "n", "config": cfg})
    assert "the body" in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_save_memory_scope.py -q`
Expected: FAIL — `save_memory` rejects the unexpected `scope` key (validation error) / `load_project_memory` missing.

- [ ] **Step 3: Rewrite `make_memory_tools`**

Replace the body of `make_memory_tools` (`nodes.py:754-777`) with:

```python
def make_memory_tools(store: BaseStore, mem_cfg=None) -> list:
    # Self-Improving Memory: thread the dedup config so writes dedup-on-save.
    # ``None`` → library defaults (still dedups via MemoryStore.upsert).
    from pathlib import Path

    from ziro.memory.models import MemoryConfig
    from ziro.memory.project_memory import load_fact_body, write_fact

    cfg = mem_cfg or MemoryConfig()

    def _workspace(configurable: dict) -> "Path | None":
        ws = configurable.get("workspace")
        return Path(ws) if ws else None

    @tool
    def save_memory(
        content: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        scope: str = "user",
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Save an important fact to long-term memory for future sessions.

        scope="user" (default): a fact about the USER that follows them across
        every project (preferences, identity). Goes to the personal store.
        scope="project": a fact about THIS project/repo (its conventions,
        constraints, goals) that should persist for anyone working here. Written
        as a file under the project's memory dir. For project scope, pass a short
        kebab-case ``name`` and a one-line ``description``.
        """
        configurable = config["configurable"]
        user_id = configurable.get("user_id", "default")
        if scope == "project":
            slug = name or content.strip().split("\n", 1)[0][:40]
            desc = description or (content.strip().split("\n", 1)[0][:80])
            write_fact(slug, desc, content, workspace=_workspace(configurable))
            return f"Saved project memory: {slug}"
        # flavour-core: same (user, flavour) key as the load_memories site.
        mem_scope = configurable.get("flavour") or configurable.get("agent_id", "default")
        _save_memory(store, user_id, content, mem_scope, cfg=cfg)  # dedup upsert
        return f"Saved to memory: {content[:100]}"

    @tool
    def load_project_memory(
        name: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Load the full body of a project-memory fact by name (the names come
        from the project-memory index in your system prompt)."""
        body = load_fact_body(
            name, _workspace(config["configurable"]), inherit=cfg.inherit_from_parent
        )
        return body if body is not None else f"[no project memory named {name!r}]"

    return [save_memory, load_project_memory]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_save_memory_scope.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/nodes.py tests/test_save_memory_scope.py
git commit -m "feat(memory): save_memory scope=project + load_project_memory tool"
```

---

### Task 7: thread `workspace` into the runnable config

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (where `configurable` is assembled for a turn — search for `"user_id"`)
- Modify: `packages/ziro-core/src/ziro/commands/session.py` (the `ChatSession` config assembly — search for `"user_id"`)
- Test: `tests/test_workspace_in_config.py`

**Interfaces:**
- Produces: every top-level `RunnableConfig["configurable"]` carries `workspace: str` = `str(resolve_workspace_root())`.

- [ ] **Step 1: Locate the config assembly sites**

Run: `python -m pytest -q` is not the move here. First:

Run: `grep -rn '"user_id"' packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-core/src/ziro/commands/session.py`
Expected: one `configurable=` dict per file that already sets `"user_id"` / `"agent_id"` / `"flavour"`.

- [ ] **Step 2: Write the failing test**

```python
# tests/test_workspace_in_config.py
"""The turn config must carry an explicit `workspace` so memory/scratch resolve
per-workspace under a gateway rather than reading process cwd."""
import inspect

import ziro.runtime.runner as runner


def test_runner_sets_workspace_in_configurable():
    src = inspect.getsource(runner)
    assert '"workspace"' in src, "TurnRunner must put 'workspace' in configurable"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python -m pytest tests/test_workspace_in_config.py -q`
Expected: FAIL — assertion error (no `"workspace"` key yet).

- [ ] **Step 4: Add the key at each site**

At each `configurable={...}` dict that sets `"user_id"` in both files, add (near the top of the dict), importing `resolve_workspace_root` from `ziro.core.paths` where the file already imports paths, else add the import:

```python
            "workspace": str(resolve_workspace_root()),
```

If the file lacks the import, add: `from ziro.core.paths import resolve_workspace_root`.

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_workspace_in_config.py -q`
Expected: PASS (1 passed)

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-core/src/ziro/commands/session.py tests/test_workspace_in_config.py
git commit -m "feat: thread workspace into turn configurable (gateway seam)"
```

---

### Task 8: inject the project-memory index into the system prompt

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` — the `BASE_SYSTEM.format(...)` block (~line 266-281) and `BASE_SYSTEM` template (search for `{project_instructions}`)
- Test: `tests/test_project_memory_injection.py`

**Interfaces:**
- Consumes: `ziro.memory.project_memory.{read_facts, render_index}`, `MemoryConfig.{project_memory_enabled, max_index_tokens, inherit_from_parent}`.
- Produces: a `## Project memory` block between the AGENTS.md block and user memories, top-level turns only.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_project_memory_injection.py
from pathlib import Path

import pytest

import ziro.memory.project_memory as pm
from ziro.memory.models import MemoryConfig


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_render_block_helper(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("uses-uv", "deps via uv", "body", workspace=ws)
    block = _project_memory_block(MemoryConfig(), str(ws), subagent=False)
    assert "Project memory" in block
    assert "- uses-uv — deps via uv" in block


def test_disabled_returns_empty(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("x", "d", "b", workspace=ws)
    block = _project_memory_block(
        MemoryConfig(project_memory_enabled=False), str(ws), subagent=False
    )
    assert block == ""


def test_subagent_skips(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("x", "d", "b", workspace=ws)
    assert _project_memory_block(MemoryConfig(), str(ws), subagent=True) == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_project_memory_injection.py -q`
Expected: FAIL — `ImportError: cannot import name '_project_memory_block'`

- [ ] **Step 3: Add the helper and wire it in**

Add a module-level helper in `nodes.py` (near `compose_soul`):

```python
def _project_memory_block(mem_cfg, workspace: str | None, subagent: bool) -> str:
    """The `## Project memory` index block, or "" when disabled / a subagent /
    empty. Never raises — a load failure degrades to no block."""
    if subagent or not getattr(mem_cfg, "project_memory_enabled", False):
        return ""
    try:
        from pathlib import Path

        from ziro.memory.project_memory import read_facts, render_index

        ws = Path(workspace) if workspace else None
        facts = read_facts(ws, inherit=mem_cfg.inherit_from_parent)
        if not facts:
            return ""
        idx = render_index(facts, mem_cfg.max_index_tokens)
        if not idx:
            return ""
        return (
            "\n## Project memory\n"
            "Durable facts about THIS project. Use load_project_memory(name) for "
            "the full text of any entry:\n" + idx + "\n"
        )
    except Exception:  # noqa: BLE001 — never break a turn on project memory
        return ""
```

In the agent node, right after the `project_instructions` block (after `nodes.py:273`), add:

```python
        project_memory = _project_memory_block(
            mem_cfg, config["configurable"].get("workspace"), bool(cfg.get("subagent_depth"))
        )
```

Then fold it into the prompt. In the `BASE_SYSTEM` template, add `{project_memory}` on its own line immediately after `{project_instructions}`. And in the `BASE_SYSTEM.format(...)` call (`nodes.py:275-281`) add the kwarg:

```python
            project_memory=project_memory,
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_project_memory_injection.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Verify the template still formats (no missing/extra keys)**

Run: `python -m pytest tests/ -q -k "agent_node or agents_md or system_prompt"`
Expected: PASS — existing prompt/injection tests still green (proves `BASE_SYSTEM` has no unfilled placeholder).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/nodes.py tests/test_project_memory_injection.py
git commit -m "feat(memory): inject project-memory index into system prompt"
```

---

### Task 9: SpecProfile forces project memory off (D8) + `/memory` command

**Files:**
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:188-195` (`load_memory_config`)
- Modify: `packages/ziro-core/src/ziro/commands/builtins.py` (register a `/memory` command)
- Test: `tests/test_sdk_project_memory_off.py`, `tests/test_memory_command.py`

**Interfaces:**
- Consumes: `ziro.memory.project_memory.{read_facts, forget_fact}`, `ziro.core.paths.memory_layers`.
- Produces: SpecProfile default `project_memory_enabled=False`; a `/memory` command (`list` | `forget <name>` | `path`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_sdk_project_memory_off.py
def test_specprofile_forces_project_memory_off():
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    prof = SpecProfile(AgentSpec(agent_id="t", name="T"))
    assert prof.load_memory_config().project_memory_enabled is False


def test_specprofile_honors_explicit_opt_in():
    from ziro.memory.models import MemoryConfig
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    spec = AgentSpec(agent_id="t", name="T", memory=MemoryConfig(project_memory_enabled=True))
    prof = SpecProfile(spec)
    assert prof.load_memory_config().project_memory_enabled is True
```

```python
# tests/test_memory_command.py
from pathlib import Path

import pytest

import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_memory_list_and_forget(tmp_path: Path):
    from ziro.commands.builtins import _memory_command_text  # pure text helper

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("a", "first", "b", workspace=ws)
    out = _memory_command_text("", ws)
    assert "- a — first" in out and "(layer 0)" in out
    out2 = _memory_command_text("forget a", ws)
    assert "forgot" in out2.lower()
    assert pm.read_facts(ws) == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_sdk_project_memory_off.py tests/test_memory_command.py -q`
Expected: FAIL — SpecProfile returns default-on; `_memory_command_text` missing.

- [ ] **Step 3a: Force D8 in SpecProfile**

Replace `SpecProfile.load_memory_config` (`spec_profile.py:188-195`) with:

```python
    def load_memory_config(self) -> "MemoryConfig":
        from ziro.memory.models import MemoryConfig

        if isinstance(self.spec.memory, MemoryConfig):
            return self.spec.memory  # explicit opt-in (may enable project memory)
        from ziro.core.config import load_memory_config

        # SDK stays hermetic (D8): a code-first agent never absorbs whatever
        # project-memory files happen to sit under ~/.ziro. Force OFF unless the
        # spec's MemoryConfig explicitly turns it on above.
        return load_memory_config(_MISSING).model_copy(
            update={"project_memory_enabled": False}
        )
```

- [ ] **Step 3b: Add the `/memory` command**

In `builtins.py`, add a pure text helper and register it (follow the existing `Command` registration pattern in the file — match how a sibling command like `/mcp` or `/skills` is registered):

```python
def _memory_command_text(arg: str, workspace) -> str:
    from ziro.memory.project_memory import forget_fact, read_facts

    arg = arg.strip()
    if arg.startswith("forget "):
        name = arg[len("forget ") :].strip()
        ok = forget_fact(name, workspace)
        return f"Forgot project memory: {name}" if ok else f"No project memory named {name!r}"
    if arg == "path":
        from ziro.core.paths import memory_layers

        return str(memory_layers(workspace)[0])
    facts = read_facts(workspace)
    if not facts:
        return "No project memory yet. The agent saves it with save_memory(scope=\"project\")."
    lines = [
        f"- {f.name} — {f.description}  (layer {f.layer})" if f.description
        else f"- {f.name}  (layer {f.layer})"
        for f in facts
    ]
    return "Project memory:\n" + "\n".join(lines)
```

Register a `Command` named `memory` (aliases none) whose handler resolves the current workspace via `resolve_workspace_root()` and prints `_memory_command_text(arg, ws)`. Add it to the same category the other tools commands use (`/skills`, `/mcp`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_sdk_project_memory_off.py tests/test_memory_command.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/profiles/spec_profile.py packages/ziro-core/src/ziro/commands/builtins.py tests/test_sdk_project_memory_off.py tests/test_memory_command.py
git commit -m "feat(memory): SDK default-off (D8) + /memory command"
```

---

## Phase 3 — Scratchpad

### Task 10: scratch module — `tmp://` resolution, GC, clear, size

**Files:**
- Create: `packages/ziro-core/src/ziro/fs/scratch.py`
- Test: `tests/test_scratch.py`

**Interfaces:**
- Consumes: `ziro.core.paths.resolve_scratch_dir`.
- Produces:
  - `SCRATCH_PREFIX = "tmp://"`.
  - `is_scratch_uri(path: str) -> bool`.
  - `resolve_scratch_path(uri: str, thread_id: str, workspace: Path | None = None) -> tuple[Path | None, str]` — `(resolved, "")` or `(None, reason)`; refuses escape past the scratch dir.
  - `clear_thread_scratch(thread_id: str, workspace: Path | None = None) -> int` — bytes removed.
  - `scratch_size_bytes(thread_id: str, workspace: Path | None = None) -> int`.
  - `gc_sweep(ttl_days: int) -> int` — dirs removed.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scratch.py
import os
import time
from pathlib import Path

import pytest

import ziro.fs.scratch as sc


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "proj"
    ws.mkdir()
    return ws


def test_is_scratch_uri():
    assert sc.is_scratch_uri("tmp://a.txt")
    assert not sc.is_scratch_uri("a.txt")


def test_resolve_maps_under_thread_dir(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, reason = sc.resolve_scratch_path("tmp://draft.tex", "t1", ws)
    assert reason == ""
    from ziro.core.paths import resolve_scratch_dir

    assert resolved == resolve_scratch_dir("t1", ws) / "draft.tex"


def test_resolve_refuses_escape(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, reason = sc.resolve_scratch_path("tmp://../../etc/passwd", "t1", ws)
    assert resolved is None
    assert "escapes" in reason


def test_clear_removes_files(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"hello")
    assert sc.scratch_size_bytes("t1", ws) == 5
    removed = sc.clear_thread_scratch("t1", ws)
    assert removed >= 5
    assert sc.scratch_size_bytes("t1", ws) == 0


def test_gc_sweep_removes_old(tmp_path: Path, monkeypatch):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"x")
    # backdate mtime 10 days
    old = time.time() - 10 * 86400
    os.utime(resolved.parent, (old, old))
    removed = sc.gc_sweep(ttl_days=7)
    assert removed >= 1
    assert not resolved.parent.exists()


def test_gc_sweep_keeps_fresh(tmp_path: Path):
    ws = _ws(tmp_path)
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t2", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"x")
    sc.gc_sweep(ttl_days=7)
    assert resolved.parent.exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_scratch.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.fs.scratch'`

- [ ] **Step 3: Write the implementation**

```python
# packages/ziro-core/src/ziro/fs/scratch.py
"""The ``tmp://`` scratchpad: a thread-scoped ephemeral dir under platform temp.

The agent writes ``tmp://draft.tex``; this maps the prefix to
``<temp>/ziro/<key>/<thread>/draft.tex`` and confines within it — one anchor per
call (D6), and the real location stays an implementation detail the model cannot
leak. GC sweeps whole ``<temp>/ziro/**`` thread dirs older than a TTL.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from loguru import logger

from ziro.core.paths import resolve_scratch_dir

SCRATCH_PREFIX = "tmp://"


def is_scratch_uri(path: str) -> bool:
    return path.startswith(SCRATCH_PREFIX)


def resolve_scratch_path(
    uri: str, thread_id: str, workspace: Path | None = None
) -> tuple[Path | None, str]:
    """Map ``tmp://<rel>`` to a real path confined to this thread's scratch dir.
    Returns ``(path, "")`` or ``(None, reason)`` on escape."""
    rel = uri[len(SCRATCH_PREFIX):] if is_scratch_uri(uri) else uri
    base = resolve_scratch_dir(thread_id, workspace).resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None, f"[refused: path escapes scratch dir: {uri}]"
    return target, ""


def scratch_size_bytes(thread_id: str, workspace: Path | None = None) -> int:
    base = resolve_scratch_dir(thread_id, workspace)
    if not base.is_dir():
        return 0
    return sum(f.stat().st_size for f in base.rglob("*") if f.is_file())


def clear_thread_scratch(thread_id: str, workspace: Path | None = None) -> int:
    """Delete this thread's scratch dir; return bytes removed."""
    base = resolve_scratch_dir(thread_id, workspace)
    if not base.is_dir():
        return 0
    size = scratch_size_bytes(thread_id, workspace)
    shutil.rmtree(base, ignore_errors=True)
    return size


def gc_sweep(ttl_days: int) -> int:
    """Delete ``<temp>/ziro/*/*`` thread dirs whose mtime is older than
    ``ttl_days``. Returns the number of dirs removed. Never raises."""
    import tempfile

    root = Path(tempfile.gettempdir()) / "ziro"
    if not root.is_dir():
        return 0
    cutoff = time.time() - ttl_days * 86400
    removed = 0
    try:
        for key_dir in root.iterdir():
            if not key_dir.is_dir():
                continue
            for thread_dir in key_dir.iterdir():
                if not thread_dir.is_dir():
                    continue
                try:
                    if thread_dir.stat().st_mtime < cutoff:
                        shutil.rmtree(thread_dir, ignore_errors=True)
                        removed += 1
                except OSError:
                    continue
    except OSError as exc:
        logger.warning("scratch gc sweep failed: {}", exc)
    return removed
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_scratch.py -q`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/fs/scratch.py tests/test_scratch.py
git commit -m "feat(fs): scratch module — tmp:// resolution, gc, clear, size"
```

---

### Task 11: FsConfig gains scratch fields

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/models.py:13-62` (`FsConfig`)
- Test: `tests/test_fs_config_scratch.py`

**Interfaces:**
- Produces: `FsConfig.scratch_enabled: bool = True`, `ttl_days: int = 7`, `clear_on_resume: bool = False`, `max_scratch_bytes: int = 268_435_456`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_fs_config_scratch.py
from ziro.fs.models import FsConfig


def test_scratch_defaults():
    c = FsConfig()
    assert c.scratch_enabled is True
    assert c.ttl_days == 7
    assert c.clear_on_resume is False
    assert c.max_scratch_bytes == 268_435_456
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_fs_config_scratch.py -q`
Expected: FAIL — `AttributeError: 'FsConfig' object has no attribute 'scratch_enabled'`

- [ ] **Step 3: Add the fields**

In `FsConfig` (after `ignore_dirs`):

```python
    # Scratchpad (tmp:// virtual prefix → <temp>/ziro/<key>/<thread>/).
    scratch_enabled: bool = True  # off → tmp:// refused
    ttl_days: int = 7  # gc: delete thread scratch dirs older than this
    clear_on_resume: bool = False  # wipe a thread's scratch when it is resumed
    max_scratch_bytes: int = 268_435_456  # 256 MB per thread; writes past it refused
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_fs_config_scratch.py -q`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/fs/models.py tests/test_fs_config_scratch.py
git commit -m "feat(fs): FsConfig scratch fields"
```

---

### Task 12: `_resolve` grows a `tmp://` branch; fs tools inject config

**Files:**
- Modify: `packages/ziro-core/src/ziro/fs/tools.py:93-108` (`_resolve`) and every `@tool` in `make_fs_tools` / `make_fs_write_tools`
- Test: `tests/test_fs_tools_scratch.py`

**Interfaces:**
- Consumes: `ziro.fs.scratch.{is_scratch_uri, resolve_scratch_path}`; `config["configurable"]["thread_id"]` and `["workspace"]`.
- Produces: `_resolve(path, cfg, thread_id=None, workspace=None)` — a `tmp://` path resolves against scratch (respecting `scratch_enabled`), everything else unchanged. Each fs `@tool` gains `config: Annotated[RunnableConfig, InjectedToolArg]`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_fs_tools_scratch.py
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools, make_fs_write_tools


def _cfg(ws: Path) -> RunnableConfig:
    return RunnableConfig(configurable={"thread_id": "t1", "workspace": str(ws)})


def _by_name(tools):
    return {t.name: t for t in tools}


def test_write_and_read_scratch(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig()
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    read = _by_name(make_fs_tools(fc))["read_file"]
    out = write.invoke({"path": "tmp://draft.txt", "content": "hi", "config": _cfg(ws)})
    assert "wrote" in out
    from ziro.core.paths import resolve_scratch_dir

    assert (resolve_scratch_dir("t1", ws) / "draft.txt").read_text() == "hi"
    body = read.invoke({"path": "tmp://draft.txt", "config": _cfg(ws)})
    assert "hi" in body


def test_scratch_disabled_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig(scratch_enabled=False)
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke({"path": "tmp://x.txt", "content": "hi", "config": _cfg(ws)})
    assert "refused" in out.lower()


def test_scratch_escape_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig()
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke(
        {"path": "tmp://../../evil.txt", "content": "x", "config": _cfg(ws)}
    )
    assert "escapes" in out.lower()


def test_scratch_over_cap_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig(max_scratch_bytes=4)
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke(
        {"path": "tmp://big.txt", "content": "toolong", "config": _cfg(ws)}
    )
    assert "scratch" in out.lower() and "exceed" in out.lower()


def test_workspace_path_still_works(tmp_path: Path, monkeypatch):
    # A normal (non-tmp://) path resolves against the workspace root as before.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    import importlib

    import ziro.core.paths as paths
    import ziro.fs.tools as fstools

    importlib.reload(paths)
    importlib.reload(fstools)
    fc = fstools.FsConfig()
    (tmp_path / "real.txt").write_text("data", encoding="utf-8")
    read = {t.name: t for t in fstools.make_fs_tools(fc)}["read_file"]
    cfg = RunnableConfig(configurable={"thread_id": "t1", "workspace": str(tmp_path)})
    assert "data" in read.invoke({"path": "real.txt", "config": cfg})
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    importlib.reload(paths)
    importlib.reload(fstools)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_fs_tools_scratch.py -q`
Expected: FAIL — the tools reject the `config` key / `tmp://` resolves against the workspace and is refused.

- [ ] **Step 3: Rework `_resolve` and the tools**

At the top of `tools.py`, add imports:

```python
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
```

(merge with the existing `from langchain_core.tools import tool`.)

Replace `_resolve` (`tools.py:93-108`) with a version that branches on `tmp://`:

```python
def _resolve(
    path: str,
    cfg: FsConfig,
    thread_id: str | None = None,
    workspace: "Path | None" = None,
) -> tuple[Path | None, str]:
    """Resolve ``path``. A ``tmp://`` path resolves against this thread's scratch
    dir (D6) — one anchor, confined there; everything else resolves against
    WORKSPACE_ROOT exactly as before. Returns (resolved, "") or (None, reason)."""
    from ziro.fs.scratch import is_scratch_uri, resolve_scratch_path

    if is_scratch_uri(path):
        if not cfg.scratch_enabled:
            return None, "[refused: scratchpad disabled for this agent]"
        if not thread_id:
            return None, "[refused: tmp:// needs a thread context]"
        return resolve_scratch_path(path, thread_id, workspace)

    root = WORKSPACE_ROOT.resolve()
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else root / candidate
    target = target.resolve()
    if cfg.confine:
        try:
            target.relative_to(root)
        except ValueError:
            return None, f"[refused: path escapes project root: {path}]"
    if (pat := _denied_component(target, cfg)) is not None:
        return None, f"[refused: sensitive path (matched deny rule '{pat}'): {path}]"
    return target, ""
```

Add a small helper near `_resolve` to pull the two config values off the injected `RunnableConfig`:

```python
def _turn_ctx(config: "RunnableConfig | None") -> "tuple[str | None, Path | None]":
    if not config:
        return None, None
    c = config.get("configurable", {})
    ws = c.get("workspace")
    return c.get("thread_id"), (Path(ws) if ws else None)
```

Now, for **each** `@tool` in both `make_fs_tools` and `make_fs_write_tools`, add the injected config parameter and thread it into `_resolve`. The parameter is invisible to the LLM (`InjectedToolArg`). Concretely:

- `read_file(path, offset=None, limit=None)` → add `config: Annotated[RunnableConfig, InjectedToolArg] = None` as the last param; first line becomes:
  ```python
      tid, ws = _turn_ctx(config)
      target, reason = _resolve(path, cfg, tid, ws)
  ```
- `grep(...)` → same: add the `config` param, replace `base, reason = _resolve(path, cfg)` with `tid, ws = _turn_ctx(config)` then `base, reason = _resolve(path, cfg, tid, ws)`.
- `glob_files(pattern, path=".")` → same pattern. Note: a `tmp://` dir for glob is a valid future use but `WORKSPACE_ROOT.relative_to` at the end would break; guard the final rel-path computation — if `_resolve` returned a scratch path, skip the `relative_to(root)` and return the resolved absolute names. For this task, keep glob workspace-only: if `is_scratch_uri(path)`, return `"[error: glob_files does not support tmp:// paths]"` right after resolving. (YAGNI — read/write/grep cover the document flow.)
- `write_file(path, content, overwrite=True)` → add `config` param; `tid, ws = _turn_ctx(config)`; `target, reason = _resolve(path, cfg, tid, ws)`. **After** the existing `max_write_bytes` check and **before** the write, add the per-thread scratch cap:
  ```python
      if is_scratch_uri(path) and tid:
          from ziro.fs.scratch import scratch_size_bytes

          if scratch_size_bytes(tid, ws) + len(data) > cfg.max_scratch_bytes:
              return (
                  f"[refused: scratch write would exceed max_scratch_bytes="
                  f"{cfg.max_scratch_bytes}]"
              )
  ```
  (import `is_scratch_uri` at the top with the other scratch imports, or inline-import it.)
- `edit_file(path, old, new, count=1)` → add `config` param; `tid, ws = _turn_ctx(config)`; `target, reason = _resolve(path, cfg, tid, ws)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_fs_tools_scratch.py -q`
Expected: PASS (5 passed)

- [ ] **Step 5: Regression — existing fs tests still green**

Run: `python -m pytest tests/ -q -k "fs_tools or fs_write or read_file or grep or glob"`
Expected: PASS — the added optional `config=None` param does not change workspace-path behavior.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/fs/tools.py tests/test_fs_tools_scratch.py
git commit -m "feat(fs): tmp:// scratch branch in _resolve + config injection in fs tools"
```

---

### Task 13: `thread_id` in the turn config + shell `ZIRO_SCRATCH`

**Files:**
- Modify: the same two config-assembly sites as Task 7 (`runner.py`, `session.py`) — ensure `thread_id` is present in `configurable` (it likely already is; add if not)
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` (the `make_shell_tool` env assembly — search for `env_passthrough` / `_scrub_env`)
- Modify: `packages/ziro-core/src/ziro/tools/shell_models.py:97` (`env_passthrough` default list — add `ZIRO_SCRATCH`)
- Test: `tests/test_shell_scratch_env.py`

**Interfaces:**
- Consumes: `ziro.core.paths.resolve_scratch_dir`, `config["configurable"]["thread_id"]`/`["workspace"]`.
- Produces: `run_shell` runs with `ZIRO_SCRATCH=<real scratch dir>` in its environment.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_shell_scratch_env.py
import inspect

import ziro.tools.shell as shell
import ziro.tools.shell_models as shell_models


def test_env_passthrough_lists_scratch():
    assert "ZIRO_SCRATCH" in shell_models.ShellConfig().env_passthrough


def test_shell_injects_scratch_env():
    src = inspect.getsource(shell)
    assert "ZIRO_SCRATCH" in src and "resolve_scratch_dir" in src
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_shell_scratch_env.py -q`
Expected: FAIL — neither name present yet.

- [ ] **Step 3a: Add `ZIRO_SCRATCH` to `env_passthrough`**

In `shell_models.py:97`, add `"ZIRO_SCRATCH"` to the `env_passthrough` default list.

- [ ] **Step 3b: Set `ZIRO_SCRATCH` when running the tool**

In `shell.py::make_shell_tool`, where the child env is assembled (the `_scrub_env` / `env=` for the subprocess), before spawning, compute the scratch dir from the injected config and set it in the env dict:

```python
        # Scratch: expose the thread's scratch dir so shell-driven doc builds
        # (pdflatex, pandoc, …) can write intermediates outside the repo.
        tid = (config or {}).get("configurable", {}).get("thread_id")
        ws = (config or {}).get("configurable", {}).get("workspace")
        if tid:
            from pathlib import Path

            from ziro.core.paths import resolve_scratch_dir

            scratch = resolve_scratch_dir(tid, Path(ws) if ws else None)
            scratch.mkdir(parents=True, exist_ok=True)
            child_env["ZIRO_SCRATCH"] = str(scratch)
```

(Match the actual variable name of the env dict and the injected `config` in that function; the shell tool already receives an injected `RunnableConfig` for permissions/HITL.)

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_shell_scratch_env.py -q`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/tools/shell.py packages/ziro-core/src/ziro/tools/shell_models.py tests/test_shell_scratch_env.py
git commit -m "feat(shell): expose ZIRO_SCRATCH to run_shell"
```

---

### Task 14: sandbox `{scratch}` mount + `ShellGate` confine accepts scratch

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` (the sandbox-launcher interpolation — search for `{workdir}` / `format(`)
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` (`ShellGate` confine check — search for `confine`)
- Test: `tests/test_shell_sandbox_scratch.py`

**Interfaces:**
- Produces: a `sandbox_launcher` template containing `{scratch}` is interpolated with the real scratch dir; `ShellGate.confine` allows a `cwd` under either the workspace or the scratch dir.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_shell_sandbox_scratch.py
import inspect

import ziro.tools.shell as shell


def test_launcher_interpolates_scratch():
    src = inspect.getsource(shell)
    assert "{scratch}" in src or "scratch=" in src, (
        "sandbox launcher must interpolate {scratch}"
    )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_shell_sandbox_scratch.py -q`
Expected: FAIL — no `{scratch}` interpolation.

- [ ] **Step 3: Interpolate `{scratch}` and widen confine**

Where the sandbox launcher template is `.format(...)`-ed with `workdir=`, `cwd=`, `image=`, add `scratch=str(scratch)` (the same `scratch` computed in Task 13; hoist that computation so both the env and the launcher see it). In `ShellConfig.sandbox_launcher`'s doc comment (`shell_models.py:109-112`), document the new `{scratch}` token with the example:

```
"docker run --rm --network none -v {workdir}:/work -v {scratch}:/scratch -w /work {image}"
```

In `ShellGate` where `confine` rejects a `cwd` outside the workspace, also accept a `cwd` under the scratch dir (thread the scratch path into the gate, or check both roots). If the gate does not currently receive the scratch dir, pass it through the same way `cwd` is passed.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_shell_sandbox_scratch.py -q`
Expected: PASS (1 passed)

- [ ] **Step 5: Regression — shell tests still green**

Run: `python -m pytest tests/ -q -k "shell"`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/tools/shell.py packages/ziro-core/src/ziro/tools/shell_models.py tests/test_shell_sandbox_scratch.py
git commit -m "feat(shell): sandbox {scratch} mount + ShellGate confine allows scratch"
```

---

### Task 15: launch GC sweep, clear-on-resume, `/scratch` command

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (background GC at build; clear-on-resume at thread resolution)
- Modify: `packages/ziro-core/src/ziro/commands/builtins.py` (`/scratch` command)
- Test: `tests/test_scratch_lifecycle.py`, `tests/test_scratch_command.py`

**Interfaces:**
- Consumes: `ziro.fs.scratch.{gc_sweep, clear_thread_scratch, scratch_size_bytes}`, `FsConfig.{ttl_days, clear_on_resume}`.
- Produces: a launch-time background `gc_sweep(ttl_days)`; a resume path that calls `clear_thread_scratch` when `clear_on_resume`; a `/scratch` command (`` | `clear` | `path`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_scratch_lifecycle.py
from pathlib import Path

import pytest

import ziro.fs.scratch as sc


def test_clear_on_resume_helper(tmp_path: Path):
    # Pure helper the runner calls; wiping only when the flag is set.
    from ziro.runtime.runner import _maybe_clear_scratch_on_resume

    ws = tmp_path / "proj"
    ws.mkdir()
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"data")

    _maybe_clear_scratch_on_resume("t1", ws, clear=False)
    assert resolved.exists()  # flag off → kept

    _maybe_clear_scratch_on_resume("t1", ws, clear=True)
    assert not resolved.exists()  # flag on → wiped
```

```python
# tests/test_scratch_command.py
from pathlib import Path

import pytest

import ziro.fs.scratch as sc


def test_scratch_command_text(tmp_path: Path):
    from ziro.commands.builtins import _scratch_command_text

    ws = tmp_path / "proj"
    ws.mkdir()
    resolved, _ = sc.resolve_scratch_path("tmp://a.txt", "t1", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"12345")

    listing = _scratch_command_text("", "t1", ws)
    assert "a.txt" in listing and "5" in listing

    path_out = _scratch_command_text("path", "t1", ws)
    from ziro.core.paths import resolve_scratch_dir

    assert path_out.strip() == str(resolve_scratch_dir("t1", ws))

    cleared = _scratch_command_text("clear", "t1", ws)
    assert "cleared" in cleared.lower()
    assert not resolved.exists()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_scratch_lifecycle.py tests/test_scratch_command.py -q`
Expected: FAIL — helpers missing.

- [ ] **Step 3a: `_maybe_clear_scratch_on_resume` + launch GC**

In `runner.py`, add the helper:

```python
def _maybe_clear_scratch_on_resume(thread_id: str, workspace, clear: bool) -> None:
    """Wipe a resumed thread's scratch when clear_on_resume is set. No-op
    otherwise (a fresh thread already gets a fresh, empty dir)."""
    if clear:
        from ziro.fs.scratch import clear_thread_scratch

        clear_thread_scratch(thread_id, workspace)
```

Call it at the point where the runner resolves an EXISTING thread to resume (`--thread`, `/thread <id>`, picker) — NOT on `/new` or a fresh thread. Pass `clear=self.fs_cfg.clear_on_resume` (load `FsConfig` from the profile once, where the runner already loads policies).

At engine build (where the F24 warm thread / background work is kicked off), schedule the GC on a daemon thread so it never touches the paint path:

```python
        import threading

        def _gc() -> None:
            from ziro.fs.scratch import gc_sweep

            try:
                gc_sweep(self.fs_cfg.ttl_days)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_gc, daemon=True).start()
```

- [ ] **Step 3b: `/scratch` command**

In `builtins.py`, add:

```python
def _scratch_command_text(arg: str, thread_id: str, workspace) -> str:
    from ziro.fs.scratch import (
        clear_thread_scratch,
        resolve_scratch_path,  # noqa: F401 (kept for symmetry / future use)
        scratch_size_bytes,
    )
    from ziro.core.paths import resolve_scratch_dir

    arg = arg.strip()
    base = resolve_scratch_dir(thread_id, workspace)
    if arg == "path":
        return str(base)
    if arg == "clear":
        n = clear_thread_scratch(thread_id, workspace)
        return f"Scratch cleared ({n} bytes)."
    if not base.is_dir():
        return "Scratch is empty."
    lines = []
    for f in sorted(base.rglob("*")):
        if f.is_file():
            lines.append(f"  {f.relative_to(base).as_posix()}  ({f.stat().st_size} bytes)")
    total = scratch_size_bytes(thread_id, workspace)
    if not lines:
        return "Scratch is empty."
    return f"Scratch ({total} bytes):\n" + "\n".join(lines)
```

Register a `/scratch` `Command` whose handler resolves the current `thread_id` (the session already tracks it) and workspace (`resolve_workspace_root()`), then prints `_scratch_command_text(arg, thread_id, ws)`. Put it in the same category as `/skills` / `/memory`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_scratch_lifecycle.py tests/test_scratch_command.py -q`
Expected: PASS (2 passed)

- [ ] **Step 5: Full suite green**

Run: `python -m pytest tests/ -q`
Expected: PASS — no regressions. (If a pre-existing unrelated flake appears, confirm it fails on `master` too before treating it as yours.)

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-core/src/ziro/commands/builtins.py tests/test_scratch_lifecycle.py tests/test_scratch_command.py
git commit -m "feat(scratch): launch gc sweep, clear-on-resume, /scratch command"
```

---

## Final integration checks

- [ ] **mypy clean:** `mypy .` (or `mypy packages/ziro-core/src/ziro`) — no new errors from the added modules.
- [ ] **Docs:** add a `### Project Memory & Scratchpad` section to root `CLAUDE.md` mirroring the sibling feature sections (modules table rows for `project_memory.py`, `scratch.py`, `projects_index.py`; the `tmp://` contract; `/memory` + `/scratch`). Commit separately.
- [ ] **Persona nudge:** append one line to the `researcher` / `researcher_docker` personas telling the agent to write intermediates to `tmp://` and durable project facts via `save_memory(scope="project")`. Commit separately.

---

## Self-review notes (traceability to spec)

- D1 (out-of-repo) → Task 3 `resolve_project_dir`. D2 (two memories) → Task 6 `scope`. D3 (key) → Task 1. D4 (worktree layers) → Task 3 `memory_layers` + Task 5 shadowing. D5 (derived index) → Task 5 `render_index`, no stored file. D6 (`tmp://`) → Task 12. D7 (thread-scoped) → Task 3 `resolve_scratch_dir`. D8 (SDK hermetic) → Task 9. Gateway rule (`workspace` param) → Tasks 1/3/7/13. `/memory` → Task 9, `/scratch` → Task 15, `clear_on_resume` → Tasks 11/15, GC → Tasks 10/15, `max_scratch_bytes` → Tasks 11/12, sandbox mount → Task 14.
