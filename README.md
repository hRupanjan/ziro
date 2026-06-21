# DeepAgent

LangGraph conversational agent with persistent memory, RAG, progressive tool loading, MCP support, skills library, and configurable guardrails. Backed by OpenRouter (any LLM) and Langfuse (observability). Two runtime modes: SQLite/FAISS for local dev, PostgreSQL/pgvector for production.

## Features

- **Long-term memory** — user-scoped facts persisted across sessions
- **Thread resumption** — pick up any prior conversation by thread ID
- **RAG** — semantic search over indexed documents (`.txt`, `.pdf`, directories)
- **Skills library** — index `SKILL.md` files; agent retrieves relevant skills and loads reference files on demand
- **Progressive tool loading** — tools are deferred by default; the LLM discovers and activates only what it needs via `search_tools` / `load_tools`
- **MCP support** — connect external MCP servers (stdio, SSE, streamable HTTP); their tools enter the same discovery surface
- **Guardrails** — configurable input/output guards (regex injection, ML classifier, PII, Llama Guard content safety); YAML-driven, no code changes to add rules
- **Agent persona** — configurable `soul_prompt`, `system_prompt`, and `fallback_messages` via `agent_config.yaml`
- **Thinking / reasoning** — optional extended reasoning via `OPENROUTER_REASONING_EFFORT`
- **Dual backends** — dev (SQLite + FAISS, zero infra) / prod (PostgreSQL + pgvector)
- **Observability** — Langfuse and LangSmith tracing, both optional

## Quickstart

```bash
# 1. Install dependencies
uv sync

# 2. (Optional) local guardrail backends — Presidio PII + Llama Guard content safety
uv sync --group guardrails-local
python -m app.cli.startup   # verify and download spaCy en_core_web_lg and Llama Guard GGUF if absent

# 3. Configure environment
cp .env.example .env
# Set OPENROUTER_API_KEY in .env

# 4. (Production only) start PostgreSQL + pgvector
docker compose up -d

# 5. Run
python -m app.main --user alice
```

Resume a previous session:

```bash
python -m app.main --user alice --thread alice_abc12345
```

Single-shot (JSON output, for programmatic / LLM-driven use):

```bash
python -m app.cli.chat_once --user alice --message "Hello"
```

## Environment Variables

| Variable | Required | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | Yes | LLM access via OpenRouter |
| `OPENROUTER_MODEL` | No | Model override (default: `google/gemini-2.5-flash-lite`) |
| `OPENROUTER_REASONING_EFFORT` | No | Enable extended reasoning: `low` / `medium` / `high` (leave empty to disable) |
| `DATABASE_URL` | No | Enables production PostgreSQL + pgvector backends |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Langfuse observability |
| `LANGFUSE_HOST` | No | Langfuse host (default: `https://cloud.langfuse.com`) |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

## Commands

```bash
uv sync                                               # install dependencies
uv sync --group guardrails-local                      # + Presidio PII + Llama Guard backends
python -m app.cli.startup                                     # download spaCy + Llama Guard models if absent
python -m app.main --user <USER_ID>                       # start chat session
python -m app.main --user <USER_ID> --thread <THREAD_ID> # resume session
python -m app.cli.chat_once --user <USER_ID> --message <MSG> # single-shot JSON output
python run_scenarios.py                               # replay scenario files in tmp/
python run_scenarios.py --only S001                   # run one scenario
python -m rag.indexer <path>                          # index docs (dir, .txt, or .pdf)
python -m skills.loader                               # index all SKILL.md files
python -m tools.indexer                               # re-index tool descriptions
mypy .                                                # type check
docker compose up -d                                  # start PostgreSQL + pgvector (prod)
```

### Visualize the graph

```bash
python show_graph.py                        # ASCII to stdout (requires grandalf: uv sync --group dev)
python show_graph.py --format mermaid       # Mermaid markdown to stdout
python show_graph.py --format mermaid -o g.md  # Mermaid to file
python show_graph.py --format png -o g.png  # PNG (requires graphviz system package)
```

## Architecture

```
User input → input_guard → agent node → LLM with tools → DynamicToolNode → back to agent → ... → output_guard → final response
```

`input_guard` and `output_guard` are conditional nodes toggled by `guardrails_policy.yaml`. A blocked request returns a refusal message without reaching the LLM. The agent injects long-term user memories and the configured persona into the system prompt before each LLM call.

### Progressive Tool Loading

Tools are split into three tiers:

| Tier | Description |
|---|---|
| **Core tools** | Always bound to the LLM every turn (defined in `tool_policy.yaml` → `core_tools`) |
| **Meta-tools** | Always bound; provide the discovery surface (`search_tools`, `load_tools`, `list_tools`, `unload_tools`) |
| **Deferred tools** | Registered in the `ToolRegistry` but NOT bound until the LLM calls `load_tools([...])` |

Discovery loop: `search_tools("<keyword>")` → pick names → `load_tools([...])` → call the tool. Activated tools persist for the rest of the thread (up to `max_active`, LRU eviction after that).

### MCP Integration

External MCP servers are declared in `mcp_servers.yaml`. On startup, tool metadata is fetched from all enabled servers and registered into the `ToolRegistry` under their server name as namespace. MCP tools enter the same deferred-discovery surface as local tools — they are NOT bound to the LLM until activated via `load_tools`.

Supported transports: `stdio`, `sse`, `streamable_http`. Server failures are non-fatal; the rest of the registry is unaffected.

