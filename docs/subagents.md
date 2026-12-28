# Subagents Plan

## Context

The agent today is a **single** LangGraph loop: one `AgentState`, one message history, one system prompt, one (dynamic) toolset. Every capability the model exercises happens in the *same* context window. This is already managed carefully — guardrails gate I/O, and **progressive tool loading** (`tools/registry.py` + `tools/meta_tools.py` + `active_tools` in state) keeps the bound toolset small by deferring tools behind `search_tools` / `load_tools`. See [`progressive-tool-loading.md`](./progressive-tool-loading.md) and [`chat-compression.md`](./chat-compression.md) for the two existing pressure-relief valves on context.

Subagents add a **third, orthogonal valve: context isolation by delegation.** Instead of trimming what's in the single window, we spawn a *separate* window — a child agent with its own system prompt, its own message history, and its own restricted toolset — run a self-contained piece of work there, and return only a compact result to the parent. The parent's context never sees the child's intermediate reasoning, tool chatter, or retrieved chunks. This is exactly the Claude Code `Task`/subagent model, and this plan deliberately mirrors its `*.agent.md` conventions so the mental model transfers.

### Why this is the right shape here

The codebase already contains every primitive a subagent needs; we are **composing existing parts**, not inventing infrastructure:

| Need | Already exists | Reused how |
|------|----------------|------------|
| An agent loop | `agent/graph.py::build_graph`, `make_agent_node`, `make_dynamic_tool_node` | A subagent **is** this loop, parametrized with a different prompt + tool slice. |
| A tool catalog with search + lazy activation | `ToolRegistry`, `make_meta_tools` | Subagents get a **filtered view** of the same registry (allowlist). |
| A skills library behind semantic search | `ziro/skills/loader.py`, `rag/retriever.py` (`search_skills`, `load_skill_ref`) | Subagents include these as core tools; skills work unchanged inside a child. |
| Persistent long-term memory | `memory/store.py` (`BaseStore`) | **Shared** across parent + children (user-scoped). |
| Thread-level checkpointing | `memory/checkpointer.py` | Each subagent run gets a **child thread id**; transcripts persist + resume. |
| Lazy "load only when needed" discovery | the `search_tools → load_tools` loop | Replicated one level up: `search_subagents → dispatch_subagent`. |
| YAML-driven policy + node-factory pattern | `tool_policy.yaml`, `guardrails_policy.yaml`, `load_*` factories | New `subagent_policy.yaml`; same conventions. |

The design rule throughout: **a subagent is the existing agent graph, compiled with (a) a custom system prompt from an `*.agent.md` body, (b) a tool registry view narrowed to an allowlist, and (c) an isolated state/thread — sharing only the long-term store and the RAG/skills collections.**

## Decisions locked in

These were confirmed before drafting and shape the whole design:

1. **Concurrency: both, behind a flag.** Sequential blocking dispatch is the default path; a parallel fan-out variant is gated by `subagent_policy.yaml: enable_parallel`.
2. **Result return: final structured summary, full transcript on demand.** While a child runs, **nothing** enters the parent context. On resolution the parent gains exactly one structured result (summary + artifact refs + `run_id`). The full child transcript is persisted and retrievable by `run_id` via a tool — never auto-injected.
3. **Tool scoping: explicit allowlist + namespace globs.** Each `*.agent.md` declares a `tools:` list of exact qualified names (`memory:save_memory`), namespace globs (`rag:*`), or MCP server globs (`filesystem:*`). Least-privilege by default; resolved against `ToolRegistry` at compile time.

## Goals / Non-Goals

**Goals**

- Define subagent **personas as files**: `subagents/<name>.agent.md`, Claude-Code-style frontmatter + markdown system-prompt body.
- **Lazy loading at two levels**: (1) lightweight descriptors (name/description) are always indexed for discovery; (2) the system-prompt body is read from disk and the subgraph compiled **only at first dispatch**, then cached.
- **Context isolation**: a child runs in its own `AgentState` / message history / thread; the parent receives only a final result.
- **Two discovery surfaces** mirroring the tool layer: `search_subagents` (semantic/keyword) and `list_subagents` (browse), plus `dispatch_subagent` to run one.
- **Sequential + parallel** dispatch, the latter behind a policy flag with a concurrency cap.
- **Transcript-on-demand**: every run persisted under a `run_id`; `get_subagent_transcript(run_id)` pulls it only when the parent explicitly needs it.
- **Per-agent least-privilege tools** via allowlist/glob, resolved against the shared `ToolRegistry`; the child can still progressively discover within its sandbox.
- **Shared long-term memory + RAG/skills**, isolated short-term message history.
- Reuse the existing graph, registry, meta-tools, guardrails, store, checkpointer, and YAML-policy conventions. **No new agent loop is written** — `build_graph` is generalized.

