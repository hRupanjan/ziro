# Progressive Tool Loading Plan

## Context

The agent binds its full toolset once, at graph-build time:

```python
# agent/graph.py (today)
all_tools = make_rag_tools() + make_memory_tools(store)
llm_with_tools = llm.bind_tools(all_tools)          # static, build-time
graph.add_node("tools", ToolNode(all_tools))        # static dispatcher
```

This is fine for ~4 tools. It breaks down as the toolset grows — especially once **MCP servers** enter the picture, where a single server can expose dozens to hundreds of tools (this very environment defers ~300+ behind a search tool). Binding everything at once causes three concrete problems:

1. **Context bloat** — every tool's name, description, and JSON schema ships in *every* LLM request, consuming input tokens and money on turns that use no tools.
2. **Selection degradation** — tool-calling accuracy falls as the candidate set grows; the model mis-selects or hallucinates arguments when faced with 100+ similar tools.
3. **Coupling** — adding a capability means editing `graph.py`. There is no runtime discovery surface.

The codebase already contains the *seed* of the solution one layer down: `load_skill_ref` (in `rag/retriever.py`) implements progressive loading for **skill reference files** — `search_skills()` lists what's available, the model pulls in only the reference the current step needs. This plan applies the identical philosophy one level up, to **tools themselves**, and mirrors how Claude Code / Claude Desktop expose deferred MCP tools behind a `ToolSearch` meta-tool.

### What "like Claude Code / Claude Desktop" means concretely

In those products the model starts with a **small core toolset plus discovery meta-tools**. The bulk of tools (mostly MCP) are *deferred*: their names exist, but their full schemas are not loaded, so they are not yet callable. The model:

1. Searches/selects the tools it needs for the task (`ToolSearch` with a keyword query, or `select:Name1,Name2` by exact name).
2. The matched tools' schemas are injected and become callable exactly like statically-bound tools.
3. Subsequent turns can call them directly.

We replicate this loop inside the LangGraph agent.

## Goals / Non-Goals

**Goals**
- Bind only a **core set + meta-tools** to the LLM by default; everything else is deferred.
- Unify **two tool sources** behind one registry: in-process `@tool` functions *and* MCP-server tools (`langchain-mcp-adapters`).
- Support **two discovery modes**: semantic/keyword **search** (`search_tools`) and exact **select-by-name** (`load_tools`), matching this environment's `"+slack send"` / `"select:Read,Edit"` ergonomics.
- Make activated tools **persist across turns** within a thread (survive checkpointer round-trips).
- Reuse existing infra: the FAISS / PGVector store for tool-description embeddings, the YAML-config convention, the node-factory pattern.
- Zero `graph.py` edits to add a tool — register it (local) or declare a server (MCP).

**Non-Goals (this iteration)**
- No automatic eviction/garbage-collection of cold tools (designed for, but deferred — see Phase 4).
- No per-user tool ACLs beyond a static allowlist (hook is provided).
- No streaming partial tool results.
- Not replacing `load_skill_ref` — that stays as the skill-content layer; tools and skills remain distinct planes.

## Key Abstractions

The whole design rests on one idea: **every tool, regardless of origin, becomes a LangChain `BaseTool`, and the set bound to the LLM is a function of conversation state — not a build-time constant.**

```
          ┌──────────────────────────────────────────────┐
          │                 ToolRegistry                  │
          │  (single source of truth, all BaseTools)      │
          │                                               │
   local  │   register(tool, namespace="memory")          │
  @tool ─►│   register(tool, namespace="rag")             │
          │                                               │
   MCP   ─│   ingest_mcp(MultiServerMCPClient)            │
 servers  │     → namespace = server name                 │
          │                                               │
          │   index_descriptions(vectorstore)  ◄── FAISS  │
          │   search(query) -> [ToolDescriptor]           │
          │   select(names) -> [BaseTool]                 │
          │   get(active_names) -> [BaseTool]             │
          └──────────────────────────────────────────────┘
                              │
          active_tools (in AgentState) selects the slice
                              │
          ┌───────────────────▼───────────────────┐
          │  agent_node: llm.bind_tools(           │
          │     core + meta + registry.get(active) │   ← dynamic, per turn
          │  )                                     │
          └───────────────────┬────────────────────┘
                              │
          ┌───────────────────▼────────────────────┐
          │  DynamicToolNode: dispatches against    │   ← dynamic dispatcher
          │  core + meta + registry.get(active)     │
          └─────────────────────────────────────────┘
```

