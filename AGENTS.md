# AGENTS.md

Project instructions for any coding agent working in this repo (Claude Code,
Codex, Cursor, Copilot, ziro itself). This is a **map + gotchas**, not a
design-doc mirror — deep rationale lives in `docs/` (`docs/planning/`,
`docs/superpowers/{specs,plans}/`). Feature IDs like F09/F27 index those docs.
`CLAUDE.md` is a pointer at this file; human contributor docs are in
`CONTRIBUTING.md`.

**Path convention in this file**: `ziro/<x>` means the on-disk file
`packages/ziro-core/src/ziro/<x>` (the engine, import package `ziro`). `ziro_cli/<x>`
means `packages/ziro-cli/src/ziro_cli/<x>` (the CLI front-end: `main.py`, `cli/`,
`commands/`, `tui/`, `onboarding/`; import package `ziro_cli`).

## Gotchas (hard-won, don't relearn)

First, because this file is size-capped at ingestion and these are the expensive ones to rediscover.

- **There is no `app` package any more** (F48). Engine code is `ziro.*` under
  `packages/ziro-core/src/ziro/`; the CLI front-end is `ziro_cli.*` under `packages/ziro-cli/src/ziro_cli/`.
  `ziro-core` must never import `ziro_cli`. Old `app.<pkg>:fn` dotted paths in hooks.yaml are mapped to
  `ziro.<pkg>` by `ziro/hooks/callables.py`; nothing else resolves `app.*`.
- **Never write stdout/stderr from the graph bg thread** — froze the TUI (an `/agent` switch).
- **UI snapshots are Linux-only** (see TUI section). `.vscode/launch.json` regen needs empty `ZIRO_HOME`.
- **`RunnableConfig` injects ONLY when annotated exactly `RunnableConfig`** — `| None` silently disables
  it; tests pass config as the 2nd `invoke` arg.
- **Provider and model resolve as ONE pair**, never independently (a split caused a 404).
- **Usage (F62)** reads the running graph's `configurable.thread_id` at model completion.
  Callback metadata can keep the parent's ID in a child graph. For calls that lose the graph
  context, use `background_call(thread_id)` in the worker. Changing model config can change
  the cache routing key or tracing.
- **A subagent evaluates its OWN F06 policy** — a HITL-gated parent must not allow a shell/write child.
- **`agents/solver/` and `agents/tester/` are config-only folders**, not selectable agents.
- **`ziro_cli/onboarding/` must stay config-free** — importing `ziro.core.config` freezes env at import.
- **No em-dashes in user-facing text.**
- **Never upgrade an install in place.** Windows locks a running image, so pip's uninstall step could
  not replace the `ziro.exe` it ran from (`WinError 32`, leaving a `~iro` dist-info). Each release now
  gets `~/.ziro/versions/<v>` and the `current` pointer is flipped after it verifies
  (`ziro/core/install_layout.py`, `ziro_cli/cli/upgrade.py`). Shims resolve the pointer at run time, so they
  are never rewritten: `cmd.exe` and `sh` read a script by byte offset while executing it.
- **MCP**: per-call invocation timeout in `mcp_client.py` (slow remote once froze turns);
  `_PrintCapture.fileno()==-1` + mcp import-time errlog default once killed stdio spawns under Textual.
- **Strong typing** — replace declared `Any` with the concrete inferred type; keep `mypy .` green.
- **Synthetic user-role messages** (`reprompt_nudge`, `budget_nudge`, `ziro_media_followup`, `ziro_ref_inline`,
  `ziro_monitor_wake`) are not the user. **Turn-boundary scans** (the latest real user message, a turn start,
  a per-turn budget, the turn reply) use `is_turn_boundary_human` (`ziro/graph/state.py`), which skips these
  AND steers (`ziro_steer`, F58): a steer continues the running turn, so it never starts one.
  **Content scans** (compaction, memory extraction, export, replay, titles) use `is_synthetic_human` and keep
  a steer, which is content, not a boundary. A monitor wake (D101) is synthetic but IS a turn start
  (`is_turn_start` returns True for it): the context must refresh so the model reads the monitor output.

## Commands

```bash
uv sync                                    # install deps (incl. local guardrail backends)
uv sync --group voice-local                # + faster-whisper STT + Piper TTS (optional F11 local voice)
ziro                                       # first run: in-TUI setup wizard → user/thread/agent pickers → chat
ziro setup                                 # re-run the setup wizard (prefilled)
ziro login [provider] | ziro logout [provider]  # sign in / out (key from a hidden prompt or stdin, never argv)
ziro upgrade [--version v|--list|--rollback]  # build the release in ~/.ziro/versions/<v>, then flip the `current` pointer
ziro config doctor [--json] [--project DIR]  # every problem in every config file Ziro reads (exit 1 on errors)
python -m ziro_cli.main --user <U>                     # start chat (Textual TUI on a TTY; rich REPL otherwise)
python -m ziro_cli.main --user <U> --agent <A>         # start with a specific agent
python -m ziro_cli.main --user <U> --flavour <F>       # scope to a flavour (chat|development|engineering|research|safe)
python -m ziro_cli.main --user <U> --thread <T>        # resume session
python -m ziro_cli.main --user <U> --no-tui            # force plain rich REPL (F12)
python -m ziro_cli.main --user <U> --voice             # push-to-talk voice I/O (F11; needs voice_policy.yaml)
python -m ziro_cli.main --user <U> -p "<MSG>" [--json] # F12 headless: one turn → reply (bare -p reads stdin); exit 3 = step limit
python -m ziro_cli.cli.chat_once --user <U> --message <MSG> [--agent <A>] [--json]   # single-shot
python -m ziro_cli.cli.chat_once --user <U> --agent <A> --message <MSG> --submit     # F13: enqueue bg job
python -m ziro_cli.cli.chat_once --user <U> --status <JOB_ID|all>                     # F13: poll / list jobs
ziro agents list|add|remove|enable|disable|set-default|set-model ...
ziro agents add-subagent <A> --tools a,b --namespaces rag --skills x  # → .subagents/<id>.agent.md
ziro agents remove-subagent <A>
python -m ziro_cli.cli.guard_check         # smoke-check the guardrail backends
ziro plugin list|install|update|remove|enable|disable|info|config ...   # Track J plugins (consent-gated; --yes|--safe; config prompts on a TTY)
ziro plugin validate <dir> [--strict] [--json]   # read-only check of a plugin or marketplace dir (exit 1 on errors; --strict: warnings too)
ziro plugin marketplace add|list|remove|search|auto-update|accept|decline ...  # F35 registry; `accept` needs --yes off a TTY
python -m ziro_cli.main --plugin-dir <dir|zip> ...   # session-only plugin (repeatable; ZIRO_PLUGIN_DIRS; `ziro plugin ...` honours only the env)
python -m ziro_cli.cli.run_scenarios       # replay scenario files in tmp/
python -m ziro.rag.indexer <path>          # index docs (dir, .txt, or .pdf)
python -m ziro.skills.loader               # build + count the skills keyword index (optional; searches self-build)
python -m ziro_cli.cli.startup             # F24: pre-cache embeddings + spaCy + Llama Guard (launches go HF-offline)
python -m ziro_cli.cli.show_graph          # visualize graph (ASCII; --format mermaid|png)
python -m ziro_cli.tui.demo                # scripted TUI demo (torch-free); textual serve for live browser demo
mypy .                                     # type check
uv run pytest tests/e2e -m e2e             # local-only PTY e2e (tui-test >= 0.1.0 + langfuse creds); ZIRO_E2E_LIVE=1 adds the live-web research flow
uv run pytest tests/e2e/test_coding_agent.py -m e2e -n 4   # coding-agent regressions (-p + TUI); ZIRO_E2E_PROVIDERS=openrouter,OpenCode, ZIRO_E2E_REPEAT=N
ZIRO_E2E_BIN=installed uv run pytest tests/e2e -m e2e   # same, against the installed `ziro` on PATH (default: this checkout via uv run)
uv run pytest tests/e2e/hermetic -q [-n 4]  # hermetic PTY e2e: real ziro (TUI/REPL/-p/plugin CLI) vs a local scripted OpenAI-compatible model; no key, no network, ~1 min; marker e2e_hermetic (+e2e), skips without tui-test; see tests/e2e/hermetic/README.md
pytest tests/test_*_snapshots.py --snapshot-update   # regen SVG baselines after UI change — RUN ON LINUX (see UI snapshots)
docker compose up -d [searxng|pdf-sandbox] # PostgreSQL+pgvector (prod); optional SearXNG; F10 sandbox image
```

## Evals

**Harness benchmarks** (SWE-bench Verified, Terminal-Bench) run through Harbor: `evals/harbor/ziro_agent.py` is a Harbor installed agent that installs wheels of the checkout in the task container and runs `ziro -p` with one model pinned across every tier and a fresh `ZIRO_HOME` under `/logs/agent`; `--ak subagents=false` is the no-subagents arm; `--ak code=mixed|only` the tools-from-code arms (never run yet); `evals/harbor/report.py` summarizes job dirs. Harbor lives in its own venv (Python 3.12/3.13), so `harbor` imports are ignored by mypy. Usage: `evals/harbor/README.md`.

`./scripts/eval-smoke.ps1 tui` (`./scripts/eval-smoke.sh tui` on Linux/macOS; both are thin wrappers, the tiers live in `tests/evals/smoke.py`) drives the real TUI path with actual permission gating, recovers the trace from the checkpointer by pinned thread id, and scores deterministic cases first with the judge only on the residual. Three cheaper tiers (`tier0`/`tier1`/`tier2`) run offline re-scoring, sliced agent tests, or full sweep respectively. Multi-turn goldens live in `.dataset_multiturn.json` and carry a `harness_turns[]` list (not `turns[]`, which is a real `ConversationalGolden` field the `-p` simulator seeds from). Set `ZIRO_EVAL_DATASET` to point the TUI tier at that dataset; the loader renames `harness_turns` to `turns`, drops the prose-only scenarios (no `input`, no turns) that only the `-p` path can drive, and the tier drives each turn on one resumed thread scoring per turn, so a HITL approval in turn 1 can gate an effect that turn 2 depends on.

## Repo layout — two workspaces, never cross-import

Python (`pyproject.toml`+`uv.lock`, `[tool.uv.workspace] members=["packages/*"]`) and
JS/TS (`pnpm-workspace.yaml`+`turbo.json`) are managed independently.

```
apps/docs/                     # @ziro/docs — Mintlify docs (docs.ziro-agent.com); docs.json OWNS the sidebar
apps/web/                      # @ziro/web — Next.js landing (ziro-agent.com)
apps/launch-video/             # @ziro/launch-video — hand-drawn launch film (`line/`) + og image; masters stay outside the repo
packages/ziro-core/src/ziro/   # the Python engine (import pkg `ziro`; uv workspace member, own pyproject/wheel)
packages/ziro-core/src/ziro/skills/  # bundled SKILL.md files (read by path) + the skills index loader
packages/ziro-cli/src/ziro_cli/      # the CLI front-end (main.py, tui/, commands/, onboarding/, cli/)
pyproject.toml                 # virtual workspace root: publishes nothing; dev groups + tool config
```

- **The settings skill ships with Ziro**: `ziro/skills/configuring-ziro-agents/` is the only copy;
  `.claude/skills/configuring-ziro-agents/` just points to it. A new or changed setting, default or hook event
  goes in its `sections-*.md` (and an example if people will ask for it); `tests/test_settings_skill.py` fails otherwise.
- **Two dists, both `packages/*` members: `ziro` (`packages/ziro-cli`) and `ziro-core`.** The root is a
  virtual workspace. `packages/ziro-cli/README.md` is a copy of the repo README (hatchling can't read
  outside the member); `tests/test_cli_readme_sync.py` enforces it. `ziro-core` never imports
  `ziro_cli`, so a new front-end (e.g. F49 `ziro-acp`) can be a `packages/*` member depending on
  `ziro-core` alone, without the TUI stack. If it publishes as its own dist, add it to `OWN_DISTS`
  in `ziro_cli/cli/upgrade.py` and the install scripts. Each front-end's `__init__` must call
  `configure_hf_offline()` before anything imports HF (the flag freezes at first import).
- **Install scripts** live ONLY in `apps/web/public/install.{sh,ps1}`, served as `text/plain`
  (`apps/web/next.config.ts`) so `curl … | bash` works. Not in docs (Mintlify blocks `.sh`) or `scripts/`.
- **JS scripts**: `pnpm dev|build|check` fan out through turbo; `pnpm docs` runs docs alone.
- **Phase 3 code-first API**: `ziro.create_agent(...)` (`ziro/agent.py`) builds an agent from pluggable
  objects (`LLMAdapter`/`GuardrailBackend`/`BaseTool`/`BaseStore`/…) via the frozen `AgentSpec` tree
  (`ziro/spec.py`); `SpecProfile` adapts a spec to the `AgentProfile` duck-type;
  `ziro.profiles.load(<id-or-path>)` parses YAML → `AgentSpec`. SDK agents are hermetic: no project
  config layers, no flavours, plugins/project-memory default OFF.

## Runtime modes (by `DATABASE_URL` env)

- **Dev** (unset): `SqliteStore` (`./data/memories.db`) + `RetainingSqliteSaver` (`<data dir>/checkpoints.db`), FAISS.
  The data dir (`paths.resolve_workspace_data_dir`) of a project is `~/.ziro/projects/<key>/data` (`data.location: home`,
  the default), never `<project>/.ziro/data`: a chat saved in the folder can carry approvals (grants, pending calls, a
  turn marker, spawn records) and a clone can ship one. `project` keeps it in the folder: from `ZIRO_DATA_LOCATION`
  (process env only, `env_store._PROCESS_ONLY_ENV`) always, from the user's own `~/.ziro/settings.yaml` only in a
  trusted folder; a project's settings never set it. Rows saved outside the data dir (spawn records, tool journal,
  subagent transcripts, leases) are tagged with `paths.data_identity()`, the in-folder path in either mode, so a chat
  copied home (`ziro/state/chat_copy.py`, the launch question, `ziro config copy-chats`) keeps matching them.
  The saver (`memory/checkpointer.py`, #241) keeps only each turn's end once the next turn starts (resume
  reads the newest row, fork reads turn ends), deletes `<id>::sub::*` with the thread, and sweeps + VACUUMs
  an older DB once (`PRAGMA user_version`). Subagent children run `durability="sync"` for crash recovery and are deleted after the run.
- **Prod** (set): `PostgresStore` + `AsyncPostgresSaver`, PGVector.

## Agent loop (`ziro/graph/graph.py`)

```
input → [input_guard] → [compaction] → agent node → LLM w/ tools → DynamicToolNode → back to agent
                                            ├─ empty reply → reprompt (MAX_EMPTY_REPROMPTS)
                                            ├─ empty persists → reply_fallback
                                            └─ done → [output_guard] → final
```

Guards toggle via `guardrails_policy.yaml`, compaction via `compaction_policy.yaml` — conditional nodes.
A guardrail block routes to END with a refusal, no LLM call. The agent node injects long-term memories +
persona + running compaction summary into the system prompt each call.
`<env>` (cwd, platform, shell, date, tz) closes the system prompt, rendered from the frozen `context["env"]` pin (`context/env.py`, `EnvProvider`); a later change arrives once as a `## Environment (changed)` tail note via `env@tail`; compaction re-pins.

## Multi-agent + flavours

- **Per-agent folders** `ziro/agents/<id>/`: self-contained `agent_config.yaml`, `tool_policy.yaml`,
  `mcp_servers.yaml`, `guardrails_policy.yaml`, `compaction_policy.yaml`, `permissions.yaml`,
  `modes_policy.yaml`, `meta.yaml` (`name`/`description`/`enabled`/`model`/`provider`), plus optional
  policy files below. Missing file → built-in defaults. Resolution most-specific-first:
  `<project>/.ziro/agents/<id>/` → `~/.ziro/agents/<id>/` → bundled. Per-agent **on/off** (`enabled`),
  **model** (`meta.yaml model`, else `OPENROUTER_MODEL`), **provider** (`meta.yaml provider`, else
  `ZIRO_LLM_PROVIDER`, else the first of openrouter/anthropic/openai with a key; no bundled agent pins one).
  `ziro agents ...` writes only the user layer (`~/.ziro/agents/<id>/settings.yaml`), never the package.
