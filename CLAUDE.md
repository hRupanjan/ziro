# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                                    # install dependencies
uv sync --group guardrails-local           # + Presidio PII + Llama Guard backends
python main.py --user <USER_ID>            # start chat session (interactive agent picker)
python main.py --user <USER_ID> --agent <AGENT_ID>    # start with a specific agent
python main.py --user <USER_ID> --thread <THREAD_ID>  # resume session
python chat_once.py --user <USER_ID> --message <MSG>  # single-shot JSON output
python chat_once.py --user <USER_ID> --agent <AGENT_ID> --message <MSG>  # single-shot, specific agent
python manage_agents.py list               # list agents + per-agent on/off state
python manage_agents.py add <AGENT_ID> --name NAME  # scaffold a new agent (seeded from the default agent)
python manage_agents.py remove <AGENT_ID>  # delete an agent
python manage_agents.py enable <AGENT_ID>  # turn a single agent ON
python manage_agents.py disable <AGENT_ID> # turn a single agent OFF
python manage_agents.py set-default <AGENT_ID>  # set the default agent
python manage_agents.py set-model <AGENT_ID> <MODEL>  # set an agent's model (or 'none' to clear)
python run_scenarios.py                    # replay scenario files in tmp/
python -m rag.indexer <path>              # index docs (dir, .txt, or .pdf)
python -m skills.loader                   # index all SKILL.md files
python -m tools.indexer                   # re-index tool descriptions
mypy .                                    # type check
docker compose up -d                      # start PostgreSQL + pgvector (prod mode)
```

## Architecture

LangGraph agent with persistent memory, RAG, progressive tool loading, MCP support, skills library, and guardrails. Two runtime modes selected by `DATABASE_URL` env var:

- **Dev** (no `DATABASE_URL`): `InMemoryStore` + `SqliteSaver` (`./data/checkpoints.db`), FAISS vector store
- **Prod** (`DATABASE_URL` set): `PostgresStore` + `PostgresSaver`, PGVector

### Agent Loop

```
User input → input_guard → agent node → LLM with tools → DynamicToolNode → back to agent → ... → output_guard → final response
```

`input_guard` and `output_guard` nodes are conditional: enabled/disabled via `guardrails_policy.yaml`. If a guardrail blocks, the graph routes to `END` with a refusal message and no LLM call.

The agent node injects long-term user memories and the configured persona (`agent_config.yaml`) into the system prompt before each LLM call.

### Multi-Agent System

The agent can run as one of several named agents, each with its own persona, tool policy, MCP servers, and guardrails. Plug-and-play is **per agent**: every agent has its own on/off flag, so individual agents can be turned on or off independently — there is no global single-vs-multi toggle.

- **Per-agent folders** — each agent lives in `agents/<agent_id>/` and is self-contained, carrying its own `agent_config.yaml`, `tool_policy.yaml`, `mcp_servers.yaml`, `guardrails_policy.yaml`, plus `meta.yaml` (`name`, `description`, `enabled`, `model`). There are no agent config files in the project root anymore; if an agent omits a file the loader degrades to built-in defaults. The shipped agents are `default` (the life-coach persona) and `researcher` (a factual research aide with lighter guardrails and no active MCP servers).
- **Per-agent model** — `meta.yaml`'s `model` field sets the OpenRouter model id for that agent; it flows through `AgentProfile.model` into `get_llm(model)` at startup. Omit it (or set `model: null`) to use the `OPENROUTER_MODEL` env default. Change it with `python manage_agents.py set-model <id> <model>` (or `set-model <id> none` to clear).
- **Per-agent on/off** — `meta.yaml`'s `enabled` flag controls whether an agent is selectable. A disabled agent is hidden from the picker and rejected if requested by `--agent`. Toggle with `python manage_agents.py enable|disable <id>`.
- **Manifest** — `agents/registry.yaml` holds only `default` (the agent used when none is named). If the default agent is disabled, the first enabled agent is used.
- **`AgentProfile`** (`agent_profiles.py`) — resolves the four config files for a chosen agent (with per-file root fallback) and exposes `load_agent_config()` / `load_tool_policy()` / `load_mcp_config()` / `load_policies()`. `select_profile()` decides which agent runs (CLI `--agent`, interactive picker, or manifest default) and enforces the enabled flag; `list_agent_profiles()` (enabled only) / `all_agent_profiles()` (incl. disabled) / `get_agent_profile()` enumerate and look up agents.
- **Wiring** — `build_graph(..., profile=...)` reads tool policy and guardrails from the profile and passes it to `make_agent_node`, which loads that agent's persona. `main.py` and `chat_once.py` resolve a profile, thread its `agent_id` through `RunnableConfig["configurable"]`, and load MCP servers from the profile.
- **Memory isolation** — long-term memory is keyed `("memory", user_id, agent_id)`, so each agent keeps its own facts per user. `agent_id` flows through the runnable config to both `load_memories` and the `save_memory` tool.
- **Management** — `manage_agents.py` lists agents with their on/off state, scaffolds new ones (`add` seeds config files from the default agent, or `--template <id>`; `--no-copy` for meta-only), removes them, toggles individual agents (`enable`/`disable <id>`), and sets the default.

### Progressive Tool Loading

Tools are split into three tiers:

- **Core tools** — always bound to the LLM every turn (defined in `tool_policy.yaml` → `core_tools`)
- **Meta-tools** — always bound; provide the discovery surface (`search_tools`, `load_tools`, `list_tools`, `unload_tools`)
- **Deferred tools** — registered in the `ToolRegistry` but NOT bound until the LLM calls `load_tools([...])`

Discovery loop: `search_tools("<keyword>")` → pick names → `load_tools([...])` → call the tool. Activated tools persist for the rest of the thread (up to `max_active`, LRU eviction after that). `active_tools` is tracked in `AgentState`.

### MCP Integration

External MCP servers declared in `mcp_servers.yaml` are loaded at startup. Their tools are registered under the server name as namespace and enter the same deferred-discovery surface. Transports: `stdio`, `sse`, `streamable_http`. Server failures are non-fatal.

### Tools available to the LLM

| Tool | Tier | Purpose |
|---|---|---|
| `search_rag(query)` | Core | Semantic search over indexed documents ("docs" collection) |
| `search_skills(query)` | Core | Semantic search over SKILL.md files ("skills" collection); returns available references |
| `load_skill_ref(skill_name, filename)` | Core | Load a specific reference/script file from a skill directory on demand |
| `save_memory(content)` | Core | Persist a user fact to long-term store |
| `search_tools(query)` | Meta | Find available deferred tools by keyword |
| `load_tools(names)` | Meta | Activate deferred tools for this thread |
| `list_tools(namespace)` | Meta | Browse all tools by namespace |
| `unload_tools(names)` | Meta | Deactivate tools to free context |

### Key Modules

| Module | Role |
|--------|------|
| `agent/graph.py` | Builds the LangGraph state machine; wires nodes + conditional routing (including guardrail nodes) |
| `agent/nodes.py` | `make_agent_node()`, `make_dynamic_tool_node()`, `make_memory_tools()` |
| `agent/state.py` | `AgentState` TypedDict — `messages`, `guardrail_blocked`, `guardrail_reason`, `guardrail_category`, `active_tools`; `ReplaceActiveTools` for LRU eviction; `extract_text()` for reasoning-block content |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped long-term facts |
| `memory/checkpointer.py` | Thread-level conversation checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag`, `search_skills`, `load_skill_ref` tools; lazy FAISS/PGVector loading with module-level cache |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding (HuggingFace `all-MiniLM-L6-v2`), indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes them as the "skills" collection |
| `tools/registry.py` | `ToolRegistry` — unified source of truth for all tools; semantic + keyword search; `ToolDescriptor` |
| `tools/meta_tools.py` | `search_tools`, `load_tools`, `list_tools`, `unload_tools` — the progressive-loading discovery surface |
| `tools/bootstrap.py` | `build_local_registry()` / `ingest_mcp_tools()` — startup wiring of local + MCP tools |
| `tools/mcp_client.py` | Connects to MCP servers from `mcp_servers.yaml`; fetches + allowlist-filters tools eagerly |
| `tools/indexer.py` | CLI (`python -m tools.indexer`) to re-index tool descriptions into the `tools` vector-store collection |
| `config.py` | Reads `.env`; factory functions for LLM (OpenRouter), embeddings, Langfuse handler; `load_agent_config(path)`, `load_mcp_config(path)`, `load_tool_policy(path)` (all accept an optional per-agent path) |
| `agent_profiles.py` | `AgentProfile` + agent discovery/selection; resolves each agent's config files and enforces per-agent `enabled` |
| `manage_agents.py` | CLI to list/add/remove agents, toggle individual agents on/off, and set the default |
| `agents/<id>/agent_config.yaml` | Per-agent persona: `system_prompt`, `soul_prompt`, `fallback_messages` |
| `agents/<id>/tool_policy.yaml` | Per-agent `core_tools` list, `search_k`, `max_active`, `denylist` |
| `agents/<id>/mcp_servers.yaml` | Per-agent MCP server declarations (transport, command/url, allowlist, enabled flag) |
| `agents/<id>/meta.yaml` | Per-agent `name`, `description`, `enabled` flag, `model` (OpenRouter id) |
| `agents/registry.yaml` | Manifest: the `default` agent id |
| `guardrails/models.py` | Pydantic models: `PolicyConfig`, `PolicyRule`, `GuardrailDecision`, backend config classes (including `RegexInjectionConfig`) |
| `guardrails/backends.py` | Backend runnables: `RegexInjectionRunnable`, `LocalClassifierRunnable`, `PresidioRunnable`, `LlamaGuardRunnable`, `LLMGuardrailRunnable`; `make_backend()` factory |
| `guardrails/evaluator.py` | `GuardrailEvaluator` — groups rules by backend, runs backends concurrently |
| `guardrails/nodes.py` | `make_input_guard_node()` / `make_output_guard_node()` — LangGraph node factories |
| `guardrails/policy_loader.py` | `load_policies(path)` — reads a `guardrails_policy.yaml` into `PolicyConfig` (per-agent path) |
| `agents/<id>/guardrails_policy.yaml` | Per-agent named backends pool + input/output rules; edit to add/disable guardrail checks |
| `chat_once.py` | Single-shot invocation; prints one JSON line `{thread_id, reply, guardrail_blocked, ...}` |
| `run_scenarios.py` | Replay `tmp/<SCENARIO>.json` User turns through the agent; writes transcripts to `tmp/bot_runs/` |

