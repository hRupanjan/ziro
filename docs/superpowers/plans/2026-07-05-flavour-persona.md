# Flavour Shared Persona — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: subagent-driven-development or executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** a flavour-level persona (`persona.md` per flavour) that becomes the dominant voice for every member agent on top-level turns, with the agent's own soul kept as a light role note; subagents unaffected.

**Architecture:** restructure `app/flavours/<name>.yaml` → `app/flavours/<name>/{flavour.yaml,persona.md}`; `all_flavours()` walks subdirs and loads `persona.md` into `FlavourManifest.persona`; `make_agent_node` composes `flavour.persona` (dominant) + agent soul (role note) when a flavour-with-persona is active on a top-level turn.

**Spec:** `docs/superpowers/specs/2026-07-05-flavour-persona-design.md`
**Branch:** `feature/chat-experience-n2`. Two phases (A→B), review gate each.

## Global Constraints
- `app/core/flavour_runtime.py` + `app/core/flavours.py` stay config-free/torch-free. `make_agent_node` is in the graph stack (torch is fine there).
- **Backward-compatible:** a flavour with no `persona.md` → `persona=""` → `make_agent_node` uses the agent's own soul, byte-identical to today. No active flavour → identical.
- **Subagent gating:** the persona applies ONLY when `cfg.get("flavour")` is truthy (top-level turns carry it; subagent child configs do not).
- **Composition B:** `soul = flavour.persona.strip() + "\n\nYour role in this {flavour.name} workspace: " + agent_soul` (role note omitted when the agent has no soul).
- `all_flavours()` walks subdirectories of the flavours root; a flavour = a subdir containing `flavour.yaml`. Name from `flavour.yaml`'s `name:` else the folder name.
- Windows: `uv run pytest …`, `uv run mypy app`. Known pre-existing failures: `test_launch_sync` (revert `.vscode/launch.json`), Pilot timing flakes — pass standalone.
- Commits: conventional prefix + `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Phase A — Folder restructure + discovery + `persona` field (one commit)

**Files:** move `app/flavours/{chat,research,safe}.yaml` → `app/flavours/{chat,research,safe}/flavour.yaml` (git mv); modify `app/core/flavours.py` (`FlavourManifest.persona`, `load_flavour` reads sibling `persona.md`), `app/core/agent_profiles.py` (`all_flavours` walks subdirs); adapt `tests/test_flavours.py`, `tests/test_init.py`. Test: `tests/test_flavours.py`, `tests/test_flavour_persona.py` (new).

**Interfaces:**
- Produces: `FlavourManifest.persona: str` (default `""`); `all_flavours()` resolves flavours from `<layer-flavours-root>/<name>/flavour.yaml`, loading `<name>/persona.md` into `.persona`.

- [ ] **Step 1 — failing test** (`tests/test_flavour_persona.py`):
```python
def test_manifest_has_empty_persona_by_default(tmp_path):
    from app.core.flavours import load_flavour
    d = tmp_path / "x"; d.mkdir()
    (d / "flavour.yaml").write_text("name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n", encoding="utf-8")
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == ""

def test_manifest_loads_sibling_persona_md(tmp_path):
    from app.core.flavours import load_flavour
    d = tmp_path / "x"; d.mkdir()
    (d / "flavour.yaml").write_text("name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n", encoding="utf-8")
    (d / "persona.md").write_text("You are a terse robot.\n", encoding="utf-8")
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == "You are a terse robot."

