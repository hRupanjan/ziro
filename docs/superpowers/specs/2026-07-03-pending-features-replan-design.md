# Pending-Features Replan — F19 + Track H (F20–F23)

> **Spec** · 2026-07-03 · Replan of the pending roadmap items against the
> post-F24/F25/F26/F27 codebase (LLM adapter layer, reactive TUI, torch-free
> shell, bash-parity shell, `.agent.md` subagents, `openrouter_catalog`).
> Plans `docs/planning/19..23-*.md` were written 2026-06-26 and have drifted;
> this spec records the audit findings ("crevices"), the locked decisions, the
> rescopes, and the new sequencing. Each plan carries a banner pointing here.

## 1. Status corrections

- **F25 Background MCP Connect — SHIPPED.** `_mcp_task` / `_connect_mcp` /
  `startup_status` in `app/cli/runner.py:212-259`; footer indicator
  `app/tui/widgets.py:539`. ROADMAP/planning README previously listed it as
  pending.
- **F19 — already PARTIAL.** `[project.scripts]` exists: `ziro =
  "app.main:main"` (`pyproject.toml:83-86`; also `ziro-once`, `manage-agents`).
  The plans' premise that a `main_cli` entry point "will be added" is stale —
  the script name is taken and wired to `main`. Layered config, `ziro init`,
  extras split, wheel data-files, and any trust mechanism are absent.
- **Track H (F20–F23) — not started.** No `ziro/` package, no
  `app/capabilities/`, no `flavours/`, no capability panel.

Pending work therefore = **F19 (remainder) + F20–F23**.

## 2. Locked decisions (2026-07-03)

| # | Decision | Choice |
|---|---|---|
| 1 | Standalone binaries | **Deferred to backlog** (out of F19). pipx/PyPI only. Binaries need a separate design once "semantic search optional" is decided — the current base RAG hard-requires torch/transformers, which the planned PyInstaller `excludes` strip (C4). |
| 2 | Project-layer trust | **Prompt + narrow-only.** First interactive run in a new directory prompts to trust it (recorded in `~/.ziro/trusted.json`, path + config hash). Untrusted: MCP `stdio` servers, `hooks.yaml` shell hooks, repo `.env`, and any permission **widening** from the project layer are ignored; personas/policies that only narrow permissions still load. Headless default = untrusted. |
| 3 | Guardrails degrade after extras split | **Fail-closed.** `enable_input_guard`/`enable_output_guard` on + deps missing → the turn refuses with a clear message naming the fix (`ziro capability add guardrails-local`). A configured guard that cannot run blocks; it never silently waves traffic through. |
| 4 | F19 shape | **Split into F19a/b/c (+ deferred d)** — see §4. |

## 3. Crevices (audit findings) and resolutions

Four parallel code audits (shipped-state verify; plan-vs-code drift for 19,
20/21, 22/23) produced these. Ranked by severity.

### C1 — No trust boundary for project-layer config *(security)*

`cd anydir && ziro` with layered `./.ziro/` discovery executes
attacker-controlled input with no gate:

- `mcp_servers.yaml` `transport: stdio` launches arbitrary `command` at startup
  (`app/tools/mcp_client.py:72-88`);
- `hooks.yaml` `shell:` hooks run via `subprocess.run`
  (`app/hooks/callables.py:57`);
- `permissions.yaml` can ship `default_action: allow` + `allow: [shell:*]` —
  auto-approved shell;
- `load_dotenv()` with no path (`app/core/config.py:12`) loads any repo's `.env`.

No trust mechanism exists in code or in plan 19. **Resolution:** decision #2
(trust store + narrow-only merge rule) becomes a hard requirement of **F19b**.
Merge rule everywhere: a project layer may *narrow* permissions, never widen,
unless the directory is trusted.

### C2 — `PROJECT_ROOT` plays three incompatible roles

