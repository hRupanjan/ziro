# Flavours — Preset Capability Bundles Plan

> **⚠ Replan 2026-07-03 — rescoped.** Full audit:
> [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md)
> (crevice C9). Corrections that override this document:
> 1. **`model:` is currently dead** — `apply_flavour` never applies it
>    (`rebuild_for_agent` takes the model from the *agent's* meta,
>    `session.py:164`). Apply chain becomes: agent swap →
>    `rebuild_for_model` / `rebuild_for_effort` when the manifest sets them.
> 2. **Manifest gains `provider:` + `reasoning_effort:`** (post-plan
>    `meta.yaml`/`AgentProfile` fields this plan predates).
> 3. **`/flavour use` semantics**: `rebuild_for_agent` starts a FRESH thread and
>    tears down/reconnects MCP (`session.py:158-179`). Document this in the
>    command help (or add a thread-preserving option) — it is not a light
>    preset swap.
> 4. **F22 OWNS the flavour surface**: session API is `use_flavour` /
>    `list_flavours` / `active_flavour` and the `/flavour` command registration
>    lives here. Plan 23's divergent `_flavour` handler is dropped; F23 only
>    reads `active_flavour`.
> 5. Hard-gated on F19b (layer chain + `init` scaffolding) and F21 (manager) —
>    neither exists yet; the `[PROJECT_ROOT]` shim is dev-only.