- **Consolidated config**: the **bundled agents now ship as one
  `agents/<id>/settings.yaml`** (sections keyed by the file stem minus `_policy`:
  `shell`, `permissions`, `tools`, `meta`, ...). `AgentProfile._section` dual-reads
  **per layer**: at each layer it takes that layer's `settings.yaml` section if
  present, else its legacy split file, deep-merged project > user > bundled. So
  split `*_policy.yaml` still work AND a project split file overrides a bundled
  settings section. Note the merge is deep (a partial override inherits unset
  keys from lower layers), not wholesale replace. Host-resource
  knobs lift to a **layer-root** `settings.yaml`: `resources:` (subagent fan-out,
  job pool, scratch/bg-shell GC - instance wins, per-agent fallback, see
  `core/resources.py`), a `security:` floor (`fs_deny_paths`, extend-only: every layer's list adds up) and
  `skills.ref_extensions` (file types `load_skill_ref` may list/read; ignored from an
  untrusted project). MCP
  server defs live in a shared layer-root `mcp.servers` catalog; per-agent `mcp` is
  a selector (`enable`/`deny` + inline). `ziro migrate-config` folds split files.
  Design: `docs/superpowers/specs/2026-07-31-config-consolidation-design.md`.
- **Config JSON Schemas** (`ziro/schemas/`, `ziro schema`): generated from the config models into
  `apps/web/public/schemas/v1/` (the only copy, served at `ziro-agent.com/schemas/v1/`). After changing
  any config model run `ziro schema --write` and commit; `tests/test_config_schemas.py` fails on drift.
  `v1` is additive-only. Schema strictness (`additionalProperties: false`) is schema-side; runtime stays
  `extra="ignore"`. Every config YAML writer goes through `settings_io.dump_config`, which writes the
  `yaml-language-server` modeline that `yaml.dump` would drop; `tests/test_config_writers.py`
  fails on a writer that bypasses it. `settings_io.write_section`/`fold_agent_dir` write ATOMICALLY under
  `state.fileio.file_lock` (the read, the merge and the write all under the lock), and the lock FILE lives
  OUTSIDE the tree it protects (`settings_io.settings_lock_path` → `<user root>/locks/`): a lock file inside a
  hashed project `.ziro` tree would change its trust hash and silently revoke the project's trust.
  `meta`, `persona`, `tools`, `mcp`, `plugins`, `registry.yaml` and the layer-root `security` / `skills` load through models (`ziro/core/agent_models.py`,
  `ziro/tools/mcp_models.py`) via `validate_lenient` (bad value = default + a `ziro.config` warning; an
  MCP server with invalid `auth` is dropped whole). The MCP runtime still takes plain dicts:
  `server_dicts()` converts. Flavour overlays stay raw dicts, pruned per section at use
  (`prune_overlay`); themes load through `PaletteModel`. No published schema is an open placeholder.
  `ziro config doctor` (`ziro/config_doctor/`) validates every config file with the same models, strict about
  unknown keys, and states each problem's runtime effect; its effect table (`effects.py`) must change with the loaders. Design: `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md`.
- **Manifest** `ziro/agents/registry.yaml` holds only `default`. Disabled default → first enabled.
- **Shipped agents**: `default` (autonomous Generalist; `web_search`+`fs_write` core, HITL-gated
  writes/shell), `researcher` (host shell + web, autonomous). Flavour teams: **engineering** `product_manager`/
  `architect` (read-only: `permissions.yaml` denies `fs_write:*`+`shell:*`) + `coder` (full autonomous
  build); **development** = the same team opening on `coder` (the coding-agent flavour; engineering opens
  on the PM, who cannot write); **research** `analyst` (autonomous host shell) + `writer` (shell denied,
  writes allowed). `coder` ships `tools.recursion_limit: 400` (the per-turn step bound; unset = 80,
  `ZIRO_RECURSION_LIMIT` overrides) with round budgets 150/190 and `child_recursion_count_default: 120`.
- **Gotcha — `agents/solver/` and `agents/tester/` are NOT agents.** They are `enabled: false` config-only
  folders that exist so the same-named *subagents* resolve a `permissions.yaml` through the layer walk
  (subagent profiles have `config_dir=None`, but per-file resolution still checks `agents/<id>/<file>`).
- **`AgentProfile`** (`ziro/core/agent_profiles.py`) resolves per-agent config with root fallback;
  `select_profile()` picks which agent runs + enforces `enabled`; `list_agent_profiles(flavour=)` /
  `all_/get_agent_profile` enumerate. Subagents: `all_/list_/get_subagent_profile` from `.subagents/`.
- **Memory isolation** keyed `("memory", user_id, flavour or agent_id)` — a flavour shares one store
  across its agents (`ziro/graph/nodes.py`, `save_memory` tool). No flavour → falls back to `agent_id`.
- **Flavours** = top-level container chosen ONCE at launch (before user/agent/thread), scoping visible
  agents + threads + one shared memory + a policy overlay. Bundled: `chat`/`engineering`/`research`/`safe`.
  Folder `ziro/flavours/<name>/` = `flavour.yaml` + optional `persona.md`. `persona.md` becomes the
  **dominant voice** for member agents (`compose_soul` in nodes.py, top-level turns only). Modules
  `ziro/core/{flavours,flavour_runtime,flavour_apply}.py`. **Not switchable mid-chat** — no `/flavour`
  command (in `RETIRED_COMMANDS`); relaunch to change. `--flavour` on `main.py`/`chat_once.py`;
  `Step.FLAVOUR` between USER and THREAD. Threads carry a `flavour` field; every picker filters by it.
  Design: `docs/superpowers/specs/2026-07-05-flavour-{core,persona}-design.md`.

## Execution modes (`ziro/modes/`, `modes_policy.yaml`)

Per-agent, config-driven overlay **on top of** the F06 permission layer — modes only re-shape
`deny`/`ask`/`allow` globs, no graph-topology or `AgentState` change. `ModeSpec` presets:
`passthrough`/`readonly`/`confirm`/`auto`/`accept_edits`, each with a `note` injected into the system prompt and a
`badge_color` the TUI renders. Shipped in `agents/default/modes_policy.yaml`: `normal` (passthrough),
`plan` (readonly + `plan_gate`, `exec_mode: ask`), `auto` (no confirmation), `ask` (confirm per call).
`plan_gate: true` registers `exit_plan_mode(plan=…)` — calling that tool is the ONLY approved exit from
plan mode; a plan written as prose strands the turn. `mutating_globs` (default `fs_write:*`, `shell:*`)
defines what `readonly`/`confirm` clamp. Enforcement lives in `ziro/permissions/mode.py`.
A subagent runs the parent's mode unless its file sets `permissionMode` (`child_mode_token`: a parent `readonly`
pins it, a parent `auto` gives it `auto`, `bypassPermissions` is ignored, an untrusted project's value only
tightens); `run_subagent` passes `parent_mode`/`child_mode`/`child_mode_untrusted` in the child config.
A child's hook runner (`build_hook_runner(top_level=False)`) folds in native hooks, the root's trusted plugin hooks and
code hooks (those two only for `CHILD_HOOK_EVENTS`) and the file's `hooks:` block; `get_child_graph` keys on all of
them. A file `Stop` hook runs as `SubagentStop`. Hook input in a child carries the run id as `agent_id` and the root's
`session_id`.

## Progressive tool loading

Three tiers: **core** (bound every turn, `tool_policy.yaml core_tools`), **meta** (always bound:
`search_tools`/`load_tools`/`list_tools`/`unload_tools`), **deferred** (registered but not bound until
`load_tools([...])`). Discovery: `search_tools("kw")` → `load_tools([...])` → call. Activated tools
persist for the thread (`max_active`, LRU evict). Tracked in `AgentState.active_tools`.

## Tools available to the LLM

| Tool | Tier / ns | Purpose |
|---|---|---|
| `search_rag(q)` | Core | Semantic search over indexed docs |
| `search_skills(q)` / `load_skill_ref(skill,file)` | Core | Search SKILL.md; load a skill's ref file on demand |
| `save_memory(content, scope?, name?, desc?)` | Core | Persist a fact; `scope="user"` (store) or `"project"` (file) |
| `load_project_memory(name)` | Core | Load a project-memory fact body by name |
| `write_todos` / `update_todo` | Core (`tasks`) | F08 todo list; returns `Command`; renders in TUI side pane |
| `request_handoff(reason)` | Core (`handoff`) | F07: pause turn for a human, inject their reply |
| `ask_user_question(qs)` | Core (`clarify`) | Pause to ask 1-4 structured questions |
| `system_info(sections?)` | Core (`system`) | Read-only host facts (time, OS, shell, workspace, resources, locale); identity only with `system_info_policy` `include_identity` |
| `exit_plan_mode(plan)` | Core, when `plan_gate` | The only approved exit from plan mode |
| `search_tools`/`load_tools`/`list_tools`/`unload_tools` | Meta | Progressive-loading discovery surface |
| `spawn_subagent(id,task,background?)` / `dispatch_subagents(tasks)` | Deferred (`subagent`) | Delegate isolated subtask; fan-out gated by `enable_parallel` |
| `read_subagent(handle,wait_s?)`/`kill_subagent(handle)` | Companion (`subagent`) | Read (or wait on) / stop any child run regardless of how it started. Bound or loaded automatically alongside `spawn_subagent`/`dispatch_subagents` (`registry.COMPANIONS`) |
| `get_subagent_transcript(run_id)` | Deferred (`subagent`) | Pull a past child run's full transcript (capped) |
| `web_fetch(url)` | Deferred (`webfetch`) | Fetch http/https, cleaned text, SSRF-guarded |
| `web_search(q, max?)` | Deferred (`websearch`) | Ranked results; backend `duckduckgo` (keyless) or `searxng` |
| `run_shell(cmd, background?, cwd?)` | Deferred (`shell`) | Host/sandbox shell (see Shell section for the gate chain) |
| `read_shell(handle, wait_s=0)`/`kill_shell(handle)` | Deferred (`shell`) | Read/stop any shell run regardless of how it started (see Background execution); `wait_s` (cap `MAX_READ_WAIT_S`, 600) blocks until it finishes, the one way to wait (no `sleep` polls) |
| `read_file`/`grep`/`glob_files` | Core (`fs`) | Read numbered lines / regex search / glob; path-confined, binary-safe |
| `git_diff` | Core (`fs`) | Read-only `git status --short` + diff vs HEAD under a path, so a shell-less child (`reviewer`) can review a change. Denied paths are dropped from both; `core.fsmonitor` off and `--no-ext-diff --no-textconv`, so a repo's own git config runs nothing |
| `write_file`/`edit_file` | Deferred (`fs_write`) | F27 mutating writes, byte-capped. Separate ns so F06 `ask`s on writes |
| `lsp:definition` / `references` / `hover` / `document_symbols` / `workspace_symbols` / `implementation` / `call_hierarchy` | Deferred (`lsp`) | Read-only code intelligence from trusted plugin LSP servers; registered only while a server is active and the agent can read files |

Each subsystem has a matching `<ns>_policy.yaml`. `/tasks` lists a thread's running bg tasks
(shells + subagents); read-only, safe mid-turn.

## Background execution

Background execution is one tool per surface, not a foreground/background pair.
`run_shell(command, background=False)` and
`spawn_subagent(agent_id, task, background=False)` both register their run at
birth, then either return a handle or await it up to `timeout_s`. Read and stop
any run with `read_shell` / `kill_shell` and `read_subagent` / `kill_subagent`,
whether or not it was started in the background.

**`-p` behaves like the TUI** (`TurnRunner(tui_parity=True)` from `print_once`): it sets
`configurable["interactive"]`, so runs detach and escalate exactly as in the TUI, and after the
turn `_drain_background` runs the same `auto_reinvoke` follow-up turn the TUI injects. Trusted
plugins stay active and a turn awaits the in-flight MCP connect in both front-ends. Only an `ask`
differs (no human, so denied; `--mode auto` is the no-confirmation analog). The "headless" rules
below now apply to **unattended queue jobs** (`WorkerPool`, `interactive=False`, no parity).

Routing is config-first. `shell_policy.background` and
`subagent_policy.background` take `auto | always | never`: `auto` honors the
model's `background` param, `always` and `never` override it. A foreground run
that outlives `timeout_s` is not killed under `auto`; it keeps running and its
handle comes back instead. Headless has no event loop past turn end to poll a
handle with, so a headless foreground run that hits that same timeout is
always killed, on both surfaces, never escalated. The two surfaces differ on
an EXPLICIT `background=True`, though: subagents always block headless (no
detach survives turn end regardless of the param), while a shell still
detaches on an explicit `background=True` even headless, because the loop
lives for the rest of the turn and `read_shell` can still poll it there.

## Subagents (F09) — context isolation by delegation

Parent spawns a child via `spawn_subagent`: a fresh `build_graph` on a namespaced thread
(`{parent}::sub::{id}::{n}-<12 hex>`) with its own persona, empty history, **restricted** toolset, folding back
one compact `ToolMessage`. Reuses `AgentProfile`+`build_graph` (`ziro/subagents/orchestrator.py`,
process-lifetime graph cache keyed `(agent_id, permission_fingerprint)` plus the project trust hash, so a revoke recompiles).

- **Single-file defs** `ziro/agents/.subagents/<id>.agent.md` (frontmatter + Markdown body = system_prompt;
  parsed by `ziro/core/agent_md.py`). Frontmatter: `name`/`description`/`enabled`/`model`/`soul`, tool
  surface (`tools:` qualified + `ns:*`, `namespaces:` bare), scoped `skills:` allowlist. Dot-prefixed dir
  → **spawn-only, never in the picker**. Shipped: `scout`, `solver`, `reflector`, `reviewer`, `planner` (read-only),
  `tester` (shell+fs_write), `doc_writer` (fs_write), `fact_checker` (read+web), `summarizer` (read-only).
- **Tool resolution**: child gets the tools its file declares (`tools`/`namespaces`), or the parent's current
  ones when it has neither key, minus `disallowed_tools`. A declared tool the parent does not hold is judged by
  the spawn ceiling (`declared_not_held`): parent verdict `ask`/`deny` or its `denylist` withholds it. Plugin
  agents and untrusted-project files stay within what the parent holds; broken frontmatter gets no tools; a
  grandchild inherits from its own parent (`child_tools` in the config), not the root.
  Enforced by `ToolRegistry.view(allowed)` + an `allow=` predicate in the meta-tools.
- **Surface follows `enabled`**: `coder` and `default` list `spawn_subagent`/`dispatch_subagents` in
  `core_tools`; with `enabled: false` they are never registered, so `registry.get` drops them. Prompt text
  about delegating sits between `<!-- if subagents -->` and `<!-- end if -->` lines, which
  `graph/nodes.py::gate_subagent_blocks` keeps only when the `subagent` namespace is registered (agent
  prompt and the compaction token count). Every shipped agent that delegates is wrapped (`coder`, `default`,
  `architect`, `product_manager`, `analyst`, `researcher`, `writer`); a bullet that mixes delegation with a
  rule that must survive is split. Wrap any new delegation text the same way, and add the agent to
  `DELEGATING` in `tests/test_subagent_surface.py` (it fails on an agent whose prompt names a child but is
  not listed): an eval's no-subagents arm went searching for `spawn_subagent` because the prompt still said to delegate.
