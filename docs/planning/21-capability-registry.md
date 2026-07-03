# Capability Registry & Manager Plan

> **⚠ Replan 2026-07-03 — rescoped.** Full audit:
> [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md)
> (crevices C6/C8). Corrections that override this document:
> 1. **Hard-gated on F19b + F19c.** The `./.ziro/agents/<id>/…` write path is
>    inert until the layered `_resolve` exists — and this plan's own `detect()`
>    reads via `profile._resolve` while `add()` writes the layer path:
>    **different files, so `enabled` never flips and hot-load misfires**. Use
>    ONE shared path-resolution function for policy read AND write.
> 2. **Installer probe chain, not bare pip.** This repo is uv-managed: a uv
>    venv has no `pip` module, and `voice-local` is a PEP 735 dependency-group
>    `pip install ziro[voice-local]` cannot install. Probe:
>    `find_spec("pip")` → pip; `uv` on PATH → `uv pip install --python
>    {sys.executable}`; pipx → `pipx inject`. Needs F19c's real extras.
> 3. **Windows locked-DLL rule**: install that would upgrade a native package
>    already in `sys.modules` (torch) → force `requires_restart=True`.
> 4. **Policy scope**: `PolicyPatch.scope` gains `agent | project-default`; a
>    flip names its target instead of silently hitting only the bound agent.
> 5. **Seam drift**: `build_local_registry` now gates SIX namespaces (fs,
>    fs_write, handoff, webfetch, clarify, shell —
>    `bootstrap.py:50-100`), not two. Taxonomy: capabilities = voice-local,
>    guardrails-local, shell, webfetch **+ fs_write**; clarify/handoff/queue
>    stay plain policy toggles. `unregister_namespace` already exists
>    (`registry.py:105-114`) — add only `namespaces()`.
> 6. **Voice `on_enable` must stay lazy**: no
>    `make_stt_backend`/`make_tts_backend` at add time (pulls
>    onnxruntime/ctranslate2, contradicts `requires_restart=False`) — policy
>    flip + registration only; backends lazy-load per turn as today.
> 7. **Guardrails degrade = fail-closed** (locked decision): guard enabled +
>    deps missing → refuse the turn naming
>    `ziro capability add guardrails-local`.

