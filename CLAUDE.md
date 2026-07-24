# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                                    # install dependencies (incl. local guardrail backends)
uv sync --group voice-local                # + faster-whisper STT + Piper TTS (optional F11 local voice)
ziro                                       # first run: in-TUI setup wizard (API key) → user/thread/agent pickers → chat
ziro setup                                 # re-run the setup wizard (prefilled)
ziro upgrade                               # pip-upgrade the installed ziro dist from its release index (ZIRO_PYPI_HOST, default test.pypi.org)
python -m app.main --user <USER_ID>            # start chat session (Textual TUI on a TTY; rich REPL otherwise)
python -m app.main --user <USER_ID> --agent <AGENT_ID>    # start with a specific agent
python -m app.main --user <USER_ID> --flavour <FLAVOUR_ID>  # start scoped to a flavour (chat|research|safe)
python -m app.main --user <USER_ID> --thread <THREAD_ID>  # resume session
python -m app.main --user <USER_ID> --no-tui              # force the plain rich REPL (F12)
python -m app.main --user <USER_ID> --voice               # push-to-talk voice I/O (F11; needs voice_policy.yaml enabled)
python -m app.main --user <USER_ID> -p "<MSG>"            # F12 headless: one turn → reply text, exit
python -m app.main --user <USER_ID> -p "<MSG>" --json     # F12 headless: chat_once JSON line (bare -p reads stdin)
python -m app.cli.chat_once --user <USER_ID> --message <MSG>  # single-shot JSON output
python -m app.cli.chat_once --user <USER_ID> --agent <AGENT_ID> --message <MSG>  # single-shot, specific agent
python -m app.cli.chat_once --user <USER_ID> --agent <AGENT_ID> --message <MSG> --submit  # F13: enqueue a background job (worker queue)
python -m app.cli.chat_once --user <USER_ID> --status <JOB_ID|all>  # F13: poll a background job / list jobs
python -m app.cli.manage_agents list               # list agents + per-agent on/off state
python -m app.cli.manage_agents add <AGENT_ID> --name NAME  # scaffold a new agent (seeded from the default agent)
python -m app.cli.manage_agents remove <AGENT_ID>  # delete an agent
python -m app.cli.manage_agents enable <AGENT_ID>  # turn a single agent ON
python -m app.cli.manage_agents disable <AGENT_ID> # turn a single agent OFF
python -m app.cli.manage_agents set-default <AGENT_ID>  # set the default agent
python -m app.cli.manage_agents set-model <AGENT_ID> <MODEL>  # set an agent's model (or 'none' to clear)
python -m app.cli.manage_agents add-subagent <AGENT_ID> --tools a,b --namespaces rag,memory --skills x,y  # scaffold a single-file subagent (.subagents/<id>.agent.md)
python -m app.cli.manage_agents remove-subagent <AGENT_ID>  # delete a subagent definition
ziro plugin list                           # Track J: list installed plugins
ziro plugin install <git-url|path|market:plugin> [ref] [--yes|--safe]  # install (consent-gated; --yes trusts, --safe inert)
ziro plugin {update|remove|enable|disable|info} <id>  # manage an installed plugin
ziro plugin marketplace {add <name> <src>|list|remove <name>|search <query>}  # F35 marketplace registry
python -m app.cli.run_scenarios            # replay scenario files in tmp/
python -m ziro.rag.indexer <path>         # index docs (dir, .txt, or .pdf)
python -m skills.loader                   # index all SKILL.md files (skills/ stays at repo root)
python -m ziro.tools.indexer              # re-index tool descriptions
python -m app.cli.startup                 # download embeddings + spaCy + Llama Guard models if absent (F24: pre-cache so launches go HF-offline)
python -m app.cli.show_graph              # visualize the graph (ASCII; --format mermaid|png)
python -m app.tui.demo                    # scripted TUI demo (torch-free fake runner, UI peek); textual serve "python -m app.tui.demo" for a live browser demo
mypy .                                    # type check
pytest tests/test_*_snapshots.py --snapshot-update  # regenerate SVG snapshot baselines after a UI change — RUN ON LINUX (see UI snapshots note); auto-skipped off Linux
docker compose up -d                      # start PostgreSQL + pgvector (prod mode)
docker compose up -d searxng              # optional SearXNG backend for web_search (researchers can use provider: searxng)
docker compose build pdf-sandbox          # build the F10 sandbox image (ziro-pdf:latest) for researcher_docker
```

## Architecture

**Two workspaces in one repo** — Python and JS/TS are managed independently and
never import each other. `pyproject.toml` + `uv.lock` own the Python side
(`[tool.uv.workspace] members = ["packages/*"]`); `pnpm-workspace.yaml` +
`turbo.json` + the root `package.json` own the JS side (`apps/*`,
`packages/*` — pnpm skips any directory without a `package.json`, so
`packages/ziro-core` is invisible to it). Adding a JS app means a new
`apps/<name>/package.json`; nothing about the Python layout changes.

```
apps/docs/          # @ziro/docs — the Mintlify documentation site (docs.ziro-agent.com)
apps/web/           # @ziro/web — the Next.js landing site (ziro-agent.com)
packages/ziro-core/ # the Python engine (uv workspace member)
app/                # the Python frontends
```

**The install scripts live in `apps/web/public/`**, and that is the only copy in
the repo. They are served at `https://ziro-agent.com/install.{sh,ps1}` with a
forced `text/plain` content type (`apps/web/next.config.ts`), which is what
makes `curl -fsSL … | bash` work. They are NOT in `apps/docs`: Mintlify serves
only an allowlist of extensions (images, `.json`, `.yaml`, `.css`, `.js`,
fonts; `.txt`/`.pdf` are Enterprise) and `.sh` is not on it. They are not in
`scripts/` either, because only what the web app publishes is reachable by URL.

Root scripts: `pnpm dev` / `pnpm build` / `pnpm check` fan out through turbo;
`pnpm docs` runs the docs site alone. The docs app's own tasks are `mint dev`
(preview on :3000), `mint validate` (strict build check), and
`mint broken-links`. Docs live at `apps/docs/` and are configured by
`apps/docs/docs.json`, which **owns the sidebar** — a page not listed in its
`navigation` does not appear. Brand assets are committed under
`apps/docs/logo/` and `apps/docs/images/{svg,png,animated}/`.

**Python monorepo layout** — the engine lives in `packages/ziro-core` (import package
`ziro`; a `uv.workspace` member with its own `pyproject.toml`/wheel); the root
project (`app/`) holds the frontends — `main.py`, `tui/`, `commands/`,
`onboarding/` (minus four state-file modules), `cli/` (minus the `runner.py`
shim) — and stays there until phase 4 moves them to a `ziro-tui` package. A
meta-path alias finder in `app/__init__.py` redirects every `app.<moved>`
import (any depth) to the identical `ziro.<moved>` module object — one
identity, no double execution — so existing `app.*` imports (user configs,
hooks.yaml dotted paths written before this migration, back-compat scripts)
keep working unchanged. New code should import `ziro.*` directly; `python -m
app.<moved>` no longer executes `__main__` blocks through the alias (`-m`
needs the real module), which is why the indexer commands above are spelled
`python -m ziro.rag.indexer` / `python -m ziro.tools.indexer`.

Phase 3 (`create_agent`) has shipped: `ziro.create_agent(...)` builds a
code-first agent from pluggable objects (`LLMAdapter`, `GuardrailBackend`s,
`BaseTool`s, `BaseStore`, `BaseCheckpointSaver`, policy configs) via the frozen
`AgentSpec` tree (`ziro/spec.py`); `SpecProfile`
(`ziro/profiles/spec_profile.py`) adapts a spec to the `AgentProfile` duck-type
the engine consumes, and `ziro.profiles.load(<agent-id-or-path>)` parses a YAML
agent into an `AgentSpec` (loader-equivalence tested against the shipped
agents). The old `Ziro` class is a deprecated alias for the spec-driven
`Agent`; `user` may now bind at chat time (`agent.chat("hi", user="alice")`).
Spec-driven agents never read project config layers (spec fields or library
defaults only) and run outside flavours.

LangGraph agent with persistent memory, RAG, progressive tool loading, MCP support, skills library, guardrails, and automatic context compaction. Two runtime modes selected by `DATABASE_URL` env var:

- **Dev** (no `DATABASE_URL`): `SqliteStore` (`./data/memories.db`) + `AsyncSqliteSaver` (`./data/checkpoints.db`), FAISS vector store
- **Prod** (`DATABASE_URL` set): `PostgresStore` + `AsyncPostgresSaver`, PGVector

### Agent Loop

```
User input → [input_guard] → [compaction] → agent node → LLM with tools → DynamicToolNode → back to agent
                                                  │                                              ↑
                                                  ├─ empty reply → reprompt ─────────────────────┘
                                                  ├─ empty reply (persists) → reply_fallback
                                                  └─ done → [output_guard] → final response
```

`input_guard`, `output_guard`, and `compaction` are conditional nodes: the guards toggle via `guardrails_policy.yaml`, compaction via `compaction_policy.yaml`. If a guardrail blocks, the graph routes to `END` with a refusal message and no LLM call.

The agent node injects long-term user memories, the configured persona (`agent_config.yaml`), and the running compaction summary into the system prompt before each LLM call.

**Empty-reply recovery** (`graph.py`): a reasoning-only turn that yields no text and no tool calls is re-prompted once (`reprompt` node, `MAX_EMPTY_REPROMPTS`); if it persists, a non-blank `reply_fallback` message is served instead of a blank reply.

### Multi-Agent System

The agent can run as one of several named agents, each with its own persona, tool policy, MCP servers, and guardrails. Plug-and-play is **per agent**: every agent has its own on/off flag, so individual agents can be turned on or off independently — there is no global single-vs-multi toggle.

- **Per-agent folders** — each agent lives in `app/agents/<agent_id>/` and is self-contained, carrying its own `agent_config.yaml`, `tool_policy.yaml`, `mcp_servers.yaml`, `guardrails_policy.yaml`, `compaction_policy.yaml`, plus `meta.yaml` (`name`, `description`, `enabled`, `model`). There are no agent config files in the project root anymore; if an agent omits a file the loader degrades to built-in defaults. The shipped agents are `default` (the autonomous **Generalist**; `web_search` + `fs_write` are core), `life_coach` (the Four-Blocks coaching persona), `researcher` (a factual research aide with lighter guardrails; shell + web on, host mode), `researcher_docker` (same persona with `run_shell` in Docker-sandbox mode — a doc/example agent, not for routine use), the **engineering**-flavour team `product_manager` / `architect` (read-only roles: `permissions.yaml` denies `fs_write:*` + `shell:*`) and `coder` (full autonomous build surface: shell + writes, no per-call HITL), and the **research**-flavour team `analyst` (quantitative, autonomous host shell) and `writer` (synthesis; shell denied, writes allowed). The autonomous shell/write agents (`coder`/`analyst`/`researcher`) are hardened rather than HITL-gated — see "Autonomous-agent security posture" below. Files resolve most-specific-first across `<project>/.ziro/agents/<id>/` → `~/.ziro/agents/<id>/` → the bundled package, so an installed ziro is configured/overridden under `~/.ziro/agents/<id>/` without editing the package.
- **Per-agent model** — `meta.yaml`'s `model` field sets the OpenRouter model id for that agent; it flows through `AgentProfile.model` into `get_llm(model)` at startup. Omit it (or set `model: null`) to use the `OPENROUTER_MODEL` env default. Change it with `python manage_agents.py set-model <id> <model>` (or `set-model <id> none` to clear).
- **Per-agent on/off** — `meta.yaml`'s `enabled` flag controls whether an agent is selectable. A disabled agent is hidden from the picker and rejected if requested by `--agent`. Toggle with `python manage_agents.py enable|disable <id>`.
- **Manifest** — `app/agents/registry.yaml` holds only `default` (the agent used when none is named). If the default agent is disabled, the first enabled agent is used.
- **`AgentProfile`** (`app/core/agent_profiles.py`) — resolves the five config files for a chosen agent (with per-file root fallback) and exposes `load_agent_config()` / `load_tool_policy()` / `load_mcp_config()` / `load_policies()` / `load_compaction_config()`. It also carries the per-agent `model`. `select_profile()` decides which agent runs (CLI `--agent`, interactive picker, or manifest default) and enforces the enabled flag; `list_agent_profiles()` (enabled only) / `all_agent_profiles()` (incl. disabled) / `get_agent_profile()` enumerate and look up agents.
- **Wiring** — `build_graph(..., profile=...)` reads tool policy and guardrails from the profile and passes it to `make_agent_node`, which loads that agent's persona. `main.py` and `chat_once.py` resolve a profile, thread its `agent_id` through `RunnableConfig["configurable"]`, and load MCP servers from the profile.
- **Memory isolation** — long-term memory is keyed `("memory", user_id, agent_id)`, so each agent keeps its own facts per user. `agent_id` flows through the runnable config to both `load_memories` and the `save_memory` tool.
- **Management** — `manage_agents.py` lists agents with their on/off state, scaffolds new ones (`add` seeds config files from the default agent, or `--template <id>`; `--no-copy` for meta-only), removes them, toggles individual agents (`enable`/`disable <id>`), and sets the default. It also scaffolds/removes single-file subagents (`add-subagent`/`remove-subagent`, writing `.subagents/<id>.agent.md`) and lists them in a separate spawn-only section.

### Progressive Tool Loading

Tools are split into three tiers:

- **Core tools** — always bound to the LLM every turn (defined in `tool_policy.yaml` → `core_tools`)
- **Meta-tools** — always bound; provide the discovery surface (`search_tools`, `load_tools`, `list_tools`, `unload_tools`)
- **Deferred tools** — registered in the `ToolRegistry` but NOT bound until the LLM calls `load_tools([...])`

Discovery loop: `search_tools("<keyword>")` → pick names → `load_tools([...])` → call the tool. Activated tools persist for the rest of the thread (up to `max_active`, LRU eviction after that). `active_tools` is tracked in `AgentState`.

### MCP Integration

External MCP servers declared in `mcp_servers.yaml` are loaded at startup. Their tools are registered under the server name as namespace and enter the same deferred-discovery surface. Transports: `stdio`, `sse`, `streamable_http`. Server failures are non-fatal.

### Context Compaction

Automatic conversation compaction keeps a turn's request under a configurable fraction of the model's context window (`app/compaction/`, gated by `compaction_policy.yaml` `enabled`). The `compaction` node runs once per turn at a clean turn boundary (between `input_guard` and `agent`); if the whole request (system + running summary + bound tool schemas + messages) exceeds `trigger_pct` of the *usable input budget*, it picks an orphan-safe split, folds the dropped span into a **running summary**, and emits `RemoveMessage` for the dropped IDs — shrinking both the in-flight request and the persisted checkpoint. Recent messages (`keep_recent_min`) are always kept verbatim.

- **Budget math is model-aware** — `app/llm/providers/openrouter/catalog.py` (formerly `app/core/model_specs.py` → `app/llm/openrouter_catalog.py`) fetches the OpenRouter `/models` catalog once per process (`context_length`, `max_completion_tokens`, `supported_parameters`, plus a parsed `provider` field for `list_model_ids(provider=...)` / `list_providers()` filtering) so triggers, the output reservation, and the `max_tokens` sent to the LLM all stay honest per model. Any catalog miss falls back to `default_context_window`.
- **Strategy** — `hybrid` (summarize dropped span via a clean tool-free summary LLM) or `trim` (drop only). The summary rides in the system prompt via `AgentState.running_summary`, so it survives trimming and `--thread` resume.
- **Tool-output cap** — `max_tool_message_tokens` / `max_tool_message_pct` cap a single `ToolMessage` at ingestion (`_cap_tool_text` in `nodes.py`); this applies even when the master compaction flag is off.
- See `docs/chat-compression.md` for the design rationale.

### Fast Startup & Model Warmup (F24)

The embedding model (`all-MiniLM-L6-v2`) load (~20s cold, mostly HF Hub network
checks + `sentence_transformers` import) is kept **off the startup critical path**.
Principle: **"defer, don't degrade"** — the UI may appear before the model is ready,
but no consumer ever returns a degraded result; it *waits* for the real model.

- **HF offline bootstrap** — `app/_hf_bootstrap.py` (called first from `app/__init__.py`,
  before any `huggingface_hub` import, whose offline flag is frozen at import) sets
  `HF_HUB_OFFLINE` **only when the embeddings model is already cached** (filesystem
  check) or when `ZIRO_EMBEDDINGS_OFFLINE=1` forces it — removing ~9s of Hub
  metadata checks (9242ms→447ms construct). A fresh machine stays online and
  downloads once; `python -m app.cli.startup` (`ensure_embeddings`) pre-caches it.
- **`EmbeddingsProvider`** (`app/core/embeddings.py`) — process-wide singleton owning
  the model with states `cold`/`warming`/`ready`/`failed`. Warmed on a daemon thread
  at launch (`runner._rebuild` / `ChatSession.rebuild_for_agent`). `get_embeddings()`
  delegates to `provider.get()`, which **blocks-until-ready** (re-entrant-safe for the
  index task), so every existing caller still gets a fully-loaded model — a
  warmup-time caller waits, never gets a stub.
- **Defer, don't degrade** — `registry.search` waits while `WARMING` then uses the
  semantic index; the memory store opens with a lazy-embed proxy (`_LazyEmbeddings`)
  so `get_store()` never blocks; `build_graph` schedules the tool-description index on
  the warm thread (`_schedule_tool_index`). The keyword/substring fallbacks fire
  **only** on permanent `FAILED`, never during warmup.
- **Disk-cached catalog** — the OpenRouter catalog's `_catalog()` (`app/llm/providers/openrouter/catalog.py`) reads `data/model_catalog.json`
  (TTL 24h) before any network fetch, taking the OpenRouter `/models` call off the
  path; a miss stays conservative (permissive gating), never wrong sizing.
- See `docs/planning/24-fast-startup.md`. (MCP connect backgrounding is F25.)

### LLM Adapter & Provider Registry

`app/llm/` decouples the graph from any single provider via a clean registry: the
top level holds only cross-provider infrastructure, and everything
provider-specific lives in a self-contained folder under `app/llm/providers/<name>/`
so a new native provider is drop-in (a new folder + one registry line).
`openrouter`, `anthropic`, and `openai` all ship live today (`stub=False`);
unknown providers fail fast rather than silently falling back. On top of the
built-ins, **dynamic custom providers** (any OpenAI-/Anthropic-compatible
endpoint) register themselves at import from `~/.ziro/custom_providers.json`
(see Custom Providers below).

- **`app/llm/adapter.py`** — the `LLMAdapter` ABC wrapping a LangChain `Runnable`:
  `invoke`/`ainvoke`/`stream`/`astream`, `bind_tools(tools) -> LLMAdapter` (a new
  immutable instance, never mutates in place), `model` property, `context_window()`
  / `max_output_tokens()` / `supports(parameter)`, and classmethod `build(*, model,
  connection, params, retry_cfg=None)` — the normalized construction contract (a
  resolved `Connection` + `GenParams`, not raw kwargs).
- **`app/llm/models.py`** — the normalized contracts every provider fills in:
  `Connection`, `GenParams`, the `ConnectionResolver` + `CapabilitySource`
  protocols, and `ProviderSpec(name, adapter_loader, capabilities, connection,
  stub=False)`. **`adapter_loader` is a lazy thunk** (`Callable[[], type[LLMAdapter]]`),
  not the class — so constructing/reading a `ProviderSpec` (hence every capability
  lookup through the facade) never imports the adapter's heavy provider SDK
  (`langchain_openai` → torch). Only `build_adapter` calls the loader.
- **`app/llm/registry.py`** — the ONE central place: `_PROVIDERS: dict[str,
  ProviderSpec]` (`openrouter`, `anthropic`, and `openai` registered,
  `stub=False`; `register_custom_providers(_PROVIDERS)` runs at the bottom to
  fold in any `~/.ziro/custom_providers.json` labels),
  `get_provider()` (unknown →
  `ValueError`, no silent fallback), and `build_adapter(provider, *, model,
  max_tokens=None, reasoning_effort=None, temperature=None, retry_cfg=None)` — it
  resolves the connection from the provider's own `ConnectionResolver`, builds
  `GenParams`, and calls `adapter_loader().build(...)`. **Reading the registry /
  capabilities is torch-free; only building an adapter loads the provider SDK** —
  so the graph build (compaction budget) and the first-run wizard's live model
  list stay off the ~5.7s torch path. **Adding a provider = a new folder + one line
  here.** Provider is selected per agent via `meta.yaml`'s `provider:` field
  (`AgentProfile.provider`, default `None` → `openrouter`).
- **`app/llm/capabilities.py`** — the provider-neutral capability facade
  (`list_models` + `get_context_length` / `get_max_completion_tokens` /
  `supports_parameter(model, parameter, …)` / `supports_multimodal`, each with a
  trailing `provider=None`) that compaction + attachments + the TUI model pickers
  call instead of importing a provider module. `provider=None` → default
  (`openrouter`) → byte-identical. **Live source of truth:** each provider's
  `CapabilitySource` reads from that provider's own authoritative source (OpenRouter
  `/models`, Anthropic `/v1/models`, …), TTL-cached, so new models/capabilities
  propagate automatically — a static value is a documented last resort only for a
  datum a provider's API doesn't expose.
- **Per-provider folders (self-contained)** — everything provider-specific lives in
  `app/llm/providers/<name>/`: `adapter.py`, `catalog.py`, `connection.py`, and
  `__init__.py` (the `PROVIDER` descriptor). The top `app/llm/` level holds only the
  cross-provider infrastructure above (`adapter`/`models`/`registry`/`capabilities`)
  — no provider-named modules. The shipped live provider is **`openrouter`**:
  `catalog.py` is the low-level `/models` client (`ModelSpec`, disk-cached fetch,
  `get_context_length`/`get_max_completion_tokens`/`supports_parameter`/
  `supports_multimodal`/`list_model_ids`/`list_providers`; `ModelSpec` carries a
  `provider` field parsed from the id vendor prefix) **plus** the
  `OpenRouterCapabilities`/`CAPABILITIES` `CapabilitySource` over it; `adapter.py`
  (`OpenrouterAdapter`) owns the OpenRouter kwargs-gating (`max_completion_tokens`,
  `reasoning` via `extra_body`, gated by `supports_parameter`); `connection.py`
  (`OpenRouterConnection`) reads `OPENROUTER_*` / `get_api_key()` at call time.
- **`app/llm/providers/anthropic/`** — a **live, registered provider** (`stub=False`
  in `_PROVIDERS`); `adapter.py` (`AnthropicAdapter`) wraps
  `langchain_anthropic.ChatAnthropic` (`max_tokens` forced — Anthropic requires it —
  and reasoning effort maps to `thinking`); `catalog.py` fetches the live
  `/v1/models` list with a documented fallback for context/max-output (capabilities
  Anthropic's API doesn't expose). Selectable per agent via `meta.yaml`'s
  `provider:` field or the global default provider.
- **`app/llm/providers/openai/`** — a **live, registered provider** (`stub=False`);
  `adapter.py` (`OpenAIAdapter`) wraps `langchain_openai.ChatOpenAI`, forwarding
  `base_url`/`headers` from the resolved `Connection` when set (so a custom
  openai-compatible endpoint reuses it); `catalog.py` fetches `/v1/models`;
  `connection.py` reads `OPENAI_*`. The anthropic adapter likewise forwards
  `base_url`/`headers` when set, so both native adapters double as the engines
  behind custom providers.
- **Custom providers (`ziro/llm/custom.py`)** — user-defined labels in
  `~/.ziro/custom_providers.json`, each `{style: openai|anthropic, base_url,
  headers, models}`. `register_custom_providers(_PROVIDERS)` (called at the
  bottom of `registry.py`) mints one `ProviderSpec` per label, reusing the
  native adapter named by `style` pointed at the label's `base_url` — so a
  custom label is a first-class provider through the same
  `available_providers()`/`get_provider()`/`provider:` surface.
  `CustomCapabilities` fetches the endpoint's live `/models` (openai-style) or
  `/v1/models` (anthropic-style), disk-cached 24h under
  `custom_<label>_model_catalog.json`, falling back to the typed `models` list
  when unreachable; other capabilities stay permissive (the user's own endpoint
  decides). Tolerant by design: a missing/malformed file, a bad entry, or a
  label colliding with a built-in (`openrouter`/`anthropic`/`openai`) is
  skipped, never fatal. `save_custom_provider` / `commit_custom_provider`
  (single-place validation, raises `ValueError` with an inline-display message
  on bad input) persist the file and the `<LABEL>_API_KEY` via `env_store`
  (`provider_env(label)` resolves a dynamic label's env-var names); the wizard's
  **add-custom-provider** flow (`WizardScreen` + console `_wizard_console`) are
  the two entry points. `env_store`'s `default_provider`/`resolve_api_key`
  recognize registered custom labels, so a custom provider can be the global
  default.
- **`app/core/config.py`** stays a thin wrapper — `get_llm()` / `get_agent_llm()` /
  `get_summary_llm()` / `get_reflection_llm()` keep their signatures, resolve
  env-fallback precedence, thread `profile.load_retry_config()` + `profile.provider`,
  then delegate to `app.llm.registry.build_adapter(...)` (returning an
  `OpenrouterAdapter`). It no longer passes connection kwargs;
  `OPENROUTER_BASE_URL`/`OPENROUTER_HEADERS`/`get_api_key()` stay defined there but
  are consumed only by `OpenRouterConnection`.
- **Global default provider** — `ZIRO_LLM_PROVIDER` (default `openrouter`) is the
  provider an agent without a pinned `meta.yaml provider:` falls back to.
  `config.get_default_provider()` / `get_default_model(provider)` /
  `provider_api_key(provider)` resolve it, and each provider's key/model env names
  (`OPENROUTER_API_KEY`/`ANTHROPIC_API_KEY`, `OPENROUTER_MODEL`/`ANTHROPIC_MODEL`)
  live in `env_store.PROVIDER_ENV` — the config-free single source the wizard and
  config both read. Cross-provider knobs are `ZIRO_*`
  (`ZIRO_REASONING_EFFORT`/`ZIRO_MAX_RETRIES`/`ZIRO_RETRY_BASE_DELAY`), each with an
  `OPENROUTER_*` back-compat fallback. An unknown `ZIRO_LLM_PROVIDER` degrades to
  `openrouter` (never crashes). The provider-first wizard (`WizardScreen` +
  `SettingsScreen` provider row) and the console `_wizard_console` both configure it.
- **Provider↔model coupling** — provider and model resolve as ONE coupled pair,
  never independent axes (which caused a provider-switch 404). An explicit model
  choice wins and carries its provider (`capabilities.provider_of_model` — a
  `/`→openrouter, `claude-*`→anthropic heuristic backstop); otherwise
  provider-first: the provider decides and the model follows the agent pin only
  when compatible, else the provider default (`config.compatible_model`, shared
  by `get_agent_llm` + `TurnRunner`). In the TUI (the `TurnRunner` path), a
  `/model` or `/settings` provider switch made in a thread overrides the agent's
  pinned model, persists to `threads.json`
  (`threads_index.set_thread_llm`/`thread_llm`), and is restored on resume; the
  rich-REPL `ChatSession` is not yet provider-aware (deferred). `/model` lists
  the *active* provider's catalog. See
  `docs/superpowers/specs/2026-07-08-provider-model-coupling-design.md`.
- See `docs/superpowers/specs/2026-07-02-llm-adapter-design.md`,
  `docs/superpowers/specs/2026-07-03-catalog-provider-filter-design.md`, and
  `docs/superpowers/specs/2026-07-07-llm-provider-registry-design.md`.
- See `docs/superpowers/specs/2026-07-02-llm-adapter-design.md` and
  `docs/superpowers/specs/2026-07-03-catalog-provider-filter-design.md`.

### Instant Usable TUI (F26)

`python -m app.main` paints the Textual shell in **~1.6s** (was ~10-11s) and it is
**usable immediately** — input box, transcript, footer — while the engine builds on
the background thread. The build itself is now **torch-free** (`build_ready` in ~5s,
was ~10-22s); torch (~5.7s) loads on the background *warm* thread (embeddings) /
first guarded turn, not in the build path. Nothing is removed: any turn typed before
the engine is ready is **queued** and runs, in order, once it is.

- **Torch-free shell** — `import app.main` and `import app.tui.app` stay torch-free
  (subprocess tests guard it): the graph-stack imports moved into the REPL `chat()`
  (lazy) and into `app/tui/app.py`'s `TYPE_CHECKING` / `_register_commands`. The
  no-`--agent` picker resolves on the main thread (torch-free); `TurnRunner` builds on
  the bg thread.
- **Late-bound runner** — `_launch_tui` constructs `ZiroTUI(runner=None)` and
  starts `app.run()` immediately; the bg build hands over the engine via
  `app.call_from_thread(app.attach_runner, runner)` (or `boot_failed` on error).
- **Input queue** — `on_input_submitted` queues engine-bound input while `_build_ready`
  is False (`/quit` works via `_try_local_command`); `_tick_startup` flips
  `_build_ready` from `startup_status()["build_ready"]` and drains the queue in order.
  The footer shows `● starting…` → `warming model` → `connecting MCP` → clear.
- **Torch-free build** — `app/main.py:_defer_transformers()` temporarily blocks the
  `transformers` import while the bg thread imports the graph stack, so
  langchain_core skips its eager GPT-2-tokenizer import (the app counts tokens with
  tiktoken). `app/guardrails/backends.py` imports `transformers.pipeline` lazily
  (`_load_pipeline`). So `build_graph` is torch-free; torch loads on the warm thread.
  Also: `_silence_console_logging` must not import `transformers` (it's gated on
  `"transformers" in sys.modules`) or it would block the paint.
- See `docs/planning/26-instant-usable-tui.md`.

### First-Run Onboarding & Session Pickers (F28)

`ziro` (bare) walks a first-run setup wizard, then user/thread/agent pickers,
before handing off to the normal chat loop — as full-screen Textual `Screen`s
that paint on the same instant shell as F26 (the engine build starts only once
the flow hands back the resolved `(user, agent, thread)` trio). `ziro setup`
re-opens the wizard even when a key is already configured (re-key, switch
model/theme, …).

- **`app/onboarding/`** — torch-free and **config-free**: nothing here may
  import `app.core.config` (it freezes env vars into module constants at
  import; the wizard must be able to run before that happens — `AgentProfile`'s
  `load_*` accessors are all function-local imports for the same reason).
  `env_store.py` (layered `.env` read/write + `load_env_layers()`), `users.py`
  (MRU users registry), `threads_index.py` (per-workspace thread metadata +
  one-time checkpoint backfill), `flow.py` (`FlowState` + `compute_steps()` —
  the pure decision function both renderers drive), `prompts.py` (console
  renderer for the REPL / no-Textual path), `validate.py`
  (`check_openrouter_key`).
- **`app/tui/screens/`** — `wizard.py` (`WizardScreen`: key → model → theme →
  advanced sections; Esc skips an optional section; Ctrl+A skips the rest once
  the key is saved; `SettingsScreen`: theme + other settings, live-swappable via
  `/settings`) and `pickers.py` (`UserPickerScreen` / `ThreadPickerScreen`
  / `AgentPickerScreen` — same centered-box `OptionList` family, reused by both
  the launch flow and the in-chat `/user` / `/thread` / `/agent` commands).
- **Three state files** — `~/.ziro/.env` (API key, model, Langfuse,
  `DATABASE_URL`), `~/.ziro/users.json` (MRU users + `last_user`),
  `<DATA_DIR>/threads.json` (per-workspace thread metadata: user, agent, title,
  timestamps — checkpoints remain the source of truth for content).
- **Launch flow order** — `build_initial_state()` gathers flags + env +
  registry cheaply; `compute_steps()` then yields the remaining steps:
  `wizard` (missing key, or `setup_forced`) → `user` (no `--user` / no last
  user) → `thread` (only if that user has any) → `agent` (only when starting a
  new thread and ≥2 agents are enabled). Both renderers — Textual screens
  (`_launch_tui`) and console prompts (`run_flow_console`) — drive the
  identical loop, so they can never disagree on *what* is asked, only *how*.
- **Headless contracts unchanged** — `-p`/`--json` and `chat_once` never run
  the wizard or pickers: they resolve `--user` or `last_user()` and fail fast
  to stderr (pointing at `ziro` / `ziro setup`) when no user or no
  `OPENROUTER_API_KEY` is configured.
- **In-chat commands** — `/settings` (TUI: pushes `SettingsScreen`; REPL:
  numbered section prompts over `input()`) edits API key / model / Langfuse /
  database and persists changes, queuing a live rebind only for the section
  actually changed (live rebind skipped on a mere look). `/user [id]` lists/switches
  users (TUI: `UserPickerScreen`); switching creates a fresh thread with separate
  memories. `/thread [n|id|new]` (aliases `threads`, `resume`) lists this user's
  threads, resumes by index or id, or starts fresh with `new` (absorbs the old
  `/clear`); indexed resume rebuilds the agent first if the thread belongs to
  a different one. The in-chat picker offers a **"+ New thread"** row (the
  launch picker always did); Esc there cancels rather than starting one, and
  an empty thread list skips the picker altogether with a one-line hint
  pointing at `/new` instead of opening a menu with nothing but that row in
  it. `ThreadPickerScreen`'s `allow_new` (show the row) and `esc_starts_new`
  (what Esc means) are separate flags because the two contexts genuinely
  disagree — `esc_starts_new` defaults to `allow_new` ("Esc does what the row
  does, unless overridden"; a bare bool default would let `allow_new=False` +
  `esc_starts_new=True` dismiss `NEW` for a row that was never offered), and
  the in-chat call site overrides it to `False` so Esc always keeps the
  current thread. **`/new`** (Ctrl+N in the TUI) is the dedicated spelling of
  `/thread new`; every entry point — `/new`, Ctrl+N, `/thread new`, and the
  picker's "+ New thread" row — funnels through the single
  `ZiroTUI.action_new_thread()` → `_start_new_thread()` path and produces
  identical output (`_switch_worker` is the sole announcer:
  `"Started a fresh thread  (<thread-id>)"`). **AI thread titles** — after a thread's first interactive turn,
  a background LLM call (via `app/core/thread_titles.py`) generates a short name
  ("Product Launch Planning"-style); truncated-first-message is the permanent
  fallback (`title_source` fallback→llm in `<DATA_DIR>/threads.json`); headless
  turns don't generate titles. **Thread deletion** — threads are permanently
  deletable (index entry + checkpointed conversation, never memory) from the
  in-chat `/threads` picker (Del key, confirm modal), the launch-time thread
  picker, and the REPL `/thread delete <n|id>` (alias `rm`); deleting the
  current thread starts a fresh one (`app/memory/checkpointer.py::delete_thread`,
  `ChatSession.delete_thread`/`TurnRunner.delete_thread`).
- **Instant popups, deferred mutations** — `/settings`, `/thread`/`/threads`/
  `/resume`, `/user`, and `/voice` open their popup instantly over the chat even
  mid-turn (`SAFE_WHILE_BUSY_COMMANDS` in `app/commands/builtins.py`), while any
  mutation the popup commits (thread/user switch, key/model rebind, voice
  install-and-enable) defers via `ZiroTUI._deferred_actions`/`_defer_or_run` and
  applies at the next turn-end boundary instead of racing the running turn.
- See `docs/superpowers/specs/2026-07-04-first-run-onboarding-design.md`.

### Flavours (top-level)

A **flavour** is a top-level container selected once at launch — before user/
agent/thread — that scopes which agents are visible, which threads exist, and
one shared long-term memory, and overlays a common policy baseline onto its
member agents. Bundled flavours: `chat` (`agents: [default, life_coach]`,
everyday copilot), `engineering` (`agents: [product_manager, architect,
coder]`, default `product_manager`; a software team sharing one memory —
web on for all, writes/shell only for the coder), `research` (`agents:
[researcher, researcher_docker, analyst, writer]`, default `researcher`,
lighter guardrails + web/shell on), `safe` (`agents: [default]`, guardrails
forced on). Selecting/switching a flavour is **scope-only** — it never writes
a policy file (contrast with `ziro init --flavour`, below). A flavour's
per-agent `policies:` overlay can narrow a member (e.g. `engineering`
disables `web_search`/`web_fetch` for the `coder`, `research` for the
`analyst` — see the security posture note).

- **`app/core/flavour_runtime.py`** — the process-level active flavour:
  `set_active_flavour(manifest | None)` / `active_flavour()`. Fixed per
  session (a process-global, like the active-theme singleton). Config-free,
  torch-free. `flavour_overrides(agent_id, filename)` merges a flavour's
  `shared_policies[filename]` with its per-agent `policies["<agent>/<file>"]`
  (per-agent wins on a clash) and is consumed by `AgentProfile.load_shell_config`
  / `load_voice_config` / `load_webfetch_config` / `load_policies` (guardrails)
  — each accepts an `overrides: dict | None` merged onto the parsed YAML
  **before** the config object is built. No active flavour ⇒ `overrides={}` ⇒
  byte-identical to pre-flavour behavior.
- **Agent scoping** — `list_agent_profiles(flavour=)` / `flavour_agents(name)`
  filter the selectable set to a named flavour's `agents`; the agent picker
  (TUI `AgentPickerScreen`, console `_agent_console`, the in-chat `/agent`
  no-arg list) and `select_profile` all read the *active* flavour so an
  out-of-flavour agent is never offered. `_flavour_safe_agent_id()`
  (`app/cli/runner.py`, shared by `TurnRunner`, `ChatSession`, and the F13
  `WorkerPool`) is the defense-in-depth backstop: an explicit `--agent`/
  `job.agent_id` outside the active flavour is corrected to the flavour's
  `default_agent` rather than running under its policy overlay.
- **Launch flow** — `Step.FLAVOUR` sits between `USER` and `THREAD`
  (`app/onboarding/flow.py`), shown only when unresolved and ≥2 flavours are
  configured (skip-when-trivial, like every other step). `apply_flavour_choice`
  sets `state.flavour`, activates it (`flavour_runtime`), and refreshes both
  `agent_count` and `thread_count` to that flavour's own tallies.
  `build_initial_state(..., flavour_flag=)` resolves `--flavour` >
  `users.last_flavour(user)` > unresolved (picker shown). `finalize()` returns
  the `(user, flavour, agent, thread)` quartet both renderers hand to the
  engine build. `FlavourPickerScreen` (TUI) and `_flavour_console` (REPL)
  mirror the agent picker/prompt exactly.
- **Engine wiring** — `TurnRunner`/`ChatSession` take a `flavour: str | None`
  param, activate it at build (`_activate_flavour`), and carry it as
  `configurable["flavour"]` in every `RunnableConfig` they build. `--flavour`
  is accepted by `main.py` and `chat_once.py`; headless resolution mirrors the
  interactive one (flag > `last_flavour` > unresolved) without ever prompting.
- **Memory scoping** — `app/graph/nodes.py`'s `load_memories` call and the
  `save_memory` tool key on `cfg.get("flavour") or cfg.get("agent_id", ...)` —
  every agent in a flavour shares one memory store
  (`("memory", user_id, flavour)`), so switching agents inside a flavour never
  loses or cross-contaminates memory. A config with no flavour (subagents,
  legacy callers) falls back to `agent_id`, unchanged from before flavours
  existed. This **supersedes** the earlier N2 sticky-memory mechanism
  (`owner_agent`/`memory_scope`, since removed) — flavour keying makes it
  unnecessary: the sticky-thread *behavior* (an in-place `/agent` switch keeps
  the same thread/history) is unchanged, only the memory-key plumbing under it
  changed.
- **Thread scoping** — `<DATA_DIR>/threads.json` entries carry a `flavour`
  field (`threads_index.record_turn(..., flavour=)`, written on every turn,
  even `None`); `threads_for(user, flavour=None)` filters by it when given.
  Every thread picker (launch flow, in-chat `/thread`/`/threads`, `/thread
  delete`, the console prompt) and `compute_steps`' thread-count gate pass the
  active flavour through, so a `research`-flavour thread is invisible while
  chatting in `chat`.
- **Safe fresh start** — `threads_index._migrate_legacy_index()` (run from
  `backfill_if_missing`) detects a pre-flavour-core `threads.json` (any entry
  genuinely missing the `flavour` key) and renames it to
  `threads.json.pre-flavour.bak` — an atomic rename, never a delete — so the
  flavour-scoped index starts clean. One-time and idempotent: once the `.bak`
  exists, later calls are a no-op regardless of what the live index looks like.
- **No in-chat flavour switch** — a flavour is chosen **once at launch** (the
  `--flavour` flag, `Step.FLAVOUR`, `FlavourPickerScreen` in the launch flow)
  and is **not switchable mid-chat**: there is deliberately no `/flavour`
  command. `flavour` is listed in `RETIRED_COMMANDS`
  (`app/commands/registry.py`), so typing `/flavour` in the REPL or TUI prints a
  one-line redirect hint ("a flavour is chosen once at launch") rather than
  rebuilding the session. To move to a different flavour, relaunch (or use the
  in-chat `/agent`/`/thread`/`/user` switches within the current flavour). This
  is why there is no `rebuild_for_flavour` on `ChatSession`/`TurnRunner` and
  `flavour` is absent from `SAFE_WHILE_BUSY_COMMANDS`.
- **Known limitation** — `ziro init --flavour` (`app/cli/init.py`, F22's
  separate bake-into-a-project tool) only writes a flavour's per-agent
  `policies` into the scaffolded project; it does **not** apply
  `shared_policies`. The scope-only runtime overlay (`flavour_runtime`) above
  is the primary, fully-supported path for a flavour's shared policy baseline
  — `ziro init --flavour` remains a convenience seed, not a full bake.
- See `docs/superpowers/specs/2026-07-05-flavour-core-design.md` and
  `docs/superpowers/plans/2026-07-05-flavour-core.md` (phases A: the flavour
  object + runtime overlay; B: selecting a flavour; C: scoping + fresh start).
  Note: the design docs describe a `/flavour` in-chat switch command that has
  since been **removed** — a flavour is launch-only (see above).

**Shared persona.** A flavour is a **folder**, `app/flavours/<name>/`
(`flavour.yaml` + an optional sibling `persona.md`) — mirroring
`app/agents/<id>/`. `all_flavours()` walks the subdirectories of the flavours
root (a subdir counts as a flavour when it contains `flavour.yaml`; name falls
back to the folder name); `load_flavour()` reads `persona.md` (utf-8,
stripped) into `FlavourManifest.persona` when present, degrading to `""` —
never raising — on a missing file or a bad encoding. When a flavour's
`persona.md` is non-empty, it becomes the **dominant voice** for every member
agent: `app/graph/nodes.py`'s `compose_soul(agent_soul, flavour,
has_flavour_ctx)` leads with `flavour.persona` and folds the agent's own
`soul_prompt` in as a subordinate `"Your role in this <flavour> workspace:
<soul>"` note (omitted when the agent has no soul of its own) — Composition B:
persona leads, agent soul narrows the role. This applies **only on top-level
turns** (`make_agent_node` gates on `cfg.get("flavour")`, which top-level
`RunnableConfig`s carry and subagent child configs never do — `scout`/
`reflector` keep their own specialized souls unconditionally). No active
flavour, or a flavour with no `persona.md` → `compose_soul` returns the
agent's own soul unchanged, byte-identical to pre-persona behavior. Four
personas ship: `chat` (warm, concise, everyday), `engineering` (a shared
software-team voice for PM/architect/coder), `research` (rigorous, cites
sources, separates fact from inference), `safe` (measured, privacy-first,
flags uncertainty). See
`docs/superpowers/specs/2026-07-05-flavour-persona-design.md` and
`docs/superpowers/plans/2026-07-05-flavour-persona.md`.

### Reactive TUI State + UI Peek

The TUI's session state was refactored from scattered imperative `widget.update_*()`
calls into a single reactive store — a **refactor of `app/tui/app.py`/`widgets.py`
in place**, not a new architecture; no `AgentState`/graph change (explicitly
out of scope per the design doc).

- **`UIStore`** (`app/tui/store.py`) — a single non-visual (`display=False`)
  `Static` mounted on the App, holding all session state as `textual.reactive`
  fields: identity (`agent_name`/`agent_id`/`model`/`thread`/`effort`), lifecycle
  (`busy`/`turn_active`/`build_ready`/`startup`), content (`todos`/`active_tools`/
  `used_tokens`), chrome (`theme`). It is the single source of truth the old
  scattered-state design lacked.
- **`app/tui/messages.py`** — the only vocabulary allowed to mutate the store:
  `SessionSwitched`, `BusyChanged`, `StartupTicked`, `StateChanged`,
  `UsageChanged`, `ThemeChanged` (`textual.message.Message` subclasses). The
  App's `on_<message>` handlers fold each into `self.store`; widgets bind via
  `_bind_store(store)` → `self.watch(store, field, cb, init=False)` and never
  mutate the store directly.
- **UI snapshots are Linux-only** — the Textual SVG render is platform-specific
  (font-metric rounding + the Rich `terminal-<id>` content hash differ across
  OSes), so a baseline generated on Windows/macOS fails the byte-compare on the
  Linux CI runner (and vice-versa). The committed baselines are **Linux**
  artifacts; the `_snapshots_linux_only` autouse fixture (`tests/conftest.py`)
  **skips every `snap_compare` test off Linux** so a Windows/macOS dev run is
  clean, while CI (Linux) still runs them. **Regenerate on Linux (or WSL):**
  `pytest tests/test_*_snapshots.py --snapshot-update`. (Related fragility:
  `test_launch_sync::test_real_launch_json_is_in_sync` compares the shipped
  `.vscode/launch.json` against the **live** agent folders incl. the
  `~/.ziro/agents` home layer, so regenerate `launch.json` with an empty
  `ZIRO_HOME` — `ZIRO_HOME=<empty> python -m app.cli.launch_sync` — to match CI's
  clean-home order, or it will drift on a dev box that has home-layer agents.)
- **UI peek** — SVG snapshot regression tests (`pytest-textual-snapshot`,
  `tests/test_tui_snapshots.py` + `tests/test_onboarding_snapshots.py`, baselines
  in `tests/__snapshots__/`; update via
  `pytest tests/test_*_snapshots.py --snapshot-update` **on Linux**) plus a live-browser
  demo: `app/tui/demo.py`'s `ScriptedRunner` (a torch-free fake `TurnRunner`
  scripting canned tokens/todos/active_tools/usage) + `build_demo_app()`.
  `python -m app.tui.demo` runs it locally; `textual serve "python -m
  app.tui.demo"` serves it in a browser (for Playwright/manual peek);
  `--real` lazy-imports the real engine. See `docs/tui-peek.md` and
  `docs/superpowers/specs/2026-06-30-reactive-tui-design.md`.
- **Active plugins sidebar** — `SidePane` gained an "Active plugins" section
  (todos / active tools / active plugins), fed by `UIStore.active_plugins` +
  the `PluginsChanged` message; `ZiroTUI._refresh_plugin_sidebar()` posts it on
  engine attach, thread switch, and plugin toggle (see thread-scoped plugins
  above).

### Live Turn Streaming (TUI)

The TUI streams a turn as it happens instead of showing a static
`Agent working…` loader then dumping the whole reply. `app/tui/turn_stream.py`'s
`TurnStream` (pure, per-turn) translates the runner's raw `token`/`state` astream
events into high-level display events — reasoning/answer deltas (filtered to the
`"agent"` node) and `tool_start`/`tool_end` (from diffing `values["messages"]`).
`app/tui/app.py::_on_event` dispatches them: reasoning + answer stream into the
mutable `LiveTurn` widget (`app/tui/widgets.py`), while finished spans commit into
the append-only `TranscriptLog` at each boundary — reasoning collapses to a
`⏿ thought for Ns` line, tool calls render inline as `⏺ name(args)` / `⎿ preview`
(persist), and the final answer commits as Markdown. `_finalize_turn` reconciles
with the authoritative `res.reply` so a guardrail block / non-streaming / empty
turn is never blank. TUI-only; the REPL + headless paths (`on_event=None`) are
unchanged. See `docs/superpowers/specs/2026-07-05-live-turn-streaming-design.md`.

### Tools available to the LLM

| Tool | Tier | Purpose |
|---|---|---|
| `search_rag(query)` | Core | Semantic search over indexed documents ("docs" collection) |
| `search_skills(query)` | Core | Semantic search over SKILL.md files ("skills" collection); returns available references |
| `load_skill_ref(skill_name, filename)` | Core | Load a specific reference/script file from a skill directory on demand |
| `save_memory(content, scope?, name?, description?)` | Core | Persist a fact to long-term store; `scope="user"` (default) hits the personal store, `scope="project"` writes a file to this project's memory dir (layer 0) |
| `load_project_memory(name)` | Core | Load the full body of a project-memory fact by name (names come from the injected project-memory index) |
| `write_todos(todos)` | Core (`tasks`) | F08: rewrite the turn's todo list; returns a `Command` (state merge); renders in the TUI side pane |
| `update_todo(id, …)` | Core (`tasks`) | F08: update one todo's `status`/`content`/`result` |
| `request_handoff(reason)` | Core (`handoff`) | F07: pause the turn for a human operator, inject their reply as the next message. Gated by `handoff_policy.yaml` `enabled` |
| `ask_user_question(questions)` | Core (`clarify`) | Pause the turn to ask 1-4 structured clarifying questions (2-4 options each, optional multi-select) via the shared HITL interrupt; TUI `QuestionModal` / REPL numbered prompt. Gated by `clarify_policy.yaml` `enabled` |
| `search_tools(query)` | Meta | Find available deferred tools by keyword |
| `load_tools(names)` | Meta | Activate deferred tools for this thread |
| `list_tools(namespace)` | Meta | Browse all tools by namespace |
| `unload_tools(names)` | Meta | Deactivate tools to free context |
| `spawn_subagent(agent_id, task)` | Deferred (`subagent`) | Delegate a self-contained subtask to a child agent in ISOLATED context; returns one concise result |
| `dispatch_subagents(tasks)` | Deferred (`subagent`) | Parallel fan-out (gated by `enable_parallel`); one result block per child |
| `spawn_subagent_bg(agent_id, task)` / `read_subagent_bg(handle)` / `kill_subagent_bg(handle)` | Deferred (`subagent`) | Background delegation (gated by `enable_background`): `spawn_subagent_bg` starts a detached child and returns a `sub_N` handle immediately (parent turn ends instead of blocking); `read_subagent_bg` polls status → concise result; `kill_subagent_bg` cancels. TUI-only async path — headless (`interactive=False`) falls back to blocking. Reaped on thread teardown via `close_subagent_bg` |
| `get_subagent_transcript(run_id)` | Deferred (`subagent`) | Pull a past child run's full transcript on demand (capped) |
| `web_fetch(url)` | Deferred (`webfetch`) | Fetch an http/https page, return cleaned text (HTML stripped, truncated); SSRF-guarded. Gated by `webfetch_policy.yaml` `enabled` |
| `web_search(query, max_results?)` | Deferred (`websearch`) | Search the web, return ranked results (title/url/snippet). Backend `duckduckgo` (keyless, `ddgs` lib) or `searxng` (self-hosted). Replaced the Tavily MCP. Gated by `websearch_policy.yaml` `enabled` |
| `run_shell(command, cwd?)` | Deferred (`shell`) | Run a shell command on the host (or a sandbox container) and return its output. Blocks until it finishes. Gated by F06 (`shell:*` default-deny) + HITL; `ShellGate` denylist/cwd backstop; timeout + process-tree kill; output capped twice; env scrubbed. Gated by `shell_policy.yaml` `enabled` |
| `run_shell_bg(command, cwd?)` / `read_shell_bg(handle)` / `kill_shell_bg(handle)` | Deferred (`shell`) | Background execution: `run_shell_bg` spawns detached and returns a `bg_N` handle immediately; `read_shell_bg` folds back output *since the last read* plus running/finished status + exit code; `kill_shell_bg` kills the tree. Same `shell` namespace ⇒ same F06 gate + HITL. NOT subject to `timeout_s` (runs until exit or kill). Killed on thread teardown via `close_bash_session` (unless `persist_background` — durable bg shells, below) |
| `/tasks` (command) | — | Lists the current thread's running background tasks (bg shells + bg subagents). Read-only, safe mid-turn |
| `read_file(path, offset?, limit?)` | Core (`fs`) | Read a project text file as numbered lines; byte/line capped, binary-safe, path-confined |
| `grep(pattern, path, glob?, output_mode?, case_insensitive?)` | Core (`fs`) | Regex search over file contents (content/files/count); skips ignored dirs + binaries |
| `glob_files(pattern, path?)` | Core (`fs`) | Find files by glob, mtime-sorted, repo-relative, path-confined |
| `write_file(path, content)` / `edit_file(path, …)` | Deferred (`fs_write`) | F27: mutating file writes, byte-capped (`max_write_bytes`), path-confined. Separate namespace from read-only `fs` so F06 can `ask` on writes while reads stay `allow`. Gated by `fs_policy.yaml` `allow_write` |

### Subagents (F09)

Context isolation by delegation: the parent spawns a **child subagent** behind the
`spawn_subagent` tool — a fresh `build_graph` invocation on a namespaced thread
(`{parent_thread}::sub::{agent_id}::{n}`) with its own persona, empty message
history, and a **restricted** toolset, folding back only a compact `ToolMessage`. A
subagent is composed, not invented: it reuses `AgentProfile` + `build_graph` verbatim
(`app/subagents/orchestrator.py:get_child_graph` drives a process-lifetime graph cache
keyed by `(agent_id, permission_fingerprint)`).

- **Subagents are single-file `*.agent.md` definitions** — each lives in
  `app/agents/.subagents/<id>.agent.md` (harness-standard persona format: one file =
  one agent), parsed by `app/core/agent_md.py` (`parse_agent_md` → frontmatter dict +
  Markdown body; stdlib + `yaml`, no hard failure on malformed content). The Markdown
  body becomes the `system_prompt`; frontmatter carries `name`/`description`/`enabled`/
  `model`/`soul`, the allowed tool surface (`tools:` qualified names and/or `ns:*`,
  plus `namespaces:` bare names), and the scoped `skills:` allowlist. The
  `.subagents/` dir is dot-prefixed so the top-level agent-folder enumeration skips it
  — **subagents are spawn-only and never appear in the interactive picker**. The
  shipped subagents are `scout` (source-grounded research), `solver` (a capable
  generalist that drives a self-contained problem to a verified result),
  `reflector` (reflection coach), and the language/tech-agnostic crew
  `reviewer` (read-only code review), `tester` (runs/writes tests — holds
  `shell` + `fs_write`), `doc_writer` (holds `fs_write`), `fact_checker`
  (read + web), and `summarizer` (read-only). `solver`/`tester`/`doc_writer`
  hold shell and/or `fs_write`, so a HITL-gated parent must not put them in its
  `subagent_policy.yaml allowed_children` — see "Autonomous-agent security
  posture" below.
- **AgentProfile bridge** — an `AgentProfile` with `agent_md_path` set reads its
  persona (`load_agent_config`) and tool policy (`load_tool_policy`) from the
  `*.agent.md` instead of the split YAML files; every other policy file (guardrails,
  compaction, mcp, …) falls back to library defaults (`config_dir=None`). New
  enumerators `all_subagent_profiles()` / `list_subagent_profiles()` /
  `get_subagent_profile()` resolve subagents from `.subagents/`; the orchestrator now
  resolves children via `get_subagent_profile` (not `get_agent_profile`).
- **Namespace expansion** — `ToolRegistry.expand()` turns namespace tokens (`rag`, a
  bare namespace, or `rag:*`) into the concrete qualified tools registered in *that*
  registry/view, preserving order and de-duping. Core-tool resolution (`graph.py`) and
  child-rights resolution (`orchestrator.py:resolve_child_allowed`) both expand through
  it, so a subagent can declare permissions as whole namespaces or individual tools.
- **Skill scoping (subagent-only)** — a subagent's frontmatter `skills:` list is
  threaded into the child config as `configurable.scoped_skills`. `search_skills` /
  `load_skill_ref` (`retriever.py`, via an `InjectedToolArg` config) then over-fetch
  and keep only the declared skills (empty list ⇒ unscoped); `make_agent_node` names
  the scoped skills in the child's system prompt. The top-level loop never sets the
  scope, so the parent's skill access is unchanged.
- **Per-parent policy** — `app/agents/<id>/subagent_policy.yaml` (per-file fallback,
  like `compaction_policy.yaml`): `enabled`, `allowed_children`/`denylist`, `max_depth`
  (default 1 → child→grandchild blocked), `max_spawns_per_thread`, `enable_parallel`/
  `max_parallel`, `inherit_permissions`, `child_recursion_count_default`,
  `transcript_max_chars`, `enable_background`/`max_background` (below),
  `notify_on_completion`/`auto_reinvoke` (below). Loaded via
  `AgentProfile.load_subagent_policy()`.
- **Background subagents** — a Claude-Code-parity path so the parent spawns a child
  that runs **off the turn** instead of blocking. Opt-in via `enable_background`;
  `max_background` caps concurrent detached children/thread. **Phase 1 (poll)** —
  `spawn_subagent_bg` snapshots `InjectedState`, starts `run_subagent` on a detached
  task held in `orchestrator._SUB_BG[thread_id][handle]` (a `BackgroundSubagent`
  holder), returns a `sub_N` handle at once; `read_subagent_bg` polls status → the
  compact result; `kill_subagent_bg` cancels. TUI-only async path — a detached task
  survives across turns only while the event loop lives, so a **headless** run
  (`config["interactive"]` false) falls back to **blocking** (runs inline). Reaped at
  every thread switch/`/new`/`/user`/shutdown by `close_subagent_bg`/
  `close_all_subagent_bg` beside the existing `close_bash_session` calls
  (`runner.py`/`session.py`). **Phase 2 (push)** — `SpawnContext.on_subagent_done`
  (fired by the holder's done-callback) → `TurnRunner._emit_subagent_done` (a stable
  bound method, captured at build before `attach_runner` can set the sink) →
  `TurnRunner._subagent_done_sink`. The TUI sets that sink to post a `SubagentDone`
  message; `ZiroTUI.on_subagent_done` writes a transcript notice when idle (queues to
  `_pending_subagent_events`, drained at the turn boundary, when busy). Gated by
  `notify_on_completion` (default on; off ⇒ poll-only silence) + `auto_reinvoke`
  (default off ⇒ notice only, the model acts on the user's next turn; on ⇒ an
  event-driven turn fires immediately — full parity, so opt-in since the agent then
  speaks unprompted). The rich REPL is Phase-1-only (no idle event pump). Design/plan:
  `docs/superpowers/{specs,plans}/2026-07-24-background-subagents*.md`.
- **Runaway guards** — depth limit checked from `config["subagent_depth"]` *before* any
  compile/LLM; spawn cap from `len(state["subagent_runs"])`; each child runs under a
  `recursion_limit` so a stuck child surfaces as `status="recursion"` (no hang).
- **Permission inheritance (F06)** — child tool rights are the **intersection** of the
  child profile's tool policy and the parent's current rights (`core_tools` +
  `active_tools` + `tool_permissions`): inherit, never widen. Enforced by
  `ToolRegistry.view(allowed)` (a filtered facade over the shared `_tools` dict) plus an
  `allow=` predicate threaded into `make_meta_tools` so even progressive
  `search_tools`/`load_tools` discovery cannot surface or activate an out-of-rights tool.
- **State** — `AgentState.subagent_runs: Annotated[list[dict], _append_runs]` (a tiny
  append+dedupe ledger; full transcripts live in the store under
  `("subagent_runs", parent_thread)`, so checkpoints stay small).
- **Wiring** — `register_subagent_tools(registry, spawn_ctx, profile)` registers the
  tools in a second pass (after the registry exists) under namespace `subagent`; a
  late-bound `SpawnContext` carries `llm`/`store`/`checkpointer`/`registry`/`parent_core`.
- **Provider-inherited model + policy-based failover** — a subagent runs on the
  session's ACTIVE provider (carried in `RunnableConfig["configurable"]["provider"]`),
  not a hardcoded/global one. Its model candidates + reasoning effort are resolved
  by `orchestrator.resolve_subagent_run_config`: the subagent's own `*.agent.md`
  `model:`/`reasoning_effort:` pin, else the parent's `subagent_policy.yaml`
  `model_defaults[agent_id][provider]`, else `model_defaults["default"][provider]`,
  else a `${EXECUTION_MODEL}` tier fallback (see Model Tiers below). `run_subagent`
  walks the resulting candidate list — building the child graph per
  `(provider, model, reasoning_effort)` on a fresh per-attempt thread and
  **failing over** to the next candidate when a call errors
  (`GraphRecursionError`/`GraphBubbleUp` excepted). The old `<PROVIDER>_SUBAGENT_MODELS`
  CSV env var is retired.
- **Model Tiers** — three role-based per-provider default models: `planning`,
  `execution`, `fast_execution` (`ziro/state/env_store.py`'s `MODEL_TIERS`,
  extensible by appending a tier name). Each resolves from
  `<PROVIDER>_<TIER>_MODEL` (derived via `tier_env_var`, e.g.
  `OPENROUTER_EXECUTION_MODEL`), collapsing to `<PROVIDER>_MODEL` when unset.
  A `${TIER_MODEL}` token (e.g. `${EXECUTION_MODEL}`) is a whole-value match
  usable in any `model:` field — a main agent's `meta.yaml`, a subagent's
  `*.agent.md`, or code-first `AgentSpec.llm` — resolved against whichever
  provider is active at build time (`ziro/llm/model_tiers.py`, wired through
  `config.compatible_model`/`get_summary_llm`/`get_reflection_llm`). Reachable
  in the TUI via `/settings` → Planning/Execution/Fast Execution Model rows
  (prefilled from env, or pick from the live provider catalog); adding a
  provider or a tier needs no per-name code anywhere in this chain.

### Web Fetch (F-webfetch)

A `web_fetch(url)` **deferred** tool (namespace `webfetch`) that fetches an
http/https page and folds back cleaned, length-capped text. Composed exactly like
F07 handoff: a per-agent `app/agents/<id>/webfetch_policy.yaml` (`WebFetchConfig`,
per-file root fallback via `AgentProfile.load_webfetch_config`) with an `enabled`
master flag — **off ⇒ the tool is never registered** in `build_local_registry`, so
it is invisible to discovery (`search_tools`) and the F09 permission view. That
absence is the disable switch (no separate runtime gate needed).

- **Discovery** — deferred, so it is not in any `core_tools`; the model finds it via
  `search_tools("fetch url")` then `load_tools(["webfetch:web_fetch"])`.
- **Safety** — an SSRF guard (`block_private_hosts`, on by default) resolves the host
  and refuses loopback / private / link-local / reserved targets, re-checking the
  **final** URL after redirects; only `allowed_schemes` (http/https) pass, plus an
  explicit `denylist_hosts` substring blocklist.
- **Output** — HTML is reduced to text with the stdlib parser (no new dep beyond
  `httpx`) and truncated to `max_content_chars`.

### Web Search (native, replaced Tavily MCP)

A `web_search(query, max_results?)` **deferred** tool (namespace `websearch`,
`ziro/websearch/`) that queries the web and folds back ranked results
(title/url/snippet). Composed exactly like `web_fetch`: per-agent
`websearch_policy.yaml` (`WebSearchConfig`, `AgentProfile.load_websearch_config`,
per-file + flavour-overlay merge) with an `enabled` master flag — **off ⇒ never
registered** in `build_local_registry` (invisible to discovery + the F09 view).
Registered via `register_optional_tool(registry, profile, "websearch")`; wired
through `config.load_websearch_config` + `SpecProfile` (SDK default-on, like
webfetch).

- **Backends** (`provider`) — `duckduckgo` (keyless, via the `ddgs` lib — a hard
  dep despite the "optional lib" comments) or `searxng` (a self-hosted instance
  over `httpx`; `searxng_url` REQUIRED, `docker compose up -d searxng`). No
  auto-fallback: a `searxng` provider with the container down returns a readable
  error string, so keyless `duckduckgo` is the shipped default for
  `default`/`researcher`/the flavour overlays. Add a backend = one
  `_search_<provider>` fn + a `_dispatch` branch.
- Pair with `web_fetch` to read a result's full page. Tests: `tests/test_websearch.py`.

### Autonomous-agent security posture

Some agents run tools with `default_action: allow` and **no per-call HITL**
(`ask`), so they work in headless / subagent flows: `researcher`, `coder`,
`analyst` hold `shell:run_shell` + `fs_write:*` autonomously. That is the
prompt-injection "lethal trifecta" (untrusted content → autonomous shell/write →
exfil), so autonomy is bought back with **deterministic, HITL-free containment**
instead of a human gate:

- **Segment the ingress (B)** — the shell/write agents do **not** hold the web
  tools: `web_search`/`web_fetch` are disabled for `coder` (engineering) and
  `analyst` (research) via each flavour's per-agent `policies:` overlay + removed
  from `core_tools`. The read-only `product_manager`/`architect` (engineering) and
  `researcher`/`writer` (research) keep web and hand vetted material over via the
  shared flavour memory.
- **Deterministic backstops (C)** — `FsConfig.deny_paths` (library default, every
  agent) refuses `fs_write` to the control plane: secrets (`.env`, `*.key`,
  `*.pem`, ssh keys), `*_policy.yaml`, `permissions.yaml`, **`hooks.yaml`** (can't
  disable its own egress/audit guards), `.git`, **`.github`** (CI backdoor),
  `.ziro`. `coder`/`analyst` `shell_policy.yaml` add a per-agent `deny` regex list
  (added to the non-removable `ShellGate.DEFAULT_DENY`) for the residual
  exfil/secret shapes the `egress_guard` hook's heuristic can miss (`nc`, `scp`,
  `sftp`, `git push`, `/dev/tcp`, `~/.ssh`, `~/.aws/credentials`, `/etc/shadow`);
  build/test commands are unaffected. Plus the always-on `egress_guard` /
  `shell_loop_guard` / `verification_loop_guard` hooks, `confine: true`, and env
  scrubbing (`env_passthrough`).
- **HITL-boundary invariant (subagents)** — a spawned subagent evaluates its
  **own** F06 policy (`build_graph` uses the child profile's `load_permissions()`),
  so a child can silently drop a parent's `ask` gate: the rights *intersection*
  caps *which* tools a child holds but not the *ask* posture. Therefore a
  HITL-gated agent must **not** list a shell/write-capable subagent in its
  `subagent_policy.yaml allowed_children`. The `default` Generalist (which
  `ask:`-gates `fs_write:*`/`shell:run_shell`) pins
  `allowed_children: [scout, fact_checker, reflector, reviewer, summarizer]`
  (read-only children only); `solver`/`tester`/`doc_writer` stay reachable only
  by the trusted-dev agents that hold those tools themselves. `[]` (any enabled
  child) on a HITL-gated agent is a bypass — do not use it.
- Coverage lives in `tests/test_autonomous_agent_hardening.py`.

### Shell Execution (F10)

A `run_shell(command, cwd?)` **deferred** tool (namespace `shell`) that runs real
shell commands — **on the host by default**, with a config flip to a **sandboxed
container**. Claude-Code-like posture: the human-in-the-loop approval (F06) is the
primary boundary, not containment. No graph change — it rides the existing
deferred-discovery + F06 gate + pre/post_tool hook path.

- **Gating, defense in depth** —
  `load denylist → F06 permission (ask+HITL) → ShellGate → Executor`. F06 ships
  `dangerous_default_deny=["shell:*"]`, so registering under the `shell` namespace
  makes it default-deny unless an agent explicitly `allow`-lists `shell:run_shell`
  in its `permissions.yaml`. Recommended recipe = `allow` + `ask` (HITL every
  call); `chat_once` auto-denies an `ask` interrupt (fail-closed).
- **Config** — per-agent `app/agents/<id>/shell_policy.yaml` (`ShellConfig`,
  per-file root fallback via `AgentProfile.load_shell_config`; loader
  `load_shell_config` mirrors `load_webfetch_config`). **Default OFF** — a missing
  file → `ShellConfig(enabled=False)`, so the tool is never registered (invisible
  to discovery). Registered only when `enabled` in `build_local_registry`.
- **`ShellGate`** (`app/tools/shell.py`) — pure verdict object: shipped non-removable
  hardened denylist (`DEFAULT_DENY` + per-agent `deny` via `effective_deny`),
  optional regex allowlist (empty ⇒ allow-all subject to F06), optional `confine`
  cwd containment. Backstop only, not a security boundary.
- **Executors** — `host` → `create_subprocess_shell` (real shell, pipelines on);
  `sandbox` → `create_subprocess_exec(*launcher, *argv)` where `launcher` is the
  per-agent `sandbox_launcher` template (`{workdir}`/`{cwd}`/`{image}`). Sandbox
  argv is parsed POSIX (Linux container) regardless of host; the launcher splits
  with the host convention. Validator: `mode:sandbox`+`enabled` requires a launcher.
- **Bash parity (F27)** — `ShellConfig.interpreter: "bash" | "host"` (default
  `"bash"`). When `"bash"`, `make_shell_tool` bypasses `create_subprocess_shell`
  entirely and does `create_subprocess_exec(*_resolve_bash(cfg), command)` — the
  command is one argv element so bash itself tokenizes pipes/quoting/heredocs
  identically on every OS. `_resolve_bash()` picks: explicit `bash_path` override
  → POSIX `bash` on `PATH` → Windows Git Bash candidates → `bash` on `PATH` →
  `wsl bash` fallback → `RuntimeError`. Sandbox mode runs `launcher ... bash -lc
  command` (not argv-split) so pipes/heredocs work in containers too.
  `interpreter="host"` preserves the old cmd.exe/`/bin/sh` behavior. Optional
  `ShellConfig.session: "oneshot" | "persistent"` — `"persistent"` spins up a
  long-lived `bash -l` per thread_id (`PersistentBashSession`, sentinel-based
  read protocol) so `cd`/env vars/venv activation persist across calls
  (bash/host mode only). See `docs/planning/27-bash-parity-shell-and-write-file.md`.
- **Background execution** — `run_shell_bg`/`read_shell_bg`/`kill_shell_bg`
  (registered alongside `run_shell` by `make_shell_tool`, same `shell` namespace ⇒
  same F06 gate + HITL) give Claude-Code `run_in_background` + `BashOutput` parity:
  `run_shell_bg` spawns a detached process (reusing the `_spawn` executor) and
  returns a `bg_N` handle at once; a `BackgroundShell` drains stdout/stderr into
  buffers via dedicated tasks (mandatory — an undrained ~64KB OS pipe buffer would
  block the child) with a `wait()` task for reliable exit detection; `read_shell_bg`
  returns output *since the last read* + running/finished status + exit code;
  `kill_shell_bg` kills the tree. Registry `_BG[thread_id][handle]` (process-lifetime,
  like `_SESSIONS`); torn down at every thread switch/`/new`/shutdown by the SAME
  `close_bash_session`/`close_all_bash_sessions` that reap persistent sessions. Not
  subject to `timeout_s`. Per-stream buffer capped 10× `max_output_bytes` (oldest
  kept). Shared gate+env+scratch resolution factored into `make_shell_tool._prep`,
  used by the blocking and background paths alike.
- **Durable / reattachable background shells** — opt-in via `shell_policy.yaml`
  `persist_background` (default OFF ⇒ everything above is byte-identical). On, a
  `run_shell_bg` command **survives a ziro restart** and is re-attached (queried via
  `read_shell_bg`, killed via `kill_shell_bg`) by the next session — the Claude-Code
  "resume and check an hours-long command" behavior. Mechanism: (1) the child's
  stdout/stderr are redirected **straight to files** `<scratch>/bg/<handle>.{out,err}`
  (inherited fds) so it writes to disk itself and survives our death — a PIPE child
  would take SIGPIPE the moment our read end closed; (2) a per-handle JSON meta record
  `<scratch>/bg/<handle>.meta.json` (`ziro/tools/bg_shell_store.py`) mirrors
  pid/create_time/files/status — deliberately a **file** registry, not the `BaseStore`
  (a bg PID is host-local, so a Postgres-shared store would surface another host's
  unusable PIDs); (3) `recover_bg_shells(thread_id)` runs at `TurnRunner.session()`
  start, adopting each live record as a `ReattachedBackgroundShell` (tails the files,
  no `Process`), finalizing dead/expired ones. **PID-reuse guard** (`ziro/tools/procinfo.py`,
  psutil): a recovered `kill` fires only when the live process's start-time still
  matches the record — never a reused PID. Persist-marked shells are **left running**
  on thread teardown (`close_bash_session` skips them; non-persist still killed) so the
  next process can reattach; `bg_shell_ttl_hours` GCs stale records + their files. The
  rich REPL (`ChatSession`) is not yet wired for recovery (TUI/headless `TurnRunner` is
  the path). **`/tasks`** lists a thread's running bg shells + bg subagents. See
  `docs/superpowers/{specs,plans}/2026-07-24-durable-background-shells*.md`.
- **Safety always-on** — `timeout_s` + process-tree kill (`taskkill /T` Windows /
  `killpg` POSIX); output capped twice (`_cap_shell_output` at source +
  `_cap_tool_text` at ingestion); env scrubbed to `env_passthrough` only (secrets
  like `OPENROUTER_API_KEY` never reach the child).
- **Audit (F01)** — `app/tools/shell_audit.py` `log_intent` (pre_tool) /
  `log_outcome` (post_tool), wired in an agent's `hooks.yaml` with matcher
  `*run_shell` (the model calls it unqualified). Sink: `data/audit/shell-audit.jsonl`
  (dev) + optional `tool_audit` table (prod). Every outcome logged
  (`ran`/`blocked`/`timeout`/`error`). See `docs/audit-log.md`.
- **Shipped opt-ins** — `researcher` (host mode, allow recipe + audit hooks; its
  persona bakes a map-reduce flow for summarizing large PDFs) and `researcher_docker`
  (same persona, `mode:sandbox`, launcher
  `docker run --rm --network none -v {workdir}:/work -w /work {image}`,
  `confine:true`, image `ziro-pdf:latest`). Build the image:
  `docker compose build pdf-sandbox` (Dockerfile at `docker/pdf-sandbox/`).
- Windows note (historical, fixed by F27 bash parity): pinning a non-cmd
  `shell_executable` via `create_subprocess_shell` was unreliable — Windows
  always runs `{executable or COMSPEC} /c {command}` regardless of `executable`,
  so `bash.exe /c "command"` was malformed. `interpreter="bash"` sidesteps this by
  using `create_subprocess_exec` (no shell-launcher involved) with Git Bash/WSL
  probing. The sandbox launcher still mounts to a fixed POSIX `/work` (a Windows
  drive-colon breaks `-v {workdir}:{cwd}`).

### Filesystem Tools (read_file / grep / glob_files)

Three cross-platform **core** tools (namespace `fs`) for local file inspection:
`read_file`, `grep`, `glob_files`. Pure stdlib (`pathlib`/`re`/`os`/`fnmatch`), so
identical on Windows and POSIX — no shell-out, no new dependency. Every path is
resolved against `PROJECT_ROOT` and refused if it escapes (`FsConfig.confine`,
default on). On by default via `FsConfig` (per-agent `fs_policy.yaml`, missing file →
defaults). Registered in `build_local_registry` and added to each shipped agent's
`core_tools`; inherited by subagents via the rights intersection (like `web_fetch`).

- **`read_file(path, offset?, limit?)`** — UTF-8 text as `lineno\tline`; byte-cap
  (`max_read_bytes`) + line-window (`offset`/`limit`, `max_read_lines`); NUL-probe
  binary detection; truncation marker.
- **`grep(pattern, path, glob?, output_mode?, case_insensitive?)`** — `re` over an
  `os.walk` tree pruning `ignore_dirs`; `glob` filename filter (`fnmatch`); modes
  `content`/`files`/`count`; skips binaries; capped at `max_grep_matches`.
- **`glob_files(pattern, path?)`** — `Path.glob` (incl. `**`), files only,
  mtime-descending, repo-relative, capped at `max_glob_results`.
- **`write_file(path, content)` / `edit_file(path, …)`** (F27) — mutating
  counterparts, byte-capped at `max_write_bytes` (512KB, larger than reads for
  generated scripts/reports), registered under a **separate `fs_write` namespace**
  (`make_fs_write_tools`) so F06 permissions can `ask` on writes while `fs:*` reads
  stay `allow`. Gated by `FsConfig.allow_write` (default on) — off ⇒ not
  registered (read-only fs).
- Modules: `app/fs/models.py` (`FsConfig`), `app/fs/tools.py` (`make_fs_tools`,
  `make_fs_write_tools`, `_resolve` confinement helper). Loaded via
  `AgentProfile.load_fs_config()`.

### Hooks (F01)

`app/hooks/` is a declarative lifecycle-interception layer — clean plugin points
for permission gating, shell audit, memory reflection, retry telemetry. Events:
`session_start`, `pre_turn`/`post_turn`, `pre_tool`/`post_tool`, `pre_model`/
`post_model`, plus (F30) `session_end` (TurnRunner.session teardown), `pre_compact`
(before compaction folds/drops), `subagent_stop` (after a child subagent run),
`notification` (a HITL interrupt was raised; deduped per request on resume). An
agent's `hooks.yaml` lists `HookSpec` entries (`name`, `event`, `matcher` glob, a
Python dotted path **or** shell command, `timeout_s`, `on_error` [allow|deny]).

- **Modules** — `models.py` (`HookEvent`, `HookSpec`, `HooksConfig`, `HookContext`
  snapshot, `HookDecision` allow|deny|modify|interrupt, `HookOutcome`),
  `registry.py` (`HookRegistry` — built from config, indexed by event),
  `runner.py` (`HookRunner.run(event, ctx)` — short-circuit on deny/interrupt,
  fold `modify`), `callables.py` (build a callable from a spec).
- **Matcher** — fnmatch glob over tool **qualified** names for `pre_tool`/
  `post_tool` (e.g. `"playwright:*"`, `"*run_shell"`); non-tool events ignore it.
- **Cost** — hooks are ordered once at startup; a no-hook registry is zero
  per-turn cost. Loaded via `AgentProfile.load_hooks_config()`.
- **Loop guards** (`app/hooks/guards.py`) — two `pre_tool` guards wired for
  `*run_shell`: `shell_loop_guard` (F27, flags textually-similar repeated
  commands) and `verification_loop_guard` (flags the same failure signature —
  pytest/go test/jest/mypy/tsc/rustc/panic/traceback — recurring across
  textually *different* commands, i.e. thrashing on a fix that isn't working).
  Wired in `hooks.yaml` for all three shipped agents.

### Tool Permissions (F06)

`app/permissions/` gates every tool call behind a per-agent policy, wired as a
`pre_tool` hook. `permissions.yaml`: `enabled`, `default_action` (allow|deny|ask),
`deny`/`ask`/`allow` globs over tool/namespace qualified names, `dangerous_default_deny`
(ships `["shell:*"]`), `remember_default_scope` (once|thread|always).

- **Modules** — `models.py` (`PermissionPolicy`, `PermissionDecision`,
  `PermissionRequest` interrupt payload, `PermissionResume`), `policy.py`
  (`evaluate(...)` pure decision), `gate.py` (`check_permission`, `redact_args` —
  mask secrets / truncate), `hook.py` (hook wiring), `store.py` (durable grants per
  user/agent).
- **Flow** — `deny` → error `ToolMessage`; `ask` → F5 HITL interrupt
  (TUI `ApprovalModal` / REPL prompt / `chat_once` auto-deny, fail-closed);
  approvals remembered per `remember_default_scope`. Loaded via
  `AgentProfile.load_permissions_config()`.

### Human Handoff (F07)

`app/handoff/` — a `request_handoff(reason)` **core** tool (namespace `handoff`)
that escalates to a human: pauses the turn, surfaces the reason to an operator,
accepts a human-authored reply, resumes with that reply injected as the next
message. `handoff_policy.yaml` (`HandoffConfig`): `enabled`, `operator_prompt`,
`timeout_seconds` + `on_timeout` + `fallback_message`, `inject_as`
(assistant|tool). Modules: `models.py`, `tools.py` (`make_handoff_tools`). Loaded
via `AgentProfile.load_handoff_config()` (missing file → defaults, feature ON).

### Clarifying Questions (`ask_user_question`)

`app/clarify/` — a **core** `ask_user_question(questions)` tool (namespace
`clarify`) mirroring Claude Code's `AskUserQuestion`: pauses mid-turn to ask
1-4 structured clarifying questions (2-4 options each, optional multi-select,
implicit free-text "Other") when the task is ambiguous, then folds the human's
answers back into the `ToolMessage`.

- **Shares the F06/F07 interrupt module, doesn't replace it** — `app/graph/
  interrupts.py` gained `InterruptKind.ASK_USER_QUESTION`, a
  `request_ask_user_question()` builder, and a `_render_ask_user_question()`
  branch, all going through the same `raise_interrupt()`/`InterruptRequest`/
  `InterruptResponse` chokepoint used by `request_permission` (F06) and
  `request_handoff` (F07). TUI: `QuestionModal` (`app/tui/modals.py`), dispatched
  instead of `ApprovalModal` when `req.kind == InterruptKind.ASK_USER_QUESTION`.
  REPL: numbered options, comma-separated multi-select or free text, blank →
  first option.
- **Bug fix riding along** — `make_dynamic_tool_node`'s tool-call handler had a
  bare `except Exception` swallowing `GraphInterrupt` (a subclass of
  `Exception`) around `tool.ainvoke`; an `except GraphBubbleUp: raise` was added
  before it (mirroring LangGraph's own `ToolNode`) so *any* in-tool
  `interrupt()` — old or new — actually pauses the graph instead of becoming an
  error message.
- **Config** — `app/clarify/models.py` `ClarifyConfig(enabled=True,
  non_interactive_default="first_option", max_questions=4, max_options=4)`,
  loaded via `AgentProfile.load_clarify_config()`; no per-agent
  `clarify_policy.yaml` files are shipped yet — a missing file falls back to
  these defaults (feature on), `enabled: false` deregisters it. In `core_tools`
  for all three shipped agents; excluded from subagents by omission (never in
  any `.agent.md` tools list).
- See `docs/superpowers/specs/2026-07-03-ask-user-question-design.md`.

### Task / Todo List (F08)

`app/tasks/` — state-based todo persistence. Tools `write_todos(todos)` (full
rewrite) and `update_todo(id, status|content|result)` both return a `Command` for
state merge. Todos live in `AgentState.todos` (per-id reducer `ReplaceTodos`),
survive checkpointing, and render in the TUI side pane; a todo may carry an
`agent_id` for subagent delegation. Modules: `models.py` (`Todo`, `TodoStatus`),
`tools.py` (`make_todo_tools`), `reducer.py`, `render.py`. Registered as **core**
tools (namespace `tasks`).

### Multimodal Input (F02)

`app/io/attachments.py` — images attach via the `/img <path>` directive or CLI
`--attach`. `build_human_message(text, paths, model, cfg, provider=None)` checks
`supports_multimodal(model, provider)` (the `app/llm/capabilities.py` facade): vision models get base64
data-URI image blocks in a multimodal `HumanMessage`; text-only models get a
graceful notice. `AttachmentConfig` (`attachment_policy.yaml`): `enabled`,
`max_image_bytes` (4MB default), `allowed_image_types`, notice strings. Loaded via
`AgentProfile.load_attachment_config()`.

### Self-Improving Memory (F03)

Per-agent `memory_policy.yaml` governs how facts are extracted from a turn and
reflected into the long-term store (keyed `("memory", user_id, agent_id)`). Loaded
via `AgentProfile.load_memory_config()`; the store/tool layer stays
`app/memory/store.py` (`save_memory` / `load_memories`).

### AGENTS.md Ingestion (F31)

`ziro/agents_md.py` reads a workspace `AGENTS.md` (fallback `CLAUDE.md`), size-caps
it (`AgentsMdConfig.max_tokens`, chars/4 proxy), and injects it as a "Project
instructions (AGENTS.md)" block in `make_agent_node`'s system prompt — after
persona/soul, before memories, **top-level turns only** (gated on
`not cfg.get("scoped_skills")`; subagents skip). Config `agents_md_policy.yaml`
(`enabled` default on, `max_tokens`, `fallback`) via
`AgentProfile.load_agents_md_config()`. Counts against the compaction budget as
fixed system content. Distinct from `ziro.core.agent_md` (which parses
`*.agent.md` subagent definitions).

### Project Memory & Scratchpad

Two per-project state areas, both keyed outside the repo by a stable
**workspace key** — `ziro/core/paths.py::workspace_key(workspace)` →
`<basename>-<sha256(realpath)[:8]>` (e.g. `deepagent-test-a3f9c2e1`; readable
under `ls`, bounded, symlink-normalized, collision-free between two
same-named repos). Every new function takes `workspace: Path | None = None`
(→ `resolve_workspace_root()`) as an explicit parameter rather than reading
process cwd — the seam a future multi-workspace gateway needs.

- **`resolve_project_dir(workspace=)`** → `~/.ziro/projects/<key>` (holds
  project memory today; a later gateway migration moves checkpoints/FAISS
  here through the same seam).
- **`memory_layers(workspace=)`** → most-specific-first memory dirs. A plain
  dir or main repo yields one layer; a linked git **worktree** yields its own
  layer *plus* its main repo's as an inherited lower layer —
  `_git_main_worktree()` parses the worktree's `.git` *file*
  (`gitdir: <main>/.git/worktrees/<name>`, no shelling out to git) and walks
  up to the main working dir. An unparseable `.git` degrades to a single
  layer, never raises.
- **`resolve_scratch_dir(thread_id, workspace=)`** →
  `<tempfile.gettempdir()>/ziro/<key>/<thread>` (`::` in namespaced subagent
  thread ids sanitized to `--`).
- **`~/.ziro/projects.json`** (`ziro/state/projects_index.py`) —
  `register_project`/`lookup_path`/`list_projects`, a `key -> {path,
  last_seen}` index mirroring `threads_index.py`; heals an orphaned memory
  dir when a repo moves, rebuildable metadata (never a source of truth).

**Project memory** (`ziro/memory/project_memory.py`) — one durable fact per
Markdown file at `~/.ziro/projects/<key>/memory/<slug>.md` (YAML frontmatter
`name`/`description`/`type` ∈ `convention|constraint|goal|reference`, body
below the `---`). `read_facts()` merges the layer chain by `name` (child
shadows parent); `write_fact()` always writes layer 0 (a worktree never
pollutes its main repo); `forget_fact()` deletes from layer 0 only. There is
no stored index file — the prompt injection is **derived** by scanning
frontmatter at each turn (D5: nothing shared to lock or race). In
`make_agent_node`, top-level turns only (same `subagent_depth` gate as
AGENTS.md), the derived index (`name — description` lines, capped by
`MemoryConfig.max_index_tokens`) is injected as a "Project memory" block
right after AGENTS.md and before user memories; only the index rides in the
prompt — full bodies load on demand via the `load_project_memory(name)` tool,
mirroring `search_skills` → `load_skill_ref`. Writing goes through
`save_memory`, which gained a `scope: "user" | "project"` parameter (default
`"user"`, so every existing call site is unchanged) — `scope="project"` takes
`name`/`description` and calls `write_fact()` instead of hitting the store.
Config folds into `memory_policy.yaml`/`MemoryConfig`: `project_memory_enabled`
(default `true` for YAML agents), `max_index_tokens` (2000),
`inherit_from_parent` (worktree layering, default `true`). SDK stays hermetic
(D8) — `SpecProfile.load_memory_config()` forces `project_memory_enabled=False`
unless a code-first `AgentSpec.memory` explicitly turns it on. **`/memory`**
command (no arg: list every fact as `name — description (layer N)`; `forget
<name>`: layer-0 delete; `path`: print the layer-0 dir).

**Scratchpad** (`ziro/fs/scratch.py`) — the agent writes `tmp://draft.tex`;
`is_scratch_uri()` + `resolve_scratch_path()` map the prefix onto
`resolve_scratch_dir(thread_id, workspace)` and refuse anything that resolves
outside it (`tmp://../../etc/passwd`-style escapes), the same class of check
`fs/tools.py::_resolve` already applies to the workspace root. `_resolve`
gained one branch at the top: a `tmp://` path selects the scratch anchor,
everything else is unchanged. `read_file`, `write_file`, and `edit_file`
accept `tmp://` paths (`thread_id` reaches them via the same
`InjectedToolArg` config mechanism `scoped_skills` uses); `glob_files`
explicitly refuses a `tmp://` path (glob has no meaningful cross-thread
scope). A scratch write checks `scratch_size_bytes()` against
`FsConfig.max_scratch_bytes` and is refused past it. `run_shell` gets
`ZIRO_SCRATCH` (the real resolved path — a shell cannot parse `tmp://`) added
to its scrubbed env, and `ShellGate.confine` accepts a `cwd` under **either**
the workspace or the scratch dir. The sandbox `sandbox_launcher` template
supports an additional `{scratch}` interpolation token (e.g. `-v
{scratch}:/scratch`) alongside `{workdir}`/`{cwd}`/`{image}`, for a launcher
that wants to mount it (the shipped `researcher_docker` launcher does not
currently opt in). Config folds into `fs_policy.yaml`/`FsConfig`:
`scratch_enabled` (default `true` — off refuses `tmp://`), `ttl_days` (7, GC
age threshold), `clear_on_resume` (default `false`), `max_scratch_bytes`
(256MB per thread). Lifecycle: a background daemon thread runs
`gc_sweep(ttl_days)` once at launch (and on every `/agent` rebuild),
deleting `<temp>/ziro/**` thread dirs older than the TTL; when
`clear_on_resume` is on, resuming an existing thread (`--thread <id>`,
`/thread <n|id>`, or the thread picker — never `/new` or a fresh thread,
which already get an empty dir) wipes its scratch first
(`ziro/runtime/runner.py::_maybe_clear_scratch_on_resume`). **`/scratch`**
command (no arg: list files under the thread's scratch dir with sizes;
`clear`: wipe it; `path`: print the real dir).

### Plugins — Track J (COMPLETE: F32–F36, F39–F42)

`ziro/plugins/` is a full Claude-Code-plugin system: **discover → surface
(skills/agents/commands/MCP/hooks) → trust-gate → install (git/local/marketplace)
→ manage**, driven from the in-chat `/plugins` command (alias `/plugin`) and the
`ziro plugin` CLI. Read-foreign / keep-native; import-light (no torch/graph); every
parse/fetch failure is non-fatal. Dangerous third-party code (shell hooks, stdio
MCP subprocesses) is inert until the plugin is explicitly **trusted** — the
security spine of the whole track.

- **Canonical model + CC import (F32)** — `models.py`
  (`Plugin`/`PluginComponent`/`PluginSource`/`Marketplace`/`Grant`, pydantic);
  `adapters/import_claude_code.py` parses `.claude-plugin/plugin.json` +
  `skills/`/`agents/`/`commands/`/`hooks/hooks.json`/`.mcp.json` into components,
  extracting `Grant`s (`shell_exec` per hook / `!bash` command, `process_spawn` per
  stdio-MCP). `registry.py` — `PluginRegistry` enumerate-by-kind.
- **Discovery + enabled-state (F41/F42)** — `discovery.py` scans native
  `<proj>/.ziro/plugins` + `~/.ziro/plugins` **and** imports the user's Claude-Code
  plugins from `~/.claude/plugins/installed_plugins.json`. `plugins_state.json`
  enabled ledger; process-cached `_REGISTRY` (the surfacing seam — `enabled_plugin_*`
  fns read the *built* cache only, `None → []`, keeping unit tests isolated).
  `/plugins`/`/reload-plugins` list/toggle/re-scan.
- **Surfacing (F33.1–F33.5)** — enabled plugins' components fold into the running
  agent, namespaced `<plugin-id-last-seg>:<name>`, native-shadows-plugin on a clash:
  - **Skills (F33.1)** — `enabled_plugin_skill_roots()` + `combined_skill_roots()`
    (native-first) join the skill-root chain → `/skills` + `search_skills`.
  - **Agents (F33.2)** — `agents/*.md` → spawn-only subagents via
    `all_subagent_profiles()` (F09 rights-intersection preserved).
  - **Commands (F33.3)** — `commands/*.md` → prompt-macros (`app/commands/
    prompt_macros.py`): `/<plugin>:<name> args` expands `$ARGUMENTS`/`$1..$9`/`@file`
    into a user message → normal turn (shell-`!bash` macros filtered). Control/native
    wins an exact-name clash.
  - **MCP (F33.4)** — `enabled_plugin_mcp_servers(headless=)` +
    `merge_plugin_mcp_servers` fold `.mcp.json` servers into the live `McpManager`
    (`_cc_mcp_to_server` CC→ziro config). http/sse safe (always surface); stdio
    `process_spawn` inert unless trusted. Wired at all three McpManager sites.
  - **Hooks (F33.5)** — `enabled_plugin_hook_specs(headless=)` maps CC events
    (`_CC_TO_ZIRO_EVENT`; unmapped → skipped) → CC-compat `HookSpec`s (`interpolate=
    False`, `use_bash=True`, `stdin="claude_code"`, `CLAUDE_PLUGIN_ROOT` env). The
    hook runner (`hooks/callables.py`) gained `interpolate`/`use_bash`/`env`/`cwd`/
    `stdin` (defaults preserve native behaviour); `_run_shell` runs the command
    verbatim through `bash -lc`. Merged into `build_graph`'s HooksConfig **top-level
    builds only** (`register_interrupt_runner`); trust-gated; `on_error=allow`.
- **Trust/consent (F34.1)** — `ziro/core/trust.py` extends folder-trust with
  **plugin trust** keyed `plugin_id + content-hash` in `trusted.json` (separate
  `plugins` section): `is_plugin_trusted`/`record_plugin_trust`/`revoke_plugin_trust`
  (any file edit → hash drift → auto-revoke) + the gate `plugin_dangerous_allowed(id,
  dir, headless=)` — **force-inert under `ZIRO_STRICT_SECURITY` or a headless run**
  (fail-closed; threaded from TurnRunner `not interactive` / WorkerPool `True`).
  `consent.py` — `build_consent_manifest` + `render_consent_manifest` (ASCII);
  dangerous grant kinds `shell_exec`/`process_spawn`/`permission_widen` (`network`/
  http-MCP safe).
- **Installer (F34.2)** — `installer.py`: `stage()` (git clone / local copy at pinned
  ref → import → consent manifest) + `commit(decision)` (`install`→record trust,
  `safe_only`→install inert, `cancel`→discard) → ledger
  `<USER_ROOT>/plugins/installed.json` + registry reload. `install()`=convenience;
  `update`/`remove`/`enable`/`disable`/`list_installed`; `auto_deny_dangerous`
  (headless fail-closed). Never raises (failures → `InstallResult(status="error")`).
- **Command + live hot-load (F34.3)** — ONE command `/plugins` (alias `/plugin`):
  `install <src> [ref]` uses a **staged→confirm** flow (`session.pending_plugin_install`;
  `/plugins confirm [safe]`/`cancel` — surface-agnostic, no blocking prompt), plus
  `update|remove|info <id>`, `enable|disable <id>`, `reload`, `marketplace …`. Live
  hot-load (via `session.pending_coro`): skills reindex + `McpManager.sync_servers()`
  reconcile + prompt-macro re-register — no restart. In the TUI, `/plugins` (no
  subcommand) opens a scrollable `PluginPanel` (`app/tui/plugin_panel.py`, mirrors the
  F17 MCP panel) with inline enable/disable + an info peek, instead of printing into
  the transcript.
- **Marketplace (F35)** — `marketplace.py`: registry `<USER_ROOT>/marketplaces.json`;
  `parse_marketplace`/`refresh` fetch + parse a CC `marketplace.json` (tolerant);
  `list_plugins`/`search` → `PluginListing` (source resolved: `local`→repo subdir,
  `github`/`git`→GitHub URL); `resolve("<market>:<plugin>")` → `(source, ref)`.
- **CLI (F36)** — `app/cli/plugin.py`: `ziro plugin {list | install
  <src|market:plugin> [ref] [--scope] [--yes|--safe] | update | remove | enable |
  disable | info <id> | marketplace {add|list|remove|search}}`; wired in `app/main.py`'s
  subcommand router. Consent interactive on a TTY, else fail-closed.
- **Test isolation** — the autouse `_reset_plugin_registry` fixture PRE-seeds an empty
  `PluginRegistry` so surfacing seams (`get_registry`, `merge_plugin_mcp_servers`, …)
  never scan the machine's real `~/.claude` mid-test.
- **Thread-scoped activation** — plugin ACTIVATION (not installation/trust, which stay
  global) is per-thread. `threads.json` entries carry an optional `plugins:
  {plugin_id: bool}` override map (`ziro.state.threads_index.set_thread_plugin` /
  `thread_plugin_overrides`, namespaced `::` thread ids skipped, like
  `set_thread_llm`). `ziro.plugins.discovery.effective_active_ids(thread_id)` resolves
  per-plugin precedence thread override → global default (`plugins_state.json`) →
  installed-on; `active_ids_from_configurable(configurable)` reads an explicit
  `plugin_active_ids` first (subagent inheritance) else resolves from `thread_id`;
  `active_plugin_labels(thread_id)` feeds the sidebar. `_surface_plugins()` now
  surfaces every installed plugin (was `reg.enabled()`) — activation is enforced
  hybrid, at point of use, per surface: skills drop hits whose owning plugin
  (`plugin_skill_owners()`) is inactive; `Hook.invoke` no-ops for an inactive
  plugin's `HookSpec.plugin_id`; prompt-macros decline at dispatch
  (`enabled_plugin_command_specs` now 4-tuples with `plugin_id`); subagent spawn
  rejects an inactive plugin's child (`plugin_subagent_owners()`, a spawned child
  inherits the parent's active set via `plugin_active_ids`); MCP servers are
  re-synced (not runtime-filtered) on switch/toggle
  (`ChatSession._resync_plugin_mcp` / `TurnRunner._resync_plugin_mcp`). In-session
  `/plugins enable|disable` and the TUI `PluginPanel` (`is_active` callback shows
  thread-effective on/off) write only the THREAD override; the global default
  changes out-of-band (install, or headless `ziro plugin enable|disable`). See
  `docs/superpowers/specs/2026-07-14-thread-scoped-plugins-design.md` and
  `docs/superpowers/plans/2026-07-14-thread-scoped-plugins.md`.
- **Plugin policy (`plugin_config.yaml`)** — activation (thread override → global
  default → installed-on) now resolves under a POLICY gate: `PluginConfig`
  (`ziro/spec.py`, frozen dataclass — `enabled: bool | None`, `allow`/`deny` globs
  matched with F06 semantics, `preapproved_marketplaces`). **Config is a gate; state
  stays state** — `plugin_config.yaml` says what is *permitted*, `plugins_state.json`
  + thread overrides keep saying what is *currently on*; a thread override can narrow
  within the gate but never widen past it. `AgentProfile.load_plugin_config()`
  resolves the file through `_resolve` (per-agent dir → project `.ziro` → `~/.ziro`
  → bundled), and `plugin_config.yaml` joins `DANGEROUS_PROJECT_FILES` so an
  untrusted project layer is skipped wholesale (and folder trust is content-hashed,
  so editing the file revokes trust until re-confirmed). **Plugins are per-agent
  opt-in: a YAML agent that no config layer supplies a `plugin_config.yaml` for
  surfaces ZERO plugins** — `AgentProfile.load_plugin_config()` substitutes
  `PluginConfig(enabled=False)` rather than the unset (permissive) library default,
  so a new agent never silently inherits whatever the machine has installed. That
  applies to the ABSENCE of a file, not to an unset `enabled` key inside one: a file
  that only narrows (`allow`/`deny`) still means the author wanted plugins, and stays
  permissive-within-the-allowlist. So `enabled: None` only ever reaches
  `apply_plugin_gate` from a real file (or a legacy profile with no loader → `gate=None`).
  **`agents/default/plugin_config.yaml` ships** as how the Generalist opts in, and
  MUST stay permissive (`enabled: true`, empty `allow`/`deny`; pinned by
  `test_bundled_generalist_policy_is_permissive`) — it is the one shipped agent with
  plugins on. `researcher`/`researcher_docker` and any user-scaffolded agent ship no
  file and are therefore plugin-free until one is added. It cannot affect
  SDK-default-off — that lives in `SpecProfile`, which never reads a file. A bundled
  copy DOES shadow `_resolve`'s cwd sentinel for its agent, so the cwd-bypass
  regression tests use a synthetic `NO_BUNDLED_AGENT` id plus a precondition guard
  rather than `default`. Enforcement is one filter stage in
  `effective_active_ids(thread_id, *, gate=None)` (`apply_plugin_gate`), which every
  runtime seam funnels through. **`_resolve_plugin_gate(profile)` lives in
  `ziro/plugins/discovery.py`** (re-exported from `ziro/runtime/runner.py` for
  back-compat) — it moved there to break a circular import: `runner.py` imports
  `graph.graph` at module level, so `graph.py` (which also needs the gate, for the
  hooks fold below) cannot import it back from `runner.py`. **All three engine
  drivers resolve the gate independently from their own profile** and thread it as
  `configurable["plugin_gate"]`: `TurnRunner` (TUI + headless), `ChatSession`
  (`app/commands/session.py`, the rich REPL), and `WorkerPool`
  (`ziro/queue/worker.py`, F13 background jobs) — this is the feature's main
  structural fact; there is no single shared call site. The hooks seam is gated at
  **fold time** (`graph.py::_fold_plugin_hooks`) instead of at runtime, because
  `HookContext.config` is a flat hand-picked dict rebuilt at 7 sites (one passing
  `{}`) — a runtime gate would fail open there. A malformed `plugin_config.yaml`
  **fails closed** (`PluginConfig(enabled=False)` + a loud warning) — the file
  existing means the author meant to constrain something. `preapproved_marketplaces`
  is **discovery-only**: it auto-registers fetch origins
  (`marketplace.register_preapproved`), never skips the consent manifest, never
  grants trust — registered from **three** places: `app/cli/plugin.py::run()` (the
  one that actually matters, since `ziro plugin install` never goes through an
  engine driver), `TurnRunner.__init__`, and `ChatSession.__post_init__`;
  `WorkerPool` deliberately does not (a background job never installs plugins, so
  there is nothing for a registered marketplace to serve).
- **SDK is hermetic** — `create_agent` surfaces **zero** plugins by default
  (`SpecProfile.load_plugin_config()` → `PluginConfig(enabled=False)` when
  `spec.plugins is None`), so the same script behaves identically on two machines.
  Opt in with `create_agent(plugins=...)`: `True` (all installed), `["cc/x"]` (an
  allowlist; an empty list `[]` normalizes to `PluginConfig(enabled=False)`, kept
  distinct from `True`), `False` (none), or a full `PluginConfig` — a bare string
  (`plugins="cc/x"`) raises `TypeError` (wrap it in a list). Normalizes to
  `AgentSpec.plugins: PluginConfig | None` the same way `tools=` normalizes to
  `ToolConfig`. `ziro.profiles.load()`'s `from_profile()` bridge deliberately does
  **not** thread `plugins` through, unlike every other `AgentSpec`-modeled YAML
  field it parses — doing so would set `spec.plugins` to a non-None *unset*
  `PluginConfig` whenever no `plugin_config.yaml` exists, which `SpecProfile`
  would then return verbatim instead of substituting its own default-off, inverting
  SDK-default-off for the `load()` path. See `from_profile()`'s docstring
  (`ziro/profiles/__init__.py`).

See `docs/superpowers/specs/2026-07-10-open-standards-plugins-design.md`.

### Track E — Interface & UX (F11–F14)

The driver-loop / front-end layer. **No graph topology or `AgentState` change** —
all four features live upstream of `graph.ainvoke` or downstream of the rendered
reply. Build order was **Commands → Voice/Queue → CLI Revamp** (serialized on
`app/main.py`).

- **Command System (F14)** — a user **slash-command** surface dispatched in the
  driver loop *before* the LLM (no model call, no transcript pollution).
  `app/commands/registry.py` (`Command`, `CommandRegistry.dispatch` — exact-match-
  or-text), `app/commands/builtins.py` (built-in commands grouped by category:
  control `/help /stop /quit`, session `/user /agent /thread`, config `/settings
  /model /think`, tools `/voice /img /mcp /capability /skills /memory /scratch`,
  transcript `/save`),
  and `app/commands/session.py`
  (`ChatSession` — the mutable session object whose `rebuild_for_agent` /
  `rebuild_for_model` / `switch_thread` / `clear_thread` power session control, plus
  `request_stop` / `current_turn` for mid-turn cancellation). The flat `chat()` became
  a `ChatSession`. `chat_once` shares the same registry (recognition +
  `/agent`/`/model`/`/thread` prefixes). Distinct from LLM-facing skills/tools.
  **`/stop`** (alias `/halt`, or **Ctrl+S** in the TUI) aborts the turn currently in
  flight: the REPL input *producer* intercepts the line (the consumer only drains
  between turns) and cancels the parked `current_turn` task; the TUI cancels the
  graph-loop future (cascading to the running graph task) via `action_stop_turn`,
  handled before the suggestion/`_busy` guards so it fires on the first Enter.
  A cancelled turn skips langchain's error callbacks (CancelledError is a
  `BaseException`), so the langfuse handler is left with unended spans + leaked
  run-state/OTEL tokens that would corrupt every later turn's tracing — both stop
  paths therefore call `reset_langfuse` (`config.reset_langfuse_handler`: flush the
  client + swap in a fresh handler, rebuild the config) right after the cancel.
- **Chat Queue (F13)** — two queue levels, no graph change. `app/queue/inflight.py`
  (`InflightBuffer` — per-session FIFO; a `main.py` producer reads the console
  off-event-loop, the consumer drains one line per turn at the boundary, so
  mid-turn input is captured and never jumps an open HITL approval) and
  `app/queue/worker.py` (`JobRegistry` single-writer, store-mirrored under
  `("jobs", user_id)`, + `WorkerPool` bounded `asyncio` pool driving the unchanged
  `build_graph` on namespaced job threads; survives restart via `recover()`).
  `chat_once --submit` / `--status`. Per-agent `queue_policy.yaml` (worker default
  OFF; inflight always on). `researcher` ships `enabled:true`.
- **Voice I/O (F11)** — pluggable push-to-talk STT/TTS bracketing the turn (STT
  feeds `build_human_message`; TTS speaks the post-output-guard reply).
  `app/voice/{models,backends,pipeline}.py` — `VoiceConfig` (default OFF),
  `STTBackend`/`TTSBackend` protocols, local (faster-whisper/piper) + cloud
  (OpenAI/Deepgram/ElevenLabs over httpx) impls, `make_stt_backend`/`make_tts_backend`
  factories, lazy `_MODEL_CACHE`. **All audio imports are function-local** — the
  package imports with no audio libs installed. `--voice` flag + `/voice` command;
  per-agent `voice_policy.yaml` (default `enabled:false`). Optional `voice-local`
  dep group. `chat_once` stays text-only.
- **CLI Revamp (F12)** — one entry point over a shared core. `app/cli/runner.py`
  (`TurnRunner` — one setup block + one bounded interrupt-aware resume loop;
  `ainvoke` or `astream` via an injected `on_event`; `TurnResult.to_json()` is the
  exact `chat_once` JSON contract) + `print_once`. `app/main.py` dispatches:
  `-p "msg"` / bare `-p`+stdin → headless print (text or `--json`); bare + TTY +
  Textual → the **Textual TUI** (`app/tui/` — transcript, todo/active_tools side
  pane, status footer, `ApprovalModal` rendering the shared `InterruptRequest`);
  else the feature-rich rich REPL (`--no-tui` / `--voice` force it). `chat_once.run`
  delegates to `print_once` (de-dup; `--submit`/`--status` + command recognition
  kept). TUI is import-guarded — no Textual / no TTY degrades to the REPL; `-p`
  never needs Textual.

### Track E/F — Runtime Control + Connectivity (F15–F18)

Runtime-control + live-connectivity layer over the F12 TUI + F14 commands. No
graph/`AgentState` change.

- **Thinking Effort Switch (F15)** — `/think <high|medium|low|off>` re-binds the
  LLM at a new `reasoning_effort` and rebuilds the graph (mirrors `/model`, queues
  `pending_coro`). `ChatSession.rebuild_for_effort` →
  `get_llm(model, reasoning_effort=...)`. Graceful degrade: warns (does not block)
  when `supports_parameter(model, "reasoning")` is False. Shown in the TUI header.
- **Context Progress Bar (F16)** — `ContextMeter` (`app/tui/widgets.py`) reveals at
  ≥50% of the usable input budget (`REVEAL_PCT`), shading muted → amber → red toward
  the compaction trigger, with a trip-line marker at the trigger line. Numerator from
  `read_total_tokens(values)`; gauge from `app/compaction/window.py:resolve_budget_gauge`
  (`BudgetGauge`). Hidden fail-safe when usage is unknown.
- **Universal MCP Connectors + OAuth (F18)** — live `McpManager`
  (`app/tools/mcp_manager.py`): per-server config + immutable `ServerStatus`
  snapshot, persistent session per server (one owner task holds it open → tool calls
  reuse it, ~38s→~2s), re-ingests tools into the shared `ToolRegistry` on every
  connect so discovery stays current; failure non-fatal. Transports stdio / SSE /
  streamable_http / websocket + OAuth. `app/tools/mcp_models.py`: `ServerStatus`,
  `ToolSpec` (peek), `OAuthConfig` (flow auto|authorization_code|device_code,
  discovery_url or explicit endpoints, redirect_port). `app/tools/mcp_client.py`
  `_build_connection` acquires/refreshes tokens (device-code when headless).
- **MCP Control Panel (F17)** — `McpPanel` modal (`app/tui/mcp_panel.py`), opened by
  `Ctrl+O` or `/mcp` in the TUI: a `DataTable` of servers (state glyph, transport,
  auth, tool count) mapping Connect/Disconnect/Reconnect to the manager's async API
  (run in a Textual worker; refresh from the post-call `status()` snapshot), tool
  peek, and `OAuthPromptModal` for device-code prompts. REPL `/mcp [server]` prints a
  status table / one server's tools (sync, non-raising).
- **Themes** — `app/tui/theme.py` maps semantic color slots (8-slot `Palette`, not
  literal hex) to Textual + Rich. Ziro (neon lime on ink, the brand palette kept
  byte-identical to `apps/web/app/globals.css`) is the
  built-in default; `nord` + `gruvbox` ship in `app/tui/themes/`. Three-root
  discovery (bundled / project `./themes/` / home `~/.ziro/themes/`; later wins
  by name). Theme is selected in the setup wizard and switched via `/settings` (or
  via `app/core/ui_prefs.py` (`data/ui_prefs.json`).

### Key Modules

All Python source lives under the `app/` package (see `docs/folder-architecture.md`): cross-cutting foundation in `app/core/`, thin entry points in `app/cli/`, and `graph`/`guardrails`/`memory`/`rag`/`tools`/`compaction` as `app/<pkg>`. `skills/` stays at the repo root (content read by path, not imported).

| Module | Role |
|--------|------|
| `app/main.py` | Interactive entry point (`python -m app.main`); resolves a profile, builds the registry + graph, runs the chat loop |
| `app/graph/graph.py` | Builds the LangGraph state machine; wires nodes + conditional routing (guardrails, compaction, empty-reply reprompt/fallback) |
| `app/graph/nodes.py` | `make_agent_node()`, `make_dynamic_tool_node()`, `make_memory_tools()`; `_cap_tool_text()` tool-output cap; `compose_soul()` — flavour persona vs. agent soul composition (top-level turns only) |
| `app/graph/state.py` | `AgentState` TypedDict — `messages`, `guardrail_*`, `active_tools` (+`ReplaceActiveTools` LRU), `running_summary`, `last_compaction_index`; `extract_text()` for reasoning-block content |
| `app/core/config.py` | Reads `.env`; LLM factories `get_llm()` / `get_agent_llm()` / `get_summary_llm()` / `get_reflection_llm()` — now thin wrappers resolving env-fallback/precedence then delegating to `app.llm.factory.build_adapter()`; embeddings, Langfuse handler; `load_agent_config` / `load_mcp_config` / `load_tool_policy` / `load_compaction_config` |
| `app/core/agent_profiles.py` | `AgentProfile` — per-agent config resolution + selection (`select_profile`, `list_agent_profiles`, `all_agent_profiles`, `get_agent_profile`); single-file subagent resolution (`SUBAGENTS_DIR`, `all_subagent_profiles`, `list_subagent_profiles`, `get_subagent_profile`); `agent_md_path` / `skills` / `provider` fields; flavour lookup (`all_flavours`, `get_flavour`, `flavour_agents`, `list_flavour_names`) and `list_agent_profiles(flavour=)` filtering |
| `app/core/agent_md.py` | Parses single-file `*.agent.md` subagent definitions (`find_agent_mds`, `subagent_id_from_path`, `parse_agent_md` → frontmatter dict + Markdown body) |
| `app/core/flavours.py` | `FlavourManifest` (`agents`, `default_agent`, `policies`, `shared_policies`, `persona`) + `load_flavour()` — the bundled `chat`/`research`/`safe` flavours (folder-per-flavour: `app/flavours/<name>/flavour.yaml` + sibling `persona.md`) and any project/user override |
| `app/core/flavour_runtime.py` | Flavour-core: the process-level active flavour (`set_active_flavour`/`active_flavour`) + `flavour_overrides(agent_id, filename)` (in-memory `shared_policies`+`policies` merge, scope-only — never writes a file) |
| `ziro/spec.py` | Phase 3: `AgentSpec`/`ToolConfig`/`Guardrails`/`PluginConfig` — the frozen object tree `create_agent` builds and `ziro.profiles.load` parses YAML into |
| `ziro/profiles/` | Phase 3: `load(agent_id_or_path) -> AgentSpec` (YAML→spec) + `SpecProfile` (spec → `AgentProfile` duck-type; carries `extra_tool_entries()` / `guardrail_backend_objects()` injection hooks) |
| `ziro/plugins/discovery.py` | `apply_plugin_gate(ids, gate)` + `effective_active_ids(tid, *, gate=)` — the plugin activation walk and its policy filter; also `_resolve_plugin_gate(profile)` (moved here from `runtime/runner.py` to break a circular import; re-exported there for back-compat) |
| `ziro/plugins/marketplace.py` | `register_preapproved(gate)` — auto-register `preapproved_marketplaces` fetch origins (discovery-only; no consent skip, no trust) |
| `app/llm/adapter.py` | `LLMAdapter` ABC wrapping a LangChain `Runnable` — `invoke`/`ainvoke`/`stream`/`astream`, `bind_tools()` (returns new instance), `context_window()`/`max_output_tokens()`/`supports()`, classmethod `build()` |
| `app/llm/models.py` | Normalized provider contracts — `Connection`, `GenParams`, `ConnectionResolver`/`CapabilitySource` protocols, `ProviderSpec` |
| `app/llm/registry.py` | Central provider registry — `_PROVIDERS`, `get_provider()` (unknown → `ValueError`), `build_adapter(provider, *, model, ...)` (resolves connection via the provider's own `ConnectionResolver`); `DEFAULT_PROVIDER = "openrouter"` |
| `app/llm/capabilities.py` | Provider-neutral capability facade — `list_models`/`get_context_length`/`get_max_completion_tokens`/`supports_parameter`/`supports_multimodal`, dispatched by provider (`provider=None` → default) |
| `app/llm/providers/openrouter/` | The live provider, self-contained: `adapter.py` (`OpenrouterAdapter` + OpenRouter kwargs-gating), `catalog.py` (the `/models` client — `ModelSpec`/disk cache/`list_model_ids`/`supports_parameter`/… — **plus** `OpenRouterCapabilities`/`CAPABILITIES`), `connection.py` (`OpenRouterConnection`), `__init__.py` (`PROVIDER` descriptor) |
| `app/llm/providers/anthropic/` | Live registered provider (`stub=False`): `adapter.py` wraps `langchain_anthropic.ChatAnthropic` (forced `max_tokens`, reasoning→`thinking`, forwards `base_url`/`headers` when set), `catalog.py` live `/v1/models` + documented context/max fallback, `connection.py`, `__init__.py` `PROVIDER` |
| `app/llm/providers/openai/` | Live registered provider (`stub=False`): `adapter.py` (`OpenAIAdapter`) wraps `langchain_openai.ChatOpenAI` (forwards `base_url`/`headers` when set — doubles as a custom-provider engine), `catalog.py` `/v1/models`, `connection.py` (`OPENAI_*`), `__init__.py` `PROVIDER` |
| `ziro/llm/custom.py` | Dynamic custom providers from `~/.ziro/custom_providers.json`: `register_custom_providers` (one `ProviderSpec` per label, reusing a native adapter by `style`), `CustomCapabilities` (live `/models` fetch + 24h disk cache + typed fallback), `CustomConnection`, `save_/commit_custom_provider` (wizard entry points, single-place validation); tolerant — never fatal, never shadows a built-in |
| `ziro/core/paths.py` | `PROJECT_ROOT` + resolved dirs (`AGENTS_DIR`, `DATA_DIR`, `SKILLS_DIR`) anchored to the repo root; `workspace_key()`, `resolve_project_dir()`, `memory_layers()` (+ `_git_main_worktree()`), `resolve_scratch_dir()` — the project-memory/scratchpad keying seam, every function taking `workspace:` as an explicit param rather than reading cwd |
| `ziro/state/projects_index.py` | `~/.ziro/projects.json` — `register_project`/`lookup_path`/`list_projects`, a `key -> {path, last_seen}` index mirroring `threads_index.py`; rebuildable, never a source of truth |
| `ziro/memory/project_memory.py` | File-based per-project memory: `Fact`, `read_facts()` (layer-merged, child shadows parent), `write_fact()` (always layer 0), `forget_fact()`, `render_index()` (derived `name — description` index, no stored file) |
| `ziro/fs/scratch.py` | The `tmp://` seam: `is_scratch_uri()`, `resolve_scratch_path()` (confine + escape refusal), `scratch_size_bytes()`, `clear_thread_scratch()`, `gc_sweep(ttl_days)` |
| `app/compaction/node.py` | `make_compaction_node()`, `pick_split()` — orphan-safe boundary split + `RemoveMessage` emission |
| `app/compaction/window.py` | `resolve_context_window` / `resolve_output_budget` / `usable_input_budget` / `trigger_tokens` / `target_tokens` |
| `app/compaction/summarizer.py` | `make_summarizer()` — folds a dropped span into the running summary (clean tool-free LLM) |
| `app/compaction/tokenizer.py` | `count_tokens` / `count_request_tokens` — token accounting for the trigger |
| `app/compaction/models.py` | `CompactionConfig` (policy) + `CompactionResult` (telemetry) |
| `app/memory/store.py` | `save_memory` / `load_memories` — user+agent-scoped long-term facts (`SqliteStore` dev / `PostgresStore` prod) |
| `app/memory/checkpointer.py` | Thread-level checkpoints — `AsyncSqliteSaver` dev / `AsyncPostgresSaver` prod (enables `--thread` resumption) |
| `app/rag/retriever.py` | `search_rag`, `search_skills`, `load_skill_ref` tools; lazy FAISS/PGVector loading with module-level cache |
| `app/rag/indexer.py` | Chunking (1000 tokens, 200 overlap), embedding (HuggingFace `all-MiniLM-L6-v2`), indexing |
| `skills/loader.py` | Walks `./skills/` for `SKILL.md` files; indexes them as the "skills" collection |
| `ziro/core/skills_catalog.py` | Classifies each reachable skill's source — `bundled` (shipped) / `workspace` (project `./skills/`) / `plugin` (surfaced by an installed plugin) — into `SkillInfo`; the `/skills` TUI modal (`app/tui/skills_panel.py`) and REPL list render the tag next to each name |
| `app/tools/registry.py` | `ToolRegistry` — unified source of truth for all tools; semantic + keyword search; `ToolDescriptor`; `expand()` (namespace tokens → concrete qualified names); `view(allowed)` restricted facade |
| `app/tools/meta_tools.py` | `search_tools`, `load_tools`, `list_tools`, `unload_tools` — the progressive-loading discovery surface |
| `app/tools/bootstrap.py` | `build_local_registry()` / `ingest_mcp_tools()` — startup wiring of local + MCP tools |
| `app/tools/mcp_client.py` | Connects to MCP servers from `mcp_servers.yaml`; fetches + allowlist-filters tools eagerly |
| `app/tools/indexer.py` | CLI (`python -m app.tools.indexer`) to re-index tool descriptions into the `tools` vector-store collection |
| `app/guardrails/` | `models.py`, `backends.py`, `evaluator.py`, `nodes.py`, `policy_loader.py` — policy-driven input/output guards |
| `app/subagents/` | F09: `models.py` (`SpawnPolicy`/`SubagentRunRef`/`SubagentRunResult`), `orchestrator.py` (`SpawnContext` + `on_subagent_done` sink, graph cache, `run_subagent`/`run_subagents`, child resolved via `get_subagent_profile`, rights intersection + namespace expansion, skill-scope threading, transcript persist/load, handoff extraction; background: `BackgroundSubagent` + `_SUB_BG` registry, `start/read/kill/count_background_subagent`, `close_subagent_bg`/`close_all_subagent_bg`), `tool.py` (`make_subagent_tools`, children enumerated from `.subagents/`; bg tools `spawn_subagent_bg`/`read_subagent_bg`/`kill_subagent_bg` when `enable_background`) |
| `app/webfetch/` | F-webfetch: `models.py` (`WebFetchConfig`), `tool.py` (`make_webfetch_tools` — `web_fetch`, SSRF guard, HTML→text). Gated by `webfetch_policy.yaml` `enabled` |
| `app/fs/` | Cross-platform file tools: `models.py` (`FsConfig` — `allow_write`/`max_write_bytes`), `tools.py` (`make_fs_tools` — `read_file`/`grep`/`glob_files`; `make_fs_write_tools` (F27) — `write_file`/`edit_file` under the separate `fs_write` namespace, `_resolve` path confinement). Pure stdlib. Gated by `fs_policy.yaml` `enabled` (on by default) |
| `app/hooks/` | F01: `models.py` (`HookEvent`/`HookSpec`/`HookContext`/`HookDecision`/`HookOutcome`), `registry.py` (`HookRegistry`), `runner.py` (`HookRunner`), `callables.py` (Python/shell callables), `guards.py` (`shell_loop_guard`, `verification_loop_guard` — repeated-failure-signature detection). Loaded via `hooks.yaml` |
| `app/permissions/` | F06: `models.py` (`PermissionPolicy`/`PermissionDecision`/`PermissionRequest`/`PermissionResume`), `policy.py` (`evaluate`), `gate.py` (`check_permission`/`redact_args`), `hook.py` (pre_tool wiring), `store.py` (durable grants) |
| `app/graph/interrupts.py` | Shared HITL interrupt module for F06 (`request_permission`)/F07 (`request_handoff`)/clarify (`request_ask_user_question`): `InterruptKind`, `raise_interrupt()`, `InterruptRequest`/`InterruptResponse`, `render_interactive()` |
| `app/handoff/` | F07: `models.py` (`HandoffConfig`), `tools.py` (`make_handoff_tools` — `request_handoff`). Gated by `handoff_policy.yaml` `enabled` |
| `app/clarify/` | `ask_user_question` core tool: `models.py` (`ClarifyConfig`), `tools.py` (`make_clarify_tools`). Gated by `clarify_policy.yaml` `enabled` (default on) |
| `app/tasks/` | F08: `models.py` (`Todo`/`TodoStatus`), `tools.py` (`make_todo_tools` — `write_todos`/`update_todo`, return `Command`), `reducer.py` (`ReplaceTodos`), `render.py` |
| `app/io/attachments.py` | F02: `AttachmentConfig`, `parse_attachments`, `to_image_block`, `build_human_message` (multimodal vs text-only via `supports_multimodal`) |
| `app/tools/mcp_manager.py` | F18: `McpManager` — live connect/disconnect/reconnect, persistent per-server sessions, tool re-ingest into the shared registry |
| `app/tools/mcp_models.py` | F18: `ServerStatus` (immutable snapshot), `ToolSpec` (peek), `OAuthConfig` (flow + endpoints/discovery) |
| `app/tui/theme.py` + `app/tui/themes/` | Theme palettes (`Palette`, ziro/carbon/nord/gruvbox, `discover_palettes`, live `set_active`, `to_textual_theme`/`to_rich_theme`); `app/core/ui_prefs.py` persists the pick |
| `app/tui/mcp_panel.py` | F17: `McpPanel` modal + `OAuthPromptModal` (device-code) — live MCP control over `McpManager` |
| `app/tui/widgets.py` | F12/F16: transcript, footer, todo/active-tools side pane, `ContextMeter` (context-usage gauge), `HeaderBar` |
| `app/tools/shell_models.py` | F10: `ShellConfig` (off by default; `DEFAULT_DENY` + `effective_deny`; sandbox validator; F27: `interpreter`/`bash_path`/`session`), `GateDecision`, `ExecMode` |
| `app/tools/shell.py` | F10: `ShellGate` (pure verdict), `_cap_shell_output`/`_scrub_env`/`_kill_tree`, async `make_shell_tool` (host + sandbox executors, `_prep` shared gate+env+scratch); F27: `_resolve_bash()` (Git Bash/WSL probing), `PersistentBashSession` (long-lived per-thread `bash -l`); background: `BackgroundShell` + `run_shell_bg`/`read_shell_bg`/`kill_shell_bg`, `_BG` registry reaped by `close_bash_session`/`close_all_bash_sessions`; durable bg (`persist_background`): file-redirect output, `ReattachedBackgroundShell`, `recover_bg_shells`, `list_background_shells`; `bg_shell_store.py` (file registry) + `procinfo.py` (psutil liveness/PID-reuse guard) |
| `app/tools/shell_audit.py` | F10: `log_intent`/`log_outcome` audit hooks → `data/audit/shell-audit.jsonl` (dev) + `tool_audit` table (prod) |
| `docker/pdf-sandbox/Dockerfile` | F10 sandbox image (`python:3.12-slim` + pypdf + reportlab) for `researcher_docker`; built via the `pdf-sandbox` compose service |
| `app/cli/` | Thin entry points: `chat_once`, `manage_agents`, `run_scenarios`, `show_graph`, `startup`, `guard_check`; `runner.py` (F12 `TurnRunner` shared turn core + `print_once`) |
| `app/commands/` | F14: `registry.py` (`Command`/`CommandRegistry`), `session.py` (`ChatSession`), `builtins.py` (`register_builtins`) — the user slash-command surface |
| `app/queue/` | F13: `inflight.py` (`InflightBuffer`), `worker.py` (`JobRegistry` store-mirrored + `WorkerPool`), `models.py` (`QueuedJob`/`QueueConfig`) |
| `app/voice/` | F11: `models.py` (`VoiceConfig`, default OFF), `backends.py` (`STTBackend`/`TTSBackend` protocols + local/cloud impls + factories), `pipeline.py` (`VoiceSession`, capture/playback) — audio imports all function-local |
| `app/tui/` | F12: `app.py` (`ZiroTUI`), `widgets.py` (transcript/footer/side pane), `modals.py` (`ApprovalModal`, `QuestionModal`), `styles.tcss` — Textual front-end over `TurnRunner`, import-guarded |
| `app/tui/store.py` | `UIStore` — single non-visual reactive state holder (identity/lifecycle/content/chrome) mounted on the App; single source of truth for session state |
| `app/tui/messages.py` | `SessionSwitched`/`BusyChanged`/`StartupTicked`/`StateChanged`/`UsageChanged`/`ThemeChanged` — the only vocabulary that mutates `UIStore` |
| `app/tui/demo.py` | `ScriptedRunner` (torch-free fake `TurnRunner`) + `build_demo_app()` — UI peek: `python -m app.tui.demo` / `textual serve "python -m app.tui.demo"` / `--real` |
| `app/onboarding/` | F28: `env_store.py` (layered `.env` read/write, `load_env_layers()`), `users.py` (MRU users registry; flavour-core: `last_flavour`/`set_last_flavour`), `threads_index.py` (per-workspace thread metadata + one-time checkpoint backfill; flavour-core: `flavour` field on `record_turn`/`threads_for`, `_migrate_legacy_index()` safe `.bak` fresh start), `flow.py` (`FlowState`/`compute_steps()`/`finalize()`; flavour-core: `Step.FLAVOUR`/`apply_flavour_choice`), `prompts.py` (console renderer; flavour-core: `_flavour_console`), `validate.py` (`check_openrouter_key`) — torch-free, **config-free** (never imports `app.core.config`) |
| `app/tui/screens/` | F28: `wizard.py` (`WizardScreen` — key/model/theme/advanced sections; `SettingsScreen` — theme + settings, live-swappable), `pickers.py` (`UserPickerScreen`/`ThreadPickerScreen`/`AgentPickerScreen`/`FlavourPickerScreen` — the latter used by the launch flow only; flavour is not switchable mid-chat) — the first-run flow and the in-chat `/user`/`/thread`/`/agent`/`/settings` commands |

### Planning docs

`docs/planning/` holds detailed implementation plans for the features (multimodal input, self-improving memory, subagents, hooks, message retry, human handoff, task/todo execution, tool permissions, shell execution, bash-parity shell + write_file). Shell execution (F10) and bash-parity/`write_file` (F27) have **shipped** — host + sandbox `run_shell`, cross-platform bash interpreter, mutating `fs_write` tools. See `ROADMAP.md` for sequencing, `docs/planning/README.md` for the index, `docs/audit-log.md` for the shell audit sink + sandbox launcher templates, and `docs/superpowers/` for the reactive-TUI, LLM-adapter, and `ask_user_question` design docs.

See `docs/superpowers/specs/2026-07-14-plugin-config-design.md` and
`docs/superpowers/plans/2026-07-14-plugin-config.md` for the plugin policy gate.