**Non-Goals (this iteration)**

- **No incremental/streaming progress** back into the parent mid-run (explicitly rejected in favor of final + transcript-on-demand). Parallel results land as a single gathered batch.
- **No deep recursion by default** — children *may* dispatch children, but bounded by `max_depth` (default `1`). Unbounded agent trees are out of scope.
- **No automatic subagent selection/routing** by a planner — the parent LLM chooses explicitly via the dispatch tool. (A `router`/`orchestrator` agent can be authored *as* a subagent later.)
- **No per-subagent separate vector stores** — all share the existing collections.
- **No cross-child shared scratchpad** beyond the long-term store (children don't see each other's message history).

## Key Abstractions

```
                         subagents/*.agent.md  (on disk)
                                   │  parse frontmatter only (lazy body)
                                   ▼
        ┌─────────────────────────────────────────────────────────┐
        │                   SubagentRegistry                        │
        │   descriptors: {name -> SubagentDescriptor}  (lightweight)│
        │   index_descriptions()  ──► "subagents" vector collection │
        │   search(query) -> [SubagentDescriptor]                   │
        │   get_definition(name) -> SubagentDefinition  (reads body, │
        │                              caches compiled subgraph)     │
        └─────────────────────────────────────────────────────────┘
                                   │
        parent binds 2 meta-tools (core):  search_subagents, dispatch_subagent
                                   │  dispatch_subagent(name, task)
                                   ▼
        ┌─────────────────────────────────────────────────────────┐
        │                 SubagentRunner                            │
        │  1. resolve descriptor + policy (allowed? depth ok?)      │
        │  2. get_definition(name) -> system prompt + tool allowlist│
        │  3. registry.view(allowlist)  ── filtered ToolRegistry    │
        │  4. build_subagent_graph(...) (cached per name)           │
        │  5. run in child thread:  subgraph.ainvoke(...)           │
        │  6. persist transcript @ run_id; return SubagentRunResult │
        └─────────────────────────────────────────────────────────┘
             shares:  BaseStore (memory) + RAG/skills collections + checkpointer
             isolates: messages, active_tools, system prompt, thread_id
```

### The tiers (parallels the tool tiers)

| Tier | Bound to parent LLM? | What | Rationale |
|------|----------------------|------|-----------|
| **Discovery meta-tools** | Always (core) | `search_subagents`, `dispatch_subagent` | The entry point. Two tools is the whole always-on cost. |
| **Deferred meta-tools** | After activation | `list_subagents`, `get_subagent_transcript`, `dispatch_subagents` (parallel) | Registered as normal deferred tools (namespace `subagent:`); loaded via `load_tools` only when used. |
| **Subagent definitions** | Never bound | the `*.agent.md` bodies | Discovered as *data* via `search_subagents`; compiled on dispatch. Their tools are bound inside the **child**, not the parent. |

This keeps the parent's always-on surface to **two** extra tool schemas regardless of how many subagents exist — the same economy progressive tool loading buys for tools.

### `SubagentDescriptor` (lightweight, always in memory)

```python
class SubagentDescriptor(BaseModel):
    name: str                      # "researcher" (from filename / frontmatter)
    description: str               # one-liner used for search + the parent's tool result
    tool_patterns: list[str]       # ["rag:*", "memory:save_memory"] (unresolved globs)
    model: str | None = None       # optional per-agent model override
    max_active: int | None = None  # optional per-agent deferred-tool ceiling
    max_steps: int | None = None   # optional loop guard (agent<->tools cycles)
    guardrails: str = "inherit"    # "inherit" | "off" | named policy
    skills: list[str] = []         # optional preload hints (auto search_skills)
    source_path: str               # path to the .agent.md (body read lazily)
```

