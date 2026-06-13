# DeepAgent

LangGraph conversational agent with persistent memory, RAG, and a skills library. Backed by OpenRouter (any LLM) and Langfuse (observability). Two runtime modes: SQLite/FAISS for local dev, PostgreSQL/pgvector for production.

## Features

- **Long-term memory** — user-scoped facts persisted across sessions
- **Thread resumption** — pick up any prior conversation by thread ID
- **RAG** — semantic search over indexed documents (`.txt`, `.pdf`, directories)
- **Skills library** — index `SKILL.md` files; agent retrieves relevant skills at runtime
- **Dual backends** — dev (SQLite + FAISS, zero infra) / prod (PostgreSQL + pgvector)
- **Observability** — Langfuse and LangSmith tracing, both optional

## Quickstart

```bash
# 1. Install dependencies
uv sync

# 2. Configure environment
cp .env.example .env
# Set OPENROUTER_API_KEY in .env

# 3. (Production only) start PostgreSQL + pgvector
docker compose up -d

# 4. Run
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
python main.py --user <USER_ID>                       # start chat session
python main.py --user <USER_ID> --thread <THREAD_ID> # resume session
python -m rag.indexer <path>                          # index docs (dir, .txt, or .pdf)
python -m skills.loader                               # index all SKILL.md files
mypy .                                                # type check
docker compose up -d                                  # start PostgreSQL + pgvector (prod)
```

## Architecture

```
User input → agent node → LLM with tools → ToolNode → back to agent → ... → final response
```

The agent injects long-term user memories into the system prompt before each LLM call. Tools available to the LLM:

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
| `agent/graph.py` | Builds LangGraph state machine; wires nodes + routing |
| `agent/nodes.py` | Agent node logic; system prompt construction |
| `agent/state.py` | `AgentState` TypedDict with `messages` |
| `memory/store.py` | `save_memory` / `load_memories` — user-scoped facts |
| `memory/checkpointer.py` | Thread-level checkpoints (enables `--thread` resumption) |
| `rag/retriever.py` | `search_rag` / `search_skills`; lazy vector store loading |
| `rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding, indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes as "skills" collection |
| `config.py` | Reads `.env`; factory functions for LLM, embeddings, Langfuse |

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

**Change model:**
```env
OPENROUTER_MODEL=anthropic/claude-sonnet-4-5
```
