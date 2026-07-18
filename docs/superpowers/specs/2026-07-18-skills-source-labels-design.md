# `/skills` source labels — design

**Date:** 2026-07-18
**Status:** approved (brainstorming)

## Goal

The `/skills` surfaces (TUI modal + REPL list) should show **where each skill comes
from**, one of three sources: `bundled`, `workspace`, `plugin`. For a plugin skill,
also show the owning plugin's name.

Additive, tiny. No discovery/index/graph change — the required signals already exist.

## Background (current shape)

- `/skills` renders `list[SkillInfo]` from `ziro/core/skills_catalog.py::list_skills()`.
  TUI: `SkillsModal` (`app/tui/skills_panel.py`); REPL: `builtins.py::_skills`. Both
  read the same `SkillInfo` and show only `name`, `skill_id`, `description`.
- `SkillInfo` (`skills_catalog.py`, frozen dataclass): `name`, `description`,
  `skill_id` (dir name), `path` (SKILL.md abspath). **No source field.**
- `list_skills()` builds `roots = list(skill_roots()) + _plugin_skill_roots()`, emits
  per root, then dedups by `skill_id` (first/most-specific root wins). The loop
  **already knows the current `root`** per skill — that info is currently discarded.
- Root taxonomy:
  - `bundled` = `paths.BUNDLED_SKILLS_DIR` (== `SKILLS_DIR`), always last in
    `skill_roots()`.
  - `workspace` = the other native roots (`<project>/.ziro/skills`, `~/.ziro/skills`).
  - `plugin` = each root from `enabled_plugin_skill_roots()`.
- `plugins/discovery.py::plugin_skill_owners() -> {skill_id: plugin_id}` maps a skill
  dir name (== `skill_id`) to its plugin id. Short name = `plugin_id.rsplit("/",1)[-1]`.

## Design

1. **`SkillInfo`** gains `source: str = "bundled"` and `plugin: str | None = None`.
2. **`list_skills()`** classifies each skill by its `root` (already in scope):
   - `root == BUNDLED_SKILLS_DIR` → `source="bundled"`.
   - `root` in native `skill_roots()` but not bundled → `source="workspace"`.
   - `root` from `_plugin_skill_roots()` → `source="plugin"`,
     `plugin = plugin_skill_owners().get(skill_id)` short-labeled.
   Dedup is unchanged, so the label reflects the **reachable** (winning) skill — a
   workspace copy shadowing a bundled one correctly shows `workspace`.
3. **Render**:
   - TUI `skills_panel.py` title line — append a `[dim]` tag:
     `bundled` / `workspace` / `plugin: <name>`.
   - REPL `builtins.py::_skills` print line — same tag appended to the label.

## Watch-out

`_plugin_skill_roots()` (catalog) calls `enabled_plugin_skill_roots()` directly, which
returns `[]` until the plugin registry is built (`get_registry()`). `combined_skill_roots()`
forces the build but the catalog doesn't use it. On a cold TUI, plugin skills may be
absent from `/skills` unless the registry was populated at launch. **Verify the
registry is built before the modal opens** (it generally is, post-attach); if not,
have `list_skills()` (or the `/skills` entry points) trigger the build first. Confirm
during implementation rather than assume.

## Error handling

- `plugin_skill_owners()` import-guarded (already is in the catalog path) → a plugin
  subsystem failure degrades to no plugin label, never a crash.
- A plugin skill with no owner entry → `source="plugin"`, `plugin=None` → tag shows
  bare `plugin`.

## Testing

- `test_list_skills_sources`: with a bundled skill, a `~/.ziro/skills` (workspace)
  skill, and a fake plugin root, `list_skills()` labels each correctly and sets
  `plugin` for the plugin one; a workspace skill shadowing a bundled id shows
  `workspace`.
- One render assertion (TUI or REPL) that the source tag string appears.

## Out of scope

- Showing "shadows bundled" (the hidden lower-layer copy) — only the reachable skill
  is labeled.
- Changing the retriever / vector index (`search_skills`) — `/skills` reads the
  catalog, not the index.