One constant = bundled-code root, **confinement root** (fs tools
`app/fs/tools.py:29`; ShellGate `app/tools/shell.py:263`), and data anchor.
Installed via pipx, `PROJECT_ROOT` = site-packages → fs/shell tools confine to
site-packages. Additionally, several paths bypass `DATA_DIR` with CWD-relative
literals: `./data/memories.db` (`app/memory/store.py:93,101`),
`./data/checkpoints.db` (`app/memory/checkpointer.py:19`), FAISS
`./data/faiss_*` (`app/rag/retriever.py:36`, `app/rag/indexer.py:10`),
`./skills` (`app/rag/retriever.py:14`, `skills/loader.py:11`), GGUF
`models/...` (`app/cli/startup.py:7,34`), TUI logs (`app/main.py:436-438`).

**Resolution:** **F19a** introduces three resolvers — `PACKAGE_ROOT` (bundled
defaults), `WORKSPACE_ROOT` (the cwd project; the confinement anchor for
fs/shell/rag), `USER_ROOT` (`~/.ziro`) — and repoints every literal through
them in one sweep. In dev (repo checkout) all three collapse to the repo root:
zero behavior change. `app/fs/tools.py` and `app/tools/shell.py` join the F19
change set (the old plan omitted both).

### C3 — Data partition per-project vs per-user was undefined

| per-project (`<workspace>/.ziro/data`) | per-user (`~/.ziro`) |
|---|---|
| `checkpoints.db` (threads) | `memories.db` (user-keyed facts follow the user) |
| FAISS indexes (embedding-space-pinned) | **`mcp_oauth/` tokens (secrets must never sit inside a repo)** |
| indexed rag docs | `model_catalog.json` (global OpenRouter cache) |
| `audit/` (shell audit) | `ui_prefs.json`, `models/` (GGUF, Piper voices) |
| `logs/` | HF hub cache (stays at `~/.cache/huggingface`; `ensure_embeddings` targets it — outside every layer, now documented) |

Migration: dev repo `./data/` stays in place (the dev workspace *is* the
project); no bulk copy — `checkpoints.db` is ~378 MB, the old plan's
"copy on `ziro migrate-data`" is dropped in favor of leave-in-place + fresh
dirs for new workspaces.

### C4 — Frozen binaries conflict with base torch → deferred

Planned PyInstaller spec `excludes=["torch","transformers"]`, but base RAG
hard-requires them (`app/core/embeddings.py:51-55`; torch / transformers /
sentence-transformers / faiss are base deps). `main.py:_defer_transformers`
is a *deferral* that assumes the package exists; the HF model cache lives
outside both `_MEIPASS` and `.ziro/`. **Resolution:** decision #1 — binaries
cut from F19, backlog card with its own design.

### C5 — SDK (F20) import side effects, torch pull, event-loop split

1. `import ziro` → `app/__init__` mutates the **host process env**
   (`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE` — `app/_hf_bootstrap.py:68-69`).
2. Plan's `ziro/agent.py` imports `TurnRunner` at module top → pulls torch
   (~5.7 s) on `import ziro`; `_defer_transformers` is a process-global
   `sys.modules` hack, not safe inside a host app.
3. Cross-loop checkpointer: sync `.open()` runs `session()` on a private
   daemon loop while `achat()` awaits on the caller's loop —
   `AsyncSqliteSaver` raises on cross-loop use (documented at
   `app/cli/runner.py:375-376`).
4. `.as_runnable()` returns a graph compiled **with its own checkpointer**
   (`app/graph/graph.py:377`) → nested-checkpointer conflict in a host
   LangGraph; required `configurable` keys (`thread_id`/`user_id`/`agent_id`)
   undocumented; interrupts bypass `TurnRunner`'s renderer; and the facade has
   **no interrupt API** for `chat()` at all.

**Resolution (F20 rescope):** lazy imports inside methods; `_hf_bootstrap`
env-mutation gains an opt-out (`ZIRO_NO_ENV_MUTATION=1`) and the SDK
documents it; **one-loop rule** — async-first API, sync wrappers route
*everything* (open/turn/close) through the same private loop;
`as_runnable()` compiles a `checkpointer=None` variant + documents the
`configurable` contract; new `on_interrupt: Callable[[InterruptRequest],
InterruptResponse]` constructor arg (default fail-closed deny, the `chat_once`
posture); `provider=` / `reasoning_effort=` constructor params (post-plan
`meta.yaml` fields). Test note: `get_llm`/`get_agent_llm` return `LLMAdapter`
now — fakes must satisfy the adapter interface, not `BaseChatModel`.