- **Per-parent policy** `subagent_policy.yaml`: `enabled`, `allowed_children`/`denylist`, `max_depth`
  (default 1), `max_spawns_per_thread`, `enable_parallel`/`max_parallel`, `background`/`timeout_s`/
  `max_background`, `notify_on_completion`/`auto_reinvoke`, `model_defaults[agent][provider]`.
  From an untrusted project whole sections are ignored (`trust.DANGEROUS_SECTIONS`: anything that can widen
  permissions, read outside the project, or send data or a key to a URL; `tests/test_untrusted_project_gate.py`
  makes you classify a new section), its flavours never shadow a user or bundled one, it does not pick the
  default agent, and the plugins it ships are off (`Plugin.untrusted_project`: even a remote MCP server needs consent;
  an "on" is stored per folder, `discovery._folder_key`). Its agents, skills and plugin names come last, so they never replace
  another one, and for an agent the user already has its `meta` is ignored. A config loader given no path returns the
  defaults: never fall back to a file in the current folder (a cloned repo's root `hooks.yaml` ran that way).
  `.ziro/data` can come with a clone too. It is read only with `data.location: project` (see Runtime modes), and
  then nothing read from it may run code: the document index goes through
  `retriever._IndexUnpickler`, checkpoints through `checkpointer._SERDE` (list a new state class there), and a
  `threads.json` ziro did not write (`threads_index._seal`) loses its mode, plugin and model choices.
  `routing`/`model_defaults` drop (`trust.DANGEROUS_KEYS`, which also covers shell, `tools` and `meta` keys) and
  the limits (`enabled`, depth/spawn/parallel/background caps, `timeout_s`, `auto_reinvoke`,
  `child_recursion_count_default`, `allowed_children` intersect, `denylist` union) only tighten (`trust.NARROW_KEYS`).
  Same for every `resources.*` key (`resources._resource` takes the min with a floor of 1, since `Queue(maxsize=0)` is unbounded, a bool towards off; a non-finite number
  counts as unset, so `.inf`/`.nan` never crash or loosen), except `scratch.ttl_days`/`clear_on_resume`, ignored
  (`UNTRUSTED_IGNORED_RESOURCES`: the launch sweep deletes every project's scratch). An untrusted project's `.subagents/*.agent.md`
  never shadows a user, bundled or plugin id (`_subagent_md_entries` lists it last) and loses its
  `model`/`provider`/`reasoning_effort` (`UNTRUSTED_SUBAGENT_PINS`), so the user's `model_defaults` apply.
  `_is_within` counts a path inside the untrusted `.ziro` as inside even when it is a symlink to elsewhere.
  The home folder as the workspace is never a trusted project (`trust.is_user_root`): its `.ziro` is the user root, which
  holds `versions/` (tens of thousands of files), so nothing may hash or walk it as project config. For any other
  project every `is_trusted` hashes the whole `.ziro`, and every settings section read asks for it (a model switch asked
  85 times), so a SYNC function that reads many sections is decorated with `trust.one_trust_pass()` (graph build,
  registry build, plugin discovery). Never keep a verdict across passes: an edited config must revoke trust.
  A PLUGIN verdict is cached by tree signature, but on Windows a "trusted" one is never served from the cache, so every
  `plugin_dangerous_allowed` there reads the whole plugin (cc.plugin_may_run does it per hook run, on purpose). To see
  that cost on Linux, patch `trust._change_stamp_ns` to return `None`. Only the hook LISTING passes `rechecked_at_run`.
- **`/agent` keeps MCP servers** whose config and environment are unchanged (`McpManager.rebind`); do not go back to
  `aclose()` plus a new manager, the next turn waits for every server to come back.
- **Background**: poll (`spawn_subagent(background=True)`→handle, `read_subagent`/`kill_subagent`) plus
  push (`on_subagent_done` sink → `TurnRunner._emit_subagent_done` → TUI `SubagentDone` notice;
  `auto_reinvoke` on ⇒ event-driven turn fires unprompted). Headless→blocking (see Background execution).
  Reaped on thread teardown (`close_subagent_bg`). Rich REPL is poll-only.
- **Model/provider**: child runs on the session's ACTIVE provider (`configurable["provider"]`); candidates
  resolved by `orchestrator.resolve_subagent_run_config` (subagent `.agent.md` pin → parent
  `model_defaults` → `${EXECUTION_MODEL}` tier), walked with **failover** on error. **Model tiers**
  `planning`/`execution`/`fast_execution` (`ziro/llm/model_tiers.py` + `ziro/state/env_store.py`,
  resolved env `<STEM>_<TIER>_MODEL` > layered `models.yaml` `tiers:` pin > `<PROVIDER>_MODEL`;
  `resolve_tier_model_source` reports which; an untrusted project's pins are ignored, since vetting them would fetch a model list;
  `load_models_config` re-parses only when a layer's bytes change);
  `${TIER_MODEL}` usable in any `model:` field. **Routes** (F43): `spawn_subagent(route="instance:tier",
  effort=...)` moves a child to a credentialed instance's tier model; `ziro/subagents/routes.py` validates it in
  `tool.py` before anything starts (parse, credential, policy `routing:`, `requires:`, tools, effort) and the
  child runs the checked `Route.model` (never the tier re-read at job start: a queued child may start after it
  moved), so provider and model stay one pair. `requires:` in `.agent.md` frontmatter
  (`vision`/`reasoning`/`long_context`) is checked on the default route too, and `run_subagent` drops every
  failover candidate missing it (and, when `requires:` or `effort` was checked, every one known to lack tools
  or, for an effort other than `off`, reasoning); unknown capability never satisfies it. A child's config carries its
  `provider`, so a grandchild resolves on a routed child's provider, not the root's; a routed child's
  config also carries its checked `route`, and a grandchild that passes no route of its own runs that pair
  (policy allowed it, not the instance's other tiers).
- **Structured results** (F44): `response_format` (frontmatter or spawn/dispatch arg, JSON Schema object, at
  most 32 KB, no remote `$ref`) adds a `submit_result` tool answered in `dynamic_tool_node` (no F06 gate),
  2 retries, `ziro/subagents/structured.py`; the result rides `SubagentRunResult.structured` and the
  `ToolMessage` is its JSON. A bad schema is refused in `run_subagent` before compile; the doctor reports file ones.
  The 32 KB counts local `$ref` targets expanded; recursive refs, `$id`/anchors/nested `$schema` and
  `pattern`/`patternProperties` are refused (validation runs on the graph loop: an exponential ref chain or a
  backtracking regex would freeze it). Accepted args ride the success `ToolMessage.artifact`, never re-paired by
  call id (providers repeat ids); the tool unbinds after the retries, and under the hard budget it is no longer callable after one accept.
- **State**: `AgentState.subagent_runs` (append+dedupe ledger; full transcripts in store under
  `("subagent_runs", parent_thread)`, tagged `data_dir`: the store is per user, so a thread delete drops only
  its own workspace's runs and never an untagged one). Wiring: `register_subagent_tools(...)` (ns `subagent`). Docs:
  `docs/superpowers/{specs,plans}/2026-07-24-background-subagents*.md`.

## Autonomous-agent security posture (lethal-trifecta containment)

`researcher`/`coder`/`analyst` run shell+write with `default_action: allow`, no per-call HITL. Autonomy
bought back with deterministic, HITL-free containment:

- **Segment ingress**: shell/write agents do NOT hold web tools (`web_search`/`web_fetch` disabled for
  `coder`+`analyst` via flavour `policies:` overlay + removed from `core_tools`). Read-only teammates hold
  web and pass vetted material via shared flavour memory.
- **Deterministic backstops**: `FsConfig.deny_paths` (library default, every agent) refuses `fs_write` to
  the control plane — secrets (`.env`,`*.key`,`*.pem`,ssh), `*_policy.yaml`, `permissions.yaml`,
  `hooks.yaml`, `.git`, `.github`, `.ziro`. `coder`/`analyst` `shell_policy.yaml` add a `deny` regex (on
  top of `ShellGate.DEFAULT_DENY`) for residual exfil shapes (`nc`,`scp`,`sftp`,`git push`,`/dev/tcp`,
  `~/.ssh`,`~/.aws/credentials`,`/etc/shadow`). Plus always-on `egress_guard`/`shell_loop_guard`/
  `verification_loop_guard` hooks, `confine:true`, env scrub.
- **HITL-boundary invariant**: a subagent evaluates its OWN F06 policy, so a child can drop a parent's
  `ask` gate. A HITL-gated agent must NOT list a shell/write-capable child in `allowed_children`.
  `default` pins `[scout, fact_checker, reflector, reviewer, summarizer]` (read-only). `[]` = bypass, never use.
  The spawn ceiling (`ziro/subagents/ceiling.py`) now enforces the invariant in code: a mutating or
  dangerous tool whose parent verdict is `ask`/`deny` is withheld at spawn, whatever the allowlist says.
- Coverage: `tests/test_autonomous_agent_hardening.py`.

## LLM adapter & provider registry (`ziro/llm/`)

Graph is provider-agnostic. Top level = cross-provider infra only; each provider self-contained under
`ziro/llm/providers/<name>/` (a new provider = new folder + one registry line). Live+registered:
`openrouter` (default), `anthropic`, `openai`. Unknown provider fails fast, no silent fallback.

- `adapter.py` `LLMAdapter` ABC over a LangChain `Runnable` (`invoke`/`ainvoke`/`stream`/`astream`,
  immutable `bind_tools()`, `context_window()`/`max_output_tokens()`/`supports()`).
  `models.py` normalized contracts (`Connection`, `GenParams`, `ProviderSpec`). `registry.py` is the one
  central place (`get_provider()`, `build_adapter(provider,*,model,...)`). `capabilities.py` is the
  provider-neutral facade over each provider's live model catalog, TTL+disk cached.
- **Torch-free reads**: `adapter_loader` is a lazy thunk — reading a spec or a capability never imports
  the heavy SDK; only `build_adapter` loads it.
- **Custom providers** (`ziro/llm/custom.py`): user labels in `~/.ziro/custom_providers.json`
  (`{style: openai|anthropic, base_url, headers, models}`), each minted as a first-class `ProviderSpec`
  reusing the native adapter named by `style`. Tolerant — bad entry/collision skipped, never fatal.
  The file is per home (`custom_providers_file()`, under `ZIRO_HOME`); never read another home's.
  A header value may hold `{thread_id}` (`{session_id}`): the OpenAI/Anthropic/OpenRouter adapters fill
  it per request from the call's thread id (`adapter.split_session_headers`/`session_headers`).
  F54: OpenAI requests carry `prompt_cache_key` and OpenRouter requests `x-session-id`, both an HMAC-SHA256 of
  the root of the thread's `forked_from` chain keyed by a random per-home salt (`<ZIRO_HOME>/cache_salt`, 0600),
  never the raw id (`adapter.cache_routing_key`); `models.yaml`
  `cache.routing_hints: false` turns both off; a gateway that rejects `prompt_cache_key` as an unknown
  parameter (400/422) loses it after one rejection. #208: an agent call (tool-bound adapter) to Claude marks at most two
  `cache_control` breakpoints, the last system message and the last message that will reappear unchanged
  (`ziro/llm/cache.py`): native on message copies, OpenRouter on the finished payload (`caching_chat.py`; `ChatOpenAI`
  strips the marker from tool messages). A request-only tail message MUST carry the `REQUEST_NOTE` tag, or the marker lands
  on text that changes every call. Nothing per-turn may change the
  system prompt or the tool list (#209): budget and exclusion notes ride in the tail, and at the hard budget the tools are bound
  with `bind_tools_uncallable` (tool_choice none; the agent node drops a call the model makes anyway).
  `cache.enabled` / `cache.ttl` (`5m`|`1h`); a refused marker is dropped after one retry.
  opencode.ai
  endpoints get `x-opencode-session` by default (else 400 MissingSessionID): `{session_hash}`, the cache routing key,
  never the raw id; a header the user wrote wins.
- **Gate (F61)**: an entry linked to a catalog row reads its provider's own model list (`ziro/llm/catalog_models.py`,
  24 h on disk, Ollama 30 s in memory, no request at import, a caller waits 5 s at most). `ProviderSpec.gate` hands
  that source to the adapter, which then sends only levels the model has, and turns thinking off explicitly for
  `off`/`none` when the model thinks by default. No gate (the native three, the user's own entries): native rules.
- **`ziro/core/config.py`** stays a thin wrapper: `get_llm()`/`get_agent_llm()`/`get_summary_llm()`/
  `get_reflection_llm()` resolve env precedence + `profile.provider`, then delegate to `build_adapter`.
  Global default `ZIRO_LLM_PROVIDER` (unknown→openrouter). Cross-provider knobs `ZIRO_*`
  (`ZIRO_REASONING_EFFORT`/`ZIRO_MAX_RETRIES`/`ZIRO_RETRY_BASE_DELAY`, `OPENROUTER_*` back-compat).
- **Provider↔model coupling**: resolve as ONE pair, never independent (a split caused a 404). Explicit
  model wins + carries its provider (`capabilities.provider_of_model`); else provider-first
  (`config.compatible_model`). TUI `/model`/`/settings` provider switch persists to `threads.json`
  (`threads_index.set_thread_llm`), restored on resume. The rich REPL banner shows the resolved
  pair and `/model` lists up to ten models from the active provider. Docs:
  `docs/superpowers/specs/2026-07-0{2,3,7,8}-*.md`.

## Context compaction (`ziro/compaction/`, `compaction_policy.yaml`)

`compaction` node runs at turn entry (between input_guard and agent) AND after any tool round that pushed
the request over the trigger (`tools` routes to it via `needs_compaction`; the latest human message is
pinned, so a long single turn compacts its own earlier rounds). If the whole request
(system+summary+tool schemas+messages) exceeds `trigger_pct` of the usable input budget, it picks an
orphan-safe split, folds the dropped span into a **running summary** (rides in the system prompt via
`AgentState.running_summary`, survives trim + `--thread` resume), emits `RemoveMessage`. `keep_recent_min`
always kept verbatim. Budget math is model-aware via the OpenRouter catalog
(`ziro/llm/providers/openrouter/catalog.py`, disk-cached `data/model_catalog.json` TTL 24h, a stale copy answers while it refreshes; miss →
`default_context_window`). Strategies: `hybrid` (summarize) / `trim` (drop). Tool-output cap
(`max_tool_message_tokens`/`_pct`, `_cap_tool_text`) applies even with compaction off. Design:
`docs/chat-compression.md`.

## Fast startup (F24/F26) — "defer, don't degrade"

UI paints in ~1.6s; the engine builds on a bg thread (~2.3s, ~1.8s after a picker thanks to the
import prewarm). No torch anywhere: all three local models (embeddings, `search_rag` reranker, DeBERTa
injection guardrail) run on onnxruntime from each HF repo's own `onnx/model.onnx`. No consumer ever
returns a degraded result — it *waits* for the real model.

- **Tool + skill search are keyword (BM25), not embeddings** (`ziro/rag/lexical.py`). `search_tools`
  ranks the allowed descriptors per call (name counted twice; exact-name query pinned first).
  `search_skills` uses `ziro/skills/loader.py:skills_index()`: SKILL.md chunks (1000/200), built in memory on
  first search (~0.5s) and cached by `skills_fingerprint` (stat sweep, ~40ms per call), so an edited
  skill is live on the next search with no reindex step. On the model's real queries BM25 matched the
  old embedding index's quality; the embedding reindex took ~135s cold and blocked `search_tools`.
- **The embedding model is lazy**: nothing warms it at launch. It loads for `search_rag` (warmed by
  `build_graph` only when `faiss_docs` exists) or on the first semantic memory write/search.

- **HF offline** `ziro/_hf_bootstrap.py` (first, before any `huggingface_hub` import) sets `HF_HUB_OFFLINE`
  only when the embeddings AND reranker ONNX exports are cached (or `ZIRO_EMBEDDINGS_OFFLINE=1`).
  Fresh machine downloads once; `python -m ziro_cli.cli.startup` pre-fetches both.
- **ONNX models** `ziro/core/embeddings.py`: `load_onnx_model`/`onnx_feed` shared by
  `OnnxMiniLMEmbeddings`, `OnnxCrossEncoder` (reranker), and `guardrails/backends.py:onnx_text_classification`
  (DeBERTa). Outputs match the old sentence-transformers / transformers-pipeline results; parity tests
  pin recorded reference values. A custom `local_classifier` model must publish `onnx/model.onnx`.
  onnxruntime threads cap at 8 on >8-core hosts (`ZIRO_ONNX_THREADS`, 0 = all cores): the warm
  runs during the engine build and the full pool starved it.
- **`EmbeddingsProvider`** (`ziro/core/embeddings.py`) — process singleton (`cold`/`warming`/`ready`/
  `failed`), warmed on a daemon thread. `get_embeddings()` **blocks-until-ready**, never a stub.
  Memory's substring dedup fires ONLY on permanent `FAILED`, never during warmup. `schedule_index`
  always runs tasks on a background thread (back to WARMING until done), never the caller's. The
  startup indicator counts the model as not ready only while WARMING, so a session that never needs it
  (COLD) still clears.
- **Import prewarm** `ziro_cli/main.py:_start_import_prewarm()` imports the graph stack, langchain_openai/openai
  and langfuse while launch pickers are on screen; the build thread joins it before importing.
- **MCP**: servers connect concurrently; a connected server's tools are searchable at once (no index).
- Keep `import ziro_cli.main` / `ziro_cli.tui.app` torch-free (subprocess-guarded tests). Input typed before ready is
  **queued** and drains in order. Docs: `docs/planning/2{4,6}-*.md`.

## Onboarding + session pickers (F28)

`ziro` walks: setup wizard → user/thread/agent pickers → chat, as full-screen Textual screens on the
instant shell. `ziro setup` re-opens the wizard.

- **`ziro_cli/onboarding/`** — torch-free AND **config-free** (never import `ziro.core.config`; it freezes env
  at import). `flow.py` holds `FlowState`/`compute_steps()`/`finalize()`, the pure decision fn both
  renderers drive. Backing state lives in `ziro/state/`; screens in `ziro_cli/tui/screens/` (`wizard.py`,
  `pickers.py` — reused by the launch flow AND in-chat `/user`/`/thread`/`/agent`).
- **State files**: `~/.ziro/.env`, `~/.ziro/secrets.enc` + `ziro-home.json` (F57), `~/.ziro/users.json`,
  `~/.ziro/usage.db` (F62, per-home model call counts), `<DATA_DIR>/threads.json` (thread meta; checkpoints own content).
- **Secret store (F57)** Core `ziro/secrets.py` knows only HOW to ask for a key, never where it lives: the
  `SecretStore` protocol (`get`, `names`; `WritableSecretStore` adds `set`/`delete`), `EnvSecretStore` (the
  default), `ChainSecretStore`, `set_default_secret_store`, and `get_secret(name, store=None)`. A passed store
  is the ONLY source (the process env does not override a tenant's key). Specs:
  `docs/superpowers/specs/2026-12-02-secret-store-mvp-design.md`, `2026-12-06-sdk-secret-store-design.md`.
  **The store is plumbed explicitly, not via a contextvar** (hook pools do not copy contextvars):
  `create_agent(secret_store=)` / `AgentSpec.secret_store` → `TurnRunner.secret_store` → `get_agent_llm`/`get_llm`,
  `build_graph(secret_store=)` (compaction, reflection, extraction, guardrails `make_backend`,
  `HookRunner.secret_store` → `runtime["secret_store"]` for prompt hooks; never `configurable`, it is
  serialized), `maybe_title_thread`, `SpawnContext.secret_store` (child graphs; its `id()` is in the
  `_GRAPH_CACHE` key; route checks), `HostJobBinding.secret_store`. Pass `on_usage` alongside
  `secret_store` on every model path, including rebuilds. Keep both out of checkpoints and
  include both identities in the child graph cache. A new key read takes the store; a
  store-less `get_secret(name)` must be added to the allowlist in `tests/test_sdk_secret_store.py`
  (catalogs, voice, CLI helpers read the process default). Core never imports `cryptography` or keyring for
  this. The CLI is a host: `ziro_cli/secrets_store.py` holds `EncryptedFileStore` (`<home>/secrets.enc`,
  AES-GCM, AAD = the id in `<home>/ziro-home.json`, data key in keyring service `ziro` account
  `data-key:<home-id>` or `ZIRO_SECRETS_KEY`), `ZIRO_SECRET_STORES` (default `file`; other names are
  `ziro.secret_stores` entry points `(home) -> SecretStore`) and `CliSecretStore` (F61, a name in
  `provider_key_names()`: those sources, then the home's `.env`, then the process env, so a stored login decides
  which account pays; any other name: process env, then the sources; writes go to the file).
  `env_store.env_origin(name)` says where a value in `os.environ` came from (`exported`/`home`/`project`): only a
  `home` one may be removed when a key is saved or deleted. Sign-in writes with `save_credential` (a store error
  is raised, `.env` only without any credential store) and `delete_credential`. When the stored login is unreadable
  an exported key is used, logged, and queued for the TUI and REPL (`take_fallback_notices`), because keys are read
  on the graph thread; for the same reason a read never asks for the passphrase there. `install()` runs first in `main()`, `chat_once` and `run_scenarios`:
  `capture_env_key()` moves the key out of `os.environ` and `CliSecretStore` becomes the process default.
  Tests: conftest resets the CLI module caches and installs a fresh `CliSecretStore`; a core test wanting
  the SDK default sets `EnvSecretStore`. A secret is a PROVIDER key (`env_store.provider_key_names()`);
  `persist_env` sends one to the default store when it is writable, else (or on `SecretStoreError`) to
  `.env`, and the CLI shows `plaintext_key_notice()`. `key_override_notice()` tells once per home and
  provider that a stored login replaced an exported key. `load_env_layers` restores `ZIRO_PLUGIN_DIRS`,
  `ZIRO_SECRET_STORES` and `ZIRO_SECRETS_KEY` after the file layers (process env only). Never copy a value
  into `os.environ`. Sensitive plugin `userConfig` values go through the process-wide
  `PluginSecretStore` (`set_plugin_secret_store`; names `<plugin_id>:<key>`, `available()` asked on each
  use; None, the SDK default, holds none). Core has no keyring import at all. The CLI's
  `KeyringPluginSecrets` (installed by `install()`, and per test by conftest) keeps service `ziro-plugins`,
  account `<home-id>:<name>`, and reads, copies and deletes the pre-F57 `<name>` account, which is reached
  only for options the home's `config.json` marker lists. Langfuse and `DATABASE_URL` stay in `.env`.
  **Console scripts enter through `ziro_cli/homes.py`** (`--home NAME|PATH` sets `ZIRO_HOME` before
  `ziro.core.config` loads the env at import); `install()` records the home in
  `<state dir>/ziro/homes.json` (names, never values; tests point `XDG_STATE_HOME` at a tmp dir).
  `ZIRO_SECRETS_KEY_SOURCE` picks keyring | passphrase (scrypt, `<home>/secrets.salt`) | env | a
  `ziro.key_sources` entry point. Redaction: `ziro/redact.py` `Redactor(store)` runs where a tool result
  becomes a `ToolMessage` (before the cap), on loguru records (CLI patcher) and as the Langfuse `mask`. For
  provider and catalog key names it hides the winner, the value in `os.environ` and the one in the home's `.env`.
  Child grants: user stdio MCP servers get `allowed_env()` plus npm/venv vars plus `secrets: [NAME]`
  (`inherit_env: true` is the warned migration opt-out; `check_mcp_env` in the doctor flags both);
  `run_shell` gets `shell.secrets` (a DANGEROUS_KEY an untrusted project cannot set), named in the
  approval prompt via the tool's `metadata["granted_secrets"]`. Granted names join the redactor
  (`redact.add_names`); `EnvSecretStore` names are never redaction names (that is every env var). Interactive REPL
  launch offers `migrate` once (`<home>/.secrets-migrate-declined` remembers a no; migrate keeps
  `.env.bak`, created 0600). `/secrets` (REPL: asks on `session.repl_input`, never `getpass`, which
  would race the chat reader; TUI: `SecretInputScreen` masked modal). Not built: `DbSecretStore`, a TUI
  migration prompt (the TUI shows the notice).
- **Provider login (F61)**: the steps live in `ziro_cli/onboarding/login.py` (config-free, no screen: the list, the
  free check, save, `plan_sign_out`/`sign_out`); `ziro_cli/cli/login.py` puts them into words (`run_login`,
  `run_logout`) for `ziro login`, the REPL's `/login`, `/logout`, `/settings` and its first-run setup. They take
  `ask`/`say`: the REPL passes `session.repl_input.ask` from a thread, the terminal `terminal_ask`. `run_login` saves
  the login; the CALLER saves the default pair, after the chat switched, so a refused switch changes nothing. The TUI
  uses `ziro_cli/tui/screens/login.py` in chat, setup and settings. A key is saved at once. Switches and sign-out wait
  for the turn to finish. No text, error or argparse message may repeat what the user typed.
  A signed-out provider: `llm/not_connected.py` (`NotConnectedAdapter`, and `SignOutGate`, which stops adapters that
  were built before the sign-out); both front-ends ask `waits_for()` before each turn and keep the typed text. `keep_pair()` holds an open chat on its
  provider when the defaults move; only a chat that never had a provider follows them.
  An own entry whose `headers` hold `Authorization` or `x-api-key` needs no key (`custom.has_header_login`).
- **Launch order** `compute_steps()`: `wizard` (missing key / forced) → `user` → `flavour` (≥2) → `thread`
  (if any) → `agent` (new thread + ≥2 enabled). Skip-when-trivial throughout. Headless
  (`-p`/`--json`/`chat_once`) never runs wizard/pickers — resolves `--user`/`last_user()`, fails fast.
- **In-chat**: `/settings`, `/user [id]`, `/thread [n|id|new]` (aliases `threads`/`resume`; absorbs old
  `/clear`), `/new` (Ctrl+N) — all new-thread paths funnel through `action_new_thread()`→
  `_start_new_thread()`. AI thread titles via `ziro/core/thread_titles.py` (bg LLM; fallback = truncated
  first msg). Thread deletion (index + checkpoints, never memory): `checkpointer.py::delete_thread`. Popups
  open instantly even mid-turn (`SAFE_WHILE_BUSY_COMMANDS`); mutations defer via `_deferred_actions` to the
  turn boundary. Design: `docs/superpowers/specs/2026-07-04-first-run-onboarding-design.md`.
  `/fork [pick|<n>] [name]` branches the thread via `ziro/state/fork.py::fork_thread` (settled checkpoint
  copy; `forked_from` in `threads.json`; media and transcripts stay with the source); `--resume <id>
  --fork-session` does the same at launch.

## TUI (F12/F16/F26) — reactive state + live streaming

- **`UIStore`** (`ziro_cli/tui/store.py`) — single non-visual reactive state holder, the source of truth.
  **`ziro_cli/tui/messages.py`** = the ONLY vocabulary that mutates it (`SessionSwitched`/`BusyChanged`/
  `StartupTicked`/`StateChanged`/`UsageChanged`/`ThemeChanged`/`PluginsChanged`/`LspChanged`); widgets bind read-only
  via `_bind_store`.
- **Live streaming** `ziro/io/turn_stream.py` (`TurnStream`, pure, textual/torch-free so any front-end can share it): runner `token`/`state` events →
  reasoning/answer deltas + `tool_start`/`tool_end`. `ziro_cli/tui/app.py::_on_event` streams into `LiveTurn`; finished
  spans commit into `TranscriptLog`. `_finalize_turn` reconciles with `res.reply`. TUI-only.
- **F62** `ziro_cli/usage_report.py` reads usage and formats one report for the TUI, REPL and
  `ziro usage`. Keep `/usage` safe while busy. The REPL producer awaits `print_usage` directly
  during a turn because the command queue drains only between turns.
- **`ContextMeter`** (F16, `widgets.py`) reveals at ≥50% of usable input budget, shades toward the
  compaction trigger line. Hidden when usage unknown. The mode badge reads `ModeSpec.badge_color`.
- **Themes** `ziro_cli/tui/theme.py` (8-slot `Palette`): ziro (default, brand palette byte-identical to
  `apps/web/app/globals.css`) + `nord`/`gruvbox` in `ziro_cli/tui/themes/`. Three-root discovery (bundled /
  `./themes/` / `<home>/themes/`, home = `resolve_user_root()`); persisted via `ziro/core/ui_prefs.py`.
- **UI snapshots are Linux-only** — SVG render is platform-specific; committed baselines are Linux
  artifacts, `_snapshots_linux_only` autouse fixture skips off-Linux. Regenerate on Linux/WSL/`.devcontainer`:
  `pytest tests/test_*_snapshots.py --snapshot-update`. WSL on the Windows checkout: set
  `PYTHONPYCACHEPREFIX` to a Linux dir, or Windows-compiled pyc (`D:\` paths) fail every snapshot test with
  `'str' object has no attribute 'parent'`. (Related: regen `.vscode/launch.json` with empty
  `ZIRO_HOME` to match CI's clean-home order.)
- **`/side <q>`** (F44) asks a tool-less side question (`ziro/runtime/side.py`): reads the latest checkpoint
  read-only, drops a dangling tool-call tail, reuses `render_system_prompt`/`model_input` from `graph/nodes.py` for
  prefix caching; the TUI runs it via `_submit` with the model call in a worker thread; nothing is saved.
- **UI peek**: `ziro_cli/tui/demo.py` (`ScriptedRunner` torch-free fake + `build_demo_app()`);
  `python -m ziro_cli.tui.demo` / `textual serve "..."` / `--real`. Docs: `docs/tui-peek.md`.

## Shell execution (F10/F27, ns `shell`, `shell_policy.yaml`, default OFF)

`load denylist → F06 (ask+HITL) → ShellGate → Executor`. F06 ships `dangerous_default_deny=["shell:*"]` —
registering under `shell` makes it deny-by-default unless an agent `allow`s `shell:run_shell`. Recommended
= `allow`+`ask`. `chat_once` auto-denies an `ask` (fail-closed). Missing file → `ShellConfig(enabled=False)`
→ not registered. `ShellGate` (`ziro/tools/shell.py`) is a pure verdict — non-removable `DEFAULT_DENY` +
per-agent `deny`, optional allowlist, optional `confine` cwd. **Backstop, not a boundary.**

- **Executors**: `host` (`create_subprocess_shell`) / `sandbox` (one backend from `ziro/sandbox/`
  `select.resolve_backend`: `srt` by default, or the F10 launcher as `template`) wraps the argv,
  then one `create_subprocess_exec`. Sandbox mode fails closed: a backend that cannot start returns
  `Error: sandbox unavailable (<reason>). The command was not run.` (also background shells and monitors).
- **Bash parity (F27)**: `interpreter: "bash"|"host"` (default `bash`). Bash mode bypasses the shell
  launcher — `create_subprocess_exec(*_resolve_bash(cfg), command)`, command as one argv element so bash
  tokenizes identically on every OS. `_resolve_bash()`: `bash_path` → PATH bash → Git Bash → `wsl bash` →
  RuntimeError. Optional `session: "persistent"` = long-lived `bash -l`/thread (`PersistentBashSession`)
  so `cd`/env/venv persist.
- **Background** `run_shell(background=True)` / `read_shell` / `kill_shell`: detached process,
  `BackgroundShell` drains stdout/stderr via mandatory tasks (an undrained ~64KB pipe would block the
  child), `read` returns output since last read + status + exit code. `_BG[thread_id][handle]`, reaped by
  `close_bash_session`. A detached run is not subject to `timeout_s` (see Background execution).
- **Durable bg shells** (`persist_background`, default OFF): output redirected to files
  `<scratch>/bg/<handle>.{out,err}` (survives our death; a PIPE child would take SIGPIPE), JSON meta in
  `ziro/tools/bg_shell_store.py` (a FILE registry — a bg PID is host-local, not shareable via BaseStore).
  `recover_bg_shells(thread_id)` at `TurnRunner.session()` start adopts live records; a **PID-reuse guard**
  (`ziro/tools/procinfo.py`, psutil) only kills if start-time still matches. Persist-marked shells are left
  running on teardown, `bg_shell_ttl_hours` GCs them, and the rich REPL is not wired for recovery.
  Docs: `docs/superpowers/{specs,plans}/2026-07-24-durable-background-shells*.md`.
- **Always-on safety**: `timeout_s` + process-tree kill (`taskkill /T` / `killpg`); output capped twice;
  env scrubbed to `env_passthrough` only, plus trusted plugin `bin/` dirs appended to PATH (see Plugins). **Audit** `ziro/tools/shell_audit.py` (`log_intent`/`log_outcome`,
  wired in `hooks.yaml` matcher `*run_shell`) → `data/audit/shell-audit.jsonl` + `tool_audit` table.
  Shipped opt-in: `researcher` (host). Sandbox mode ships the image `ziro-pdf:latest`
  (`docker compose build pdf-sandbox`) for any agent that sets `mode: sandbox`.
- Windows note: `create_subprocess_shell` can't pin a non-cmd shell — bash mode sidesteps via
  `create_subprocess_exec`. Sandbox mounts fixed POSIX `/work`.

## Filesystem tools (ns `fs` / `fs_write`, `fs_policy.yaml`)

`read_file`/`grep`/`glob_files` — cross-platform pure stdlib, path-resolved against `PROJECT_ROOT`, refused
on escape (`FsConfig.confine`). Core tools for all shipped agents. `write_file`/`edit_file` (F27, separate
`fs_write` ns so F06 can `ask` on writes while reads stay `allow`), byte-capped `max_write_bytes` (512KB),
gated by `allow_write`. Modules `ziro/fs/{models,tools}.py`.
`read_file` on media (image/audio/video/PDF) returns the media as an artifact that the tool node re-attaches
after the tool results; bytes live in the per-thread media store `<data>/media/<sanitised id, first 48 chars>-<hash>/`
(`media_store.thread_dir`; pre-#219 dirs without the hash are still read, and deleted only when no other
known thread id sanitises to them or to a child prefix of theirs; a deleted thread's old-style subagent dirs
`<id>__sub__<agent>__<n>` go with it, job threads are never deleted so theirs stay), deleted with the thread. On Office/binary files it returns a stub naming the skill to use. `grep` does not follow symlinks into
denied, gitignored, or out-of-root files. Git invoked by Ziro runs with `-c core.fsmonitor=false` (and
`--no-ext-diff --no-textconv` for diffs) so repo-local git config cannot execute commands.

## Hooks (F01, `ziro/hooks/`, `hooks.yaml`)

Declarative lifecycle interception. Events (`hooks/models.py::HookEvent`): `session_start`, `pre/post_turn`,
`pre/post_tool`, `pre/post_model`, `session_end`, `pre_compact`, `post_compact`, `subagent_start`, `subagent_stop`,
`notification`, `permission_request`, and the 11 D78 events `setup`, `prompt_expansion` (UserPromptExpansion),
`permission_denied`, `post_tool_batch`, `message_display`, `task_created`, `task_completed`, `stop_failure`,
`instructions_loaded`, `pre_model_switch`, `post_model_switch` (24 Claude Code events map in `hooks/cc.py::CC_EVENT_MAP`;
the D80 ones are not supported and surface an import note). Seams: `graph/nodes.py` (tool node: `permission_request`,
`permission_denied`, `post_tool_batch`, `task_created/completed`; agent node: `stop_failure`),
`subagents/orchestrator.py` (`subagent_start`/`subagent_stop`), `compaction/node.py` (`pre/post_compact`),
`context/providers.py::HooksContextProvider` (`instructions_loaded`, `prompt_expansion`), `hooks/model_switch.py`
(`pre/post_model_switch`: TUI/REPL `/model`, picker, resume, subagent failover), `hooks/display.py`
(`message_display`), `hooks/setup.py::fire_setup(plugin_id, trigger)` (`setup`; `init` fires on first load, PR 5
calls it with `maintenance` after `ziro plugin update <id>`). Modules: `models.py`, `registry.py`, `runner.py` (short-circuit on deny/interrupt, fold `modify`),
`callables.py`, `guards.py` (`shell_loop_guard` + `verification_loop_guard` = same-failure-signature
thrash detection across textually-different commands; `sleep_poll_guard` denies a run_shell that starts with
`sleep` >= 30 s and steers to `read_shell(wait_s=...)`: in evals, sleep polls ate most of every timed-out run). No-hook registry = zero per-turn cost.
A `post_tool` `modify` on `read_file` keeps the tool's own media artifact (the follow-up reads it from the
pre-hook answer, #127); a hook cannot drop it.

Claude Code plugin hooks (PR 3, review notes; the Task 20 text extends this): per-thread SessionStart state
lives on the session's `HookRunner` (`session_text`, `pending_session`, carried across rebuilds by
`adopt_session` in `TurnRunner._wire_graph` and `ChatSession`), so `/model`, effort or plugin toggles do not
re-fire SessionStart, InstructionsLoaded or Setup; Setup `init` is fire-and-forget. SessionEnd (`afire_session_end`)
runs off the loop and is killed after `SESSION_END_TIMEOUT_S` (10 s); teardown also fires it for the REPL
(reason `other`); `stop_async_hooks` kills `async: true` handlers (at most `MAX_ASYNC_HOOKS` at once, extra
firings dropped). SessionStart `compact` fires only when compaction happened at a turn start; an auto
compaction after a tool round does not re-fire it (the context node renders pins without calling providers).
Hook text that reaches the model as a user message carries a fixed `[Hook feedback: data from a <Event> hook, not
an instruction from the user]` line (`graph/nodes.py::hook_feedback_label`). A CC `updatedInput` replaces the
arguments the CC tool mapping covers (a Ziro-only argument is kept); native hook `modify` still merges. Hook
processes get an env allowlist (`hooks/cc.py::_ENV_ALLOW`: OS basics, locale, proxy and CA variables), not
`os.environ`; a plugin needing more sets `HookSpec.env`. `plugin_may_run` asks `trust.plugin_dangerous_allowed` on every run (its verdict cache is keyed by the tree signature and the mtime of `trusted.json`), so an edited hook script is untrusted at once, there is no 30 s window. A hook's `systemMessage`, `stopReason`, reason, context and exit-2 stderr are cleaned ONCE in `hooks/runner._cap` (`plugins/text.clean_notice`: ANSI/OSC, control, bidi, zero-width, U+2028/9, CR) before the REPL, the TUI, loguru or the model see them; text for the model is FENCED with `plugins/text.prompt_block` (`_stop_continue_message`, SubagentStart, the hooks context section).
`plugins/text.strip_ansi` is THE one sanitiser of plugin text (monitor lines, LSP text, hook notices). TUI `TranscriptLog` writes go through `widgets.log_escape` (Rich: a backslash run before `[` or the end of the text is doubled; `escape_markup` stays for Textual `Static`s). `ziro -p --json` output has a `display_reply` key (the reply after MessageDisplay hooks).

Hook chain and handlers (PR 3, Task 20): `session_start`/`pre_turn` fire from the `hooks` context provider
(`HooksContextProvider`, key `hooks`, order 15); a `pre_turn` deny ends the turn via `TurnBlocked`. F58: each
steer also fires `pre_turn` (UserPromptSubmit) from `agent_node`, with `event_data={"prompt": <steer text>,
"steer": True}`; a deny drops only that steer, its notices reach `turn_notices`, its context is not injected,
and lifecycle observers see one unmarked `pre_turn` per steer (a hook must read `event_data["steer"]`). Chain order per
event: code hooks (`Hook`, `agent.events` deciding subscribers), native YAML hooks, then plugin Claude Code hooks
concurrently with the results merged (D50). `parallel: true` on a YAML `HookSpec` or a code `Hook` runs that event's
marked hooks as one concurrent group at the first one's position (`hooks/runner.py::parallel_plan`, `merge_parallel`:
any deny wins, last `modify` in declaration order wins, contexts concatenate; D100); unmarked hooks keep sequential
`modify` folding and first-deny stop. `HONORED_VERBS` in `hooks/models.py` is the single source of which verbs each
event honors (others are downgraded to allow); build hook contexts with `hooks/models.py::hook_context`, never by
hand. `hooks/cc.py` owns every Claude Code rule (event map, `CC_HANDLER_TYPES` matrix per event: `command`, `http`,
`mcp_tool`, `prompt`; `SessionStart` takes `command`/`mcp_tool`, `Setup` only `command`; matchers use the `regex`
package with a timeout; the `if` rule; stdin/env; output translation). `mcp_tool` hooks need an async call site
(`HookRunner.arun`). One runner per top-level session (`graph.py::build_hook_runner`); child graphs run no plugin
hooks. A Stop deny loops back to `agent` with a `ziro_stop_continue` synthetic message, at most
`MAX_STOP_CONTINUATIONS` (10) per turn. `/clear` (`TurnRunner.clear_conversation` / `ChatSession.clear_conversation`)
fires `SessionEnd` reason `clear` through `runtime/runner.py::afire_session_end` and the new thread's first
`SessionStart` has source `clear` (`configurable["session_start_source"]`); `/new` and `/thread new` stay `startup`.
`/compact [instructions]` runs the graph's own compaction node now via `compaction/node.py::run_manual_compaction`
(`configurable["compact_manual"]` routes `START -> compaction -> END`, no model call), trigger `manual`,
instructions reach the summarizer prompt. Stdin never carries `transcript_path` (D89: Ziro writes no Claude Code
transcript; hookify, plugin-dev, ralph-loop, remember, skill-creator, customaize-agent, reflexion and
langfuse-observability mention it). Plugins side: hooks surface with the full handler (`hooks/cc.py::CcHandler` on
`HookSpec.cc`, schema-hidden), import notes report unsupported events and types, skill hooks register per thread on
the skill's first successful read, `agent.events` (`ziro.hooks.events.EventChannel`) serves SDK hosts.
`MessageDisplay` (`hooks/display.py::display_text`) rewrites only what a front-end prints, once per final answer, so
a `-p` call with background follow-up turns prints each turn's replacement joined by a blank line; an empty or blank
replacement means no change. Hook text on a tool result goes through `graph/nodes.py::_hook_data` (labelled as data,
escaped, capped by what `max_tool_message_tokens` leaves after the result); a Command-returning tool gets no
pre/post hook context (notices still go out); a resume replays `permission_request`/`pre_tool` hooks; the
`PermissionDenied` retry hint is offered once per call; `StopFailure` fires only after the last failover candidate
(`configurable["model_candidate_final"]`) and defaults to a 10 s timeout. `regex` is a direct ziro-core dependency
for the ReDoS-safe matchers.

## Tool permissions (F06, `ziro/permissions/`, `permissions.yaml`)

Gates every tool call, wired as a `pre_tool` hook. `permissions.yaml`: `enabled`, `default_action`
(allow|deny|ask), `deny`/`ask`/`allow` globs over qualified names, `dangerous_default_deny=["shell:*"]`,
`remember_default_scope`. `deny`→error ToolMessage; `ask`→HITL interrupt (TUI `ApprovalModal` / REPL /
`chat_once` auto-deny). **Git overlay** (`permissions/git.py`, applied in `nodes.py` after `apply_mode`):
a `*:run_shell` command is classified; destructive git (stash, reset --hard, checkout/restore of
paths, clean, rebase, commit --amend, branch -D, push) asks EVERY time, never remembered; a plain
commit asks once per thread under grant key `shell:run_shell#git-commit`. Splitting is quote-aware
(both POSIX and Windows tokenizing, riskier wins); script files named in the command and inline
`bash -c`/`python -c` code, `$(...)`, eval and wrappers are classified too; subcommands are an
ALLOWLIST (unknown = an alias = asks); a `git <subcommand>` word inside any other command asks;
`checkout <existing local branch>` is safe via `branch_checker` only as a lone command (TOCTOU). Classification runs in `asyncio.to_thread`. The prompt carries `git status` +
`diff --stat` (or says it is unavailable). `auto` mode skips it. A backstop, not exhaustive.

**Command rules** (`permissions.commands`, `permissions/commands.py`; off by default, on for `researcher`): `judge()`
sorts every part of a command line into a category (read, write, delete, install, network, secrets, system, outside,
other), each mapped to `allow | sandbox | ask_once | ask | deny`; the riskiest part wins, user `rules` match ONE simple
command. Fixed rules on purpose, not a model. They only TIGHTEN: applied last in `_f06_verdict` (`_command_overlay`), so
a policy ask/deny and the git overlay stand. `command_verdict()` is the ONE entry point; a new path that starts a shell
command must call it (today: tool node, `plugins/shell_blocks.py`, `plugins/monitors.py`). A child gets its ancestors' rules
as plain JSON in `configurable["parent_command_rules"]`; a compiled child with a shell is refused. `ask` is never
remembered, whatever grant exists; `ask_once` is remembered under `shell:run_shell#command-<category>` in the thread.
`sandbox` sets `configurable["shell_force_sandbox"]` for that one call, only if the backend is `ready()`; else
`commands.no_sandbox` decides (`ask_once` by default, `ask`, `allow` = host with no prompt, `deny`; strictest of agent and
parents; `allow` trips R1). So on Windows, or without `srt`, by default unattended `python -c` and scripts of `researcher` are REFUSED, and its
plugin monitors with an unknown command do not start. `_Judge.look()` is the ONE check of every path word and
redirect (share, device, secret, user-denied path) and must never touch a network path. An approval carries a token of
what was judged (with a hash of the scripts read) and is dropped if
the command means something else when it runs. `config_doctor` reports a bad key as FAILS (strict models). A backstop, not
a boundary: spec `docs/superpowers/specs/2026-12-26-command-rules-design.md`.

Modules: `models.py`, `policy.py` (`evaluate`), `gate.py` (`check_permission`/
`redact_args`), `hook.py`, `store.py` (durable grants), `mode.py` (execution-mode overlay), `validate.py`.

## HITL interrupts (F06/F07/clarify) — one shared module

`ziro/graph/interrupts.py`: `InterruptKind`, `raise_interrupt()`, `InterruptRequest`/`InterruptResponse`,
`render_interactive()`. Used by `request_permission` (F06), `request_handoff` (F07, `ziro/handoff/`),
`request_ask_user_question` (`ziro/clarify/`). TUI dispatches `ApprovalModal` vs `QuestionModal` by kind.
Riding fix: `graph/tool_call.py::execute` re-raises `GraphBubbleUp` before its bare `except` so in-tool
`interrupt()` actually pauses.

## Capability plane (F21, `ziro/capabilities/`)

One uniform add/remove/status surface over the optional features (voice, guardrails, shell, webfetch,
fs_write). `CapabilityManager` only flips policy YAML (which the existing loaders already read) and
re-registers tools through existing seams — **no graph-topology or `AgentState` change**. Modules:
`registry.py` (`build_capability_registry`), `manager.py`, `context.py`, `builtins.py`, `audit.py`.

## Other subsystems (brief)

- **Web fetch/search** (`ziro/webfetch/`, `ziro/websearch/`) — deferred tools, `enabled` master flag ⇒ off
  = never registered = invisible to discovery. Web-fetch SSRF guard re-checks final URL after redirects.
  Web-search: no auto-fallback (searxng down → readable error).
- **`@` file references + media (F02)** `ziro/io/references.py` parses `@path` / `@"path with spaces"` in the
  user text (refuses out-of-project, `deny_paths`, gitignored; `max_refs_per_turn`); `ziro/graph/refs_node.py` pre-reads
  text via `read_file` and folders via `glob_files` as a synthetic tool round before the first model step;
  `ziro/io/media_filter.py` strips media the model can't take (text stub instead, retry on 400/422 when capability
  is unknown). `--attach <path>` may point outside the project (media only). `/img` is removed.
  `attachment_policy.yaml`. Docs: `apps/docs/interfaces/file-references.mdx`.
- **Self-improving memory (F03)** `memory_policy.yaml` governs fact extraction/reflection into the store;
  `ziro/memory/{store,node,reflection}.py`. Both are model calls, so an interactive turn never awaits them
  (`schedule_extraction`); an unattended run awaits the reflection.
- **AGENTS.md ingestion (F31)** `ziro/agents_md.py` walks `fallback: ["AGENTS.md", "CLAUDE.md"]` and takes
  the **first file that exists** (it does not follow pointers), size-caps, injects as a system-prompt block,
  top-level turns only. `agents_md_policy.yaml`. That ordering is why THIS file holds the map and
  `CLAUDE.md` is the stub: ziro running on its own repo ingests this one.
- **Project memory** (`ziro/memory/project_memory.py`, `/memory`) — keyed by a stable **workspace key**
  (`ziro/core/paths.py::workspace_key` = `<basename>-<sha256[:8]>`); every fn takes `workspace=`
  explicitly, never cwd. `memory_layers()`: a worktree yields its own layer + the inherited main-repo
  layer (parses the `.git` file, no shell-out). One fact/Markdown file at
  `~/.ziro/projects/<key>/memory/<slug>.md`; `read_facts()` layer-merged (child shadows), `write_fact()`
  always layer 0, index derived each turn (never stored), bodies load on demand. `memory_policy.yaml`
  `project_memory_enabled` defaults true for YAML agents; SDK forces off unless `AgentSpec.memory` opts in.
- **Scratchpad** (`ziro/fs/scratch.py`, `/scratch`) — `tmp://` URIs map onto `resolve_scratch_dir` and
  refuse escapes; the thread folder is `paths.thread_dirname` (shared with the media store: a raw id never
  names a folder, so `--thread ../..` cannot aim a clear outside, `A`/`a`/`a.` never share one, and `con.x` never names a Windows device), and every
  scratch rmtree first checks the dir is a real dir strictly inside the scratch root (#223). The root is per-user and private (#223):
  `paths.scratch_root()` makes `<temp>/ziro-<uid>` 0o700 (explicit chmod past the umask) and uses it only while it is a real dir we own
  with no group/other bits; otherwise it never chmods or deletes it and falls back to one `mkdtemp(prefix="ziro-<uid>-")` per process
  (not failing loudly: anyone on a shared `/tmp` could then disable scratch for you). Windows keeps `%TEMP%\ziro` (per-user already,
  inherited ACL). `resolve_scratch_dir` creates the key and thread dirs 0o700 itself. The pre-#223 shared `<temp>/ziro` is never swept;
  the OS temp cleaner ages it out. `read_file`/`write_file`/`edit_file` accept `tmp://`, `glob_files` refuses. `run_shell` gets
  `ZIRO_SCRATCH` and `ZIRO_PROJECT_ROOT` (the gate root; scratch scripts run by path from it, never
  after `cd` into scratch, so their outputs land in the project) and `NODE_PATH` += `npm root -g` (host mode; global npm packages resolve from scratch scripts); `ShellGate.confine` accepts cwd under workspace OR scratch. `fs_policy.yaml`
  (`scratch_enabled`, `ttl_days`, `clear_on_resume`, `max_scratch_bytes`); `gc_sweep` daemon at launch.
- **MCP (F17/F18)** `ziro/tools/mcp_manager.py` (`McpManager` — persistent per-server session, immutable
  `ServerStatus`, re-ingests tools into the shared `ToolRegistry`, failure non-fatal). Transports stdio/
  SSE/streamable_http/websocket + OAuth (`oauth.py`, device-code when headless). `mcp_client.py` has a
  per-call invocation timeout (a slow remote once froze turns). TUI `McpPanel` (Ctrl+O / `/mcp`),
  REPL `/mcp [server]`. An MCP server may not take a built-in namespace (`tools/namespaces.BUILTIN_NAMESPACES`,
  shared with the R2/R4 trust check and `plugins/tool_map`; a new built-in namespace MUST be added there, a test
  scans the register calls) or one under it (a plugin server is `<plugin>:<server>`, so a plugin named `fs_write` is refused: `fs_write:*`
  rules would match its tools) or one already holding local tools, and an MCP tool may not take a built-in bare name
  (`submit_result`, the meta tools): `tools/bootstrap` skips it with a warning, `ziro doctor` flags the name.
  `graph/nodes.bound_tools` is the ONE name -> (qualified name, tool) map both the agent node (binding, D87
  exclusion) and the tool node (dispatch, F06 gate) use: built-ins keep their bare name, a tool whose bare
  name any other registered tool has (loaded or not, so names never move when one loads, #229) is bound as `namespace_tool`
  (`offered_names`); never re-derive a tool's name with `resolve_qualified_name`. The tool node still runs a call under an
  old bare name when exactly one active tool has it, gated on the qualified name.
- **Track E (F11–F15)** — Command system `ziro_cli/commands/` (`registry`/`session ChatSession`/`builtins`;
  `/stop` aborts the in-flight turn, both stop paths call `reset_langfuse` to clear leaked spans). Chat
  queue `ziro/queue/` (`SessionQueue` per-session steers/lines + `WorkerPool` F13 bg jobs, `queue_policy.yaml`). `WorkerPool.start` DELETES the user's finished jobs of this workspace older than
  `result_ttl_days`, with a job's own `job::<user>::` chat and media (`JobRegistry.reap`, #239); it never touches queued or running jobs, other users or workspaces, a caller's thread, a thread a kept row names, or a chat written in since.
  Voice `ziro/voice/` (all audio imports function-local; `voice_policy.yaml` default off; `voice-local`
  group). Turn core `ziro/runtime/runner.py` (`TurnRunner`; `TurnResult.to_json()` = the `chat_once` JSON
  contract; `ziro_cli/cli/runner.py` is a back-compat shim onto it). `/think <high|medium|low|off>` (F15)
  rebinds reasoning effort.
- **F58 one session queue + `/steer`** `ziro/queue/session.py` (`SessionQueue`: ONE ordered per-session
  queue of `steer`/`message`/`reinvoke`/`wake`; a steer goes first whatever its age, a wake last, arrival
  order within a class, `up` rewrites that order; ONE `threading.Lock`, and a change callback NEVER runs
  under it, so the graph thread never calls into the UI; `begin_turn()` -> `TurnSteers` (`take`/`drop`),
  `close_turn`, `settle(handle, delivered_tokens)`, `items`/`drop_item`/`edit`/`up`, message cap,
  `queue_policy.deliver_when: turn_end|all_idle`). `ziro/graph/steer.py` (`Steer` with a uuid `token`,
  `SteerSource`, `steer_message`, `strip_steer_note`): `agent_node` takes steers only through
  `configurable["steer_source"]` at the top of every model call, runs the input guard and then the
  `pre_turn`/UserPromptSubmit hooks on the text (`event_data["steer"] = True`; a blocked steer is `drop`ped
  with a `turn_notices` line), and writes the tokens it delivered to
  `steers_delivered` in the SAME update as the messages. The fixed note rides in the message, never the
  system prompt, so the cached prefix holds. Turn end order is fixed: `close_turn(handle)` BEFORE any
  token read, then `settle(handle, runner.last_delivered_tokens)` in a nested `finally` (the runner reads
  `steers_delivered` once the graph task has unwound); an undelivered steer goes back to waiting. A
  `STEER` message is a turn-boundary skip (`is_turn_start`, reprompt/latest-human scans) but a content-scan
  keep (compaction, memory extraction, export, resume replay, titles). Front-ends: TUI/REPL `/steer
  <message>` and `/queue [drop <id|all>|edit <id> <text>|up <id>]` (`ziro_cli/commands/queue_cmds.py`
  holds the shared parsing/listing; both are `SAFE_WHILE_BUSY_COMMANDS`; idle `/steer` sends its text as a
  plain turn, never through command parsing). SDK: `Agent.steer(text) -> bool` puts a steer on the agent's
  OWN steers-only queue and returns `True` only while `aturn`/`achat`/`astream` is running (never sends a
  message itself); with no consumer for a late steer, leftovers come back in
  `TurnResult.undelivered_steers` from `aturn` (and, for `astream`, as one final
  `{"type": "undelivered_steers", "steers": [...]}` event before it ends). `achat`/`chat` return only
  the reply, so a late steer there is dropped with a logged warning; so is every leftover steer of an
  `aturn`/`achat` turn that raises (the exception propagates unchanged) and of an abandoned `astream`.

## Plugins — Track J (F32–F36, F39–F42; `ziro/plugins/`)

Full Claude-Code-plugin system: discover → surface (skills/agents/commands/MCP/hooks) → trust-gate →
install (git/local/marketplace) → manage. Driven from `/plugins` (alias `/plugin`) + `ziro plugin` CLI
(`ziro_cli/cli/plugin.py`). Dangerous third-party code (shell hooks, stdio-MCP subprocesses) is **inert until
explicitly trusted** — the security spine.

- **Model + CC import** `models.py` + `manifest.py` (pure: `load_manifest`, `resolve_path`,
  `resolve_components`; every manifest key incl. `lspServers`/`outputStyles`/`experimental.themes`/
  `experimental.monitors`/`workflows`, nested `agents/`+`commands/` as `a:b`, single-skill dirs and a root
  `SKILL.md` via `discovery.enabled_plugin_skill_dirs()`, CC marketplace entry `strict` merge) +
  `adapters/import_claude_code.py` (thin caller). Import never raises: rejects land in
  `Plugin.import_errors`, shown by `/plugins info` and `ziro plugin info`. `vars.py::expand_plugin_vars`
  fills `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`/`${CLAUDE_PROJECT_DIR}` only at plugin read sites
  (`ZiroDefaults.read` for plugin `SKILL.md`, `SubagentLibrary.profile`, command templates, MCP config),
  never native ones; data dir `<USER_ROOT>/plugins/data/<id>`. Discovery also reads `<name>@skills-dir`
  plugins (`skills-dir/<name>`) from `.claude/skills` and `.ziro/skills`. Plugin http/sse `headersHelper`
  runs only when trusted (`mcp_client._run_headers_helper`, fails closed, in its own process group killed on a timeout or a cancel, the `hooks/cc.allowed_env()` allowlist plus the three `CLAUDE_*` variables); a plugin's stdio MCP server gets the same allowlist plus its declared `env` (`mcp_client._child_env` for a config carrying `plugin_id`; a user-configured server keeps the full environment); `ws` with headers is refused.
  `registry.py` `PluginRegistry`. Marketplace registry `<USER_ROOT>/marketplaces.json` (`marketplace.py`); the registry and the consent records are
  written only through `_update_marketplaces` / `_update_prompt_records` (read, change and atomic write inside one lock).
- **One frontmatter splitter** (D86): `ziro/skills/frontmatter.py::split_frontmatter` / `read_frontmatter`
  serve native skills, plugin skills, commands and agents (`core/agent_md.py::parse_agent_md_text`
  delegates to it); `tool_list` parses `allowed-tools`/`tools` in both the Agent Skills space form and the
  CC comma or list forms. Never add a second YAML splitter. **YAML from a tree someone else controls
  (frontmatter, agent-folder `settings.yaml`/`meta.yaml`) loads through `core/safe_yaml.py::safe_load`**: it
  refuses aliases (a 468-byte "billion laughs" file froze the validator and discovery) and stops at 10,000
  nodes, raising `yaml.YAMLError` like any broken YAML; never call `yaml.safe_load` on such a file.
- **Spawn ceilings (per session; there is NO single total)**: plugin monitors have no cap of their own (one process per declared monitor of an active trusted plugin; the integration review counted 4 in its setup), language
  servers 16 (`lsp/manager.MAX_SERVERS`, also the per-plugin cap `LSP_MAX_SERVERS`; 4 starting at once, each may fork its own children), CC command hooks:
  sync ones run on 8 workers, `async: true` ones at most `MAX_ASYNC_HOOKS` = 8 in flight plus a 4-worker pool,
  plugin stdio MCP servers UNCAPPED (`connect_all` gathers every trusted plugin's servers at once; each is one trusted plugin's
  declared server, consented), plus the one-shot children of an install (npm/bun, git; one install per plugin slot at a time).
  A worst case is therefore the sum of these, not any one of them. Every such child is in `core/proctree`'s registry
  (`cancel_session` ends them all).
- **Surfacing** enabled components fold into the running agent, namespaced `<plugin-seg>:<name>` (`discovery.plugin_namespaces`: the last id segment, but the WHOLE id with `/` as `-` when two plugins share it, `aaa-foo:rev` and `bbb-foo:rev`, so an agent, its owner, trust, tree and shell grant always come from ONE plugin; skill ownership compares FULL ids),
  native-shadows-plugin: skills (root chain; `disable-model-invocation` skills never reach the model,
  `SkillLibrary._read_source`), agents (spawn-only subagents `<plugin>:<sub>:<name>`; `tools`/`disallowedTools`
  map through `plugins/tool_map.py::CC_TOOL_MAP`, no `tools` inherits the parent's rights, both only when the
  plugin is trusted; capped by `resolve_child_allowed` then `ceiling_withheld`; `model`/`effort` map to tiers
  in `plugins/model_map.py`; `autoCompactWindow` becomes the child's `CompactionConfig.model_context_window`
  and `memory: user|project|local` gives a trusted child `memory:*` (within parent rights) on its own agent
  scope only via `configurable["agent_memory"]` read by `memory/scopes.py::resolve_scopes` (`local` acts as
  `project`, D99); runs whose config has no `plugins_headless: False` (queue jobs) spawn them toolless),
  skills and commands under `#` (`plugins/invocables.py`, CC naming, skill wins a clash, one argument standard
  `$ARGUMENTS`/`$N` 0-based/`$name` everywhere through `skills/frontmatter.py::substitute_arguments` (D95; there
  is no `$1`-first `expand_template` any more), `context: fork` via `subagents/fork.py`; an inline `#` run
  applies the entry's `model`/`effort`/`disallowed-tools` to that turn via `additional_kwargs["ziro_turn_overrides"]`,
  `TurnRunner._turn_overrides` and `ChatSession.turn_overrides`, `configurable["turn_exclude_tools"]` (D87; the excluded tools stay bound so the
  cached prefix holds, a tail note names them and the tool node refuses the call, #209)),
  MCP (`merge_plugin_mcp_servers`; http/sse safe, stdio inert unless trusted), hooks (CC→ziro event map, gated
  at fold time in `graph.py::_fold_plugin_hooks`).
- **Plugin shell steps**: trusted `!` blocks run UI-side before the turn through the agent's own
  `shell:run_shell` and F06 verdict (`plugins/shell_blocks.py`), `ask` shows `ApprovalModal` with the
  `plugin command` chip, output `@` escaped; untrusted blocks are stripped. `/plugins trust|untrust <id>` and
  `ziro plugin trust|untrust <id>` trust a discovered (CC-installed) plugin.
- **Extras (PR 6)** `ziro/plugins/{extras,output_styles,bundles}.py`, `ziro_cli/tui/cc_theme.py`. Each is
  inert until the plugin is ACTIVE and trusted (`plugin_dangerous_allowed`, no `pending_trust`). **`bin/`**:
  `extras.plugin_bin_dirs` APPENDS (never prepends) the dirs to the `run_shell` PATH on EVERY call (computed in a worker thread, off the graph loop, and NOT memoised: it costs a tree signature per trusted plugin with `bin/`, about 20 to 40 ms, because an edit inside a trusted tree must revoke the dir at once), through
  `ZIRO_PLUGIN_BIN` (`tools/shell.py`) and an export that runs AFTER the login profile, so a `bash -l` profile
  that assigns PATH cannot drop them; it needs `configurable["plugins_headless"] is False` (missing = inert), a
  dir that stays inside the tree (no escaping symlink) and no path separator in it; a persistent bash respawns
  when the set changes. **Output styles** `<plugin>:<name>`: a consent-gated prompt grant (`prompt_grant`, bound
  to the content hash), main agent prompt only, the body FENCED as plugin text (`text.prompt_block`) and re-read from the style file after the trust check (never the import snapshot);
  precedence `force-for-plugin` > `-p --output-style` > `/output-style` (per workspace, `ui_prefs.json`). **Themes**
  `<plugin>:<slug>` (built by `text.theme_id`, the one function behind `/theme` and the info block) are read-only data palettes (hex colours only, known keys only); a WCAG AA contrast guard
  (4.5:1 text, 3:1 borders) falls back per slot until every approval, consent and error pair passes, and
  `/theme` and the `/settings` list build their names from one `discover_palettes()` snapshot (`theme_choices(palettes)`) (the REPL re-applies it after `/plugins`).
  **Bundles** `.mcpb`/`.dxt` extract (zip-slip and size caps) to `<plugin>/.mcpb-cache/` (Claude Code installs:
  `<USER_ROOT>/plugins/data/<id>/mcpb-cache/`) ONLY once the plugin is trusted (run-time `bundle_runtime_config`; the import reads `manifest.json` straight from the zip for the consent and extracts nothing; a cache dir that is a link is refused, and a local archive under a root `node_modules`/`.git`/`.mcpb-cache` or behind a symlink is "not found", because the trust hash would not cover its bytes); the archive binding, env consent and url-bundle rules are under
  "Trust hash" and "Bundle consent". **Info block**: `/plugins info` and `ziro plugin info` list each extra with its state as the RUNTIME sees it
  (the same functions that launch: thread override, policy gate, headless flag, cached trust verdict; the archive digest is
  memoized per path, size, mtime and inode, and a tree that has to be rebuilt IS rebuilt, under the bundle lock) and the real reason when one would not start (missing archive, blocked, option unset,
  needs consent).
- **Plugin monitors (D56, D101)** `plugins/monitors.py`: a trusted plugin's long-running watcher, one
  process-wide `MonitorManager` per session. **Fail closed**: a monitor starts only when the run carries the
  EXPLICIT interactive marker (`plugins_headless: False`, D66) AND the `monitors` key (only the TUI launcher
  and the REPL set it, never `-p`, a queue job or the SDK) AND the plugin is trusted
  (`trust.plugin_dangerous_allowed`, force-inert under `ZIRO_STRICT_SECURITY`) AND the ledger holds no
  `pending_trust` for it; a child (`subagent_depth`) never starts one. The command is vetted with the SAME chain
  `run_shell` uses for the RUNNING agent (`tools/shell.py::evaluate_shell_command`): the F06 verdict for
  `shell:run_shell` (a `deny` refuses the command, and so does an `ask`: a monitor starts without a human, so
  an unattended process can never be approved; only an explicit `allow` starts one), the agent's own
  `ShellConfig` (its denylist, its allowlist, its confinement) and the `ShellGate` backstop (`DEFAULT_DENY`);
  a refused command is never started and the refusal is reported ONCE (to the USER only: a refusal is not a
  monitor line, so it reaches neither the model nor the wake). A refusal is NOT final: the monitor is re-armed
  as soon as the chain allows the command again (the user switched to an agent or a mode that permits it), so
  the "ask" verdict of the shipped `default` agent does not kill a monitor for the whole session. A permission
  policy that cannot be LOADED is a refusal too (fail closed): without the F06 verdict no monitor runs. The
  chain is RE-EVALUATED when the agent or the
  mode changes (`monitors.revalidate`, called by `TurnRunner.switch_agent`/`set_mode` and by every sync): a
  monitor whose new verdict is a refusal is stopped. The process is a file-backed background shell under `<scratch>/monitors/`
  (invisible to `/tasks`, `read_shell` and `kill_shell`), leads its own process group (killed as a tree), is
  SPAWNED through the agent's own `ShellConfig` (`shell.spawn_with_config`, the seam `run_shell` uses: the sandbox
  launcher, the interpreter, `env_passthrough`), so a monitor never escapes a sandbox the agent has, and
  gets the scrubbed `env_passthrough` plus the plugin's `bin/` (host mode only) through `PLUGIN_BIN_ENV` (the path-separator
  guard of `extras.bin_path_is_safe` applies). The output is read on a background task every 0.5 s as RAW bytes (`BackgroundShell.read_new_raw`: no human
  footer, an incremental decoder; the tail of an exited monitor is drained, bounded), never
  stdout/stderr, the delta READ is bounded at the source (`_tail_file`), the line at 1,000 chars, the output
  file at 8 MiB, the pending lines at 1,000 per thread; every line is SANITIZED (no ANSI, no control
  characters) and reaches the model FENCED as plugin data (never an instruction). **One per session**: the
  "already started" mark and the spawn ceiling belong to the manager, so a thread switch never starts a second
  copy and an exited monitor frees its slot (its process GROUP is killed too: a child the command backgrounded does not outlive it, `BackgroundShell.kill_leftovers`). The `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`/`${CLAUDE_PROJECT_DIR}` paths are quoted for the quote context they land in (`monitors._quote_path`: plain paths as they are, otherwise single-, double- or no-quote style; a path with special characters inside `$(..)`, backticks, `<<` or `$'..'` refuses the monitor). The lines follow the session's CURRENT thread
  (`manager.switch_thread`, called by `TurnRunner.switch_thread`/`new_thread` and
  `ChatSession.switch_thread`/`clear_thread`): the model of the active thread reads them and the REPL prints
  them there; a `/clear` drops the lines the cleared conversation had not read but keeps the processes (D101).
  A plugin that leaves the registry (an uninstall) or loses its trust has its monitor stopped; a plugin that is
  merely DISABLED keeps its process but its lines reach neither the model nor the UI (D56). The teardown stops
  the monitors FIRST (before any long await) and waits (bounded) for the killed trees. The opt-in wake (D101,
  `plugin_config.yaml`'s `monitor_wake`) is TUI-only: a delivered line may start a turn (at most one per 30 s
  per monitor, at most 3 turns per 5 min); the REPL never starts a turn by itself. **A wake never cancels a user
  turn**: the turn worker is EXCLUSIVE, so the wake is queued BEHIND the lines the user typed (`_pending_wake` +
  `_turn_scheduled`, which follows the worker handle: a worker cancelled or replaced before its first step is not a scheduled turn) and runs in the same drain worker, and the drain RE-READS the opt-in, the plugin's
  trust/active state and the thread's unread content before it fires. The plugin-controlled label is reduced to a
  safe charset (no `@`, no bracket, no whitespace: it is a name, not free text) and the wake's human message is
  tagged synthetic (`ziro_monitor_wake`) and built with `parse_refs=False`, so it never becomes a file reference.
- **Frontmatter (D86)**: one parser `ziro/skills/frontmatter.py` (re-exported as `ziro.plugins.frontmatter`)
  for Ziro's own skills, plugin skills and plugin commands: Agent Skills core (`name`, `description`,
  `license`, `compatibility`, `metadata`, `allowed-tools`), CC extensions, unknown keys ignored, both
  `allowed-tools` forms; it never rejects, `validate_open_standard` returns the warnings (PR 7). Native skills
  gain `disable-model-invocation` and `when_to_use`. `plugins/frontmatter.py::apply_frontmatter` runs at import
  (skill `hooks` stored as `payload["hooks"]`, registered by PR 3).
- **Effort (D88)**: levels `off`, `low`, `medium`, `high`, `xhigh`, `max` (`core/config.py::VALID_REASONING_EFFORTS`);
  each adapter's `supported_efforts(model)` and `llm/registry.py::clamp_effort` lower an unsupported level
  (logged once); a provider 400 naming effort or reasoning marks the level rejected (`mark_rejected`, kind
  `effort:<level>`) and `agent_node` retries one level lower via `lower_effort_adapter`.
- **Plugin agents and shell (D70, D94)**: plugin agents get shell only through Ziro's native subagent rules
  (`resolve_child_allowed`, the spawn ceiling, the child's own permission policy); where a native child is
  denied shell, a plugin child is too, unless the parent agent's `plugin_config.yaml` `agent_shell` lists the
  plugin (ids or `"*"`, trusted plugins only, recorded as a `permission_widen` grant): then the child's own
  default shell deny is lifted and the parent's shell verdict decides, so a parent that asks before shell
  still withholds it. `configurable["plugins_headless"]` (missing means headless) is the one source of "no
  human can answer" for plugin trust (D66). A plugin agent's narrowed tool set does not confine its own
  children: descendants take their rights from the parent core plus their own state (ceilings, exclusions,
  memory narrowing and headless still propagate).
- **Trust** `ziro/core/trust.py` — keyed `plugin_id + content-hash` (file edit → hash drift → auto-revoke).
  Gate `plugin_dangerous_allowed(...)` **force-inert under `ZIRO_STRICT_SECURITY` or an unattended
  queue job** (fail-closed); a `-p` run honors recorded trust like the TUI (`TurnRunner._plugins_headless`). `consent.py` manifest.
- **Installer** `installer.py` `stage()`→`commit(decision)` (`install`/`safe_only`/`cancel`); ledger
  `<USER_ROOT>/plugins/installed.json` (owns ids and paths: `<market>/<plugin>` for marketplace installs,
  and records `market_source`). Never raises. Ids are `plugin@market` or `market:plugin` (CLI, REPL and
  `config`/`trust`/`untrust` take both; a discovered Claude Code id wins a clash). The engine normalizes the id itself in
  `update`/`remove`/`enable`/`disable`/`retrust` (`normalize_plugin_id`, which falls back to the ledger, so both forms
  still resolve after the marketplace is unregistered). A plugin the marketplace renamed and installed again keeps its
  ledger id (`_id_of_entry` follows the marketplace's `renames`): one id, one tree, one consent. `remove` puts the
  ledger entry back when the tree could not be deleted. `install_from_arg` /
  `stage_from_arg` are the one entry for CLI and REPL, so every marketplace install is ledger-linked.
  `/plugins install <src> [ref]` is staged→confirm (`/plugins confirm [safe]`/`cancel`; a second staging
  cancels the first; every staging has its own `.staging-<pid>-<id>` dir, stale ones swept by `cleanup_orphans` (only the dirs of a process that is GONE: a staging of a live owner is never swept, so an install that waits for a consent overnight survives)), then live hot-load (skills reindex + `McpManager.sync_servers()` + macro re-register,
  no restart). `/plugins install`, the command-source `confirm`, `update` and `marketplace search` run their fetch in a worker
  thread behind `pending_coro` (`builtins._stage_in_thread`), never on the UI thread; the `confirm` COMMIT
  (`installer.commit`: the tree copy + the Node install) and the retrust run the same way
  (`builtins._commit_in_thread`), and the dependency staging after a commit is a worker job too;
  `_LogConsole.print` posts
  non-UI-thread writes to the UI thread. `update` never pre-revokes trust and never re-enables a disabled
  plugin; `retrust` re-consents an installed tree and is BOUND to the tree shown: the dry run returns its
  `content_hash`, `/plugins confirm` passes it as `expected_hash` (a newer version refuses), and the tree is
  re-checked after the consent returns; `/plugins confirm safe` never runs a pending command source. A cancelled install, update or retrust exits 2 in the CLI.
  A plugin command is a UTILITY op, not a session switch: the TUI runs it through `_run_utility` (no
  "Switching ..." notice, the transcript is not cleared).
  TUI `PluginPanel`.
- **Validator** `plugins/validate.py` (`ziro plugin validate`, standalone, never `config doctor`): strict checks over the lenient
  PR 1 parser, plus skill frontmatter against the open standard (D86). PURE READ-ONLY (no extraction, no trust or binding hash,
  no cache writes; a test pins zero files created). Every read is capped (`read_json_capped` 1 MiB, FIFOs, deep YAML/JSON, 5000
  components per kind, depth-32 `scandir` walk, 1000 findings per level) and each stage is isolated, so one hostile tree
  cannot crash or hang it. Messages are sanitised AT SOURCE in `ValidationReport.add` (`printable_ascii`, 400 chars, URL
  credentials redacted). ONE reserved-name rule: `vendor_policy.plugin_name_verdict`, shared with the installer (D102);
  a vendor policy that cannot be read is one error, not a pass. Bundle components are notes, never errors. A
  `hooks`/`.mcp.json`/`.lsp.json`/themes/monitors file that is not valid JSON is an error (the loader drops the whole file).
  `core/readonly.py` (`read_capped`, `read_text_capped`, `read_only()`/`is_read_only()`) is the ONE capped reader of
  plugin-controlled files and the read-only switch: route any new plugin read through it. A marketplace.json is capped
  at the runtime's `marketplace.MAX_MARKETPLACE_JSON_BYTES` (one constant), a plugin.json at 1 MiB. A
  `.agents/plugins` marketplace lacking `owner` is a warning (CC never reads it).
- **Inline plugins and `--plugin-dir`** `plugins/inline.py` (`ZIRO_PLUGIN_DIRS`, `os.pathsep` list, max 16): a session-only
  plugin with its OWN id `inline/<8 hex of its resolved root>/<name>` (the source is part of the id, so two sources that
  declare one manifest name never share user config, keyring secrets, data dir or trust; the last segment stays the name every
  namespace uses; moving the source, or rebuilding a zip, is a new identity and a new consent; the disable flag stays
  `<name>@inline`, and a CC `pluginConfigs["<name>@inline"]` entry is not read; `inline` and `skills-dir` are reserved
  marketplace and owner names). It never inherits an installed plugin's trust, user config, keyring secrets, data dir or
  enabled flag, and a same-named install is shadowed for the session only (D60). Loading writes no installed, enabled
  or trust ledger. Trust is PR 2's hash-keyed `/plugins trust inline/<hex>/<name>`; every inline MCP server, remote too,
  needs it (no install consent; the consent block and `plugin info` list a remote one as a `remote_mcp` grant). Discovery with injected roots (tests, the SDK) never reads the env list unless `inline_dirs` is passed. **An inline tree is loaded in place, never staged, so the hash-excluded root dirs are not
  stripped: a plugin whose root holds unhashed code there (see "Trust hash") is never trusted** (note on the plugin), and
  its bundle cache lives in the plugin data dir, not in the tree. Relative or non-plugin env entries, `/` and the home dir
  are refused; `--plugin-dir` stores resolved absolute paths, refuses a path that holds `os.pathsep` or is no plugin
  (exit 2), and `ZIRO_PLUGIN_DIRS` is stripped from MCP/helper children and never read from a dotenv layer
  (`env_store.load_env_layers` restores the process value; only the real env and the flag count). Disable flags FAIL
  CLOSED: unreadable flags load nothing. A `.zip` goes ONLY through `bundles.ensure_extracted` -> PR 5
  `fetchers.safe_extract` into `<USER_ROOT>/plugins/.inline/<stem>-<sha256[:12]>/` (a link as that dir is refused),
  bound to the zip sha256 (re-verified each use, rebuilt on mismatch); never the cwd. A zip without a plugin leaves
  nothing behind, and extractions nobody loaded for 14 days are swept (`<tree>.used` stamp next to the tree).
- **Sources and installs**: `plugins/fetchers.py` fetches every CC source kind (`github`/`url` as git,
  `git-subdir`, `archive`, `npm`, ask-first `command`); `sha` pins clone non-shallow; git runs
  non-interactive with `core.fsmonitor=false` and WITHOUT the user's global and system config
  (`git_env`: `GIT_CONFIG_NOSYSTEM`, `GIT_CONFIG_GLOBAL` = a temp file holding only the user's
  `credential.*` entries, so a fetched repo's `.gitattributes` can never reach a filter the user's config
  defines; the command-line scope variables `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_*`/`GIT_CONFIG_VALUE_*`/
  `GIT_CONFIG_PARAMETERS` are dropped from the child env, because they outrank the global file;
  `HOME` stays for ssh, unless the git is older than 2.32 (which ignores `GIT_CONFIG_GLOBAL`): such a
  git gets a scratch `HOME` and `XDG_CONFIG_HOME` holding only the credential section, so the user's
  config stays out of it too — the git version is read once and cached (`fetchers.git_version`)); a source
  that carries a credential ANYWHERE (the userinfo of a url, a `token=`/`access_token=`/`key=` query or
  option, a `ghp_`/`glpat-`-shaped value, a `Bearer`/`Basic` value, or a header value) is refused
  everywhere a source is stored (marketplace add, install, download) so it never reaches the registry, the
  ledger or a log, and any stored one is shown through `fetchers.redact`; downloads are https-only, DNS-pinned, max 5 redirects, never
  loopback/link-local/metadata (`classify_address`), archives bounded (entries, bytes, zip directory) and
  extracted through `safe_extract` (a corrupt archive of any kind leaves as `FetchError`); `installer._stage_spec` refuses a link that resolves outside the staged tree for EVERY source kind
  (`fetchers.refuse_escaping_links`, after the strip; it runs once, so a new kind is covered); npm runs in an empty tmp cwd with empty user/global config and the
  registry forced, and refuses tarball-looking names. Every child runs in its own process group and a
  timeout kills the tree (`core/proctree.py::kill_tree`, the one helper, shared with shell and CC hooks; it
  only signals a group the child leads and never our own). Every such child (npm/bun, git, command sources, CC hooks, monitors, the `headersHelper`) is also registered with
  `proctree.track`/`untrack`; SIGHUP/SIGTERM (`lsp/process.py`) and the front ends' teardown (`_cancel_children`) call `proctree.cancel_session()`, which kills them all and refuses new ones
  (`track` kills a child started afterwards), and `stop_auto_update()` kills the auto-update thread's children by thread name. Wrap a spawn and its `track` in `proctree.spawning()`, and nothing else: a signal
  in between is deferred and re-sent on the way out, so the child is never left behind (#177; `tests/test_proctree_spawning.py` lists the sites). `install_node_deps`/`prepare_node_deps` hold a
  cross-process per-slot lock (`locks/node-install-<hash>.lock`), so the sweep of `.node-install-*` never deletes a running install; `ensure_enabled_node_deps(stop)` ends between plugins.
  `state/fileio.file_lock` is ONE lock per lock file (a long bundle extraction blocks only its own path) and re-entrant per thread. `fetchers.download` has ONE policy: every hop goes through
  `policy_hop_refusal` (archives, url marketplaces and url bundles alike); behind `HTTPS_PROXY` it connects through the proxy by NAME after vetting the target (`NO_PROXY` is judged on the original host; a
  malformed proxy setting is a `FetchError`); git runs with `protocol.allow=never` plus `https`/`ssh` allowed (`GIT_PROTOCOL_CONFIG`), `marketplace add` accepts only https/ssh/`git@` git remotes, and a dependency's own source is
  judged (`spec_refusal`) before `git ls-remote`. A `command`
  source refuses control characters and shows its argv with visible escapes before the prompt; off a TTY
  it is refused. Installs live in `<plugins>/.versions/<slot>/<version>-<hash8>/` (slot = last id segment,
  so same-named plugins of two marketplaces collide); old trees get a sibling `.orphaned_at` and are
  removed after 14 days. Local installs record the resolved source path and refuse symlinks that escape
  the tree. A dependency in `plugin.json` (the marketplace entry's `dependencies` when the manifest declares none) installs one level only (the named plugin's own `dependencies`,
  `semver.py` ranges, an entry `sha` pin kept and checked against the range); nested ones get a note.
  A dependency that is NOT installed keeps its dependent OFF (the plan's rule: the active set is closed over
  the dependencies), and `discovery.dependency_status_lines` says so, with the fix (the install command, or
  "the marketplace does not offer it"), in `ziro plugin list`, `ziro plugin info` and `/plugins`; installing
  the dependency later brings the plugin back on its own, with no reinstall.
- **Trust hash** (`core/trust.py`, `TRUST_HASH_ALGO = 4`: every path and content is length-prefixed, so no two trees share a hash; a record of algorithm 3 (or older) is recomputed under ITS OWN framing and migrates only when that still matches) skips `.git/`, `.mcpb-cache/` (except top-level `.mcpb-cache/downloads/`,
  which is hashed; a staged tree has every `.mcpb-cache`, `node_modules` and `.git` (any depth) stripped, so a plugin cannot ship unhashed code there; every tree LOADED IN PLACE (a Claude Code install, an unledgered native plugin, a `skills-dir` plugin, an inline one) is never staged, so `trust.unhashed_root_content` makes a non-empty root `node_modules`, a `.mcpb-cache` holding more than `downloads/` and any of the three as a link block the consent and every trust verdict for it (only a tree the install ledger owns, `installer.is_staged_tree`, is exempt; discovery adds a "never trusted" note); the walk does not even list the excluded root dirs) and `node_modules/` (D103: `package.json` and every lockfile stay hashed, so installing
  or repairing packages never untrusts). An extracted `.mcpb`/`.dxt` bundle lives in that excluded cache, so it
  is bound to the consented ARCHIVE bytes: the ARCHIVE is the authority (`plugins/bundles.py`: the archive is
  re-hashed and the tree is compared with the files the archive holds, derived from the archive's own bytes),
  and the record OUTSIDE the plugin tree (`<USER_ROOT>/bundle-records.json`, keyed by the install's cache dir,
  the archive's sha256 AND the plugin's content hash, holding the path of the tree it vouches for) is only a
  CACHE: a record that was planted together with a tree never makes that tree pass, because the tree is
  compared with the archive and never with the record. Before every use (the run-time resolution
  and the MCP launch alike; the import extracts nothing) the tree is verified, and a mismatch (a planted tree, an edited file, an archive
  that was touched after the extraction) is removed and rebuilt from the archive; the check, the delete and the extraction run under a cross-process
  lock keyed by the cache dir (`state/fileio.file_lock`), the archive digest is memoized per (path, size, mtime_ns, inode)
  except at the launch seam (`verify_at_spawn` hashes for real), and the record file never decides what is deleted (only
  a `<stem>-<digest>` tree of the same cache). A file that was ADDED to the
  tree is ignored (a server may write its own state next to its code), but a file the server's interpreter
  would load (any code suffix, `.pth`/`.pyc`/native libraries, `sitecustomize`/`usercustomize`, `.npmrc`/`package.json`,
  anything under `node_modules` or `__pycache__`), a symlink, a hard link or a device
  file among the new ones is a rebuild (bundle servers run with `PYTHONDONTWRITEBYTECODE=1`), and a recorded file that was modified or removed is a rebuild too. The
  marker inside the tree
  is information only and is never honoured. The skip applies to the ROOT of the plugin tree ONLY: a nested
  `.git/`, `.mcpb-cache/` or `node_modules/` is content and stays hashed, because a plugin's `bin/` can put
  an executable of a nested directory on the PATH and the consent has to cover it (D53). A tree holding a directory the walk cannot enter is never
  consented to and its hash folds that path in. The trust store is written under a file lock, atomically (`state/fileio.file_lock`; the lock file holds one byte, so the Windows `msvcrt` lock really engages; on POSIX a SYMLINK at the lock path is refused (`O_NOFOLLOW`) and the write is refused too, because a lock that acts on another file is not a lock; on Windows there is no `O_NOFOLLOW`, so the lock path is opened as it is and the write stays atomic). An algorithm-1 record (no marker: every file of the tree was hashed) migrates silently (also when the legacy and current hashes agree) only when the
  tree holds no symlink resolving outside the plugin root; otherwise the legacy comparison keeps
  applying. A link resolving outside the root is folded into the algorithm-4 hash as its link TEXT (tag `O`), so such a link
  can never join a consented tree (also a root `.mcpb-cache` that is a link: the old consent stops matching and the extraction still refuses it; the number stays 4 because algorithm 4 was introduced in this same stack, and an algorithm-4 record of such a tree simply mismatches, so it re-consents); an algorithm-2/3 record of a tree holding one is marked `needs_consent`. An algorithm-2 record (the excluded names were skipped at any depth) migrates only when the tree holds nothing under a nested excluded directory: otherwise that content was never covered by the consent, so the hash changed and the plugin needs a new consent (the record is left in place, MARKED `needs_consent`, so `ziro plugin list` / `/plugins` show "pending consent" and the retrust hint; it is never silently re-trusted). A future-algorithm record is never rewritten. The marketplace entry is written into the tree
  as `.ziro-entry.json`, so the hash covers it, and the entry `source` is rewritten to the canonical `./`
  when it resolves to the marketplace root (`plugins/entry_source.py::source_resolves_to_root`, the one
  place that decides "is root"). K10: a root entry that lists `skills` loads only those, never the default
  `skills/` folder. **The trust verdict is CACHED** (`core/trust.py::tree_signature_state` + `_verdict_cache`): a
  check hashes the tree only when its cheap signature (the paths, the sizes, the mtimes, the file ids, the
  directory mtimes, the file count and the CHANGE STAMP of every entry) or the record changed, so a hot path (the
  output style on every model call, the `bin/` set on every shell call) never re-hashes an unchanged tree. The
  signature walk is PRUNED like the hash (the root `.git`, `node_modules` and `.mcpb-cache`, but `downloads`, are never
  entered), so a bundled server writing state in its extraction dir does not change it. The
  signature is a change detector, not a hash: the change stamp (the ctime on POSIX, which `utimes` cannot forge)
  catches an edit that restores both the mtime and the size, and the file id catches an atomic replace. Where the
  platform has NO such stamp (Windows, where the ctime is the CREATION time) the signature is only a hint, so a
  cached "trusted" verdict is never served there (the tree is hashed again): a stale "trusted" can never outlive an
  edit on any platform.
- **Bundle consent and its residual** (`plugins/bundles.py`, `plugins/extras.py`): a bundled MCP server carries a
  `process_spawn` grant, so the consent asks for it and shows what runs: the command, the argv, the ENVIRONMENT
  (the names and the values, a sensitive option redacted, a loader variable like `PATH`, `LD_PRELOAD`,
  `NODE_OPTIONS` or `PYTHONPATH` marked as dangerous) and the sha256 of the archive the server runs from. A
  sensitive value NEVER reaches a command line (PR 4's rule: an argv entry shows in `ps`): the bundle is refused
  and the env carries `CLAUDE_PLUGIN_OPTION_<KEY>` instead. A url bundle is only served from the HASHED tree of
  the plugin (a Claude Code install's url bundle gets the "not downloaded" note, because its cache lives in the
  Ziro data dir, outside the trust hash), a url that carries a credential is refused before it is fetched, stored
  or printed, and a bundled server is ANCHORED to its extraction (its working directory is the extraction dir, and
  a path it names has to stay inside it; the entry point, the command and the paths in argv must be files the ARCHIVE holds, so a file added to the tree can never be the code that runs). A url bundle's download is guarded (https, PR 5's `fetchers.download`, count and total-byte caps) and lands in `.mcpb-cache/downloads/`, which is hashed: changed bytes change the trust hash and need a new consent. The extraction is verified again at the launch seam
  (`tools/mcp_client.py::_build_connection`), because the config is resolved long before the process starts.
  **RESIDUAL**: the binding between a tree and the consented archive is a digest, not an authenticated channel:
  a writer to the USER ROOT can already edit `trusted.json` (and the plugin tree with it), so it can already make
  Ziro run code it consented to. The bundle rules close the gap that existed BEFORE the consent (a planted tree
  and a forged record next to it, a bundle served from outside the trust hash, a secret on the command line), not
  the user root itself.
- **Policy and auto-update**: CC `strictKnownMarketplaces`/`blockedMarketplaces` enforced on add, install,
  update, auto-update, search/refresh (a refused marketplace is never fetched) and session start
  (`cc_settings.marketplace_allowed`; `discovery.policy_blocked_pairs()` is the one set the activation and
  the notices read). An unpinned blocklist entry blocks every ref/path of that repo (a pinned one only its
  own); the allowlist stays exact. The entry's own source is checked against the blocklist only, for EVERY kind (`marketplace.spec_refusal`):
  an `archive` as its url (`_canon` folds the GitHub archive, `codeload`, `api` tarball and `ssh.github.com`
  spellings into `github.com/<owner>/<repo>`) plus its host, an `npm` entry as its registry host, a `command`
  is refused while any policy is set (no policy can read what a command fetches). Entry git sources are
  `https`/`ssh` only. The ledger
  records `market_source`, so re-pointing a marketplace does not un-block an installed plugin; untrusted
  project settings contribute nothing to either list. `extraKnownMarketplaces` are offered once per source
  (`marketplace_prompts.json`, keyed by name plus canonical source, global across projects; a refusal is
  recorded and not re-offered) and registered with the structured CC source (kind, `ref`, `sha` kept) only
  with a human consent (`register_extra_marketplaces(consent=True)`, refused under `ZIRO_STRICT_SECURITY`
  and headless). `ziro plugin marketplace accept` needs a TTY or `--yes` and fails closed otherwise;
  `/plugins marketplace accept|decline` is the REPL form (accept prints each name and source before it records);
  the prompt names each source and any auto-update.
  `plugins/autoupdate.py` runs one pass per interactive session after the first turn (random delay up to
  10 min, daemon thread `THREAD_NAME`, `stop_auto_update()` at teardown; never headless, never
  `ZIRO_STRICT_SECURITY`); each session gets its OWN stop event, so a slow pass of a previous session
  cannot silence the next one; auto-update default is off except the official marketplaces
  (`vendor_policy.yaml`) and a CC `autoUpdate` only fills a missing user record (the user's opt-out wins). It
  never removes (a plugin the marketplace dropped is marked `unlisted` and kept) and a dangerous, persona
  or new/changed MCP-server update stays `pending_trust`: inert, with no MCP server surfaced, until
  `retrust`. Notices go to the TUI/REPL with markup off, never stdout in `-p`/`--json`, and the thread's
  loguru records go to `<workspace data>/logs/plugin-autoupdate.log`, never stderr
  (`main._route_autoupdate_logging`).
- **Node packages (D93)**: `plugins/node_deps.py` installs a Ziro-installed, consented plugin's packages the
  way Claude Code does, under strict rules. A `node_modules`, `.mcpb-cache` or `.git` a plugin SHIPS is never kept: every staged
  tree is stripped before hashing (fail-closed on an unreadable dir) and the packages are rebuilt from the
  hashed lockfile; the record of what Ziro installed lives in a Ziro-owned state file keyed by the install id
  (`<USER_ROOT>/node-deps.json`: the tree path plus the lockfile and `package.json` digests), NEVER in the
  tree or next to it, so a tree (or a shipped marker file) can never vouch for its own packages: only a
  tree whose record matches counts as `present`, every other one is removed and rebuilt. The shared strip
  also removes a shipped marker file (any `*.node-deps.json` or `.ziro-node-deps` in the tree). Inputs:
  `package.json` plus `bun.lock`, `npm-shrinkwrap.json` or `package-lock.json`
  (in that order, next manager if one is missing); exact pins from the default registry host over https (a backslash, userinfo or whitespace in the url means no host),
  no git/file/tarball deps, no `overrides`/`resolutions`/`pnpm.overrides`. Runs in a separate
  `.node-install-*` folder holding only those two files, scrubbed env, empty npm/bun config, 60 s,
  `npm ci --ignore-scripts` or `bun install --frozen-lockfile --ignore-scripts`, then `node_modules` is
  moved in. Gate is `node_deps.consent_block`, one function for every path: not `ZIRO_STRICT_SECURITY`, not a
  headless run (`ziro plugin` with no TTY and no `--yes`/`--safe`; the session repair and auto-update thread only
  run in interactive sessions), and the install ledger holds `consent` = `install` or `safe_only` for this tree
  (not `pending_trust`, ledger `content_hash` equal to the tree, and the trust record valid when the plugin has
  one). NOT a dangerous-trust record, and NOT "no dangerous component": "dangerous" is not a static analysis of the plugin, it is the set of
  components the importer attaches `shell_exec`/`process_spawn`/`permission_widen` grants to (hooks with commands,
  MCP/LSP servers and `headersHelper`, monitors, `bin/`, bundles, `!bash` in commands/skills) plus prompt-injecting
  extras (output styles, persona), summed in `ConsentManifest.has_dangerous`. A script shipped in the tree that the
  model later runs through `run_shell` is not a component; the shell permission policy governs it. So the safety of the
  install rests on it executing nothing (the rules above) and on the consent, never on "nothing dangerous in
  the plugin"; a `safe_only` plugin gets packages too (nothing runs them unless a trusted component does). Skip
  reasons: `not consented`, `consent needs renewal`, `blocked by strict security`, `not installed in a non-interactive
  run`. A ledger entry written BEFORE the `consent` field existed gets a one-time, lazy, conservative backfill
  (`installer.backfill_consent`, called where `consent_block` first meets an entry without the field, so the
  session repair covers it; never per turn, never raises, under the ledger lock, the field's presence is the
  marker): an installed entry exists only because the consent flow completed, so `consent` becomes `install` when
  the entry is `trusted` or the plugin has no dangerous grants, else `safe_only` (a dangerous plugin installed
  untrusted). Never for a `pending_trust` entry, a tree whose hash no longer matches the ledger (stays
  `consent needs renewal`), or a source the marketplace policy now blocks; inline plugins are never in the ledger. Runs at install, version update, `retrust`, and on the auto-update thread (after its
  start delay) when an enabled plugin lacks them. Any skip or failure keeps the plugin with the note
  `dependencies not installed: <reason>` (informational, does not switch the plugin off). Residual: a
  Ziro-installed `node_modules` stays mutable on disk after consent. Claude Code installs are never
  touched. Tests use fake `npm`/`bun` on PATH (`tests/plugin_fx.fake_bin`).
- **Vendor policy (D102)**: reserved plugin and marketplace names and the official marketplaces (auto-update
  default) live only in `ziro/plugins/data/vendor_policy.yaml`, read through
  `plugins/vendor_policy.py::load_vendor_policy()`; never hardcode them in Python
  (`tests/test_plugin_vendor_policy.py` guards it).
- **Thread-scoped activation**: installation/trust are global, ACTIVATION is per-thread
  (`threads.json plugins:{id:bool}` override). `discovery.effective_active_ids(tid,*,gate=)` precedence
  thread override -> Ziro global state (plugins_state.json) -> CC enabledPlugins -> defaultEnabled, then
  dependencies close the set before the gate (a missing or gate-denied dependency keeps its dependent off);
  enforced hybrid at point of use per surface. In-session `/plugins enable|disable` + TUI panel write only
  the thread override.
- **Plugin policy (`plugin_config.yaml`)**: config is a GATE, state stays state. `PluginConfig`
  (`ziro/spec.py`: `enabled`/`allow`/`deny` globs/`preapproved_marketplaces`; the last is discovery-only —
  it auto-registers fetch origins, never skips consent/trust). **Per-agent opt-in**: an agent with NO
  `plugin_config.yaml` from any layer surfaces ZERO plugins, and a malformed file **fails closed** (so does an unreadable `settings.yaml` or a raising loader:
  the gate becomes `enabled=False`, never `None`). Only
  `agents/default/` ships permissive (pinned by `test_bundled_generalist_policy_is_permissive`).
  Enforcement = `apply_plugin_gate` in `effective_active_ids`; `_resolve_plugin_gate(profile)` lives in
  `discovery.py` (re-exported from `runner.py`) to break a circular import, and all THREE drivers
  (`TurnRunner`, `ChatSession`, `WorkerPool`) resolve it independently → `configurable["plugin_gate"]`.
- **SDK hermetic**: `create_agent` surfaces zero plugins by default; opt in
  `plugins=True|["cc/x"]|PluginConfig`. Docs: `docs/superpowers/specs/2026-07-1{0,4}-*.md`.
- **User config (PR 4)** `plugins/user_config.py`: strict `userConfig` schema; non-sensitive values in
  `<USER_ROOT>/plugins/config.json`, sensitive ONLY in the OS credential store via `keyring` (no backend, or a plaintext/file one
  such as `keyrings.alt` or priority < 1 = refuse, never plaintext). The `$sensitive_set` marker in `config.json` is
  AUTHORITATIVE: a secret it does not list is never read; `unset` with the marker set and no store raises;
  `installer.remove` (without `--keep-data`) deletes the secrets and the options (`forget_plugin`); a store entry also carries `$origin`, the canonical hash of the marketplace SOURCE behind the id (`Plugin.origin_key`, `marketplace.source_key`): a marketplace alias is a local name, so another source under the same alias reads nothing (no options, no keyring secret, no CC `pluginConfigs` default unless CC's marketplace has the same source), its first write drops what the old source stored, an entry from before the mark is adopted by the first source that reads it, and the plugin data dir marker is `<id>#<key>` (a bare marker is adopted); a
  `config.json` that is not JSON is kept as `config.json.bad`. `untrust` also revokes the persona consent. CC `pluginConfigs` from `~/.claude/settings.json` (user file only,
  `$CLAUDE_CONFIG_DIR` honored, as it is for the CC plugin and skills dirs) are defaults.
  `${user_config.KEY}` expands in MCP config and exec-form hook args (all values) and in Markdown
  (sensitive becomes `<sensitive:KEY>`); refused at import in shell-form hooks, monitors, `headersHelper`.
  Hooks get `CLAUDE_PLUGIN_OPTION_<KEY>` at run time. A component needing a missing required value is off
  (hooks: any missing required). Prompts: TUI `PluginConfigModal`, REPL `/plugins config`,
  `ziro plugin config`; headless never prompts. CC settings reader `plugins/cc_settings.py` (read-only;
  tests patch `default_project_dir` and set `CLAUDE_CONFIG_DIR`, conftest does it). Plugin `settings.agent`
  replaces the top-level soul while active; `subagentStatusLine` and `channels` are parsed and noted,
  never run.
- **LSP servers (PR 8, `ziro/lsp/`).** A plugin `lspServers` entry is a plugin-controlled process, so it is inert
  unless the plugin is trusted at its current hash, enabled and active in the thread, free of pending consent and of a
  missing `user_config` value, and the run is neither headless (queue jobs build no manager; `-p` runs like the TUI) nor
  `ZIRO_STRICT_SECURITY`. `config.verify_spec_at_spawn` is the ONE gate (discovery caches a verdict for 5 s, so it never
  decides a spawn): it runs before EVERY spawn and restart and again before a running server gets a file text or a query
  (`GATE_TTL_S`), and it re-checks that the command and EVERY path argument still come from the hashed plugin tree (a bare
  name is looked up on the inherited PATH only, `..` and escapes refused, sensitive options only in `env`). A server that
  fails it is killed and replaced. The check is not atomic with the exec: a PATH swap cannot redirect it (`argv[0]` is
  the absolute file the check compared), a swap of a file inside the plugin tree can, and only a writer to the user's own
  plugin root can do that (the "Bundle consent" residual). The child gets `spawn_env(spec)` (hook allowlist plus the
  plugin's env, plus `PYTHONSAFEPATH=1` unless the consented env sets it), `cwd` = the workspace (the plan's decision
  10, what Claude Code does), three PIPEs (never inherited stdio; nothing is printed). Residual: because the cwd is the
  workspace, a language server reads and may execute project-defined code by design (tsserver plugins from the
  workspace `node_modules`, Rust build scripts and proc macros, `node -e` resolving from the cwd), so on an untrusted
  repository an LSP plugin is code execution and the read-path prewarm makes it implicit. `-m`/`-r`/`--require`/`--import`
  values are module names, and a name that also exists in the workspace (`<name>.py`, `<name>/`, `node_modules/<name>`)
  is refused. Nothing logs an exception's text or a traceback from `build_spec`/spec verification (class and server
  key only), `LspServerSpec.env` and `CodeValues` are hidden from reprs, and the CLI's loguru sinks use `diagnose=False`.
  Process: `LspServer` is lazy (first use or `prewarm`) and runs in its own session; every exit path ends in
  `proc.kill_server` (process group plus every descendant in the leader's psutil snapshot, also after the leader exited).
  `stop()` wins over a pending start; a cancelled start returns to its prior state (`idle`, or `crashed` with its
  backoff and reason) and spends nothing, a restart is accounted (`restarts`, the session budget) only when it ran to an
  outcome. A server refused at spawn is `failed` but replaced at the next `configure` (a thread, gate or trust change)
  and retried after `REFUSAL_RETRY_S`; a budget exhaustion is not retried. A crash restarts lazily after a 1 s doubling
  backoff, at most `maxRestarts` (clamped to 5) and 10 per session (`RestartBudget`); three request timeouts in a row
  count as a hung server and a crash. Residual: a daemonised grandchild reparented to init before any snapshot (setsid or
  double fork, then the leader died) survives; closing that needs a cgroup or `PR_SET_CHILD_SUBREAPER`.
  Protocol (`jsonrpc.py`): 64 KiB header and 32 MiB body caps, one plain decimal `Content-Length`; non-protocol stdout, bad
  JSON, a flood or a peer that stops reading disconnects the server and counts as a crash. Every request, write and
  server-to-client handler is timed. The client is read-only: `workspace/applyEdit` and `window/showDocument` are refused.
  Documents (64 open, 4 MiB each), stored diagnostics (256 URIs, 200 entries per publish) and answers are cut BEFORE cattrs
  structures them. Uri-derived paths are read with `uris.read_text_safe` and must stay inside the workspace realpath
  (`uris.path_key` is the one key for documents and diagnostics).
  Server text is untrusted: `format.clean_text` strips ANSI, control, bidi and invisible characters and clips, and the
  block is framed (`ziro.plugins.text.prompt_block` / `frame_untrusted`); only an `_Own` line built from constants is
  unframed. Server text in `LspUnavailable` goes through `_detail` (cleaned, quote-safe, labelled).
  `lsp:*` tools (`lsp/tools.py`, namespace `lsp`, not core): every `file` argument and every location a server names must
  pass `ziro.fs.tools.read_refusal(path, manager.fs_cfg)` (the `read_file` policy: deny floor on the real path, gitignore,
  confinement, regular file); a refused location is dropped and counted, never read or named. Permissions go through
  `permissions.mode.apply_mode`: an `lsp:*` call is the STRICTER of its own verdict and `fs:read_file`'s (deny > ask >
  allow) in every front-end, mode and subagent. They register only while `has_servers()` AND the agent can read files
  itself (`fs.enabled` and `fs:read_file` in its registry). An MCP server named `lsp` is skipped (reserved namespace).
  Diagnostics seam (`graph/nodes.py::_lsp_after_tool`): entered only when `configurable["lsp_manager"]` is set; acts only
  for the built-in `fs_write:write_file|edit_file` / `fs:read_file` (qualified name, source `local`, function from
  `ziro.fs.tools`); success is read from the tool's own answer before any hook rewrite; the block (at most 20 items and
  4,000 chars, 2 s wait for the server) is appended last. One `_LSP_EDIT_DEADLINE_S` budget per tool-node ROUND
  (`_LspRound`) plus a per-manager circuit breaker (`_LspBreaker`: skipped for 30 s after a hit, doubling to 5 min; only a
  diagnostics call resets it, never a read); a skipped or late edit gets the own-text `_LSP_UNAVAILABLE` line, and a
  server that owns the file but cannot answer (failed, crashed or backing off, not ready, closed mid-edit, file not
  sendable) makes `diagnostics_after_edit` return `format.unavailable_hint(...)` (constants only), so silence never reads
  as "no errors". A server whose `diagnostics` is off, a withheld file and a clean file stay silent. `prewarm` and
  `diagnostics_after_edit` refuse files the fs policy withholds. `resolve_child_allowed` drops every `lsp:*` name from a
  child whose resolved set lacks `fs:read_file` (an excluded `fs`, a policy naming `lsp` alone), and the child config
  copies `lsp_manager` only when the child's own tool view holds `lsp:*` tools (so a write-capable child such as
  `tester` gets no edit diagnostics, the safe direction). `diagnostics: false` in a server's config turns the append off for it.
  Session wiring (`lsp/wiring.py::sync_session_lsp`, the one reconcile entry; called from `TurnRunner._rebuild`,
  `_resync_plugin_mcp`, `ChatSession.rebuild_for_agent` and the plugin hot-load): builds a manager only when a trusted,
  active plugin declares a server (nothing imported otherwise), hands it the session's REAL `FsConfig` (`set_fs_cfg`
  follows an `/agent` switch) and `configure(active_ids=)` for the current thread; a repeat sync with the same specs,
  thread, gate and trust revision does nothing. Headless is `_plugins_headless()`. ONE manager per session, shut down on
  EVERY end path: `TurnRunner.session()` (`await ashutdown()`, then `kill_all_now()`), the REPL's `finally`
  (`shutdown_lsp()`), an atexit hook, and SIGTERM/SIGHUP (which also end every other own-session child, see `proctree.cancel_session`; installed only over the default action, chained in front of an
  application handler, never over `SIG_IGN`; `lsp/process.py`; EVERY front end (TUI launcher, rich REPL `chat()`, `-p`,
  `ziro-once`) calls `_install_lsp_process_hooks()` on the MAIN thread at startup, because the manager itself is built
  on a worker thread where a handler cannot be installed). Managers of one workspace share the `ziro-lsp` loop thread; every `ziro.lsp*` record goes to `lsp.log`, never stderr, in
  the REPL, the TUI and `-p` (`_route_autoupdate_logging`).
  `/lsp` (shared registry command, `interactive_only`) lists servers and state; the TUI side pane shows an `LSP` badge from
  the manager's cached `status()` on the UI thread (all strings pass `format.display_text`).

## Key modules — entry points and non-obvious homes

Sections above name the modules for their own subsystem; this table is only the "where do I start"
list plus the files whose location surprises people.

| Module | Role |
|--------|------|
| `ziro_cli/main.py` | Interactive entry; resolves profile, builds registry+graph, runs chat loop |
| `ziro/runtime/runner.py` | `TurnRunner` — the ONE turn core behind TUI, `-p`, and `chat_once` |
| `ziro/graph/graph.py` | Builds the LangGraph state machine; nodes + conditional routing |
| `ziro/graph/nodes.py` | `make_agent_node`/`make_dynamic_tool_node`/`make_memory_tools`; `_cap_tool_text`; `compose_soul` |
| `ziro/graph/tool_call.py` | `judge` (every check and prompt) and `execute` (the run) for ONE tool call; the tool node loops over both |
| `ziro/graph/state.py` | `AgentState` TypedDict; `ReplaceActiveTools` LRU; `extract_text()` |
| `ziro/core/config.py` | `.env`; LLM factories (thin wrappers → `build_adapter`); embeddings; Langfuse; config loaders |
| `ziro/core/agent_profiles.py` | `AgentProfile` + selection; subagent + flavour resolution |
| `ziro/core/paths.py` | `PROJECT_ROOT`+dirs; `workspace_key`/`resolve_project_dir`/`memory_layers`/`resolve_scratch_dir` |
| `ziro/tools/registry.py` | `ToolRegistry` — source of truth; `expand()` (ns→qualified); `view(allowed)` facade |
| `ziro/sandbox/` | OS sandbox: `SandboxConfig` (`sandbox:` section), `policy.build_policy`/`render_srt_settings`, `select` (the one backend choice), `backends/{srt,template}`; fail-closed `ready` before each spawn |
| `ziro/code/` | F60 scripts that call tools (`code` extra, `uv sync --extra code`; off on Windows): `runtime.run_script` is the only importer of `pydantic_monty`, always through its `<ZIRO_HOME>/code/` wrapper; `stubs` = tool signatures; `bridge.CodeBridge` = the functions a script gets, each call through `judge` and `execute`; `config.CodeConfig` = the `code:` section (`off`, `mixed`, `only`); `tool.CodeTools` = one graph's `run_code`, made in `build_graph` and never registered (child graphs share the registry). `bound_tools(..., code_mode)` decides what is bound; a call's record is on the result message under `CODE_CALLS`, which the loop guards read. A running script writes `CODE_EVENTS` to LangGraph's `custom` stream; `TurnRunner` forwards only those, and `TurnStream` puts them in call order (redacted text only: see `CodeBridge.show`). User guide: `docs/programmatic-tool-calling.md` |
| `ziro/spec.py` / `ziro/agent.py` | Frozen `AgentSpec` tree / the `create_agent` code-first entry |
| `ziro/state/` | `env_store` (env layers), `threads_index`, `projects_index`, `users` |
| `ziro/secrets.py` | F57 `SecretStore` protocol; `get_secret(name, store)` is the one way to read an API key (the CLI's file store is `ziro_cli/secrets_store.py`) |
| `ziro/usage.py` | F62 `UsageEvent`, `UsageListener` and the process default. `ziro/llm/usage_handler.py` reports finished model calls. |
| `ziro_cli/usage_store.py` | F62 CLI listener writes one row per completed call to `resolve_user_data_dir() / "usage.db"`. Installed by `main` and `chat_once` only. |
| `ziro_cli/cli/` | `chat_once`, `manage_agents`, `plugin`, `startup`, `show_graph`, `guard_check`, `upgrade`, `init`, `secrets`, `login` |
| `ziro/io/{references,media_filter}.py`, `ziro/graph/refs_node.py`, `ziro_cli/tui/path_index.py` | `@` references, send-time media filter, ref pre-read node, picker file index |
| `ziro_cli/tui/` | Textual front-end (`app`/`store`/`messages`/`widgets`/`theme`/`demo`, `screens/`) |
| `ziro_cli/onboarding/` | F28 flow, torch-free + config-free |
| `ziro/lsp/` | Plugin LSP client: `LspManager` (`ensure_for` / `diagnostics_after_edit` / `shutdown`), `LspServer`, `make_lsp_tools`, `sync_session_lsp` |
| `ziro/skills/` | Bundled SKILL.md files, read by path; `loader.py` builds the skills index. `docx`, `pdf`, `pptx`, `xlsx`, `brand-guidelines` are verbatim copies of `anthropics/skills` at `719bc4d7` (Apache 2.0, `LICENSE.txt` in each): re-sync whole folders, don't edit in place. `doc-coauthoring` is a verbatim copy too, but upstream gives it no licence; kept by owner decision |
| `ziro/sources/` | Skill/subagent sources (`DirectorySource`/`MappingSource`/`StoreSource`/`ZiroDefaults`) and per-instance `SkillLibrary`/`SubagentLibrary`; skill tools read `configurable["skill_library"]` (fallback: the `ZiroDefaults` pair); children resolve via `SpawnContext.subagents` |

## Planning docs

`docs/planning/` (feature plans; F10 shell + F27 bash-parity/write_file **shipped**), `ROADMAP.md`
(public roadmap), `docs/planning/roadmap.md` (internal sequencing), `docs/audit-log.md` (shell audit sink + sandbox launcher templates), `docs/superpowers/`
(reactive-TUI, LLM-adapter, subagents, flavours, plugins design + plans).