### Guardrails

Guardrails evaluate every user input and agent output against configurable policies defined in `guardrails_policy.yaml`. Rules support `refusal_templates` lists for randomised refusal messages.

**Backend types:**

| Type | Backend | Notes |
|------|---------|-------|
| `regex_injection` | Deterministic OWASP prompt-injection patterns + evasion detection (typoglycemia, Base64/hex, char-spacing) | Zero dependencies; always active |
| `local_classifier` | HuggingFace text-classification (default: `protectai/deberta-v3-base-prompt-injection`) | Prompt injection detection |
| `presidio` | Microsoft Presidio Analyzer | PII detection; requires `guardrails-local` group + `python -m spacy download en_core_web_lg` |
| `llama_guard` | Llama Guard 3 1B GGUF via llama-cpp-python | Content safety; supports `block_categories` (list of S-codes) to scope what blocks; requires `guardrails-local` group + GGUF |
| `openai` | Any OpenAI-compatible API (OpenRouter, Ollama, etc.) | LLM-based policy evaluation |

**Llama Guard GGUF setup:**
```bash
huggingface-cli download meta-llama/Llama-Guard-3-1B-GGUF \
  --include "Llama-Guard-3-1B.Q4_K_M.gguf" --local-dir ./models
```

Rules reference backends by name (keys in the `backends:` pool). Multiple backends run concurrently; first block in declaration order wins.

