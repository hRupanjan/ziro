# DeepAgent

LangGraph conversational agent with persistent memory, RAG, skills library, and configurable guardrails. Backed by OpenRouter (any LLM) and Langfuse (observability). Two runtime modes: SQLite/FAISS for local dev, PostgreSQL/pgvector for production.

## Features

- **Long-term memory** — user-scoped facts persisted across sessions
- **Thread resumption** — pick up any prior conversation by thread ID
- **RAG** — semantic search over indexed documents (`.txt`, `.pdf`, directories)
- **Skills library** — index `SKILL.md` files; agent retrieves relevant skills at runtime
- **Guardrails** — configurable input/output guards (prompt injection, PII, content safety); YAML-driven, no code changes to add rules
- **Dual backends** — dev (SQLite + FAISS, zero infra) / prod (PostgreSQL + pgvector)
- **Observability** — Langfuse and LangSmith tracing, both optional

## Quickstart

```bash
# 1. Install dependencies
uv sync

# 2. (Optional) local guardrail backends — Presidio PII + Llama Guard content safety
uv sync --group guardrails-local
python startup.py   # checks and downloads spaCy en_core_web_lg + Llama Guard GGUF if absent

# 3. Configure environment
cp .env.example .env
# Set OPENROUTER_API_KEY in .env

# 4. (Production only) start PostgreSQL + pgvector
docker compose up -d

# 5. Run
python main.py --user alice
```

Resume a previous session:

```bash
python main.py --user alice --thread alice_abc12345
```

## Environment Variables

| Variable | Required | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | Yes | LLM access via OpenRouter |
| `OPENROUTER_MODEL` | No | Model override (default: `google/gemini-2.5-flash-lite`) |
| `DATABASE_URL` | No | Enables production PostgreSQL + pgvector backends |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Langfuse observability |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

## Commands

```bash
uv sync                                               # install dependencies
uv sync --group guardrails-local                      # + Presidio PII + Llama Guard backends
python startup.py                                     # download spaCy + Llama Guard models if absent
python main.py --user <USER_ID>                       # start chat session
python main.py --user <USER_ID> --thread <THREAD_ID> # resume session
python -m rag.indexer <path>                          # index docs (dir, .txt, or .pdf)
python -m skills.loader                               # index all SKILL.md files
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
User input → input_guard → agent node → LLM with tools → ToolNode → back to agent → ... → output_guard → final response
```

`input_guard` and `output_guard` are conditional nodes toggled by `guardrails_policy.yaml`. A blocked request returns a refusal message without reaching the LLM. The agent injects long-term user memories into the system prompt before each LLM call.

Tools available to the LLM:

| Tool | Purpose |
|---|---|
| `save_memory(content)` | Persist a user fact to the store |
| `search_rag(query)` | Semantic search over indexed documents |
| `search_skills(query)` | Semantic search over SKILL.md files |

### Runtime Modes

| Mode | Trigger | Store | Checkpointer | Vector |
|---|---|---|---|---|
| Dev | No `DATABASE_URL` | `InMemoryStore` | `SqliteSaver` (`./data/checkpoints.db`) | FAISS |
| Prod | `DATABASE_URL` set | `PostgresStore` | `PostgresSaver` | pgvector |

### Key Modules

| Module | Role |
|---|---|
| `agent/graph.py` | Builds LangGraph state machine; wires nodes + routing (including guardrail nodes) |
| `agent/nodes.py` | Agent node logic; system prompt construction |
| `agent/state.py` | `AgentState` TypedDict — `messages`, `guardrail_blocked`, `guardrail_reason`, `guardrail_category` |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped facts |
| `memory/checkpointer.py` | Thread-level checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag` / `search_skills`; lazy vector store loading |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding, indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes as "skills" collection |
| `config.py` | Reads `.env`; factory functions for LLM, embeddings, Langfuse |
| `guardrails/models.py` | Pydantic models: `PolicyConfig`, `PolicyRule`, `GuardrailDecision`, backend configs |
| `guardrails/backends.py` | `LocalClassifierRunnable`, `PresidioRunnable`, `LlamaGuardRunnable`, `LLMGuardrailRunnable`; `make_backend()` factory |
| `guardrails/evaluator.py` | `GuardrailEvaluator` — groups rules by backend, runs backends concurrently |
| `guardrails/nodes.py` | `make_input_guard_node()` / `make_output_guard_node()` LangGraph node factories |
| `guardrails/policy_loader.py` | `load_policies()` — reads `guardrails_policy.yaml` |
| `guardrails_policy.yaml` | Named backends pool + input/output rules |

### Guardrails

Policies are declared in `guardrails_policy.yaml`. Each rule references a named backend from the `backends:` pool. Multiple backends run concurrently; first block in declaration order wins.

| Backend type | Description |
|---|---|
| `local_classifier` | HuggingFace text-classification (prompt injection detection) |
| `presidio` | Microsoft Presidio PII detection (requires `guardrails-local` group) |
| `llama_guard` | Llama Guard 3 1B GGUF content safety (requires `guardrails-local` group + GGUF) |
| `openai` | Any OpenAI-compatible API for LLM-based policy evaluation |

## Extending

**Add documents:**
```bash
python -m rag.indexer ./my-docs/
```

**Add a skill:**
```bash
mkdir -p skills/my-skill
# create skills/my-skill/SKILL.md
python -m skills.loader
```

**Add a guardrail rule:** edit `guardrails_policy.yaml` — add a backend entry and a rule referencing it. No code changes needed.

**Change model:**
```env
OPENROUTER_MODEL=anthropic/claude-sonnet-4-5
```
