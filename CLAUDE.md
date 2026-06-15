# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                                    # install dependencies
uv sync --group guardrails-local           # + Presidio PII + Llama Guard backends
python main.py --user <USER_ID>            # start chat session
python main.py --user <USER_ID> --thread <THREAD_ID>  # resume session
python -m rag.indexer <path>              # index docs (dir, .txt, or .pdf)
python -m skills.loader                   # index all SKILL.md files
mypy .                                    # type check
docker compose up -d                      # start PostgreSQL + pgvector (prod mode)
```

## Architecture

LangGraph agent with persistent memory, RAG, skills library, and guardrails. Two runtime modes selected by `DATABASE_URL` env var:

- **Dev** (no `DATABASE_URL`): `InMemoryStore` + `SqliteSaver` (`./data/checkpoints.db`), FAISS vector store
- **Prod** (`DATABASE_URL` set): `PostgresStore` + `PostgresSaver`, PGVector

### Agent Loop

```
User input → input_guard → agent node → LLM with tools → ToolNode → back to agent → ... → output_guard → final response
```

`input_guard` and `output_guard` nodes are conditional: enabled/disabled via `guardrails_policy.yaml`. If a guardrail blocks, the graph routes to `END` with a refusal message and no LLM call.

The agent node injects long-term user memories into the system prompt before each LLM call. Tools available to the LLM:

- `save_memory(content)` — persist a user fact to the store
- `search_rag(query)` — semantic search over indexed documents ("docs" collection)
- `search_skills(query)` — semantic search over SKILL.md files ("skills" collection)

### Key Modules

| Module | Role |
|--------|------|
| `agent/graph.py` | Builds the LangGraph state machine; wires nodes + conditional routing (including guardrail nodes) |
| `agent/nodes.py` | Agent node logic; system prompt construction; `save_memory` tool |
| `agent/state.py` | `AgentState` TypedDict — `messages`, `guardrail_blocked`, `guardrail_reason`, `guardrail_category` |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped long-term facts |
| `memory/checkpointer.py` | Thread-level conversation checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag` / `search_skills` tools; lazy FAISS/PGVector loading with module-level cache |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding (HuggingFace `all-MiniLM-L6-v2`), indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes them as the "skills" collection |
| `config.py` | Reads `.env`; factory functions for LLM (OpenRouter), embeddings, Langfuse handler |
| `guardrails/models.py` | Pydantic models: `PolicyConfig`, `PolicyRule`, `GuardrailDecision`, backend config classes |
| `guardrails/backends.py` | Backend runnables: `LocalClassifierRunnable`, `PresidioRunnable`, `LlamaGuardRunnable`, `LLMGuardrailRunnable`; `make_backend()` factory |
| `guardrails/evaluator.py` | `GuardrailEvaluator` — groups rules by backend, runs backends concurrently |
| `guardrails/nodes.py` | `make_input_guard_node()` / `make_output_guard_node()` — LangGraph node factories |
| `guardrails/policy_loader.py` | `load_policies()` — reads `guardrails_policy.yaml` into `PolicyConfig` |
| `guardrails_policy.yaml` | Named backends pool + input/output rules; edit to add/disable guardrail checks |

### Guardrails

Guardrails evaluate every user input and agent output against configurable policies defined in `guardrails_policy.yaml`.

**Backend types:**

| Type | Backend | Notes |
|------|---------|-------|
| `local_classifier` | HuggingFace text-classification (default: `protectai/deberta-v3-base-prompt-injection`) | Prompt injection detection |
| `presidio` | Microsoft Presidio Analyzer | PII detection; requires `guardrails-local` group + `python -m spacy download en_core_web_lg` |
| `llama_guard` | Llama Guard 3 1B GGUF via llama-cpp-python | Content safety; requires `guardrails-local` group + GGUF download |
| `openai` | Any OpenAI-compatible API (OpenRouter, Ollama, etc.) | LLM-based policy evaluation |

**Llama Guard GGUF setup:**
```bash
huggingface-cli download meta-llama/Llama-Guard-3-1B-GGUF \
  --include "Llama-Guard-3-1B.Q4_K_M.gguf" --local-dir ./models
```

Rules reference backends by name (keys in the `backends:` pool). Multiple backends run concurrently; first block in declaration order wins.

### Extending

- **Add documents**: drop files in a dir, run `python -m rag.indexer <dir>`
- **Add a skill**: create `skills/<name>/SKILL.md`, run `python -m skills.loader`
- **Change model**: set `OPENROUTER_MODEL` in `.env` (default: `google/gemini-2.5-flash-lite`)
- **Add a guardrail rule**: add a backend entry + rule to `guardrails_policy.yaml`; no code changes needed

## Environment Variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `OPENROUTER_API_KEY` | Yes | LLM access |
| `OPENROUTER_MODEL` | No | Model selection |
| `DATABASE_URL` | No | Enables production backends (PostgreSQL + pgvector) |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Observability tracing |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

Copy `.env.example` → `.env` before running.
