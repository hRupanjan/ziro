# DeepAgent as SDK + CLI — Capability Plane & Flavours

> **Spec** · 2026-06-26 · Architecture **A** (Core/SDK/CLI + Capability plane)
> Extends **F19** (Installable Package + Project Config). Introduces a new
> **Track H — Embeddability & Extensibility** with four feature cards
> (**F20–F23**). Hard substrate: F19 layered config + extras split, F14 command
> system, F12 TUI/`TurnRunner`, and the four features refactored into the
> capability registry (F10 shell, F11 voice, guardrails, F-webfetch).

## 1. Problem

DeepAgent today is a **repo-anchored runtime terminal**. F19 makes it an
installable, project-based CLI. The remaining gap, from the goal:

1. **Library shape.** It must be consumable as an **importable Python SDK** *and*
   the CLI — both over one core — so anyone can embed the agent loop in their own
   codebase, not just run a terminal.
2. **Flavours.** Different preset bundles per need (research, coder, minimal,
   voice-assistant, guarded), scaffoldable and runtime-switchable.
3. **Post-install capability add.** A user who installed without voice models or
   guardrails must be able to **add that capability later via a command or a
   button click** — pull the pip extra, download models, flip the policy — with
   no full reinstall and no manual choreography (beyond a guarded fallback when
   the environment forbids in-process install).

Today those capabilities (voice, guardrails, shell, webfetch) each hard-code
their own policy file, optional dependency group, and model-download path
separately. There is no uniform "add this capability now" surface, and there is
no programmatic API — `app.*` is an application, not a published library.

## 2. Locked decisions (do not relitigate)

| # | Decision | Choice |
|---|---|---|
| 1 | Library shape | **Both SDK + CLI** over one core. CLI is a thin client of the SDK. |
| 2 | Capability install | **Managed, with guard rails.** Auto in-process when the env allows (venv/pipx, not frozen, network up); detect frozen-binary/locked/offline and fall back to a guided "run this" flow that still does what it can (model download + policy flip) and auto-completes once deps appear. Never silent-fail. |
| 3 | Flavour model | **Capability preset bundle** — a named manifest of agents + enabled capabilities + policies. Scaffold via `init --flavour`; switch at runtime. |
| 4 | Capability scope | **Refactor the existing four (voice, guardrails, shell, webfetch) into one Capability registry.** One uniform add/remove/status surface. |
| 5 | Architecture | **A — Core/SDK/CLI + Capability plane.** Entry-point plugin discovery (B) is left as a forward-compatible seam, not built now. |

## 3. Architecture

```
        Consumer codebase                       deepagent CLI (F19 main_cli)
        import deepagent                          TUI / REPL / -p
              │                                          │
              ▼                                          ▼
        ┌──────────────────────────────────────────────────────────┐
        │  SDK FACADE  (public `deepagent/` package, semver'd)       │
        │    DeepAgent · CapabilitiesHandle · types re-export        │
        └───────────────┬───────────────────────┬───────────────────┘
                        │                        │
                        ▼                        ▼
        ┌──────────────────────────┐   ┌──────────────────────────────┐
        │  CORE (app/, private)    │   │  CAPABILITY PLANE             │
        │   AgentProfile           │   │   app/capabilities/           │
        │   build_graph            │   │     models  (Capability)      │
        │   TurnRunner (F12 core)  │   │     registry (built-ins +     │
        │   ToolRegistry           │   │               entry-point seam)│
        │   store / checkpointer   │   │     manager  (add/remove/     │
        └──────────────────────────┘   │               status, guarded)│
                        ▲               └───────────────┬──────────────┘
                        │                               │ flips policies,
                        │                               │ downloads models,
                        │                               │ hot-loads
        ┌───────────────┴───────────────┐               ▼
        │  FLAVOURS  (flavours/<n>.yaml) │      voice / guardrails /
        │   bundle agents + capabilities │      shell / webfetch
        │   + policies; F19 layered      │      (each = a Capability
        │   config; init + /flavour      │       descriptor)
        └────────────────────────────────┘
```

Everything new sits **above** the graph. `build_graph`, `AgentState`, and the
Textual TUI widgets are not rewired — the SDK wraps the existing `TurnRunner`
core, and the capability manager only flips policy files (which the existing
loaders already read) and re-registers tools/backends through existing seams.

