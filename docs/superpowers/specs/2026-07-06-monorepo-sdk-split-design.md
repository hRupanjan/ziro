# Monorepo Split: Ziro SDK + Frontends — Design

**Date:** 2026-07-06
**Status:** Phases 1–3 shipped (workspace + engine move: `2026-07-06-monorepo-phase1-2-workspace-and-engine-move.md`; create_agent: `2026-07-06-monorepo-phase3-create-agent.md`). Phases 4–5 (frontend move, gateway) to follow.
**Scope decision:** Restructure + code-first SDK + gateway server ship in this effort.
Web and desktop apps get scaffolds only; their full builds are separate later specs.

## Problem

Today the repo is a monolith: `app/` holds the engine (graph, tools, guardrails,
memory, RAG, compaction, LLM adapter), the TUI/REPL frontends, the CLI entry
points, and the onboarding flow. The existing `ziro/` package (F20) is a thin
facade over `TurnRunner`, but it is **config-driven** — an agent is a folder of
YAML files resolved by `AgentProfile`; there is no way to hand the SDK a custom
`LLMAdapter` or `GuardrailBackend` object. Consumers who want Ziro inside their
own system must adopt the whole repo layout.

Goals:

1. **SDK segment** — installable package; `create_agent(...)` accepts pluggable
   objects (`LLMAdapter`, `GuardrailBackend`, tools, stores, policies) with
   sensible defaults for everything omitted. Code-first; YAML becomes a loader.
2. **Presentation segment** — TUI consumes the SDK in-process; Web and Desktop
   apps consume a **gateway server** (local or remote) over HTTP.
3. **Monorepo** — one repo, multiple packages, clean boundaries.

## Decisions (settled with user)

| Question | Decision |
|---|---|
| Scope now | Restructure + SDK + gateway; web/desktop scaffolds only |
| Layout | uv workspace, multi-package under `packages/` |
| SDK shape | Code-first core (`AgentSpec` objects); YAML profiles become a loader that builds specs |
| Gateway protocol | FastAPI, REST + SSE streaming |
| Naming | `ziro` = meta distribution (full install, owns the `ziro` command); `ziro-core` = SDK distribution (import package `ziro`) |
| Migration | Incremental, `app.*` re-export shims keep the repo green each phase |
| Gateway auth | Static bearer token(s), single-tenant; loopback + no token configured = open (local mode) |
| Granularity | 4 packages: core / tui / gateway / meta |

## 1. Monorepo layout (uv workspace)

```
repo root
├── pyproject.toml              # workspace root: [tool.uv.workspace] members; dev groups only
├── packages/
│   ├── ziro-core/              # dist: ziro-core · import: ziro  (THE SDK)
│   │   ├── pyproject.toml      # lean deps: langchain/langgraph, httpx, pydantic, ...
│   │   └── src/ziro/
│   │       ├── __init__.py     # create_agent, Agent, AgentSpec, public types (lazy imports)
│   │       ├── agent.py        # create_agent + Agent (evolved from current ziro/agent.py)
│   │       ├── spec.py         # AgentSpec + sub-configs (frozen dataclasses)
│   │       ├── profiles/       # YAML loader: AgentProfile → AgentSpec
│   │       ├── llm/ graph/ tools/ guardrails/ memory/ rag/ compaction/
│   │       ├── subagents/ hooks/ permissions/ handoff/ clarify/ tasks/
│   │       ├── queue/ voice/ io/
│   │       ├── runtime/        # TurnRunner + interrupts (the shared turn core)
│   │       └── agents/         # built-in agent YAML folders (package data)
│   ├── ziro-tui/               # dist: ziro-tui · import: ziro_tui
│   │   └── src/ziro_tui/       # app/tui + app/commands + app/onboarding + REPL + main
│   ├── ziro-gateway/           # dist: ziro-gateway · import: ziro_gateway
│   │   └── src/ziro_gateway/   # FastAPI server
│   └── ziro/                   # dist: ziro — META, no import code
│       └── pyproject.toml      # deps: ziro-core + ziro-tui; console script `ziro`
├── apps/
│   ├── web/                    # scaffold: README, API client stub, openapi.json reference
│   └── desktop/                # scaffold: README (Tauri/Electron decision deferred)
├── skills/                     # stays at repo root (content data, read by path)
├── tests/                      # workspace-level integration tests; unit tests live per package
└── docs/
```

Key points:

- `pip install ziro-core` → lean SDK, no textual/TUI deps.
  `pip install ziro` → full experience; today's `ziro` command behavior preserved.
- **Extras move to ziro-core**: `ziro-core[guardrails-local, voice-local]`; the
  meta package re-exposes `ziro[all]`.
- **Versioning is lockstep**: every package derives its version from the root
  git tag via hatch-vcs. One tag releases the set.
- **`paths.py` rework rides along**: `PROJECT_ROOT`-anchored resolution breaks
  once ziro-core lives in site-packages. Built-in agent YAML ships as package
  data; user data resolves via `ZIRO_HOME` (default `~/.ziro`) with a
  workspace-local override. Explicit phase-2 task, not an ad-hoc fix.
- **`app/core/config.py` env-freeze** (env vars read into module constants at
  import) is the other known landmine; it gets an explicit rework task
  (function-time resolution) in phase 2.

## 2. SDK: `create_agent` (code-first; YAML becomes a loader)