### Tool tiers

| Tier | Bound to LLM? | Examples | Rationale |
|------|---------------|----------|-----------|
| **Core** | Always | `save_memory`, `search_rag`, `search_skills`, `load_skill_ref` | Cheap, high-frequency, always relevant. Keep the existing skill loop intact. |
| **Meta** | Always | `search_tools`, `load_tools` (+ optional `list_tools`, `unload_tools`) | The discovery surface. The model's only entry point to deferred tools. |
| **Deferred** | Only after activation | Every registered local namespace tool + all MCP tools | Discoverable via meta-tools; bound only once activated in state. |

### `ToolDescriptor`

The lightweight, searchable record. The full `BaseTool` (with its schema) lives in the registry keyed by `qualified_name`; only the descriptor is embedded/searched.

```python
class ToolDescriptor(BaseModel):
    qualified_name: str        # e.g. "github:create_issue"  (namespace-prefixed, collision-proof)
    name: str                  # raw tool name
    namespace: str             # "memory" | "rag" | "github" | <mcp server name>
    description: str           # used for embedding + the LLM-facing search result
    source: Literal["local", "mcp"]
    args_summary: str          # short rendering of params for the search result card
```

## Architecture (graph)

Only two nodes change behavior; topology is unchanged, so the guardrail wiring is untouched.

```
START → input_guard ─[allowed]─► agent ─[tool_calls?]─► tools ─► agent
              │                    └────────[done]────► output_guard → END
              └─[blocked]──────────────────────────────────────────► END
```

- **`agent` node** — now binds `core + meta + registry.get(state["active_tools"])` *per invocation* instead of using a pre-bound `llm_with_tools`.
- **`tools` node** — replaced by a `DynamicToolNode` that resolves its dispatch table from the same union each call. `search_tools` / `load_tools` are *also* dispatched here; `load_tools` mutates `active_tools` via a state update returned from the ToolNode.

The agent ↔ tools loop is what makes progressive loading work: the model calls `search_tools` → result lists candidates → model calls `load_tools(...)` → `active_tools` grows → control returns to `agent`, which now re-binds with the newly-activated tools visible → model calls the real tool.

## State changes — `agent/state.py`

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]   # NEW: qualified names activated this thread
```

`active_tools` holds **qualified names** (strings), never tool objects — it must be JSON-serializable to survive the SqliteSaver / PostgresSaver checkpoint round-trip. A custom reducer `_merge_unique(old, new)` unions while de-duplicating, so repeated `load_tools` calls are idempotent and activation accumulates across turns.

Because it lives in state and is checkpointed, **resuming a thread (`--thread`) restores the activated toolset** — the model doesn't re-discover tools it already found earlier in the conversation.

## New / changed files

```
tools/
  __init__.py
  registry.py          # ToolRegistry, ToolDescriptor  (Registry + Facade pattern)
  meta_tools.py        # make_meta_tools(registry) -> [search_tools, load_tools, ...]
  mcp_client.py        # MCP connection mgmt: MultiServerMCPClient → BaseTools
  indexer.py           # embed + persist tool descriptions (wraps rag.indexer)
  bootstrap.py         # build_registry(): wires local + MCP into one registry
mcp_servers.yaml       # declarative MCP server config (command/url/transport/allowlist)
tool_policy.yaml       # core set, defer-by-default, max_active, allowlist/denylist