### Tools available to the LLM

| Tool | Tier | Purpose |
|---|---|---|
| `search_rag(query)` | Core | Semantic search over indexed documents |
| `search_skills(query)` | Core | Semantic search over SKILL.md files |
| `load_skill_ref(skill_name, filename)` | Core | Load a reference/script file from a skill directory on demand |
| `save_memory(content)` | Core | Persist a user fact to long-term store |
| `search_tools(query)` | Meta | Find available deferred tools by keyword |
| `load_tools(names)` | Meta | Activate deferred tools for this thread |
| `list_tools(namespace)` | Meta | Browse all tools by namespace |
| `unload_tools(names)` | Meta | Deactivate tools to free context |
| *deferred tools* | Deferred | Any tool registered in the registry (local or MCP) |

### Runtime Modes

| Mode | Trigger | Store | Checkpointer | Vector |
|---|---|---|---|---|
| Dev | No `DATABASE_URL` | `InMemoryStore` | `SqliteSaver` (`./data/checkpoints.db`) | FAISS |
| Prod | `DATABASE_URL` set | `PostgresStore` | `PostgresSaver` | pgvector |

### Key Modules

| Module | Role |
|---|---|
| `agent/graph.py` | Builds LangGraph state machine; wires nodes + routing (including guardrail nodes) |
| `agent/nodes.py` | `make_agent_node()`, `make_dynamic_tool_node()`, `make_memory_tools()` |
| `agent/state.py` | `AgentState` TypedDict — `messages`, `guardrail_blocked`, `guardrail_reason`, `guardrail_category`, `active_tools`; `ReplaceActiveTools` for LRU eviction |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped facts |
| `memory/checkpointer.py` | Thread-level checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag`, `search_skills`, `load_skill_ref` tools; lazy vector store loading |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding, indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes as "skills" collection |
| `tools/registry.py` | `ToolRegistry` — unified registry; semantic + keyword tool search |
| `tools/meta_tools.py` | `search_tools`, `load_tools`, `list_tools`, `unload_tools` — discovery surface |
| `tools/bootstrap.py` | `build_local_registry()` / `ingest_mcp_tools()` — startup wiring |
| `tools/mcp_client.py` | Connects to MCP servers from `mcp_servers.yaml`; fetches + allowlist-filters tools |
| `tools/indexer.py` | CLI to re-index tool descriptions into the `tools` vector-store collection |
| `config.py` | Reads `.env`; factory functions for LLM, embeddings, Langfuse; loads YAML configs |
| `agent_config.yaml` | `system_prompt`, `soul_prompt`, `fallback_messages` — persona config |
| `tool_policy.yaml` | `core_tools`, `search_k`, `max_active`, `denylist` |
| `mcp_servers.yaml` | MCP server declarations (transport, command/url, allowlist, enabled flag) |
| `guardrails/models.py` | Pydantic models: `PolicyConfig`, `PolicyRule`, `GuardrailDecision`, backend configs |
| `guardrails/backends.py` | `RegexInjectionRunnable`, `LocalClassifierRunnable`, `PresidioRunnable`, `LlamaGuardRunnable`, `LLMGuardrailRunnable`; `make_backend()` factory |
| `guardrails/evaluator.py` | `GuardrailEvaluator` — groups rules by backend, runs backends concurrently |
| `guardrails/nodes.py` | `make_input_guard_node()` / `make_output_guard_node()` LangGraph node factories |
| `guardrails/policy_loader.py` | `load_policies()` — reads `guardrails_policy.yaml` |
| `guardrails_policy.yaml` | Named backends pool + input/output rules |
| `chat_once.py` | Single-shot invocation; outputs one JSON line (for programmatic / LLM-driven use) |
| `run_scenarios.py` | Replay scenario JSON files through the agent; writes side-by-side transcripts |

### Guardrails

Policies are declared in `guardrails_policy.yaml`. Each rule references a named backend from the `backends:` pool. Multiple backends run concurrently; first block in declaration order wins. Rules support `refusal_templates` lists for randomised refusals.

| Backend type | Description |
|---|---|
| `regex_injection` | Deterministic OWASP prompt-injection patterns + evasion detection (typoglycemia, Base64/hex, char-spacing); zero dependencies |
| `local_classifier` | HuggingFace text-classification (prompt injection detection) |
| `presidio` | Microsoft Presidio PII detection (requires `guardrails-local` group) |
| `llama_guard` | Llama Guard 3 1B GGUF content safety; supports `block_categories` to scope which S-codes block (requires `guardrails-local` group + GGUF) |
| `openai` | Any OpenAI-compatible API for LLM-based policy evaluation |

## Extending

**Add documents:**
```bash
python -m rag.indexer ./my-docs/
```

**Add a skill:**
```bash
mkdir -p skills/my-skill/references
# create skills/my-skill/SKILL.md
# (optional) add reference files to skills/my-skill/references/
python -m skills.loader
```

**Add an MCP server:** add an entry to `mcp_servers.yaml`, restart the agent.

**Add a guardrail rule:** edit `guardrails_policy.yaml` — add a backend entry and a rule referencing it. No code changes needed.

**Change model:**
```env
OPENROUTER_MODEL=anthropic/claude-sonnet-4-5
```

**Enable reasoning:**
```env
OPENROUTER_REASONING_EFFORT=medium
```

**Configure agent persona:** edit `agent_config.yaml` (`system_prompt`, `soul_prompt`, `fallback_messages`).