> Plan **22** · Track **H** · **Wave 7** · Hard deps:
> [`21-capability-registry`](.) (the `CapabilityManager`), [`19-installable-package.md`](19-installable-package.md)
> (the layered config resolver + `ziro init`) · Soft deps:
> [F14 commands](.) (the `/flavour` slash-command surface),
> [F20 SDK](.) (`Ziro(flavour=...)`) · Size: **M**.
> New track **H — Embeddability & Extensibility**. A flavour is a *capability preset
> bundle*: a named manifest of agents + enabled capabilities + policy overrides,
> scaffoldable (`init --flavour`) and runtime-switchable (`/flavour use`). It adds a
> new manifest type **above** the graph — no `build_graph`, `AgentState`, or TUI
> topology change. Full design:
> [`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md)
> (§6 Flavours, §5 the manager surface it calls, §4 the SDK entry, §8/§10/§11).

## Context

Ziro today has **no preset-bundle concept**. A "configuration" is whatever the
F19 layer chain resolves for a single named agent — there is no object that says
"give me research mode: the researcher persona, webfetch + shell on, lighter
guardrails." A user gets close to that only by hand-editing per-agent policy YAMLs
across layers and remembering which agent to pass with `--agent`.

Three real facts make a flavour a thin layer on top of existing machinery, not a
new subsystem:

1. **Agents already resolve through a layer chain (F19).** After F19,
   [`app/core/agent_profiles.py`](../../app/core/agent_profiles.py) walks
   `resolve_config_layers()` to find each agent folder, with most-specific winning
   on `agent_id` (`all_agent_profiles`, layer-walking `_resolve`, layered
   `MANIFEST` default-agent pointer). A `FlavourManifest` loader is the *same walk*
   over `<layer>/flavours/<name>.yaml`. **Today** (pre-F19) the resolver is still
   two-level —
   [`agent_profiles.py:88-94`](../../app/core/agent_profiles.py) `_resolve` is
   `config_dir / filename` else `Path(filename)`, and `MANIFEST = AGENTS_DIR /
   "registry.yaml"` ([`agent_profiles.py:55`](../../app/core/agent_profiles.py))
   reads the bundled manifest. F22 builds on F19's layered form of these and never
   re-derives the walk.

2. **Capabilities already have a uniform add/status surface (F21).** Selecting a
   flavour does not flip policy files itself; it calls
   `CapabilityManager.add(id, mode=...)` and `CapabilityManager.status()`
   (design §5.3) per listed capability id. The four real capability ids are
   `voice-local`, `guardrails-local`, `shell`, `webfetch` (design §5.4). The
   policy overrides a flavour declares land through the same per-file project-layer
   write the manager and a hand-editing user both use (F19 "Project override of a
   single policy").

3. **Runtime agent swap already exists (F14).** A flavour switch is "swap the active
   agent, then ensure its capabilities". The swap reuses
   [`ChatSession.rebuild_for_agent`](../../app/commands/session.py) verbatim — the
   same path [`/agent`](../../app/commands/builtins.py) drives
   (`session.pending_coro = session.rebuild_for_agent(arg)`). `/flavour use` is a
   new command in the existing F14 registry
   ([`app/commands/registry.py`](../../app/commands/registry.py)).

The real bundled agents F22 references are `default` and `researcher` (plus
`researcher_docker`, `life_coach`) under
[`app/agents/`](../../app/agents/) — each a self-contained folder with the full
split policy set
([`app/agents/researcher/`](../../app/agents/researcher/) ships
`guardrails_policy.yaml`, `shell_policy.yaml`, `webfetch_policy.yaml`,
`voice_policy.yaml`, …). Flavours reference these by id; they do **not** invent new
agents (coder/voice-assistant reuse existing personas — see the "agent id" note in
File-level changes).

### Locked decisions (inherited from the design spec, do not relitigate)

| # | Decision | Choice |
|---|---|---|
| 1 | Flavour model | A **named manifest** of agents + capability ids + policy overrides + default model. Not a new runtime; it drives existing seams. |
| 2 | Storage + resolution | `<layer>/flavours/<name>.yaml`, resolved through the **F19 layer chain**, most-specific wins — identical to how agents resolve. |
| 3 | Capability application | A flavour **never** flips a policy directly; it calls `CapabilityManager.add(id)` per listed capability (`mode="auto"` in a venv, `"guided"` when locked). Unavailable capability → guided steps, **no hard-fail**. |
| 4 | Agent swap | Selecting a flavour sets the active profile to its `default_agent` and rebuilds via `ChatSession.rebuild_for_agent` (the F14 path). |
| 5 | Scaffold | `ziro init --flavour <name>` seeds `./.ziro/` from F19's `init_project`, then runs a managed `add` per capability. |

## Key abstractions

Three pieces, all additive; none touches the graph.

### 1. `FlavourManifest` dataclass — the bundle descriptor

A frozen dataclass mirroring the spec §6.1 manifest, loaded from a YAML file:

```python
@dataclass(frozen=True)
class FlavourManifest:
    name: str
    description: str
    default_agent: str                       # an existing agent id (e.g. "researcher")
    agents: tuple[str, ...] = ()             # agent ids the flavour includes/expects
    capabilities: tuple[str, ...] = ()       # capability ids: voice-local/guardrails-local/shell/webfetch
    policies: dict[str, dict] = field(default_factory=dict)  # "<agent>/<file>.yaml" -> {key: value}
    model: str | None = None                 # optional default OpenRouter model id
    source_layer: Path | None = None         # which layer this manifest was read from (for collision annotation)
```

It carries **no behavior** beyond parsing — exactly like `AgentProfile` carries
config-resolution, not agent logic. `policies` keys are `"<agent_id>/<policy_file>"`
(e.g. `"researcher/guardrails_policy.yaml"`) so an override targets the right
agent's file in the project layer.

### 2. The layered flavour resolver — mirror the agent resolver

Three functions added to
[`app/core/agent_profiles.py`](../../app/core/agent_profiles.py), shaped exactly
like `all_agent_profiles` / `get_agent_profile`:

```
all_flavours()            walk resolve_config_layers(); each layer's flavours/*.yaml;
                          most-specific <name> shadows lower layers (de-dupe on name)
get_flavour(name)         first hit by name across the chain; raises if unknown
list_flavour_names()      sorted names for /flavour list and the picker
```

The bundled flavours ship in `<bundled>/flavours/*.yaml` (the last layer in the
chain), so they are always resolvable; a project `./.ziro/flavours/research.yaml`
*shadows* the bundled `research`, a project `flavours/myflavour.yaml` *adds* one —
identical semantics to the agent-folder merge (F19 "Discovery becomes a merged,
layered view").

### 3. The apply-flavour operation — swap + ensure + override

A single function (`apply_flavour`) that is the heart of selection and the only new
control flow. Given a resolved `FlavourManifest`, a `ChatSession`, and a
`CapabilityManager`, it:

1. **applies policy overrides** — for each `"<agent>/<file>"` entry, write the
   override into the project layer (reuse the manager's `_apply_policy` /
   the same per-file project-layer write F19 enables) **before** the rebuild, so the
   rebuilt graph reads the overridden file.
2. **ensures capabilities** — `manager.add(cap_id, mode=...)` for each listed
   capability; collect each `AddResult` (guided steps surface, never raise).
3. **swaps the agent** — `await session.rebuild_for_agent(manifest.default_agent)`
   (the F14 rebuild), which re-reads policies + re-binds tools + rebuilds the graph.

`apply_flavour` returns a small `ApplyFlavourResult` (the manifest, the per-capability
`AddResult` list, and any unavailable-capability notices) so the CLI/TUI can render
"applied research; voice-local pending — run `pip install …`".

## Architecture

```
   ziro --flavour research        Ziro(flavour="research")        /flavour use research
   (CLI, F19 main_cli router)          (SDK, F20 facade)                    (F14 command, runtime)
            │                                   │                                    │
            └───────────────────────────────────┴────────────────────────────────────┘
                                                ▼
                            ┌──────────────────────────────────────────────┐
                            │  get_flavour(name)  (agent_profiles.py)       │
                            │   walk resolve_config_layers() [F19]          │
                            │   flavours/<name>.yaml, most-specific wins     │
                            └──────────────────────────────────────────────┘
                                                │  FlavourManifest
                ┌───────────────────────────────┼────────────────────────────────┐
                ▼                                ▼                                ▼
        policies{<agent>/<file>}          capabilities[...]                default_agent
        write project-layer override      manager.add(id, mode)            rebuild_for_agent(id)  [F14]
        (F19 per-file override)           (F21 CapabilityManager §5.3)     → new profile/llm/registry/graph
                │                                │                                │
                └────────────────────────────────┴────────────────────────────────┘
                                                ▼
                          UNCHANGED downstream: AgentProfile.load_*  ·  build_local_registry
                          ·  build_graph  ·  TurnRunner  ·  TUI widgets
```

A flavour is purely **upstream** of the graph: it writes a policy file (which the
existing loaders already read), calls the manager (F21), and triggers the existing
rebuild (F14). No new node, no `AgentState` field, no new loader contract.

## File-level changes

```
flavours/minimal.yaml          # NEW — bundled manifest: text core only
flavours/research.yaml         # NEW — researcher + webfetch + shell, lighter guardrails
flavours/coder.yaml            # NEW — researcher persona + shell + webfetch, coder framing
flavours/voice-assistant.yaml  # NEW — default agent + voice-local
flavours/guarded.yaml          # NEW — default agent + guardrails-local on
app/core/flavours.py           # NEW — FlavourManifest dataclass + load_flavour(path)
app/core/agent_profiles.py     # CHANGED — all_flavours / get_flavour / list_flavour_names (layered)
app/core/flavour_apply.py      # NEW — apply_flavour() + ApplyFlavourResult
app/cli/init.py                # CHANGED (F19 file) — add --flavour: seed + managed add per capability
app/commands/builtins.py       # CHANGED — _flavour handler + register /flavour
app/commands/session.py        # CHANGED — pending ApplyFlavourResult plumbing (no rebuild dup)
pyproject.toml                 # CHANGED — force-include the bundled flavours/ in the wheel
tests/test_flavours.py         # NEW — layered resolution, apply (manager mocked), init --flavour
```

> **Agent-id note (no invented agents).** The spec's prose mentions "a coder
> persona" / "a concise persona". To honour "no placeholders / invented names",
> the five bundled flavours reference **only real agent ids** that ship today:
> `coder` and `research` both use `default_agent: researcher` (the shell+webfetch
> aide); `voice-assistant` and `guarded` use `default_agent: default`. A flavour
> *expresses* its framing through its `policies` overrides and capability set, not
> through a yet-unbuilt persona. If a dedicated `coder`/`voice` agent folder is
> added later, only the `default_agent:` line in the manifest changes — the loader
> and apply path are unaffected. **Divergence from the spec flagged in the closing
> report.**

### `flavours/minimal.yaml` (new)

```yaml
# Text core only — no optional capabilities, the default generalist agent.
name: minimal
description: Plain text agent — no shell, voice, web fetch, or local guardrails.
default_agent: default
agents: [default]
capabilities: []          # nothing to enable; base install is enough
policies: {}
model: null
```

### `flavours/research.yaml` (new)

```yaml
# Factual research aide — web fetch + shell, lighter guardrails.
name: research
description: Factual research aide — web fetch + shell on, lighter guardrails.
default_agent: researcher
agents: [researcher]
capabilities: [webfetch, shell]
policies:
  researcher/guardrails_policy.yaml:
    enabled: false
model: null
```

### `flavours/coder.yaml` (new)

```yaml
# Coding aide — shell + web fetch on, guardrails relaxed for code/diagnostics.
name: coder
description: Coding aide — shell + web fetch for build/run/inspect loops.
default_agent: researcher          # the shell+webfetch-capable bundled agent
agents: [researcher]
capabilities: [shell, webfetch]
policies:
  researcher/guardrails_policy.yaml:
    enabled: false
  researcher/shell_policy.yaml:
    enabled: true
    mode: host
model: null
```

### `flavours/voice-assistant.yaml` (new)

```yaml
# Push-to-talk assistant — local STT/TTS on, concise default persona.
name: voice-assistant
description: Push-to-talk voice assistant — local STT/TTS enabled.
default_agent: default
agents: [default]
capabilities: [voice-local]
policies:
  default/voice_policy.yaml:
    enabled: true
model: null
```

### `flavours/guarded.yaml` (new)

```yaml
# Safety-first — Presidio PII + Llama-Guard input/output guards on.
name: guarded
description: Safety-first — local PII + Llama-Guard guardrails enabled.
default_agent: default
agents: [default]
capabilities: [guardrails-local]
policies:
  default/guardrails_policy.yaml:
    enabled: true
model: null
```

### `app/core/flavours.py` (new) — the dataclass + a single-file loader

Mirrors `app/core/agent_md.py`'s shape (stdlib + `yaml`, degrade-don't-raise on a
malformed file). Pure parse; no layer walk here (that lives in `agent_profiles.py`,
exactly as `_load_profile_dir` is the builder and `all_agent_profiles` the walker).

```python
"""FlavourManifest — a preset capability bundle (agents + capabilities + policies).

A flavour is parsed from a single ``flavours/<name>.yaml`` file. The layer walk that
picks WHICH file lives in ``agent_profiles.py`` (``all_flavours`` / ``get_flavour``),
mirroring ``_load_profile_dir`` (builder) vs ``all_agent_profiles`` (walker).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class FlavourManifest:
    name: str
    description: str
    default_agent: str
    agents: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    policies: dict[str, dict] = field(default_factory=dict)
    model: str | None = None
    source_layer: Path | None = None  # the layer dir this file was read from

    def flavour_id(self) -> str:
        return self.name


def load_flavour(path: Path, *, source_layer: Path | None = None) -> FlavourManifest:
    """Parse a single flavour YAML. The ``name`` defaults to the file stem so a
    manifest that omits it (or is malformed) still resolves by filename."""
    data: dict = {}
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    name = str(data.get("name") or path.stem)
    return FlavourManifest(
        name=name,
        description=str(data.get("description", "")),
        default_agent=str(data.get("default_agent") or "default"),
        agents=tuple(data.get("agents", []) or ()),
        capabilities=tuple(data.get("capabilities", []) or ()),
        policies=dict(data.get("policies", {}) or {}),
        model=(data.get("model") or None),
        source_layer=source_layer,
    )
```

### `app/core/agent_profiles.py` (changed) — the layered flavour resolver

Added alongside the existing agent enumerators, using F19's
`resolve_config_layers()` (the same source `all_agent_profiles` uses after F19).
The pattern matches `all_agent_profiles` / `get_agent_profile` exactly: enumerate
across layers, most-specific (first) wins on `name`, `get_*` raises a
`Available: …` error on a miss.

```python
from app.core.flavours import FlavourManifest, load_flavour
from app.core.paths import resolve_config_layers, PROJECT_ROOT  # F19


def _flavours_root(layer: Path) -> Path:
    """The flavours dir for one config layer. The bundled-defaults layer is the
    package/repo root, where the flavours/ tree is force-included into the wheel;
    user/project layers keep flavours under <layer>/flavours/."""
    return layer / "flavours"


def all_flavours() -> list[FlavourManifest]:
    """Every flavour across all layers; a higher layer's <name> shadows a lower one.
    Mirrors all_agent_profiles(): walk resolve_config_layers(), first hit wins."""
    seen: dict[str, FlavourManifest] = {}
    for layer in resolve_config_layers():
        root = _flavours_root(layer)
        if not root.is_dir():
            continue
        for child in sorted(root.glob("*.yaml")):
            man = load_flavour(child, source_layer=layer)
            if man.name not in seen:        # first (most-specific) wins
                seen[man.name] = man
    return list(seen.values())


def get_flavour(name: str) -> FlavourManifest:
    """Resolve a flavour by name across the layer chain. Raises if unknown —
    mirrors get_agent_profile's error shape."""
    for man in all_flavours():
        if man.name == name:
            return man
    available = ", ".join(m.name for m in all_flavours()) or "(none)"
    raise ValueError(f"Unknown flavour '{name}'. Available: {available}")


def list_flavour_names() -> list[str]:
    return sorted(m.name for m in all_flavours())
```

> Pre-F19, `resolve_config_layers` does not exist yet. F22 is gated on F19 (hard
> dep); the loader imports `resolve_config_layers` from
> [`app/core/paths.py`](../../app/core/paths.py) and does **not** redefine it. If
> F22 lands before F19 in a branch, the temporary shim is
> `resolve_config_layers = lambda: [PROJECT_ROOT]` — but the plan assumes F19 first
> (per the Track-H sequencing, design §8).

### `app/core/flavour_apply.py` (new) — swap + ensure + override

The one new control-flow unit. It does not duplicate `rebuild_for_agent`; it calls
it. The `CapabilityManager` and its `add`/`status` API come from **F21**
(design §5.3) — referenced, not redefined. Policy overrides are written into the
project layer via the same `_apply_policy` the manager exposes (design §5.3), so
flavour overrides and a hand-edit produce the identical file.

```python
"""apply_flavour — set the active agent + ensure capabilities + apply policy overrides.

Pure orchestration over three existing seams:
  - F14  ChatSession.rebuild_for_agent  (the agent swap)
  - F21  CapabilityManager.add / .status (capability ensure, guided fallback)
  - F19  project-layer per-file policy override (the manager's _apply_policy)
No graph or AgentState change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from app.core.flavours import FlavourManifest

if TYPE_CHECKING:
    from app.capabilities.manager import AddResult, CapabilityManager  # F21
    from app.commands.session import ChatSession


@dataclass
class ApplyFlavourResult:
    flavour: FlavourManifest
    capability_results: list["AddResult"] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)   # capability ids not yet ready (guided)
    notices: list[str] = field(default_factory=list)


async def apply_flavour(
    manifest: FlavourManifest,
    session: "ChatSession",
    manager: "CapabilityManager",
    *,
    mode: Literal["auto", "guided"] = "auto",
) -> ApplyFlavourResult:
    """Apply a flavour to a live session. Capability gaps surface as guided steps;
    an unavailable capability NEVER hard-fails the switch."""
    result = ApplyFlavourResult(flavour=manifest)

    # 1) policy overrides into the project layer BEFORE the rebuild reads them.
    for target, patch in manifest.policies.items():
        agent_id, _, policy_file = target.partition("/")
        for key, value in patch.items():
            # The manager owns the project-layer read-modify-write (F19 + F21 §5.3).
            manager.apply_policy_override(agent_id, policy_file, key, value)

    # 2) ensure each capability via the F21 manager (auto in a venv, else guided).
    for cap_id in manifest.capabilities:
        try:
            add = manager.add(cap_id, mode=mode)
        except KeyError:
            result.notices.append(f"Unknown capability '{cap_id}' (skipped).")
            continue
        result.capability_results.append(add)
        if not add.state.ready:           # CapabilityState.ready (deps & models & enabled)
            result.pending.append(cap_id)

    # 3) swap the agent — reuse the F14 rebuild (re-reads the overridden policies).
    await session.rebuild_for_agent(manifest.default_agent)
    return result
```

> `manager.apply_policy_override(...)` is the public wrapper over the manager's
> internal `_apply_policy` (design §5.3 `_apply_policy(patch, on=...)`). F21 owns
> exposing it; F22 references it. If F21 keeps `_apply_policy` private, `apply_flavour`
> constructs a `PolicyPatch` (design §5.1) and calls the manager's documented entry
> instead — a one-line adapter, decided at integration with F21.

### `app/cli/init.py` (changed) — `ziro init --flavour <name>`

F19 creates `init.py` with `init_project(target, *, agent_id, force)` (the file does
**not** exist in the tree today; this changeset extends F19's version, keeping its
factored shape per F19's "Keep `init_project` factored so a `flavour=` parameter
slots in"). F22 adds a `flavour` parameter and a `--flavour` flag: seed the project
from the flavour's `default_agent` (instead of the bare `default`), write the
flavour's policy overrides into the scaffolded agent folder, and run a managed
`add` per listed capability.

```python
# additive to F19's init.py — signature gains `flavour`
from app.core.agent_profiles import get_flavour                 # F22
from app.core.flavours import FlavourManifest                   # F22


def init_project(
    target: Path,
    *,
    agent_id: str = "assistant",
    flavour: str | None = None,          # F22: seed from a flavour manifest
    force: bool = False,
) -> Path:
    man: FlavourManifest | None = get_flavour(flavour) if flavour else None
    seed_agent = man.default_agent if man else agent_id        # which bundled agent to copy
    root = _scaffold_tree(target, force=force)                  # F19's existing tree scaffold

    # Seed the starter agent from the flavour's default_agent (else the bundled default).
    src = BUNDLED_AGENTS_DIR / seed_agent
    if not src.is_dir():                                        # flavour names a real agent id
        src = BUNDLED_AGENTS_DIR / "default"
    dst = root / "agents" / seed_agent
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.glob("*.yaml"):
        shutil.copy(f, dst / f.name)
    _write_registry(root / "agents" / "registry.yaml", seed_agent)  # default = flavour's agent

    # F22: write the flavour's policy overrides into the scaffolded project layer.
    if man is not None:
        for tgt, patch in man.policies.items():
            a_id, _, policy_file = tgt.partition("/")
            _merge_policy_yaml(root / "agents" / a_id / policy_file, patch)
    return root


def main() -> None:
    p = argparse.ArgumentParser(description="Scaffold a project-local .ziro/")
    p.add_argument("--agent", default="assistant", help="Starter agent id.")
    p.add_argument("--flavour", default=None, help="Seed from a bundled/project flavour.")
    p.add_argument("--force", action="store_true", help="Overwrite an existing .ziro/.")
    args = p.parse_args()
    root = init_project(Path.cwd(), agent_id=args.agent, flavour=args.flavour, force=args.force)

    # F22: run a managed capability add for each capability the flavour lists.
    if args.flavour:
        from app.capabilities.manager import build_capability_manager  # F21
        man = get_flavour(args.flavour)
        manager = build_capability_manager()                            # F21 ctor (project layer)
        for cap_id in man.capabilities:
            add = manager.add(cap_id, mode="auto")                      # auto; guided fallback inside
            if not add.state.ready:
                print(f"  capability '{cap_id}': pending — {add.guided_hint()}")
    print(f"Initialized {root}. Run `ziro --user you` in this directory.")
```

> `build_capability_manager()` / `AddResult.guided_hint()` are F21's surface
> (design §5.3 — `AddResult(cap.id, state, steps, env)`; the guided command lives in
> `steps`/`env`). F22 references the public constructor + result; it does not build
> the manager. The exact accessor name (`guided_hint` vs reading `add.steps`) is
> settled at the F21 integration point.

### `app/commands/builtins.py` (changed) — the `/flavour` command

A new handler beside [`_agent`](../../app/commands/builtins.py). It follows `_agent`
exactly: bare `/flavour` (or `/flavour list`) lists; `/flavour use <name>` queues
the apply on `session.pending_coro` (rebuilds are async — the existing loop already
awaits `pending_coro`). Because `apply_flavour` ends in `rebuild_for_agent`, the
loop's existing post-`pending_coro` handling needs no change.

```python
from app.core.agent_profiles import all_flavours, get_flavour      # F22


def _flavour(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/flavour [list] | /flavour use <name>: list or apply a preset capability bundle."""
    sub, _, rest = arg.partition(" ")
    sub = sub.strip().lower()
    if not sub or sub == "list":
        console.print("[bold]Flavours:[/bold]")
        for man in all_flavours():
            layer = man.source_layer.name if man.source_layer else "?"
            console.print(f"  [cyan]{man.name}[/cyan] — {man.description} [dim]({layer})[/dim]")
        return CommandResult()
    if sub == "use":
        name = rest.strip()
        if not name:
            console.print("[yellow]Usage: /flavour use <name>[/yellow]")
            return CommandResult()
        try:
            man = get_flavour(name)                  # raises on unknown
        except ValueError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
            return CommandResult()
        session.pending_coro = session.apply_flavour(man)   # async; loop awaits it
        console.print(f"[green]Applying flavour '{name}' (agent → {man.default_agent})…[/green]")
        return CommandResult()
    console.print("[yellow]Usage: /flavour [list] | /flavour use <name>[/yellow]")
    return CommandResult()


# in register_builtins(registry):
    registry.register(
        Command("flavour", "List or apply a preset capability bundle.", _flavour,
                usage="/flavour [list|use <name>]")
    )
```

`chat_once` recognizes `/flavour` through the same shared registry
([`registry.py`](../../app/commands/registry.py) `dispatch`), with `use` running the
manager in `auto` mode and printing the `ApplyFlavourResult` (non-interactive: never
prompts, mirroring the spec §7.1 note for `/capability`).

### `app/commands/session.py` (changed) — `apply_flavour` on the session

`ChatSession` gains a thin async method so the command can queue one awaitable on
`pending_coro` (the loop already awaits it, like `/agent`). It owns building the
`CapabilityManager` from the session's live profile/registry (the
`CapabilityContext` of design §5.5) and delegating to `flavour_apply.apply_flavour`.
It does **not** re-implement the rebuild — `apply_flavour` calls
`self.rebuild_for_agent`.

```python
    # in ChatSession
    async def apply_flavour(self, manifest: "FlavourManifest") -> None:
        """/flavour use <name>: apply a flavour to this live session.

        Builds a CapabilityManager bound to the current session (F21 §5.5 context),
        applies policy overrides + ensures capabilities, then swaps the agent via
        rebuild_for_agent (the same path /agent uses)."""
        from app.capabilities.manager import build_capability_manager  # F21
        from app.core.flavour_apply import apply_flavour

        manager = build_capability_manager(
            registry=self.tool_registry, profile=self.profile,        # F21 CapabilityContext
        )
        self._last_flavour = await apply_flavour(manifest, self, manager, mode="auto")
```

A new field `_last_flavour: ApplyFlavourResult | None = None` (alongside
`voice_session`) lets the loop print pending-capability notices after the rebuild.
This is the only `session.py` addition — no change to `rebuild_for_agent`,
`rebuild_for_model`, `switch_thread`, or `clear_thread`.

### `pyproject.toml` (changed) — ship the bundled flavours in the wheel

F19 reserves the `force-include` slot
([`19-installable-package.md` pyproject note](19-installable-package.md): "F22
adds: `\"flavours\" = \"flavours\"`"). F22 lands that line so bundled flavour
manifests survive the build and form the always-present bottom layer.

```toml
[tool.hatch.build.targets.wheel.force-include]
"app/agents" = "app/agents"     # (F19) registry.yaml, meta.yaml, *_policy.yaml, .subagents/*.agent.md
"skills"     = "skills"         # (F19) SKILL.md + reference files
"flavours"   = "flavours"       # (F22) bundled flavour manifests
```

(`packages` stays `["app", "skills"]` — F20 appends `"ziro"`; `flavours/` is
data, force-included, not an importable package.)

## Integration points

| Where | Today | Change |
|---|---|---|
| [`app/core/agent_profiles.py:55,240-275`](../../app/core/agent_profiles.py) (`MANIFEST`, `all_agent_profiles`, `get_agent_profile`) | agent resolution over the layer chain (F19) | add `all_flavours` / `get_flavour` / `list_flavour_names` over `<layer>/flavours/*.yaml`, same walk + id-shadow |
| `app/cli/init.py` (F19 NEW; `init_project`) | seeds the bundled `default` agent | add `flavour=` param + `--flavour` flag: seed `default_agent`, write policy overrides, managed `add` per capability |
| [`app/commands/builtins.py:89-98,169-206`](../../app/commands/builtins.py) (`_agent`, `register_builtins`) | `/agent` swaps via `rebuild_for_agent` | add `_flavour` + register `/flavour`; `use` queues on `pending_coro` |
| [`app/commands/session.py:38-71,93-134`](../../app/commands/session.py) (`ChatSession`, `rebuild_for_agent`) | rebuild seam for `/agent`,`/model` | add `apply_flavour` method + `_last_flavour` field; reuse `rebuild_for_agent` unchanged |
| [`pyproject.toml:74-75`](../../pyproject.toml) (`[tool.hatch.build.targets.wheel]`) | packages `app`,`skills`; F19 force-includes `app/agents`,`skills` | force-include `flavours` so bundled manifests ship |
| `app/capabilities/manager.py` (F21 NEW) | `add(id)`/`status()`/`_apply_policy` | F22 *consumes* `build_capability_manager`, `manager.add`, the policy-override write — referenced, not modified |
| `app/core/paths.py:resolve_config_layers` (F19) | the ordered layer roots | F22 imports it for the flavour walk — referenced, not modified |

## Risks

- **A flavour requests a capability the env cannot install (frozen binary / locked /
  offline).** A `voice-assistant` flavour on a frozen binary cannot pip
  `voice-local`. *Mitigation:* `apply_flavour` calls `manager.add(..., mode=mode)`
  and the F21 manager's guarded path (design §5.3, §9) **still** downloads models +
  flips policy + returns the exact `pip` command; the capability is marked pending
  in `ApplyFlavourResult.pending`. The agent swap still happens, so the flavour
  applies in a degraded-but-usable state; a later `/capability add` (or reinstall)
  auto-completes. **Never hard-fail the switch** — acceptance criterion 4 below.
- **Flavour / agent id collisions across layers.** A project ships
  `flavours/research.yaml` that shadows the bundled one, or names a `default_agent`
  that resolves to a project agent shadowing a bundled agent. *Mitigation:*
  most-specific-wins is the documented, intentional behaviour (matches F19 agent
  shadowing); `all_flavours` carries `source_layer`, and `/flavour list` annotates
  each flavour with its layer (`(.ziro)` / `(~)` / `(bundled)`), so a shadow is
  visible, never silent. `get_flavour` raises `Available: …` on a true miss.
- **Flavour switch mid-turn.** `/flavour use` could fire while a turn (or an open
  HITL approval) is in flight, and a capability `add` is a heavier op than `/agent`.
  *Mitigation:* the command only **queues** `apply_flavour` on
  `session.pending_coro`; the existing driver loop awaits `pending_coro` at the turn
  **boundary** (the same discipline `/agent` and the F13 inflight queue use), so the
  manager op + rebuild never interleave with an in-flight turn or jump an open
  approval. The F21 manager additionally holds a per-session lock (design §5.3,
  §9 "Concurrency").
- **Policy override write loses comments / clobbers a hand-edited file.**
  `apply_flavour` writes overrides into the **project** layer only (never the
  bundled defaults), via the F21 manager's `_apply_policy` (ruamel round-trip when
  present, else stdlib + generated-marker — design §5.3, §9). Bundled flavour files
  stay read-only; the override is a project-layer file the user can inspect/revert.

## Acceptance criteria

From the design spec §10 item 9, expanded:

1. **Layered resolution.** Bundled flavours (`minimal`, `research`, `coder`,
   `voice-assistant`, `guarded`) resolve through the F19 layer chain; a project
   `./.ziro/flavours/research.yaml` shadows the bundled `research`, and a
   project-only `flavours/myflavour.yaml` is added. `get_flavour("nope")` raises an
   `Available: …` error.
2. **`init --flavour` scaffolds a runnable project.** `ziro init --flavour
   coder` creates `./.ziro/` seeded from the `coder` flavour's `default_agent`
   (`researcher`), writes its policy overrides into the scaffolded agent folder,
   runs a managed `add` for `shell` + `webfetch`, and the project then launches
   (`ziro --user u`) using that agent + those capabilities.
3. **Runtime switch.** `/flavour use research` at runtime applies the capability set
   (`webfetch`, `shell`), writes the lighter-guardrails override, swaps the active
   agent to `researcher` via `rebuild_for_agent`, and the next turn runs under the
   new profile. `/flavour list` shows all flavours with their source layer.
4. **Unavailable capability surfaces guided steps, no hard-fail.** Applying
   `voice-assistant` in a locked/frozen env enables `voice-local` in guided mode:
   models + policy handled, the exact `pip` command returned in
   `ApplyFlavourResult.pending`, the agent swap still completes, and the session is
   usable.
5. **SDK + CLI parity.** `Ziro(flavour="research")` (F20) and `ziro
   --flavour research` (F19 router) resolve and apply the same manifest as
   `/flavour use research` — one resolver, one apply path.
6. **No regression.** `mypy .` clean; `build_graph`, `AgentState`, `TurnRunner`, and
   the TUI widgets unchanged; the existing suite green with no flavour selected
   (default behaviour identical to today).

## Testing

Flavour resolution is pure path/parse math — test with `tmp_path` +
`monkeypatch.setenv("ZIRO_PROJECT"/"ZIRO_HOME")` +
`resolve_config_layers.cache_clear()` (F19's test seam), no graph or LLM. Apply and
init are tested with the `CapabilityManager` mocked.

- **Layered manifest resolution.** Fake a project `flavours/research.yaml` (distinct
  `description`), a bundled `flavours/research.yaml`, and a project-only
  `flavours/myflavour.yaml`; assert `get_flavour("research")` returns the **project**
  copy (`source_layer` = project), `all_flavours()` includes `myflavour`, and a
  bundled-only flavour still resolves when no project layer exists.
- **Malformed / partial manifest.** A flavour YAML missing `name` resolves by file
  stem; a non-dict / unparseable file degrades to a `default`-agent manifest with
  empty capabilities (no raise) — mirrors `parse_agent_md`'s no-hard-fail contract.
- **`apply_flavour` — agent swap + capability ensure (manager mocked).** With a stub
  `CapabilityManager` whose `add` returns a ready `AddResult`, assert: (a)
  `apply_policy_override` called once per `policies` entry **before** the rebuild,
  (b) `manager.add` called once per capability id in order, (c)
  `session.rebuild_for_agent(default_agent)` awaited last, (d)
  `ApplyFlavourResult.capability_results` populated, `pending` empty.
- **Unavailable capability surfaces guided steps.** Stub `add` returns a
  not-`ready` `AddResult` (guided): assert the capability id lands in
  `ApplyFlavourResult.pending`, the guided command is carried through, **and**
  `rebuild_for_agent` still runs (no exception) — the switch completes degraded.
- **`init --flavour` scaffolds a runnable project.** Run `init_project(tmp,
  flavour="coder")` with the manager mocked; assert `./.ziro/agents/researcher/`
  exists (seeded), `registry.yaml` default = `researcher`, the shell/guardrails
  overrides are merged into the scaffolded policy files, and `manager.add` was
  called for `shell` + `webfetch`. With `ZIRO_PROJECT` set to `tmp`,
  `all_agent_profiles()` lists the seeded agent.
- **`/flavour` command dispatch.** Through the shared `CommandRegistry.dispatch`:
  bare `/flavour` and `/flavour list` print without queuing; `/flavour use research`
  sets `session.pending_coro`; `/flavour use bogus` prints the `Available: …` notice
  and queues nothing.
- **Verification gate.** `mypy .` clean; `pytest tests/` green; bundled
  `flavours/*.yaml` parse and every `default_agent` / capability id they name is a
  real agent id / a real capability id (`voice-local`/`guardrails-local`/`shell`/
  `webfetch`).

## Phased task checklist

- [ ] **Phase 1 — `FlavourManifest` model + layered loader + bundled manifests + resolution tests.**
  - [ ] `app/core/flavours.py` — `FlavourManifest` frozen dataclass + `load_flavour`
        (degrade-don't-raise parse, `name` defaults to file stem).
  - [ ] `flavours/minimal.yaml`, `research.yaml`, `coder.yaml`, `voice-assistant.yaml`,
        `guarded.yaml` — bundled manifests referencing real agent ids
        (`default`/`researcher`) + real capability ids
        (`voice-local`/`guardrails-local`/`shell`/`webfetch`) + real policy filenames
        (`guardrails_policy.yaml`/`shell_policy.yaml`/`webfetch_policy.yaml`/
        `voice_policy.yaml`).
  - [ ] `app/core/agent_profiles.py` — `all_flavours` / `get_flavour` /
        `list_flavour_names` over `resolve_config_layers()`, most-specific wins,
        `source_layer` annotated (mirror `all_agent_profiles`/`get_agent_profile`).
  - [ ] `pyproject.toml` — force-include `flavours/` in the wheel.
  - [ ] `tests/test_flavours.py` — layered resolution (project shadows bundled),
        added flavour, bundled-only resolution, malformed/partial parse.

- [ ] **Phase 2 — apply-flavour (swap + capability ensure + policy override) + `/flavour` command + session plumbing.**
  - [ ] `app/core/flavour_apply.py` — `apply_flavour` + `ApplyFlavourResult`:
        policy overrides first, `manager.add` per capability (guided fallback,
        never raise), `rebuild_for_agent` last. Reference F21 `CapabilityManager`.
  - [ ] `app/commands/session.py` — `ChatSession.apply_flavour` (builds the F21
        manager from the live profile/registry, delegates to `flavour_apply`) +
        `_last_flavour` field. No change to `rebuild_for_agent`.
  - [ ] `app/commands/builtins.py` — `_flavour` handler (`list` / `use`) +
        `register /flavour`; `use` queues on `pending_coro`.
  - [ ] `tests/test_flavours.py` — `apply_flavour` order + swap (manager mocked),
        unavailable-capability surfaces guided steps + switch still completes,
        `/flavour` dispatch (queues on `use`, lists otherwise).

- [ ] **Phase 3 — `init --flavour` scaffolding + tests.**
  - [ ] `app/cli/init.py` — `init_project(..., flavour=...)` + `--flavour` flag:
        seed `default_agent`, write policy overrides into the scaffolded agent
        folder, run a managed `add` per capability (auto mode, print pending hints).
  - [ ] `tests/test_flavours.py` — `init --flavour coder` scaffolds a runnable
        project (seeded agent, registry default, merged overrides, `add` called per
        capability); `all_agent_profiles()` under `ZIRO_PROJECT` lists it.
  - [ ] **Verification gate** — `mypy .` clean; `pytest tests/` green; assert every
        bundled flavour's `default_agent` + capability ids are real.
```