agent/state.py         # + active_tools field & reducer
agent/nodes.py         # agent_node binds dynamically from state; DynamicToolNode
agent/graph.py         # build_graph wires registry + meta-tools; swaps ToolNode
config.py              # load_tool_policy(), load_mcp_config()
main.py                # async entry (MCP clients are async); build registry once
tests/test_tools.py    # registry, search, select, dynamic-bind, MCP-mock
```

### `tools/registry.py` — Registry + Facade

```python
class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, BaseTool] = {}            # qualified_name -> tool
        self._descriptors: dict[str, ToolDescriptor] = {}
        self._vs = None                                  # lazy vector store

    def register(self, tool: BaseTool, namespace: str, source="local") -> None: ...
    def ingest_mcp(self, tools: list[BaseTool], server: str) -> None: ...   # namespace = server
    def index_descriptions(self, collection="tools") -> int: ...           # → FAISS/PGVector
    def search(self, query: str, k: int = 5) -> list[ToolDescriptor]: ...   # semantic
    def select(self, names: list[str]) -> list[BaseTool]: ...               # exact, qualified or raw
    def get(self, qualified_names: list[str]) -> list[BaseTool]: ...        # active slice
    def all_descriptors(self) -> list[ToolDescriptor]: ...                  # for list_tools
```

Namespacing (`server:tool`) is mandatory because MCP servers collide on common names (`search`, `get`, `list`). `select()` accepts either the qualified name or a raw name when unambiguous, mirroring `select:Read,Edit`.

### `tools/meta_tools.py` — the discovery surface

```python
def make_meta_tools(registry: ToolRegistry, policy: ToolPolicy) -> list[BaseTool]:

    @tool
    def search_tools(query: str) -> str:
        """Find tools by capability. Returns names + descriptions of candidates.
        Then call load_tools([...]) to make them callable."""
        hits = registry.search(query, k=policy.search_k)
        return _render_catalog(hits)   # name, namespace, one-line desc, args summary

    @tool
    def load_tools(
        names: list[str],
        state: Annotated[dict, InjectedState],          # read current active set
    ) -> Command:
        """Activate tools by qualified name so they become callable on the next step."""
        valid, rejected = _validate(names, registry, policy)   # allowlist / max_active
        return Command(update={
            "active_tools": valid,                              # reducer unions
            "messages": [ToolMessage(_ack(valid, rejected), tool_call_id=...)],
        })

    return [search_tools, load_tools]   # + optional list_tools, unload_tools
```

`load_tools` returns a LangGraph **`Command`** so a tool can update graph state (`active_tools`) *and* emit its `ToolMessage` in one shot. This is the idiomatic LangGraph 1.x mechanism for state-mutating tools and is what closes the loop back to the `agent` node with the new tools visible.

### `agent/nodes.py` — dynamic binding

```python
def make_agent_node(llm, registry, core_tools, meta_tools, store):
    def agent_node(state, config):
        active = registry.get(state.get("active_tools", []))
        tools = core_tools + meta_tools + active
        llm_with_tools = llm.bind_tools(tools)          # rebind every turn
        # ... existing memory injection + system prompt ...
        return {"messages": [llm_with_tools.invoke([system] + state["messages"], config)]}
    return agent_node
```

The system prompt gains a short paragraph teaching the discovery loop (analogous to the existing `load_skill_ref` guidance), plus a rendered list of **available namespaces** (not individual tools) so the model knows what *kinds* of capability exist without paying for every schema.

### `DynamicToolNode`

`ToolNode` is constructed with a fixed tool list. Two viable approaches:

1. **Recompute per call** (recommended): a thin node that, on each invocation, builds `ToolNode(core + meta + registry.get(active))` and delegates. Stateless, simple, correct.
2. **`langgraph-bigtool`**: a maintained library implementing exactly this "store-backed tool retrieval + dynamic node" pattern. Worth evaluating as a drop-in for the registry+node pair — it already solves the semantic-retrieval-over-large-toolset problem. Trade-off: an extra dependency and less control over the namespacing/MCP-ingest specifics we need.

Plan: build approach (1) ourselves (small, no new heavy dep, full control over MCP namespacing), but document `langgraph-bigtool` as the fallback if maintenance burden grows.

## MCP integration — `tools/mcp_client.py`

Use **`langchain-mcp-adapters`** (`MultiServerMCPClient`). It connects to MCP servers (stdio or streamable-http) and returns their tools as native LangChain `BaseTool`s — which drop straight into the registry. This is the same adapter layer Claude Code-style hosts use, expressed for LangGraph.

```python
# mcp_servers.yaml
servers:
  github:
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-github"]
    allowlist: ["create_issue", "search_issues", "get_repo"]   # optional defer subset
  kite:
    transport: streamable_http
    url: "http://localhost:8080/mcp"
