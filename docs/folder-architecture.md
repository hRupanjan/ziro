# Folder Architecture

Target repository layout and the rationale behind it. The migration is automated
by `migrate_to_app.sh` (run it from the repo root in a normal shell).

## Target layout

```
ziro/                      # repo root
├── app/                        # ALL Python source — one importable package
│   ├── __init__.py
│   ├── main.py             # interactive entry point  (python -m app.main)
│   ├── core/                   # cross-cutting foundation, no domain logic
│   │   ├── config.py           # env vars, LLM/embeddings factories, YAML loaders
│   │   ├── paths.py            # PROJECT_ROOT + resolved dirs (agents, data, skills…)
│   │   └── agent_profiles.py   # AgentProfile discovery + selection
│   ├── graph/                  # LangGraph state machine (graph, nodes, state)
│   ├── guardrails/             # backends, evaluator, models, nodes, policy_loader
│   ├── memory/                 # checkpointer + long-term store
│   ├── rag/                    # indexer + retriever
│   ├── tools/                  # registry, bootstrap, meta_tools, mcp_client, indexer
│   ├── cli/                    # thin entry points only
│       ├── chat_once.py        # single-shot JSON
│       ├── manage_agents.py    # agent CRUD / enable / set-model / set-default
│       ├── run_scenarios.py
│       ├── show_graph.py
│       ├── startup.py          # model downloads
│       └── guard_check.py      # was test_guardrails.py (validation harness)
│   └── agents/                 # bundled per-agent config (registry.yaml + <id>/)
│       ├── registry.yaml       # default agent id
│       ├── default/            # meta + agent_config + tool_policy + mcp_servers + guardrails
│       └── researcher/
│
├── skills/                     # skill CONTENT (read by path, not imported)
│   ├── deep-research/
│   └── four-blocks-reflection/
│
├── data/                       # runtime state — gitignored (sqlite dbs, FAISS)
├── models/                     # downloaded weights — gitignored
├── tests/                      # mirrors app/ package layout
├── docs/                        # design notes / planning
├── .vscode/
├── pyproject.toml  uv.lock  .python-version
├── .env  .env.example  docker-compose.yml
└── .gitignore  README.md  CLAUDE.md
```

## Monorepo layout (current)

The layout above describes the original flat-to-`app/` migration. Since then the
engine has moved again, into a `uv` workspace: `packages/ziro-core` (import
package `ziro`, its own `pyproject.toml` + wheel — agents, skills-adjacent
flavours, and all domain packages `core/graph/guardrails/memory/rag/tools/…`
live there now) while the root `app/` keeps only the **frontends** — `main.py`,
`tui/`, `commands/`, `onboarding/` (minus four state-file modules that moved to
`ziro/state/`), `cli/` (minus the `runner.py` shim that moved to
`ziro/runtime/runner.py`) — pending a phase-4 move to a `ziro-tui` package. A
meta-path alias finder in `app/__init__.py` redirects every `app.<moved>`
import (any depth) to the identical `ziro.<moved>` module object, so existing
`app.*` imports — including hooks.yaml dotted paths written before this
migration (e.g. `app.tools.shell_audit:log_intent`) and any user-authored
project/agent config — keep resolving unchanged. New code imports `ziro.*`
directly; the shipped agents' `hooks.yaml` files were rewritten to
`ziro.tools.shell_audit.*` / `ziro.hooks.guards.*` as part of that same pass.
`python -m app.<moved>` no longer runs `__main__` blocks through the alias, so
`python -m app.rag.indexer` / `python -m app.tools.indexer` became
`python -m ziro.rag.indexer` / `python -m ziro.tools.indexer`.

## Principles

The top-level split is **code vs. config vs. content vs. runtime state**. `app/` is
everything Python and importable (including the per-agent config bundled under
`app/agents/`);
`skills/` is markdown content the RAG layer reads by path; `data/` and `models/`
are generated/downloaded artifacts that are gitignored. This makes ignore rules,
packaging, and "what is safe to delete" trivial to reason about.

Inside `app/`, **`core/`** holds what everything else depends on (config, path
resolution, agent profiles) and itself depends on nothing domain-specific, so the
dependency direction is one-way: `cli → graph/guardrails/memory/rag/tools → core`.
The **domain packages** stay as they are — already cohesive. **`cli/`** isolates the
runnable entry points, which stay thin (parse args, wire components, call in).

`core/paths.py` anchors all filesystem locations to the repo root via
`Path(__file__).resolve().parents[2]`, so the app runs correctly regardless of the
current working directory — replacing relative literals like `Path("config/agents")` / `app/agents`
and `./data`.

## Running

```
python -m app.main --user <id> --agent <agent>
python -m app.cli.chat_once --user <id> --agent <agent> --message "<msg>"
python -m app.cli.manage_agents list
python -m app.rag.indexer <path>
python -m app.tools.indexer
python -m skills.loader            # skills/ stays at the repo root
```

Optionally declare `console_scripts` in `pyproject.toml`
(`ziro = "app.main:main"`, …) to run `ziro --user X --agent default`.

## Import namespaces after migration

| Old | New |
|-----|-----|
| `config` | `app.core.config` |
| `agent_profiles` | `app.core.agent_profiles` |
| `graph.*` | `app.graph.*` |
| `guardrails.*` | `app.guardrails.*` |
| `memory.*` | `app.memory.*` |
| `rag.*` | `app.rag.*` |
| `tools.*` | `app.tools.*` |

## Follow-ups (not done by the script)

- `pyproject.toml`: add `[project.scripts]` console entry points; confirm package
  discovery points at `app` if you `pip install -e .`.
- `memory/` and `rag/`: adopt `app.core.paths.DATA_DIR` / `SKILLS_DIR` to drop the
  remaining `./data` and `./skills` relative literals.
- `.bat` files / README: update `python main.py …` → `python -m app.main …`.
