# Ziro Feature Roadmap

This roadmap sequences nineteen planned capabilities against the current LangGraph
architecture. It is grounded in the existing code (`app/graph/`, `app/tools/`,
`app/core/`, `app/memory/`, `app/guardrails/`, `app/compaction/`, `app/tui/`) so
that each feature names the exact modules it touches, the features it depends on,
and whether it can be built in parallel with others.

> **Replan 2026-07-03** — pending scope re-audited against the shipped code
> (F24–F27, LLM adapter, reactive TUI). **F25 is SHIPPED** (`runner.py`
> `_mcp_task`/`startup_status` + footer indicator). **F19 is PARTIAL** (the
> `ziro` console script already exists in `pyproject.toml`; layering/init/
> extras/trust do not) and is **split into F19a Roots & Data → F19b
> Layering + Trust → F19c Packaging**, with **standalone binaries (F19d)
> deferred to backlog**. Track H (F20–F23) is rescoped (SDK lifecycle/interrupt
> API, uv-aware capability installs, fail-closed guardrails degrade, flavour
> model/provider application, reactive-store footer). Decisions + full crevice
> audit: [`docs/superpowers/specs/2026-07-03-pending-features-replan-design.md`](docs/superpowers/specs/2026-07-03-pending-features-replan-design.md).
> New waves: **8** (F19a→F19b ∥ F19c) → **9** (F20 ∥ F21) → **10** (F22 → F23).

> **Batch 2 (F15–F19)** adds runtime control + connectivity + distribution:
> a live **thinking-effort switch** and a **context-usage meter** in the TUI, a
> **universal MCP connector layer** (all transports incl. **OAuth**) with a live
> connection manager, an **MCP control panel** in the TUI (list / connect /
> reconnect, Claude-Code-style), and an **installable, project-based package**
> (pipx/PyPI primary + standalone binaries; layered `./.ziro/` →
> `~/.ziro/` → bundled-defaults config discovery so the tool runs from any
> directory with its own agents, skills, subagents, and policies). These ride
> **Track E** (UX), a new **Track F** (MCP & Connectivity), and a new **Track G**
> (Distribution & Packaging). See Waves 5–6 below.

The guiding constraint from the request: **some features must be built in
parallel based on codebase impact.** The biggest source of contention is
`app/graph/graph.py` (the graph topology) and `app/graph/state.py` (the
`AgentState` TypedDict). Features that change graph topology are sequenced;
features that only add additive `AgentState` fields or live in new packages are
parallelized.

---

## 1. Current Architecture Snapshot

The runtime is a compiled LangGraph state machine built in
[graph.py](packages/ziro-core/src/ziro/graph/graph.py):

```
START
  → [input_guard]?        (conditional, app/guardrails/nodes.py)
  → [compaction]?         (conditional, app/compaction/node.py)
  → agent                 (make_agent_node, app/graph/nodes.py)
      ├─ tool_calls  → tools (make_dynamic_tool_node) → agent
      ├─ empty reply → reprompt → agent  (≤ MAX_EMPTY_REPROMPTS)
      ├─ empty reply → reply_fallback
      └─ done        → [output_guard]? → END
```

Key facts the roadmap builds on:

- **State** — [`AgentState`](packages/ziro-core/src/ziro/graph/state.py) is a `TypedDict` with reducers:
  `messages` (`add_messages`), `active_tools` (`_merge_unique` /
  `ReplaceActiveTools`), plus guardrail + compaction scalars. New features that
  need persisted state add fields here.
- **Tools** — unified in [`ToolRegistry`](packages/ziro-core/src/ziro/tools/registry.py). Tiers: core
  (always bound), meta (`search_tools`/`load_tools`/`list_tools`/`unload_tools`
  in [meta_tools.py](packages/ziro-core/src/ziro/tools/meta_tools.py)), deferred (loaded on demand).
  Dispatch happens in `make_dynamic_tool_node`
  ([nodes.py](packages/ziro-core/src/ziro/graph/nodes.py)) via `await tool.ainvoke(...)`.
- **MCP** — [mcp_client.py](packages/ziro-core/src/ziro/tools/mcp_client.py) fetches tools eagerly,
  allowlist-filters them, and [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py) registers
  them under the server namespace. Binding stays lazy.
- **Profiles** — [`AgentProfile`](packages/ziro-core/src/ziro/core/agent_profiles.py) resolves per-agent
  config folders (`app/agents/<id>/`). `build_graph(..., profile=...)` is the
  single entry point that wires everything.
- **Persistence** — checkpointer ([checkpointer.py](packages/ziro-core/src/ziro/memory/checkpointer.py))
  enables `--thread` resume; store ([store.py](packages/ziro-core/src/ziro/memory/store.py)) holds
  user/agent-scoped long-term memory. **The checkpointer already supports
  LangGraph `interrupt()` / `Command(resume=...)`** — this is the backbone for
  Human Handoff and the Tool Permission system.
- **LLM** — [config.py](packages/ziro-core/src/ziro/core/config.py) `get_llm()` / `get_agent_llm()`
  build the `ChatOpenAI` (OpenRouter) client. No retry/backoff today.
- **Resilience** — empty-reply handling exists (`reprompt`/`reply_fallback`),
  but there is **no API-failure retry** and **no tool-call gating**.

---

## 2. Feature Dependency Graph

```
                         ┌──────────────────────┐
                         │  HOOKS FRAMEWORK      │  (foundation: lifecycle
                         │  app/hooks/           │   interception layer)
                         └───────────┬──────────┘
                                     │ enables clean implementation of
            ┌────────────────────────┼─────────────────────────┐
            ▼                        ▼                          ▼
   ┌─────────────────┐     ┌──────────────────┐      ┌────────────────────┐
   │ HITL INTERRUPT  │     │ TOOL PERMISSION  │◀─────│ (permission is a    │
   │ PLUMBING        │────▶│ SYSTEM (MCP)     │      │  pre-tool hook)     │
   │ (shared resume) │     └────────┬─────────┘      └────────────────────┘
   └────────┬────────┘              │
            │                       │ gates
            ▼                       ┆
   ┌─────────────────┐     ┌┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┐
   │ HUMAN HANDOFF   │     │ SHELL EXECUTION  │  (SCHEDULED — Wave 4; deps
   └─────────────────┘     └──────────────────┘   shipped. Claude-Code-like:
                                                   host default + sandbox flip)

   ┌─────────────────┐     ┌──────────────────┐     ┌────────────────────┐
   │ TASK EXECUTION  │────▶│ SUBAGENTS        │     │ SELF-IMPROVING     │
   │ (todo list)     │     │ (spawn children) │     │ MEMORY             │
   └─────────────────┘     └──────────────────┘     └────────────────────┘
        (state-additive)      (uses todos +              (own module +
                               permission propagation)    one graph node)

   ┌─────────────────┐     ┌──────────────────┐
   │ MULTIMODAL INPUT│     │ MESSAGE RETRY    │   (independent, I/O & resilience —
   │ (I/O layer)     │     │ (config + nodes) │    no graph-topology change)
   └─────────────────┘     └──────────────────┘
```

### Batch 2 (F15–F19) — runtime control, connectivity, distribution

```
   ┌─────────────────┐     ┌──────────────────┐    (Track E TUI add-ons; no graph
   │ THINKING SWITCH │     │ CONTEXT BAR      │     change. Reuse get_llm rebuild
   │ (runtime effort)│     │ (>50% meter)     │     + compaction/window budget.)
   └─────────────────┘     └──────────────────┘

   ┌──────────────────────┐         ┌──────────────────────┐
   │ UNIVERSAL MCP +OAUTH │────────▶│ MCP CONTROL PANEL     │  (panel drives the
   │ (Track F: connectors │  feeds  │ (Track E TUI: list /  │   live connection
   │  + live mgr + OAuth) │         │  connect / reconnect) │   manager F18 builds)
   └──────────────────────┘         └──────────────────────┘

   ┌──────────────────────────────────────────┐
   │ INSTALLABLE PACKAGE + PROJECT CONFIG       │  (Track G: pipx/PyPI + binaries;
   │ (layered ./.ziro → ~/.ziro →     │   layered config discovery so the
   │  bundled defaults; runs from any dir)      │   tool is project-based, OS-wide)
   └──────────────────────────────────────────┘
```

---

## 3. Parallel Tracks (ownership = minimal merge conflict)

Tracks are assigned so that two tracks rarely edit the same file at the same
time. The high-contention files are `graph.py`, `state.py`, and `nodes.py`.

| Track | Theme | Features | Primary files (owned) | Conflict risk |
|-------|-------|----------|------------------------|---------------|
| **A** | I/O & Resilience | Multimodal Input, Message Retry | `main.py`, `cli/chat_once.py`, `config.py`, agent-node body | **Low** — no topology change |
| **B** | Graph Infra | Hooks Framework, HITL plumbing, Tool Permission, Human Handoff | `graph.py`, `app/hooks/`, tool node, new policy files | **High** (serialize within track) |
| **C** | Memory | Self-Improving Memory | `app/memory/`, one new graph node | **Low** — isolated module |
| **D** | Orchestration | Task Execution (todo), Subagents | `app/subagents/`, `app/tasks/`, `state.py` fields, new tools | **Medium** — coordinate `state.py` |
| **E** | Interface & UX | Voice I/O, CLI Revamp, Chat Queue, Command System, **Thinking Switch (F15)**, **Context Bar (F16)**, **MCP Control Panel (F17)** | `main.py`, `cli/chat_once.py`, `app/tui/`, new `app/voice/` `app/queue/` `app/commands/` | **High on `main.py` / `app/tui/`** (serialize within track) |
| **F** | MCP & Connectivity | **Universal MCP Connectors + OAuth (F18)** | `app/tools/mcp_client.py`, new `app/tools/mcp_manager.py` `app/tools/oauth.py`, `mcp_servers.yaml` schema, `bootstrap.py` | **Low** — owns the MCP client layer; coordinate re-ingest with `bootstrap.py` |
| **G** | Distribution & Packaging | **Installable Package + Project Config (F19)** | `pyproject.toml`, `app/core/paths.py`, `app/core/agent_profiles.py`, new `app/cli/init.py`, CI release matrix | **Low** — own track; coordinate config-discovery with `agent_profiles.py` |
| **H** | Embeddability & Extensibility | **SDK Facade (F20)**, **Capability Registry+Manager (F21)**, **Flavours (F22)**, **Capability TUI+Cmds (F23)** | new `ziro/`, new `app/capabilities/`, `flavours/`, CLI re-wire (`main.py`/`runner.py`/`chat_once.py`), `app/tui/capability_panel.py`, `agent_profiles.py` (flavour loader) | **Low** — new packages + front-door re-wire; no graph/`AgentState` change. Coordinate `agent_profiles.py` (flavour loader) + `app/tui/app.py` (panel) |
| **I** | Performance & Startup | **Fast Startup & Background Model Warmup (F24)**, **Background MCP Connect + Startup Indicator (F25)**, **Instant Usable TUI (F26)** | `app/core/embeddings.py` (new), `config.py`, `store.py`, `graph.py`, `registry.py`, `retriever.py`, `model_specs.py`, `runner.py`, `main.py`, `app/tui/` | **Low** — no graph/`AgentState` change; "defer, don't degrade" overlays existing seams. Coordinate the `get_embeddings()` callers (memory/tools/rag) through the new provider |
| **J** | Open Standards & Plugins | **Hook Surface Expansion (F30)**, **AGENTS.md Ingestion (F31)**, **Canonical Plugin Model + CC Import (F32)**, **Surface Adapters + Prompt-Macros (F33)**, **Installer + Trust/Consent (F34)**, **Marketplace Client (F35)**, **Plugin CLI + `/plugin` (F36)**, **Plugin TUI Panel (F37, partial)**, **Export/Publish (F38, deferred)** | new `ziro/plugins/` (models/registry/adapters/marketplace/installer), `ziro/agents_md.py`, `app/commands/` (`PromptCommand`), `app/core/trust.py`, hooks engine (new events), `agent_profiles.py`/`retriever.py` (plugin layer), `McpManager` | **Low** — new `ziro.plugins` package + front-door re-wire + four additive engine hook fire-sites (F30); no graph/`AgentState` change. Read-foreign/keep-native, trust-gated per component |

**Rule:** Track B owns `graph.py` topology changes and is internally sequenced
(Hooks → Permission/Handoff). Tracks A, C, D run concurrently with B but
only add *additive* `AgentState` fields and new packages — they never rewire
graph edges. All `state.py` field additions are batched through one coordination
point to avoid reducer collisions. **Track E** (Interface & UX) is the
driver-loop counterpart to Track B: it never touches graph topology but all four
of its features converge on `main.py` / `cli/chat_once.py`, so it is internally
serialized (Commands → Voice/Queue → CLI Revamp) with the Rich-TUI rewrite last
so it can render every other surface (todos, interrupts, voice, queue) at once.

**Batch 2 ownership:** the three Track-E add-ons (F15 Thinking Switch, F16
Context Bar, F17 MCP Control Panel) all land *after* the F12 TUI shipped, so they
extend `app/tui/` rather than rewire it. F15 (footer indicator + `get_llm`
rebuild) and F16 (a `ContextMeter` widget + `compaction/window` math) are
**independent additive widgets** — parallel-safe with each other. F17 is the UI
over Track F's live MCP manager, so it is sequenced **after F18**. **Track F**
(F18) owns the MCP client layer end-to-end and only hands the panel a manager
API. **Track G** (F19) is almost fully independent — it changes *where* config is
discovered (`paths.py` + `agent_profiles.py` layering) and adds packaging
metadata, touching no graph or driver-loop code; its one coordination point is
the `agent_profiles.py` resolver that every per-agent `load_*` already funnels
through.

---

## 4. Phased Execution Plan

### Wave 0 — Shared Foundations (unblocks the rest)
Build the two cross-cutting primitives first so later features plug in cleanly
instead of each re-inventing interception and human-in-the-loop.

1. **Hooks Framework** (Track B)
2. **HITL Interrupt Plumbing** (Track B) — the shared interrupt/resume helper
   used by both Human Handoff and Tool Permission.

These can be developed in parallel with Wave 1 (below), which has zero
dependency on them.

### Wave 1 — Independent Quick Wins (fully parallel, start immediately)
- **Message Sending Failure Retry** (Track A)
- **Multimodal Input** (Track A)
- **Self-Improving Memory** (Track C) — needs only a post-turn node; can use the
  Hooks framework if ready, else wire a standalone node.

### Wave 2 — Interrupt-Dependent + Orchestration (parallel across tracks)
- **Tool Permission System (MCP)** (Track B) — depends on Wave 0.
- **Human Handoff** (Track B) — depends on Wave 0 HITL plumbing.
- **Task Execution / Todo List** (Track D) — depends only on `state.py`.

### Wave 3 — Composed Capabilities (depend on Wave 2)
- **Subagents** (Track D) — depends on Task Execution + Permission propagation.

> **Shell Execution is now SCHEDULED.** Its deferral preconditions (Tool
> Permission F6, Hooks F4/F1, HITL F2) have all shipped, so F10 moves into Wave 4.
> The design was re-scoped to a **Claude-Code-like** capability: host execution by
> default, gated by the permission system + HITL, with a config flip to a secure
> sandboxed shell. See [`docs/planning/10-shell-execution.md`](docs/planning/10-shell-execution.md).

```
Time →
Wave 0:  [Hooks] [HITL plumbing] ──────────────┐
Wave 1:  [Retry] [Multimodal] [Self-Improving Memory]   (parallel, no deps)
Wave 2:                 [Tool Permission] [Human Handoff] [Task/Todo]
Wave 3:                          [Subagents]
Wave 4:                                   [Shell Execution]   (deps shipped)
Wave 5:  [Thinking Switch ✓] [Context Bar ✓] [Universal MCP+OAuth ✓]   (SHIPPED; F19 moved to Wave 8)
Wave 6:                          [MCP Control Panel ✓]   (SHIPPED)
Wave 8:  [F19a Roots & Data] ──▶ [F19b Layering + Trust]      (F19c Packaging ∥ after F19a;
                                                               F19d Binaries DEFERRED)
Wave 9:  [F20 SDK Facade ∥ F21 Capability Registry+Manager]   (F20 needs F19a; F21 needs F19b+F19c)
Wave 10: [F22 Flavours] ──▶ [F23 Capability TUI+Cmds]
```

### Wave 7 — Embeddability & Extensibility (Track H, after F19/F14/F12)

