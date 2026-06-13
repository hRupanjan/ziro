# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                                    # install dependencies
python main.py --user <USER_ID>            # start chat session
python main.py --user <USER_ID> --thread <THREAD_ID>  # resume session
python -m rag.indexer <path>              # index docs (dir, .txt, or .pdf)
python -m skills.loader                   # index all SKILL.md files
mypy .                                    # type check
docker compose up -d                      # start PostgreSQL + pgvector (prod mode)
```

## Architecture

LangGraph agent with persistent memory, RAG, and a skills library. Two runtime modes selected by `DATABASE_URL` env var:

- **Dev** (no `DATABASE_URL`): `InMemoryStore` + `SqliteSaver` (`./data/checkpoints.db`), FAISS vector store
- **Prod** (`DATABASE_URL` set): `PostgresStore` + `PostgresSaver`, PGVector

### Agent Loop

```
User input → agent node → LLM with tools → ToolNode → back to agent → ... → final response
```

The agent node injects long-term user memories into the system prompt before each LLM call. Tools available to the LLM:

- `save_memory(content)` — persist a user fact to the store
- `search_rag(query)` — semantic search over indexed documents ("docs" collection)
- `search_skills(query)` — semantic search over SKILL.md files ("skills" collection)

### Key Modules

| Module | Role |
|--------|------|
| `agent/graph.py` | Builds the LangGraph state machine; wires nodes + conditional routing |
| `agent/nodes.py` | Agent node logic; system prompt construction; `save_memory` tool |
| `agent/state.py` | `AgentState` TypedDict with `messages` (uses `add_messages` reducer) |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped long-term facts |
| `memory/checkpointer.py` | Thread-level conversation checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag` / `search_skills` tools; lazy FAISS/PGVector loading with module-level cache |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding (HuggingFace `all-MiniLM-L6-v2`), indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes them as the "skills" collection |
| `config.py` | Reads `.env`; factory functions for LLM (OpenRouter), embeddings, Langfuse handler |

### Extending

- **Add documents**: drop files in a dir, run `python -m rag.indexer <dir>`
- **Add a skill**: create `skills/<name>/SKILL.md`, run `python -m skills.loader`
- **Change model**: set `OPENROUTER_MODEL` in `.env` (default: `google/gemini-2.5-flash-lite`)

## Environment Variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `OPENROUTER_API_KEY` | Yes | LLM access |
| `OPENROUTER_MODEL` | No | Model selection |
| `DATABASE_URL` | No | Enables production backends (PostgreSQL + pgvector) |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | No | Observability tracing |
| `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` | No | LangSmith tracing |

Copy `.env.example` → `.env` before running.