### `SubagentDefinition` (materialized on dispatch, cached)

```python
class SubagentDefinition(BaseModel):
    descriptor: SubagentDescriptor
    system_prompt: str             # the markdown body
    resolved_tools: list[str]      # qualified names after glob expansion vs registry
```

### `SubagentRunResult` (the only thing the parent sees)

```python
class SubagentRunResult(BaseModel):
    run_id: str                    # pull full transcript with this
    name: str
    status: Literal["completed", "error", "max_steps", "blocked"]
    summary: str                   # the child's final handoff message (concise)
    artifacts: list[str] = []      # file paths / store refs / qualified outputs
    error: str | None = None
```

The parent's tool result is a compact render of this — **not** the child's messages.

## The `*.agent.md` format

One file per persona in `subagents/`. YAML frontmatter (parsed eagerly for the descriptor) + markdown body (the system prompt, read lazily). Mirrors Claude Code's `name` / `description` / `tools` / `model` convention.

```markdown
---
name: researcher
description: >
  Deep multi-source research and synthesis. Use when a question needs broad
  fan-out search across RAG + skills and a written, cited synthesis back.
tools:
  - rag:*                 # all RAG/skills tools (search_rag, search_skills, load_skill_ref)
  - memory:save_memory    # exact qualified name
  - filesystem:read_file  # one tool from an MCP server namespace
model: google/gemini-3.5-flash   # optional; omit to inherit parent's OPENROUTER_MODEL
max_active: 15            # optional; default = subagent_policy.default_max_active
max_steps: 12             # optional loop guard
guardrails: inherit       # inherit | off | <named policy>
skills:                   # optional: auto-run search_skills(<name>) at startup
  - deep-research
---

You are a meticulous research subagent. You work autonomously and return a single
concise, well-structured synthesis to your caller — never a conversation.

## Operating rules
- Decompose the task, search broadly, then converge.
- All tool use is silent (same invisible-tool convention as the host agent).
- End with a HANDOFF block: a tight summary + any artifact paths. That block is
  the *only* thing your caller receives, so make it self-contained.

## Handoff format
HANDOFF:
- summary: <2–5 sentences>
- artifacts: <paths or "none">
```

**Frontmatter contract**

| Field | Required | Meaning |
|-------|----------|---------|
| `name` | yes (defaults to filename stem) | Dispatch key; must be unique. |
| `description` | yes | Drives `search_subagents` ranking and tells the parent *when* to use it. Treat like a tool description. |
| `tools` | yes | Allowlist: exact `ns:tool`, namespace glob `ns:*`, or `*` (discouraged). Resolved against `ToolRegistry` at compile; unmatched patterns warn, don't crash. |
| `model` | no | Per-agent model; default inherits parent LLM. |
| `max_active` | no | Per-agent ceiling for deferred activations inside the child. |
| `max_steps` | no | Hard cap on agent↔tools cycles; on hit, force a handoff (`status="max_steps"`). |
| `guardrails` | no | `inherit` (default), `off`, or a named policy. Output guard still recommended on the child's final message. |
| `skills` | no | Names auto-searched via `search_skills` on the child's first turn (like `agent_config.yaml`'s startup convention). |

The body is a normal system prompt. The runner appends a small **wrapper suffix** enforcing the HANDOFF convention so the runner can reliably extract `summary`/`artifacts` even if the author forgets.

## Discovery & lazy loading

Two-level laziness, deliberately matching the tool layer:

1. **Startup (cheap):** `subagents/loader.py` walks `subagents/*.agent.md`, parses **frontmatter only**, builds `SubagentDescriptor`s, and embeds `name + description` into a new `"subagents"` vector collection (reusing `rag.indexer.index_raw_documents`, exactly as `ziro/skills/loader.py` and `ToolRegistry.index_descriptions` do). Bodies are **not** read.
2. **Dispatch (on demand):** `SubagentRegistry.get_definition(name)` reads the body from `source_path`, expands `tools` globs against the live registry, and compiles the subgraph — **cached** by name so repeat dispatches are free.

Parent-visible surface:

- `search_subagents(query) -> str` — semantic/keyword search over descriptors; returns `name`, `description`, and resolved tool summary. (Core, always bound.)
- `list_subagents() -> str` — browse all personas. (Deferred, namespace `subagent:`.)
- `dispatch_subagent(name, task, context="") -> Command` — run one, sequentially, blocking. (Core, always bound.)
- `dispatch_subagents(tasks: list[{name, task, context}]) -> Command` — parallel fan-out, gated by `enable_parallel`. (Deferred.)
- `get_subagent_transcript(run_id, max_chars=...) -> str` — pull a past run's full transcript. (Deferred.)

> Why `search_subagents` + `dispatch_subagent` are **core** while the rest are deferred: the parent must *know subagents exist* (two cheap schemas), but browsing, parallel fan-out, and transcript retrieval are rare enough to defer behind `load_tools`. Net always-on cost: two tool schemas, independent of persona count.

## Execution model (isolation)

A subagent run is a **subgraph invocation in a fresh state on a child thread**.

```python
# subagents/runner.py (sketch)
async def run_subagent(name, task, *, parent_config, registry, store,
                       checkpointer, policy, context="", depth=0) -> SubagentRunResult:
    if depth >= policy.max_depth:
        return SubagentRunResult(..., status="blocked", error="max_depth")

    definition = subagent_registry.get_definition(name)        # lazy body + compile cache
    view = registry.view(definition.resolved_tools)            # filtered ToolRegistry
    subgraph = build_subagent_graph(llm_for(definition), view, store, checkpointer,
                                    definition)                # cached per name

    run_id = f"{parent_thread}::sub::{name}::{n}-{uuid4().hex[:12]}"  # n: the parent's spawn count
    child_config = {"configurable": {
        "thread_id": run_id,                                   # isolated checkpoint thread
        "user_id": parent_config["configurable"]["user_id"],   # SHARED memory scope
        "subagent_depth": depth + 1,
    }}
    initial = {"messages": [HumanMessage(_compose_brief(task, context))],
               "active_tools": []}                             # isolated, empty active set

    final_state = await subgraph.ainvoke(initial, child_config)
    summary, artifacts = _extract_handoff(final_state["messages"][-1])
    _persist_transcript(store, run_id, name, final_state["messages"])  # for on-demand pull
    return SubagentRunResult(run_id=run_id, name=name, status="completed",
                             summary=summary, artifacts=artifacts)
```

What is **isolated** vs **shared**:

| Concern | Parent | Child | Mechanism |
|---------|--------|-------|-----------|
| `messages` (short-term) | own | own (empty start) | separate `AgentState` instance per invoke |
| `active_tools` | own | own (empty start) | separate state; child discovers within its sandbox |
| system prompt | host persona | `.agent.md` body + wrapper | `build_subagent_graph` injects child prompt |
| bound toolset | full registry view | **allowlist view only** | `registry.view(resolved_tools)` |
| thread / checkpoint | parent thread | child `run_id` thread | same checkpointer, distinct `thread_id` |
| long-term memory (`store`) | shared | shared | same `BaseStore`, same `user_id` |
| RAG / skills collections | shared | shared | same vector store, read-only |
| transcript | — | persisted @ `run_id` | store namespace `("subagent_runs", parent_thread)` |

`build_subagent_graph` is `build_graph` generalized to accept `(system_prompt, core_tools, meta_tools, model, guardrails_policy)` instead of reading the host `agent_config.yaml` and full `tool_policy`. The existing `build_graph` becomes a thin caller of it for the host agent. This avoids two divergent loops.

### Tool scoping inside the child

`registry.view(resolved_tools)` returns a **filtered facade** over the same underlying `ToolRegistry` (no tool duplication). Effects:

- The child's **core tools** = allowlisted tools the policy marks as always-bound (e.g. `rag:*`, `memory:save_memory`).
- The child's **meta-tools** (`search_tools`/`load_tools`) are constructed with an **allow-predicate** so `search_tools` only surfaces, and `load_tools` only activates, tools matching the agent's patterns. This requires a small extension: `make_meta_tools(..., allow: Callable[[str], bool] | None)` and `ToolRegistry.search(..., allow=...)`. Least-privilege holds even through progressive discovery.
- `dispatch_subagent` is **not** in a child's toolset unless its `.agent.md` explicitly allows `subagent:*` — recursion is opt-in and still depth-bounded.

## Parent context update semantics