### C6 — Capability manager cannot install anything in this repo (uv/extras)

- `voice-local` is a PEP 735 `[dependency-groups]` entry
  (`pyproject.toml:67`), **not** a pip extra → `pip install ziro[voice-local]`
  fails.
- uv-managed venvs ship no `pip` module → `sys.executable -m pip` dies after
  `can_pip` returned True.
- Guardrails deps (presidio, llama-cpp, torch, `en_core_web_lg`) are **base**
  deps → `guardrails-local` extra doesn't exist; `deps_present` always True.

**Resolution:** **F19c** converts groups to real
`[project.optional-dependencies]` (`voice-local`, `guardrails-local`),
keeping uv dependency-groups for dev. F21's `_detect_env` gains an installer
probe chain: `importlib.util.find_spec("pip")` → pip; `uv` on PATH (+
`uv.lock`/`VIRTUAL_ENV`) → `uv pip install --python {sys.executable}`;
pipx → `pipx inject`. Windows locked-DLL rule: if an install would upgrade a
native package already in `sys.modules` (torch), force
`requires_restart=True`.

### C7 — Guardrails fail-open after extras split

Once `guardrails-local` is an extra, "policy on + deps missing" becomes
possible; the lazy `_load_pipeline` (`app/guardrails/backends.py`) would raise
mid-turn with undefined behavior. **Resolution:** decision #3 — fail-closed
(refuse the turn, name the fix command). Implemented in **F19c** alongside the
split.

### C8 — F21 policy flips write where nothing reads

The manager writes `./.ziro/agents/<id>/<policy>.yaml`, but
`AgentProfile._resolve` (`app/core/agent_profiles.py:94-100`) only checks the
bundled dir then cwd — inert until F19b's layered resolver. Worse, the plan's
`detect()` reads through `_resolve` while `add()` writes to the layer path —
different files, so `CapabilityState.enabled` never flips and hot-load
misfires. Also: flips only target the bound agent; no all-agents scope; the
registration seam now gates **six** namespaces (fs, fs_write, handoff,
webfetch, clarify, shell — `app/tools/bootstrap.py:50-100`), not two;
`unregister_namespace` already exists (`app/tools/registry.py:105-114`);
voice `on_enable` eagerly builds STT/TTS backends (pulls
onnxruntime/ctranslate2 at add time) contradicting its own
`requires_restart=False`.

**Resolution (F21 rescope):** hard-gate on F19b + F19c; one shared
path-resolution function for policy read **and** write; `PolicyPatch.scope`
gains `agent | project-default`; capability taxonomy = the four heavy/dangerous
ones + `fs_write` (clarify/handoff/queue stay plain policy toggles); reuse
`unregister_namespace`, add only `namespaces()`; voice `on_enable` = policy
flip + registration only, backends stay lazy.

### C9 — F22 flavour manifest half-dead + F22/F23 API collision

