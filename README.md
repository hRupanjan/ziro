# DeepAgent

LangGraph conversational agent with persistent memory, RAG, progressive tool loading, MCP support, skills library, configurable guardrails, and automatic context compaction. Backed by OpenRouter (any LLM) and Langfuse (observability). Two runtime modes: SQLite/FAISS for local dev, PostgreSQL/pgvector for production.

## Features

- **Multi-agent** — run as one of several named agents, each with its own persona, model, tools, MCP servers, guardrails, and compaction policy; per-agent on/off flags
- **Long-term memory** — user- and agent-scoped facts persisted across sessions
- **Thread resumption** — pick up any prior conversation by thread ID
- **Context compaction** — older turns are auto-folded into a running summary when a request nears the model's context window; recent turns kept verbatim; YAML-driven, model-aware budgeting
- **RAG** — semantic search over indexed documents (`.txt`, `.pdf`, directories)
- **Skills library** — index `SKILL.md` files; agent retrieves relevant skills and loads reference files on demand
- **Progressive tool loading** — tools are deferred by default; the LLM discovers and activates only what it needs via `search_tools` / `load_tools`
- **Subagents** — delegate a self-contained subtask to a child subagent in isolated context; subagents are single-file `*.agent.md` definitions (persona + scoped tools/skills) with inherited, never-widened permissions
- **Web fetch** — optional SSRF-guarded `web_fetch(url)` tool that returns cleaned, length-capped page text
- **Shell execution** — optional `run_shell` tool that runs real commands on the host or in a Docker sandbox; default-deny + human approval (F06/HITL), denylist backstop, timeout + process-tree kill, output caps, env scrubbing, and full audit
- **Local voice** — optional push-to-talk speech I/O (F11): faster-whisper STT + Piper TTS, fully on-device, no cloud key required (cloud STT/TTS also pluggable)
- **MCP support** — connect external MCP servers (stdio, SSE, streamable HTTP); their tools enter the same discovery surface
- **Guardrails** — configurable input/output guards (regex injection, ML classifier, PII, Llama Guard content safety); YAML-driven, no code changes to add rules
- **Agent persona** — configurable `soul_prompt`, `system_prompt`, and `fallback_messages` via the agent's `agent_config.yaml`
- **Resilient replies** — empty reasoning-only turns are re-prompted once, then served a non-blank fallback rather than a blank message
- **Thinking / reasoning** — optional extended reasoning via `OPENROUTER_REASONING_EFFORT`
- **Dual backends** — dev (SQLite + FAISS, zero infra) / prod (PostgreSQL + pgvector)
- **Observability** — Langfuse and LangSmith tracing, both optional

## Quickstart

```bash
# 1. Install dependencies
uv sync

# 2. (Optional) local guardrail backends — Presidio PII + Llama Guard content safety
uv sync --group guardrails-local

# 2b. (Optional) local voice — faster-whisper STT + Piper TTS (push-to-talk, no cloud key)
uv sync --group voice-local

# Download any local models for the groups installed above (spaCy, Llama Guard GGUF,
# default Piper voice) — only fetches what's missing and what the installed groups need.
python -m app.cli.startup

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
uv sync                                                              # install dependencies
uv sync --group guardrails-local                                     # + Presidio PII + Llama Guard backends
uv sync --group voice-local                                          # + faster-whisper STT + Piper TTS (local voice)
python -m app.cli.startup                                            # download spaCy + Llama Guard + default Piper voice if absent
python -m app.main --user <USER_ID>                                  # start chat session (interactive agent picker)
python -m app.main --user <USER_ID> --agent <AGENT_ID>              # start with a specific agent
python -m app.main --user <USER_ID> --voice                         # push-to-talk voice I/O (needs voice-local + voice_policy enabled)
python -m app.main --user <USER_ID> --thread <THREAD_ID>            # resume session
python -m app.cli.chat_once --user <USER_ID> --message <MSG>        # single-shot JSON output
python -m app.cli.chat_once --user <USER_ID> --agent <AGENT_ID> --message <MSG>  # single-shot, specific agent
python -m app.cli.manage_agents list                                 # list agents + per-agent on/off state
python -m app.cli.manage_agents add <AGENT_ID> --name NAME          # scaffold a new agent
python -m app.cli.manage_agents remove <AGENT_ID>                   # delete an agent
python -m app.cli.manage_agents enable <AGENT_ID>                   # turn a single agent ON
python -m app.cli.manage_agents disable <AGENT_ID>                  # turn a single agent OFF
python -m app.cli.manage_agents set-default <AGENT_ID>              # set the default agent
python -m app.cli.manage_agents set-model <AGENT_ID> <MODEL>        # set an agent's model (or 'none' to clear)
python -m app.cli.manage_agents add-subagent <AGENT_ID> --tools a,b --namespaces rag --skills x  # scaffold a single-file subagent
python -m app.cli.manage_agents remove-subagent <AGENT_ID>          # delete a subagent definition
python -m app.cli.run_scenarios                                      # replay scenario files in tmp/
python -m app.rag.indexer <path>                                     # index docs (dir, .txt, or .pdf)
python -m skills.loader                                              # index all SKILL.md files
python -m app.tools.indexer                                          # re-index tool descriptions
mypy .                                                               # type check
docker compose up -d                                                 # start PostgreSQL + pgvector (prod)
docker compose build pdf-sandbox                                     # build F10 sandbox image (deepagent-pdf:latest) for researcher_docker
```

