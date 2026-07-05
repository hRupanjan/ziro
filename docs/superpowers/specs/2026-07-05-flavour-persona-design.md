# Flavour Shared Persona

**Date:** 2026-07-05
**Status:** Approved design, fast-mode
**Branch:** `feature/chat-experience-n2`
**Context:** Third and final flavour spec (after the core). Adds the shared
behavioural voice that makes in-flavour agent-switching feel coherent, not just
safe.

## Problem & Goal

The flavour core made agent-switching inside a flavour *safe* (shared memory,
shared policies) but agents still *sound* different — each keeps its own
`soul_prompt`. Goal: a **flavour-level persona** that becomes the dominant voice
for every member agent, so switching agents under one flavour feels seamless.
Agents in a flavour then differ only in **tools and role**, not tone.

Decisions locked (from design):
- **Composition B — dominant voice + light role:** the flavour persona is the
  authoritative voice; the agent's own soul is kept as a subordinate role note.
- **Folder per flavour:** `app/flavours/<name>/` holds `flavour.yaml` + `persona.md`.
- **Subagents keep their own souls** (persona applies to top-level turns only).
- **Three bundled personas** ship (chat/research/safe).
- Optional + backward-compatible: no `persona.md` → the agent's own soul, exactly
  as today.

## Non-Goals

- Per-agent persona overrides within a flavour (the flavour voice is uniform by
  design — that's the point).
- Changing memory/policy scoping (the core already did that).
- Applying the persona to subagents (`scout`/`reflector` keep their specialized
  souls — replacing them would break their function).

## Architecture

### 1. Storage — folder per flavour

Restructure the bundled flavours from flat files to folders (mirrors
`app/agents/<id>/`):

```
app/flavours/
  chat/    flavour.yaml   persona.md
  research/ flavour.yaml  persona.md
  safe/    flavour.yaml   persona.md
```

`flavour.yaml` is the existing manifest content; `persona.md` is the flavour's
voice (markdown prose). Project/user layers use the same convention
(`.ziro/flavours/<name>/`).

### 2. Discovery + manifest field

- `FlavourManifest` gains `persona: str = ""`.
- `_flavours_root(layer)` unchanged (returns the flavours dir; bundled →
  `BUNDLED_FLAVOURS_DIR`).
- `all_flavours()` now walks the **subdirectories** of the flavours root: each
  subdir `d` containing `d/flavour.yaml` is a flavour; `load_flavour(d/flavour.yaml)`
  reads the manifest AND `d/persona.md` (if present) into `manifest.persona`.
  Name falls back to the folder name when `flavour.yaml` omits `name:`.
- `get_flavour`/`list_flavour_names`/`flavour_agents` unchanged (they call
  `all_flavours`).
- `load_flavour(path)`: after parsing `flavour.yaml`, read `path.parent /
  "persona.md"` if it exists (`utf-8`, stripped) into `persona`; missing →
  `""`. Never raises (mirrors the manifest parse's tolerance).

### 3. Injection — `make_agent_node`

At the soul-assembly point ([nodes.py:167-174](app/graph/nodes.py#L167)):

```python
agent_cfg = profile.load_agent_config()
soul = agent_cfg.get("soul_prompt", "")
from app.core.flavour_runtime import active_flavour
fl = active_flavour()
if fl and fl.persona and cfg.get("flavour"):   # top-level turns only (subagents: no flavour in cfg)
    role = f"\n\nYour role in this {fl.name} workspace: {soul}" if soul else ""
    soul = fl.persona.strip() + role
```

Then `BASE_SYSTEM.format(soul_prompt=soul.strip(), ...)` as today. So the flavour
persona leads (authoritative voice) and the agent soul follows as a role note.
When the flavour has no persona, or the turn is a subagent (no `flavour` in the
config), `soul` is the agent's own — byte-identical to today.

### 4. Bundled personas (`persona.md`, light)

- **chat** — "You are a warm, concise everyday assistant. Plain language, no
  jargon, get to the point, friendly but not chatty."
- **research** — "You are a rigorous research assistant. Be precise, cite sources
  when you have them, and clearly separate established fact from inference or
  speculation. Prefer concrete detail over hedging."
- **safe** — "You are a careful, privacy-first assistant. Be measured, flag
  uncertainty explicitly, avoid overclaiming, and handle personal or sensitive
  data conservatively."

(Final wording refined in the plan; kept short.)

## Testing

- `load_flavour` reads a sibling `persona.md` into `.persona`; absent → `""`;
  the folder-based `all_flavours()` finds chat/research/safe with their personas.
- `make_agent_node`: with `research` active + `flavour` in the config, the
  system prompt's soul section leads with research's persona and includes "Your
  role in this research workspace: <agent soul>"; with no active flavour /
  no persona, the soul is the agent's own; a subagent config (no `flavour`) keeps
  its own soul even while a flavour-with-persona is active.
- Backward-compat: a flavour folder without `persona.md` behaves like today.
- Packaging: the built wheel ships `app/flavours/<name>/persona.md` and
  `flavour.yaml`.
- Existing flavour tests (`test_flavours.py`, `test_init.py`) adapt to the folder
  layout; full sweep + `mypy app` green.

## Phases

- **Phase A — folder restructure + discovery + persona field:** move the 3
  flavours into folders (`flavour.yaml`, no `persona.md` yet), add
  `FlavourManifest.persona`, rewrite `all_flavours` to walk subdirs + load
  `persona.md` when present, adapt existing tests. Ships the storage + loading
  with no behaviour change (personas still empty → identical to today).
- **Phase B — injection + bundled personas:** the `make_agent_node` composition
  + the 3 `persona.md` files + tests + the wheel-packaging check + docs.
