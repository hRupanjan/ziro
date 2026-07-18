# `/skills` source labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show each skill's source (`bundled` / `workspace` / `plugin`, plus plugin name) in the `/skills` TUI modal and REPL list.

**Architecture:** Add `source` + `plugin` fields to `SkillInfo`; classify each skill in `list_skills()` by the root it came from (the loop already knows the root); render a dim tag at the two display sites. No discovery/index change — signals already exist (`BUNDLED_SKILLS_DIR`, `skill_roots()`, `plugin_skill_owners()`).

**Tech Stack:** Python, dataclasses, Textual (TUI), Rich (REPL).

## Global Constraints

- Engine code lives under `packages/ziro-core/src/ziro/`; frontends under `app/`. `app.<pkg>` aliases to `ziro.<pkg>` — edit the real files under `packages/ziro-core/src/ziro/`.
- `mypy .` must stay green (no declared `Any`; concrete inferred types).
- Additive only — no change to skill discovery, the vector index, or graph/state.
- Existing `SkillInfo` consumers must keep working (new fields default, not required).
- Run tests from repo root with `pytest`.

---

### Task 1: `SkillInfo` gains `source` + `plugin`, `list_skills` classifies

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/skills_catalog.py` (dataclass `SkillInfo` ~L23-31; `_skills_in_root` ~L71-90; `list_skills` ~L93-117)
- Test: `packages/ziro-core/tests/test_skills_catalog_sources.py` (create; confirm actual tests dir with `git ls-files "packages/ziro-core/**/test_skills*"` — if catalog tests live elsewhere, co-locate there)

**Interfaces:**
- Consumes: `paths.BUNDLED_SKILLS_DIR`, `paths.skill_roots()`, existing `_plugin_skill_roots()`, `plugins.discovery.plugin_skill_owners()` (import-guarded, mirror the existing guarded import of `enabled_plugin_skill_roots`).
- Produces: `SkillInfo` with `source: str` (`"bundled"|"workspace"|"plugin"`) and `plugin: str | None` (short plugin name for plugin skills, else `None`). `list_skills(...) -> list[SkillInfo]` signature unchanged.

- [ ] **Step 1: Read the current file to lock exact line numbers + the `_skills_in_root` / `list_skills` shape**

Run: read `packages/ziro-core/src/ziro/core/skills_catalog.py` in full. Confirm the dedup loop (`seen.setdefault(info.skill_id, info)`) and that `list_skills` iterates `for root in roots`. Confirm `plugin_skill_owners` returns `{skill_id: plugin_id}` and short name = `plugin_id.rsplit("/",1)[-1]`.

- [ ] **Step 2: Write the failing test**

```python
# test_skills_catalog_sources.py
from pathlib import Path
import ziro.core.skills_catalog as sc


def _mk_skill(root: Path, skill_id: str, name: str) -> None:
    d = root / skill_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\nbody\n", encoding="utf-8"
    )