This is the crux of the requirement: *"the parent context should only be updated once a child resolves its conversation or part of the work."*

- During a child run, the parent graph is **suspended inside the `dispatch_subagent` tool call**. No child message touches `AgentState.messages`.
- On resolution, the dispatch tool returns a **single `ToolMessage`** (the rendered `SubagentRunResult`). That is the *only* mutation to parent context — satisfying "updated once it resolves."
- **"…or part of the work"** maps to the **parallel** case: `dispatch_subagents` gathers N children and appends each child's result as its own block. Each *part* (child) contributes exactly one result line; partial completion of the fan-out is represented by per-child `status`. (Consistent with the chosen final-summary mode — no mid-run dribble.)
- The **full transcript never auto-enters** the parent. If the parent needs detail, it calls `get_subagent_transcript(run_id)` — an explicit, deferred action, keeping the default path lean.

## State changes — `agent/state.py`

`AgentState` is reused verbatim for child subgraphs (they need `messages`, `active_tools`, guardrail fields). The **parent** gains lightweight run tracking so the model can reference past runs without holding transcripts:

```python
class SubagentRunRef(TypedDict):
    run_id: str
    name: str
    status: str
    summary: str          # short; full transcript lives in the store

class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    subagent_runs: Annotated[list[SubagentRunRef], _append_runs]   # NEW (parent only)
```

`_append_runs` is an append/dedupe-by-`run_id` reducer (same pattern as `_merge_unique`). Transcripts themselves go to the **store**, not state, to keep checkpoints small.

## New / changed files

```
subagents/
  __init__.py
  loader.py          # walk *.agent.md, parse frontmatter, index "subagents" collection (mirrors ziro/skills/loader.py)
  models.py          # SubagentDescriptor, SubagentDefinition, SubagentRunResult, SubagentRunRef
  registry.py        # SubagentRegistry: descriptors, search(), get_definition() + compile cache
  runner.py          # build_subagent_graph(), run_subagent(), parallel gather, transcript persist/extract
  meta_tools.py      # search_subagents, list_subagents, dispatch_subagent, dispatch_subagents, get_subagent_transcript
  researcher.agent.md   # example persona
  coder.agent.md        # example persona
  critic.agent.md       # example persona (reviews an artifact, returns findings)

subagent_policy.yaml  # NEW config (see below)

# Changed
agent/graph.py        # generalize into build_subagent_graph(); wire subagent core+deferred meta-tools
agent/state.py        # + subagent_runs field + _append_runs reducer
agent/nodes.py        # build_subagent_graph reuses make_agent_node/make_dynamic_tool_node with injected prompt
tools/registry.py     # + view(patterns) filtered facade; + search(allow=...) predicate
tools/meta_tools.py   # + allow predicate param on make_meta_tools/search_tools/load_tools
config.py             # + load_subagent_policy(); + per-agent model resolution helper
main.py               # build SubagentRegistry, index it, pass into build_graph
CLAUDE.md             # document the subagent layer + commands
tests/                # test_subagents.py (loader, registry, runner isolation, allowlist, parallel, transcript)
```

## `subagent_policy.yaml`

```yaml
# Subagent policy — discovery, concurrency, and safety rails.
enabled: true

# Sequential dispatch is always available when enabled. Parallel is opt-in.
enable_parallel: false
max_parallel: 3                 # cap on concurrent children in dispatch_subagents

max_depth: 1                    # how deep the agent tree may go (0 = parent only)
default_model: ""               # "" = inherit OPENROUTER_MODEL; else per-call override default
default_max_active: 15          # child deferred-tool ceiling when agent omits max_active
default_max_steps: 16           # child loop guard when agent omits max_steps

search_k: 5                     # results from search_subagents

guardrails: inherit             # default child guardrail mode: inherit | off | <policy>
denylist: []                    # agent names that can never be dispatched
transcript_max_chars: 20000     # cap returned by get_subagent_transcript
```

Same ergonomics as `tool_policy.yaml`: edit YAML, no code changes to tune behavior.

## Guardrails interplay