> **Replan 2026-07-03: superseded by Waves 9–10** (F20 ∥ F21, then F22 → F23)
> with the rescopes in the replan spec. Kept below for the original framing.
Ziro becomes a **library + CLI over one core**, gains a **unified capability
plane** (add voice/guardrails/shell/webfetch after install via command or button,
managed with guided fallback), and **flavours** (preset bundles). F20 (SDK) and
F21 (capability registry) start together; F22 (flavours) follows F21; F23
(capability TUI/commands) follows F21 + F20. Full design:
[`docs/superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](docs/superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md).

### Wave 5 — Runtime Control + Connectivity + Distribution (fully parallel)

> **Replan 2026-07-03:** F15/F16/F18 shipped. F19 did **not** ship here — it is
> split into F19a/b/c and moved to Wave 8 (binaries deferred).

All four start immediately; none depend on each other. They ride the shipped TUI
(F12), MCP client (`mcp_client.py`), and config-loader pattern.
- **Thinking Effort Switch** (F15, Track E) — runtime `reasoning.effort` control.
- **Context Progress Bar** (F16, Track E) — >50% usage meter, bottom-right TUI.
- **Universal MCP Connectors + OAuth** (F18, Track F) — all transports incl.
  OAuth, plus a live connection manager (connect/disconnect/reconnect).
- **Installable Package + Project Config** (F19, Track G) — pipx/PyPI + binaries;
  layered `./.ziro/` → `~/.ziro/` → bundled-defaults discovery.

### Wave 6 — Composed UI over the new connectivity layer
- **MCP Control Panel** (F17, Track E + F) — depends on F18's live manager; F12
  TUI is shipped, so this is a new panel/modal, not a rewire.

---

## 5. Feature Cards

Each card: **Goal · Codebase impact · Files touched · Approach · Depends on ·
Parallel-safe · Risks · Acceptance · Size.**

---

### F1 — Message Sending Failure Retry  *(Track A · Wave 1)*

- **Goal:** Survive transient OpenRouter/network failures (timeouts, 429, 5xx)
  with bounded exponential backoff instead of surfacing an error turn.
- **Codebase impact:** Low, localized. The agent node already handles
  `finish_reason == "error"` and empty replies
  ([nodes.py:142-166](packages/ziro-core/src/ziro/graph/nodes.py)); this adds the *transport* retry layer
  beneath it.
- **Files:** [config.py](packages/ziro-core/src/ziro/core/config.py) (`get_llm` — attach retry),
  [nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (wrap `llm_with_tools.invoke`).
- **Approach:** Use LangChain's `.with_retry(stop_after_attempt=…,
  wait_exponential_jitter=True, retry_if_exception_type=(...))` on the
  `ChatOpenAI` instance in `get_llm`. Classify retryable exceptions (httpx
  timeout, `RateLimitError`, 5xx) vs terminal (auth, 400). Make attempt count +
  base delay config-driven via a new `retry:` block in `meta.yaml` or env
  (`OPENROUTER_MAX_RETRIES`). Keep the existing empty/error fallback as the
  last-resort net after retries exhaust.
- **Depends on:** Nothing.
- **Parallel-safe:** Yes — only `config.py` + agent-node body.
- **Risks:** Double-billing on non-idempotent retries (low for chat
  completions); retry storms under sustained outage → cap total wall-clock.
- **Acceptance:** Injected 429/timeout recovers within N attempts; terminal 400
  fails fast; Langfuse trace shows retry spans.
- **Size:** S.

---

### F2 — Multimodal Input  *(Track A · Wave 1)*

- **Goal:** Accept images (and later audio/PDF) alongside text in a turn, sent
  as multimodal content blocks to vision-capable models.
- **Codebase impact:** Low on the graph; the message-content path already
  tolerates block lists — [`extract_text`](packages/ziro-core/src/ziro/graph/state.py) skips non-text
  blocks, and the agent node passes content through untouched.
- **Files:** [main.py](packages/ziro-cli/src/ziro_cli/main.py) + [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py)
  (input parsing → build `HumanMessage` with content blocks),
  [config.py](packages/ziro-core/src/ziro/core/config.py) (model capability check via
  [model_specs.py](packages/ziro-core/src/ziro/core/model_specs.py) `supports_parameter`-style guard),
  optionally [guardrails](packages/ziro-core/src/ziro/guardrails/) (image-aware input guard later).
- **Approach:** Extend the CLI input to accept attachment syntax
  (`/img <path>`, drag-drop path, or `--attach`). Build LangChain multimodal
  content: `[{"type":"text",...},{"type":"image_url","image_url":{"url":
  data-uri}}]`. Add a `supports_multimodal(model)` gate in `model_specs.py`;
  refuse/transcode gracefully when the agent's model is text-only. Telegram
  channel already downloads attachments (`download_attachment`) — reuse that path
  for the MCP/Telegram entry point.
- **Depends on:** Nothing (model must be vision-capable — config concern).
- **Parallel-safe:** Yes — I/O layer + capability table; no topology change.
- **Risks:** Token blow-up from large images (coordinate with compaction's
  `max_tool_message_tokens` philosophy — cap encoded size); model-capability
  drift.
- **Acceptance:** An image+text turn reaches a vision model and gets a grounded
  answer; text-only model degrades with a clear message; size cap enforced.
- **Size:** M.

---

### F3 — Self-Improving Memory  *(Track C · Wave 1)*

- **Goal:** Move from append-only memory to a memory that **deduplicates,
  consolidates, supersedes stale facts, and reflects** after turns — raising
  precision of the injected `Long-term memories` block.
- **Codebase impact:** Today [store.py](packages/ziro-core/src/ziro/memory/store.py) is a thin
  `put`/`search`; `load_memories` returns raw strings injected verbatim
  ([nodes.py:104-105](packages/ziro-core/src/ziro/graph/nodes.py)). This is the weakest current piece and
  is self-contained.
- **Files:** [store.py](packages/ziro-core/src/ziro/memory/store.py) (richer schema: id, content,
  embedding, salience, created/updated, supersedes), new
  `app/memory/reflection.py` (consolidation LLM pass), one new graph node in
  [graph.py](packages/ziro-core/src/ziro/graph/graph.py) (post-turn `reflect_memory`), small change in
  [nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) `save_memory` tool.
- **Approach:** (1) Upgrade stored value to structured records keyed in the same
  `("memory", user_id, agent_id)` namespace. (2) On `save_memory`, embed and
  check semantic near-duplicates → merge/update instead of blind append. (3) Add
  a periodic **reflection node** (every K turns or via Hooks `post_turn`) that
  uses a clean summary-style LLM (mirror [`get_summary_llm`](packages/ziro-core/src/ziro/core/config.py))
  to consolidate, rank by salience, and prune. (4) `load_memories` returns
  top-N by salience/recency rather than everything.
- **Depends on:** Nothing hard; *optionally* rides the Hooks framework
  (`post_turn`) — wire standalone node first, migrate to a hook later.
- **Parallel-safe:** Yes — owns `app/memory/`; the single graph edge it adds is
  coordinated with Track B (one append, no rewire).
- **Risks:** Reflection cost/latency (gate frequency); over-aggressive pruning
  losing facts (keep an audit/superseded log, never hard-delete first).
- **Acceptance:** Duplicate facts collapse; contradictory new fact supersedes
  old; injected memory block stays bounded and high-signal across long sessions.
- **Size:** L.

---

### F4 — Hooks Framework  *(Track B · Wave 0, foundation)*

- **Goal:** A declarative lifecycle-interception layer
  (`session_start`, `pre_turn`, `post_turn`, `pre_tool`, `post_tool`,
  `pre_model`, `post_model`) that other features (permission, shell audit, memory
  reflection, retry telemetry) plug into instead of hard-wiring the graph.
- **Codebase impact:** Cross-cutting — wraps the agent node and tool node. This
  is why it is built **first**: it establishes the wrapping pattern so later
  graph-touching features add a hook registration, not a new edge each.
- **Files:** new `app/hooks/` package (`registry.py`, `models.py`,
  `runner.py`), [graph.py](packages/ziro-core/src/ziro/graph/graph.py) (invoke hook runner around
  `agent_node` / `dynamic_tool_node`), [nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (hook
  points inside the tool dispatch loop), per-agent `hooks.yaml` resolved by
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) (mirror the existing
  `load_tool_policy` / `load_policies` pattern).
- **Approach:** Define a `Hook` protocol with `event`, `matcher` (tool/namespace
  glob), and a callable returning an `allow | deny | modify | interrupt`
  decision. `HookRunner` executes registered hooks for an event in order and
  short-circuits on `deny`/`interrupt`. Hooks may be Python callables or shell
  commands (so this also seeds Shell tooling auditing). Resolve hook config per
  profile, identical to the four existing config loaders.
- **Depends on:** Nothing.
- **Parallel-safe:** Within Track B it is **first**; other tracks don't touch
  it. Additive to graph (wraps existing nodes; no edge removal).
- **Risks:** Wrapping the hot path adds latency (keep no-op fast path when no
  hooks registered); ordering/precedence bugs (define deterministic order).
- **Acceptance:** A registered `pre_tool` hook can block/modify a tool call; a
  `post_turn` hook fires once per turn; zero overhead when unconfigured.
- **Size:** L.

---

### F5 — HITL Interrupt Plumbing  *(Track B · Wave 0, foundation)*

- **Goal:** One reusable interrupt/resume mechanism (LangGraph
  `interrupt()` + `Command(resume=…)`) consumed by both Tool Permission and
  Human Handoff, plus the CLI loop changes to surface and answer interrupts.
- **Codebase impact:** Moderate. The checkpointer already persists state across
  interrupts; the missing piece is the **driver loop**. `graph.ainvoke` in
  [main.py:74](packages/ziro-cli/src/ziro_cli/main.py) must detect `__interrupt__` and prompt for resume.
- **Files:** [main.py](packages/ziro-cli/src/ziro_cli/main.py) + [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py)
  (interrupt-aware invoke loop; `chat_once` needs a resume contract or
  auto-deny), new `app/graph/interrupts.py` (helpers: raise typed interrupts,
  shape resume payloads), [state.py](packages/ziro-core/src/ziro/graph/state.py) (optional
  `pending_interrupt` field).
- **Approach:** Wrap the invoke in a loop: if result contains interrupts, render
  the request, collect a human decision, re-invoke with `Command(resume=...)`.
  Define a typed interrupt payload (`kind`, `reason`, `payload`) so permission
  and handoff share rendering/resume code. For non-interactive `chat_once`,
  default policy = deny/queue.
- **Depends on:** Nothing (checkpointer exists).
- **Parallel-safe:** Track-B-internal; pairs with Hooks. Other tracks unaffected.
- **Risks:** Interrupts + compaction/checkpoint round-trip ordering; ensure the
  reprompt/empty-reply machinery doesn't fight interrupts.
- **Acceptance:** A graph node can interrupt; CLI prompts; resume continues the
  same thread with state intact across process restart.
- **Size:** M.

---

### F6 — Tool Permission System (MCP)  *(Track B · Wave 2)*

- **Goal:** Gate tool calls — especially MCP and other side-effecting tools —
  behind a policy that can `allow` / `deny` / `ask` (human approval) per
  tool/namespace, with allow-once / allow-always memory.
- **Codebase impact:** Centered on `make_dynamic_tool_node`
  ([nodes.py:217-302](packages/ziro-core/src/ziro/graph/nodes.py)) — the single choke point where every
  tool is dispatched. MCP tools already carry a namespace
  ([bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py)), giving a natural permission key.
- **Files:** [nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (permission check before
  `await tool.ainvoke`), new per-agent `permissions.yaml`
  (allow/deny/ask lists by `namespace:tool` glob) loaded via
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py), [state.py](packages/ziro-core/src/ziro/graph/state.py)
  (`tool_permissions` granted-this-thread set), reuses **F4 Hooks** (`pre_tool`)
  and **F5 HITL** (the `ask` path interrupts for approval). Extends the existing
  `denylist` concept already in [meta_tools.py](packages/ziro-core/src/ziro/tools/meta_tools.py)/tool
  policy into a richer model.
- **Approach:** Implement permission as a `pre_tool` hook returning
  `allow|deny|ask`. `ask` raises the shared HITL interrupt; on approval,
  optionally persist `allow-always` into `tool_permissions` (thread) or the
  store (durable per user/agent). `deny` returns an error `ToolMessage` (same
  shape as the existing "not active" path). Default-deny for `shell` and any
  tool flagged dangerous.
- **Depends on:** F4 Hooks, F5 HITL plumbing.
- **Parallel-safe:** Built after Wave 0 within Track B; coordinate the
  `state.py` field addition with Track D's todo fields (single batch).
- **Risks:** Approval fatigue (support allow-always + sensible defaults);
  bypass via raw vs qualified tool names — enforce on the resolved qualified name
  (`invoke_name_map` already normalizes these).
- **Acceptance:** An `ask` tool prompts and only runs on approval; `deny`
  blocks with a clean message; allow-always skips future prompts; MCP namespace
  globs work.
- **Size:** L.

---

### F7 — Human Handoff  *(Track B · Wave 2)*

- **Goal:** Let the agent (or a guardrail/policy) escalate a conversation to a
  human operator — pause, notify, accept a human-authored reply, then resume.
- **Codebase impact:** Moderate; reuses F5 plumbing. A new `request_handoff`
  core tool + an escalation route. Naturally complements guardrails
  ([guardrails/nodes.py](packages/ziro-core/src/ziro/guardrails/nodes.py)) which already short-circuit to
  refusals — handoff is the "route to human" alternative to a flat refusal.
- **Files:** new `request_handoff` tool (register like memory tools in
  [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py)), [graph.py](packages/ziro-core/src/ziro/graph/graph.py)
  (handoff branch / interrupt), [state.py](packages/ziro-core/src/ziro/graph/state.py)
  (`handoff_active`, `handoff_reason`), [main.py](packages/ziro-cli/src/ziro_cli/main.py) (render handoff,
  inject human reply via resume), optional Telegram/PushNotification surface for
  the operator.
- **Approach:** The tool (or a guardrail category like "self-harm/financial")
  triggers the shared HITL interrupt with `kind=handoff`. The driver notifies a
  human (CLI prompt now; PushNotification/Telegram later), collects the reply,
  and resumes with the human message appended as the assistant turn. Track
  handoff state so subsequent turns know a human is in the loop.
- **Depends on:** F5 HITL plumbing (hard). Soft synergy with guardrails.
- **Parallel-safe:** Concurrent with F6 inside Track B *after* Wave 0, but both
  edit `nodes.py`/`graph.py` — sequence F6 then F7, or split files carefully.
- **Risks:** Operator-availability/timeout (define fallback when no human
  answers); double-routing with guardrail refusals (decide precedence).
- **Acceptance:** Agent escalates → conversation pauses → human reply is
  injected → thread resumes with context; works across `--thread` resume.
- **Size:** M.

---

### F8 — Task Execution (Todo List)  *(Track D · Wave 2)*

- **Goal:** Give the agent an explicit plan/todo structure it can create, update,
  and execute step-by-step — improving multi-step reliability and enabling
  Subagents to consume tasks.
- **Codebase impact:** Mostly additive state + new tools; no topology rewrite.
  Mirrors the Deep Agents `TodoList` pattern (the project ships
  `langchain-skills:deep-agents-orchestration` knowledge).
- **Files:** [state.py](packages/ziro-core/src/ziro/graph/state.py) (`todos: list[Todo]` with an
  appropriate reducer), new `app/tasks/` package + todo tools
  (`write_todos`, `update_todo`) registered as core/meta tools in
  [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py), agent-node prompt addition in
  [nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (surface current todos like memory/summary are
  injected today).
- **Approach:** Add a `todos` field with a merge reducer (replace-by-id).
  Provide tools to write/update the list; inject the active todo list into the
  system prompt next to the existing memory/summary blocks
  ([nodes.py:112-124](packages/ziro-core/src/ziro/graph/nodes.py)). Optionally add a lightweight planner
  node, but tool-driven todos keep topology unchanged (lower risk).
- **Depends on:** Only `state.py` (coordinate field batch with F6).
- **Parallel-safe:** Yes — Track D owns `app/tasks/`; the single `state.py`
  field + prompt block are coordinated.
- **Risks:** Reducer collision if multiple features add `state` fields
  unbatched; prompt bloat (cap injected todo size).
- **Acceptance:** Agent plans a multi-step task, marks steps done across turns,
  and the list survives checkpoint resume.
- **Size:** M.

---

### F9 — Subagents  *(Track D · Wave 3)*

- **Goal:** Let the main agent spawn specialized child agents to handle subtasks
  in isolated context, returning results to the parent.
- **Codebase impact:** High but well-bounded by existing abstractions — every
  agent is already a self-contained `AgentProfile` + compiled graph
  ([agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py),
  [graph.py](packages/ziro-core/src/ziro/graph/graph.py) `build_graph`). A subagent = a child
  `build_graph` invocation behind a tool.
- **Files:** new `app/subagents/` (spawn orchestration), a `spawn_subagent`
  tool registered in [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py),
  [state.py](packages/ziro-core/src/ziro/graph/state.py) (subagent results channel),
  reuse [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) to pick the child
  profile, and **propagate F6 permissions** so children inherit/restrict tool
  rights. Memory isolation already exists via the `("memory", user_id,
  agent_id)` keying.
- **Approach:** A `spawn_subagent(agent_id, task)` tool builds (or reuses a
  cached) child graph for the named profile, runs it on a fresh thread with the
  task (ideally a todo item from F8), and returns the final message to the parent
  as a `ToolMessage`. Run children via `ainvoke` (the tool node is already
  async). Enforce depth limit + permission inheritance so a child can't exceed
  the parent's tool rights.
- **Depends on:** F8 Task Execution (tasks to delegate), F6 Tool Permission
  (rights propagation). Soft: F4 Hooks (subagent lifecycle telemetry).
- **Parallel-safe:** Track D, but **after** Wave 2 (needs F8 + F6).
- **Risks:** Runaway recursion/cost (hard depth + spawn caps); checkpointer
  thread proliferation (namespace child threads); permission escalation (inherit,
  never widen).
- **Acceptance:** Parent delegates a subtask to a `researcher` child, gets a
  result back, respects depth/permission limits, and stays cost-bounded.
- **Size:** XL.

---

### F10 — Shell Execution  *(SCHEDULED — Wave 4; deps shipped)*

> **Status: scheduled.** Deferral preconditions met (F6 Permission, F4/F1 Hooks,
> F2 HITL all shipped). Re-scoped to a **Claude-Code-like** capability per user
> decision: host execution by default, config flip to a secure sandboxed shell.
> Full plan: [`docs/planning/10-shell-execution.md`](docs/planning/10-shell-execution.md).

- **Goal:** A `run_shell` tool that runs real shell commands **on the host by
  default** (project root, pipelines on), gated by the permission system + HITL,
  with a config flip (`mode: sandbox`) routing execution through a pluggable
  sandbox launcher (Docker/WSL/nsjail).
- **Gating:** Permission-system primary (F6 ask/allow/deny + HITL). F6 already
  ships `dangerous_default_deny=["shell:*"]`, so registering under the `shell`
  namespace (`shell:run_shell`) is default-deny-unless-allowlisted for free.
  Optional per-agent regex allowlist; always-on hardcoded denylist backstop.
- **Files:** `app/tools/shell.py` + `shell_models.py` (NEW), `shell_audit.py`
  (NEW), `app/agents/<id>/shell_policy.yaml` (NEW, `enabled:false`),
  `load_shell_config()` in [config.py](packages/ziro-core/src/ziro/core/config.py) +
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py), conditional registration in
  [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py) under `shell` ns, `permissions.yaml`
  allow+ask recipe, `hooks.yaml` audit entries. **No graph/node change** — the
  inline F6 gate + pre/post_tool hooks already wrap every call.
- **Approach:** Async subprocess tool with timeout, process-tree kill, output cap
  (twice), env scrubbing, optional cwd confinement, and a `ShellGate` backstop.
  Pluggable executor: host (`create_subprocess_shell`) vs sandbox (launcher prefix
  + `create_subprocess_exec`) behind the same `GateDecision`.
- **Depends on:** F6 Tool Permission (SHIPPED), F4/F1 Hooks (SHIPPED), F2 HITL
  (SHIPPED). All present on the current branch.
- **Risks:** Host blast radius is by design (Claude-Code trust model = human
  approves). Mitigated by HITL approval, denylist backstop, env scrub, timeout,
  audit. Containment is the opt-in `mode: sandbox`.
- **Acceptance:** Default off; permission-gated; host + sandbox execution both
  work; timeout/size-bounded; denylist enforced; fully audited; secrets not
  leaked; cross-platform; zero regression when disabled.
- **Size:** M (code) / L (hardening + sandbox + review). Four phases.

---

### F11 — Voice Input & Output  *(Track E · Wave 2)*

- **Goal:** Speak to the agent and hear its replies — speech-to-text on input,
  text-to-speech on output — behind a **pluggable provider interface** so each
  backend (local or cloud) is swappable by config, with no provider hard-wired.
- **Codebase impact:** Low on the graph — voice is an I/O shell around the
  existing turn. STT produces the text that becomes the `HumanMessage`; TTS
  consumes the final assistant text after `output_guard`. Mirrors the multimodal
  content path (F2) for audio attachments and the **guardrails backend pattern**
  (`app/guardrails/backends.py`) for the swap-by-config provider abstraction.
- **Files:** new `app/voice/` package (`models.py` `VoiceConfig`, `backends.py`
  with an `STTBackend` / `TTSBackend` protocol + local and cloud implementations,
  `pipeline.py` capture/playback), [main.py](packages/ziro-cli/src/ziro_cli/main.py) (mic capture →
  STT → input; final reply → TTS → playback, gated by a `--voice` flag /
  `/voice` command from F14), per-agent `app/agents/<id>/voice_policy.yaml`
  (`enabled`, `stt_backend`, `tt_backend`, model ids) resolved via
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) `load_voice_config` (mirror
  `load_shell_config` / `load_webfetch_config`), optional reuse of F2's audio
  content block for STT-of-attachment.
- **Approach:** Define `STTBackend.transcribe(audio) -> str` and
  `TTSBackend.synthesize(text) -> audio` protocols. Ship two implementations
  each: **local** (Whisper / faster-whisper for STT, Piper or Coqui for TTS —
  optional `voice-local` dependency group like `guardrails-local`) and **cloud**
  (OpenAI / Deepgram STT, OpenAI / ElevenLabs TTS via API key). Selection is
  per-agent config; a missing/disabled config → voice off (tool/flag invisible),
  exactly like F10's default-off posture. Streaming TTS chunks alongside the
  streamed reply where the backend supports it.
- **Depends on:** Nothing hard. Soft: F2 Multimodal (audio content blocks),
  F14 Command System (a `/voice` toggle), F12 CLI Revamp (TUI surfaces a
  push-to-talk indicator).
- **Parallel-safe:** Track E; owns `app/voice/`. Touches `main.py` — serialize
  with the other Track E features.
- **Risks:** Local model size/cold-start (lazy-load like the spaCy/Llama-Guard
  startup); mic/audio-device portability across OS (Windows-first per the repo);
  latency budget (gate streaming vs batch); secret handling for cloud keys (reuse
  the env-scrub discipline).
- **Acceptance:** A spoken turn is transcribed, answered, and read back; backend
  swaps local↔cloud via config with no code change; disabled config is a no-op.
- **Size:** L.

---

### F12 — CLI Revamp (TUI + `-p` Headless)  *(Track E · Wave 3)*

- **Goal:** One entry point, `claude -p`-style: `python -m app.main` **dispatches
  a full terminal UI by default**; a `-p`/`--print` flag flips the *same* program
  to **headless print mode** — read input (arg/stdin), run one turn, print the
  result (text or JSON), exit. The TUI gives a scrollable transcript, streaming
  markdown, live tool/todo panes, an interrupt/approval modal, and a status
  footer (agent, thread, model, token/cost); `-p` gives scriptable I/O.
- **Codebase impact:** Concentrated in the driver loop, not the graph. Today
  there are **two** entry points — interactive [main.py:74](packages/ziro-cli/src/ziro_cli/main.py)
  (`input()`/`print`) and headless [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py).
  This **unifies them**: `main.py` becomes the single front door that branches on
  `-p` into a shared core (profile resolve → build graph → run turn) wrapped by
  either the TUI front-end or the print front-end. `main.py` becomes the
  most-edited file and the integration point that renders every other surface —
  todos (F8), interrupts/approvals (F5/F6/F7), voice state (F11), queue depth
  (F13), command palette (F14) — which is why it lands last.
- **Files:** [main.py](packages/ziro-cli/src/ziro_cli/main.py) (arg parse → dispatch TUI vs `-p`),
  new `app/tui/` package (Textual app, transcript widget, status/footer widgets,
  tool/todo panes, interrupt modal), new `app/cli/runner.py` (the shared headless
  core extracted from `chat_once`), [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py)
  (kept as a thin alias over `main -p` for back-compat, or deprecated), small
  render hooks where the graph already streams.
- **Approach:** Refactor the run-one-turn logic out of `chat_once` into a shared
  core both front-ends call. **TUI path** (default): a Textual app — scrollback
  transcript rendering assistant markdown + reasoning blocks, a pane bound to
  `AgentState.todos` (F8) + `active_tools`, a modal rendering the shared HITL
  interrupt payload (F5) for approve/deny, a footer with profile/model/token/cost;
  consumes existing LangGraph stream events for incremental render. **`-p` path:**
  the core with a plain printer (text, or `--json` for machine output); a
  non-interactive interrupt policy = auto-deny/queue (the existing `chat_once`
  contract). Flag matrix mirrors Claude Code: bare → TUI, `-p "msg"` → headless,
  `-p` + stdin → pipe. Reuse `--user`/`--agent`/`--thread` across both.
- **Depends on:** Soft on everything it surfaces — F5 HITL (approval modal),
  F8 Todos (status pane), F11 Voice (mic indicator), F13 Queue (depth display),
  F14 Commands (palette). None are hard blockers (degrade gracefully), but it is
  scheduled **last in Track E** so it renders mature surfaces.
- **Parallel-safe:** No within Track E — owns `main.py` + the `chat_once`
  refactor; serialize after the other three. Fully parallel with Tracks A–D
  (no graph change).
- **Risks:** Terminal portability (Windows console quirks); TUI vs the streaming
  render path fighting; testability (keep logic in the shared core + widgets,
  snapshot-test); scope creep — ship the transcript + footer + interrupt modal
  first, panes second; back-compat — `-p` must reproduce the old `chat_once`
  output contract exactly so scripts don't break.
- **Acceptance:** Bare invocation runs the TUI with streamed markdown, live
  todo/tool panes, an in-TUI approval modal, and a status footer; `-p "msg"`
  (and `-p` + stdin) runs headless and prints the same result/JSON the old
  `chat_once` produced; both paths share one core; `--user`/`--agent`/`--thread`
  work in either mode.
- **Size:** L.

---

### F13 — Chat Queue  *(Track E · Wave 2)*

- **Goal:** Two-level queuing — **(a) inflight buffering**: messages typed while
  the agent is mid-turn are queued and processed in order (no dropped or
  interleaved input); **(b) a cross-thread worker queue**: submit a task/thread
  to run in the background, with concurrency control and result polling.
- **Codebase impact:** Driver-loop + a new background-runner package; no graph
  topology change (each job is an ordinary `build_graph` invocation on its
  thread, like Subagents F9 spawn children on namespaced threads).
- **Files:** new `app/queue/` package (`inflight.py` per-thread async input
  buffer; `worker.py` an `asyncio` worker pool with a bounded job queue +
  status registry; `models.py` `QueuedJob` / `JobStatus`),
  [main.py](packages/ziro-cli/src/ziro_cli/main.py) (non-blocking input → enqueue while a turn runs; drain
  in order), [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py) (a `--submit` / `--status`
  contract to enqueue and poll), optional persistence of the job registry in the
  store ([store.py](packages/ziro-core/src/ziro/memory/store.py)) so a background job survives restart.
- **Approach:** **Inflight:** wrap the input read so keystrokes/messages during
  an active turn append to a per-thread `asyncio.Queue`; the loop drains FIFO when
  the turn completes (and cooperates with F5 interrupts — a queued message never
  jumps an open approval). **Worker:** an `asyncio` task pool sized by config runs
  enqueued `(profile, thread, message)` jobs, recording status (`queued` →
  `running` → `done`/`error`) in an in-memory registry mirrored to the store;
  expose submit/poll via the CLI (and later the Telegram/MCP surface).
- **Depends on:** Soft: F5 HITL (ordering vs interrupts), F12 CLI Revamp (TUI
  shows queue depth/job status). No hard deps.
- **Parallel-safe:** Track E; owns `app/queue/`. Touches `main.py` /
  `chat_once.py` — serialize within the track.
- **Risks:** Ordering correctness under interrupts and compaction round-trips;
  unbounded growth (cap queue depth, backpressure); checkpointer thread
  proliferation for background jobs (namespace + reap like F9); race on the
  status registry (single-writer / lock).
- **Acceptance:** Typing during a turn queues and replays in order; a submitted
  background job runs to completion and its result is pollable; depth cap +
  backpressure enforced; ordering holds across an approval interrupt.
- **Size:** L.

---

### F14 — Command System (User Slash-Commands)  *(Track E · Wave 1)*

- **Goal:** A first-class **user slash-command** surface — `/help`, `/agent`,
  `/thread`, `/clear`, `/img`, `/voice`, `/queue`, etc. — dispatched **before the
  LLM** so control actions never cost a model call or pollute the transcript.
- **Codebase impact:** Pure driver-loop layer; zero graph change. Today the CLI
  has only ad-hoc handling (e.g. the planned `/img` attachment syntax from F2);
  this generalizes it into one registry. It is the **foundation of Track E** —
  the other three features expose themselves as commands (`/voice`, `/queue`,
  and TUI palette entries), so it ships **first** in the track.
- **Files:** new `app/commands/` package (`registry.py` a `Command` protocol +
  dispatch table, `builtins.py` the shipped commands), [main.py](packages/ziro-cli/src/ziro_cli/main.py)
  (intercept a leading `/` token → dispatch → skip the LLM turn when handled),
  [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py) (recognize the same commands for
  single-shot use where sensible), per-agent gating optional (some commands
  hidden per profile). Reuses existing entry points — `/agent` calls
  `select_profile`, `/thread` swaps the `RunnableConfig` thread, `/img` builds
  the F2 multimodal block.
- **Approach:** Define `Command(name, help, handler)` registered in a dispatch
  table; the loop checks a leading `/`, parses name + args, runs the handler
  (which may mutate session state, switch profile/thread, or print help) and
  returns control **without invoking the graph**. Unknown `/x` → a helpful
  "unknown command" + `/help`. Keep commands declarative so F11 (`/voice`),
  F13 (`/queue`), and F12 (palette) register into the same table. Distinct from
  agent-invokable skills/commands (out of scope here — this is the *user* surface).
- **Depends on:** Nothing. Other Track E features register commands into it.
- **Parallel-safe:** Track E foundation; owns `app/commands/`. Touches
  `main.py` — but first in the track, so it lands before the contention peaks.
- **Risks:** Collision between a command token and legitimate message text
  starting with `/` (require exact registered name, else treat as text);
  drift between `main.py` and `chat_once.py` handling (share the registry).
- **Acceptance:** `/help` lists commands; `/agent <id>` and `/thread <id>` switch
  without an LLM call; unknown command is handled gracefully; other features
  register their own commands through the registry.
- **Size:** M.

---

### F15 — Thinking Effort Switch  *(Track E · Wave 5)*

- **Goal:** Change the model's reasoning effort (`high`/`medium`/`low`/`off`)
  **mid-session** from the TUI/REPL — no restart, no env edit — so the user can
  trade latency for depth per turn.
- **Codebase impact:** Low. Today reasoning is frozen at startup:
  [config.py](packages/ziro-core/src/ziro/core/config.py) reads `OPENROUTER_REASONING_EFFORT` once and
  bakes `extra_body={"reasoning":{"effort":…}}` into `get_llm()`
  ([config.py:404-407](packages/ziro-core/src/ziro/core/config.py)). The switch makes effort a *runtime*
  parameter and rebinds the LLM, reusing the existing rebuild precedent
  (`ChatSession.rebuild_for_model` in [session.py](packages/ziro-cli/src/ziro_cli/commands/session.py)).
- **Files:** [config.py](packages/ziro-core/src/ziro/core/config.py) (`get_llm(..., reasoning_effort=…)`
  param overriding the env default; honor `supports_parameter(model,"reasoning")`),
  [session.py](packages/ziro-cli/src/ziro_cli/commands/session.py) (`rebuild_for_effort` mirroring
  `rebuild_for_model`), [builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`/think
  <high|medium|low|off>` command), [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) +
  [widgets.py](packages/ziro-cli/src/ziro_cli/tui/widgets.py) (footer effort indicator + a key-binding that
  cycles effort), [main.py](packages/ziro-cli/src/ziro_cli/main.py) (REPL `/think`).
- **Approach:** Thread `reasoning_effort` through the same path `model` already
  takes (`AgentProfile.model` → `get_llm`). `/think` (and a TUI keybinding) mutate
  session state and call `rebuild_for_effort`, which rebuilds `llm_with_tools` and
  the graph binding exactly like a model swap. Gate on the model catalog: if the
  active model doesn't support `reasoning`, show a clear "model has no thinking"
  message instead of a 400. Show the live value in the footer.
- **Depends on:** Nothing. Soft: F14 Commands (`/think` registers into the table),
  F12 TUI (footer/keybinding surface) — both shipped.
- **Parallel-safe:** Yes — additive footer widget + a config param; parallel with
  F16. Coordinate `app/tui/app.py` edits with other Track-E add-ons.
- **Risks:** Mid-stream switch must land at a clean turn boundary (apply on the
  *next* turn, never mid-stream); models that reject `reasoning` (guard via
  `model_specs`); ensure the summary LLM stays reasoning-off regardless.
- **Acceptance:** `/think low` then a turn runs at low effort; footer reflects it;
  survives across turns; unsupported model degrades with a message; no restart.
- **Size:** M.

---

### F16 — Context Progress Bar  *(Track E · Wave 5)*

- **Goal:** A live context-usage meter that appears at the **bottom-right of the
  TUI once usage passes 50%** of the usable input budget, so the user sees
  compaction approaching.
- **Codebase impact:** Low, TUI-local. The math already exists — compaction
  computes the exact budget every turn:
  [window.py](packages/ziro-core/src/ziro/compaction/window.py) `usable_input_budget` /
  `trigger_tokens` and [tokenizer.py](packages/ziro-core/src/ziro/compaction/tokenizer.py)
  `count_request_tokens`. The footer already reads token usage from stream
  `values` ([widgets.py:318-361](packages/ziro-cli/src/ziro_cli/tui/widgets.py) `StatusFooter`). F16 turns
  those numbers into a percentage gauge.
- **Files:** [widgets.py](packages/ziro-cli/src/ziro_cli/tui/widgets.py) (new `ContextMeter` Static/widget,
  bottom-right, hidden below 50%, color-ramps amber→red toward the trigger),
  [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) (mount it; update on each stream `values`
  event), [styles.tcss](packages/ziro-cli/src/ziro_cli/tui/styles.tcss) (dock bottom-right),
  small reuse of [window.py](packages/ziro-core/src/ziro/compaction/window.py) to expose
  `usable_input_budget` + `trigger_tokens` for the denominator (no compaction
  topology change).
- **Approach:** On each render tick, compute `pct = current_request_tokens /
  usable_input_budget(model)`. Below `0.5` the widget is hidden; at/above it
  docks bottom-right showing `▕▏ NN%` with the compaction trigger marked, ramping
  color as `pct → trigger_pct`. Pull the denominator from the same model-aware
  budget compaction uses so the bar and the actual trigger never disagree.
- **Depends on:** Nothing. Soft: F12 TUI (shipped). Reuses compaction window math.
- **Parallel-safe:** Yes — a self-contained docked widget; parallel with F15.
- **Risks:** Token count drift vs the real trigger (share one source of truth in
  `window.py`); cheap per-tick recompute (reuse the already-counted request
  tokens, don't re-tokenize); terminal-resize layout for the docked corner.
- **Acceptance:** Below 50% nothing shows; crossing 50% reveals the bar bottom-
  right; it tracks toward the trigger and matches when compaction actually fires;
  resize-safe.
- **Size:** S/M.

---

### F18 — Universal MCP Connectors + OAuth  *(Track F · Wave 5)*

- **Goal:** Support **every** MCP connector kind — `stdio`, `sse`,
  `streamable_http`, `websocket`, **and OAuth-protected HTTP servers** — and add
  a **live connection manager** so servers can be connected, disconnected, and
  **reconnected at runtime** (the backbone the F17 panel drives).
- **Codebase impact:** Centered on [mcp_client.py](packages/ziro-core/src/ziro/tools/mcp_client.py),
  which today builds connections (`_build_connection`) and fetches tools eagerly
  per call with **no persistent session and no auth flow** — every
  `get_tools()` opens and closes a fresh session ([mcp_client.py:6-13](packages/ziro-core/src/ziro/tools/mcp_client.py)).
  F18 adds (a) an OAuth connection builder and (b) a long-lived manager with
  reconnect.
- **Files:** [mcp_client.py](packages/ziro-core/src/ziro/tools/mcp_client.py) (OAuth branch in
  `_build_connection`; pass the MCP SDK auth provider / bearer headers), new
  `app/tools/mcp_manager.py` (`McpManager`: per-server lifecycle —
  `connect`/`disconnect`/`reconnect`/`status`, holds the `MultiServerMCPClient`,
  re-ingests on reconnect), new `app/tools/oauth.py` (OAuth2 authorization-code +
  device-code flows, PKCE, token cache under `data/mcp_oauth/`, refresh),
  `mcp_servers.yaml` schema (`auth:` block — `type: oauth`, `client_id`,
  `scopes`, `token_url`/discovery), [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py)
  (`reingest_mcp_server` to swap one server's tools in the live registry),
  [config.py](packages/ziro-core/src/ziro/core/config.py) (`load_mcp_config` already exists).
- **Approach:** Keep the per-transport `_build_connection` switch and add an
  `auth` overlay: for `type: oauth`, run the flow (`oauth.py`) once, cache tokens,
  inject `Authorization: Bearer` (and auto-refresh) into the `streamable_http`/
  `sse` connection headers. The `McpManager` holds connection state per server
  (`disconnected`/`connecting`/`connected`/`error` + last error), exposes async
  `connect/disconnect/reconnect`, and on (re)connect fetches tools and calls
  `reingest_mcp_server` so the registry/discovery surface stays current. Failures
  stay non-fatal (existing `_fetch_one` posture).
- **Depends on:** Nothing hard. Lean on `langchain-mcp-adapters` auth support +
  the MCP Python SDK OAuth provider (verify current API via Context7 before
  coding).
- **Parallel-safe:** Yes — owns the MCP client layer (Track F). Coordinate the
  `reingest_mcp_server` addition with `bootstrap.py`.
- **Risks:** OAuth flow needs a browser/callback or device code — must work
  headless (device code) and in TUI; token storage security (scrub like env,
  `data/` perms); reconnect must not double-register tools (idempotent re-ingest);
  long-lived sessions vs the current open/close-per-call simplicity (lifecycle +
  cleanup on exit).
- **Acceptance:** An OAuth-protected MCP server authenticates and its tools load;
  all four transports work; a server can be disconnected and reconnected at
  runtime with its tools re-ingested; failures stay non-fatal; tokens refresh.
- **Size:** L.

---

### F17 — MCP Control Panel  *(Track E + F · Wave 6)*

- **Goal:** A Claude-Code-style **MCP panel in the TUI** — list configured
  servers with live status, view their tools, and **connect / disconnect /
  reconnect** a server on demand without restarting.
- **Codebase impact:** UI over Track F. The graph and registry are untouched; the
  panel is a new Textual screen/modal driving `McpManager` (F18). Mirrors the
  existing modal pattern ([app/tui/modals.py](packages/ziro-cli/src/ziro_cli/tui/modals.py) `ApprovalModal`).
- **Files:** new `app/tui/mcp_panel.py` (a `ModalScreen` listing servers ×
  status × tool counts, with connect/reconnect/disconnect actions),
  [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) (keybinding + action to open it),
  [builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`/mcp` command opens the panel / prints
  status in the REPL), reads `McpManager.status()` and calls its
  `connect/disconnect/reconnect` (F18), [styles.tcss](packages/ziro-cli/src/ziro_cli/tui/styles.tcss).
- **Approach:** The panel renders `McpManager`'s per-server status and tool
  inventory; row actions call the manager's async lifecycle methods and refresh on
  completion (spinner while `connecting`, error text on failure). `/mcp` works in
  both surfaces — opens the panel in the TUI, prints a status table in the REPL.
  No registry rewrite: re-ingest is the manager's job (F18).
- **Depends on:** **F18** (hard — needs the live manager + status API). Soft: F12
  TUI (shipped), F14 Commands (`/mcp`).
- **Parallel-safe:** No vs F18 (sequence after it). Parallel with F15/F16 once
  F18's manager API is stubbed; coordinate `app/tui/app.py` edits within Track E.
- **Risks:** Async lifecycle actions blocking the UI thread (run in workers, never
  on the event loop); stale status after background reconnect (subscribe/refresh);
  OAuth flow surfacing *inside* the TUI (delegate to F18, show a "authorize in
  browser / enter code" prompt).
- **Acceptance:** Panel lists every configured server with live status; a down
  server reconnects from the panel and its tools reappear in discovery; `/mcp`
  works in TUI and REPL; UI never freezes during a connect.
- **Size:** L.

---

### F19 — Installable Package + Project-Based Config  *(Track G · Wave 8, replanned)*

> **Replan 2026-07-03 — split into F19a/b/c; binaries (F19d) deferred.**
> Already PARTIAL: `[project.scripts] ziro = "app.main:main"` exists
> (`pyproject.toml:83-86`) — the `main_cli` premise below is stale.
> - **F19a Roots & Data (M):** split `PROJECT_ROOT` into `PACKAGE_ROOT` /
>   `WORKSPACE_ROOT` (cwd project; the **confinement anchor** for
>   `app/fs/tools.py`, `ShellGate`, rag) / `USER_ROOT` (`~/.ziro`); repoint the
>   CWD literals (`./data/memories.db`, `./data/checkpoints.db`,
>   `./data/faiss_*`, `./skills`, `models/…`, TUI logs); data partition:
>   checkpoints/FAISS/audit/logs per-project, memories/OAuth-tokens/
>   model-catalog/ui-prefs/models per-user (secrets never inside a repo).
> - **F19b Layering + Trust (L):** `resolve_config_layers()` + layered
>   discovery (agents, `.subagents/*.agent.md`, skills) + **folder-trust gate**
>   (prompt + `~/.ziro/trusted.json`; untrusted project layer: MCP stdio,
>   shell hooks, repo `.env`, permission **widening** all ignored — project
>   config may narrow, never widen) + `ziro init`.
> - **F19c Packaging (M):** real `[project.optional-dependencies]` extras
>   (`voice-local`, `guardrails-local`; today they're PEP 735 dependency-groups
>   pip can't install), **fail-closed** guardrails degrade when enabled with
>   deps missing, wheel force-include for bundled YAML/`SKILL.md`/dot-dir
>   `.subagents`, pipx smoke.
> - **F19d Binaries: DEFERRED** — the planned PyInstaller `excludes` strip
>   torch/transformers that base RAG hard-requires.
> Full audit: [`docs/superpowers/specs/2026-07-03-pending-features-replan-design.md`](docs/superpowers/specs/2026-07-03-pending-features-replan-design.md).

- **Goal:** Make Ziro an **installable, OS-wide CLI** (`ziro`) that runs
  from **any directory** with **per-directory settings, policies, agents, skills,
  and subagents** — Claude-Code-style. Distributed **pipx/PyPI first, standalone
  binaries (Linux/Windows/macOS) as a second artifact**. Config resolves by
  **layered discovery**: `./.ziro/` (project) → `~/.ziro/` (user) →
  bundled package defaults.
- **Codebase impact:** Two parts. (1) **Packaging** — add a console entry point +
  build config; bundle the default agents/skills as package data. (2)
  **Config discovery** — today paths anchor to the repo root
  ([paths.py](packages/ziro-core/src/ziro/core/paths.py) `PROJECT_ROOT`, `AGENTS_DIR`, `SKILLS_DIR`,
  `DATA_DIR`) and `AgentProfile` resolves `app/agents/<id>/`
  ([agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py)). F19 generalizes both into a
  precedence chain so the *current working directory* can own config.
- **Files:** [pyproject.toml](pyproject.toml) (`[project.scripts] ziro =
  "app.main:main_cli"`, build backend, package-data for bundled
  `app/agents/`+`skills/`), [paths.py](packages/ziro-core/src/ziro/core/paths.py) (resolve layered roots:
  cwd `.ziro/` → `~/.ziro/` → installed package dir; `DATA_DIR` →
  project-local `.ziro/data/`), [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py)
  (search agents/subagents/skills across the layer chain, most-specific wins;
  per-file fallback already exists — extend it across layers), new
  `app/cli/init.py` (`ziro init` scaffolds `./.ziro/` with starter
  agents/policies in the cwd), packaging CI (PyInstaller/Nuitka spec +
  GitHub Actions release matrix for the three OSes), [startup.py](packages/ziro-cli/src/ziro_cli/cli/startup.py)
  (model downloads land under the resolved data dir).
- **Approach:** Introduce a `resolve_config_layers()` that returns the ordered
  search roots; every existing `load_*`/profile lookup walks it (cwd project dir
  shadows user dir shadows bundled defaults), so a project folder can ship its own
  `agents/`, `.subagents/`, `skills/`, and policy YAMLs while still inheriting
  unset files from the user/bundled layers. `ziro init` writes a minimal
  `./.ziro/`. Packaging: a `[project.scripts]` entry for pipx/PyPI first;
  then a frozen-binary build (lazy/optional audio + ML deps so the base binary
  stays sane). Keep the repo-root layout working in dev (it becomes the "bundled
  defaults" layer).
- **Depends on:** Nothing hard. Soft coordination: any feature touching
  `agent_profiles.py` resolution (F17/F18 read MCP config via the profile) — land
  the layering as an additive resolver so their `load_*` calls are unaffected.
- **Parallel-safe:** Yes — own track (G); no graph/driver-loop/TUI code. The one
  shared file is `agent_profiles.py` (additive layer resolver).
- **Risks:** `PROJECT_ROOT` is referenced widely — audit every consumer before
  repointing (grep `paths.py` importers); frozen binaries + native deps
  (faster-whisper/torch/spaCy) bloat/break — keep them optional extras, binary
  ships the text core; Windows/macOS path + permission quirks; data-dir migration
  for existing `./data/` users (back-compat shim).
- **Acceptance:** `pipx install` yields a working `ziro` on all three OSes;
  running it in a folder with `./.ziro/` uses that folder's agents/policies/
  skills/subagents, falling back to user then bundled defaults; `ziro init`
  scaffolds a project; standalone binary launches the text core without a host
  Python; dev repo-root run still works.
- **Size:** XL.

---

## 5b. Batch 3 (F20–F23) — Track H: Embeddability & Extensibility

> **Batch 3** turns Ziro from a runtime terminal into a **library + CLI over
> one core**, adds a **unified capability plane** (add voice/guardrails/shell/
> webfetch *after* install via a command or a TUI button — pip extra + model
> download + policy flip, managed with a guided fallback for frozen/locked envs),
> and **flavours** (named preset bundles of agents + capabilities + policies).
> New **Track H**. Full design:
> [`docs/superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](docs/superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md).
> Hard substrate: **F19** (layered config + extras split), **F14** (commands),
> **F12** (TUI / `TurnRunner`), plus the four features refactored into the registry
> (**F10** shell, **F11** voice, guardrails, **F-webfetch**). No graph topology or
> `AgentState` change — Track H adds packages and re-points front doors.

```
   ┌──────────────────────┐     ┌──────────────────────────────┐
   │ SDK FACADE (F20)      │     │ CAPABILITY REGISTRY+MGR (F21) │  (F20 ∥ F21;
   │ ziro/ public pkg │     │ app/capabilities/ + refactor  │   independent
   │ CLI = thin SDK client │     │ voice/guardrails/shell/webfetch│  packages)
   └──────────┬───────────┘     └───────────────┬──────────────┘
              │                                  │
              │                 ┌────────────────┴───────────────┐
              │                 ▼                                ▼
              │        ┌──────────────────┐         ┌──────────────────────┐
              └───────▶│ CAP TUI + CMDS   │◀────────│ FLAVOURS (F22)        │
                       │ (F23: panel +    │         │ flavours/<n>.yaml     │
                       │  /capability)    │         │ init + /flavour use   │
                       └──────────────────┘         └──────────────────────┘
```

### F20 — SDK Facade & Core/CLI Split  *(Track H · Wave 7)*

- **Goal:** Publish a stable, semver'd **importable Python SDK** (`ziro`
  package) so anyone embeds the agent loop in their own codebase, with the CLI
  (F19 `main_cli` + TUI + `chat_once`) re-pointed to be a **thin client of the
  same SDK** — one core, two faces.
- **Codebase impact:** Additive package + a driver-loop re-wire. The seam already
  exists: the F12 `TurnRunner` is the shared turn core both faces use, so the SDK
  owns "profile → `build_graph` → `TurnRunner`" and the front-ends own rendering.
- **Files:** new `ziro/` package (`__init__.py` public exports, `agent.py`
  `Ziro`, `capabilities.py` `CapabilitiesHandle`, `types.py`),
  [main.py](packages/ziro-cli/src/ziro_cli/main.py) + [cli/runner.py](packages/ziro-cli/src/ziro_cli/cli/runner.py) +
  [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py) (construct via the SDK path),
  [pyproject.toml](pyproject.toml) (expose `ziro` as an importable package;
  console entry stays `main_cli`).
- **Approach:** `Ziro(user=, agent=|flavour=, thread=, model=)` resolves an
  `AgentProfile`, builds the registry + graph, and drives turns through
  `TurnRunner` — `chat`/`achat`/`stream`/`astream`, `capabilities`,
  `use_flavour`, a context manager opening/closing store + checkpointer. Advanced
  users get `.graph` / `.as_runnable()` to mount Ziro as a **sub-graph** in
  their own LangGraph (the embeddable-component path; the compiled graph is
  already a `Runnable`). The CLI re-wire keeps the `-p`/`--json` output
  byte-identical to F12.
- **Depends on:** F12 (`TurnRunner`), F19 (packaging). Soft: F21 (capabilities
  handle), F22 (flavour arg).
- **Parallel-safe:** Yes — owns `ziro/`; the CLI re-wire is serialized within
  Track H but parallel with Tracks A–G.
- **Risks:** Public-surface drift (semver `ziro` only; `app.*` internal;
  pin `__all__` with a surface test); CLI re-wire regressions (TurnRunner is the
  shared core — snapshot-test the `-p` contract).
- **Acceptance:** `from ziro import Ziro; Ziro(user="u").chat("hi")`
  works in a fresh venv with no repo checkout; CLI/`chat_once` ride the SDK with
  identical `-p`/JSON output; `.graph` mounts in a host LangGraph.
- **Size:** L.

---

### F21 — Capability Registry & Manager  *(Track H · Wave 7)*

- **Goal:** A **unified capability plane** — one `add` / `remove` / `status`
  surface that pulls a pip extra, downloads models, and flips a policy to enable a
  capability **after install**, **managed with guard rails** (auto in-process when
  the env allows; guided fallback for frozen/locked/offline). Refactor the four
  existing optional features (voice, guardrails, shell, webfetch) into it.
- **Codebase impact:** New package + descriptors over **existing** policy switches.
  Today each feature hard-codes its own policy file, dep group, and model-download
  path; F21 makes them uniform `Capability` descriptors driven by one manager. No
  graph change — the manager only flips policy YAML (existing loaders read it) and
  re-registers tools/backends through existing seams.
- **Files:** new `app/capabilities/` (`models.py` `Capability`/`ModelArtifact`/
  `PolicyPatch`/`CapabilityState`, `registry.py` `CapabilityRegistry` +
  entry-point discovery **seam**, `manager.py` `CapabilityManager`,
  `builtins.py` the four descriptors, `context.py` `CapabilityContext`),
  small hooks in [bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py) (re-register shell/webfetch
  on enable), reuse [startup.py](packages/ziro-cli/src/ziro_cli/cli/startup.py) downloader +
  `resolve_models_dir()` (F19), audit via the F10 shell-audit sink shape.
- **Approach:** `Capability` declares `extras`, `probe_imports`, `model_artifacts`,
  `policy_targets`, `requires_restart`, and `on_enable`/`on_disable`/`detect`
  hooks. `CapabilityManager.add` detects the install env
  (`frozen`/`in_venv`/`pip_writable`/`network` → `can_pip`); when auto-capable it
  runs `python -m pip install ziro[<extra>]` (**only registry-declared
  extras**), downloads models, flips the policy in the project layer, and
  hot-loads; otherwise it does the model-download + policy-flip it can and returns
  the exact pip command, marking "deps pending" so a re-check auto-completes. One
  capability op per session (lock); every op audited + traced.
- **Depends on:** F19 (extras split, layered policy + `resolve_models_dir`), F14
  (commands consume it), and the four refactored features (F10/F11/guardrails/
  webfetch). Soft: F4 Hooks (capability lifecycle telemetry).
- **Parallel-safe:** Yes — owns `app/capabilities/`; parallel with F20.
- **Risks:** In-process pip into the wrong interpreter (require detected venv/pipx
  + writable site-packages, else guided; `sys.executable -m pip` only); hot-load
  limits (audio/native init → `requires_restart` flag, report "restart to
  activate"); policy-file rewrites losing comments (ruamel round-trip when present,
  always into the project layer); model-source security (pinned refs + `sha256`).
- **Acceptance:** `status` reports deps/models/enabled/ready for all four; in a
  venv `add voice-local` installs + downloads + flips + hot-loads with no reinstall;
  a frozen binary falls back to guided (no pip, models+policy done, command
  returned); shell/webfetch/voice/guardrails enable+disable through the manager
  with unchanged observable behavior; manager-unused behavior is identical.
- **Size:** XL.

---

### F22 — Flavours  *(Track H · Wave 7)*

- **Goal:** Named **preset bundles** — a `flavour.yaml` manifest of agents +
  enabled capabilities + policy overrides — scaffoldable (`init --flavour`) and
  **runtime-switchable** (`/flavour use`). Bundled: `minimal`, `research`,
  `coder`, `voice-assistant`, `guarded`.
- **Codebase impact:** Additive manifest + loader over the F19 layer chain and the
  F21 manager. No graph change.
- **Files:** new `flavours/<name>.yaml` (bundled, package-data), `FlavourManifest`
  loader in [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) (walks
  `resolve_config_layers()`, most-specific wins), [cli/init.py](packages/ziro-cli/src/ziro_cli/cli/init.py)
  (`--flavour` seeds the project + runs managed `add` per capability),
  [commands/builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`/flavour list|use`),
  [commands/session.py](packages/ziro-cli/src/ziro_cli/commands/session.py) (apply on switch via
  `rebuild_for_agent`).
- **Approach:** A manifest names `default_agent`, `agents`, `capabilities`,
  `policies`, `model`. Selecting a flavour (SDK `flavour=`, CLI `--flavour`, or
  `/flavour use`) sets the active profile to its default agent, ensures its
  capabilities via the F21 manager (auto/guided), and applies policy overrides.
  `ziro init --flavour coder` scaffolds `./.ziro/` seeded from the
  flavour. Flavours resolve through the same layer chain as agents, so a project
  can ship or override one.
- **Depends on:** F21 (capability manager), F19 (layered config + `init`). Soft:
  F14 (`/flavour`), F20 (SDK `flavour=` arg).
- **Parallel-safe:** After F21 within Track H.
- **Risks:** A flavour requesting an unavailable capability in a locked env —
  surface the guided steps, don't hard-fail the switch; flavour/agent id collisions
  across layers (annotate source layer like F19 does for agents).
- **Acceptance:** `init --flavour coder` scaffolds a runnable project with the
  coder agent + its capabilities; `/flavour use research` switches at runtime;
  bundled flavours resolve through the F19 layer chain; a project flavour shadows a
  bundled one.
- **Size:** M.

---

### F23 — Capability TUI Panel + Commands  *(Track H · Wave 7)*

- **Goal:** The **command/button** surface for capabilities — `/capability
  list|add|remove|status` in both faces, and a **TUI panel** where a capability is
  added or removed from a **button click** (off the event loop, guided modal on a
  locked env). The literal "tweak it / add that capability" UX from the goal.
- **Codebase impact:** UI over F21, mirroring the F17 MCP-panel pattern. No graph
  or registry rewrite.
- **Files:** new `app/tui/capability_panel.py` (a `ModalScreen` — rows =
  capability × state × `[Add]`/`[Remove]`, actions run in a Textual **worker**),
  [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) (keybinding + action to open it),
  [app/tui/styles.tcss](packages/ziro-cli/src/ziro_cli/tui/styles.tcss), [commands/builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py)
  (`/capability` opens the panel in the TUI, prints a table in the REPL),
  [cli/chat_once.py](packages/ziro-cli/src/ziro_cli/cli/chat_once.py) (recognize `/capability` non-interactive
  → auto mode, print `AddResult`).
- **Approach:** The panel renders `CapabilityManager.status()` and drives
  `add`/`remove` per row in a worker (spinner during pip/download, never blocking
  the UI); a locked/frozen env opens a guided modal (exact command + a re-check
  button). `/capability` works in both surfaces; the footer shows the active
  flavour (F22).
- **Depends on:** **F21** (manager + status, hard), F20 (SDK-backed session), F12
  (TUI, shipped), F14 (commands).
- **Parallel-safe:** After F21 + F20 within Track H. Parallel with Tracks A–G.
  Coordinate `app/tui/app.py` edits with the other Track-E TUI add-ons (one owner
  rule, like F15/F16/F17).
- **Risks:** Long pip/download blocking the event loop (Textual workers only);
  stale panel state after a background add (re-detect + refresh); guided/OAuth-style
  prompts surfacing inside the TUI (delegate to the manager, show "run this /
  re-check").
- **Acceptance:** The panel lists every capability with live state; a button adds
  or removes one without freezing the UI; a locked env shows the guided modal;
  `/capability` works in TUI and REPL.
- **Size:** M.

---

### F24 — Fast Startup & Background Model Warmup  *(Track I · independent, no hard deps)*

- **Goal:** Cut perceived cold-start from ~20 s of blank screen to a UI in ~5 s by
  loading the embedding model on a background thread and removing a ~9 s HuggingFace
  Hub network stall — **without ever serving degraded data**. The governing
  constraint is *correctness*: speed comes from *when* work happens, never from
  quietly doing less.
- **Codebase impact:** Cross-cutting but additive. Measured cold start is ~20.5 s,
  all of it blocking before the banner/TUI paints: `get_embeddings()`
  ([config.py:460-471](packages/ziro-core/src/ziro/core/config.py)) is ~20 s (mostly `import
  sentence_transformers` + ~9 s of HF Hub revision checks — proven by
  `HF_HUB_OFFLINE=1` dropping the constructor 9242 ms→321 ms), and it sits on the
  pre-UI path twice: `get_store()` ([store.py:26-35](packages/ziro-core/src/ziro/memory/store.py)) and
  `build_graph` → `index_descriptions()` ([graph.py:241](packages/ziro-core/src/ziro/graph/graph.py)). The
  OpenRouter `/models` fetch ([model_specs.py:86-104](packages/ziro-core/src/ziro/core/model_specs.py)) adds
  a blocking network call.
- **Files:** new `app/core/embeddings.py` (`EmbeddingsProvider` readiness gate),
  [config.py](packages/ziro-core/src/ziro/core/config.py) (`get_embeddings` delegates),
  [store.py](packages/ziro-core/src/ziro/memory/store.py) (lazy-embed proxy),
  [graph.py](packages/ziro-core/src/ziro/graph/graph.py) (schedule the tool index on the warm),
  [registry.py](packages/ziro-core/src/ziro/tools/registry.py) (search waits during warm),
  [retriever.py](packages/ziro-core/src/ziro/rag/retriever.py), [model_specs.py](packages/ziro-core/src/ziro/core/model_specs.py)
  (disk-cached catalog), [runner.py](packages/ziro-cli/src/ziro_cli/cli/runner.py) / [main.py](packages/ziro-cli/src/ziro_cli/main.py) /
  [app/tui/](packages/ziro-cli/src/ziro_cli/tui/) (paint-before-warm + a `● warming…` indicator),
  [startup.py](packages/ziro-cli/src/ziro_cli/cli/startup.py) (`ensure_embeddings` pre-download).
- **Approach:** **"Defer, don't degrade."** Decouple UI readiness from data
  readiness: a process-wide `EmbeddingsProvider` (`cold`/`warming`/`ready`/`failed`)
  owns the model and is warmed on a daemon thread at launch; `get_embeddings()`
  blocks-until-ready (so every existing caller still gets the real model). Each
  embedding consumer (`registry.search`, memory dedup, RAG) **awaits readiness**
  during warmup and uses the correct semantic path — the keyword/substring fallbacks
  fire only on permanent failure, never on a warmup timing accident. Pin embeddings
  with `local_files_only=True` (+ one-time online fallback) to kill the HF Hub stall
  *and* prevent embedding drift against the FAISS index; disk-cache the model
  catalog with a TTL. Full design:
  [`docs/planning/24-fast-startup.md`](docs/planning/24-fast-startup.md).
- **Depends on:** Nothing (every touched file is shipped). Soft: F12 (TUI footer),
  F15 (footer-indicator precedent).
- **Parallel-safe:** Yes — no graph/`AgentState` change; coordinate the
  `get_embeddings()` callers through the new provider in one batch.
- **Risks:** A warmup-time query returning a degraded result (the cardinal sin) —
  prevented by routing every consumer through the blocking-until-ready gate;
  offline-uncached machine — covered by the online fallback + `ensure_embeddings`
  pre-download; blocking a coroutine on a thread event — bounded + visible, the TUI
  runs the graph off the UI thread.
- **Acceptance:** UI paints in ≈5 s (not ≈20 s); **no** consumer ever returns a
  keyword/substring result while the model is merely warming (only on permanent
  failure); no HF Hub network call on a cached machine; catalog served from disk
  cache; `● warming…` indicator clears on ready; `mypy .` clean; memory/tools/rag
  suites pass unchanged (no accuracy change).
- **Size:** L.

---

### F25 — Background MCP Connect + Startup Indicator  *(Track I · dep: F24 · **SHIPPED**)*

> **Status: shipped** (`app/cli/runner.py` `_mcp_task`/`_connect_mcp`/
> `startup_status`; footer `connecting MCP (n)` in `app/tui/widgets.py`).

- **Goal:** Paint the interactive UI before MCP servers finish connecting (~24-30s in
  a real config), so the TUI appears at ~build time (~9.5s) instead of after MCP
  settles — with MCP tools appearing live as each server connects and an honest
  `● warming model · connecting MCP (n)…` indicator.
- **Codebase impact:** Low/additive. `TurnRunner._rebuild`
  ([runner.py:155-176](packages/ziro-cli/src/ziro_cli/cli/runner.py)) awaits `mcp_manager.connect_all()` before
  the build is painted; F25 wires the graph with **local tools**, paints, then
  connects MCP on a **background task** (interactive only — headless still awaits so
  its single turn has the full surface). The `McpManager` already connects
  concurrently and ingests each server's tools into the shared live registry
  ([mcp_manager.py:127-199](packages/ziro-core/src/ziro/tools/mcp_manager.py)), so MCP tools appear in
  discovery as they come online — no manager change.
- **Files:** [runner.py](packages/ziro-cli/src/ziro_cli/cli/runner.py) (`_mcp_task`, `_connect_mcp`,
  `_cancel_mcp_task`, `_rebuild` reorder, `session()` cleanup, `startup_status()`),
  [app/tui/widgets.py](packages/ziro-cli/src/ziro_cli/tui/widgets.py) (`StatusFooter.set_startup`),
  [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) (on_mount poll, stop-on-ready),
  [main.py](packages/ziro-cli/src/ziro_cli/main.py) (REPL banner hint). Full design:
  [`docs/planning/25-background-mcp-connect.md`](docs/planning/25-background-mcp-connect.md).
- **Approach:** "Defer, don't degrade" for tools: local tools fully available at
  paint; MCP tools (already best-effort/non-fatal) arrive within seconds, never
  surfacing wrong data (discovery only ever returns registered tools). A unified
  indicator polls `startup_status()` (model warm + MCP connecting) until both settle.
- **Depends on:** F24 (shipped). **Parallel-safe:** Yes — no graph/`AgentState` change.
- **Risks:** A first turn needing a not-yet-connected MCP tool (best-effort by design;
  indicator shows tools arriving; headless awaits); background-task teardown (cancel +
  await before `aclose()`).
- **Acceptance:** Interactive paints before `connect_all` completes; headless still
  awaits; MCP tools appear live; indicator clears on ready; clean teardown; `mypy .`
  clean; suite green.
- **Size:** M.

---

### F26 — Instant Usable TUI  *(Track I · dep: F25)*

- **Goal:** The TUI **appears in <1s and is usable immediately** (input box, transcript,
  footer) while the heavy ML/LLM imports (~5.7s torch via langchain) and graph build
  (~5s) finish on a background thread; any turn typed before the engine is ready is
  **queued** and runs the moment it is — nothing removed, nothing lost. Fixes the
  remaining ~10-11s blank-screen that F24/F25 didn't (those are *necessary* import +
  build work, so the fix is to paint a live shell over them, not to delete them).
- **Codebase impact:** Driver-loop + TUI only; no graph/`AgentState`/persona change.
  Today `_launch_tui` ([main.py:396-461](packages/ziro-cli/src/ziro_cli/main.py)) imports the TUI (which pulls
  torch via [app/tui/app.py:22](packages/ziro-cli/src/ziro_cli/tui/app.py) `TurnRunner` + [:34](packages/ziro-cli/src/ziro_cli/tui/app.py)
  `register_builtins`→session→graph), then **blocks on `started.wait()`**
  ([main.py:447](packages/ziro-cli/src/ziro_cli/main.py)) before painting. F26 makes the shell torch-free, boots
  the app with **no runner**, and late-binds the built engine via `call_from_thread`.
- **Files:** [app/tui/app.py](packages/ziro-cli/src/ziro_cli/tui/app.py) (torch-free imports, late-bound runner +
  `attach_runner`/`boot_failed`, `_pending_input` queue + booting gate,
  `_drain_pending`), [app/cli/runner.py](packages/ziro-cli/src/ziro_cli/cli/runner.py) (`startup_status.build_ready`),
  [app/tui/widgets.py](packages/ziro-cli/src/ziro_cli/tui/widgets.py) (booting footer/transcript line),
  [main.py](packages/ziro-cli/src/ziro_cli/main.py) (non-blocking launch + bg build). Full design:
  [`docs/planning/26-instant-usable-tui.md`](docs/planning/26-instant-usable-tui.md).
- **Approach:** Split "paint the shell" (pure Textual, no torch) from "build the engine"
  (torch + graph on the bg loop). Verified: `app.tui.modals/theme/widgets` +
  `graph.interrupts` are torch-free; only the two named imports pull torch. Boot the
  shell, queue input on `build_ready`, drain in order once the runner attaches. Reuses
  the F25 `startup_status` poll + footer indicator. **Phase 1** (paint after imports,
  ~5.7s, low risk) ships before **Phase 2** (torch-free import → <1s, late-bound runner).
- **Depends on:** F25 (shipped — the indicator + `startup_status`). **Parallel-safe:**
  Yes — no graph change.
- **Risks:** Running a turn before the graph is built (gated on `build_ready`, queued
  otherwise); `attach_runner` thread-safety (`call_from_thread` only); torch leaking
  back into the shell import (a subprocess test guards it); `self.runner is None`
  dereferences (audited + guarded).
- **Acceptance:** `import app.tui.app` leaves torch absent; shell paints with
  `runner=None`; input typed while booting queues and runs in order after
  `attach_runner`; `/help`/`/quit` work while booting; nothing removed once ready;
  headless unchanged; `mypy .` clean.
- **Size:** M/L.

---

### F29 — LLM Provider Registry (Pluggable Adapters + Capability Facade)  *(Track A/LLM · post-adapter refactor · standalone)*

- **Goal:** Standardize the LLM layer into a **clean per-provider registry + normalized
  interface** so a new native-SDK provider (Anthropic, OpenAI, Codex, …) is *drop-in a
  folder + one registry line* — no reshaping of adapters, no touching the consumers.
  Ships **one live provider** (OpenRouter, byte-identical) + an **inert `anthropic`
  reference scaffold**.
- **Codebase impact:** Low/moderate, LLM-layer-local; **no graph/`AgentState` change**.
  Continues the F-adapter refactor (2026-07-02): the `LLMAdapter` seam exists, but the
  catalog (`ziro/llm/openrouter_catalog.py`) is OpenRouter-shaped yet consumed generically
  by `compaction/window.py` + `io/attachments.py`, and `core/config.py` hardcodes one
  OpenRouter connection.
- **Files:** new `ziro/llm/models.py` (`Connection`/`GenParams`/`ProviderSpec` + protocols),
  `ziro/llm/connection.py`, `ziro/llm/registry.py`, `ziro/llm/capabilities.py`, and per-provider
  folders `ziro/llm/providers/openrouter/` + `ziro/llm/providers/anthropic/`; `openrouter_adapter.py`
  + `factory.py` become deprecated shims; the low-level `openrouter_catalog.py` client **stays put**
  (6 test files patch its globals). `core/config.py`, `compaction/window.py`, `io/attachments.py`,
  and the `graph/graph.py`/`runtime/runner.py`/`queue/worker.py` callers thread `provider`. Full
  plans: [`docs/planning/29-llm-provider-registry.md`](docs/planning/29-llm-provider-registry.md)
  + [`docs/superpowers/specs/2026-07-07-llm-provider-registry-design.md`](docs/superpowers/specs/2026-07-07-llm-provider-registry-design.md).
- **Approach:** A `ProviderSpec` (adapter class + `CapabilitySource` + `ConnectionResolver`)
  per provider, bundled in one central `registry.py` (`_PROVIDERS` dict). `build_adapter`
  resolves connection from the provider's own resolver; a neutral `capabilities.py` facade
  dispatches per-model lookups by provider so compaction/attachments never import a provider
  module. `provider=None` → default (`openrouter`) → byte-identical. `build()` generalizes to
  `(model, connection, params, retry_cfg)`. The anthropic folder is a copy-me template with
  `# WIRE HERE` markers and its registry line commented out (not selectable).
- **Depends on:** F-adapter (2026-07-02, shipped) + catalog `provider` field (2026-07-03,
  shipped). No hard deps on other roadmap features.
- **Parallel-safe:** Yes — owns the `ziro/llm/` layer; no graph topology or `AgentState` change.
- **Risks:** Catalog global-patching (mitigated: client stays in place, folder wraps it);
  `build()` signature change (2 test helpers only); provider-threading arity (5 monkeypatch
  lambdas gain `provider=None`).
- **Acceptance:** Single-provider (OpenRouter) run byte-identical; `build_adapter` builds via
  the registry; unknown provider → `ValueError`; `anthropic` not resolvable; consumers off
  direct catalog imports; `uv run pytest` + `uv run mypy .` clean.
- **Size:** M.

---

## 5c. Batch 4 (F30–F42) — Track J: Open Standards & Plugins

> **Batch 4** makes Ziro interoperable with the open agent ecosystem: it can
> **install and run plugins built for Claude Code** from a marketplace, and
> consume the common open formats — **AGENTS.md**, the **Claude Code plugin
> schema** (`plugin.json` + `marketplace.json`, reused verbatim), and **SKILL.md**.
> Chosen architecture: a **canonical `Plugin` model + adapters both ways**
> (import CC→canonical, surface canonical→registries, export canonical→CC later),
> so the source stays authoritative (install = clone, update = `git pull`) and
> publishing (F38) needs no rewrite. No graph topology or `AgentState` change —
> new `ziro.plugins` package, a front-door re-wire, and four additive engine hook
> fire-sites (F30). Full design:
> [`docs/superpowers/specs/2026-07-10-open-standards-plugins-design.md`](docs/superpowers/specs/2026-07-10-open-standards-plugins-design.md).
> Deferred: Codex/other-harness formats, a central hosted registry, and
> publishing (F38).

```
   ┌─────────────────────┐  ┌────────────────────┐  ┌──────────────────────────┐
   │ HOOK SURFACE EXPAND │  │ AGENTS.md INGEST   │  │ CANONICAL PLUGIN MODEL   │  (Wave 12,
   │ (F30: 4 new events) │  │ (F31: prompt block)│  │ + CC IMPORT (F32)        │   independent)
   └──────────┬──────────┘  └────────────────────┘  └────────────┬─────────────┘
              │                                                   │
              └──────────────────────┬────────────────────────────┘
                                     ▼
                       ┌──────────────────────────────┐
                       │ SURFACE ADAPTERS + PROMPT-    │  (F33: canonical→registries;
                       │ MACRO COMMANDS (F33)          │   new PromptCommand kind)
                       └───────────────┬──────────────┘
                                       ▼
                       ┌──────────────────────────────┐
                       │ INSTALLER + TRUST/CONSENT     │  (F34: consent manifest,
                       │ (F34)                         │   trust.py, hot-load)
                       └───────────────┬──────────────┘
                                       ▼
              ┌────────────────────────┴────────────────────────┐
              ▼                                                  ▼
   ┌──────────────────────┐                        ┌──────────────────────────┐
   │ MARKETPLACE CLIENT    │───────────────────────▶│ PLUGIN CLI + /plugin (F36)│
   │ (F35)                 │                        │  (F37 TUI panel partial)  │
   └──────────────────────┘                        └──────────────────────────┘
```

> **Early realtime slice (F39–F42, added 2026-07-11).** Ahead of the heavy
> surface/installer/marketplace work, four small features give **realtime,
> restart-free** control from the TUI/REPL and make skills honor a **bottom-to-top
> (project → global → bundled) discovery** model: `F39` layered skill discovery,
> `F40` `/reload-skills`, `F41` plugin disk-discovery, `F42` `/plugins` +
> `/reload-plugins` (list + enable/disable). They depend only on shipped code
> (F19 layers, F32 model + CC import adapter) — not on F33/F34/F35 — so they land
> in Waves 12–13 and are later **extended, not replaced**: F33 makes reload also
> re-*surface* components into the live agent, F34 adds clone/pin/trust/install,
> F36 folds `/plugins` into the fuller `/plugin` CLI (marketplace + consent).

### F30 — Hook Surface Expansion  *(Track J · Wave 12)*

- **Goal:** Add the four `HookEvent`s Claude Code has but Ziro lacks —
  `session_end`, `pre_compact`, `subagent_stop`, `notification` — as real engine
  fire-sites, giving full CC hook parity (no skip+warn on import).
- **Codebase impact:** Additive to `app/hooks/` + four call-sites; no graph
  topology change. Prerequisite for the F33 hooks surface adapter (the adapter
  needs the target events to exist).
- **Files:** [app/hooks/models.py](packages/ziro-core/src/ziro/hooks/models.py) (`HookEvent` additions),
  [app/hooks/runner.py](packages/ziro-core/src/ziro/hooks/runner.py)/[registry.py](packages/ziro-core/src/ziro/hooks/registry.py)
  (dispatch), [app/cli/runner.py](packages/ziro-cli/src/ziro_cli/cli/runner.py) (`session_end` in
  `session()` teardown before `McpManager.aclose`),
  [app/compaction/node.py](packages/ziro-core/src/ziro/compaction/node.py) (`pre_compact` before
  fold/drop), [app/subagents/orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`subagent_stop` after child run),
  [app/graph/interrupts.py](packages/ziro-core/src/ziro/graph/interrupts.py) (`notification` on
  `raise_interrupt`).
- **Approach:** One `HookEvent` enum entry + `HookRunner` dispatch per event, plus
  one engine call-site each. Document exact fire-timing where semantics are looser
  than CC (`notification`/`subagent_stop`/`pre_compact`). Zero overhead when no
  hook is registered (existing fast path).
- **Depends on:** Nothing.
- **Parallel-safe:** Yes — additive; parallel with F31/F32.
- **Risks:** Firing on the hot path (compaction/interrupt) — keep the no-hook fast
  path; loose semantics — document per site.
- **Acceptance:** A hook of each new event fires exactly once at its site; zero
  overhead unconfigured; `mypy .` clean; suite green.
- **Size:** M.

---

### F31 — AGENTS.md Ingestion  *(Track J · Wave 12)*

- **Goal:** Read a workspace `AGENTS.md` and inject it as a project-instructions
  block in the system prompt (top-level turns only), honoring the agents.md spec.
- **Codebase impact:** New loader + one prompt-composition block in
  `make_agent_node`; no graph change.
- **Files:** new `ziro/agents_md.py` (walk-up loader via `find_project_root`,
  size cap, cache), [app/graph/nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (inject the block
  after persona/soul, before memories/summary; top-level only),
  `agents_md_policy.yaml` + `AgentProfile.load_agents_md_config()` (loader
  symmetry).
- **Approach:** Read workspace-root `AGENTS.md`, size-cap like the tool-output
  cap, inject as a distinct "Project instructions (AGENTS.md)" block. Config:
  `enabled` (default on), `max_tokens`, optional `fallback: [AGENTS.md, CLAUDE.md]`.
  Nested/subdir AGENTS.md = stretch (v1 = workspace root). Plugin-sourced AGENTS.md
  is plugin content (inert unless trusted).
- **Depends on:** Nothing.
- **Parallel-safe:** Yes — parallel with F30/F32.
- **Risks:** Prompt-injection surface (size-cap; workspace = user's own content);
  budget accounting (fixed system content, already counted).
- **Acceptance:** Block injected top-level only, size-capped, disable via policy;
  compaction budget still holds; `mypy .` clean.
- **Size:** S/M.

---

### F32 — Canonical Plugin Model + CC Import Adapter  *(Track J · Wave 12)*

- **Goal:** The normalized in-memory `Plugin` model + a Claude-Code import adapter
  (`plugin.json` + component dirs → canonical), with SKILL.md/agent field
  alignment. Pure and testable — the foundation of Track J.
- **Codebase impact:** New `ziro.plugins` package; no runtime wiring yet (F33
  surfaces it). Reads foreign formats, keeps native.
- **Files:** new `ziro/plugins/models.py` (`Plugin`/`PluginComponent`/
  `PluginSource`/`Marketplace`/`Grant`), `ziro/plugins/registry.py`
  (`PluginRegistry` enumerate), `ziro/plugins/adapters/import_claude_code.py`.
- **Approach:** Parse `.claude-plugin/plugin.json` + `commands/`/`agents/`/
  `skills/`/`hooks/`/`.mcp.json` into `Plugin` + `PluginComponent`s, extracting
  typed `Grant`s (`shell_exec`/`process_spawn`/`permission_widen`/`network`) as it
  goes. Golden-file tests against sample CC plugins; no network, no graph.
- **Depends on:** Nothing.
- **Parallel-safe:** Yes — new package; parallel with F30/F31.
- **Risks:** CC schema drift (pin to a documented schema version; verify via a
  real plugin sample); frontmatter field mismatches (normalize in the adapter).
- **Acceptance:** A sample CC plugin parses to the canonical model with correct
  components + grants; malformed manifest yields a clean error; `mypy .` clean.
- **Size:** L.

---

### F33 — Surface Adapters + Prompt-Macro Commands  *(Track J · Wave 13)*

- **Goal:** Feed a canonical `Plugin`'s components into the running subsystems
  (skills/agents/MCP/hooks), and add the new **prompt-macro command kind** for CC
  slash-commands (LLM prompt-templates, not control actions).
- **Codebase impact:** Surface adapter wiring across existing seams + a new
  `PromptCommand` in `app/commands/`. No graph change.
- **Files:** new `ziro/plugins/adapters/surface.py` (canonical → registries via
  the seams below), [app/commands/registry.py](packages/ziro-cli/src/ziro_cli/commands/registry.py) +
  [builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`PromptCommand`: `/name args` expands a
  template into the user message, runs a normal turn), seam touch-ups in
  [app/rag/retriever.py](packages/ziro-core/src/ziro/rag/retriever.py) (`_skill_roots` + plugin skill
  dirs), [app/core/agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py)
  (`all_subagent_profiles` + plugin agent dirs),
  [app/tools/bootstrap.py](packages/ziro-core/src/ziro/tools/bootstrap.py) (MCP merge → `McpManager`),
  hooks merge into `HooksConfig` (uses F30 events).
- **Approach:** `PluginRegistry` → per-kind views → surface adapter feeds each
  subsystem, trust-gated per component (dangerous grants inert until trusted).
  Prompt-macro interpolation v1: `$ARGUMENTS`, `$1..$9`, `@file`; `!bash`
  deferred (shell grant). Namespaced `/(<plugin>:)<name>`; control command wins an
  exact-name clash.
- **Depends on:** F30 (hook events), F32 (canonical model).
- **Parallel-safe:** After F30+F32 within Track J.
- **Risks:** Command-name collisions (namespace + control-wins rule); hooks
  needing F30 events (sequenced); surfacing without an installer yet (test with a
  local plugin dir).
- **Acceptance:** A local plugin's skills/agents/MCP/hooks surface into discovery;
  a prompt-macro `/name` expands and runs a turn; dangerous components stay inert
  until trusted; `mypy .` clean.
- **Size:** L.
- **Phased delivery (added 2026-07-11, safest first):** built on the F41
  `PluginRegistry` (`enabled()` only, so `/plugins disable` gates surfacing).
  - **F33.1 Skills** — enabled plugins' `skills/` dirs join the skill-root chain
    (`discovery.combined_skill_roots()` = native `paths.skill_roots()` + plugin
    roots, native-first so a native skill shadows a plugin one of the same id);
    `list_skills`, the indexer, and `retriever._skill_roots` consume it, so plugin
    skills show in `/skills` and become `search_skills`-retrievable after a reindex.
    A warm-thread launch step builds the registry then reindexes. Low risk
    (read-only prompt content). **This is the fix for "plugin skills don't show".**
  - **F33.2 Agents** — plugins' `agents/*.md` → spawn-only subagent profiles.
  - **F33.3 Prompt-macros (SHIPPED)** — plugins' `commands/*.md` → prompt-macro
    slash-commands. `discovery.enabled_plugin_command_specs()` surfaces
    `(<plugin>:<name>, template, description)` for every enabled plugin (shell-grant
    `!bash` macros filtered out — inert until F33.4/F34 trust). `app/commands/
    prompt_macros.py` (`expand_template` — `$ARGUMENTS`/`$1..$9`/`@file`
    project-confined; `make_prompt_command` queues the expanded turn on
    `session.pending_human`; `register_plugin_prompt_commands` — control/native wins
    an exact-name clash). Wired into the REPL (`main.py`) + TUI (`_register_commands`
    + `_run_registry_command` drives the turn; `TurnRunner.pending_human` added).
    19 macros surface from the real CC plugin set. TDD; full suite green.
  - **F33.4 MCP (SHIPPED)** — enabled plugins' `.mcp.json` servers fold into the
    live `McpManager` config: `discovery.enabled_plugin_mcp_servers(headless=)` +
    `merge_plugin_mcp_servers(cfg, headless=)` (translates CC stdio/http entries →
    ziro server config, namespaced `<plugin>:<server>`, native wins a clash). **http/sse
    = safe, always surface; stdio spawns a subprocess (`process_spawn`) → inert
    unless `trust.plugin_dangerous_allowed(id, dir, headless)`.** Wired at all three
    `McpManager` sites (TurnRunner `headless=not interactive`, WorkerPool
    `headless=True`, REPL ChatSession `headless=False`). E2E on the real set: 2 http
    surface, 3 stdio gated. conftest hardened (autouse pre-seeds an EMPTY registry so
    surfacing seams never scan the real machine mid-test).
  - **F33.5 Hooks (SHIPPED)** — enabled **AND trusted** plugins' `hooks.json` surface
    as CC-compat shell hooks. Required the hook-runner extension (not a thin adapter):
    `HookSpec` gained `interpolate`/`use_bash`/`env`/`cwd`/`stdin` (defaults preserve
    native behaviour exactly); `callables._run_shell` honours them — skips `str.format`
    (verbatim `${CLAUDE_PLUGIN_ROOT}`+braces), runs via `bash -lc` (cross-OS
    `${VAR}`/pipes, reusing `shell._resolve_bash`), feeds a Claude-Code-shaped stdin,
    exports `CLAUDE_PLUGIN_ROOT`. `discovery.enabled_plugin_hook_specs(headless=)` maps
    CC events (PreToolUse→pre_tool, …; unmapped e.g. Setup → skipped) and gates on
    `trust.plugin_dangerous_allowed` (inert until trusted; force-inert strict/headless).
    Merged into `build_graph`'s HooksConfig **top-level builds only** (`register_interrupt_runner`;
    subagents never inherit third-party hooks); `headless` threaded from TurnRunner
    (`not interactive`) + WorkerPool (`True`). `on_error=allow` so a third-party hook
    never hard-blocks a turn. Known gaps (documented): tool-event `matcher` uses CC tool
    names (fnmatch vs ziro namespaced tools → those hooks are a safe no-op); CC stdin
    schema is best-effort (the common fields).

---

### F34 — Installer + Trust/Consent  *(Track J · Wave 13)*

- **Goal:** Install / update / remove / enable / disable a plugin from a
  git/local source, with a **consent manifest** and trust gate, and hot-load into
  the running session.
- **Codebase impact:** New installer + a `trust.py` extension; reuses the F33
  surface adapters and existing hot-load seams (MCP connect, skills reindex, hook
  re-register).
- **Files:** new `ziro/plugins/installer.py` (install flow, ledger,
  hot-load), [app/core/trust.py](packages/ziro-core/src/ziro/core/trust.py) (plugin trust records keyed by
  `plugin_id + content-hash`; edit-revokes), `installed.json` ledger +
  canonical-manifest cache under `<scope>/.ziro/plugins/`.
- **Approach:** Resolve source → clone/copy at pinned ref (verbatim CC layout) →
  import → build consent manifest (grants + component counts) → require approval
  (headless fail-closed) → record trust, write ledger, enable → surface + hot-load.
  Dangerous grants gated on trust; safe components load regardless.
- **Depends on:** F32, F33.
- **Parallel-safe:** After F33 within Track J.
- **Risks:** Trust bypass (gate on resolved grants; content-hash revoke);
  hot-load limits (some need next-spawn/restart — report); partial failures
  (install rest + report).
- **Acceptance:** Install a sample plugin → components surface; dangerous grant
  inert until trusted; editing a file revokes trust; headless fail-closed;
  update = re-pull + re-consent on hash change; `mypy .` clean.
- **Size:** L.
- **Phased delivery (added 2026-07-11, safest first):** the trust *gate* — not the
  installer — is what unblocks F33.4/F33.5 (they surface plugins already on disk
  from F41 discovery; they need to know "is this plugin trusted for its dangerous
  grants?").
  - **F34.1 Trust/consent core (SHIPPED)** — extends
    [ziro/core/trust.py](packages/ziro-core/src/ziro/core/trust.py) with plugin
    trust keyed `plugin_id + content-hash` in the same `trusted.json` (separate
    `plugins` section, so folder trust is untouched): `plugin_content_hash`,
    `is_plugin_trusted`/`is_plugin_recorded`/`record_plugin_trust`/
    `revoke_plugin_trust` (any file edit → hash drift → auto-revoke), and the gate
    `plugin_dangerous_allowed(id, dir, headless=)` — force-inert under
    `ZIRO_STRICT_SECURITY` or headless (fail-closed). New
    [ziro/plugins/consent.py](packages/ziro-core/src/ziro/plugins/consent.py):
    `build_consent_manifest(plugin)` (component counts + dangerous grants grouped by
    kind — `shell_exec`/`process_spawn`/`permission_widen`; `network`/http-MCP safe)
    + `render_consent_manifest` (ASCII). TDD; pure state + model read, no
    graph/network. Consumed next by F33.4/5 and the F34.2 installer.
  - **F34.2 Installer (SHIPPED)** — `ziro/plugins/installer.py`: `install(source,
    *, ref, scope, consent)` (git url or local path → fetch/clone at pinned ref into
    `<scope>/.ziro/plugins/` → import → `build_consent_manifest` → `consent(manifest)`
    → on `install` record trust, on `safe_only` install-but-inert, on `cancel` remove
    the tree → write ledger + reload registry). `update` (re-fetch → re-consent on
    hash drift), `remove` (tree + ledger + trust), `enable`/`disable`, `list_installed`
    (ledger `<USER_ROOT>/plugins/installed.json`). `auto_deny_dangerous` = headless
    fail-closed consent. UI-free (takes a `consent` callback); never raises (failures
    → `InstallResult(status="error")`). Live MCP/hook hot-load into a running session
    is F34.3's job (the installer reloads the process registry so skills/agents/
    commands surface on next use). TDD, incl. a git-source test.
  - **F34.3 Consent surfaces + live hot-load (SHIPPED)** — ONE unified command
    `/plugins` (alias `/plugin` — no duplicate command): `install <git-url|path> [ref]`
    → `installer.stage()` shows the consent manifest, then `/plugins confirm [safe]` /
    `/plugins cancel` completes (a **staged→confirm** flow, surface-agnostic — no
    blocking prompt that would freeze the TUI). Plus `update|remove|info <id>`,
    `enable|disable <id>`, `reload`. Staged install held on `session.pending_plugin_install`
    (added to ChatSession + TurnRunner). **Live hot-load** (queued on
    `session.pending_coro`, drained by REPL + TUI): skills reindex + `McpManager.sync_servers`
    (new) reconciles the live MCP set — connect newly enabled/trusted plugin servers,
    disconnect vanished ones — no restart. Also fixed: TUI `_run_registry_command` no
    longer clears the transcript for utility commands (`clear=False`). Headless install
    uses `installer.auto_deny_dangerous`. Deferred: prompt-macro command re-register on
    install needs a `/reload-plugins` (agents/MCP/skills are live).

---

### F35 — Marketplace Client  *(Track J · Wave 14)*

- **Goal:** Register a Claude-Code marketplace (git/local), parse its
  `marketplace.json`, and search/list available plugins — the discovery surface
  the installer resolves against.
- **Codebase impact:** New marketplace module; reuses the F34 installer.
- **Files:** new `ziro/plugins/marketplace.py` (`~/.ziro/marketplaces.json`
  registry; `git clone --depth 1`/`git pull` pinned to `ref`; local copy;
  `search`/`list`).
- **Approach:** Add/list/remove a marketplace (name → source); fetch + parse the
  CC `marketplace.json`; `install <marketplace:plugin>` resolves through it.
  Failures non-fatal (report, skip).
- **Depends on:** F34.
- **Parallel-safe:** After F34 within Track J.
- **Risks:** Network/git failure (non-fatal); schema drift (validate; skip bad
  entries).
- **Acceptance:** Register a local marketplace, search it, install by
  `name:plugin` pinned to a ref; `mypy .` clean.
- **Size:** M.
- **SHIPPED (2026-07-11):** `ziro/plugins/marketplace.py` — registry
  `<USER_ROOT>/marketplaces.json` (`add_marketplace`/`remove_marketplace`/
  `list_marketplaces`); `parse_marketplace`/`refresh` fetch (git clone / local copy,
  cached under `<USER_ROOT>/plugins/.marketplaces/<name>`) + parse a CC
  `marketplace.json` (tries `.claude-plugin/`, `.agents/plugins/`, root; tolerant,
  non-fatal). `list_plugins`/`search` return `PluginListing`s with each entry's
  `source` resolved to a concrete git-url-or-local-path (`local`→repo subdir,
  `github`/`git`→`https://github.com/<repo>.git`). `resolve("<market>:<plugin>")` →
  `(source, ref)` for the installer (None for a non-spec / unknown market — so a
  Windows `C:\` path never matches). Surfaced via `/plugins marketplace
  add|list|remove|search` and `/plugins install <market>:<plugin>` (resolution at the
  command layer — no installer↔marketplace import cycle). TDD, offline (local
  marketplaces).

---

### F36 — Plugin CLI + `/plugin` Commands  *(Track J · Wave 14)*

- **Goal:** The user surface — `ziro plugin {marketplace add|list|remove|search|
  install|update|remove|enable|disable|info}` plus an in-chat `/plugin …` mirror.
- **Codebase impact:** Front-door CLI + command registration; drives the F34/F35
  APIs. No graph change.
- **Files:** new `app/cli/plugin.py` (subcommand router, like `app/cli/init.py`),
  [app/main.py](packages/ziro-cli/src/ziro_cli/main.py) (`ziro plugin …` dispatch),
  [app/commands/builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`/plugin` control command
  mirroring the CLI; renders the consent manifest interactively).
- **Approach:** Thin CLI/command layer over the installer + marketplace client;
  interactive consent prompt in the REPL/TUI, auto-deny-dangerous headless.
- **Depends on:** F34, F35.
- **Parallel-safe:** After F35 within Track J.
- **Risks:** Consent UX in headless (fail-closed contract); Git-Bash slash-arg
  mangling on Windows (use the PowerShell path for slash-command smoke, per
  project note).
- **Acceptance:** `ziro plugin install <marketplace:plugin>` installs with consent;
  `/plugin list|info` works in TUI + REPL; enable/disable/update/remove work;
  `mypy .` clean.
- **Size:** M.
- **SHIPPED (2026-07-11):** `app/cli/plugin.py` — `ziro plugin {list | install
  <src|market:plugin> [ref] [--scope] [--yes|--safe] | update <id> | remove <id> |
  enable|disable <id> | info <id> | marketplace {add|list|remove|search}}`; wired
  into `app/main.py`'s subcommand router (like `ziro init`/`agents`). Consent is
  interactive on a TTY, else fail-closed (`auto_deny_dangerous`); `--yes` trusts,
  `--safe` installs dangerous-inert. Thin over installer+marketplace (resolves
  `market:plugin` via `marketplace.resolve`). The in-chat `/plugins` mirror already
  shipped in F34.3. **Prompt-macro re-register on install** folded in: the F34.3
  hot-load re-registers plugin prompt-commands into the live registry
  (`session.commands` for the REPL; the TUI refreshes `self.commands` + suggestions
  after a `/plugins` mutation) — a new plugin's `/<plugin>:<cmd>` macros work without
  `/reload-plugins`. TDD (`tests/test_plugin_cli.py`).
- **Track J plugins COMPLETE** (F30–F36, F39–F42): discover → surface
  (skills/agents/commands/MCP/hooks) → trust-gate → install (git/local/marketplace)
  → manage, from both `/plugins` and `ziro plugin`.

---

### F37 — Plugin TUI Panel  *(Track J · Wave 15 · **PARTIAL**)*

- **Goal:** A Textual panel to browse installed/available plugins and
  install/enable/disable from a button click — mirrors the F17 MCP panel / F23
  capability panel pattern.
- **Depends on:** F36. **Size:** M. **Status:** **PARTIAL** (checked
  2026-10-26).
- **Delivered:** `PluginPanel` in
  [ziro_cli/tui/plugin_panel.py](packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py),
  opened from `app.py`: a table of discovered plugins; enable/disable for the
  current thread with live hot-load (MCP + prompt-macro reconcile, no restart);
  per-marketplace auto-update toggle; `PluginConfigModal` (userConfig) and
  `PluginInfoModal`.
- **Remaining scope:**
  - Browse plugins *available* from registered marketplaces but not installed.
  - Install from the panel (through the existing `installer.stage()` →
    consent → `commit()` flow, so the consent dialog still appears).
  - Uninstall and update from the panel.
  Until then these stay on `/plugins install|update|remove` and
  `ziro plugin ...`.

---

### F38 — Export Adapter / Publish  *(Track J · Wave 15 · deferred)*

- **Goal:** The reverse direction — canonical `Plugin` → Claude-Code layout, and a
  `ziro plugin package` command, so Ziro's own agents/skills/commands publish AS a
  standard plugin other harnesses consume (interop goal #4).
- **Codebase impact:** New export adapter over the canonical model (shaped for
  this in F32). No runtime change.
- **Files:** new `ziro/plugins/adapters/export_claude_code.py`, `app/cli/plugin.py`
  (`package` subcommand).
- **Depends on:** F32. **Size:** M. **Status:** deferred — the canonical model
  exists so this is additive, not a rewrite.

---

### F39 — Layered Skill Discovery (bottom-to-top roots)  *(Track J · Wave 12)*

- **Goal:** Make skill discovery honor the layered, most-specific-first model
  **everywhere** — project → global → bundled. Today only the RAG retriever's
  `_skill_roots()` layers; [ziro/core/skills_catalog.py](packages/ziro-core/src/ziro/core/skills_catalog.py)
  `list_skills()` and the [skills/loader.py](packages/ziro-core/src/ziro/skills/loader.py) indexer are
  single-root (bundled `skills/` only), so `/skills` and the `search_skills`
  vector index never see a project- or user-authored skill.
- **Codebase impact:** One torch-free root helper + three consumers repointed to
  it. No graph/`AgentState` change.
- **Files:** [ziro/core/paths.py](packages/ziro-core/src/ziro/core/paths.py) (new
  torch-free `skill_roots() -> list[Path]` over `resolve_config_layers()`),
  [ziro/core/skills_catalog.py](packages/ziro-core/src/ziro/core/skills_catalog.py)
  (`list_skills()` merges across roots, dedupe by `skill_id`),
  [ziro/rag/retriever.py](packages/ziro-core/src/ziro/rag/retriever.py)
  (`_skill_roots`/`_resolve_skill_root` → shared helper),
  [skills/loader.py](packages/ziro-core/src/ziro/skills/loader.py) (index every root, most-specific shadows).
- **Approach:** Roots = `<proj>/.ziro/skills` → `~/.ziro/skills` → bundled
  `skills/`, existing dirs only, most-specific-first; a project skill shadows a
  bundled one of the same id. In a project → all three; at a global root (no
  `.ziro` project) → global + bundled only. `skills_catalog` stays torch-free (the
  helper lives in `paths.py`, never imports the retriever).
- **Depends on:** — (soft: F19b layers, shipped). **Parallel-safe:** Yes (with
  F30–F32). **Size:** S/M.
- **Risks:** double-indexing a shadowed id (dedupe by id before indexing); a
  torch import leaking into the torch-free catalog/shell (keep the helper in
  `paths.py`).
- **Acceptance:** a skill dropped in `~/.ziro/skills` or `<proj>/.ziro/skills`
  appears in `/skills` and is found by `search_skills`; a name clash resolves to
  the most-specific layer; `mypy .` clean; suite green.

---

### F40 — Realtime Skill Reload (`/reload-skills` + auto-on-launch)  *(Track J · Wave 12)*

- **Goal:** Re-index the skills vector store across all F39 roots **at runtime** —
  both a manual `/reload-skills` and a **fingerprint-gated auto-reload on every
  launch** — so an added/edited/removed skill becomes searchable without a
  restart, at near-zero cost when nothing changed.
- **Index model — Option A (merged-per-workspace):** one FAISS index per
  workspace, at `resolve_workspace_data_dir()/faiss_skills` (+ `faiss_skill_refs`),
  holding the **union** of that launch's `skill_roots()` (project+global+bundled in
  a project; global+bundled at a global root). Not per-layer indexes — the layer
  merge/shadow happens at collect time, the index location isolates workspaces.
  A new global skill therefore reaches a project only on that project's next
  reindex (accepted trade-off of A).
- **Cost control — staleness fingerprint:** a torch-free `{path: mtime, size}`
  hash over the skill files across roots, stored beside the index
  (`faiss_skills.fingerprint`). Auto-reload computes it and **skips** the whole
  embed when unchanged (unchanged launch = an `os.stat` sweep, single-digit ms; no
  torch touched). Only a real add/edit/delete pays the embed cost, on the F24 warm
  thread (model load is already sunk at launch).
- **Codebase impact:** new reindex orchestrator + fingerprint + a
  rebuild/invalidate path + one builtin + a warm-thread schedule. No graph change.
- **Files:** [skills/loader.py](packages/ziro-core/src/ziro/skills/loader.py) (`skills_fingerprint(roots)`,
  `needs_reindex(roots, data_dir)`, `reindex_skills(force=False)` — **atomic** swap
  via a temp collection dir + rename, so a concurrent `search_skills` never reads a
  half-written index; rebuild-not-append so deletes vanish),
  [ziro/rag/retriever.py](packages/ziro-core/src/ziro/rag/retriever.py) (new
  `invalidate(collection)` dropping the module `_CACHE`),
  [app/commands/builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`reload-skills` handler —
  `force=True` reindex queued on `session.pending_coro`, drained by both the REPL
  loop and the TUI `_run_registry_command`),
  [ziro/graph/graph.py](packages/ziro-core/src/ziro/graph/graph.py) (schedule
  `reindex_skills(force=False)` on the existing warm daemon thread next to the tool
  index, gated).
- **Approach:** manual path — the handler queues a coro run identically in both
  surfaces: `await asyncio.to_thread(reindex_skills, force=True)` (torch off the
  loop thread) → `invalidate("skills"/"skill_refs")` → print `✓ N skills across M
  roots` (printing back on the loop thread; footer shows `↻ reindexing skills…`).
  Auto path — the warm thread runs `reindex_skills(force=False)` (fingerprint gate)
  so launches self-heal the index without a command. **Not** in
  `SAFE_WHILE_BUSY_COMMANDS` — a rebuild invalidates an index a live turn may read,
  so the manual path runs at the turn boundary. **Prod/PGVector:** manual reload
  works; auto-on-launch is **opt-in** (`ZIRO_SKILLS_AUTOINDEX=1`) since a rebuild is
  a network delete+reinsert.
- **Depends on:** F39. **Parallel-safe:** After F39. **Size:** S/M.
- **Risks:** cache staleness (invalidate after swap); half-written index race
  (atomic temp+rename swap); redundant re-embed (fingerprint gate); prod rebuild
  cost (opt-in auto); racing a live turn (turn boundary + atomic swap).
- **Acceptance:** add a skill dir → next launch auto-picks it up (fingerprint
  flips) **and** `/reload-skills` finds it same session; a removed skill disappears;
  an unchanged launch does **no** embed (skip path, no torch); UI stays responsive;
  `mypy .` clean.

---

### F41 — Plugin Disk Discovery + Enabled-State  *(Track J · Wave 13)*

- **Goal:** Discover installed plugins **from disk** into a cached
  `PluginRegistry`, with a persisted enabled flag — the read-only precursor that
  gives the F42 surface real content before the F34 installer / F35 marketplace
  exist.
- **Codebase impact:** New discovery module + a small state file; reuses the F32
  model + CC import adapter verbatim. No graph change.
- **Files:** new
  [ziro/plugins/discovery.py](packages/ziro-core/src/ziro/plugins/discovery.py)
  (`discover_plugins()`, module-cached registry, `get_registry()`/
  `reload_registry()`), enabled-state ledger `~/.ziro/plugins_state.json`
  (`{plugin_id: bool}`).
- **Approach:** scan native ziro plugin dirs `<proj>/.ziro/plugins/` +
  `~/.ziro/plugins/` **and** import Claude-Code plugins under `~/.claude/plugins/`
  (bounded-depth glob for `.claude-plugin/plugin.json`) through
  `import_claude_code`; most-specific-first, dedupe by plugin id; apply the
  enabled-state; every parse failure non-fatal (skip + warn). Import-light (no
  torch/graph).
- **Depends on:** F32 (shipped). **Parallel-safe:** Yes. **Size:** M.
- **Relationship:** a thin, read-only slice of F34's ledger/discovery — F34
  **supersedes** it with clone/pin at a ref, trust/consent, and hot-load.
- **Risks:** `~/.claude/plugins/` layout drift / deep cache trees (bounded glob,
  skip on error); id collisions (dedupe most-specific-first).
- **Acceptance:** CC plugins on disk parse into the registry with correct
  components + grants; the enabled flag persists across restart; a malformed plugin
  is skipped with a warning; `mypy .` clean.

---

### F42 — Plugin Surface Commands (`/plugins`, `/reload-plugins`)  *(Track J · Wave 13)*

- **Goal:** The realtime plugin **user surface** in TUI + REPL — `/plugins` (list
  installed: components, grants, enabled), `/plugins enable|disable <id>`, and
  `/reload-plugins` (re-scan disk) — restart-free.
- **Codebase impact:** Three shared builtins over F41. The TUI needs **no**
  per-command code: it already delegates any unknown command to the shared
  `CommandRegistry` via `_run_registry_command`.
- **Files:** [app/commands/builtins.py](packages/ziro-cli/src/ziro_cli/commands/builtins.py) (`plugins` +
  `reload-plugins` handlers, category `tools`), writing `plugins_state.json`
  through the F41 discovery API.
- **Approach:** `/plugins` renders a table — id, name, version, source kind,
  component counts by kind (skill/agent/command/hook/mcp), a grants summary
  (⚠ `shell_exec`/`process_spawn`), enabled flag (sync, cheap, no torch).
  `/plugins enable|disable <id>` persists the flag, updates the in-memory registry,
  and prints that the flag **gates future F33 surfacing** (inert until then — honest
  about current behavior). `/reload-plugins` calls `reload_registry()` (sync) →
  `✓ K plugins (J enabled)`.
- **Depends on:** F41. **Parallel-safe:** After F41. **Size:** S/M.
- **Relationship:** an early thin slice of **F36** (`/plugin`) — F36 extends it
  with marketplace registration, install/consent, update/remove, and
  `<plugin>:<name>` namespacing. Once **F33** lands, `/reload-plugins` also
  re-*surfaces* components (hot-load per F34), not just refreshes the list.
- **Risks:** the enabled flag reading as "active" pre-F33 (label it clearly);
  command-name overlap with the later `/plugin` (F36 subsumes `/plugins`).
- **Acceptance:** `/plugins` lists disk plugins in both surfaces; enable/disable
  persists across restart; `/reload-plugins` picks up a newly dropped plugin the
  same session; `mypy .` clean.

---

### F43 — Parent-Chosen Subagent Route (provider + tier at spawn)  *(Track D/LLM · post-F9 · soft dep F29)*

> **Replan 2026-10-26:** the provider is no longer pinned in the subagent file,
> and nobody pins a concrete model either. The agent that spawns the child
> picks a provider and a **tier**; the tier resolves to a model at runtime.
> Concrete model ids live in exactly one place: the per-provider tier mapping
> (`<PROVIDER>_<TIER>_MODEL`, read by `llm/model_tiers.py::resolve_tier_model`).

- **Goal:** `spawn_subagent` / `dispatch_subagents` take an optional **route**
  so the parent LLM can send a child to the provider and tier that suit the
  task (e.g. parent on `openrouter`, a deep review on `anthropic:planning`, a
  bulk formatter on `openai:fast_execution`). Nobody writes `provider:` or a
  model id in an `*.agent.md`, or per-provider keys in `subagent_policy.yaml`.
  When the parent passes no route, behaviour is exactly today's.
- **Already in place:** tiers `planning` / `execution` / `fast_execution`
  (`state/env_store.py::MODEL_TIERS`) resolve per provider; every shipped
  subagent already sets `model:` to a tier token (`${PLANNING_MODEL}`, …), none
  to a model id; Claude Code plugin agents' `sonnet`/`opus`/`haiku` map to tiers
  in `plugins/model_map.py`. The child graph cache key and `get_llm` /
  `resolve_output_budget` already take a provider.
- **Gap today:** `resolve_subagent_run_config(agent_id, provider, …)` is always
  called with the session's active provider, the spawn tools have no route
  argument ([subagents/tool.py](packages/ziro-core/src/ziro/subagents/tool.py)),
  and a literal model id in `*.agent.md` or `model_defaults` is still honoured.
- **Approach:**
  1. **Route = `instance:tier`, one value.** Never separate `provider` and
     `model` arguments (AGENTS.md: provider and model resolve as one pair), and
     never a model id. An **instance** is a provider label in the current ziro
     home: a built-in provider (`anthropic`) or a custom provider label
     (`llm/custom.py`, e.g. `openrouter-team` with its own secret name), so
     `openrouter-team:planning` is a second OpenRouter account in the same
     session. Accounts that live in a different home are not routable here;
     they are reached through an F56 child started with `--home`. The model
     comes from `resolve_tier_model(tier, provider)`, with the tier mapping
     resolvable per instance (two accounts may map tiers differently).
  2. **The parent chooses from a menu of legal routes.** At tool-build time,
     enumerate instances whose secret is set in the current home (F57 store,
     F29 registry) × tiers, and render each
     with what the parent needs: tier, resolved model's context window,
     reasoning/vision support (`llm/capabilities.py`). The same enumeration is
     what F51's routing classifier scores.
  3. **Files state needs, not models.** `*.agent.md` `model:` takes a tier
     only (the default for that child). A new optional `requires:` list
     (`vision`, `reasoning`, `long_context`) hides routes whose resolved model
     lacks the capability. A child needs vision without naming a model.
  4. **One standard way to discover model capabilities.** Today the facade
     (`llm/capabilities.py` over each provider's `CapabilitySource`) answers
     raw questions: `context_length`, `max_completion_tokens`,
     `supports_parameter`, `input_modalities`. Quality varies: OpenRouter reads
     its live catalog (`supported_parameters`, `input_modalities`); Anthropic
     and OpenAI list model ids live but answer the rest from fallback tables
     and blanket rules (Anthropic reports `reasoning` and image input for
     every model). Add:
     - `model_capabilities(model, provider) -> ModelCapabilities`, a frozen
       record with `vision`, `reasoning`, `tools`, `long_context`,
       `context_length`, `max_output`, each `True | False | None` (unknown),
       plus `source` per field (`catalog`, `fallback`, `override`, `probe`).
     - Derived rules in one place: `vision` = `image` in input modalities;
       `reasoning` / `tools` = the matching supported parameter;
       `long_context` = context length ≥ a configurable threshold
       (`long_context_tokens`, default 200000).
     - A user override table in the models config (below) for custom or
       unlisted models, which wins over catalog and fallback.
     - Rejections learned at runtime (the existing `mark_rejected` /
       `effort_rejected`) subtract from the record, as `input_modalities`
       already does.
     - Unknown never satisfies a `requires:` entry, so routing fails closed and
       the menu shows the field as unknown.
     - Consumers: the F43 route menu, `requires:`, the media filter, and
       `/model` info, so there is one answer everywhere.
  5. **Tier models are set in a config file and can be overridden by env.**
     Today the mapping comes from env only (`<PROVIDER>_<TIER>_MODEL`, falling
     back to `<PROVIDER>_MODEL`, via `state/env_store.py::tier_env_var`). Add a
     `models.yaml` in the layered config roots (project `./.ziro/` > user
     `~/.ziro/` > bundled defaults):
     `tiers: {anthropic: {planning: ..., execution: ..., fast_execution: ...}, ...}`
     plus the capability overrides and `long_context_tokens`. Resolution for
     one provider and tier: **env `<PROVIDER>_<TIER>_MODEL` > `models.yaml`
     (most specific layer) > env `<PROVIDER>_MODEL` > provider default**. An
     untrusted project layer may set tiers only to models the provider lists.
     `/model` and `config doctor` show which source won.
  6. **Policy bounds the choice.** Provider-neutral `subagent_policy.yaml`
     block: `routing: {enabled, allowed_providers, allowed_tiers}`. Default: on,
     every credentialed provider, every tier. A route outside the policy, or one
     that fails `requires:`, is refused with a `ToolMessage` listing the legal
     routes, never silently rewritten.
  7. **Resolution order:** parent's route > the file's tier on the active
     provider > `model_defaults` tier for the active provider > `execution`.
     Candidate failover stays inside the chosen provider.
  8. **Back-compat:** a literal model id in an existing `*.agent.md` or
     `model_defaults` still runs, with a deprecation warning and a
     `config doctor` issue pointing at the tier mapping. Per-provider
     `model_defaults` keys stay readable and are documented as deprecated.
     The main agent's `meta.yaml` `model:` is out of scope.
  9. **Visible.** The spawn trace, the TUI subagent line and Langfuse metadata
     show the route and who chose it (parent or default).
  10. **Need a fourth class of model?** Add a tier, not a pin.
- **Files:** [subagents/tool.py](packages/ziro-core/src/ziro/subagents/tool.py)
  (`route` arg on both spawn tools; menu in the description),
  [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`resolve_subagent_run_config` returns `(provider, candidates, effort)`;
  `run_subagent` threads the chosen provider into `get_child_graph`),
  [subagents/models.py](packages/ziro-core/src/ziro/subagents/models.py)
  (`SpawnPolicy.routing`), [core/agent_md.py](packages/ziro-core/src/ziro/core/agent_md.py)
  (`requires:`), new `subagents/routes.py` (enumerate + validate routes),
  `llm/model_tiers.py` (layered tier resolution), `llm/capabilities.py`
  (`ModelCapabilities`, `model_capabilities`), `llm/models.py`,
  `llm/providers/*/catalog.py` (fill per-field sources), new `models.yaml`
  loader in `core/config.py`, `io/media_filter.py` (read the record),
  `config_doctor/`, docs + `subagent_policy.yaml` schema.
- **Depends on:** F9 Subagents (shipped). Soft: **F29 LLM Provider Registry**
  (shipped; its credential resolver decides which providers appear in the
  menu); **F57** (secrets per home; until it lands, an instance maps to
  today's env key or custom provider). Coordinate with **F44** (a forked child inherits the parent's route
  unless one is passed), **F51** (its routing surface validates exactly this
  choice) and **F56** (an external-harness child takes the same `route`).
- **Parallel-safe:** Yes — owns the subagent resolver + spawn tool signature;
  no graph topology or `AgentState` change.
- **Risks:** the parent picking the expensive tier by default (menu shows tier
  and cost class; `allowed_tiers` caps it; spawn trace surfaces it); a provider
  whose tier env var is unset collapses to `<PROVIDER>_MODEL` (the menu shows the
  resolved model so this is visible); hallucinated routes (validated, refused
  with the legal list); credentials disappearing mid-session (re-checked at
  spawn, fail closed); tool-description bloat with many providers (cap the
  menu, group by provider).
- **Acceptance:** with no `route`, every existing subagent test passes
  unmodified; a parent passes `anthropic:planning` and the child runs on
  Anthropic's planning-tier model while the parent stays on OpenRouter; two
  children on two providers run concurrently; two children on
  `openrouter` and a custom `openrouter-team` label run concurrently on
  separate accounts; a child with `requires: [vision]`
  is refused a route whose model lacks vision; a route with a model id, an
  unknown tier, a provider without credentials or outside `allowed_providers`
  is refused with the legal list; a literal model id in a file warns and shows
  in `config doctor`; `model_capabilities` returns the same record shape for
  every registered provider, with `None` for what is unknown and a per-field
  source; an override in `models.yaml` changes the answer; a tier set in
  `models.yaml` is used, and the same tier set in env wins over it; `/model`
  shows which source won; `uv run pytest` + `uv run mypy .` clean.
- **Size:** M/L (the capability record and the tier config add about half again).

---

### F44 — Subagent Fork Mode + Structured Response  *(Track D · post-F9)*

- **Goal:** Bring two capability gaps from the deepagents `subagents` contract to
  ziro's spawn layer: (1) a **`fork` execution mode** where a child starts from
  the **parent's conversation history and system prompt** (a scoped continuation)
  instead of today's isolated-only child that starts from a fresh profile; and
  (2) a per-subagent **`response_format`** so a child can return a **typed/JSON
  object** the parent consumes structurally, not just the single free-text
  `ToolMessage` summary ziro folds back today.
- **Codebase impact:** Medium, subagent-layer-local plus one graph-seed seam.
  `run_subagent` currently seeds an isolated `ainvoke` and the only thing rendered
  back is `SubagentRunResult.summary`
  ([orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py),
  [models.py](packages/ziro-core/src/ziro/subagents/models.py)). Fork mode needs
  the parent's message window threaded into the child seed; structured output
  needs a `response_format` carried on the profile and a typed field on
  `SubagentRunResult`.
- **Files:** [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`run_subagent` seeds parent history when `mode == "fork"`; binds
  `response_format` and captures the structured result),
  [models.py](packages/ziro-core/src/ziro/subagents/models.py)
  (`SpawnPolicy`/profile gains `mode` + `response_format`; `SubagentRunResult`
  gains a typed `structured` payload), the `.agent.md` frontmatter loader in
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) (surface `mode:` and
  `response_format:`), [tool.py](packages/ziro-core/src/ziro/subagents/tool.py)
  (fold structured result into the parent `ToolMessage` / state channel),
  `subagent_policy.yaml` schema + docs.
- **Approach:** Keep **isolated** the default; add `fork` as an opt-in that copies
  the parent's trimmed message window and system prompt into the child seed while
  keeping the **rights-intersection and depth/cap invariants unchanged** (fork
  widens context, never rights). For structured output, bind the child model with
  the declared `response_format`, validate the returned object, and attach it to
  `SubagentRunResult.structured`; the parent-facing `ToolMessage` still carries a
  compact human summary so nothing downstream breaks when a child omits a format.
- **Depends on:** F9 Subagents (shipped). Soft: F43 (per-child provider/model)
  since a fork child inherits the parent tier unless it pins its own.
- **Parallel-safe:** Yes for `response_format` (result-shape only). Fork mode
  touches the child seed path, so batch it with any other `run_subagent` seed
  change to avoid collisions.
- **Risks:** Fork context bloat (trim the inherited window to the compaction
  budget, do not copy raw history); rights leak via inherited tool-calls in the
  forked transcript (re-apply the intersection at bind, never trust the carried
  messages); malformed structured output (validate and fall back to the summary,
  never surface a raw parse error to the parent); token cost of duplicated history
  (surface it in the spawn trace).
- **Acceptance:** A `mode: fork` child resumes with the parent's context and
  system prompt yet still cannot exceed parent rights or depth; a child with a
  declared `response_format` returns a validated object the parent reads
  structurally; an isolated child with no format behaves exactly as today;
  `uv run pytest` + `uv run mypy .` clean.
- **Size:** M.

---

### F45 — Per-Subagent HITL, Middleware, and Compiled Children  *(Track D · post-F9)*

- **Goal:** Close the composition gaps in the deepagents `subagents` contract:
  (1) per-subagent **`interrupt_on`** so a specific child can pause for HITL
  approval on a named tool independent of the parent; (2) per-subagent
  **`middleware`** injection so a child can carry its own middleware stack; and
  (3) a **`CompiledSubAgent`** escape hatch that registers a **prebuilt LangGraph
  graph** as a child instead of a profile ziro builds.
- **Codebase impact:** Medium. The parent already has F2 HITL interrupt plumbing
  and F6 permission gates; the work is scoping an interrupt config to a child run
  and letting the child graph carry extra middleware. `CompiledSubAgent` is a new
  registration path alongside the profile-driven one in
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py).
- **Files:** [models.py](packages/ziro-core/src/ziro/subagents/models.py)
  (`interrupt_on`, `middleware`, and a compiled-graph registration variant on the
  subagent definition), [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (thread the child interrupt config + middleware into `get_child_graph`; branch
  to run a supplied compiled graph directly), the `.agent.md` loader in
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py),
  [tool.py](packages/ziro-core/src/ziro/subagents/tool.py) (surface the child
  interrupt back to the parent HITL surface), docs + schema.
- **Approach:** Reuse the existing interrupt/permission machinery, scoped to the
  child thread namespace so a child pause does not stall siblings. Middleware is
  an additive list merged onto the child build. `CompiledSubAgent` is a thin
  adapter: accept a compiled graph, still run it behind `spawn_subagent` with the
  **rights intersection, depth, and cap invariants enforced at the boundary**, and
  fold its final message back as the usual `ToolMessage`. AGENTS.md invariant: a
  HITL-gated parent must not hand a shell- or write-capable child, so a compiled
  or middleware-bearing child re-evaluates its own permission policy at spawn.
- **Depends on:** F9 (shipped), F2 HITL (shipped), F6 Permission (shipped).
- **Parallel-safe:** Mostly. `interrupt_on` and `middleware` are additive config;
  `CompiledSubAgent` adds a registration branch. Batch the `get_child_graph`
  signature change with F44 if both land together.
- **Risks:** Child interrupt deadlocking a background/parallel fan-out (scope the
  pause to the child thread, time-box it); a compiled child bypassing the rights
  intersection (enforce at the spawn boundary, not inside the supplied graph);
  middleware ordering surprises (document the merge order, parent-last).
- **Acceptance:** A child pins `interrupt_on` for a tool and pauses only that
  child for approval; a child runs with an extra middleware entry; a prebuilt
  compiled graph registers and runs as a subagent under the same depth/rights
  caps; a HITL-gated parent cannot spawn a shell-capable compiled child;
  `uv run pytest` + `uv run mypy .` clean.
- **Size:** L.

---

### F46 — Dynamic Subagents via Code Interpreter  *(Track D · post-F9 · net-new)*

- **Goal:** Implement the deepagents `dynamic-subagents` model, which ziro has
  **none of today**: a sandboxed code-interpreter middleware exposes a **`task()`
  primitive** to child code so an agent can **dispatch subagents programmatically
  from within a sandboxed script** (the "workflow" pattern), rather than only via
  the fixed `spawn_subagent` / `dispatch_subagents` tool surface.
- **Codebase impact:** High and net-new. Requires a sandboxed execution
  substrate (the deepagents reference uses a QuickJS `CodeInterpreterMiddleware`)
  plus a bridge that maps an in-sandbox `task()` call back onto ziro's existing
  `run_subagent` orchestration under the same policy caps.
- **Files:** new `packages/ziro-core/src/ziro/subagents/dynamic.py` (interpreter
  middleware + `task()` bridge), registration in
  [tool.py](packages/ziro-core/src/ziro/subagents/tool.py) /
  [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (route `task()` dispatches through `run_subagents` with the existing
  depth/cap/rights checks), `subagent_policy.yaml` (enable flag + sandbox limits),
  docs.
- **Approach:** Land behind a **default-off policy flag** given the sandbox and
  cost surface. Pick a sandbox with a Python-embeddable JS/py runtime; expose only
  a minimal `task(agent_id, prompt)` binding that calls back into `run_subagent`,
  so every dynamic dispatch still passes the **rights intersection, hard depth
  limit, and spawn cap** rather than a parallel unchecked path. No stdout/stderr
  from any background dispatch thread (AGENTS.md invariant). Ship a single
  workflow example as the acceptance harness.
- **Depends on:** F9 (shipped). Hard: a sandbox runtime dependency decision (spike
  QuickJS-style embedding vs an existing sandbox in the tree before committing).
- **Parallel-safe:** Yes as a new module behind a flag; no change to the default
  tool surface until enabled.
- **Risks:** Sandbox escape / arbitrary code execution (default-off, strict
  resource + import limits, no host FS or network by default); recursion blow-up
  via `task()` loops (reuse the depth/cap guards, add a per-workflow dispatch
  budget); new heavyweight dependency (gate the spike first, keep it optional).
- **Acceptance:** With the flag on, a sandboxed workflow script calls `task()` to
  spawn a child and collect its result, and every dispatch obeys the existing
  depth/cap/rights limits; with the flag off, the tool surface is unchanged;
  `uv run pytest` + `uv run mypy .` clean.
- **Size:** XL.

---

### F47 — Async Subagent Steering + Agent-Protocol Transport  *(Track D · post-F9)*

- **Goal:** Close the deepagents `async-subagents` API gap. Ziro already runs
  children in the **background** (`start_background_subagent` +
  `list/read/get/kill`), but has **no way to steer a running child**. Add an
  **`update_async_task`-equivalent** (inject a new instruction into an in-flight
  background subagent) and, optionally, expose background children over the
  **Agent Protocol** transport (`start/check/update/cancel/list` against a
  `graph_id`/`url`, with an `async_tasks` state channel) so a child can run in a
  separate process/server.
- **Codebase impact:** Medium for steering (in-process message injection into a
  live background run), higher if the Agent-Protocol transport lands (a new
  remote-run adapter). Background lifecycle already exists in
  [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`BackgroundSubagent`, `start_background_subagent`, and the list/read/get/kill
  tools in [tool.py](packages/ziro-core/src/ziro/subagents/tool.py)).
- **Files:** [orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py)
  (`update_background_subagent` injects a queued message into a running child),
  [tool.py](packages/ziro-core/src/ziro/subagents/tool.py) (register the steer
  tool alongside the existing background tools), optionally a new
  `packages/ziro-core/src/ziro/subagents/protocol.py` (Agent-Protocol client:
  `graph_id`/`url`/`headers`, ASGI vs HTTP) plus an `async_tasks` channel in
  [state.py](packages/ziro-core/src/ziro/graph/state.py), docs + schema.
- **Approach:** Ship **steering first, transport second**. Steering: enqueue the
  new instruction onto the live child's input and let its next turn pick it up,
  reusing the F-chat-queue pattern; guard against steering a finished/killed run.
  Transport (optional, larger): add a remote-run adapter that maps
  `start/check/update/cancel/list` onto an Agent-Protocol server keyed by
  `graph_id`, mirror runs into an `async_tasks` state channel so `read`/`list`
  work uniformly across local and remote children, and keep the same rights/cap
  gating at dispatch. No stdout/stderr from the background thread (AGENTS.md
  invariant).
- **Depends on:** F9 + the shipped background-subagent lifecycle. Soft: the
  chat-queue plumbing for the steer-message pattern.
- **Parallel-safe:** Steering is additive (one new tool). The Agent-Protocol
  transport adds a state channel, so batch its `state.py` field with the other
  subagent state additions per the cross-cutting coordination rule.
- **Risks:** Steering a run that already completed or was killed (no-op with a
  clear message, never a crash); message-injection races with the child's turn
  loop (single-writer queue); remote transport auth/secret handling (reuse the
  MCP secret-scrub discipline); partial-failure semantics across local vs remote
  children (uniform status via `async_tasks`).
- **Acceptance:** A running background child accepts a mid-flight instruction and
  its next turn reflects it; steering a finished/killed child fails cleanly;
  (if transport lands) a child runs against an Agent-Protocol `graph_id` and shows
  up in `list`/`read` like a local one; `uv run pytest` + `uv run mypy .` clean.
- **Size:** L (steering); XL with Agent-Protocol transport.

---

## 5d. Batch 5 (F48–F50) — workspace split + the ACP front-end

F20 made `ziro` the SDK **by convention**: the engine lives in `ziro-core` and
the frontend in `app/`, held together by the `_ZiroAliasFinder` meta-path hack in
`app/__init__.py`. F48 makes the split true at the **package**
boundary so a third face can exist without dragging the TUI stack behind it; F49
adds that face (ACP, the editor-side agent protocol); F50 is the deferred
client-delegation half of ACP that moves a security boundary and so waits.

---

### F48 — Workspace Restructure (`ziro-cli` split + meta-dist root)  *(Track H · post-F20 · **SHIPPED**)*

> **Shipped 2026-10-10** on `refactor/f48-workspace-restructure`. Deviations from
> the card below: **no separate `ziro-cli` distribution and no meta-dist.**
> `packages/ziro-cli` is a member like `ziro-core` but publishes under the existing
> name `ziro`, and the repo root is a virtual workspace, so no new PyPI project,
> publisher, or upgrade pin is needed. F49's `ziro-acp` still
> only needs `ziro-core`, which is what the split was for. `skills/` became the
> importable `ziro.skills` subpackage (`python -m ziro.skills.loader`), because the
> engine already imported its loader. `app.<pkg>:fn` dotted paths in existing
> `hooks.yaml` files keep resolving via a prefix map in `ziro/hooks/callables.py`.
> Built wheels carry the same 464 files.

- **Goal:** Move the frontend out of the repo-root `app/` package into a real
  workspace member `packages/ziro-cli` (import package `ziro_cli`), turn the root
  `ziro` distribution into a **code-free meta-dist** that depends on the members
  and owns the console scripts, and **delete the `app.*` alias finder** so the
  "`app/<subsystem>/` paths are import-only" invariant stops costing every agent
  and contributor a lookup. Pure refactor: zero behavior change.
- **Codebase impact:** Broad but mechanical, and **hostile to parallel branches** —
  45 modules move and 67 test files change import paths. No graph, `AgentState`,
  or runtime-semantics change. `ziro-core` already contains **zero** `from app.`
  imports, so the dependency direction is already correct and nothing inverts.
- **Files:** [pyproject.toml](pyproject.toml) (drop
  `[tool.hatch.build.targets.wheel] packages`, keep `[project.scripts]` pointed at
  member modules, deps become `ziro-core` + `ziro-cli` + `ziro-acp`, all three
  `{ workspace = true }`), new `packages/ziro-cli/pyproject.toml` (hatch-vcs with
  `raw-options = { root = "../../.." }`), `app/` → `packages/ziro-cli/src/ziro_cli/`
  (main, tui, commands, cli, onboarding), `app/__init__.py`
  (`_ZiroAliasFinder` deleted, `configure_hf_offline()` rehomed),
  [app/tui/turn_stream.py](packages/ziro-core/src/ziro/io/turn_stream.py) →
  `packages/ziro-core/src/ziro/io/turn_stream.py`, root `skills/` →
  `packages/ziro-core` package data, `[tool.coverage.run] source`, mypy paths,
  [docs/folder-architecture.md](docs/folder-architecture.md),
  [AGENTS.md](AGENTS.md) + [CLAUDE.md](CLAUDE.md) (drop the import-only invariant).
- **Approach:** Sequence as independently-revertable commits: (1) `turn_stream.py`
  to `ziro.io` and re-point the TUI, since ACP needs the identical translator and
  may not depend on `ziro-cli`; (2) `git mv` plus a mechanical `app.` → `ziro_cli.`
  rename; (3) delete the alias finder and rehome the HF bootstrap; (4) root becomes
  the meta-dist. Console scripts **stay declared on the root dist** even though the
  code lives in members — pipx only exposes the installed distribution's own
  scripts, so a bare meta-package would ship no `ziro` command. `skills/` lands in
  `ziro-core` (engine-side discovery owns it per F39/F40), which also means an
  ACP-only install still gets the builtin skills.
- **Depends on:** F20 SDK Facade (shipped), F19c packaging (shipped).
- **Parallel-safe:** **No.** Every in-flight branch touching `app/` conflicts.
  Land it alone on a quiet tree and rebase the others; do not run it beside other
  Track E/J work.
- **Risks:** Losing `configure_hf_offline()` — it currently runs at `app/__init__.py`
  import and the offline flag is **frozen at first import**, so it must land in
  `ziro_cli/__init__.py` (and later `ziro_acp/__init__.py`) or HF offline silently
  stops applying; hatch-vcs `root` depth is one level deeper for members two dirs
  down; the built wheels quietly losing package data (`skills/`, agent YAML,
  `registry.yaml`, the dot-dir `.subagents/*.agent.md`); breaking `app.*` for any
  external embedder (accepted — F20 made `ziro` the supported surface, and `app.*`
  appears only in [docs/folder-architecture.md](docs/folder-architecture.md) and
  dated `docs/planning/*` records).
- **Acceptance:** Entirely negative. Full `uv run pytest` green and `uv run mypy .`
  clean with no test-logic change beyond import paths; built wheels contain the
  same file set as today; `pipx install dist/*.whl` still yields working `ziro`,
  `ziro-once`, `manage-agents`; `import app` raises `ModuleNotFoundError`; a guard
  test asserts `import ziro.io.turn_stream` pulls in neither `textual` nor `torch`.
- **Size:** L.

---

### F49 — ACP Front-End (`ziro-acp`)  *(Track J · post-F48)*

- **Goal:** Ship a third face for the same engine: an **Agent Client Protocol**
  server (JSON-RPC 2.0 over stdio) so editors that speak ACP drive Ziro directly,
  with streaming output, tool-call visibility, permission prompts rendered by the
  editor, and thread resume. Distributed as its own dist so a headless editor
  integration installs **engine + protocol only, no TUI stack**.
- **Codebase impact:** Additive and package-local. The seams already exist:
  `TurnRunner.run_turn(human, renderer=, on_event=)` is the shared turn core
  ([runner.py](packages/ziro-core/src/ziro/runtime/runner.py)), the resume loop
  **already awaits async renderers** (`if hasattr(resp, "__await__")`), interrupt
  envelopes are already JSON-serializable
  ([interrupts.py](packages/ziro-core/src/ziro/graph/interrupts.py)), and the
  checkpointer already resumes a thread across processes. No engine change is
  expected beyond bug-level fixes.
- **Files:** new `packages/ziro-acp/` with `pyproject.toml` (depends on
  `ziro-core` **only**, never `ziro-cli`) and `src/ziro_acp/`: `server.py` (stdio
  JSON-RPC loop, `main()`, loguru pinned to stderr), `session.py` (ACP session ↔
  `TurnRunner` lifecycle), `translate.py` (pure mapping, unit-testable on plain
  dicts like `turn_stream.py`); [pyproject.toml](pyproject.toml) gains the
  `ziro-acp` console script.
- **Approach:** v1 covers `initialize`, `session/new`, `session/load`,
  `session/prompt`, `session/cancel`; outbound `session/update`
  (`agent_message_chunk`, `agent_thought_chunk`, `tool_call`, `tool_call_update`,
  `plan`, `available_commands_update`, `current_mode_update`), `session/set_mode`,
  and `session/request_permission`. ACP `sessionId` maps 1:1 to ziro `thread_id`;
  `session/load` resumes from the checkpointer and replays history as
  `session/update` notifications. `ziro.io.turn_stream.StreamEvent`s map to the
  update variants; `InterruptRequest.options` map onto ACP permission option kinds
  and the chosen option returns as `InterruptResponse(action=…, source="human")`,
  with `redact_args()` ([gate.py](packages/ziro-core/src/ziro/permissions/gate.py))
  applied before any payload leaves the process. Mode and command updates are thin
  reads of the existing `ziro/modes` and `CommandRegistry` surfaces. F07 handoff
  interrupts have no ACP equivalent and ride `request_permission` with their own
  options rather than inventing a method. Verify every method name against the
  published spec before freezing acceptance.
- **Depends on:** F48 (hard — `ziro-acp` cannot depend on `ziro-cli`, so the
  `turn_stream` move must have landed). Soft: F14 commands, modes plan persistence.
- **Parallel-safe:** Yes once F48 lands. New package, no shared files.
- **Risks:** **stdout is the protocol channel** — one stray `print` or loguru line
  corrupts JSON-RPC framing and desyncs the client; this is the recorded
  never-write-stdout-from-the-graph-background-thread rule escalated from a frozen
  TUI to an unparseable protocol. Also: a convenience import later dragging
  `textual` across the `ziro-acp` → `ziro-core` edge and silently killing the
  headless promise; `session/cancel` leaving a `session/prompt` unanswered instead
  of returning a `cancelled` stop reason; unbounded live sessions each holding a
  `TurnRunner` with MCP connections and a built graph (cap and close on idle);
  `session/load` replay cost on a long thread.
- **Acceptance:** A real ACP client opens a session, streams a reply, approves a
  tool through the editor's permission UI, cancels mid-turn and gets a `cancelled`
  stop reason, and reloads the thread after a process restart. A scripted-turn test
  asserts **every stdout byte parses as JSON-RPC**. Import guards assert
  `import ziro_cli` never pulls `ziro_acp`, and `import ziro_acp.server` never
  pulls `textual`. `uv run pytest` + `uv run mypy .` clean.
- **Size:** L.

---

### F50 — ACP Client Delegation (`fs/*` + `terminal/*`)  *(Track J · backlog · net-new)*

- **Goal:** Complete the ACP surface by routing file reads/writes through the
  **editor** (`fs/read_text_file`, `fs/write_text_file`) so Ziro sees unsaved
  buffers rather than stale disk, and mapping `terminal/*` onto the existing
  background shell engine so the editor renders live command output.
- **Codebase impact:** High, and it **moves a trust boundary** — unlike F49, this
  is not translation. Today `deny_paths`, gitignore honoring, and
  `ZIRO_STRICT_SECURITY` hold because the read happens in-process under
  [ziro/fs](packages/ziro-core/src/ziro/fs); delegating means re-establishing those
  guarantees over content fetched by a client Ziro does not control.
- **Files:** `packages/ziro-acp/src/ziro_acp/` (fs + terminal bridges),
  [ziro/fs](packages/ziro-core/src/ziro/fs) (a delegating backend behind the
  existing validator seam), the background shell layer (terminal id ↔ durable
  shell mapping).
- **Approach:** Deferred pending a security review that answers: which validations
  re-run on client-supplied content, what happens when the client reports a path
  the local policy denies (deny wins), and how `ZIRO_STRICT_SECURITY` behaves when
  the filesystem of record is the editor's. Terminals likely map onto the durable
  file-backed shells rather than spawning a second execution path.
- **Depends on:** F49; explicit security review. Soft: the F10 shell layer.
- **Parallel-safe:** Yes (new package surface), but must not land before the
  review.
- **Risks:** Sandbox escape via a client-reported path outside the workspace;
  gitignore/deny_paths silently bypassed because the bytes arrived over RPC;
  divergence between the editor's buffer and disk during a write; a second
  execution path competing with the durable background shells.
- **Acceptance:** Reads reflect unsaved editor buffers; a path denied by local
  policy stays denied regardless of what the client offers; terminal output streams
  into the editor and maps to one durable shell; the security review's checks land
  as tests; `uv run pytest` + `uv run mypy .` clean.
- **Size:** L.

---

## 5e. Batch 6 (F51) — classifier-assisted gating + subagent routing

Two decisions today have no signal beyond static config: when to escalate to the
human (`evaluate` matches glob rules and cannot see what a call *does*, so
`shell:run` is one rule whether the command is `ls` or `rm -rf "$TARGET"`), and
whether the parent LLM's subagent/provider/model pick suited the task. F51 adds
a second cheap model as an advisory layer over both, shipping in a shadow mode
that changes no behavior and only records data.

Full design: [docs/superpowers/specs/2026-09-18-action-classifier-design.md](docs/superpowers/specs/2026-09-18-action-classifier-design.md).

---

### F51 — ActionClassifier (gating + routing, shadow-first)  *(Track D/LLM · post-F6/F9)*

- **Goal:** A provider-neutral `ActionClassifier` consulted at two seams: the
  permission gate (may move `allow` → `ask`, never the reverse) and subagent
  spawn (validates the parent's route against legal alternatives). Both ship at
  `mode: log`, which classifies and records but changes nothing, because no
  threshold data exists yet and any number chosen today would be invented.
- **Codebase impact:** Medium, additive. New `ziro/classifier/` package; one new
  config loader; two call-site hooks; one JSONL sink. **No `AgentState` change,
  no graph topology change.** `permissions/policy.py:evaluate` stays pure,
  offline, and the sole authority for *opening* a gate: the classifier is rung
  three after `evaluate` → `apply_mode`, in the same position modes already
  occupy ([nodes.py:686](packages/ziro-core/src/ziro/graph/nodes.py:686)).
- **Files:** new `ziro/classifier/` (`models.py` protocol + question/answer
  types, `backends/`, `routing.py`, `gating.py`, `sink.py`),
  [core/config.py](packages/ziro-core/src/ziro/core/config.py)
  (`load_classifier_config`, matching the ~20 existing loaders),
  [graph/nodes.py](packages/ziro-core/src/ziro/graph/nodes.py) (gating seam),
  [subagents/orchestrator.py](packages/ziro-core/src/ziro/subagents/orchestrator.py:263)
  (routing seam after `resolve_subagent_run_config`), `scripts/classifier-report.py`.
- **Approach:** Tri-state `off | log | on` **per surface**, not a boolean, so
  graduation is a one-word edit rather than a config migration. Backend is also
  per surface because the two are different problems: routing is relevance
  ranking (`local` CrossEncoder, reuses the RAG reranker and its warm-load
  scheduling, no new dep), gating is reasoning about consequences (`llm` via the
  existing `get_llm` / `resolve_tier_model` seam, following the
  `get_summary_llm` precedent). `jev` (`langchain-typesafe`) is an import-guarded
  optional extra for either. Routing asks **one `Choice` over enumerated legal
  routes** built from `model_defaults`, never separate provider and tier
  questions — parallel questions score independently, which would break the
  "provider and model resolve as one pair" invariant; enumeration makes illegal
  pairs unrepresentable. Scope filter reuses `modes_config.mutating_globs`, so
  read-only tools never reach the classifier (Claude Code's cut: that is where
  the volume is). Scope is identical in `log` and `on` so shadow samples come
  from the population enforcement will face.
- **Depends on:** F6 Permissions (shipped), F9 Subagents (shipped). **No F29 or
  F43 dependency** — shadow observes what *was* chosen against what *could* be
  and never needs to spawn cross-provider. Its samples are the evidence for
  whether F43's cross-provider routing is worth building.
- **Parallel-safe:** Yes — owns a new package plus two call-site hooks; no state
  or topology change. Coordinate with F45 (both touch the permission seam).
  Should land **before F48** or be rebased after it, since F48 moves every module
  it touches.
- **Risks:** A probabilistic model widening a gate (structurally prevented:
  `allow` → `ask` only, and the other transitions are not representable);
  classifier prompts riding LangChain callbacks into `cloud.langfuse.com` by
  default (the `llm` backend **must** invoke with `config={"callbacks": []}`,
  with a test asserting zero callback events); unbounded classifier calls
  freezing a turn (hard per-call timeout, same hazard as the pre-fix MCP client);
  prompt injection steering the classifier (three layers: non-instructable
  routing backend, enumerated output space, and a single `build_classifier_input`
  that no `ToolMessage` can reach); a miscalibrated classifier causing a prompt
  storm (per-session circuit breaker pauses gating); fire-and-forget observers
  writing to stdout from a background task (the TUI-freeze class) or being
  garbage-collected mid-flight.
- **Acceptance:** `off` is byte-equivalent to today and the existing permission
  tests pass **unmodified**; `log` never changes a decision and never blocks, even
  with a hanging backend; read-only tools never reach the classifier; an
  exhaustive verdict-matrix test proves the final action is never wider than the
  static verdict; gating `on` fails **closed** (timeout → `ask`) while routing
  `on` falls through to the parent's pick; the breaker pauses gating at its
  thresholds and resets correctly; the sink writes versioned records carrying only
  `redact_args` output and joins human verdicts by `call_id`; one PTY e2e covers
  gating `on` end to end; `uv run pytest` + `uv run mypy .` clean.
- **Size:** L.

---

## 5f. Batch 7 (F52–F53) — modular install + cross-OS sandboxes

Two gaps left after F48 and F10. Turning a feature off in YAML stops it from
registering, but its dependencies are still installed, so a minimal install
still pulls FAISS, ONNX Runtime, the Postgres stack and Textual. And sandboxing
works only through a hand-written launcher command that covers `run_shell`
alone.

---

### F52 — Modular Install (optional deps + front-end extension points)  *(Track G/H · post-F21/F48)*

- **Already in place (build on it, do not redo):** two dists (`ziro-core`,
  `ziro`); real extras `guardrails-local` and `voice-local`; the F21 capability
  plane installs a capability's declared extras on demand (`ziro[<extra>]` via
  uv/pip, guided fallback); a `ziro.capabilities` entry-point group already
  exists in `capabilities/registry.py::_load_entrypoint_capabilities` (no
  package publishes one yet); F24/F26 lazy imports; policy `enabled: false`
  means the tool is never registered.
- **Goal:** Anything a user does not use can be left out of the install, in
  both the engine and the front-end, and added later with one command
  (`/capability add <x>` or `pip install "ziro[<x>]"`).
- **Gap today:** `ziro-core` hard-depends on RAG (`faiss-cpu`, `onnxruntime`,
  `tokenizers`, `huggingface-hub`, `langchain-text-splitters`, `pypdf`), prod
  storage (`psycopg`, `langchain-postgres`, `langgraph-checkpoint-postgres`),
  `langfuse`, `langchain-anthropic`, `langchain-community`, `ddgs`, `lsprotocol`
  + `cattrs`, and `keyring`. `ziro` hard-depends on `textual`, so a REPL-only or
  `-p`-only install is impossible. The TUI has no extension point: panels,
  footer widgets and slash commands can only come from `ziro_cli` itself.
- **Approach:**
  1. **Dependency audit:** map each hard dependency to the subsystem that
     imports it, and confirm those imports are function-local (the F24
     torch-free pattern).
  2. **New extras:** `rag`, `postgres`, `langfuse`, `anthropic`, `websearch`,
     `lsp`, `keyring`, plus a `tui` extra on `ziro`. The base keeps what the
     default path needs (LangGraph, SQLite, `langchain-openai` for OpenRouter).
     `all` keeps today's behaviour, and the install scripts default to `all`, so
     existing users see no change.
  3. **One guard per subsystem:** each subsystem registers as a `Capability`
     with its `extras`. If the deps are missing, its tools and nodes are not
     registered and a single readable "install `ziro[x]`" note is shown.
     Security-relevant features fail **closed** (guardrails already do).
  4. **Turn on the entry-point groups:** document `ziro.capabilities` for
     out-of-tree dists, and add front-end groups (`ziro.tui.panels`,
     `ziro.commands`) so a separate package can add UI without editing
     `ziro_cli`.
- **Files:** both `pyproject.toml`s, `capabilities/{registry,builtins}.py`,
  `core/config.py` (RAG and embeddings factories), `llm/providers/anthropic`,
  `state/` (Postgres path), `lsp/`, `ziro_cli/main.py` (launch the REPL when
  `textual` is absent), `ziro_cli/tui/app.py` (panel and command entry points),
  `apps/web/public/install.{sh,ps1}`, `cli/upgrade.py`.
- **Depends on:** F21 (shipped), F48 (shipped). Coordinate with F49 `ziro-acp`,
  which wants exactly this bare core.
- **Risks:** an `ImportError` deep in a turn instead of at registration (needs a
  test that imports every module with optional deps blocked); `uv.lock` and CI
  matrix growth; RAG and memory currently assume embeddings exist, so memory
  needs a no-embeddings path; breaking `pip install ziro` users who expect
  everything (mitigated by the `all` default in the install scripts).
- **Acceptance:** a CI job installs bare `ziro-core` and runs `chat_once`
  end to end with none of FAISS, ONNX, Postgres, Langfuse or `textual`
  installed; a disabled-and-uninstalled capability never raises at startup or
  mid-turn; `ziro` without the `tui` extra opens the REPL; a test package
  registers a capability and a TUI panel through entry points; install-size
  numbers recorded before and after; `uv run pytest` + `uv run mypy .` clean.
- **Size:** XL. Can ship in slices, one extra per PR, starting with `rag` and
  `postgres` (the largest).

---

### F53 — Cross-OS Sandbox (`srt` first, native Python backends later)  *(Track B · post-F10)*

- **Already in place:** F10 `mode: sandbox` in `shell_policy.yaml` prefixes
  every `run_shell` argv with a user-written `sandbox_launcher` template
  (`{workdir}/{cwd}/{image}/{scratch}`); `docs/audit-log.md` gives Docker, WSL
  and nsjail examples; the `ziro-pdf:latest` image is the worked example. Always
  on, whichever mode: `ShellGate` deny-list, `confine`, env scrubbing, timeouts,
  process-tree kill (`core/proctree.py`, Windows job objects in
  `core/winjob.py`), audit log. Plugin monitors spawn through the same seam
  (`shell.spawn_with_config`).
- **Goal:** A real filesystem and network boundary that works out of the box
  on Linux, macOS and Windows, with no hand-written launcher and Docker optional.
- **Gap today:** sandboxing is opt-in and needs Docker, WSL or a hand-written
  nsjail line; there are no native backends. It covers only `run_shell` and
  monitors: MCP stdio servers (`tools/mcp_client.py`), Claude Code hook commands
  (`hooks/cc.py`), LSP servers (`lsp/server.py`) and plugin installers
  (`plugins/{fetchers,node_deps}.py`) all spawn on the host. There is no network
  policy beyond Docker `--network none`, no availability check, and no per-OS
  escape tests.
- **Decision (2026-10-26): `srt` first, native Python backends later.** Phase 1
  uses Anthropic's `@anthropic-ai/sandbox-runtime` (`srt`, Apache-2.0, beta), the
  runtime under Claude Code's sandbox. It already solves the hard parts on all
  three OSes: macOS Seatbelt profiles, Linux `bubblewrap` + seccomp + no network
  namespace, Windows (alpha) a dedicated `srt-sandbox` user + write-restricted
  token + WFP firewall filters, and one host-side HTTP/SOCKS proxy with a domain
  allowlist and a resolved-address check against DNS rebinding. Its CLI takes
  argv directly (`srt [-s settings.json] <command...>`, or `-c "<string>"`), so it
  fits the F10 launcher-prefix seam. Phase 2 replaces it with Python backends
  behind the same interface, so phase 1 is not throwaway work.
- **What other harnesses use (checked 2026-10-26):**

  | Harness | macOS | Linux | Windows | Network |
  |---|---|---|---|---|
  | Claude Code | Seatbelt (via `srt`) | `bwrap` + seccomp (via `srt`) | none natively; WSL2 (`srt` has an alpha native mode) | host proxy, domain allowlist |
  | Codex CLI | Seatbelt | `bwrap` + seccomp (Landlock now a legacy fallback) | native: sandbox users + restricted tokens + firewall rules (`elevated`), or restricted token only (`unelevated`) | off by default |
  | Cursor | Seatbelt | Landlock + seccomp + overlay FS | WSL2 | off by default, opt-in |
  | Gemini CLI | Seatbelt profiles (`permissive`/`restrictive`/`strict` × `open`/`proxied`) | Docker, Podman, gVisor (`runsc`), LXC | Low integrity level via `icacls`, or Docker | per profile; proxy option |
  | OpenCode, Goose, Cline, Aider | none built in (permission prompts; Goose: optional Docker) | same | same | none |

  Takeaways: every harness with a native sandbox uses Seatbelt on macOS; on
  Linux the field converged on `bwrap` + seccomp (Codex moved off Landlock
  because it cannot isolate Unix sockets); on Windows only Codex ships a
  mature native sandbox, the rest use WSL2. A community OpenCode plugin
  (`opencode-sandbox`) wraps commands with `srt`, the same plan as phase 1.
- **Approach:**
  1. **One interface:** a `SandboxBackend` protocol (`available()`,
     `wrap(argv, policy) -> argv + env`) and a `SandboxPolicy` value object
     (read-write roots = workspace + scratch, denied reads such as `~/.ssh`,
     network `off | allowlist | on`, env passthrough).
  2. **Phase 1, `srt` backend:** render `SandboxPolicy` to an `srt` settings
     JSON per session (in scratch, outside every writable root) and prefix argv
     with `srt -s <file>`. `available()` checks for `srt` on PATH and its
     per-OS needs (`ripgrep` everywhere; `bubblewrap` + `socat` on Linux, plus
     the Ubuntu 24.04+ AppArmor userns note; `srt windows-install` done on
     Windows). Install path: a `sandbox` capability (F21) that installs `srt`
     globally, outside the project, never into a writable root. `template`
     keeps today's `sandbox_launcher` as the escape hatch.
  3. **Route every spawner through it:** MCP stdio, hook commands and LSP
     servers move onto the same spawn seam, with a per-surface policy (Claude
     Code leaves these unsandboxed; doing it is a step past parity).
  4. **Show it to the user:** a doctor check reports which backend is active
     and what it enforces; the TUI footer shows a sandbox badge; a blocked
     network request surfaces as an `ask` through the existing HITL path.
  5. **Phase 2, native Python backends:** Linux `bwrap` + a seccomp filter
     (follow Codex, not Landlock-only); macOS a generated Seatbelt profile via
     `sandbox-exec`; Windows sandbox users + restricted tokens + firewall rules
     (Codex's `elevated` design), with WSL2 as the fallback; a Python port of
     the domain-allowlist proxy. Each replaces `srt` per OS only after it
     passes the same escape suite. `auto` picks the strongest available.
- **Files:** new `ziro/sandbox/` (`models.py`, `select.py`,
  `backends/{srt,template}.py`; phase 2 adds `backends/{bwrap,seatbelt,
  windows}.py` and `proxy.py`), `tools/shell.py`, `tools/shell_models.py`,
  `tools/mcp_client.py`, `hooks/cc.py`, `lsp/server.py`, `core/config.py`
  (`load_sandbox_config`), `capabilities/builtins.py`, `config_doctor/`,
  `docs/audit-log.md`.
- **Depends on:** F10 (shipped). Hard: a security review before any backend is
  allowed to be selected by `auto`. Unblocks F46 (code-interpreter subagents)
  and F50 (ACP terminal delegation), which both need a sandbox decision.
- **Risks:**
  - `srt` is beta (config format may change: pin a version), needs Node (a new
    runtime dependency for the sandbox path only), and its Windows mode is alpha
    and breaks Schannel TLS clients (PowerShell `Invoke-WebRequest`, NuGet,
    winget, cargo).
  - Linux `srt` globs cover only files that exist at wrap time; seccomp
    blocks nested user namespaces (rootless podman, Chromium) unless weakened.
  - `sandbox-exec` is deprecated by Apple (every harness above still relies on
    it). Seatbelt escapes have happened in practice (Cursor "Beltdown2", a
    workspace `.git/` path), so the deny list must cover `.git/hooks` and
    config.
  - Tools that ignore `HTTP(S)_PROXY` (plain `ssh`, most DB drivers) and all
    UDP lose network inside the sandbox.
  - MCP servers that legitimately need the network or `$HOME`; bash-parity
    mode (`_resolve_bash`, Git Bash) under a restricted token.
  - Claiming a boundary that is not there: each backend states in the doctor
    output what it does not cover.
- **Acceptance:** on `ubuntu-latest`, `macos-latest` and `windows-latest`, CI
  shows that a sandboxed command cannot write outside the workspace and scratch
  (including `.git/hooks`), cannot read a denied path, and cannot reach a
  non-allowlisted host, while normal project commands still pass; `auto` falls
  back with a clear note when no backend is available and never silently runs
  on the host while claiming to be sandboxed; MCP stdio and hook commands run
  under the policy; `uv run pytest` + `uv run mypy .` clean.
- **Size:** XL overall. Phase 1 (`srt` + interface + `run_shell`) is M; ship
  Linux and macOS first, Windows behind a flag while `srt` Windows is alpha.
  Phase 2 is per OS, L each.

---

## 5g. Batch 8 (F54–F56) — host awareness, scheduling, harness orchestration

Three agent capabilities with no code today. The model is never told the date,
time, timezone or OS it runs on, so it guesses (and guesses wrong about
"today" and about shell syntax). Nothing lets an agent wake itself later or on a
cron schedule. And a subagent can only be another ziro graph, never an external
agent harness.

---

### F54 — System Information Tool + Date/Time Context  *(Track D · standalone)*

- **Goal:** The agent knows its host: current date and time with timezone,
  OS and version, architecture, shell and interpreter in use (bash parity or
  host), workspace root, sandbox mode, and basic resources. Date and time are
  always present; the rest is one tool call away.
- **Gap today:** no context provider or system-prompt block carries the date,
  time or OS (`context/providers.py` has AGENTS.md, mode, memory, todos, hooks
  and monitors only). The model infers the date from training data.
- **Approach:**
  1. **`DateTimeProvider`** (new built-in `ContextProvider`): local date, time,
     timezone name and UTC offset, plus OS family. It reuses the diff-based
     snapshot mechanism, so it re-renders only when the date or timezone
     changes, not every turn (time-of-day stays accurate via the tool).
  2. **`system_info` tool** (core namespace, read-only, no permission prompt):
     returns structured JSON: `datetime` (local ISO, UTC ISO, tz, epoch),
     `os` (family, release, version), `arch`, `python`, `shell` (resolved
     interpreter from `shell_policy.yaml`: bash path or host shell),
     `workspace_root`, `scratch_dir`, `sandbox` (mode and backend once F53
     lands), `resources` (CPU count, memory total/available via `psutil`,
     already a dependency), `locale`. Optional `sections` arg to fetch a subset.
  3. **Privacy:** no environment variables, no hostname or username unless
     `system_info_policy` opts in (`include_identity: false` default); paths
     are already known to the agent. Output passes through the existing tool
     text cap.
  4. **Subagents and headless:** the provider and tool apply to children and
     `-p` runs as well; a forked child inherits the parent's snapshot.
- **Files:** `context/providers.py` (`DateTimeProvider`, added to
  `builtin_providers`), new `tools/system_info.py`, `tools/bootstrap.py`
  (register in the core set), `core/config.py` (optional policy loader),
  docs.
- **Depends on:** nothing. Soft: F53 (sandbox field), F55 (the scheduler wants
  the agent to reason in local time).
- **Parallel-safe:** Yes — one new provider, one new tool; no topology or
  `AgentState` change.
- **Risks:** prompt-cache churn if the provider re-rendered every turn (it
  re-renders on date change only); leaking identity (off by default); clock or
  tz misconfiguration on the host (report what the OS says, include UTC).
- **Acceptance:** a fresh turn's system prompt contains today's date and the
  timezone; asking "what day is it" needs no tool call; `system_info` returns
  the documented keys on Linux, macOS and Windows CI; identity fields absent by
  default; the context block does not change between two turns on the same
  day; `uv run pytest` + `uv run mypy .` clean.
- **Size:** S.

---

### F55 — Scheduler: Wakeups and Cron Schedules  *(Track E · post-F13)*

- **Goal:** An agent (or the user) can schedule work: wake this thread at a
  date/time or after a delay, or run a prompt on a cron schedule, and have it
  fire whether the TUI is open or not.
- **Already in place:** the F13 `WorkerPool` runs headless background turns and
  recovers orphaned jobs from the store after a restart; the TUI already has a
  wake path for plugin monitors and `auto_reinvoke` (`_pending_wakes`); the
  headless gate (plugins' dangerous parts off, `ask` → deny) already applies to
  unattended runs. Claude Code's `ScheduleWakeup` is mapped to nothing in
  `plugins/tool_map.py`.
- **Approach:**
  1. **One schedule record** in the store, namespace `("schedules", user_id)`:
     `{id, kind: once|cron, at | cron_expr, tz, prompt, thread_id, agent_id,
     flavour, workspace, target: thread|job, created_by: agent|user, enabled,
     next_run, last_run, last_status}`. Times stored in UTC with the creating
     timezone, so DST shifts are explicit.
  2. **Tools (deferred namespace `schedule`, permission-gated):**
     `schedule_wakeup(at | delay, prompt)` for one-shot,
     `create_schedule(cron, prompt)`, `list_schedules`, `delete_schedule(id)`.
     Cron is standard 5-field; a small in-house parser (no new dependency)
     with tests over DST and month-end edges. F06 defaults: `schedule:*` is
     `ask`, so a model cannot create recurring work without the user agreeing.
  3. **Two fire paths, one record:**
     - **In session:** `TurnRunner.session()` runs a scheduler task that
       sleeps until the next due record for open threads and injects the prompt
       through the existing wake path (queued to the turn boundary, never
       barging into a running turn).
     - **Out of session:** due records become `WorkerPool` jobs (headless,
       same gate as queue jobs). `ziro schedule run` is a small long-lived
       loop, and `ziro schedule install` writes an OS entry that starts it:
       systemd user timer (Linux), launchd agent (macOS), Task Scheduler
       (Windows). Nothing installs itself without that command.
  4. **Missed runs:** a once-schedule that was due while nothing ran fires once
     on next start; a cron schedule fires at most once for missed windows
     (`catch_up: one|none`, default `one`).
  5. **Surfaces:** `/schedule` (list, pause, delete) in TUI and REPL, a TUI
     panel row per schedule, and the result of an out-of-session run lands in
     its thread so the user sees it on next open.
  6. **Plugin parity:** map Claude Code `ScheduleWakeup` onto
     `schedule_wakeup` in `plugins/tool_map.py`.
- **Files:** new `ziro/scheduler/` (`models.py`, `cron.py`, `store.py`,
  `runner.py`, `tools.py`, `os_install.py`), `runtime/runner.py` (in-session
  task), `queue/worker.py` (job handoff), `ziro_cli/cli/` (`schedule`
  subcommand), `ziro_cli/commands/builtins.py` (`/schedule`),
  `ziro_cli/tui/app.py` (wake injection), `plugins/tool_map.py`,
  `core/config.py` (`load_schedule_config`), docs.
- **Depends on:** F13 queue (shipped), F06 permissions (shipped). Soft: F54
  (local-time reasoning), F53 (unattended runs are the case that most needs a
  sandbox).
- **Parallel-safe:** Yes — new package; touches `runner.py` and `app.py` at one
  seam each.
- **Risks:** runaway recurring cost (permission `ask`, a per-user cap on active
  schedules, a minimum interval, and every run tagged in Langfuse); prompt
  injection creating schedules (the `ask` gate; headless runs cannot create
  schedules unless policy allows); timezone and DST bugs (UTC storage + tests);
  double firing when both the TUI and `ziro schedule run` are alive (a store
  lease per record); OS scheduler differences (each installer is opt-in and
  has an uninstall); never write stdout/stderr from the scheduler task (the
  TUI-freeze rule).
- **Acceptance:** `schedule_wakeup(delay=60s)` in an open TUI injects the prompt
  into that thread at the next turn boundary; a cron schedule fires on time via
  `ziro schedule run` with the TUI closed and its reply is in the thread on
  next open; a restart after a missed window fires once; the same record never
  fires twice with two runners alive; creating a schedule asks for approval by
  default; `ziro schedule install` / `uninstall` work on Linux, macOS and
  Windows CI; cron parser tests cover DST and month-end; `uv run pytest` +
  `uv run mypy .` clean.
- **Size:** L.

---

### F56 — Harness Orchestration Groundwork (external agents as subagents)  *(Track D/J · post-F9 · groundwork)*

- **Goal:** Lay the seam so the existing spawn system can run a child on an
  **external agent harness** (Claude Code, Codex CLI, Gemini CLI, OpenCode, or
  another ziro) as well as on a ziro graph, with the same `spawn_subagent`
  surface, background lifecycle, caps and trace. This item is the groundwork:
  the interface, one reference backend, and the safety rules. Breadth comes
  later.
- **Already in place:** `spawn_subagent` / `dispatch_subagents`, background
  children with `read` / `kill`, spawn caps and depth limits, the namespaced
  child thread, one folded-back `ToolMessage`, `SubagentLibrary` sources, the
  F47 plan for remote children over Agent Protocol, the F49 plan for an ACP
  front-end, and process-tree cleanup in `core/proctree.py`.
- **Gap today:** `run_subagent` always calls `build_graph`; there is no
  notion of a child that is not a ziro graph.
- **Approach:**
  1. **`ChildBackend` protocol** in `subagents/backends/`: `start(task,
     spec, ctx) -> handle`, `read(handle)`, `steer(handle, msg)` (optional,
     F47), `kill(handle)`, `result(handle) -> SubagentRunResult`. Today's path
     becomes `GraphBackend` with no behaviour change.
  2. **Harness children are declared, not improvised.** An `*.agent.md` gets
     `backend: harness` plus `harness: claude-code | codex | gemini | opencode
     | acp:<command>`; the model never names a binary or command line. The
     child menu marks them so the parent knows what it is delegating to.
  3. **One reference backend: ACP client.** ACP (the same protocol F49 serves)
     is the most portable way to drive another harness with structured
     events. Phase 1 adds an ACP client backend plus per-harness launch
     presets; a plain headless-CLI preset (`claude -p`, `codex exec`) is a
     fallback where ACP is not available.
  4. **Routing and credentials:** the harness child takes the F43 `route` where
     the harness supports choosing a model; otherwise the route is refused for
     that child. A child `ziro` gets `--home <name>` (a name, never a value) and
     reads its own secrets from that home's F57 store, so one instance can
     orchestrate another on a separate account, plan or subscription, with
     fully separate settings like two `CLAUDE_CONFIG_DIR`s. The parent can
     **discover** other homes (names and which secrets are set, from the F57
     homes index) to choose one, but it can never read or change another
     home's values: the `work` instance edits only `work` keys and the
     `personal` instance only `personal` keys (F57 item 5). A child cannot
     change the parent's home either. Other harnesses use their own login;
     ziro passes no secret unless a grant names it.
  5. **Safety (the hard part).** ziro cannot enforce its permission ceiling
     inside another harness, so (AGENTS.md: a subagent evaluates its own
     policy): a harness child is treated as **shell + write capable** and is
     only spawnable when the parent's rights already include both; it runs
     under the F53 sandbox when one is available and the policy says
     `require_sandbox: true` (default); its env is scrubbed to an allowlist;
     default **off** in `subagent_policy.yaml` (`harness_children: false`);
     never in headless queue jobs unless policy allows.
  6. **Accounting:** the child's own cost and token use, when the harness
     reports it, land in the spawn trace and Langfuse as a child span.
- **Files:** new `subagents/backends/{__init__,graph,acp,cli}.py`,
  `subagents/orchestrator.py` (dispatch on backend), `subagents/models.py`
  (`harness_children`, `require_sandbox`), `core/agent_md.py` (`backend`,
  `harness`), `subagents/tool.py` (menu marking), docs.
- **Depends on:** F9 (shipped). Soft: F43 (route), F57 (per-home secrets, `--home`), F47 (steering + remote
  transport share the `ChildBackend` seam), F49 (ACP types reused by the
  client), F53 (sandbox; strongly recommended before enabling by default).
- **Parallel-safe:** Mostly — the backend refactor touches `run_subagent`;
  land it before F44/F45/F47 or coordinate with them.
- **Risks:** a harness child escaping ziro's permission ceiling (the shell +
  write precondition, sandbox requirement and default-off flag); credentials
  of the external harness (inherited only through the env allowlist, never
  copied into prompts); cost blow-up from nested agents (spawn caps apply; the
  child's own spend is surfaced); protocol drift across harness versions
  (presets pinned, the ACP backend is the stable path); zombie processes
  (registered with `core/proctree`, killed with the session).
- **Acceptance:** with `GraphBackend` only, every existing subagent test
  passes unmodified; with the flag on, a declared ACP harness child starts,
  streams progress into `read_subagent`, can be killed, and folds back one
  `ToolMessage`; a parent without shell + write rights cannot spawn it; with
  `require_sandbox: true` and no sandbox available the spawn is refused with
  a readable reason; `uv run pytest` + `uv run mypy .` clean.
- **Size:** L (groundwork). Each additional harness preset is S.

---

## 5h. Batch 9 (F57–F58) — secrets out of the agent's reach, queue and steering

Two user-control items. API keys live in plaintext `.env` files that the agent
process loads into its own environment. And input typed during a turn can only
wait for the turn to end; there is no way to correct an agent mid-turn.

---

### F57 — Secret Store Out of the Agent's Reach  *(Track B · security)*

> **Replan 2026-10-26:** a **profile is a ziro home** (`ZIRO_HOME`, ziro's
> equivalent of Claude Code's `CLAUDE_CONFIG_DIR`). Each home has its own
> settings, plugins, trust, data and secrets, so isolation comes from the
> directory, not from sections inside one shared store. Secrets use envelope
> encryption (one encrypted file per home, its key in the OS keyring), behind
> a core interface that embedders and every front-end share.

- **Goal:** API keys, subscription tokens and other secrets are set only by
  the user, through a front-end dialog or CLI, stored encrypted outside any
  file the agent may read, and used by ziro on the agent's behalf. The agent
  never sees, reads, prints or passes on a secret value through any tool.
  Several accounts, plans or subscriptions run side by side as separate ziro
  homes, like separate `CLAUDE_CONFIG_DIR`s.
- **Already in place:**
  - `ZIRO_HOME` relocates the whole user root
    (`core/paths.py::resolve_user_root()`: `.env`, plugins, marketplaces,
    trust records, threads index, user data).
  - Onboarding and the CLI prompt for keys with hidden input (`getpass`), but
    then write them in plaintext to `<home>/.env` (`state/env_store.py`), and
    `load_env_layers()` loads every layer (repo `.env`, trusted project
    `.env`, `<home>/.env`) into `os.environ`.
  - Custom providers (`llm/custom.py`) already give a second account of a
    provider its own label and key var within one home.
  - Plugin `userConfig` sensitive values already live only in the OS keyring
    (`plugins/user_config.py`; `keyring_available()` refuses plaintext
    backends). `cryptography` (50.0) is already installed, pulled in by
    `keyring` and `mcp[crypto]`.
  - Partial shields: `fs` deny list blocks `.env` / `.env.*`
    (`fs/models.py`); `run_shell` scrubs its env to `env_passthrough`; the
    egress guard flags commands that reference `.env` or key files
    (`hooks/guards.py`, a backstop, not a boundary).
- **Gap today:**
  - A host-mode shell can still read `<home>/.env` with any interpreter (the
    guard is regex-based).
  - Keys sit in `os.environ` of the agent process, and user-configured MCP
    stdio servers inherit the **full** environment
    (`tools/mcp_client.py::_child_env`).
  - A project `.env` can hold keys inside the workspace.
  - Nothing stops a key value from appearing in a tool result, transcript or
    Langfuse trace.
  - **`ZIRO_HOME` isolation leaks in three places:**
    `llm/custom.py::CUSTOM_PROVIDERS_FILE` and
    `ziro_cli/tui/theme.py::HOME_THEMES` hardcode `~/.ziro` instead of
    `resolve_user_root()`, and plugin `userConfig` secrets use one keyring
    service (`ziro-plugins`, account `<plugin_id>:<key>`) shared by every
    home, so two homes with the same plugin overwrite each other's secret.
- **Approach:**
  1. **Core owns the interface, not the storage choice.** `ziro-core` gets a
     `SecretStore` protocol (`get(name)`, `names()`, bound to one home or
     tenant), the same pattern as `BaseStore` / `LLMAdapter`. Provider
     connection resolvers (`llm/providers/*/connection.py`, `llm/custom.py`),
     MCP OAuth and headers, and plugin `userConfig` read through it. SDK
     agents stay hermetic: `create_agent(..., secrets=<store>)` or injected
     connections, and core never assumes a keyring exists (F52 makes
     `keyring` an optional extra). Writing is a front-end job: `ziro_cli`
     (TUI dialog, `/secrets`, `ziro secrets`, onboarding) and later
     `ziro-acp` (F49) write through the same interface. Onboarding stays
     config-free (AGENTS.md) and calls the store directly.
  2. **One home = one profile.** Launch with `ZIRO_HOME=~/.ziro-work ziro` or
     the new `ziro --home work` shorthand (`~/.ziro-<name>`, or a path). Two
     instances on two homes are fully isolated, the same way two
     `CLAUDE_CONFIG_DIR`s are. Fix the three leaks above so a home really
     holds everything user-level.
  3. **Envelope encryption per home.** The default desktop backend is
     `EncryptedFileStore`: the home's secrets live in `<home>/secrets.enc`
     (AES-GCM via `cryptography`, declared as a direct dependency), encrypted
     with that home's own data key. The file is not a `.env`:
     `load_env_layers()` would otherwise load the ciphertext, or decrypted
     values, into `os.environ`. `.env` stays for settings that are not
     secret; the ciphertext is useless without the key, so a home can be
     backed up. Where the data key comes from is a `KeySource`:
     - **OS keyring** (default): one entry per home, service `ziro`, account
       `data-key:<home-id>`. `<home-id>` is a stable id written once into
       `<home>/home.json` (not the path, so moving the directory keeps the
       key). One entry per home instead of one per secret means fewer OS
       prompts and no per-entry size limit (Windows Credential Manager caps an
       entry at about 2.5 KB; subscription tokens can be larger).
     - **Passphrase** (headless boxes, WSL, containers without a Secret
       Service): key derived with scrypt; asked once per session by the
       front-end.
     - **`ZIRO_SECRETS_KEY` env** (CI): the documented less-safe path.
     - **KMS** (servers): the data key is stored wrapped and unwrapped by a
       cloud KMS or Vault transit key at start. Optional extra, see item 11.
     Core never chooses a key source on its own: the front-end (or the
     embedding host) builds the store with its key source and hands it to
     core. The YAML-config path reads one setting in the home,
     `secrets: {backend, key_source}`, resolved by the front-end at launch.
  4. **Concurrent and orchestrated instances.** Each process loads only its
     own home. A child `ziro` launched by another (F56, or a plain subprocess)
     is started with `--home <name>` and decrypts its own secrets. No value
     crosses a process boundary or appears in a prompt. So an instance on the
     `personal` home can orchestrate one on the `work` home, billed to a
     separate account, plan or subscription.
  5. **Discover all homes, read and write only your own.** Each home
     registers its name, path and `<home-id>` (never values) in a small shared
     index in the platform's user state dir (`$XDG_STATE_HOME/ziro/homes.json`,
     `~/Library/Application Support/ziro/`, `%LOCALAPPDATA%\ziro\`), and lists
     which secret names are set in its own `home.json`. Any instance can list
     the other homes and their secret names (so a parent can pick
     `--home work` for a child), but it can neither read nor change another
     home's values: the store is bound to the instance's own home, the
     front-ends offer no way to target another one, and the other home's file
     cannot be decrypted without a key the process never loads. The `work`
     instance changes only `work` keys; the `personal` instance changes only
     `personal` keys. Honest limit: all keyring entries belong to the same OS
     user, so a same-user process could fetch another home's keyring entry
     directly. The separation is enforced by ziro's API and by F53's sandbox
     (no keyring access from agent commands); for hard separation, use the
     passphrase key source per home or separate OS users.
  6. **Set only by the user.** TUI: a `SecretsModal` for the current home
     (names with set/unset state, never values; set, replace, delete) opened
     from onboarding, `/secrets` and the capability panel. REPL: `/secrets`
     with hidden input. CLI: `ziro [--home H] secrets set|list|delete NAME`
     (value from a hidden prompt or stdin, never argv). Onboarding writes to
     the store instead of `.env`.
  7. **No tool can touch it.** There is no agent tool for secrets. Values are
     resolved at the call site and handed to the client object, never
     exported to `os.environ`.
  8. **Child processes get secrets only by explicit grant.** A per-server or
     per-tool `secrets: [NAME]` list injects named values from the current
     home into that child's env; user MCP servers move from full env to
     allowlist + granted secrets; `run_shell` never gets one unless the agent
     config grants it, and the grant is shown in the permission prompt.
  9. **Redaction.** A filter over tool results, transcripts, logs and Langfuse
     metadata replaces any known secret value (and common key shapes) with
     `[secret:NAME]`.
  10. **Migration.** On first run after upgrade, keys found in `<home>/.env`
     or a trusted project `.env` are offered for import (into the current
     home, or a project's keys into a new home named after it) and then
     removed from the file, with a backup the user can delete. `.env` keys
     keep working as a deprecated fallback, with a `config doctor` warning.
  11. **Servers and API backends (no keyring, often many tenants).** Do not
     use files on disk; use the platform's secret manager through a
     `SecretStore` adapter:
     - `EnvSecretStore` (built in): reads values the platform injects as env
       vars under their plain names (`OPENROUTER_API_KEY`): Kubernetes
       secrets, Docker/compose secrets, systemd credentials. One process
       serves one home, as on the desktop. Simple deployments need nothing
       else.
     - Adapters for AWS Secrets Manager, GCP Secret Manager, Azure Key Vault
       and HashiCorp Vault ship as optional extras or third-party packages
       through a `ziro.secret_stores` entry-point group (F52), so core takes
       no cloud SDK dependency.
     - Multi-tenant hosts map **one tenant = one store** and pass it per
       request: `create_agent(..., secrets=store)`. The rule of item 5
       applies: a request resolves only its own tenant's store.
     - Prod mode (`DATABASE_URL`) may optionally keep encrypted secrets in
       Postgres with a KMS-wrapped key (`DbSecretStore`), for hosts that want
       rotation without redeploying; not the default.
     In every case core only calls `SecretStore.get(name)` at the point of
     use; where the value lives is the host's decision.
- **The honest limit:** any process running as the same OS user can ask the
  keyring for the data key, including a host-mode `run_shell` command
  (`keyring get`, macOS `security find-generic-password`). Encryption makes a
  stolen file useless; it does not stop a same-user process from fetching the
  key. The real boundary is **F53**: the sandbox denies keyring access
  (Seatbelt denies the keychain service, `bwrap` withholds the D-Bus socket)
  and the secrets file. F57 ships the store; F53 makes it unreachable.
- **Files:** new `ziro/secrets/` (`store.py` protocol, `encrypted_file.py`,
  `key_sources.py` (keyring, passphrase, env; KMS behind an extra),
  `env_store.py` (`EnvSecretStore`), `homes.py` (`home.json`, the shared
  homes index, the own-home guard), `redact.py`, `migrate.py`), the
  `ziro.secret_stores` entry-point group, `core/paths.py` (`--home`),
  `state/env_store.py`, `core/config.py` (`get_api_key` → store lookup),
  `llm/providers/*/connection.py`, `llm/custom.py` (honour `ZIRO_HOME`),
  `ziro_cli/tui/theme.py` (honour `ZIRO_HOME`), `agent.py` / `spec.py`
  (`secrets=`), `tools/mcp_client.py` (`_child_env`), `tools/shell.py`,
  `plugins/user_config.py` (move into the home's store, or at least
  namespace the keyring account by `<home-id>`), `ziro_cli/onboarding/`,
  `ziro_cli/tui/` (`SecretsModal`), `ziro_cli/commands/builtins.py`
  (`/secrets`), `ziro_cli/cli/` (`secrets` subcommand, `--home`),
  `config_doctor/`, both `pyproject.toml`s (`cryptography`), docs.
- **Depends on:** nothing hard. Soft but strongly recommended: **F53** (blocks
  keyring and file access from sandboxed commands). Coordinate with **F52**
  (`keyring` optional; passphrase and env key sources cover its absence),
  **F43** (instances in routes) and **F56** (`--home` handoff).
- **Parallel-safe:** Mostly — touches every key lookup; coordinate with F52.
- **Risks:** losing the data key loses the home's secrets (export/rotate
  command, clear warning, the passphrase source as a recovery path); keyring
  unavailable or locked (fall back to passphrase with a doctor message); the
  agent reaching secrets through a granted child (grants are explicit and
  shown); redaction missing a transformed value (defence in depth, not the
  boundary); concurrent writers corrupting the file (atomic write under a
  file lock, like the plugin ledger); migration losing a key (backup first,
  verify the import before removing).
- **Acceptance:** a fresh install stores the provider key in
  `<home>/secrets.enc` with only that home's data key in the keyring, and no
  `.env` contains it; the same works with the passphrase source on a box
  without a keyring; `read_file`, `glob_files` and a sandboxed `run_shell`
  cannot reveal a value; `os.environ` of the agent process holds no provider
  key after startup; two instances on the `personal` and `work` homes run at
  the same time on separate OpenRouter accounts; an instance on `work` lists
  the `personal` home and its secret names but cannot read or change a
  `personal` value, and `/secrets` there edits only `work`; with two homes,
  custom providers, themes and plugin `userConfig` secrets stay separate; a
  child `ziro` started with `--home work` uses that account and no value
  appears in its argv, env or prompt; a user MCP server without a grant does
  not see the key; a key echoed into a tool result shows as `[secret:NAME]`
  in the transcript and Langfuse; `/secrets` and `ziro secrets` never print a
  value; an SDK agent built with `create_agent(secrets=...)` works with no
  keyring installed; a server deployment with `EnvSecretStore` runs with keys
  injected as env vars, and a multi-tenant host resolves only the request's
  tenant store; migration imports and removes keys from `.env`;
  `uv run pytest` + `uv run mypy .` clean.
- **Size:** L.
---

### F58 — Message Queue Revamp + `/steer`  *(Track E · post-F13)*

- **Goal:** One queue for everything the user sends while the agent is busy,
  including multi-agent turns where background subagents are still running.
  Two ways in:
  - **Normal message:** waits in the queue and is delivered when the agent is
    idle (the parent turn has ended).
  - **`/steer <message>`:** enters the running turn at the next safe point and
    the agent sees it before its next model call, so the user can correct
    course without stopping the turn.
- **Already in place (what we build on):**
  - **TUI:** typing during a turn is never dropped: `_submit` appends to
    `_pending_input` and prints `queued (after current turn)`; `_drain_pending`
    replays the lines, together with `_pending_wakes` and `_pending_reinvokes`,
    at the turn boundary. Subagent completion events and monitor lines have
    their own lists (`_pending_subagent_events`, `_pending_monitor_lines`).
  - **REPL:** `InflightBuffer` (`queue/inflight.py`, an `asyncio.Queue` with
    `inflight_max_depth`); one line per turn boundary, never jumping an open
    approval.
  - **Background:** `WorkerPool` / `JobRegistry` for durable headless jobs.
  - **Mid-turn text already reaches the model in one form:** hook decisions
    carry a `payload.message` (the loop guards in `hooks/guards.py`), and
    `turn_notices` flow through `graph/nodes.py`.
  - **`/stop`** aborts a turn.
- **Gap today:**
  - No `/steer`, and no way to put user text into a running turn.
  - Slash commands typed mid-turn are queued like chat (only `/quit` is
    handled while busy, `_try_local_command`).
  - The TUI and the REPL keep separate queue implementations, and the TUI's
    is several parallel lists instead of one ordered queue.
  - The queue is not visible or editable: you cannot list, reorder, edit or
    drop a queued line.
  - "Idle" means the parent turn ended; background subagents may still be
    running, and a queued line then starts a turn alongside them without the
    user knowing.
- **Approach:**
  1. **One `SessionQueue` in core** (`ziro/queue/session.py`), shared by TUI
     and REPL: ordered items `{id, kind: message|steer|wake|reinvoke|command,
     text, created_at, source}`; the TUI's lists and `InflightBuffer` become
     views over it. Keeps today's ordering rules (wakes wait behind typed
     lines; never jump an open approval).
  2. **Delivery for normal messages:** at the parent turn boundary, as today.
     A policy setting `deliver_when: turn_end | all_idle` (default
     `turn_end`) lets the user wait for running background subagents too; the
     status line shows "queued: N, waiting for 2 subagents".
  3. **`/steer` delivery:** a `steer` item goes to a per-thread steering inbox
     the graph reads at safe points: the start of each agent-node step (after
     a tool round, before the next model call) and after compaction. It is
     appended as a `HumanMessage` tagged `ziro_steer` so the model sees it as
     the user speaking now. Never mid-stream, never mid-tool, never while an
     approval or question modal is open (it waits for the answer). If the
     turn ends before a safe point, the steer is delivered as the next normal
     message, ahead of the queue.
  4. **Steering children:** `/steer @<handle> <message>` routes to a running
     background subagent through the F47 steering seam; with no handle it
     targets the parent.
  5. **Commands while busy:** a small allowlist runs immediately even
     mid-turn (`/steer`, `/stop`, `/queue`, `/quit`, read-only status
     commands); everything else queues as today.
  6. **Visible and editable:** `/queue` lists items; `/queue drop|edit|up
     <id>`; the TUI shows the queue above the input with edit and delete keys.
  7. **Headless:** `-p` and queue jobs have no interactive input, so no steer;
     the SDK gets `Agent.steer(thread, text)` for embedders.
- **Files:** new `queue/session.py`, `queue/inflight.py` (becomes a view),
  `graph/nodes.py` (read the steering inbox at the agent-node seam),
  `graph/state.py` (steer tag constant), `runtime/runner.py`
  (`steer(text)`), `ziro_cli/tui/app.py` (replace the pending lists, queue
  widget, busy allowlist), `ziro_cli/main.py` (REPL), `ziro_cli/commands/
  builtins.py` (`/steer`, `/queue`), `agent.py` (`Agent.steer`), docs.
- **Depends on:** F13 (shipped). Soft: F47 (child steering), F55 (scheduled
  wakes are queue items too).
- **Parallel-safe:** No for `tui/app.py`: the pending-list refactor touches
  many call sites; land it alone or batch with other `app.py` work.
- **Risks:** the model treating a steer as a new task and dropping the
  current one (the tag plus a short system note: "the user added this while
  you were working; adjust, do not restart"); a steer racing an interrupt
  (inbox is read only at safe points, after any modal resolves); prompt-cache
  churn from mid-turn messages (accepted; steers are rare); regressions in
  today's careful TUI ordering (port the existing ordering tests to the new
  queue first); writing to stdout from the graph thread when reading the inbox
  (forbidden; the inbox is a thread-safe structure only).
- **Acceptance:** a line typed mid-turn is delivered after the turn as today;
  `/steer` typed during a long tool loop appears to the model before its next
  model call and the reply reflects it; a steer sent while an approval modal
  is open is delivered only after the answer; a steer sent too late becomes
  the next message, ahead of other queued lines; `/steer @handle` reaches a
  running background child; `/queue` lists, edits and drops items in TUI and
  REPL; `deliver_when: all_idle` holds lines until background subagents
  finish; all existing queue ordering tests pass; `uv run pytest` +
  `uv run mypy .` clean.
- **Size:** L.

---

## 6. Cross-Cutting Concerns

- **Deployment target — both, dev-first:** Build and validate every feature in
  Dev mode (`SqliteSaver` + `SqliteStore` + FAISS), but design state shape,
  interrupt payloads (F5), durable permissions (F6), and memory records (F3) so
  they carry unchanged to Prod (`PostgresSaver`/`PostgresStore`/PGVector) — the
  store/checkpointer split in [store.py](packages/ziro-core/src/ziro/memory/store.py) /
  [checkpointer.py](packages/ziro-core/src/ziro/memory/checkpointer.py) already abstracts the backend.
  Multi-operator Human Handoff (F7) is a Prod-only capability; in Dev the same
  interrupt resumes in-process. Accept the small abstraction cost of not binding
  to SQLite-specific behavior.
- **`state.py` coordination point:** F3, F6, F8, F9 all add `AgentState` fields.
  Batch these additions through one PR/owner to avoid reducer/merge collisions.
  New fields needing custom merge (like `todos`, `tool_permissions`) follow the
  `active_tools` / `_merge_unique` precedent.
- **Config loader symmetry:** Every new policy file (`hooks.yaml`,
  `permissions.yaml`, `retry`) must follow the established
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) per-file-fallback pattern and
  add a `load_*` to [config.py](packages/ziro-core/src/ziro/core/config.py) — keep the four-loader
  symmetry.
- **Config discovery becomes layered (F19):** the per-file fallback in
  [agent_profiles.py](packages/ziro-core/src/ziro/core/agent_profiles.py) generalizes from "agent folder →
  root default" to a **layer chain** (`./.ziro/` → `~/.ziro/` → bundled
  package defaults). Land it as an additive `resolve_config_layers()` so every
  existing `load_*` keeps working unchanged; the repo root becomes the "bundled
  defaults" layer in dev. Audit all [paths.py](packages/ziro-core/src/ziro/core/paths.py) consumers before
  repointing `PROJECT_ROOT`/`DATA_DIR`.
- **MCP becomes stateful (F18):** the open/close-per-call MCP client gains a
  long-lived `McpManager`. Reconnect must re-ingest tools **idempotently** into
  the shared `ToolRegistry`, and OAuth token caches follow the same secret-scrub
  discipline as the env passthrough. The F17 panel and any future surface drive
  the manager API, never the client directly.
- **Compaction interaction:** Interrupts (F5/F6/F7) and new injected prompt
  blocks (F3 memory, F8 todos) ride alongside the compaction summary
  ([nodes.py:119-126](packages/ziro-core/src/ziro/graph/nodes.py)). Verify token accounting in
  [compaction/window.py](packages/ziro-core/src/ziro/compaction/window.py) still holds with the new
  fixed prompt additions.
- **Guardrails interaction:** Human Handoff (F7) overlaps with the guardrail
  refusal path ([guardrails/nodes.py](packages/ziro-core/src/ziro/guardrails/nodes.py)); define
  precedence (escalate vs refuse).
- **Observability:** Every feature should emit Langfuse spans (handler already
  wired in [main.py:33-38](packages/ziro-cli/src/ziro_cli/main.py)) — retries, permission decisions,
  handoffs, subagent runs, hook firings.
- **Testing:** Mirror existing test entry points
  ([cli/run_scenarios.py](packages/ziro-cli/src/ziro_cli/cli/run_scenarios.py), `mypy .`). Each interrupt-
  based feature needs a resume test; permission/shell need an explicit
  default-deny test.

---

## 7. Sequencing Summary

> **Replan 2026-07-03:** rows 1–6 below (F1–F18) plus F24/F25/F26/F27 are
> **SHIPPED**. Remaining work only:
>
> | Order | Feature | Track | Wave | Hard deps | Size |
> |-------|---------|-------|------|-----------|------|
> | 8 | F19a Roots & Data | G | 8 | — | M |
> | 8 | F19b Layering + Trust | G | 8 | F19a | L |
> | 8 | F19c Packaging (extras/wheel/pipx) | G | 8 | F19a | M |
> | — | F19d Binaries | G | backlog | deferred | — |
> | 9 | F20 SDK Facade (rescoped: lifecycle, interrupts, lazy import) | H | 9 | F19a | L |
> | 9 | F21 Capability Registry+Manager (rescoped: uv-aware, scoped policy writes) | H | 9 | F19b, F19c | XL |
> | 10 | F22 Flavours (owns flavour API + `/flavour`) | H | 10 | F21 | M |
> | 10 | F23 Capability TUI+Cmds (store-plumbed footer) | H | 10 | F21, F20 | M |
> | 11 | F29 LLM Provider Registry (pluggable adapters + capability facade) | A/LLM | 11 | F-adapter (shipped) | M |
> | 12 | F30 Hook Surface Expansion (4 new events) | J | 12 | — | M |
> | 12 | F31 AGENTS.md Ingestion | J | 12 | — | S/M |
> | 12 | F32 Canonical Plugin Model + CC Import | J | 12 | — | L |
> | 12 | F39 Layered Skill Discovery (bottom-to-top roots) | J | 12 | — | S/M |
> | 12 | F40 Realtime Skill Reload (`/reload-skills` + auto-on-launch) | J | 12 | F39 | S/M |
> | 13 | F33 Surface Adapters + Prompt-Macro Commands | J | 13 | F30, F32 | L |
> | 13 | F34 Installer + Trust/Consent | J | 13 | F32, F33 | L |
> | 13 | F41 Plugin Disk Discovery + Enabled-State | J | 13 | F32 | M |
> | 13 | F42 Plugin Surface Cmds (`/plugins`, `/reload-plugins`) | J | 13 | F41 | S/M |
> | 13 | F43 Parent-Chosen Subagent Route (provider + tier, capability discovery, layered tier config) | D/LLM | 13 | F9 (shipped); soft F29 | M/L |
> | 14 | F35 Marketplace Client | J | 14 | F34 | M |
> | 14 | F36 Plugin CLI + `/plugin` commands | J | 14 | F34, F35 | M |
> | — | F37 Plugin TUI Panel | J | 15 | F36 | partial |
> | — | F38 Export Adapter / Publish | J | 15 | F32 | deferred |
> | 13 | F44 Subagent Fork Mode + Structured Response | D | 13 | F9 (shipped); soft F43 | M |
> | 14 | F45 Per-Subagent HITL + Middleware + Compiled | D | 14 | F9, F2, F6 (shipped) | L |
> | 14 | F47 Async Subagent Steering (+ Agent-Protocol) | D | 14 | F9 (shipped) | L/XL |
> | — | F46 Dynamic Subagents via Code Interpreter | D | backlog | F9; sandbox spike | XL |
> | 15 | F48 Workspace Restructure (`ziro_cli` split) **SHIPPED** | H | 15 | F20, F19c (shipped) | L |
> | 16 | F49 ACP Front-End (`ziro-acp`) | J | 16 | F48 | L |
> | — | F50 ACP Client Delegation (`fs/*` + `terminal/*`) | J | backlog | F49; security review | L |
> | 14 | F51 ActionClassifier (gating + routing, shadow-first) | D/LLM | 14 | F6, F9 (shipped) | L |
> | 17 | F52 Modular Install (optional deps + front-end extension points) | G/H | 17 | F21, F48 (shipped) | XL |
> | 17 | F53 Cross-OS Sandbox (`srt` first, native Python later) | B | 17 | F10 (shipped); security review | XL |
> | 13 | F54 System Information Tool + Date/Time Context | D | 13 | — | S |
> | 15 | F55 Scheduler: Wakeups and Cron Schedules | E | 15 | F13, F6 (shipped); soft F54, F53 | L |
> | 16 | F56 Harness Orchestration Groundwork (external agents as subagents) | D/J | 16 | F9 (shipped); soft F43, F47, F49, F53 | L |
> | 14 | F57 Secret Store Out of the Agent's Reach (per-`ZIRO_HOME` encrypted store, key in keyring) | B | 14 | — ; soft F53, F52 | L |
> | 14 | F58 Message Queue Revamp + `/steer` | E | 14 | F13 (shipped); soft F47, F55 | L |
>
> **F48 runs alone.** It renames 45 modules and touches 67 test files, so every
> in-flight branch holding `app/` conflicts with it. Land it on a quiet tree and
> rebase the rest; it is the one item on this table that is not worktree-friendly.

| Order | Feature | Track | Wave | Hard deps | Size |
|-------|---------|-------|------|-----------|------|
| 1 | Hooks Framework | B | 0 | — | L |
| 1 | HITL Interrupt Plumbing | B | 0 | — | M |
| 1 | Message Retry | A | 1 | — | S |
| 1 | Multimodal Input | A | 1 | — | M |
| 1 | Self-Improving Memory | C | 1 | — (soft: Hooks) | L |
| 2 | Tool Permission (MCP) | B | 2 | Hooks, HITL | L |
| 2 | Human Handoff | B | 2 | HITL | M |
| 2 | Task Execution (Todo) | D | 2 | — (state batch) | M |
| 3 | Subagents | D | 3 | Task, Permission | XL |
| 4 | Shell Execution | B | 4 | Permission, Hooks, HITL (all shipped) | M/L |
| 1 | Command System (slash) | E | 1 | — | M |
| 2 | Voice I/O | E | 2 | — (soft: Multimodal, Commands) | L |
| 2 | Chat Queue | E | 2 | — (soft: HITL) | L |
| 3 | CLI Revamp (TUI + `-p`) | E | 3 | — (soft: Todos, HITL, Voice, Queue, Commands) | L |
| 5 | Thinking Effort Switch | E | 5 | — (soft: Commands, TUI) | M |
| 5 | Context Progress Bar | E | 5 | — (soft: TUI) | S/M |
| 5 | Universal MCP Connectors + OAuth | F | 5 | — | L |
| 5 | Installable Package + Project Config | G | 5 | — | XL |
| 6 | MCP Control Panel | E + F | 6 | F18 | L |
| 7 | SDK Facade & Core/CLI Split | H | 7 | F12, F19 | L |
| 7 | Capability Registry & Manager | H | 7 | F19, F14, F10/F11/guardrails/webfetch | XL |
| 7 | Flavours | H | 7 | F21, F19 | M |
| 7 | Capability TUI Panel + Commands | H | 7 | F21, F20, F12, F14 | M |

**Parallel start (day one):** Hooks + HITL (B), Retry + Multimodal (A),
Self-Improving Memory (C) — five workstreams with no cross-dependencies.
Task Execution (D) can also start immediately since it only needs a coordinated
`state.py` field. Command System (E) can start day one too — it has no deps and
is the registry the rest of Track E plugs into. Permission, Handoff, Subagents,
and Shell join as their dependencies land. Within Track E the order is
**Commands → Voice/Queue → CLI Revamp** (the TUI rewrite lands last so it
renders every other surface).

**Batch 2 parallel start:** F15 (Thinking Switch), F16 (Context Bar), F18
(Universal MCP + OAuth), and F19 (Installable Package) have **no cross-deps** and
start together in Wave 5 — three tracks at once (E, F, G). F17 (MCP Control
Panel) is the only sequenced Batch-2 item: it waits for F18's live manager, then
lands in Wave 6 as a TUI panel over the shipped F12 surface. Within Track E,
F15/F16 are independent additive widgets (parallel with each other); all
`app/tui/app.py` edits across F15/F16/F17 are batched through one owner like the
`main.py` contention rule.