### Extending

- **Add documents**: drop files in a dir, run `python -m rag.indexer <dir>`
- **Add a skill**: create `skills/<name>/SKILL.md` (optionally add `skills/<name>/references/` files), run `python -m skills.loader`
- **Add an MCP server**: add an entry to `mcp_servers.yaml`, restart the agent
- **Add an agent**: `python manage_agents.py add <id>` (seeds `agents/<id>/` from the default agent's config files; use `--template <other_id>` to copy a different agent, or `--no-copy` for meta only), then edit the files in `agents/<id>/`
- **Turn an agent on/off**: `python manage_agents.py enable|disable <id>` (sets `enabled` in that agent's `meta.yaml`); disabled agents are hidden from selection
- **Change model**: set `OPENROUTER_MODEL` in `.env` (default: `google/gemini-2.5-flash-lite`)
- **Enable reasoning**: set `OPENROUTER_REASONING_EFFORT=low|medium|high` in `.env`
- **Add a guardrail rule**: add a backend entry + rule to `guardrails_policy.yaml`; no code changes needed
- **Configure agent persona**: edit `agent_config.yaml` (`system_prompt`, `soul_prompt`, `fallback_messages`)
- **Adjust tool policy**: edit `tool_policy.yaml` (`core_tools`, `max_active`, `denylist`)

## Environment Variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `OPENROUTER_API_KEY` | Yes | LLM access |
| `OPENROUTER_MODEL` | No | Model selection (default: `google/gemini-2.5-flash-lite`) |
| `OPENROUTER_REASONING_EFFORT` | No | Extended reasoning: `low` / `medium` / `high` (leave empty to disable) |
| `DATABASE_URL` | No | Enables production backends (PostgreSQL + pgvector) |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Observability tracing |
| `LANGFUSE_HOST` | No | Langfuse host (default: `https://cloud.langfuse.com`) |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

Copy `.env.example` → `.env` before running.