- **Child input**: the `task` brief originates from the parent LLM (semi-trusted). Default `guardrails: inherit` runs the existing `input_guard` on the child's first message — cheap insurance against a poisoned brief propagating.
- **Child output**: the HANDOFF that flows back to the parent **should** pass `output_guard` (PII/safety) before it re-enters parent context. Recommend output guard stays on even when `guardrails: off` disables input checks — note this as a policy nuance.
- Guardrail nodes are already node-factories (`make_input_guard_node` / `make_output_guard_node`), so `build_subagent_graph` wires them identically, conditioned on the child's resolved policy.

## Memory & checkpointing

- **Long-term memory is shared** (same `BaseStore`, same `user_id`): a child can `save_memory`, and the fact is visible to the parent and future sessions. Intended — children contribute to the user model.
- **Checkpointing**: each run's child thread (`run_id`) is checkpointed by the same backend. Benefits: a crashed/long child is **resumable**; transcripts are inspectable post-hoc; `get_subagent_transcript` can read from the checkpointer *or* the persisted store copy.
- **Transcript persistence**: on completion, write `final_state["messages"]` (serialized) to store namespace `("subagent_runs", parent_thread, run_id)`. Keeps parent checkpoints small while preserving full auditability.

## Design patterns in play

- **Facade + filtered view** — `ToolRegistry.view(patterns)` exposes a least-privilege slice without copying tools.
- **Factory** — `build_subagent_graph`, `make_*_node`, `make_meta_tools` continue the established node/tool-factory convention.
- **Strategy** — concurrency (sequential vs parallel) and guardrail mode selected by policy, not branched in code paths.
- **Lazy proxy / flyweight** — descriptors are eager + cheap; definitions (bodies) and compiled subgraphs are lazy + cached.
- **Command (LangGraph)** — dispatch tools return `Command` to atomically append the result `ToolMessage` *and* update `subagent_runs`, exactly as `load_tools` does today.
- **Memento** — persisted transcripts are reconstitutable run snapshots keyed by `run_id`.

## Phased rollout

| Phase | Deliverable | Acceptance |
|-------|-------------|------------|
| **0. Generalize the loop** | Extract `build_subagent_graph` from `build_graph`; host agent uses it. No behavior change. | Existing tests green; host runs identically. |
| **1. Definitions + discovery** | `models.py`, `loader.py`, `registry.py`, `"subagents"` collection, `search_subagents`/`list_subagents`. | `search_subagents("research")` returns the researcher descriptor; bodies not read until asked. |
| **2. Sequential dispatch** | `runner.py` (isolated child run + transcript persist), `dispatch_subagent` core tool, allowlist `registry.view` + meta-tool `allow` predicate, `subagent_runs` state. | Parent dispatches `researcher`, gets one HANDOFF `ToolMessage`; parent context shows no child messages; child only had allowlisted tools. |
| **3. Transcript on demand** | `get_subagent_transcript` (deferred), store persistence read path. | `get_subagent_transcript(run_id)` returns the child's full messages, capped. |
| **4. Parallel (flagged)** | `dispatch_subagents` (deferred), `asyncio.gather` with `max_parallel`, per-child result blocks. | With `enable_parallel: true`, two children run concurrently; results gathered; with flag off the tool refuses. |
| **5. Safety + polish** | `max_depth`/`max_steps` guards, child guardrail wiring, denylist, `CLAUDE.md` + example personas, tests. | Recursion bounded; max_steps forces handoff; denylisted agent rejected. |

## Edge cases & risks

- **Recursion / runaway trees** — bound by `max_depth` (default 1) passed via `config.subagent_depth`; `dispatch_subagent` rejects beyond depth. `max_steps` caps the agent↔tools cycle count per child and forces a `max_steps` handoff.
- **Allowlist glob misses** — an unmatched `tools:` pattern (e.g. an MCP server that failed to start) warns and is skipped, never crashes compilation. Child runs with the resolved subset; log what was dropped.
- **Empty / malformed handoff** — if the child's final message lacks a HANDOFF block, the runner falls back to the last AI message content as `summary` and sets `artifacts=[]`; never returns nothing to the parent.
- **MCP tools are async-only** — children reuse `make_dynamic_tool_node`, which already `ainvoke`s; run children via `ainvoke`/`astream` (already async in `main.py`).
- **Token cost of fan-out** — parallel children multiply spend; `max_parallel` caps it and the policy defaults parallel **off**.
- **Checkpoint bloat** — transcripts go to the store, not parent state; parent only holds `subagent_runs` refs (short summaries).
- **Name collisions** — duplicate `name` across files: loader keeps first, warns on the rest (deterministic by sorted path).
- **Guardrail double-charge** — running input+output guards on every child adds latency; `guardrails: off` (with output-only recommended) is the escape hatch for trusted internal personas.
- **Shared-memory write races** (parallel children all `save_memory`) — the `BaseStore` is the serialization point; accept last-write-wins for now, document it.
- **Stale compile cache** — editing a `.agent.md` mid-session won't reload (cached). Acceptable for a session; note a `reload_subagents()` dev hook.