def test_list_skills_labels_sources(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    workspace = tmp_path / "ws"
    plugin = tmp_path / "plug"
    _mk_skill(bundled, "b_skill", "B")
    _mk_skill(workspace, "w_skill", "W")
    _mk_skill(plugin, "p_skill", "P")
    # workspace shadows a bundled id -> reachable one is workspace
    _mk_skill(bundled, "shadowed", "Sb")
    _mk_skill(workspace, "shadowed", "Sw")

    # native roots: workspace (more specific) then bundled (last)
    monkeypatch.setattr(sc, "skill_roots", lambda: [workspace, bundled])
    monkeypatch.setattr(sc.paths, "BUNDLED_SKILLS_DIR", bundled)
    monkeypatch.setattr(sc, "_plugin_skill_roots", lambda: [plugin])
    monkeypatch.setattr(
        sc, "plugin_skill_owners", lambda: {"p_skill": "market/acme"}, raising=False
    )

    by_id = {s.skill_id: s for s in sc.list_skills()}
    assert by_id["b_skill"].source == "bundled"
    assert by_id["w_skill"].source == "workspace"
    assert by_id["p_skill"].source == "plugin"
    assert by_id["p_skill"].plugin == "acme"
    assert by_id["shadowed"].source == "workspace"  # reachable wins
```

Adjust the two `monkeypatch.setattr` targets (`skill_roots`, `paths.BUNDLED_SKILLS_DIR`) to match how the module actually imports them (from Step 1: whether it's `from .paths import skill_roots, BUNDLED_SKILLS_DIR` — patch on `sc` — or `from . import paths` — patch on `sc.paths`).

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_skills_catalog_sources.py -v`
Expected: FAIL — `AttributeError: 'SkillInfo' object has no attribute 'source'`.

- [ ] **Step 4: Add the fields to `SkillInfo`**

```python
@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    skill_id: str
    path: Path
    source: str = "bundled"
    plugin: str | None = None
```

- [ ] **Step 5: Thread `source`/`plugin` through `_skills_in_root` and classify in `list_skills`**

`_skills_in_root` takes a `source` (and optional `plugin` map) and stamps each emitted `SkillInfo`. In `list_skills`, classify per root before the emit:

```python
def _skills_in_root(root: Path, source: str,
                    owners: dict[str, str] | None = None) -> list[SkillInfo]:
    out: list[SkillInfo] = []
    for child in sorted(p for p in root.iterdir() if p.is_dir()):
        md = child / "SKILL.md"
        if not md.is_file():
            continue
        name, desc = _parse_frontmatter(md)  # keep existing parse call/name
        plugin = None
        if source == "plugin" and owners is not None:
            owner = owners.get(child.name)
            plugin = owner.rsplit("/", 1)[-1] if owner else None
        out.append(SkillInfo(name=name, description=desc, skill_id=child.name,
                             path=md, source=source, plugin=plugin))
    return out


def list_skills(scope: ... = ...) -> list[SkillInfo]:
    from ziro.core import paths
    native = list(skill_roots())
    plugin_roots = _plugin_skill_roots()
    owners = _plugin_skill_owners_safe()  # import-guarded, {} on failure
    seen: dict[str, SkillInfo] = {}
    for root in native:
        source = "bundled" if root == paths.BUNDLED_SKILLS_DIR else "workspace"
        for info in _skills_in_root(root, source):
            seen.setdefault(info.skill_id, info)
    for root in plugin_roots:
        for info in _skills_in_root(root, "plugin", owners):
            seen.setdefault(info.skill_id, info)
    # keep existing scope filter + sort
    return sorted(seen.values(), key=lambda s: s.skill_id)
```

Preserve the existing frontmatter-parse call and any `scope` filtering exactly as they are now — only the root/source classification and the `SkillInfo` fields are new. Add a small import-guarded `_plugin_skill_owners_safe()` returning `{}` on ImportError, mirroring `_plugin_skill_roots`.

- [ ] **Step 6: Run test to verify it passes**

Run: `pytest packages/ziro-core/tests/test_skills_catalog_sources.py -v`
Expected: PASS.

- [ ] **Step 7: Full catalog test regression + mypy**

Run: `pytest -k skills_catalog -q && mypy packages/ziro-core/src/ziro/core/skills_catalog.py`
Expected: PASS, no type errors.

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/core/skills_catalog.py packages/ziro-core/tests/test_skills_catalog_sources.py
git commit -m "feat(skills): classify SkillInfo source (bundled/workspace/plugin)"
```

---

### Task 2: Render the source tag in TUI modal + REPL list

**Files:**
- Modify: `app/tui/skills_panel.py` (title line ~L46-52)
- Modify: `app/commands/builtins.py` (`_skills` print loop ~L740-745)
- Test: `packages/ziro-core/tests/test_skills_catalog_sources.py` (add a formatting-helper test) OR a small snapshot — prefer the helper (below), snapshots are heavier.

**Interfaces:**
- Consumes: `SkillInfo.source`, `SkillInfo.plugin` from Task 1.
- Produces: a shared `skill_source_tag(info: SkillInfo) -> str` helper in `skills_catalog.py` so TUI and REPL render identically (DRY). Returns `"bundled"`, `"workspace"`, or `"plugin: <name>"` (bare `"plugin"` when `plugin is None`).

- [ ] **Step 1: Write the failing helper test**

```python
def test_skill_source_tag():
    from ziro.core.skills_catalog import SkillInfo, skill_source_tag
    from pathlib import Path
    p = Path("x/SKILL.md")
    assert skill_source_tag(SkillInfo("N", "d", "i", p, "bundled")) == "bundled"
    assert skill_source_tag(SkillInfo("N", "d", "i", p, "workspace")) == "workspace"
    assert skill_source_tag(
        SkillInfo("N", "d", "i", p, "plugin", "acme")) == "plugin: acme"
    assert skill_source_tag(
        SkillInfo("N", "d", "i", p, "plugin", None)) == "plugin"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_skills_catalog_sources.py::test_skill_source_tag -v`
Expected: FAIL — `ImportError: cannot import name 'skill_source_tag'`.

- [ ] **Step 3: Add the helper to `skills_catalog.py`**

```python
def skill_source_tag(info: SkillInfo) -> str:
    if info.source == "plugin" and info.plugin:
        return f"plugin: {info.plugin}"
    return info.source
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest packages/ziro-core/tests/test_skills_catalog_sources.py::test_skill_source_tag -v`
Expected: PASS.

- [ ] **Step 5: Render in the TUI modal**

In `app/tui/skills_panel.py`, import `skill_source_tag` and append a dim tag to the existing title markup. Current title (~L46-52) is `[b]{sk.name}[/b] [dim]{sk.skill_id}[/dim]`; change to:

```python
from ziro.core.skills_catalog import skill_source_tag
...
title = f"[b]{sk.name}[/b] [dim]{sk.skill_id}[/dim]  [dim]· {skill_source_tag(sk)}[/dim]"
```

Keep the `.skill-entry` structure and the description Markdown line unchanged.

- [ ] **Step 6: Render in the REPL list**

In `app/commands/builtins.py::_skills` (~L740-745), append the tag to the printed label:

```python
from ziro.core.skills_catalog import skill_source_tag
...
console.print(f"  [bold]{sk.name}[/bold] [dim]{sk.skill_id}[/dim] "
              f"[dim]· {skill_source_tag(sk)}[/dim]")
```

Match the existing print formatting (indent/columns) — only add the trailing tag. Confirm exact current line in Step 0 read.

- [ ] **Step 7: Verify registry populated before modal (watch-out)**

Check `app/tui/app.py::action_open_skills` (~L992-1006): confirm the plugin registry is built at launch (post `attach_runner`) so `_plugin_skill_roots()` is non-empty. Quick check:

Run: `git grep -n "get_registry\|combined_skill_roots\|_surface_plugins" app/tui/app.py packages/ziro-core/src/ziro/core/skills_catalog.py`

If the modal can open before the registry builds, have `list_skills()` call the registry-forcing path (`combined_skill_roots()` or `get_registry()`) once before enumerating plugin roots. If the registry is already built at attach (likely), no change — note the finding in the commit message. Do not add speculative building if it's already guaranteed.

- [ ] **Step 8: Manual smoke (optional but recommended)**

Run: `python -m app.tui.demo` is torch-free but uses a scripted runner without real skills. Instead do a REPL smoke:
`python -m app.main --user testuser -p "/skills"` is headless (won't run interactive-only commands). Simplest real check: launch `ziro`, type `/skills`, confirm each row shows a source tag and any plugin skill shows `plugin: <name>`. If no interactive run is possible in this environment, rely on the unit tests + a `git grep` confirming both render sites call `skill_source_tag`.

- [ ] **Step 9: mypy + commit**

Run: `mypy packages/ziro-core/src/ziro/core/skills_catalog.py app/commands/builtins.py app/tui/skills_panel.py`
Expected: no errors.

```bash
git add app/tui/skills_panel.py app/commands/builtins.py packages/ziro-core/src/ziro/core/skills_catalog.py packages/ziro-core/tests/test_skills_catalog_sources.py
git commit -m "feat(skills): show source tag in /skills TUI modal and REPL list"
```

---

## Self-Review

**Spec coverage:**
- `SkillInfo.source` + `plugin` → Task 1. ✓
- Classification (bundled/workspace/plugin + name) in `list_skills` → Task 1 Step 5. ✓
- Reachable-wins dedup preserved → Task 1 Step 5 (`setdefault`) + test asserts shadowed→workspace. ✓
- Render TUI + REPL → Task 2 Steps 5-6. ✓
- Registry-built watch-out → Task 2 Step 7. ✓
- Import-guard degradation → Task 1 Step 5 (`_plugin_skill_owners_safe`). ✓
- Tests → both tasks. ✓

**Placeholder scan:** none — all code shown, exact commands given. Two spots explicitly require a Step-0/Step-1 file read to confirm exact line numbers and import style before editing (correct: the map gave approximate lines, the implementer must confirm on the real file).

**Type consistency:** `skill_source_tag` signature and `SkillInfo` field names (`source`, `plugin`) consistent across Task 1 and Task 2.