```

```python
async def build_mcp_tools(cfg) -> dict[str, list[BaseTool]]:
    client = MultiServerMCPClient(cfg.servers)
    tools = await client.get_tools()                 # all servers
    return _group_by_server(tools)
```

**Design decisions:**
- **Tool listing is eager; tool *binding* is lazy.** We connect at startup and fetch tool *metadata* (cheap, needed to build the searchable registry) but never bind MCP tools to the LLM until activated. This is the crux of progressive loading: discovery ≠ exposure.
- **MCP is async**, the current `main.py` is sync. `main.py` becomes `async def` with `asyncio.run`; `graph.invoke` → `graph.ainvoke`. The vector stores and OpenRouter client already support async.
- **Connection lifecycle**: one `MultiServerMCPClient` per process, opened in an `AsyncExitStack` alongside `get_store()` / `get_checkpointer()`. Handle a server being down gracefully — log and skip, register the rest.
- **Security**: per-server `allowlist` in YAML gates which MCP tools enter the registry at all; `tool_policy.yaml` denylist is a second gate at activation time. Never auto-activate a write/destructive MCP tool — discovery surfaces it, the model must explicitly `load_tools` it.

## Reusing the vector store

Tool descriptions are embedded into a **new `"tools"` collection** via the existing `rag.indexer.index_raw_documents(...)` path — same HuggingFace `all-MiniLM-L6-v2` embeddings, same FAISS-dev / PGVector-prod split, same lazy module-cache in `retriever.py`. `search_tools` is then a `similarity_search` over that collection, structurally identical to `search_skills`. Re-indexing runs at registry build (cheap; descriptions are short) or on demand via `python -m tools.indexer`.

This means **no new retrieval infrastructure** — progressive tool loading is the skills-search pattern pointed at a tool catalog.

## Design patterns in play

| Pattern | Where | Why |
|---------|-------|-----|
| **Registry** | `ToolRegistry` | Single source of truth; decouples tool definition from graph wiring. |
| **Adapter** | `mcp_client.py` | MCP protocol tools → LangChain `BaseTool` (via `langchain-mcp-adapters`). |
| **Facade** | `ToolRegistry.search/select/get` | One narrow surface over embedding store + dict lookups. |
| **Factory** | `make_meta_tools`, `make_agent_node`, `build_registry` | Matches the codebase's existing node-factory idiom. |
| **Strategy** | discovery = search \| select | Two interchangeable activation strategies behind `load_tools`. |
| **Command (state mutation)** | `load_tools` returns `Command` | Idiomatic LangGraph state write from a tool. |
| **Lazy initialization** | MCP metadata cached; schemas bound on demand | The core progressive-loading mechanism. |

## Phased rollout

**Phase 1 — Registry + dynamic binding (local only).**
`ToolRegistry`, `active_tools` state + reducer, dynamic `agent_node`, `DynamicToolNode`, `search_tools` + `load_tools` over the *existing* local tools (move `rag`/`memory` into the registry; keep `save_memory`+`search_*` as core). No MCP yet. Proves the loop end-to-end against known tools. Fully testable offline.

**Phase 2 — Tool-description indexing.**
Embed descriptors into the `"tools"` collection; switch `search_tools` from substring match to semantic search. Add `python -m tools.indexer`. Benchmark selection accuracy: deferred-loop vs. all-bound baseline on a fixed task suite.

**Phase 3 — MCP ingestion.**
`mcp_client.py`, `mcp_servers.yaml`, async `main.py`, allowlist gating. Register MCP tools under server namespaces. Test against one stdio server (e.g. a filesystem or github mock) and the lifecycle/error paths.

**Phase 4 — Hardening & ergonomics (optional).**
`list_tools` / `unload_tools`; `max_active` eviction (LRU on `active_tools`); per-user ACL hook; observability — emit a Langfuse span tagging which tools were active per turn and the discovery→use latency. Token-savings dashboard (bound-schema bytes per turn, before/after).

## Edge cases & risks

- **Checkpoint serialization.** `active_tools` must stay `list[str]`. Storing tool objects would break SqliteSaver/PostgresSaver. (Mitigation: enforce by type; reducer rejects non-strings.)
- **Recursion limit.** The discovery loop adds turns (`search → load → use`). Audit LangGraph's `recursion_limit`; a pathological model could loop searching. Cap with `max_discovery_steps` and a clear "you already loaded X" hint.
- **Guardrails interaction.** `output_guard` sees the same message stream; no change. But a newly-activated MCP *write* tool is a new exfil/abuse surface — route high-risk namespaces through an activation-time guard, not just I/O guards. Document which namespaces are "sensitive."
- **Name collisions.** Two servers exposing `search` — solved by mandatory `namespace:` prefix; `select()` errors on ambiguous raw names and asks for the qualified form.
- **Stale index.** Registry contents and the `"tools"` embedding collection can drift. Re-index on every `build_registry()` (cheap) rather than relying on a persisted index in dev.
- **MCP server down at startup.** Degrade gracefully: log, skip server, continue. `search_tools` simply won't surface its tools.
- **Model never discovers the right tool.** Semantic search misses → task fails silently. Mitigation: `list_tools(namespace=...)` escape hatch + namespace hints in the system prompt so the model can browse, not only search.
- **Cost of "always-on" core.** Keep the core set genuinely minimal; every core tool is paid for on every turn. Re-audit core membership when adding to it.
- **Cold-start latency.** First MCP connect + first embed adds startup time. Acceptable (one-time per process); measure and surface in logs.

## Testing strategy

- **Unit** — registry register/search/select/get; namespace collision handling; reducer idempotency; allowlist/denylist gating.
- **Node** — `agent_node` binds exactly `core + meta + active`; `load_tools` `Command` grows `active_tools`; `DynamicToolNode` dispatches an activated tool and rejects a non-activated one.
- **MCP** — mock `MultiServerMCPClient.get_tools()`; assert namespacing and graceful skip on connection failure. (No live server in CI.)
- **Integration** — scripted thread: ask → `search_tools` → `load_tools` → tool call → answer; then resume thread and assert `active_tools` restored from checkpoint.
- **Regression / quality** — fixed task suite comparing deferred-loop vs. all-bound for (a) task success rate, (b) tokens per turn, (c) tool-selection accuracy. This is the metric that justifies the feature.
- **Verification gate** — run `mypy .` and the suite; for the MCP phase, a manual smoke test against one real stdio server before merge.

## Open questions

1. **`langgraph-bigtool` vs. hand-rolled registry** — adopt the library for the retrieval+node pair, or keep full control for MCP namespacing? (Lean: hand-roll Phase 1–2, re-evaluate at Phase 3.)
2. **Should `save_memory`/`search_rag` stay core, or also become deferred?** (Lean: core — high-frequency, cheap, and they anchor the existing UX.)
3. **Activation scope** — per-thread (checkpointed, proposed) or also a per-user "sticky" set in the long-term store, so frequent tools pre-activate across threads?
4. **Eviction policy** — needed in Phase 1, or does `max_active` + manual `unload_tools` suffice until a real ceiling is hit?
5. **Write-tool safety** — is an explicit human-in-the-loop confirmation node warranted before first use of a destructive MCP tool, independent of guardrails?

## Dependencies to add

```toml
"langchain-mcp-adapters",   # MCP servers → LangChain BaseTools
# optional, evaluate at Phase 3:
# "langgraph-bigtool",      # store-backed dynamic tool retrieval (reference impl)
```

> Note: `pyproject.toml` floors (`langgraph>=0.2`, `langchain>=0.3`) are stale — the lock resolves **langchain 1.3.8 / langgraph 1.x**. This plan targets the 1.x APIs (`Command` state-updates from tools, `InjectedState`, async `MultiServerMCPClient`). Bump the floors when implementing.