## Testing strategy

- **Loader**: frontmatter parsing (all fields, defaults, malformed YAML), body laziness (assert body not read at index time), duplicate-name handling.
- **Registry**: `search_subagents` ranking; `get_definition` glob expansion against a fixture registry; compile-cache hit on second call.
- **Isolation (core)**: after `dispatch_subagent`, assert parent `messages` gained exactly one `ToolMessage` and **zero** child messages; assert child ran with only allowlisted tool names bound.
- **Allowlist enforcement**: child `search_tools`/`load_tools` cannot surface or activate a tool outside its patterns.
- **Result/transcript**: `SubagentRunResult` shape; `get_subagent_transcript(run_id)` returns persisted messages, respects `transcript_max_chars`.
- **Parallel**: with flag on, two children complete and results gather in order; `max_parallel` respected; with flag off, tool refuses cleanly.
- **Safety**: `max_depth` rejects nested dispatch; `max_steps` forces handoff; denylisted name rejected.
- **Guardrails**: poisoned brief blocked at child input; child output passes through output guard.
- Prefer a **fake registry + fake LLM** (canned tool-call sequences) so subgraph tests stay deterministic and offline, matching `tests/test_nodes.py` style.

## Open questions

1. **Handoff contract**: enforce a structured JSON output (function-call style) for `summary`/`artifacts`, or keep the lightweight `HANDOFF:` text block + regex extraction? (Plan assumes text block + wrapper suffix; JSON is a stricter Phase-5 upgrade.)
2. **Should `save_memory` from a child be namespaced** (e.g., tagged with originating agent) for provenance, or write transparently to the shared user scope? (Plan: transparent; revisit if provenance matters.)
3. **Parallel result ordering vs. streaming**: gather-and-batch (chosen) vs. `astream` per-child events surfaced as they finish — the latter edges toward the rejected "incremental" mode but could be a parent-side UX nicety without changing context semantics.
4. **Per-agent RAG scoping**: should an agent be able to restrict `search_rag` to a collection/namespace (e.g., a `collections:` frontmatter field)? Out of scope now; easy add if collections multiply.

## Embedding ziro-core

`ziro.create_agent(...)` is the embedding entry point: it builds an `Agent` from
pluggable objects and runs the same graph the CLI does, with the host deciding
exactly which skills and subagent definitions each agent sees.

### Skill and subagent sources

- `sources=` takes `Source` objects (`DirectorySource`, `MappingSource`,
  `StoreSource`, `ZiroDefaults`).
- `skills=` takes directory paths (`str` or `Path`); each becomes a
  `DirectorySource(path, layout="skills")`.
- `agents=` takes `AgentSpec` objects or directory paths; each path becomes a
  `DirectorySource(path, layout="agents")`, each `AgentSpec` a code-defined child.
- Order is `sources` first, then `skills`, then `agents`, each in the given
  order. The first source wins a duplicate skill or agent id, and a code-defined
  `AgentSpec` beats any file with the same id.
- When any of the three is given, that is the full set. `ZiroDefaults()` is the
  only way to include the ambient layers (project `.ziro`, user `~/.ziro`,
  bundled, enabled plugins). Host libraries never read ambient settings.
- A path that does not exist raises `ValueError` at `create_agent` time.

### The StoreSource contract

`StoreSource(store, namespace)` reads one host-chosen `namespace` of a LangGraph
`BaseStore`:

- Keys are relative posix paths: `skills/<id>/SKILL.md` (plus `references/`,
  `scripts/` and sibling files) and `agents/<id>.agent.md`.
- Values are `{"text": "<file contents>"}`; an entry without a string `text` is
  skipped with a diagnostic.