> Plan **21** · Track **H** · **Wave 7** · Hard deps: **F19** (layered config +
> extras split + `resolve_models_dir`), **F14** (command system), and the four
> refactored features (**F10 shell**, **F11 voice**, **guardrails**, **F-webfetch**)
> · Size: **XL**
> New track **H — Embeddability & Extensibility**. Design spec (authoritative):
> [`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md)
> — §5 (5.1–5.5), §8, §9, §10, §11. Sibling cards: **F20** (SDK facade), **F22**
> (Flavours), **F23** (TUI capability panel). This plan owns `app/capabilities/`
> only; it changes **no graph topology and no `AgentState`** — it is a new front
> door over switches that already exist.

## Context

Today each of the four optional features hard-codes its own **policy file**,
**optional dependency**, and **model-download path** separately. There is no
uniform "add this capability now" surface, no env-detection guard rail around an
in-process install, and no programmatic status read across the four. Concretely:

1. **Each feature has its own policy model + loader, with no shared shape.** The
   four are near-identical "off-by-default master flag → tool/backend appears"
   switches, but each is wired independently:
   - `ShellConfig.enabled = False` ([`app/tools/shell_models.py:38`](../../app/tools/shell_models.py)),
     loaded by `load_shell_config` ([`app/core/config.py:182-196`](../../app/core/config.py)),
     resolved per-agent by `AgentProfile.load_shell_config` ([`app/core/agent_profiles.py:182-185`](../../app/core/agent_profiles.py)).
   - `WebFetchConfig.enabled = True` ([`app/webfetch/models.py:13`](../../app/webfetch/models.py)),
     `load_webfetch_config` ([`app/core/config.py:165-179`](../../app/core/config.py)),
     `AgentProfile.load_webfetch_config` ([`app/core/agent_profiles.py:177-180`](../../app/core/agent_profiles.py)).
   - `VoiceConfig.enabled = False` ([`app/voice/models.py:25`](../../app/voice/models.py)),
     `load_voice_config` ([`app/core/config.py:199-213`](../../app/core/config.py)),
     `AgentProfile.load_voice_config` ([`app/core/agent_profiles.py:187-190`](../../app/core/agent_profiles.py)).
   - `PolicyConfig.enable_input_guard / enable_output_guard = True`
     ([`app/guardrails/models.py:110-111`](../../app/guardrails/models.py)),
     `load_policies` ([`app/guardrails/policy_loader.py:10-20`](../../app/guardrails/policy_loader.py)),
     `AgentProfile.load_policies` ([`app/core/agent_profiles.py:136-139`](../../app/core/agent_profiles.py)).

2. **Tool re-registration on enable is a bootstrap-only conditional.** `shell` and
   `webfetch` register **only** when their policy is on, inside
   `build_local_registry` ([`app/tools/bootstrap.py:51-75`](../../app/tools/bootstrap.py)).
   That conditional block is the exact re-register seam an `on_enable` hook must
   call — there is no other entry point that puts `web_fetch` / `run_shell` into a
   live registry.

3. **Dependency probing + model download are bespoke and scattered.**
   `ensure_voice` ([`app/cli/startup.py:38-58`](../../app/cli/startup.py)) probes
   `importlib.util.find_spec("piper")` and shells `python -m piper.download_voices`;
   `ensure_spacy` / `ensure_gguf` ([`app/cli/startup.py:15-35`](../../app/cli/startup.py))
   shell `spacy download` / `huggingface-cli download`. Each writes to a different
   hard-coded path (`./models`, `DATA_DIR/voices`). F19 repoints these at
   `resolve_models_dir()` — but there is no single object that says "voice-local
   needs piper + these artifacts at this dest."

4. **Extras are half-split.** F19 (hard dep) defines the `voice-local` extra
   ([`pyproject.toml:65-68`](../../pyproject.toml)) and the **plan** to move
   guardrails native deps into a `guardrails-local` extra. Today `presidio-analyzer`,
   `llama-cpp-python`, and the `en_core_web_lg` direct-URL wheel are still in **base**
   `dependencies` ([`pyproject.toml:45-49`](../../pyproject.toml)). F21 declares its
   capability `extras` by **name** against the F19 split; see the *Risks* note on the
   guardrails extra.

The F21 goal (spec §1, §2 decision 2 & 4): refactor the four into **one Capability
registry** with a uniform, managed-with-guard-rails `add` / `remove` / `status`
surface. `add` detects the environment, pip-installs the declared extra **into this
interpreter** when safe, downloads pinned models to `resolve_models_dir()`, flips
the policy YAML in the project layer, hot-loads via `on_enable`, and re-detects —
or falls back to a guided flow that still downloads models + flips policy and
returns the exact pip command. The default-off posture and function-local heavy
imports of all four are **unchanged**.

### Locked decisions (do not relitigate — spec §2)

| # | Decision | Choice |
|---|---|---|
| 1 | Capability install | **Managed, with guard rails.** Auto in-process when env allows (venv/pipx, not frozen, network up); else guided "run this" flow that still does model download + policy flip and auto-completes once deps appear. Never silent-fail. |
| 2 | Capability scope | **Refactor the existing four** (voice, guardrails, shell, webfetch) into one registry. One uniform add/remove/status surface. |
| 3 | Architecture | **A — Capability plane** in `app/capabilities/`. Entry-point plugin discovery is a **forward-compatible seam**, not built now. |
| 4 | Pip safety | `[sys.executable, "-m", "pip", "install", "ziro[<extra>]"]`; **only registry-declared extras** ever passed; pinned hf/url model refs + sha256. |
| 5 | Switch mechanism | The capability on/off switch **is** the F19 layered policy flip — the manager writes the same file a user would hand-edit (`./.ziro/agents/<id>/<policy>.yaml`). No new switch. |

### How it relates to existing work

- **The four policy loaders are the on/off switch.** `add`/`remove` write
  `enabled: true|false` (or the guard's `enable_*_guard`) into the **project layer**
  via the F19 layered `_resolve`. The loaders ([`config.py`](../../app/core/config.py),
  [`policy_loader.py`](../../app/guardrails/policy_loader.py)) read it unchanged.
- **`build_local_registry`'s conditional block is the re-register seam.** `shell` /
  `webfetch` `on_enable` re-runs the exact registration the bootstrap already does
  when the policy is on ([`bootstrap.py:51-75`](../../app/tools/bootstrap.py)). No
  new registration path.
- **`resolve_models_dir()` (F19) is the artifact target.** The manager's downloader
  lands Whisper/Piper/Llama-Guard/spaCy artifacts there, reusing the `startup.py`
  download mechanics (`subprocess` + the F19 repoint).
- **`ChatSession.rebuild_for_agent` is the rebuild callback.** Hot-load that needs
  the session's bound tools/graph refreshed (after `on_enable` re-registers a tool)
  reuses the same rebuild `/agent` already does
  ([`app/commands/session.py:93-134`](../../app/commands/session.py)).
- **The F10 shell audit sink is the audit shape to mirror.** `data/audit/*.jsonl`
  (dev) + a `tool_audit`-style row (prod), best-effort, never raising into the op
  ([`app/tools/shell_audit.py:43-81`](../../app/tools/shell_audit.py)).
- **`get_langfuse_handler()` is the span source** ([`app/core/config.py:442-453`](../../app/core/config.py)).

## Key abstractions

### 1. `Capability` — the descriptor (spec §5.1)

A frozen dataclass uniting the four scattered facts (policy file, extra, model
path) plus three hooks (`detect` / `on_enable` / `on_disable`). The default
`detect` is pure: `deps_present` = every `probe_imports` module importable (via
`importlib.util.find_spec`, no heavy import); `models_present` = every
`ModelArtifact.dest` exists under `resolve_models_dir()` (+ sha256 when set);
`enabled` = every `PolicyPatch` flag reads `on_value`. A capability with **no
extras** (`shell`, `webfetch` — pure stdlib/httpx) reports `deps_present = True`
always.

### 2. `CapabilityRegistry` (+ entry-point seam) (spec §5.2)

A dict of `id → Capability`, seeded from `BUILTIN_CAPABILITIES` (the four
descriptors). `build_capability_registry()` also calls
`_load_entrypoint_capabilities(reg)` — an `importlib.metadata.entry_points(group=
"ziro.capabilities")` walk that is a **no-op today** (no third-party package
ships one), the forward-compat seam to the plugin model (spec §2 decision, arch B).

### 3. `CapabilityManager` — managed, with guard rails (spec §5.3)

Owns `status` / `add` / `remove`. `add` runs a fixed step order under a
**per-session lock** (one cap op at a time): detect env → (pip if needed & safe,
else guided) → download models → flip policy → hot-load if deps now present and not
restart-bound → re-detect. Returns an `AddResult` carrying the final
`CapabilityState`, the ordered `Step`s, and the detected `InstallEnv`.

### 4. `CapabilityContext` (spec §5.5)

The small handle the manager/hooks receive so hot-load needs no globals: the live
`ToolRegistry`, the active `AgentProfile`, the resolved config-layer root to write
policy into, the `BaseStore` (so `shell`/`webfetch` re-registration can rebuild
memory/rag tools the same way `build_local_registry` does), and a `rebuild`
callback (the session's `rebuild_for_agent`-style refresh, or `None` for headless).

### 5. Env detection — `InstallEnv` / `can_pip` (spec §5.3, §9)

```
frozen      = getattr(sys, "frozen", False)               # PyInstaller / py2exe
in_venv     = sys.prefix != sys.base_prefix or _is_pipx() # venv / virtualenv / pipx
pip_writable= os.access(<site-packages of sys.executable>, os.W_OK)
network     = a cheap reach check (socket connect, short timeout)
can_pip     = (not frozen) and in_venv and pip_writable and network
```

`can_pip` is the single gate between **auto** (in-process `pip install`) and
**guided** (no pip; download models + flip policy + return the exact command).

### 6. Guided fallback

When `can_pip` is false (frozen binary, system Python, read-only site-packages, or
offline), `add` **still** downloads models and flips the policy, returns the exact
`ziro[<extra>]` pip command in the `AddResult`, and marks the capability
*deps-pending*. The next `status` / `add` re-detects, so once the user runs the
printed command the capability auto-completes — never a silent failure.

## Architecture

Everything sits **above** the graph. The manager only flips policy files (which the
existing loaders read) and re-registers tools/backends through existing seams.

```
  /capability add <id>            agent.capabilities.add(id)        flavour ensure (F22)
        │                                  │                               │
        └──────────────────────────────────┴───────────────────────────────┘
                                           ▼
                     CapabilityManager.add(id, mode="auto")
                       with self._lock:            ← one cap op per session
                         env = self._detect_env()  ← InstallEnv (frozen/venv/pip_writable/network)
                                           │
              ┌────────────────────────────┴─────────────────────────────┐
        can_pip & auto                                             else (guided)
              ▼                                                          ▼
   1. pip install ziro[<extra>]                     1. Step.guided(self._pip_command(extras))
      [sys.executable, -m, pip, ...]                        (NO pip call; record the command)
      ONLY registry-declared extras                              │
              │                                                  │
              └──────────────────────────────┬───────────────────┘
                                             ▼
   2. for art in cap.model_artifacts: self._download_artifact(art)  →  resolve_models_dir()  (F19)
                                             │   (always — works in guided mode too)
                                             ▼
   3. for patch in cap.policy_targets: self._apply_policy(patch, on=True)
        read-modify-write ./.ziro/agents/<id>/<file>.yaml  (project layer)  (always — cheap)
                                             ▼
   4. state = cap.detect(ctx)
      if state.deps_present and not cap.requires_restart:
          cap.on_enable(ctx)          ──► shell/webfetch: re-register via build_local_registry seam
                                       ──► voice: make_stt_backend / make_tts_backend
                                       ──► guardrails: graph-conditional (flip is enough)
                                          + ctx.rebuild()  (refresh bound tools/graph)
                                             ▼
   5. AddResult(id, cap.detect(ctx), steps, env)   ── audit JSONL + Langfuse span ──►
                          │
                          ▼
              voice / guardrails / shell / webfetch   (each = a Capability descriptor)
```

Auto vs guided differs **only** in step 1 (real pip vs a recorded command). Steps
2–4 run identically; that is what makes the guided path auto-complete on re-detect.

## File-level changes

```
app/capabilities/__init__.py   # NEW — package marker; re-exports the public types
app/capabilities/models.py     # NEW — Capability, ModelArtifact, PolicyPatch, CapabilityState,
                               #       InstallEnv, Step, AddResult, RemoveResult, CapabilityInstallError
app/capabilities/registry.py   # NEW — CapabilityRegistry, build_capability_registry,
                               #       _load_entrypoint_capabilities (no-op seam)
app/capabilities/manager.py    # NEW — CapabilityManager (status/add/remove), _detect_env,
                               #       _pip_install, _pip_command, _download_artifact, _apply_policy
app/capabilities/context.py    # NEW — CapabilityContext dataclass
app/capabilities/builtins.py   # NEW — BUILTIN_CAPABILITIES: the four descriptors + their hooks
app/tools/bootstrap.py         # CHANGED — extract the shell/webfetch conditional block into a
                               #           reusable register helper that on_enable calls
tests/test_capabilities.py     # NEW — detect / add(auto) / add(guided) / refactor parity
docs/capabilities.md           # NEW — the add/remove/status model + guided-fallback UX
```

### `app/capabilities/models.py` — the descriptors (spec §5.1)

The full dataclasses from the spec, made concrete with the project's real loader
return types. `detect` is given a default implementation; `on_enable`/`on_disable`
default to no-ops (overridden per built-in in `builtins.py`).

```python
"""Capability descriptors — the uniform shape over the four optional features.

A Capability unites a feature's pip extra, dependency probe, model artifacts, and
policy-flip target, plus three lifecycle hooks (detect / on_enable / on_disable).
The default detect() is pure path+import math (no heavy import), so status reads
are cheap and CI-safe. Capabilities with no extras (shell, webfetch) are always
deps_present — their "add" is policy-flip + tool re-registration only.
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal

if TYPE_CHECKING:
    from app.capabilities.context import CapabilityContext


class CapabilityInstallError(RuntimeError):
    """Raised when an in-process pip install fails. Never silently swallowed."""


@dataclass(frozen=True)
class ModelArtifact:
    kind: Literal["hf", "url", "spacy", "piper"]   # download mechanism selector
    ref: str                       # hf repo id, pinned URL, spaCy model name, or piper voice id
    dest: str                      # relative to resolve_models_dir()
    sha256: str | None = None      # verified when present; no user-supplied targets
    include: str | None = None     # hf: --include glob (e.g. the single GGUF file)


@dataclass(frozen=True)
class PolicyPatch:
    policy_file: str               # e.g. "voice_policy.yaml", "guardrails_policy.yaml"
    key: str                       # dotted key, e.g. "enabled" or "enable_input_guard"
    on_value: object = True
    off_value: object = False
    scope: Literal["agent", "project", "user"] = "project"


@dataclass(frozen=True)
class CapabilityState:
    deps_present: bool
    models_present: bool
    enabled: bool                  # policy flag currently on
    requires_restart: bool = False

    @property
    def ready(self) -> bool:
        return self.deps_present and self.models_present and self.enabled


@dataclass(frozen=True)
class Capability:
    id: str                        # "voice-local" | "guardrails-local" | "shell" | "webfetch"
    summary: str
    extras: tuple[str, ...] = ()           # pip extras → ziro[<extra>]; empty = no pip
    probe_imports: tuple[str, ...] = ()    # modules whose importability = deps_present
    model_artifacts: tuple[ModelArtifact, ...] = ()
    policy_targets: tuple[PolicyPatch, ...] = ()
    requires_restart: bool = False
    # Overridable hooks (default no-op). Stored as plain callables so a frozen
    # dataclass can still carry per-capability behaviour without subclassing.
    _on_enable: Callable[["CapabilityContext"], None] | None = field(default=None, repr=False)
    _on_disable: Callable[["CapabilityContext"], None] | None = field(default=None, repr=False)

    def on_enable(self, ctx: "CapabilityContext") -> None:
        if self._on_enable is not None:
            self._on_enable(ctx)

    def on_disable(self, ctx: "CapabilityContext") -> None:
        if self._on_disable is not None:
            self._on_disable(ctx)

    def detect(self, ctx: "CapabilityContext") -> CapabilityState:
        """Pure probe: import-availability + artifact-presence + policy-flag read."""
        from app.capabilities.manager import read_policy_value  # local: avoid cycle

        deps = all(importlib.util.find_spec(m) is not None for m in self.probe_imports)
        models_dir = ctx.models_dir
        models = all(_artifact_present(models_dir / a.dest, a.sha256)
                     for a in self.model_artifacts)
        enabled = all(
            read_policy_value(ctx, p) == p.on_value for p in self.policy_targets
        ) if self.policy_targets else False
        return CapabilityState(deps, models, enabled, self.requires_restart)


def _artifact_present(path: Path, sha256: str | None) -> bool:
    if not path.exists():
        return False
    if sha256 is None:
        return True
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest() == sha256


@dataclass(frozen=True)
class InstallEnv:
    frozen: bool
    in_venv: bool
    pip_writable: bool
    network: bool

    @property
    def can_pip(self) -> bool:
        return (not self.frozen) and self.in_venv and self.pip_writable and self.network


@dataclass(frozen=True)
class Step:
    kind: Literal["pip", "model", "policy", "hotload", "guided"]
    detail: str
    ok: bool = True

    @classmethod
    def guided(cls, command: str) -> "Step":
        return cls("guided", command, ok=True)

    @classmethod
    def hotload(cls) -> "Step":
        return cls("hotload", "re-registered live", ok=True)


@dataclass(frozen=True)
class AddResult:
    id: str
    state: CapabilityState
    steps: list[Step]
    env: InstallEnv

    @property
    def deps_pending(self) -> bool:
        return not self.state.deps_present


@dataclass(frozen=True)
class RemoveResult:
    id: str
    state: CapabilityState
    steps: list[Step]
```

> `replace` is imported for tests/flavour overrides that clone a descriptor with a
> different policy scope. `detect` calls `read_policy_value` (in `manager.py`) so
> the policy read goes through the *same* layered resolution the flip writes — a
> capability reports `enabled` exactly when the manager's flip would be a no-op.

### `app/capabilities/registry.py` (spec §5.2)

```python
"""CapabilityRegistry — built-ins + a forward-compat entry-point seam."""
from __future__ import annotations

from app.capabilities.models import Capability


class CapabilityRegistry:
    def __init__(self) -> None:
        self._caps: dict[str, Capability] = {}

    def register(self, cap: Capability) -> None:
        self._caps[cap.id] = cap

    def get(self, id: str) -> Capability:
        try:
            return self._caps[id]
        except KeyError:
            available = ", ".join(sorted(self._caps)) or "(none)"
            raise ValueError(f"Unknown capability '{id}'. Available: {available}") from None

    def all(self) -> list[Capability]:
        return [self._caps[k] for k in sorted(self._caps)]


def build_capability_registry() -> CapabilityRegistry:
    from app.capabilities.builtins import BUILTIN_CAPABILITIES

    reg = CapabilityRegistry()
    for cap in BUILTIN_CAPABILITIES:        # voice-local, guardrails-local, shell, webfetch
        reg.register(cap)
    _load_entrypoint_capabilities(reg)
    return reg


def _load_entrypoint_capabilities(reg: CapabilityRegistry) -> None:
    """SEAM (no-op today): third-party packages may publish capabilities under the
    ``ziro.capabilities`` entry-point group. Forward-compat to the plugin model
    (spec arch B); nothing ships one yet, so this is a guarded walk that registers
    whatever is found and swallows a bad plugin rather than failing startup."""
    from importlib.metadata import entry_points

    try:
        eps = entry_points(group="ziro.capabilities")
    except Exception:
        return
    for ep in eps:
        try:
            cap = ep.load()
            if isinstance(cap, Capability):
                reg.register(cap)
        except Exception:
            from loguru import logger
            logger.warning("capability entry-point '{}' failed to load; skipped", ep.name)
```

### `app/capabilities/context.py` (spec §5.5)

```python
"""CapabilityContext — what the manager + hooks need without reaching into globals."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from langgraph.store.base import BaseStore
    from app.core.agent_profiles import AgentProfile
    from app.tools.registry import ToolRegistry


@dataclass
class CapabilityContext:
    profile: "AgentProfile"          # the active agent (whose policy files we flip)
    registry: "ToolRegistry"         # the LIVE tool registry (shell/webfetch re-register into it)
    store: "BaseStore"               # so on_enable can rebuild memory/rag tools like bootstrap does
    models_dir: Path                 # resolve_models_dir() (F19) — artifact root + presence check
    layer_root: Path                 # project layer to write policy into (./.ziro or override)
    rebuild: Callable[[], None] | None = None   # refresh session bound-tools/graph; None = headless
```

> `models_dir` and `layer_root` are passed in (not computed inside the context) so
> tests can point them at `tmp_path`. In production `models_dir = resolve_models_dir()`
> and `layer_root = resolve_config_layers()[0]` (F19, the project layer).

### `app/capabilities/manager.py` (spec §5.3)

The manager carries the env detection, the pip/download/policy primitives, and the
fixed-order `add`. Real `subprocess`, the real `startup.py` download call shapes,
and a real read-modify-write of the policy YAML.

```python
"""CapabilityManager — managed add/remove/status with guard rails (spec §5.3)."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import yaml

from app.capabilities.context import CapabilityContext
from app.capabilities.models import (
    AddResult, Capability, CapabilityInstallError, CapabilityState,
    InstallEnv, ModelArtifact, PolicyPatch, RemoveResult, Step,
)
from app.capabilities.registry import CapabilityRegistry


class CapabilityManager:
    def __init__(self, registry: CapabilityRegistry, ctx: CapabilityContext) -> None:
        self.registry = registry
        self.ctx = ctx
        self._lock = threading.Lock()           # one cap op per session (spec §9 concurrency)

    # ---- status -----------------------------------------------------------
    def status(self, id: str | None = None) -> dict[str, CapabilityState]:
        caps = [self.registry.get(id)] if id else self.registry.all()
        return {c.id: c.detect(self.ctx) for c in caps}

    # ---- add --------------------------------------------------------------
    def add(self, id: str, *, mode: str = "auto") -> AddResult:
        cap = self.registry.get(id)
        with self._lock:
            env = self._detect_env()
            steps: list[Step] = []

            # 1) deps — only when the cap declares extras and they're missing.
            if cap.extras and not cap.detect(self.ctx).deps_present:
                if env.can_pip and mode == "auto":
                    steps.append(self._pip_install(cap.extras))
                else:
                    steps.append(Step.guided(self._pip_command(cap.extras)))

            # 2) models — ALWAYS attempt (works in guided mode too).
            for art in cap.model_artifacts:
                steps.append(self._download_artifact(art))

            # 3) policy flip — ALWAYS (cheap, local, into the project layer).
            for patch in cap.policy_targets:
                steps.append(self._apply_policy(patch, on=True))

            # 4) hot-load when deps are now present and not restart-bound.
            state = cap.detect(self.ctx)
            if state.deps_present and not cap.requires_restart:
                cap.on_enable(self.ctx)
                if self.ctx.rebuild is not None:
                    self.ctx.rebuild()
                steps.append(Step.hotload())

            result = AddResult(cap.id, cap.detect(self.ctx), steps, env)
        self._audit("add", result)
        return result

    # ---- remove -----------------------------------------------------------
    def remove(self, id: str, *, purge_models: bool = False,
               uninstall: bool = False) -> RemoveResult:
        cap = self.registry.get(id)
        with self._lock:
            steps: list[Step] = []
            for patch in cap.policy_targets:
                steps.append(self._apply_policy(patch, on=False))
            cap.on_disable(self.ctx)
            if self.ctx.rebuild is not None:
                self.ctx.rebuild()
            if purge_models:
                for art in cap.model_artifacts:
                    p = self.ctx.models_dir / art.dest
                    if p.exists():
                        p.unlink()
                        steps.append(Step("model", f"purged {art.dest}"))
            # uninstall is intentionally NOT auto-pip-uninstall (shared deps risk);
            # we only record the command. See Risks.
            if uninstall and cap.extras:
                steps.append(Step.guided(
                    f"{sys.executable} -m pip uninstall " + " ".join(cap.probe_imports)))
            result = RemoveResult(cap.id, cap.detect(self.ctx), steps)
        self._audit("remove", result)
        return result

    # ---- env detection (spec §5.3, §9) ------------------------------------
    def _detect_env(self) -> InstallEnv:
        frozen = bool(getattr(sys, "frozen", False))
        in_venv = (sys.prefix != sys.base_prefix) or _is_pipx()
        pip_writable = _site_packages_writable()
        network = _network_reachable()
        return InstallEnv(frozen=frozen, in_venv=in_venv,
                          pip_writable=pip_writable, network=network)

    # ---- pip (spec §5.3, §9 — only declared extras) -----------------------
    def _pip_command(self, extras: tuple[str, ...]) -> str:
        return f'{sys.executable} -m pip install "ziro[{",".join(extras)}]"'

    def _pip_install(self, extras: tuple[str, ...]) -> Step:
        # ONLY registry-declared extras; never an arbitrary package string.
        target = f"ziro[{','.join(extras)}]"
        cmd = [sys.executable, "-m", "pip", "install", target]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise CapabilityInstallError(
                f"pip install {target} failed (exit {proc.returncode}):\n{proc.stderr[-2000:]}"
            )
        return Step("pip", target, ok=True)

    # ---- model download (reuse startup.py mechanics → resolve_models_dir) --
    def _download_artifact(self, art: ModelArtifact) -> Step:
        dest = self.ctx.models_dir / art.dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return Step("model", f"{art.dest} (cached)", ok=True)
        try:
            if art.kind == "hf":
                # mirror ensure_gguf (startup.py:30-35): huggingface-cli download …
                cmd = ["huggingface-cli", "download", art.ref]
                if art.include:
                    cmd += ["--include", art.include]
                cmd += ["--local-dir", str(self.ctx.models_dir)]
                subprocess.check_call(cmd)
            elif art.kind == "spacy":
                # mirror ensure_spacy (startup.py:23): python -m spacy download <model>
                subprocess.check_call([sys.executable, "-m", "spacy", "download", art.ref])
            elif art.kind == "piper":
                # mirror ensure_voice (startup.py:54-58): python -m piper.download_voices …
                subprocess.check_call([
                    sys.executable, "-m", "piper.download_voices", art.ref,
                    "--download-dir", str(dest.parent),
                ])
            else:  # "url"
                _download_url(art.ref, dest)
        except Exception as exc:
            return Step("model", f"{art.dest}: {exc}", ok=False)
        return Step("model", art.dest, ok=True)

    # ---- policy read-modify-write (the F19 project-layer flip) ------------
    def _apply_policy(self, patch: PolicyPatch, *, on: bool) -> Step:
        path = self._policy_path(patch)
        data = _read_yaml(path)
        _set_dotted(data, patch.key, patch.on_value if on else patch.off_value)
        _write_yaml(path, data)
        return Step("policy", f"{patch.policy_file}:{patch.key}={'on' if on else 'off'}")

    def _policy_path(self, patch: PolicyPatch) -> Path:
        # Project layer, per agent: ./.ziro/agents/<id>/<file>.yaml (spec §5.3).
        return (self.ctx.layer_root / "agents" / self.ctx.profile.agent_id
                / patch.policy_file)

    # ---- audit + Langfuse -------------------------------------------------
    def _audit(self, op: str, result) -> None:
        from app.capabilities.audit import log_capability_op   # mirrors shell_audit
        log_capability_op(op, result, profile_id=self.ctx.profile.agent_id)


def _is_pipx() -> bool:
    return "pipx" in sys.prefix.lower() or "PIPX_HOME" in os.environ


def _site_packages_writable() -> bool:
    import sysconfig
    purelib = sysconfig.get_paths().get("purelib", "")
    return bool(purelib) and os.access(purelib, os.W_OK)


def _network_reachable(host: str = "pypi.org", port: int = 443, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def read_policy_value(ctx: CapabilityContext, patch: PolicyPatch):
    """Read the current flag through the SAME layered path the flip writes."""
    path = (ctx.layer_root / "agents" / ctx.profile.agent_id / patch.policy_file)
    if not path.exists():
        # fall through the layer chain via the profile resolver
        path = ctx.profile._resolve(patch.policy_file)
    if not path.exists():
        return None
    return _get_dotted(_read_yaml(path), patch.key)


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # ruamel round-trip if present (preserves comments); else stdlib + a marker.
    try:
        from ruamel.yaml import YAML
        y = YAML()
        with path.open("w", encoding="utf-8") as f:
            y.dump(data, f)
        return
    except Exception:
        pass
    header = "# Managed by ziro capability manager (F21). Hand-edits are kept.\n"
    with path.open("w", encoding="utf-8") as f:
        f.write(header)
        yaml.safe_dump(data, f, sort_keys=False)


def _set_dotted(data: dict, dotted: str, value) -> None:
    keys = dotted.split(".")
    cur = data
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value


def _get_dotted(data: dict, dotted: str):
    cur = data
    for k in dotted.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def _download_url(url: str, dest: Path) -> None:
    import httpx
    with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
```

> **Security (spec §9):** `_pip_install` builds its argument from
> `cap.extras` only — the format string is `ziro[<declared extras>]`, never a
> user/LLM-supplied string. `_download_artifact` only ever downloads the descriptor's
> pinned `ref`; `sha256` is verified at presence-check time (`_artifact_present`).
> No user-supplied download targets reach either path.

### `app/capabilities/audit.py` — mirror the F10 shell sink

A thin module mirroring [`app/tools/shell_audit.py:43-81`](../../app/tools/shell_audit.py):
append-only JSON lines to `DATA_DIR/audit/capability-audit.jsonl` (dev) + the same
`tool_audit`-style prod row, best-effort, plus a Langfuse span via
`get_langfuse_handler()` ([`app/core/config.py:442-453`](../../app/core/config.py)).

```python
def log_capability_op(op: str, result, *, profile_id: str) -> None:
    record = {
        "ts": _now_iso(), "phase": "capability", "op": op,
        "capability": result.id, "agent_id": profile_id,
        "ready": result.state.ready, "deps_present": result.state.deps_present,
        "enabled": result.state.enabled,
        "steps": [{"kind": s.kind, "detail": s.detail, "ok": s.ok} for s in result.steps],
    }
    _write(record)          # data/audit/capability-audit.jsonl + prod tool_audit row
    _span(op, record)       # Langfuse span (best-effort, never raises into the op)
```

### `app/capabilities/builtins.py` — the four descriptors (spec §5.4)

Each descriptor names the **real** config + load function of its feature. `shell`
and `webfetch` re-register through the extracted bootstrap helper; `voice` builds
its backends via the real factories; `guardrails` is graph-conditional, so the flip
alone is enough.

```python
"""BUILTIN_CAPABILITIES — the four optional features as Capability descriptors.

Default-off posture and function-local heavy imports are unchanged: this module
only adds a uniform front door over the SAME switches build_local_registry and the
guard nodes already read.
"""
from __future__ import annotations

from app.capabilities.context import CapabilityContext
from app.capabilities.models import Capability, ModelArtifact, PolicyPatch


# --- shell: no extras (stdlib), policy flip + tool re-registration ----------
def _enable_shell(ctx: CapabilityContext) -> None:
    # Re-register run_shell EXACTLY as build_local_registry does when enabled
    # (bootstrap.py:62-69). The extracted helper reads ctx.profile.load_shell_config().
    from app.tools.bootstrap import register_optional_tool
    register_optional_tool(ctx.registry, ctx.profile, "shell")


def _disable_shell(ctx: CapabilityContext) -> None:
    ctx.registry.unregister_namespace("shell")   # new ToolRegistry helper (see bootstrap note)


SHELL = Capability(
    id="shell",
    summary="Run real shell commands on the host or in a sandbox (F10). HITL-gated.",
    extras=(),                          # pure stdlib (asyncio.subprocess, shlex, re)
    probe_imports=(),                   # deps_present always True
    policy_targets=(PolicyPatch("shell_policy.yaml", "enabled"),),
    _on_enable=_enable_shell,
    _on_disable=_disable_shell,
)


# --- webfetch: no extras (httpx already base), policy flip + re-registration -
def _enable_webfetch(ctx: CapabilityContext) -> None:
    from app.tools.bootstrap import register_optional_tool
    register_optional_tool(ctx.registry, ctx.profile, "webfetch")


def _disable_webfetch(ctx: CapabilityContext) -> None:
    ctx.registry.unregister_namespace("webfetch")


WEBFETCH = Capability(
    id="webfetch",
    summary="Fetch an http/https page, return cleaned text (F-webfetch). SSRF-guarded.",
    extras=(),                          # httpx is a base dependency
    probe_imports=("httpx",),
    policy_targets=(PolicyPatch("webfetch_policy.yaml", "enabled"),),
    _on_enable=_enable_webfetch,
    _on_disable=_disable_webfetch,
)


# --- voice-local: voice-local extra + Whisper/Piper models, build backends ---
def _enable_voice(ctx: CapabilityContext) -> None:
    # Validate the backends construct (make_stt_backend / make_tts_backend,
    # backends.py:161-170). Voice rides the driver loop, not the registry, so the
    # session's --voice path picks the flipped config up on its next turn; building
    # here surfaces a misconfig early. Heavy imports stay function-local in backends.
    cfg = ctx.profile.load_voice_config()
    from app.voice.backends import make_stt_backend, make_tts_backend
    make_stt_backend(cfg)
    make_tts_backend(cfg)


VOICE_LOCAL = Capability(
    id="voice-local",
    summary="Local push-to-talk STT/TTS (faster-whisper + Piper) (F11).",
    extras=("voice-local",),            # pyproject.toml:65-68 (F19 split)
    probe_imports=("faster_whisper", "piper"),
    model_artifacts=(
        ModelArtifact(kind="piper", ref="en_US-amy-medium",
                      dest="voices/en_US-amy-medium.onnx"),
    ),
    policy_targets=(PolicyPatch("voice_policy.yaml", "enabled"),),
    requires_restart=False,             # backends lazy-load per turn; no device init at add
    _on_enable=_enable_voice,
)


# --- guardrails-local: guardrails-local extra + spaCy/Llama-Guard, flip only --
GUARDRAILS_LOCAL = Capability(
    id="guardrails-local",
    summary="Local PII (Presidio/spaCy) + Llama-Guard guardrail backends.",
    extras=("guardrails-local",),       # F19 extra (see Risks: today still in base deps)
    probe_imports=("presidio_analyzer", "llama_cpp", "spacy"),
    model_artifacts=(
        ModelArtifact(kind="spacy", ref="en_core_web_lg", dest="spacy/en_core_web_lg.flag"),
        ModelArtifact(kind="hf", ref="QuantFactory/Llama-Guard-3-1B-GGUF",
                      include="Llama-Guard-3-1B.Q4_K_M.gguf",
                      dest="Llama-Guard-3-1B.Q4_K_M.gguf"),
    ),
    # Guards are graph-conditional: load_policies reads enable_input_guard /
    # enable_output_guard (models.py:110-111). The flip is enough — no re-register.
    policy_targets=(
        PolicyPatch("guardrails_policy.yaml", "enable_input_guard"),
        PolicyPatch("guardrails_policy.yaml", "enable_output_guard"),
    ),
    # graph nodes are conditional on the flag; the loaded backends initialize on the
    # next turn. No hot re-register needed → no on_enable.
)


BUILTIN_CAPABILITIES: tuple[Capability, ...] = (
    GUARDRAILS_LOCAL, VOICE_LOCAL, SHELL, WEBFETCH,
)
```

> **Divergence flagged (see Risks):** the spec §5.4 table lists a `guardrails-local`
> *extra*, but today `presidio-analyzer`, `llama-cpp-python`, and the
> `en_core_web_lg` wheel are **base** dependencies ([`pyproject.toml:45-49`](../../pyproject.toml));
> only `voice-local` is a real extra ([`pyproject.toml:65-68`](../../pyproject.toml)).
> The descriptor names the extra by the F19 (hard-dep) target name; F21 must not ship
> until the F19 extras split lands, or `guardrails-local`'s `probe_imports` will always
> report `deps_present=True` (deps in base) and its `extras` will reference a
> non-existent extra. The spaCy artifact uses a sentinel `.flag` dest because spaCy
> installs the model as a pip package (no single file under the models dir);
> `detect` treats spaCy presence via `probe_imports` (`spacy.util.is_package`-style)
> rather than a file — see the Phase 3 note.

### `app/tools/bootstrap.py` (changed) — extract the re-register helper

The shell/webfetch conditional block ([`bootstrap.py:51-75`](../../app/tools/bootstrap.py))
is extracted into a `register_optional_tool(registry, profile, namespace)` helper
that both `build_local_registry` and the `on_enable` hooks call, so there is exactly
one place that knows "how shell/webfetch enter a registry."

```python
def register_optional_tool(registry: ToolRegistry, profile, namespace: str) -> None:
    """Register a policy-gated optional tool into a live registry, iff its policy is
    enabled. Single source of truth for the bootstrap conditional AND the F21
    on_enable hook. Idempotent: re-registering an already-present namespace is a no-op."""
    if namespace in registry.namespaces():       # idempotent guard
        return
    if namespace == "webfetch":
        wcfg = profile.load_webfetch_config() if profile else load_webfetch_config()
        if wcfg.enabled:
            from app.webfetch.tool import make_webfetch_tools
            for t in make_webfetch_tools(wcfg):
                registry.register(t, "webfetch")
    elif namespace == "shell":
        scfg = profile.load_shell_config() if profile else load_shell_config()
        if scfg.enabled:
            from app.tools.shell import make_shell_tool
            for t in make_shell_tool(scfg):
                registry.register(t, "shell")


def build_local_registry(store: BaseStore, profile=None) -> ToolRegistry:
    ...
    register_optional_tool(registry, profile, "webfetch")   # replaces the inline blocks
    register_optional_tool(registry, profile, "shell")
    return registry
```

`ToolRegistry` gains two small helpers used here and by `on_disable`:
`namespaces() -> set[str]` and `unregister_namespace(ns)` (drop a namespace's
descriptors from the live `_tools` dict). Both are pure dict operations on the
existing registry store.

## Integration points

| Where | Today | Change |
|---|---|---|
| [`app/tools/bootstrap.py:51-75`](../../app/tools/bootstrap.py) | inline `if wcfg.enabled` / `if scfg.enabled` register blocks | extract `register_optional_tool(registry, profile, ns)`; `on_enable` calls the same helper (re-register seam) |
| [`app/core/config.py:165-213`](../../app/core/config.py) | `load_webfetch_config` / `load_shell_config` / `load_voice_config` | **unchanged** — the manager flips the file these read |
| [`app/guardrails/policy_loader.py:10-20`](../../app/guardrails/policy_loader.py) | `load_policies` reads `enable_input_guard` / `enable_output_guard` | **unchanged** — guardrails flip targets these two keys |
| [`app/core/agent_profiles.py:177-190`](../../app/core/agent_profiles.py) | `load_shell_config` / `load_webfetch_config` / `load_voice_config` per-file fallback | **unchanged** — `read_policy_value` reuses `_resolve` for the current-state read |
| [`app/cli/startup.py:23,30-35,54-58`](../../app/cli/startup.py) | `spacy download` / `huggingface-cli download` / `piper.download_voices` to hard-coded paths | `_download_artifact` mirrors these three `subprocess` shapes, targeting `resolve_models_dir()` |
| `resolve_models_dir()` (F19, [`paths.py`](../../app/core/paths.py)) | added by F19 | the artifact root + `detect` presence check; `ctx.models_dir = resolve_models_dir()` |
| `resolve_config_layers()[0]` (F19) | added by F19 | the project layer the policy flip writes into; `ctx.layer_root` |
| [`app/tools/shell_audit.py:43-81`](../../app/tools/shell_audit.py) | shell audit JSONL + prod `tool_audit` | `app/capabilities/audit.py` mirrors the sink shape for capability ops |
| [`app/core/config.py:442-453`](../../app/core/config.py) `get_langfuse_handler` | Langfuse callback for the graph | a capability-op span per `add`/`remove` |
| [`app/commands/session.py:93-134`](../../app/commands/session.py) `rebuild_for_agent` | rebuilds registry+graph on `/agent` | the `ctx.rebuild` callback after `on_enable` (F23 wires the live session in) |

## Risks

- **In-process pip into the wrong interpreter (spec §9).** Could pollute a system
  Python. *Mitigation:* `can_pip` requires `not frozen` **and** a detected venv/pipx
  (`sys.prefix != sys.base_prefix or _is_pipx()`) **and** a writable `purelib` **and**
  network; otherwise guided. `_pip_install` uses `sys.executable -m pip` only, and the
  target string is `ziro[<registry-declared extras>]` — never an arbitrary or
  user/LLM-supplied package.
- **Frozen binary can't pip (spec §9).** `getattr(sys, "frozen", False)` → `can_pip`
  false → always guided. Models + policy are still handled; the binary user adds the
  extra in a venv install. A later re-check auto-completes.
- **Hot-load limits (spec §9).** Audio device init / native model load may need a
  fresh process. *Mitigation:* the `requires_restart` flag; the manager reports
  "added, restart to activate" instead of pretending it is live. `voice-local` is
  marked `requires_restart=False` because the backends lazy-load per turn (no device
  init at add time, `_MODEL_CACHE` in `app/voice/backends.py`); if a real device-init
  hang appears, flip it to `True`.
- **Policy rewrite loses comments/formatting (spec §9).** `_write_yaml` uses
  `ruamel.yaml` round-trip when importable (preserves comments), else stdlib
  `yaml.safe_dump` with a generated-by marker. ruamel is **optional** — not added to
  base deps; absence degrades to the marker write. Always writes the **project layer**
  so bundled defaults stay pristine.
- **Model-source security (spec §9).** Only the descriptor's pinned `hf` repo id /
  `url` / spaCy name / piper voice is downloaded; `sha256` verified when set. No
  user-supplied download targets reach `_download_artifact`.
- **Concurrency (spec §9).** A cap op mid-turn or two at once. *Mitigation:* a
  per-session `threading.Lock` — one op at a time. F23 runs the op in a Textual
  worker off the event loop; the lock serializes regardless of caller.
- **`guardrails-local` extra does not exist yet (real-code divergence).** Today the
  guardrails native deps are in **base** `dependencies`, not an extra
  ([`pyproject.toml:45-49`](../../pyproject.toml)); only `voice-local` is a real extra.
  The descriptor names the F19 (hard-dep) extra by its planned name. **F21 must land
  after the F19 extras split**, or guardrails' `add` references a missing extra and its
  `probe_imports` always pass. Documented as a hard-dep ordering constraint, not a code
  workaround.
- **spaCy model is a pip package, not a file.** Its `ModelArtifact.dest` is a
  sentinel; presence is really `probe_imports`/`spacy.util.is_package`. Keep the
  model-artifact entry for the *download* step but let `detect` lean on the import
  probe for spaCy (Phase 3).
- **Wrong-interpreter `huggingface-cli`.** `ensure_gguf` shells `huggingface-cli`
  (a PATH binary), not `sys.executable -m`. On a venv where the CLI is not on PATH the
  download fails. *Mitigation:* prefer `sys.executable -m huggingface_hub` form if the
  CLI is absent; surface the failure as a non-`ok` `Step`, never a silent pass.

## Acceptance criteria (spec §10, items 4–7)

1. **Capability status (§10.4).** `agent.capabilities.status()` (and `/capability
   list`) reports `deps_present` / `models_present` / `enabled` / `ready` for all four
   built-ins, with no heavy import (status is pure `find_spec` + path checks).
2. **Managed add (§10.5).** In a venv, `add("voice-local")` pip-installs the extra,
   downloads the Piper voice to `resolve_models_dir()`, flips `voice_policy.yaml`
   `enabled: true` in the project layer, builds the backends (`on_enable`), and reports
   `ready` — no reinstall, no manual step.
3. **Guarded fallback (§10.6).** In a frozen binary (or locked/offline env), `add`
   does **not** pip; it still downloads models, flips policy, returns the exact
   `ziro[<extra>]` command in `AddResult`, and reports `deps_pending`. A later
   `status`/`add` after the user installs the extra auto-completes to `ready`.
4. **Refactor parity (§10.7).** Shell/webfetch/voice/guardrails enable **and** disable
   through the manager with the same observable behavior as their current policy flags;
   with the manager unused, all four behave byte-identically (`build_local_registry`
   output unchanged when the manager never runs).
5. **Re-register parity.** After `add("shell")` (policy flipped on), `shell:run_shell`
   appears in the live `ToolRegistry` **exactly** as `build_local_registry` produces it
   for an agent whose `shell_policy.yaml.enabled` is true; same for `webfetch:web_fetch`.
6. **Only declared extras.** `add` for any capability passes **only** that
   capability's registry-declared `extras` to pip; no arbitrary package string is ever
   constructed.
7. **No regression (§10.10).** `mypy .` clean; `build_graph`, `AgentState`, and TUI
   widgets unchanged; the existing suite is green with the capability package present
   but unused.

## Testing (spec §11)

All detect/manager logic is pure path+import+subprocess math — test it with
`tmp_path`, monkeypatched `sys.frozen`/`find_spec`, and a fake pip/downloader, no
graph or real install needed.

- **Capability detect (§11).** Monkeypatch `importlib.util.find_spec` (deps
  present/absent), point `ctx.models_dir` at a `tmp_path` with/without the artifact
  (and a mismatched sha256), and write/omit the policy YAML → assert each
  `CapabilityState` field (`deps_present`, `models_present`, `enabled`, `ready`). Cover
  the no-extras caps (`shell`, `webfetch`) reporting `deps_present=True` with empty
  `probe_imports`.
- **Manager add (auto) (§11).** Inject a fake `_pip_install` runner + fake
  `_download_artifact` → assert the **step order** is `pip → model → policy → hotload`,
  that the pip target is exactly `ziro[voice-local]` (only declared extras), and
  that `on_enable` fired (registry has the namespace / backend built) and `ctx.rebuild`
  was called.
- **Manager add (guided) (§11).** Monkeypatch `sys.frozen = True` (or force
  `can_pip=False` via a non-writable `purelib` / offline `_network_reachable`) → assert
  **no** pip call, models + policy steps still ran, the exact command is in the result,
  and the state is `deps_pending`. Then flip `find_spec` to present and re-run `status`
  → asserts auto-complete to deps-present.
- **Refactor parity (§11).** Enable shell/webfetch via the manager against a temp
  project layer; assert `shell:run_shell` / `webfetch:web_fetch` appear in a freshly
  `build_local_registry`-built registry **identically** (same descriptor set) to the
  manager-driven `on_enable` re-registration. `unregister_namespace` removes them on
  `remove`.
- **Policy round-trip.** `_apply_policy(on=True)` then `read_policy_value` reads back
  `on_value`; an existing file's other keys + (with ruamel) comments survive; the
  stdlib path writes the generated-by marker.
- **Env detection.** Parametrize `sys.prefix`/`base_prefix`, `PIPX_HOME`,
  `getattr(sys,"frozen")`, a monkeypatched `_site_packages_writable` and
  `_network_reachable` → assert the `can_pip` truth table.
- **Audit + Langfuse.** `add`/`remove` write a JSONL record at
  `data/audit/capability-audit.jsonl` with the step list; a Langfuse-handler stub
  records one span; a failing sink never raises into the op.
- **Cross-platform (Windows).** `_pip_command` / `_pip_install` use `sys.executable`
  (works under Windows venvs); `_download_artifact`'s `piper`/`spacy` `python -m` forms
  are interpreter-relative; assert the pip target string quoting works under both
  shells. No `taskkill`/process-tree concern here (no long-lived child).
- **Verification gate.** `mypy .` clean; full `pytest tests/` green with the package
  present and unused (no-regression).

## Phased task checklist

- [ ] **Phase 1 — Models + registry + detect (pure, fully unit-testable).**
  - [ ] `app/capabilities/models.py` — `Capability`, `ModelArtifact`, `PolicyPatch`,
        `CapabilityState`, `InstallEnv`, `Step`, `AddResult`, `RemoveResult`,
        `CapabilityInstallError`; the pure `detect()` default + `_artifact_present`.
  - [ ] `app/capabilities/context.py` — `CapabilityContext` (registry/profile/store/
        models_dir/layer_root/rebuild).
  - [ ] `app/capabilities/registry.py` — `CapabilityRegistry`,
        `build_capability_registry`, `_load_entrypoint_capabilities` (no-op seam).
  - [ ] `app/capabilities/__init__.py` — re-export the public types.
  - [ ] `tests/test_capabilities.py` — detect with monkeypatched `find_spec`, tmp
        models dir (+ sha256 mismatch), policy-yaml round-trip; registry get/all/seam.

- [ ] **Phase 2 — Manager add/remove/status (env-detection + fake pip/downloader + policy round-trip).**
  - [ ] `app/capabilities/manager.py` — `CapabilityManager` (lock, `status`, `add`,
        `remove`), `_detect_env` (`frozen`/`in_venv`/`pip_writable`/`network`),
        `_pip_install` (`sys.executable -m pip`, declared extras only), `_pip_command`,
        `_download_artifact` (hf/spacy/piper/url mirroring `startup.py`), `_apply_policy`
        + `read_policy_value` + the YAML read-modify-write helpers (ruamel-optional).
  - [ ] add(auto) test: step order `pip → model → policy → hotload`, only declared
        extras; add(guided) test: `sys.frozen` → no pip, command returned, deps_pending,
        re-detect auto-complete; env-detection truth table.

- [ ] **Phase 3 — Refactor the four into descriptors + bootstrap re-register hooks + parity tests.**
  - [ ] `app/tools/bootstrap.py` — extract `register_optional_tool(registry, profile,
        ns)`; `build_local_registry` calls it for `webfetch`/`shell`; add
        `ToolRegistry.namespaces()` + `unregister_namespace(ns)`.
  - [ ] `app/capabilities/builtins.py` — `BUILTIN_CAPABILITIES`: `shell` / `webfetch`
        (no extras, re-register via the helper), `voice-local` (extra + Piper artifact +
        `make_stt_backend`/`make_tts_backend` `on_enable`), `guardrails-local` (extra +
        spaCy/Llama-Guard artifacts + `enable_*_guard` flips, no on_enable).
  - [ ] Special-case spaCy `detect` to lean on `spacy.util.is_package` rather than a
        file dest.
  - [ ] Refactor-parity tests: `add("shell")`/`add("webfetch")` → tool appears in the
        live registry exactly as `build_local_registry` produces; `remove` drops it;
        manager-unused path byte-identical.

- [ ] **Phase 4 — Audit + Langfuse + guided-fallback hardening + cross-platform.**
  - [ ] `app/capabilities/audit.py` — JSONL sink (`capability-audit.jsonl`) + prod
        `tool_audit` row mirroring `shell_audit.py`; Langfuse span per op; never raises.
  - [ ] Guided-fallback hardening: non-`ok` `Step` on a download/pip failure (never a
        silent pass); `huggingface-cli` absence → `sys.executable -m huggingface_hub`
        fallback; offline/`pip_writable` false → guided.
  - [ ] Cross-platform (Windows): `sys.executable -m pip`/`-m piper`/`-m spacy`;
        pip-target quoting; `_site_packages_writable` via `sysconfig.purelib`.
  - [ ] `docs/capabilities.md`: the add/remove/status model + guided UX + the
        F19 extras-split ordering constraint. `mypy .` clean; full suite green.
```