## 4. Layering — Core / SDK / CLI (F20)

### 4.1 SDK facade — public `deepagent/` package

A new top-level package `deepagent/` (distinct from the private `app/`) is the
**only** stable, documented, semver'd surface. Internals stay in `app.*`.

```python
# deepagent/__init__.py  (public API)
from deepagent.agent import DeepAgent
from deepagent.capabilities import CapabilitiesHandle
from deepagent.types import TurnResult, CapabilityState, FlavourInfo

__all__ = ["DeepAgent", "CapabilitiesHandle", "TurnResult",
           "CapabilityState", "FlavourInfo"]
```

`DeepAgent` wraps the same path the CLI uses: resolve an `AgentProfile`
(by `agent=` or `flavour=`), build the graph, drive turns through the **F12
`TurnRunner`** (already the shared turn core). No new turn logic.

> **Reconciled with real code (F20 plan).** The signatures below are corrected
> against `app/cli/runner.py`: attachments are **file-path strings**
> (`TurnRunner.make_human(raw_text, attach: list[str] | None)`) — there is no
> `Attachment` type; `StreamEvent` is the core's plain event **dict**
> (`{"type": "token"|"state", ...}` from `runner.py`), aliased as
> `dict[str, Any]`, not a new dataclass; there is **no `config_layers` constructor
> arg** — layer resolution is F19's concern inside `paths.py`/`AgentProfile`. The
> turn core is **async** (`TurnRunner.session()` is an async context manager over
> async sqlite/postgres savers), so the documented sync API (`chat`, `__enter__`)
> wraps it via a private daemon event loop (the TUI's existing `main.py` pattern);
> `__aenter__`/`__aexit__` are also provided.

```python
class DeepAgent:
    def __init__(self, *, user: str, agent: str | None = None,
                 flavour: str | None = None, thread: str | None = None,
                 model: str | None = None):
        # resolve profile (flavour selects default agent + capability set),
        # build registry + graph, construct a TurnRunner.

    # --- sync + async turn API (both delegate to TurnRunner) ---
    def chat(self, message: str, *, attach: list[str] | None = None) -> str: ...   # attach = file paths
    async def achat(self, message: str, **kw) -> str: ...
    def stream(self, message: str, **kw) -> Iterator[dict]: ...     # StreamEvent = dict[str, Any]
    async def astream(self, message: str, **kw) -> AsyncIterator[dict]: ...

    # --- capability + flavour control ---
    @property
    def capabilities(self) -> CapabilitiesHandle: ...
    def use_flavour(self, name: str) -> None: ...      # rebuild like rebuild_for_agent

    # --- advanced: embed as a sub-graph in the consumer's own LangGraph ---
    @property
    def graph(self): ...                               # the compiled graph
    def as_runnable(self): ...                          # a Runnable for composition

    def __enter__(self) -> "DeepAgent": ...            # opens store/checkpointer
    def __exit__(self, *exc) -> None: ...              # closes them
```

The **embeddable-component** path (mount in an existing LangGraph/FastAPI app) is
served by `.graph` / `.as_runnable()` — no separate abstraction; the compiled
graph is already a LangGraph `Runnable`.

### 4.2 CLI becomes an SDK client

The SDK and the CLI share **one core**: `TurnRunner` + `print_once` in
`app/cli/runner.py`. The SDK *wraps* that core; the front-ends (the `ChatSession`
REPL, the background-loop TUI) keep their existing rendering and drive the **same**
core. So "CLI rides the SDK" is satisfied via the **shared core**, not by literally
constructing a `DeepAgent` in every front-end — which keeps the `-p`/`--json` byte
contract (§9, §10.2) untouched. This is a **re-wire, not a rewrite**: the SDK owns
"profile → graph → TurnRunner" for embedders; the CLI owns rendering. (F20 plan
divergence #5, confirmed acceptable.)

### 4.3 Packaging

`pyproject.toml` exposes `deepagent` as the importable package alongside the
console script. The wheel ships `app/`, `deepagent/`, bundled `app/agents/`,
`skills/`, and bundled `flavours/`. Public import = `deepagent`; the entry point
stays `deepagent = "app.main:main_cli"` (F19).

## 5. Capability plane (F21)

New package `app/capabilities/`.

### 5.1 `models.py` — the descriptor

```python
@dataclass(frozen=True)
class ModelArtifact:
    kind: Literal["hf", "url"]
    ref: str                       # hf repo id, or a pinned URL
    dest: str                      # relative to resolve_models_dir()
    sha256: str | None = None      # verified when present

@dataclass(frozen=True)
class PolicyPatch:
    policy_file: str               # e.g. "voice_policy.yaml"
    key: str                       # dotted key, e.g. "enabled"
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
    def ready(self) -> bool: return self.deps_present and self.models_present and self.enabled

@dataclass(frozen=True)
class Capability:
    id: str                        # "voice-local", "guardrails-local", "shell", "webfetch"
    summary: str
    extras: tuple[str, ...]        # pip extras, e.g. ("voice-local",) → deepagent[voice-local]
    probe_imports: tuple[str, ...] # modules whose import-availability = deps_present
    model_artifacts: tuple[ModelArtifact, ...] = ()
    policy_targets: tuple[PolicyPatch, ...] = ()
    requires_restart: bool = False
    # hot-load hooks (no-op default); receive the live session/registry context
    def on_enable(self, ctx: "CapabilityContext") -> None: ...
    def on_disable(self, ctx: "CapabilityContext") -> None: ...
    def detect(self, ctx: "CapabilityContext") -> CapabilityState: ...
```

`detect()` default implementation: `deps_present` = every `probe_imports` module
importable (function-local probe via `importlib.util.find_spec`, no heavy
import); `models_present` = every artifact dest exists (and checksum matches when
given); `enabled` = the `policy_targets` flags read on. Capabilities with no
extras (e.g. `shell`, `webfetch` — pure-stdlib/httpx) report `deps_present=True`
always; their "add" is policy-flip + tool re-registration only.

### 5.2 `registry.py`

```python
class CapabilityRegistry:
    def __init__(self): self._caps: dict[str, Capability] = {}
    def register(self, cap: Capability) -> None: ...
    def get(self, id: str) -> Capability: ...
    def all(self) -> list[Capability]: ...

def build_capability_registry() -> CapabilityRegistry:
    reg = CapabilityRegistry()
    for cap in BUILTIN_CAPABILITIES:          # voice, guardrails, shell, webfetch
        reg.register(cap)
    _load_entrypoint_capabilities(reg)        # SEAM: importlib.metadata
                                              # group "deepagent.capabilities" — no-op until
                                              # a third-party package ships one (forward-compat to B)
    return reg
```

### 5.3 `manager.py` — managed, with guard rails

```python
class CapabilityManager:
    def __init__(self, registry, ctx: CapabilityContext): ...

    def status(self, id: str | None = None) -> dict[str, CapabilityState]: ...

    def add(self, id: str, *, mode: Literal["auto","guided"] = "auto") -> AddResult:
        cap = self.registry.get(id)
        with self._lock:                                  # one cap op per session
            env = self._detect_env()                      # InstallEnv
            steps: list[Step] = []
            # 1) deps
            if not cap.detect(self.ctx).deps_present and cap.extras:
                if env.can_pip and mode == "auto":
                    steps.append(self._pip_install(cap.extras))   # python -m pip into THIS venv
                else:
                    steps.append(Step.guided(self._pip_command(cap.extras)))
            # 2) models (always attempt — works even in guided mode)
            for art in cap.model_artifacts:
                steps.append(self._download_artifact(art))        # → resolve_models_dir()
            # 3) policy flip (always — cheap, local)
            for patch in cap.policy_targets:
                steps.append(self._apply_policy(patch, on=True))
            # 4) hot-load if deps now present and not restart-bound
            state = cap.detect(self.ctx)
            if state.deps_present and not cap.requires_restart:
                cap.on_enable(self.ctx); steps.append(Step.hotload())
            return AddResult(cap.id, cap.detect(self.ctx), steps, env)

    def remove(self, id: str, *, purge_models: bool = False,
               uninstall: bool = False) -> RemoveResult: ...
```

- **Env detection** (`_detect_env`): `frozen = getattr(sys, "frozen", False)`;
  `in_venv = sys.prefix != sys.base_prefix or _is_pipx()`; `pip_writable` =
  the active interpreter's site-packages is writable; `network` = a cheap reach
  check. `can_pip = (not frozen) and in_venv and pip_writable and network`.
- **`_pip_install`**: `subprocess` `[sys.executable, "-m", "pip", "install",
  f"deepagent[{','.join(extras)}]"]`, output captured and surfaced; failures
  raise a typed `CapabilityInstallError` (never silent). **Only** registry-declared
  extras are ever passed — no arbitrary package string.
- **`_download_artifact`**: reuse the `startup.py` downloader, targeting
  `resolve_models_dir()` (F19); checksum when `sha256` set.
- **`_apply_policy`**: read-modify-write the target policy YAML in the chosen
  layer (default project `./.deepagent/agents/<id>/<file>` or layer root),
  preserving comments where practical (ruamel if available, else stdlib + a
  generated-marker).
- **Guided fallback**: when `can_pip` is false, `add` still downloads models and
  flips policy, returns the exact pip command in `AddResult`, and marks the
  capability "deps pending". The next `status`/`add` re-detects, so once the user
  runs the printed command (or reinstalls with the extra) it auto-completes.
- **Audit + telemetry**: every op writes to `data/audit/` (reuse the F10 shell
  audit sink shape) and emits a Langfuse span.

### 5.4 Refactor the existing four

Each ships a descriptor (in `app/capabilities/builtins.py`, importing each
feature's existing config + load functions):

| Capability | extras | models | policy_target(s) | on_enable |
|---|---|---|---|---|
| `guardrails-local` | `guardrails-local` *(see ordering note)* | spaCy `en_core_web_lg` *(pip package — detect via `spacy.util.is_package`, not a file)*, Llama-Guard GGUF | `guardrails_policy.yaml: enable_input_guard` **and** `enable_output_guard` (two patches — there is no single `enabled` key) | (guards are graph-conditional; flip is enough, no hook) |
| `voice-local` | `voice-local` | faster-whisper, Piper voices | `voice_policy.yaml: enabled` | build STT/TTS backends (`requires_restart=False` — backends are lazy `_MODEL_CACHE`; flip to `True` only if a backend needs an eager native init) |
| `shell` | — | — | `shell_policy.yaml: enabled` | re-register `run_shell` in the live registry |
| `webfetch` | — | — | `webfetch_policy.yaml: enabled` | re-register `web_fetch` |

> **Reconciled with real code (F21 plan).**
> 1. **Guardrails enable is two keys.** `PolicyConfig` (`app/guardrails/models.py`)
>    has `enable_input_guard` / `enable_output_guard`, **not** an `enabled` field —
>    the descriptor emits two `PolicyPatch`es.
> 2. **`guardrails-local` extra does not exist yet.** Today only `voice-local` is a
>    dependency group; `presidio-analyzer` / `llama-cpp-python` / the
>    `en_core_web_lg` wheel are still **base** deps. **F21 must land after F19's
>    extras split** (Phase 3), or the guardrails descriptor's `probe_imports`
>    always report `deps_present=True` and its `extras` point at a missing extra.
> 3. **spaCy model is a pip package**, so `detect()` checks `spacy.util.is_package`
>    via `probe_imports`, not a file on disk.
> 4. **`huggingface-cli` is a PATH binary** in `startup.py`; the manager prefers a
>    `sys.executable -m huggingface_hub` invocation so a fresh venv without the CLI
>    on PATH still works.

Their default-off posture, policy loaders, and function-local heavy imports are
**unchanged** — the manager is a new front door over the same switches. `shell`
and `webfetch` re-register through `build_local_registry`'s existing conditional
path. That path is currently an **inline `if cfg.enabled:` block**, so F21 extracts
a reusable `register_optional_tool()` helper (plus `ToolRegistry.namespaces()` /
`unregister_namespace()` for the disable path) that both `bootstrap.py` and the
`on_enable`/`on_disable` hooks call — the spec's "calls the same registration"
becomes a small refactor, not a copy.

### 5.5 `CapabilityContext`

A small handle the manager/hooks receive, carrying what hot-load needs without
the manager reaching into globals: the active `ToolRegistry`, the `AgentProfile`,
the resolved config layer to write policy into, and a callback to rebuild the
session's bound tools/graph (the same rebuild `/agent` and `/model` already do).

## 6. Flavours (F22)

### 6.1 Manifest

```yaml
# flavours/research.yaml
name: research
description: Factual research aide — web fetch + shell, lighter guardrails.
default_agent: researcher
agents: [researcher]                 # which bundled/extra agents to include
capabilities: [webfetch, shell]      # capability ids to enable
policies:                            # optional inline policy overrides
  researcher/guardrails_policy.yaml:  # two real keys (no single `enabled`)
    enable_input_guard: false
    enable_output_guard: false
model: null                          # optional default model id
```

> **Reconciled with real code (F22 plan).** The real agent ids are `default`,
> `researcher`, `researcher_docker`, `life_coach` — there is **no** dedicated
> `coder` or `voice-assistant` agent. So those flavours set `default_agent` to an
> existing agent and express their framing through `capabilities` + `policies`:
> `coder` → `default_agent: researcher` (shell + webfetch on); `voice-assistant` →
> `default_agent: default` (voice-local on); `guarded` → `default_agent: default`
> (guardrails on). Only the `default_agent:` line changes if real `coder`/
> `voice-assistant` agents are added later.

Bundled flavours: `minimal` (text core only), `research`, `coder` (shell +
webfetch, on `researcher`), `voice-assistant` (voice-local, on `default`),
`guarded` (guardrails-local on). Stored in the F19 layer chain
(`<layer>/flavours/<name>.yaml`); a project can ship or override a flavour.

### 6.2 Resolution + selection

- `FlavourManifest` loader added to `agent_profiles.py`, walking
  `resolve_config_layers()` (F19), most-specific wins — identical to how agents
  resolve.
- `DeepAgent(flavour=...)` and `deepagent --flavour ...` pick a flavour: its
  `default_agent` becomes the active profile; its `capabilities` are ensured via
  the manager (auto/guided); its `policies` apply as overrides.
- `deepagent init --flavour coder` scaffolds `./.deepagent/` seeded from the
  flavour (agents + policy stubs), recording the selected capabilities and running
  a managed `add` for each.
- `/flavour use <name>` at runtime: apply the capability set + swap default agent,
  then rebuild the session (reuse `ChatSession.rebuild_for_agent`).

## 7. CLI / TUI surface — "command or button click" (F23)

### 7.1 Commands (F14 registry)

- `/capability list` — table: id × deps × models × enabled × ready.
- `/capability status <id>` — detail + guided steps if pending.
- `/capability add <id>` / `/capability remove <id>` — drive the manager.
- `/flavour list` / `/flavour use <name>`.

`chat_once` recognizes the same (non-interactive: `add` runs in auto mode, prints
the `AddResult`; never prompts).

### 7.2 TUI Capability panel

A new `ModalScreen` mirroring the **F17 MCP-panel** pattern
(`app/tui/mcp_panel.py`): rows = capability × live state, each with `[Add]` /
`[Remove]` buttons. A button press runs `manager.add` in a **Textual worker**
(off the event loop), shows a spinner during pip/download, and on a locked/frozen
env opens a **guided modal** (the exact command to run + a "re-check" button).
The footer shows the active flavour. This is the literal "button click adds a
capability" the goal asks for. `/capability` opens the panel in the TUI, prints
the table in the REPL.

## 8. Roadmap placement — Track H · Wave 7

New **Track H — Embeddability & Extensibility**. Hard substrate: **F19**
(layered config + extras split), **F14** (commands), **F12** (TUI/`TurnRunner`),
plus the four refactored features (**F10 shell, F11 voice, guardrails,
F-webfetch**).

| Card | Title | Hard deps | Size |
|---|---|---|---|
| **F20** | SDK Facade & Core/CLI split | F12 (TurnRunner), F19 | L |
| **F21** | Capability Registry & Manager (+ refactor the four in) | F19, F14, the four features | XL |
| **F22** | Flavours (manifest + init + runtime switch) | F21, F19 | M |
| **F23** | Capability TUI panel + commands | F21, F20, F12, F14 | M |

Sequencing within Track H: **F20 ∥ F21** (independent; F20 owns `deepagent/` +
the CLI re-wire, F21 owns `app/capabilities/`), then **F22** (needs the manager),
then **F23** (needs the manager + the SDK-backed session). Track H is fully
parallel with Tracks A–G — it adds packages and re-points front doors; it changes
**no graph topology and no `AgentState`**.

## 9. Risks & mitigations

- **In-process pip into the wrong interpreter.** Could pollute a system Python.
  *Mitigation:* `can_pip` requires a detected venv/pipx with a writable
  site-packages and not-frozen; otherwise guided. `python -m sys.executable` pip
  only; **only registry-declared extras** ever passed.
- **Frozen binary can't pip.** *Mitigation:* `sys.frozen` → always guided; the
  binary user adds the extra in a venv install. Models + policy still handled.
- **Hot-load limits.** Some deps (audio device init, native model load) may need
  a fresh process. *Mitigation:* `requires_restart` flag; manager reports "added,
  restart to activate" instead of pretending it's live.
- **Concurrency.** A capability op mid-turn, or two at once. *Mitigation:* a
  per-session lock; one op at a time; add-during-turn queues to the boundary.
- **Policy-file rewrites lose comments/formatting.** *Mitigation:* ruamel.yaml
  round-trip when present; else stdlib write with a generated-by-marker; always
  into the project layer so bundled defaults stay pristine.
- **Security of model sources.** *Mitigation:* pinned hf repo ids / URLs in the
  descriptor, `sha256` verified when set; no user-supplied download targets.
- **SDK surface drift.** *Mitigation:* `deepagent/` is the only public package,
  semver'd; `app.*` documented as internal; a surface test pins `__all__`.
- **CLI re-wire regressions.** *Mitigation:* `TurnRunner` already the shared core;
  the re-wire keeps `-p`/JSON output byte-identical (F12 contract); snapshot tests.

## 10. Acceptance criteria

1. **SDK works standalone.** In a fresh venv with the wheel installed,
   `from deepagent import DeepAgent; DeepAgent(user="u").chat("hi")` returns a
   reply — no terminal, no repo checkout.
2. **CLI rides the SDK.** `deepagent`, the TUI, and `chat_once` all construct via
   the SDK path; `-p "msg"` / `--json` output is byte-identical to F12.
3. **Embeddable.** `DeepAgent(...).graph` / `.as_runnable()` mounts in a host
   LangGraph and runs a turn.
4. **Capability status.** `/capability list` (and `agent.capabilities.status()`)
   reports deps/models/enabled/ready for all four built-ins.
5. **Managed add.** In a venv, `add voice-local` pip-installs the extra, downloads
   the models, flips `voice_policy.yaml`, hot-loads the backends, and reports
   ready — no reinstall, no manual step.
6. **Guarded fallback.** In a frozen binary (or locked env), `add` does not pip;
   it downloads models, flips policy, and returns the exact command; a later
   re-check auto-completes once deps are present.
7. **Refactor parity.** Shell/webfetch/voice/guardrails enable+disable through the
   manager with the same observable behavior as their current policy flags; with
   the manager unused, behavior is unchanged.
8. **TUI button.** The capability panel adds/removes a capability from a button,
   off the event loop, with a guided modal on a locked env.
9. **Flavours.** `init --flavour coder` scaffolds a runnable project with the
   coder agent + its capabilities; `/flavour use research` switches at runtime;
   bundled flavours resolve through the F19 layer chain.
10. **No regression.** `mypy .` clean; `build_graph`, `AgentState`, and TUI
    widgets unchanged; existing suite green.

## 11. Testing

- **Capability detect** — fake `sys.frozen`, `find_spec` monkeypatch, tmp model
  dir, policy-yaml round-trip → assert each `CapabilityState` field.
- **Manager add (auto)** — fake pip runner + fake downloader → asserts the step
  order (pip → models → policy → hotload) and that only declared extras are passed.
- **Manager add (guided)** — `sys.frozen` true → no pip call, models+policy done,
  exact command returned, "deps pending" state.
- **Refactor parity** — enable shell/webfetch via the manager; assert the tool
  appears in the live registry exactly as the bootstrap path produces.
- **Flavour resolve/switch** — layered manifest resolution; `use_flavour` swaps
  agent + applies capabilities (manager mocked).
- **SDK smoke** — `DeepAgent(...).chat()` one turn against a stub LLM; `.graph`
  is a compiled Runnable.
- **CLI parity** — `-p`/JSON output matches the F12 golden.
- **Verification gate** — `mypy .` clean; full suite green.