- `StoreSource.put(store, namespace, path, text)` writes one file in that shape
  and validates the path.
- `version()` fingerprints the listing (cached for `ttl` seconds, so pass
  `ttl=0` to see a write immediately): a skill added after build appears on the
  agent's next turn.

### Skill discovery and the catalog

`skill_discovery` picks what the model is told about the library and how it
reaches a skill; `skill_catalog_limits=(30, 6000)` is `(max skills, max rendered
chars)` for `auto`.

| mode | what the model sees |
|---|---|
| `legacy` (default) | nothing new; today's system prompt byte for byte |
| `catalog` | one line per skill: `- <id>: <description>`, sorted by id, descriptions cut to 200 chars |
| `search` | one line: `N skills available; call search_skills before producing any artifact` |
| `auto` | `catalog` while the library is within the limits, else `search` |

An empty library always renders `no skills available`. In non-legacy modes the
three skill tools (`search_skills`, `load_skill`, `load_skill_ref`) are always
bound, so the tool schema never changes when skills come and go.

### Context delivery and per-turn pinning

The catalog is delivered by the context channel at the turn's first model call,
not by the system prompt, and is pinned for the rest of the turn, so nothing
changes mid-turn. A skill removed after the turn started answers
`skill '<id>' was removed after this turn started`, and a skill added mid-turn
answers `skill '<id>' is not available yet; it will appear next turn`.

### The spawn permission ceiling

A subagent evaluates its own permission policy, so an approval-gated parent must
never yield a shell-capable or write-capable child that bypasses its gate. Ziro
enforces that in code at spawn (`ziro/subagents/ceiling.py`):

- A tool the child would inherit is withheld when it matches the mutating globs
  (`fs_write:*`, `shell:*`) or the parent policy's `dangerous_default_deny`, AND
  the parent's effective verdict (execution-mode overlay included) is `ask` or
  `deny`.
- Read-only ask-gated tools pass through (an MCP tool under `mcp_default_ask`,
  for example), where the child's own policy still gates them.
- Thread grants and durable allow-always grants are honoured, so a tool the human
  already approved is not withheld.
- The verdict runs per spawn, so a parent in `auto` mode (which lifts `ask`) can
  pass more than the same parent in default mode. The child graph is cached on
  the ceiling-filtered rights, so differently gated spawns never share a compiled
  child.
- The spawn result lists `tools withheld by parent ceiling: ...` and the spawn
  menu marks those tools `(withheld)`.
- `SpawnPolicy.inherit_permissions` turns none of this off: it is a no-op.
- A child binds only tools inside its allowed view: a concrete tool it declares
  (`shell:run_shell`) that the ceiling withheld, or that its parent never held, is
  not bound, so it can neither be called nor discovered.
- A profile with no permission loader gets a default ceiling that withholds both
  `shell:*` and `fs_write:*`.

Residual: the risk set is the glob list above. A mutating tool outside those
globs, such as a host `write_file` tool registered under `custom:` or an MCP tool
like `fs:write_file`, is not stripped by the ceiling; it is gated only by the
child's own policy. Widen `mutating_globs` (the modes config) to cover such tools.
Extending the ceiling to any tool the parent gates and the child would allow is
a follow-up, not current behaviour.

### Background jobs

`agent.submit(prompt)` (or `await agent.asubmit(prompt)`) enqueues a durable
background job and returns its job id; `agent.job(job_id)` reads the record. A
spec-driven agent submits a host job that carries its own profile, llm and
libraries, and is bound to this process: such a job recovered after a restart
fails with `host sources unavailable after restart` and never falls back to
config resolution. A host job can spawn the agent's declared children, under the
same spawn permission ceiling as an interactive turn. A YAML agent
(`Agent(agent=...)`) submits a config job, which re-resolves and runs after a
restart as before.

## Dependencies to add

None new. Everything composes from current deps: `langgraph` (subgraphs, `Command`, checkpointer), `langchain-core` (tools/messages), `pydantic` (models), `pyyaml` (frontmatter), the existing FAISS/PGVector store, and `langchain-mcp-adapters` (already integrated for MCP tools). Frontmatter parsing can use a tiny hand-rolled `---`-split + `yaml.safe_load` (consistent with `config.py`) to avoid pulling in `python-frontmatter`.