def test_bundled_flavours_resolve_from_folders(monkeypatch, tmp_path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    from app.core.agent_profiles import all_flavours
    assert {f.name for f in all_flavours()} >= {"chat", "research", "safe"}
```
- [ ] **Step 2 — run, expect FAIL** (`persona` attr missing; flat-yaml discovery finds nothing after the move).
- [ ] **Step 3 — implement:**
  - `git mv` each `app/flavours/<name>.yaml` → `app/flavours/<name>/flavour.yaml`.
  - `FlavourManifest`: add `persona: str = ""` (after `shared_policies`).
  - `load_flavour(path, *, source_layer=None)`: after building the manifest from `flavour.yaml`, read `path.parent / "persona.md"` if it exists (`utf-8`, `.strip()`) and set `persona`; wrap in try/except → `""`. `name` defaults to `path.parent.name` (the folder) when the yaml omits `name:` (was `path.stem`).
  - `all_flavours()` (agent_profiles.py): replace the `root.glob("*.yaml")` loop with: for each subdir `d` in `sorted(root.iterdir())` where `d.is_dir() and (d / "flavour.yaml").is_file()`, `load_flavour(d / "flavour.yaml", source_layer=layer)`; first-name-wins as today.
  - Adapt `tests/test_flavours.py`/`tests/test_init.py` to the folder layout (they use `all_flavours`/`list_flavour_names`, so most pass; fix any that construct a flat flavour file — point them at `<dir>/flavour.yaml`).
- [ ] **Step 4 — run** `uv run pytest tests/test_flavour_persona.py tests/test_flavours.py tests/test_init.py tests/test_config_layers.py -v` → PASS; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `refactor(flavours): folder-per-flavour layout + persona.md loading`.

---

### Phase B — Injection + bundled personas (one commit)

**Files:** modify `app/graph/nodes.py` (`make_agent_node` soul composition); create `app/flavours/{chat,research,safe}/persona.md`; docs `CLAUDE.md`. Test: `tests/test_flavour_persona.py` (append), `tests/test_nodes.py`.

**Interfaces:**
- Consumes: Phase A `FlavourManifest.persona`, `flavour_runtime.active_flavour`.
- Produces: `make_agent_node`'s system prompt uses `flavour.persona` (dominant) + agent-soul role note when a flavour-with-persona is active AND `cfg.get("flavour")`; the agent's own soul otherwise.

- [ ] **Step 1 — failing tests** (append to `tests/test_flavour_persona.py`): drive `make_agent_node`'s prompt assembly (follow how `tests/test_nodes.py` invokes the node / inspects the system prompt). Assert:
  1. with `research` active + a config carrying `flavour="research"`, the system prompt contains research's persona text AND "Your role in this research workspace:" followed by the agent's soul.
  2. no active flavour → the prompt's soul is the agent's own (no "Your role in this" line).
  3. a config WITHOUT `flavour` (subagent) while `research` is active → the agent's own soul, NOT the flavour persona.
  (If invoking the full node is heavy, extract the soul-composition into a small pure helper `compose_soul(agent_soul, flavour, has_flavour_ctx) -> str` in nodes.py and unit-test that directly — cleaner and still covers the logic. Prefer this.)
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** add `compose_soul(agent_soul: str, flavour, has_flavour_ctx: bool) -> str` in nodes.py: if `flavour and flavour.persona and has_flavour_ctx`: return `flavour.persona.strip() + (f"\n\nYour role in this {flavour.name} workspace: {agent_soul.strip()}" if agent_soul.strip() else "")`; else return `agent_soul`. In `make_agent_node`, replace the `soul = agent_cfg.get("soul_prompt","")` usage feeding `BASE_SYSTEM.format(soul_prompt=...)` with `soul = compose_soul(agent_cfg.get("soul_prompt",""), active_flavour(), bool(cfg.get("flavour")))` (function-local `from app.core.flavour_runtime import active_flavour`). Write the 3 `persona.md` files (the spec's wording, tightened). CLAUDE.md: extend the Flavours section — each flavour may carry a `persona.md` that becomes the dominant voice for its agents (composition B), subagents excepted.
- [ ] **Step 4 — run** `uv run pytest tests/test_flavour_persona.py tests/test_nodes.py tests/test_flavours.py -v`; `uv run mypy app` clean. Wheel check: `uv build --wheel` then confirm `app/flavours/chat/persona.md` + `app/flavours/chat/flavour.yaml` are in the wheel (`python -c "import zipfile,glob; print([n for n in zipfile.ZipFile(glob.glob('dist/*.whl')[0]).namelist() if 'flavours' in n])"`); `rm -rf dist/`.
- [ ] **Step 5 — commit:** `feat(flavours): flavour persona as the dominant agent voice + bundled personas`.

### Phase C — full verification (fold into B or a small commit)
- [ ] `uv run pytest -q` green apart from known pre-existing (`test_launch_sync`; revert `.vscode/launch.json`); regen any legitimately-changed snapshot. Confirm the flavour-picker still renders (personas don't affect it). Commit if anything beyond B changed.