`FlavourManifest.model` is never applied (`apply_flavour` only does
policy-write → `manager.add` → `rebuild_for_agent`; the model comes from the
*agent's* meta at `app/commands/session.py:164`). No `provider` /
`reasoning_effort` fields (post-plan additions). `/flavour use` rides
`rebuild_for_agent`, which **starts a fresh thread and tears down/reconnects
MCP** (`session.py:158-179`) — heavier than the "preset swap" the plan sells.
F22 and F23 both register `/flavour` with divergent implementations and
session APIs (`apply_flavour`/`all_flavours` vs
`use_flavour`/`list_flavours`).

**Resolution (F22 rescope):** manifest gains `provider` + `reasoning_effort`;
apply chain = agent swap → `rebuild_for_model`/`rebuild_for_effort` when the
manifest sets them; the new-thread + MCP-reconnect semantics are documented in
the command help (or a thread-preserving option is added); **F22 owns** the
session API (`use_flavour` / `list_flavours` / `active_flavour`) and the
`/flavour` command; F23 only reads `active_flavour`.

### C10 — F23 footer predates the reactive-store refactor

The plan calls `StatusFooter.set_session(...)` directly — pre-store style. The
footer is driven by `SessionSwitched` → `UIStore` reactive → `_bind_store`
watches. A flavour indicator = five coordinated edits: `messages.py`
(`SessionSwitched.flavour`), `store.py` (reactive field), `app.py`
(`on_session_switched`), `widgets.py` (`_bind_store` watch), `set_session`
param. Also `runner.capabilities` / `runner.active_flavour` are assumed but
defined nowhere (F20/F22 wiring must add them); the capability manager is
sync → panel actions use `asyncio.to_thread`, and the copied `submit` seam
from `mcp_panel` is dead — drop it. F17's binding is **Ctrl+O**, not Ctrl+M;
F23's Ctrl+B remains free.

### C11 — Plan hygiene (stale anchors and dead premises)

`main_cli` never existed (entry is `ziro = app.main:main`); F20's `chat_once`
edit already shipped in F12; `startup.py` grew `ensure_embeddings`
(downloads to the HF hub cache — now placed in C3's table); hatchling
**excludes dot-directories by default** → `.subagents/*.agent.md` silently
missing from the wheel without an explicit force-include; the wheel currently
has **no** force-include, so bundled YAML / `SKILL.md` / `registry.yaml`
aren't guaranteed shipped; `model_specs.py` → `app/llm/openrouter_catalog.py`;
assorted line anchors drifted. Fixed via banners on plans 19–23; anchors are
corrected opportunistically during implementation.

## 4. New F19 shape and sequencing

```
F19a  Roots & Data (M)       PACKAGE_ROOT / WORKSPACE_ROOT / USER_ROOT split;
                             repoint every CWD literal; data partition (C3);
                             fs/shell/rag confinement re-anchoring (C2).
                             Dev collapses to repo root — zero behavior change.
F19b  Layering + Trust (L)   resolve_config_layers(); layered _resolve/discovery
                             (agents, .subagents, skills, flavour-ready);
                             folder-trust gate + narrow-only merge (C1);
                             .env policy; `ziro init`.
F19c  Packaging (M)          extras split (voice-local, guardrails-local) as real
                             [project.optional-dependencies]; fail-closed
                             guardrails degrade (C7); wheel force-include incl.
                             dot-dirs (C11); pipx smoke test.
F19d  Binaries               DEFERRED → backlog (C4).

Wave 8:   F19a → F19b   (serial: same files)     F19c parallel after F19a
Wave 9:   F20 (SDK, rescoped C5) ∥ F21 (capability plane, rescoped C6/C8)
          — F20 hard dep: F19a only (dev-installs via `uv pip install -e .`);
            F19c needed just for the fresh-venv acceptance run.
          — F21 hard dep: F19b (write layer + trust) + F19c (extras).
Wave 10:  F22 (owns flavour API + /flavour, rescoped C9)
          → F23 (panel + store-plumbed footer, rescoped C10)
```

## 5. Acceptance deltas (on top of the plans' own criteria)

1. **Trust:** in an untrusted directory, a project `.ziro/` shipping a stdio
   MCP server, a shell hook, and `allow: [shell:*]` produces zero subprocess
   launches and no permission widening; after trusting, all three load.
2. **Confinement:** installed via pipx and run in `~/proj`, `read_file` /
   `write_file` / `run_shell` confine to `~/proj`, never site-packages.
3. **Secrets placement:** OAuth tokens never appear under the workspace; they
   live under `~/.ziro`.
4. **SDK:** `import ziro` leaves torch unimported and host env unmutated
   (opt-out documented); sync + async APIs work from one instance without
   cross-loop errors; a mid-turn permission `ask` reaches `on_interrupt` and
   defaults to deny.
5. **Capability add on uv:** `add voice-local` in this repo's uv venv succeeds
   via the uv branch (no `pip` module present).
6. **Guardrails fail-closed:** guard on + deps absent → turn refused with the
   fix command named.