### Visualize the graph

```bash
python -m app.cli.show_graph                          # ASCII to stdout (requires grandalf: uv sync --group dev)
python -m app.cli.show_graph --format mermaid         # Mermaid markdown to stdout
python -m app.cli.show_graph --format mermaid -o g.md # Mermaid to file
python -m app.cli.show_graph --format png -o g.png    # PNG (requires graphviz system package)
```

## Architecture

```
User input → [input_guard] → [compaction] → agent node → LLM with tools → DynamicToolNode → back to agent → ... → [output_guard] → final response
```

`input_guard`, `output_guard` (toggled by the agent's `guardrails_policy.yaml`), and `compaction` (toggled by `compaction_policy.yaml`) are conditional nodes. A blocked request returns a refusal message without reaching the LLM. The agent injects long-term user memories, the configured persona, and the running compaction summary into the system prompt before each LLM call. An empty reasoning-only reply is re-prompted once (`reprompt`), then replaced by a non-blank fallback (`reply_fallback`).

### Multi-Agent System

The agent can run as one of several named agents, each with its own persona, tool policy, MCP servers, and guardrails.

- **Per-agent folders** — each agent lives in `app/agents/<agent_id>/` and is self-contained, with its own `agent_config.yaml`, `tool_policy.yaml`, `mcp_servers.yaml`, `guardrails_policy.yaml`, `compaction_policy.yaml`, and `meta.yaml`. The shipped agents are `default` (life-coach persona), `researcher` (factual research aide with lighter guardrails; `run_shell` enabled in host mode), and `researcher_docker` (same persona with `run_shell` in Docker-sandbox mode).
- **Per-agent model** — `meta.yaml`'s `model` field sets the OpenRouter model for that agent. Omit it (or `model: null`) to use the `OPENROUTER_MODEL` env default.
- **Per-agent on/off** — `meta.yaml`'s `enabled` flag controls whether an agent is selectable. Toggle with `manage_agents enable|disable <id>`.
- **Manifest** — `app/agents/registry.yaml` records the default agent. If the default is disabled, the first enabled agent is used.
- **Memory isolation** — long-term memory is keyed per `(user_id, agent_id)`, so each agent keeps its own facts per user.

### Progressive Tool Loading

Tools are split into three tiers:

| Tier | Description |
|---|---|
| **Core tools** | Always bound to the LLM every turn (defined in `tool_policy.yaml` → `core_tools`) |
| **Meta-tools** | Always bound; provide the discovery surface (`search_tools`, `load_tools`, `list_tools`, `unload_tools`) |
| **Deferred tools** | Registered in the `ToolRegistry` but NOT bound until the LLM calls `load_tools([...])` |

Discovery loop: `search_tools("<keyword>")` → pick names → `load_tools([...])` → call the tool. Activated tools persist for the rest of the thread (up to `max_active`, LRU eviction after that).

### MCP Integration

External MCP servers are declared in the agent's `mcp_servers.yaml`. On startup, tool metadata is fetched from all enabled servers and registered into the `ToolRegistry` under their server name as namespace. MCP tools enter the same deferred-discovery surface as local tools — they are NOT bound to the LLM until activated via `load_tools`.

Supported transports: `stdio`, `sse`, `streamable_http`. Server failures are non-fatal; the rest of the registry is unaffected.

### Subagents

The parent can delegate a subtask to a **child subagent** via `spawn_subagent` (or `dispatch_subagents` for parallel fan-out). Each child is a fresh graph on a namespaced thread with its own persona, empty history, and a **restricted** toolset; only a compact result is folded back into the parent.

- **Single-file definitions** — subagents live in `app/agents/.subagents/<id>.agent.md`: YAML frontmatter (`name`, `description`, `enabled`, `model`, allowed `tools:`/`namespaces:`, scoped `skills:`, optional `soul`) plus a Markdown body that becomes the system prompt. The `.subagents/` dir is spawn-only — subagents never appear in the interactive picker. Shipped: `scout` (research) and `reflector` (reflection coach).
- **Permission inheritance** — a child's tool rights are the **intersection** of its declared surface and the parent's current rights; never wider. Namespace tokens (`rag`, `rag:*`) expand to the concrete tools available in the (possibly restricted) registry view.
- **Skill scoping** — a subagent's `skills:` allowlist restricts its `search_skills` / `load_skill_ref` to only those skills.
- **Runaway guards** — per-parent `subagent_policy.yaml` sets `enabled`, `allowed_children`/`denylist`, `max_depth` (default 1), `max_spawns_per_thread`, and parallelism limits; each child runs under a `recursion_limit`.

Scaffold one with `manage_agents add-subagent <id> --tools … --namespaces … --skills …`.

### Web Fetch

An optional `web_fetch(url)` deferred tool (namespace `webfetch`) fetches an http/https page and returns cleaned, length-capped text. Gated by the agent's `webfetch_policy.yaml` — when `enabled: false` the tool is never registered (invisible to discovery). An SSRF guard resolves the host and refuses loopback / private / link-local / reserved targets, re-checking the final URL after redirects.

### Shell Execution

An optional `run_shell(command, cwd?)` deferred tool (namespace `shell`) runs real shell commands — **on the host by default**, or inside a **Docker sandbox** via a config flip. The trust model is Claude-Code-like: a human approves what runs.

- **Default off & default-deny** — gated by the agent's `shell_policy.yaml` (`enabled: false` → never registered). Even when enabled, `shell:*` is dangerous-default-deny in the permission system (F06); an agent must explicitly `allow`-list `shell:run_shell` in its `permissions.yaml`. Recommended recipe = `allow` + `ask` (human approval on every call via HITL). `chat_once` auto-denies an `ask` interrupt (fail-closed), so single-shot runs never hang.
- **`ShellGate` backstop** — a non-removable hardened denylist (`rm -rf`, `sudo`, `dd`, `mkfs`, fork bombs, …) plus optional per-agent regex allow/deny and opt-in `confine` cwd containment.
- **Two executors** — `host` (`create_subprocess_shell`, real shell with pipelines) and `sandbox` (`create_subprocess_exec` with a pluggable `sandbox_launcher` template — Docker/WSL/nsjail). Both behind the same gate, audit, and tool body.
- **Always-on safety** — `timeout_s` with process-tree kill, output capped twice (at the source and at ingestion), and env scrubbing so secrets (`OPENROUTER_API_KEY`, `DATABASE_URL`, `LANGFUSE_*`) never reach the child.
- **Audit** — `pre_tool` / `post_tool` hooks log every invocation (intent + outcome, including blocked/timeout) to `data/audit/shell-audit.jsonl` (dev) or a `tool_audit` table (prod). See [`docs/audit-log.md`](docs/audit-log.md).

Two agents ship the opt-in: `researcher` (host mode; its persona bakes a map-reduce flow for summarizing large PDFs without overflowing context) and `researcher_docker` (`mode: sandbox`, launcher `docker run --rm --network none -v {workdir}:/work -w /work {image}`, image `deepagent-pdf:latest` — build with `docker compose build pdf-sandbox`).

### Local Voice

Optional push-to-talk speech I/O (F11): the turn is bracketed by STT (your speech → the user message) and TTS (the post-output-guard reply → audio). Default backends are **fully local** — faster-whisper for STT, Piper for TTS — so no cloud API key is needed (cloud STT/TTS over `httpx` are also pluggable per agent). Gated by the agent's `voice_policy.yaml` (`enabled: false` by default).

Setup is two commands:

```bash
uv sync --group voice-local   # faster-whisper STT + Piper TTS (+ sounddevice/PortAudio)
python -m app.cli.startup     # downloads the default Piper voice into data/voices/ (gitignored)
```

Then enable it in the agent's `app/agents/<id>/voice_policy.yaml`:

```yaml
enabled: true
tts_backend: local
tts_model: data/voices/en_US-amy-medium.onnx   # path to the downloaded .onnx (config .onnx.json resolved alongside)
```

Run with `python -m app.main --user <id> --voice`, or toggle `/voice on` in the TUI (Ctrl+R to start/stop recording). Piper voices come from the Rhasspy catalog (`<lang>-<name>-<quality>`); download others with `python -m piper.download_voices <voice-id> --download-dir data/voices` and point `tts_model` at the new `.onnx`. The `researcher` agent ships voice-enabled.

### Context Compaction

Each agent has a `compaction_policy.yaml`. When a turn's request exceeds `trigger_pct` of the model's *usable input budget* (window minus reserved output and schema headroom), the `compaction` node folds older messages into a **running summary** (injected into the system prompt) and drops them from live history via `RemoveMessage` — shrinking both the in-flight request and the persisted checkpoint. The `keep_recent_min` most-recent messages are always kept verbatim, and the split is chosen to never orphan a `ToolMessage` from its parent call.

Budget math is model-aware: `app/core/model_specs.py` reads the OpenRouter `/models` catalog once per process for each model's `context_length`, `max_completion_tokens`, and `supported_parameters`, so the trigger, the reserved-output carve-out, and the `max_tokens` sent to the LLM stay consistent. Strategy is `hybrid` (summarize the dropped span via a clean tool-free LLM) or `trim` (drop only). Setting `enabled: false` restores un-compacted behavior exactly. A separate `max_tool_message_tokens` / `max_tool_message_pct` cap bounds a single oversized `ToolMessage` at ingestion. See [`docs/chat-compression.md`](docs/chat-compression.md).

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
| `spawn_subagent(agent_id, task)` | Deferred | Delegate a self-contained subtask to a child subagent in isolated context; returns one concise result |
| `dispatch_subagents(tasks)` | Deferred | Parallel fan-out (gated by `enable_parallel`); one result block per child |
| `get_subagent_transcript(run_id)` | Deferred | Pull a past child run's full transcript on demand (capped) |
| `web_fetch(url)` | Deferred | Fetch an http/https page, return cleaned text; SSRF-guarded; gated by `webfetch_policy.yaml` |
| `run_shell(command, cwd?)` | Deferred | Run a shell command on the host or a sandbox container; default-deny + HITL, denylist/timeout/output-cap/env-scrub; gated by `shell_policy.yaml` |
| *deferred tools* | Deferred | Any tool registered in the registry (local or MCP) |

### Runtime Modes

| Mode | Trigger | Store | Checkpointer | Vector |
|---|---|---|---|---|
| Dev | No `DATABASE_URL` | `SqliteStore` (`./data/memories.db`) | `AsyncSqliteSaver` (`./data/checkpoints.db`) | FAISS |
| Prod | `DATABASE_URL` set | `PostgresStore` | `AsyncPostgresSaver` | pgvector |

### Key Modules

| Module | Role |
|---|---|
| `app/graph/graph.py` | Builds LangGraph state machine; wires nodes + routing (including guardrail nodes) |
| `app/graph/nodes.py` | `make_agent_node()`, `make_dynamic_tool_node()`, `make_memory_tools()` |
| `app/graph/state.py` | `AgentState` TypedDict — `messages`, `guardrail_*`, `active_tools` (+`ReplaceActiveTools` for LRU), `running_summary`, `last_compaction_index`; `extract_text()` for reasoning-block content |
| `app/core/config.py` | Reads `.env`; LLM factories `get_llm()` / `get_agent_llm()` / `get_summary_llm()` (OpenRouter, model-aware `max_tokens`), embeddings, Langfuse handler; `load_*` for agent/tool/mcp/compaction configs |
| `app/core/agent_profiles.py` | `AgentProfile` — resolves per-agent config files + model; `select_profile()`, `list_agent_profiles()`, `all_agent_profiles()`, `get_agent_profile()`; subagent resolution (`SUBAGENTS_DIR`, `*_subagent_profile(s)`) |
| `app/core/agent_md.py` | Parses single-file `*.agent.md` subagent definitions (frontmatter + Markdown body) |
| `app/core/model_specs.py` | OpenRouter `/models` catalog cache: `context_length`, `max_completion_tokens`, `supported_parameters`; `supports_parameter()` gating |
| `app/core/paths.py` | `PROJECT_ROOT` + resolved dirs (`AGENTS_DIR`, `DATA_DIR`, `SKILLS_DIR`) anchored to the repo root |
| `app/compaction/` | `node.py` (`make_compaction_node`, `pick_split`), `window.py` (budget/trigger math), `summarizer.py`, `tokenizer.py`, `models.py` (`CompactionConfig` / `CompactionResult`) |
| `app/memory/store.py` | `save_memory` / `load_memories` — user-scoped long-term facts |
| `app/memory/checkpointer.py` | Thread-level checkpoints (enables `--thread` resumption) |
| `app/rag/retriever.py` | `search_rag`, `search_skills`, `load_skill_ref` tools; lazy FAISS/PGVector loading with module-level cache |
| `app/rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding (HuggingFace `all-MiniLM-L6-v2`), indexing |
| `app/tools/registry.py` | `ToolRegistry` — unified source of truth for all tools; semantic + keyword search; `ToolDescriptor`; `expand()` (namespace tokens → tools); `view()` restricted facade |
| `app/tools/meta_tools.py` | `search_tools`, `load_tools`, `list_tools`, `unload_tools` — the progressive-loading discovery surface |
| `app/tools/bootstrap.py` | `build_local_registry()` / `ingest_mcp_tools()` — startup wiring of local + MCP tools |
| `app/tools/mcp_client.py` | Connects to MCP servers from agent `mcp_servers.yaml`; fetches + allowlist-filters tools |
| `app/tools/indexer.py` | CLI to re-index tool descriptions into the `tools` vector-store collection |
| `app/guardrails/models.py` | Pydantic models: `PolicyConfig`, `PolicyRule`, `GuardrailDecision`, backend configs |
| `app/guardrails/backends.py` | `RegexInjectionRunnable`, `LocalClassifierRunnable`, `PresidioRunnable`, `LlamaGuardRunnable`, `LLMGuardrailRunnable`; `make_backend()` factory |
| `app/guardrails/evaluator.py` | `GuardrailEvaluator` — groups rules by backend, runs backends concurrently |
| `app/guardrails/nodes.py` | `make_input_guard_node()` / `make_output_guard_node()` LangGraph node factories |
| `app/guardrails/policy_loader.py` | `load_policies()` — reads an agent's `guardrails_policy.yaml` |
| `app/cli/chat_once.py` | Single-shot invocation; outputs one JSON line (for programmatic / LLM-driven use) |
| `app/cli/run_scenarios.py` | Replay scenario JSON files through the agent; writes side-by-side transcripts |
| `app/cli/manage_agents.py` | Scaffold, list, enable/disable, and configure agents |
| `app/cli/show_graph.py` | Visualize the LangGraph state machine (ASCII, Mermaid, PNG) |
| `app/subagents/` | `models.py` (`SpawnPolicy` etc.), `orchestrator.py` (`SpawnContext`, graph cache, rights intersection, skill-scope threading), `tool.py` (`make_subagent_tools`) |
| `app/webfetch/` | `models.py` (`WebFetchConfig`), `tool.py` (`web_fetch`, SSRF guard, HTML→text); gated by `webfetch_policy.yaml` |
| `app/tools/shell.py` + `shell_models.py` | F10 shell: `ShellGate`, host + sandbox executors, `make_shell_tool`, output caps, process-tree kill; `ShellConfig`/`GateDecision` |
| `app/tools/shell_audit.py` | F10 audit hooks (`log_intent`/`log_outcome`) → `data/audit/shell-audit.jsonl` / `tool_audit` table |
| `docker/pdf-sandbox/Dockerfile` | F10 sandbox image (`python:3.12-slim` + pypdf + reportlab); built via the `pdf-sandbox` compose service |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes them as the "skills" collection |
| `app/agents/<id>/agent_config.yaml` | Per-agent `system_prompt`, `soul_prompt`, `fallback_messages` |
| `app/agents/<id>/tool_policy.yaml` | Per-agent `core_tools`, `search_k`, `max_active`, `denylist` |
| `app/agents/<id>/mcp_servers.yaml` | Per-agent MCP server declarations (transport, command/url, allowlist, enabled flag) |
| `app/agents/<id>/guardrails_policy.yaml` | Per-agent named backends pool + input/output rules |
| `app/agents/<id>/compaction_policy.yaml` | Per-agent compaction policy (`enabled`, trigger/target band, retention, summarizer) |
| `app/agents/<id>/subagent_policy.yaml` | Per-parent spawn policy (`enabled`, `allowed_children`/`denylist`, `max_depth`, spawn/parallel caps) |
| `app/agents/<id>/webfetch_policy.yaml` | Per-agent web-fetch policy (`enabled` master flag, SSRF/scheme/host controls, content cap) |
| `app/agents/<id>/shell_policy.yaml` | Per-agent shell policy (`enabled`, `mode` host/sandbox, denylist/allowlist, timeout, output cap, env passthrough, sandbox launcher/image) |
| `app/agents/<id>/permissions.yaml` | Per-agent F06 tool-permission policy (allow/deny/ask globs; `shell:*` default-deny) |
| `app/agents/<id>/hooks.yaml` | Per-agent lifecycle hooks (e.g. `*run_shell` audit pre/post_tool entries) |
| `app/agents/<id>/meta.yaml` | Agent `name`, `description`, `enabled`, `model` |
| `app/agents/.subagents/<id>.agent.md` | Single-file subagent definition (frontmatter persona/tools/skills + Markdown system prompt) |
| `app/agents/registry.yaml` | Records the default agent id |

### Guardrails

Policies are declared in the agent's `guardrails_policy.yaml`. Each rule references a named backend from the `backends:` pool. Multiple backends run concurrently; first block in declaration order wins. Rules support `refusal_templates` lists for randomized refusals.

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
python -m app.rag.indexer ./my-docs/
```

**Add a skill:**
```bash
mkdir -p skills/my-skill/references
# create skills/my-skill/SKILL.md
# (optional) add reference files to skills/my-skill/references/
python -m skills.loader
```

**Add an agent:**
```bash
python -m app.cli.manage_agents add my-agent --name "My Agent"
# Edit app/agents/my-agent/agent_config.yaml, tool_policy.yaml, etc.
```

**Add a subagent:**
```bash
python -m app.cli.manage_agents add-subagent my-scout --tools rag:search_rag --namespaces rag --skills deep-research
# Edit app/agents/.subagents/my-scout.agent.md (frontmatter tools/namespaces/skills + persona body)
```

**Add an MCP server:** add an entry to the agent's `app/agents/<id>/mcp_servers.yaml`, restart the agent.

**Add a guardrail rule:** edit the agent's `app/agents/<id>/guardrails_policy.yaml` — add a backend entry and a rule referencing it. No code changes needed.

**Change default model:**
```env
OPENROUTER_MODEL=anthropic/claude-sonnet-4-5
```

**Change model for a specific agent:**
```bash
python -m app.cli.manage_agents set-model <AGENT_ID> anthropic/claude-sonnet-4-5
```

**Enable reasoning:**
```env
OPENROUTER_REASONING_EFFORT=medium
```

**Configure agent persona:** edit `app/agents/<id>/agent_config.yaml` (`system_prompt`, `soul_prompt`, `fallback_messages`).