```python
from ziro import create_agent, AgentSpec
from ziro.llm import LLMAdapter
from ziro.guardrails import GuardrailBackend

agent = create_agent(
    llm=my_adapter,                 # LLMAdapter | "model-id" str | None → env default
    system_prompt="...",            # str | None → default persona
    tools=[...],                    # BaseTool objects and/or qualified names
                                    # tiers via ToolConfig(core=[...], deferred=[...])
    guardrails=Guardrails(input=[backend1], output=[backend2]),
    memory=my_store,                # BaseStore | MemoryConfig | None → sqlite default
    checkpointer=my_saver,          # BaseCheckpointSaver | None → sqlite default
    compaction=CompactionConfig(...) | None,
    permissions=PermissionPolicy(...) | None,
    subagents=[...], mcp_servers=[...], hooks=[...],
    on_interrupt=handler,           # HITL callback; default fail-closed deny
)
agent.chat("hi", user="alice")      # + achat / stream / astream / open / close / .graph
```

- **`AgentSpec`** is a frozen dataclass tree — the single source of truth for
  what an agent is. `create_agent(**kwargs)` builds one; `create_agent(spec=spec)`
  is accepted directly.
- **YAML path**: `ziro.profiles.load(agent_id_or_path) -> AgentSpec`.
  `AgentProfile` refactors from "resolve five YAML files at use-time" into
  "parse YAML → construct spec objects". The TUI/CLI go through this loader, so
  there is exactly one config system with objects at the bottom.
- **Everything optional** → current defaults (OpenRouter env model, sqlite
  store/checkpointer, default guardrail policy). Nothing is required except
  `user` at chat time.
- The current `Ziro` class becomes `Agent` (spec-driven). A thin deprecated
  `Ziro(user=...)` alias survives one release.
- The one-loop rule, lazy torch imports, and interrupt-renderer plumbing of the
  existing facade carry over unchanged.

## 3. Gateway (`ziro-gateway`: FastAPI, REST + SSE)

Web and desktop clients consume this HTTP contract; the TUI keeps consuming the
SDK in-process.

**Endpoints** (prefix `/v1`):

| Endpoint | Purpose |
|---|---|
| `GET /health` | liveness |
| `GET /agents` | enabled agents (id, name, description, model) |
| `GET/POST /users/{user}/threads` | list / create threads (threads-index backed) |
| `POST /threads/{tid}/turns` | run a turn; **SSE stream** of events |
| `POST /threads/{tid}/interrupts/{iid}/resume` | HITL resume (permission / handoff / clarify answer) |
| `DELETE /threads/{tid}` | delete thread |

- **SSE event schema** mirrors `ziro.types.StreamEvent`: `token`, `tool`,
  `todo`, `usage`, `interrupt`, `final`. Shared types live in ziro-core so the
  gateway serializes, never re-invents.
- **Interrupt flow**: an `interrupt` SSE event carries the `InterruptRequest`
  payload + an interrupt id; the stream stays open; client POSTs the resume
  endpoint; the turn continues on the same stream.
- **Sessions**: LRU cache of open `Agent` instances keyed
  `(user, agent_id, thread)`; idle eviction closes them cleanly.
- **Auth**: `Authorization: Bearer <token>`; tokens from `ZIRO_GATEWAY_TOKENS`
  (comma-separated). No tokens configured **and** loopback bind → open (local
  mode). Non-loopback bind with no tokens → refuse to start. Accounts/OAuth =
  later spec.
- Run: `ziro-gateway` console script. The meta package exposes a `ziro[gateway]`
  extra; `ziro serve` delegates to the gateway when installed and errors with an
  install hint otherwise (meta itself does not depend on ziro-gateway).

## 4. Migration plan (incremental, shims, green each phase)

1. **Workspace scaffold** — root pyproject becomes a uv workspace; empty
   packages with pyprojects; CI still green; no code moves.
2. **Engine move** — `app/{core,llm,graph,tools,guardrails,memory,rag,
   compaction,subagents,hooks,permissions,handoff,clarify,tasks,queue,voice,io}`
   + `app/cli/runner.py` → `packages/ziro-core/src/ziro/`. Every old `app.x`
   module becomes a re-export shim. The current root `ziro/` facade merges into
   core. `paths.py` + `config.py` reworks land here.
3. **`create_agent`** — `AgentSpec` + builder + YAML→spec loader;
   object-injection tests (custom `LLMAdapter`, custom `GuardrailBackend`).
4. **Frontend move** — TUI/REPL/onboarding/commands → `ziro-tui`; meta `ziro`
   package owns the console script; `app/` shims for moved frontends deleted.
5. **Gateway + scaffolds** — FastAPI server, SSE, auth, API tests;
   `apps/web` + `apps/desktop` scaffolds; remaining shims deleted;
   docs/CLAUDE.md rewritten for the new layout.

Each phase ends with the full test suite green.

## 5. Testing

- Unit tests migrate with their code to `packages/*/tests`; cross-package
  integration tests stay in root `tests/`.
- Gateway: httpx `ASGITransport` tests — turn streaming, bearer auth
  (accept/reject/local-open), interrupt round-trip, thread CRUD, session
  eviction.
- SDK: object-injection tests prove a consumer-supplied `LLMAdapter` and
  `GuardrailBackend` are actually used (no silent fallback to defaults);
  YAML-loader equivalence test (profile-loaded spec == hand-built spec for the
  shipped agents).
- Torch-free import guards (F26 subprocess tests) re-point at `ziro_tui` —
  TUI paint speed must survive the split.

## 6. Risks

| Risk | Mitigation |
|---|---|
| `config.py` env-freeze breaks when import order changes | Explicit phase-2 rework to function-time env resolution |
| `PROJECT_ROOT` path anchoring breaks in site-packages | Explicit phase-2 `ZIRO_HOME` + package-data rework |
| Shim drift (old + new import paths diverge) | Shims are pure `from ziro.x import *` re-exports; deleted per phase, never patched |
| TUI startup regression | F26 subprocess guards run in CI at every phase |
| SSE + HITL interrupt across HTTP is new surface | Dedicated interrupt round-trip integration test before web app work starts |
