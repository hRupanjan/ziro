# Contributing to Ziro

Development setup, repo layout, and the architecture you need to find your way
around. For installing and using Ziro see [README.md](README.md); for the
user-facing docs site see [docs.ziro-agent.com](https://docs.ziro-agent.com).

**Where the deep detail lives.** This file orients you. Per-subsystem internals
and the hard-won invariants (the ones that bite when you change them) are pinned
in [AGENTS.md](AGENTS.md), which doubles as the in-repo map for coding agents.
Design rationale lives in `docs/planning/` and `docs/superpowers/{specs,plans}/`;
feature ids like F09 and F27 index those.

## Development setup

For a Linux environment that matches CI (Python 3.12, uv), plus Node 20 for the
pnpm workspace, open the repo in the devcontainer (`.devcontainer/`). On Windows,
prefer "Dev Containers: Clone Repository in Container Volume" over reopening your
Windows checkout folder: a bind mount is slow there. The Linux venv lives in a
volume at `/home/vscode/.venv`, so a host `.venv` is never touched; run tools
through `uv run` (a bare `pytest` is the base image's copy, not the venv's).
Clipboard paste and drag-and-drop need a desktop, so test those on the host.

The image ships `tui-test` for the PTY e2e suite (`uv run pytest tests/e2e -m e2e`).
The suite reads API keys from `.env` and makes live model calls. A bind mount
shares your host `.env`; a container volume clone does not, so copy it in first
(`docker cp .env <container>:/workspaces/<repo>/`). Every e2e test runs ziro in a
throwaway `ZIRO_HOME` and workspace, so your real home is never touched.

```bash
# 1. Install dependencies, including the local guardrail backends
#    (Presidio PII + Llama Guard content safety).
uv sync

# 2. (Optional) local voice: faster-whisper STT + Piper TTS
uv sync --group voice-local

# 3. Download the local models the installed backends need (spaCy, Llama Guard
#    GGUF, and the default Piper voice if the voice group is installed).
#    Fetches only what is missing, so later launches run HF-offline.
python -m ziro_cli.cli.startup

# 4. (Production only) start PostgreSQL + pgvector
docker compose up -d

# 5. Run
python -m ziro_cli.main --user alice
```

## Repo layout

Two workspaces, managed independently and never cross-importing: Python
(`pyproject.toml` + `uv.lock`, `[tool.uv.workspace] members = ["packages/*"]`)
and JS/TS (`pnpm-workspace.yaml` + `turbo.json`).

```
apps/docs/                     # @ziro/docs - Mintlify docs (docs.ziro-agent.com)
apps/web/                      # @ziro/web  - Next.js landing (ziro-agent.com)
apps/launch-video/             # @ziro/launch-video - launch film, drawn in code, and the social image
packages/ziro-core/src/ziro/   # the Python engine (import package `ziro`), incl. bundled skills/
packages/ziro-cli/src/ziro_cli/  # the CLI front-end (main.py, tui/, commands/, onboarding/, cli/)
pyproject.toml                 # virtual workspace root: dev groups and tool config, publishes nothing
tests/                         # pytest suite + tests/evals/ (opt-in DeepEval)
docker/                        # sandbox images
```

**Paths in this file**: `ziro/<x>` means `packages/ziro-core/src/ziro/<x>`.
`ziro_cli/<x>` means `packages/ziro-cli/src/ziro_cli/<x>`.

`ziro-core` never imports `ziro_cli`; a front-end depends on the engine, not the
other way round. Both are workspace members with their own `pyproject.toml`;
`packages/ziro-cli` publishes as `ziro`, depends on `ziro-core`, and declares
the `ziro`, `ziro-once` and `manage-agents` console scripts. The repo root is a
virtual workspace that publishes nothing. A future front-end that must not pull
in the TUI is one more `packages/*` member depending on `ziro-core` alone.

Install scripts live only in `apps/web/public/install.{sh,ps1}` and are served as
`text/plain` (`apps/web/next.config.ts`) so `curl … | bash` works. They are not in
`docs/` (Mintlify blocks `.sh`) or `scripts/`.

## Commands

```bash
uv sync                                    # install deps (incl. local guardrail backends)
uv sync --group voice-local                # + faster-whisper STT + Piper TTS
python -m ziro_cli.main --user <U>         # start chat (Textual TUI on a TTY, rich REPL otherwise)
python -m ziro_cli.main --user <U> --no-tui # force the plain rich REPL
python -m ziro_cli.cli.chat_once --user <U> --message <MSG> [--json]   # single-shot
python -m ziro_cli.cli.chat_once --user <U> --message <MSG> --submit   # enqueue a background job
python -m ziro_cli.cli.chat_once --user <U> --status <JOB_ID|all>      # poll / list jobs
python -m ziro_cli.cli.manage_agents list|add|remove|enable|disable|set-default|set-model ...
python -m ziro_cli.cli.manage_agents add-subagent <A> --tools a,b --namespaces rag --skills x
python -m ziro_cli.cli.startup             # pre-cache embeddings + spaCy + Llama Guard
python -m ziro_cli.cli.guard_check         # smoke-check the guardrail backends
python -m ziro_cli.cli.run_scenarios       # replay scenario files in tmp/
python -m ziro_cli.cli.show_graph          # visualize the graph (--format mermaid|png)
python -m ziro_cli.tui.demo                # scripted TUI demo (torch-free)
python -m ziro.rag.indexer <path>          # index docs (dir, .txt, .pdf, .md)
python -m ziro.skills.loader               # build + count the skills keyword index (optional)
mypy .                                     # type check
pytest                                     # test suite
ziro schema --write                        # regenerate config JSON Schemas after changing a config model
pytest tests/test_*_snapshots.py --snapshot-update   # regen SVG baselines (RUN ON LINUX)
docker compose up -d [searxng|pdf-sandbox] # PostgreSQL+pgvector; optional SearXNG; sandbox image
pnpm install && pnpm docs                  # docs site preview at localhost:3000
pnpm build                                 # mint validate (strict);  pnpm check = broken-links
```

Install the Red Hat YAML extension in VS Code to get completion and typo
checks in config files; `.vscode/settings.json` maps them to the schemas in
`apps/web/public/schemas/v1/`.

`apps/docs/docs.json` owns the docs sidebar: a page not listed in its
`navigation` does not appear. See `apps/docs/README.md` for page layout and brand
tokens.

### Visualize the graph

```bash
python -m ziro_cli.cli.show_graph                     # ASCII (needs grandalf: uv sync --group dev)
python -m ziro_cli.cli.show_graph --format mermaid    # Mermaid markdown
python -m ziro_cli.cli.show_graph --format png -o g.png    # PNG (needs the graphviz system package)
```

## Architecture

```
input -> [input_guard] -> [compaction] -> agent node -> LLM w/ tools -> DynamicToolNode -> back to agent
                                              |- empty reply -> reprompt (MAX_EMPTY_REPROMPTS)
                                              |- empty persists -> reply_fallback
                                              \- done -> [output_guard] -> final
```

`input_guard` and `output_guard` (toggled by `guardrails_policy.yaml`) and
`compaction` (toggled by `compaction_policy.yaml`) are conditional nodes. A
blocked request returns a refusal without reaching the LLM. The agent node
injects long-term memories, the persona, and the running compaction summary into
the system prompt before each call.

### Runtime modes

| Mode | Trigger | Store | Checkpointer | Vector |
|---|---|---|---|---|
| Dev | no `DATABASE_URL` | `SqliteStore` (`./data/memories.db`) | `AsyncSqliteSaver` (`./data/checkpoints.db`) | FAISS |
| Prod | `DATABASE_URL` set | `PostgresStore` | `AsyncPostgresSaver` | pgvector |

### Subsystem map

Each of these is one folder. The "Config" column names its section in an agent's
`settings.yaml` (the file-name stem minus `_policy`/`_servers`/`_config`); the old
split file of the same name still resolves via the per-layer dual-read. Internals
and invariants are in [AGENTS.md](AGENTS.md); this is the index.

| Area | Code | Config (settings.yaml section / legacy file) |
|---|---|---|
| Graph and state machine | `ziro/graph/` | `guardrails_policy.yaml` |
| Agent profiles and flavours | `ziro/core/agent_profiles.py`, `ziro/flavours/` | `meta.yaml`, `flavour.yaml` |
| Execution modes (plan / ask / auto) | `ziro/modes/`, `ziro/permissions/mode.py` | `modes_policy.yaml` |
| Tool registry and discovery | `ziro/tools/registry.py`, `meta_tools.py` | `tool_policy.yaml` |
| Subagents | `ziro/subagents/` | `subagent_policy.yaml` |
| Permissions (HITL gate) | `ziro/permissions/` | `permissions.yaml` |
| Hooks | `ziro/hooks/` | `hooks.yaml` |
| Filesystem and scratchpad | `ziro/fs/` | `fs_policy.yaml` |
| Shell execution | `ziro/tools/shell.py` | `shell_policy.yaml` |
| Web fetch and search | `ziro/webfetch/`, `ziro/websearch/` | `webfetch_policy.yaml`, `websearch_policy.yaml` |
| MCP | `ziro/tools/mcp_manager.py` | `mcp_servers.yaml` |
| Plugins | `ziro/plugins/` | `plugin_config.yaml` |
| Memory (long-term and project) | `ziro/memory/` | `memory_policy.yaml` |
| Compaction | `ziro/compaction/` | `compaction_policy.yaml` |
| LLM adapters | `ziro/llm/` | `meta.yaml` `provider:` |
| Guardrails | `ziro/guardrails/` | `guardrails_policy.yaml` |
| Capability plane | `ziro/capabilities/` | (flips the others) |
| Turn core | `ziro/runtime/runner.py` | - |
| TUI | `ziro_cli/tui/` | - |
| Onboarding and pickers | `ziro_cli/onboarding/`, `ziro_cli/tui/screens/` | - |

## Things that will bite you

The full list is in [AGENTS.md](AGENTS.md). These are the ones that cost the most
time to rediscover:

- **There is no `app` package.** Engine code is `ziro.*` under
  `packages/ziro-core/src/ziro/`; the CLI is `ziro_cli.*` under
  `packages/ziro-cli/src/ziro_cli/`.
- **Never write stdout or stderr from the graph background thread.** It froze the
  TUI once, on an `/agent` switch.
- **UI snapshots are Linux-only.** SVG rendering is platform-specific and the
  committed baselines are Linux artifacts, so an autouse fixture skips them
  elsewhere. Regenerate on Linux, WSL, or the devcontainer with
  `pytest tests/test_*_snapshots.py --snapshot-update`. In WSL on the Windows
  checkout, export `PYTHONPYCACHEPREFIX=$HOME/.cache/ziro-pycache` first: the
  shared `__pycache__` holds Windows-compiled files whose `D:\` paths make every
  snapshot test fail with `'str' object has no attribute 'parent'`. Related: regenerate
  `.vscode/launch.json` with an empty `ZIRO_HOME` to match CI's clean-home order.
- **`RunnableConfig` injects only when annotated exactly `RunnableConfig`.**
  Writing `| None` silently disables injection. Tests pass config as the second
  `invoke` argument.
- **Provider and model resolve as one pair**, never independently. Splitting them
  once caused a 404.
- **A subagent evaluates its own permission policy**, so a HITL-gated parent must
  not list a shell-capable or write-capable child in `allowed_children`. An empty
  `allowed_children` means bypass; never use it.
- **`ziro/agents/solver/` and `ziro/agents/tester/` are not agents.** They are
  `enabled: false` config-only folders that exist so the same-named *subagents*
  resolve a `permissions.yaml` through the layer walk.
- **`ziro_cli/onboarding/` must stay config-free.** Importing `ziro.core.config`
  freezes env at import time and breaks the wizard.
- **MCP**: `mcp_client.py` needs its per-call invocation timeout; a slow remote
  once froze turns.
- **No em-dashes in user-facing text.**
- **Strong typing**: replace a declared `Any` with the concrete inferred type and
  keep `mypy .` green.

## Agent configuration

An agent is a folder of YAML. Files resolve **most-specific-first** across three
roots: `<project>/.ziro/agents/<id>/`, then `~/.ziro/agents/<id>/`, then the
bundled package. A missing file at every layer degrades to built-in defaults. A
*dangerous* file (permissions, mcp, hooks) in an **untrusted** project `.ziro` is
skipped by the trust gate.

That layering is why you can override or add agents for an installed ziro without
touching the package: drop files under `~/.ziro/agents/<id>/`.

**Shipped agents**: `default` (the autonomous Generalist) and `researcher`
(host shell plus web, lighter guardrails). Flavour teams add `product_manager`
and `architect` (read-only) plus `coder` for engineering, and `analyst` plus
`writer` for research. `ziro/agents/registry.yaml` records only the default; if
it is disabled, the first enabled agent is used.

**Flavours** are the top-level container, chosen once at launch before user,
thread, and agent. A flavour (`ziro/flavours/<name>/`, a `flavour.yaml` plus an
optional `persona.md`) scopes the visible agents and threads, shares one memory
across its members, and layers a policy overlay. Bundled: `chat`, `engineering`,
`research`, `safe`. Memory is keyed `("memory", user_id, flavour or agent_id)`, so
switching agents inside a flavour never loses facts. Flavours are **not
switchable mid-chat**; relaunch to change.

### Per-agent config files

| File | Purpose |
|---|---|
| `meta.yaml` | `name`, `description`, `enabled`, `model`, `provider` |
| `agent_config.yaml` | `system_prompt`, `soul_prompt`, `fallback_messages` |
| `tool_policy.yaml` | `core_tools`, `search_k`, `max_active`, `denylist` |
| `permissions.yaml` | Allow / deny / ask globs; `shell:*` default-deny; remember scope |
| `modes_policy.yaml` | Execution modes: `preset`, per-mode globs, `plan_gate`, `badge_color`, `note` |
| `mcp_servers.yaml` | MCP server declarations (transport, command or url, allowlist, enabled) |
| `guardrails_policy.yaml` | Named backends pool plus input and output rules |
| `compaction_policy.yaml` | `enabled`, trigger and target band, retention, summarizer |
| `subagent_policy.yaml` | `enabled`, `allowed_children` / `denylist`, `max_depth`, spawn / parallel / background caps, `model_defaults` |
| `plugin_config.yaml` | Plugin gate: `enabled`, `allow` / `deny` globs, `preapproved_marketplaces`. Absent means zero plugins |
| `hooks.yaml` | Lifecycle hooks (event, glob matcher, Python or shell callable) |
| `fs_policy.yaml` | `enabled`, `confine`, read caps, grep and glob caps, `ignore_dirs`, `allow_write`, scratch settings |
| `shell_policy.yaml` | `enabled`, `mode`, `interpreter`, denylist / allowlist, timeout, output cap, env passthrough, sandbox launcher and image |
| `webfetch_policy.yaml` | `enabled` master flag, SSRF / scheme / host controls, content cap |
| `websearch_policy.yaml` | `enabled`, backend (`duckduckgo` or `searxng`), result caps |
| `handoff_policy.yaml` | `enabled`, operator prompt, timeout and fallback, `inject_as` |
| `clarify_policy.yaml` | `enabled`, `max_questions`, `max_options` |
| `attachment_policy.yaml` | `enabled`, `max_refs_per_turn`, `max_bytes` |
| `memory_policy.yaml` | Fact extraction and reflection; `project_memory_enabled` |
| `voice_policy.yaml` | `enabled`, STT and TTS backend plus model |
| `queue_policy.yaml` | Session queue (`inflight_max_depth`, `deliver_when`) and the background worker (default off) |
| `code_policy.yaml` | Tools called from Python the model writes: `mode` (default off), `approvals`, `max_calls` |
| `agents_md_policy.yaml` | AGENTS.md ingestion: `enabled`, size cap |
| `.subagents/<id>.agent.md` | Single-file subagent definition (frontmatter plus Markdown system prompt) |

A tool subsystem whose policy file is missing or sets `enabled: false` is **never
registered**, which also makes it invisible to tool discovery. That is the
intended off switch.

## Security model

Two invariants worth internalizing before you touch permissions or subagents.

**Autonomy is bought with containment, not trust.** `researcher`, `coder`, and
`analyst` run shell and write with `default_action: allow` and no per-call HITL.
That is safe only because: shell/write agents do not hold web tools (ingress and
egress are segmented, with read-only teammates passing vetted material through
shared flavour memory); `FsConfig.deny_paths` refuses writes to the control plane
(secrets, `*_policy.yaml`, `permissions.yaml`, `hooks.yaml`, `.git`, `.ziro`);
and `shell_policy.yaml` denies residual exfiltration shapes on top of the
non-removable `ShellGate.DEFAULT_DENY`. If you add an autonomous agent, keep all
three. Coverage: `tests/test_autonomous_agent_hardening.py`.

**Third-party code is inert until trusted.** Plugin shell hooks and stdio-MCP
subprocesses do not run until the user consents. Trust is keyed on `plugin_id`
plus a content hash, so editing any file auto-revokes it, and the gate is
fail-closed under `ZIRO_STRICT_SECURITY` or any headless run. Do not add a code
path that surfaces a dangerous component without going through
`plugin_dangerous_allowed(...)`.

## Guardrails

Policies are declared in `guardrails_policy.yaml`. Each rule references a named
backend from the `backends:` pool. Multiple backends run concurrently and the
first block in declaration order wins. Rules support `refusal_templates` lists for
randomized refusals. Adding a rule needs no code change.

| Backend type | Description |
|---|---|
| `regex_injection` | Deterministic OWASP prompt-injection patterns plus evasion detection (typoglycemia, Base64/hex, char-spacing); zero dependencies |
| `local_classifier` | HuggingFace text-classification for prompt-injection detection |
| `presidio` | Microsoft Presidio PII detection (bundled in core deps; spaCy model via `python -m ziro_cli.cli.startup`) |
| `llama_guard` | Llama Guard 3 1B GGUF content safety, with `block_categories` to scope which S-codes block |
| `openai` | Any OpenAI-compatible API for LLM-based policy evaluation |

Smoke-check the installed backends with `python -m ziro_cli.cli.guard_check`.

## Extending

**Add documents**
```bash
python -m ziro.rag.indexer ./my-docs/
```

**Add a skill**
```bash
mkdir -p skills/my-skill/references
# create skills/my-skill/SKILL.md, plus optional reference files
# search_skills picks it up on its next call; no index step
```

**Add an agent**
```bash
python -m ziro_cli.cli.manage_agents add my-agent --name "My Agent"
# then edit ziro/agents/my-agent/agent_config.yaml, tool_policy.yaml, etc.
```

**Add a subagent**
```bash
python -m ziro_cli.cli.manage_agents add-subagent my-scout --tools rag:search_rag --namespaces rag --skills deep-research
# then edit ziro/agents/.subagents/my-scout.agent.md
```

A subagent gets the tools it declares, or its parent's when it declares none,
minus its `disallowed_tools`, and never one the parent's permissions refuse.

**Add an MCP server**: add an entry to `ziro/agents/<id>/mcp_servers.yaml` and
restart the agent.

**Add a guardrail rule**: edit `ziro/agents/<id>/guardrails_policy.yaml`, adding a
backend entry and a rule referencing it.

**Add an LLM provider**: create `ziro/llm/providers/<name>/` (`adapter.py`,
`catalog.py`, `connection.py`, `__init__.py` exporting `PROVIDER`) and add one
line to `ziro/llm/registry.py`. Keep `adapter_loader` a lazy thunk so reading the
registry stays torch-free. For a one-off endpoint you do not need code at all:
define a label in `~/.ziro/custom_providers.json` and it registers as a
first-class provider.

**Add a voice**: Piper voices come from the Rhasspy catalog
(`<lang>-<name>-<quality>`). Download with
`python -m piper.download_voices <voice-id> --download-dir data/voices` and point
`voice_policy.yaml`'s `tts_model` at the new `.onnx` (the `.onnx.json` config
resolves alongside). Voice needs `uv sync --group voice-local` (faster-whisper,
Piper, sounddevice/PortAudio); all audio imports are function-local so a
voice-less install never pays for them.

## Evaluations (DeepEval)

The suites in `tests/evals/` drive the **real** agent (LLM calls plus tool use)
and score it with LLM-judge metrics. They are opt-in and never run in the normal
pytest suite. Two suites: `test_ziro_agent.py` (38 single-turn goldens,
trace-level TaskCompletion / StepEfficiency / Correctness) and `test_ziro_chat.py`
(8 multi-turn goldens, TurnRelevancy / ConversationCompleteness).

### Setup (once)

```bash
uv sync --group evals          # deepeval is NOT in the default groups
```

Build the docs RAG index the agent-under-test reads, or it flails (an empty
`search_rag` leads to dozens of greps, and StepEfficiency and TaskCompletion tank):

```bash
python -m ziro.rag.indexer docs        # ingests **/*.md into data/faiss_docs
```

### Cheapest first: `scripts/eval-smoke.ps1` / `scripts/eval-smoke.sh`

Three cost tiers, run the lowest one that answers your question. On Linux,
macOS or WSL use `./scripts/eval-smoke.sh` with the same tiers (`--model M`,
`--claude-judge` for `-Model`, `-ClaudeJudge`). Both only forward to
`tests/evals/smoke.py`, so change a tier there, never in a wrapper:

```powershell
./scripts/eval-smoke.ps1 tier0   # $0    re-score last run's Correctness offline (no agent, no judge API)
./scripts/eval-smoke.ps1 tier1   # cents 6-golden slice, cheap model, OpenRouter flash judge, hard step cap
./scripts/eval-smoke.ps1 tier2   # ~$2   full 38 single-turn + multi-turn (3 sim turns)
```

Cost levers the script sets (all overridable as env vars):
- `ZIRO_EVAL_JUDGE=openrouter` picks the cheap flash judge; `-ClaudeJudge` (`--claude-judge`) rides
  Claude Code auth ($0 API, burns Claude quota).
- `ZIRO_RECURSION_LIMIT=18` caps a flailing turn to a partial instead of dozens
  of billed tool steps (the historical $30/day failure mode).
- Goldens that declare `expected_tools` get a **free** `ToolCorrectnessMetric`
  (deterministic name-set check, no judge call) run before the LLM metrics, so a
  wrong tool set fails cheap.

### Run (manual)

Always via `deepeval test run`, never raw `pytest`, since collection is gated on
`ZIRO_EVALS=1`. **Serial only.**

```bash
# PowerShell: use $env:NAME = "..."; POSIX shown below.
export ZIRO_EVALS=1
export ZIRO_EVAL_MODEL="minimax/minimax-m3"   # agent-under-test model = the baseline

uv run deepeval test run tests/evals/test_ziro_agent.py --ignore-errors --skip-on-missing-params
uv run deepeval test run tests/evals/test_ziro_chat.py --ignore-errors --skip-on-missing-params

# Cheap slice (first N goldens) for fast iteration
ZIRO_EVAL_LIMIT=12 uv run deepeval test run tests/evals/test_ziro_agent.py --ignore-errors --skip-on-missing-params
```

Scores land in `.deepeval/.latest_test_run.json` (parse
`['testRunData']['testCases']`, dedupe `metricsData` by name).

### Judge backends

Selected in `tests/evals/metrics.py`:

- **Claude Code sessions** (default): `from claude_session_model import
  make_claude_judge as make_judge`. Each metric scores via a headless `claude -p`
  session, so **$0 in API spend** (it rides your Claude Code auth) but it consumes
  Claude quota and needs the `claude` CLI installed and logged in.
  `ClaudeSessionEvalModel` runs from a neutral cwd with
  `--strict-mcp-config --disallowedTools "*"` (about 20s per call). Knobs:
  `ZIRO_EVAL_CLAUDE_MODEL` (default `sonnet`), `ZIRO_EVAL_CLAUDE_TIMEOUT`,
  `ZIRO_EVAL_CLAUDE_BIN`.
- **OpenRouter**: swap the import to `from judge import make_judge`. Fast HTTP,
  bills OpenRouter. Knobs: `ZIRO_EVAL_JUDGE_MODEL` (default
  `deepseek/deepseek-v4-flash`), `ZIRO_EVAL_JUDGE_REASONING`.

### Env knobs

| Var | Purpose |
|---|---|
| `ZIRO_EVALS=1` | **Required**, un-skips suite collection |
| `ZIRO_EVAL_JUDGE` | `claude` (default, $0 API) or `openrouter` (flash, cheap HTTP). Selects the judge in `metrics.py` without editing code |
| `ZIRO_EVAL_MODEL` | Agent-under-test model. `minimax/minimax-m3` is the baseline; `@preset/...` for cheap; unset uses the agent's own pinned model |
| `ZIRO_EVAL_LIMIT` | Score only the first N goldens |
| `ZIRO_EVAL_MAX_TURNS` | Multi-turn sim turns per golden (default `6`); lower is cheaper |
| `ZIRO_RECURSION_LIMIT` | Cap graph steps per turn; a flailing turn returns a partial instead of burning billed tool steps |
| `ZIRO_EVAL_TURN_TIMEOUT` | Per-turn seconds (default **300**). Flailing goldens can exceed it, so raise to e.g. `600` or they fail as timeouts |
| `ZIRO_EVAL_SPAN_TEXT_CAP` / `ZIRO_EVAL_SPAN_LIST_CAP` | Clamp trace span text and list size so a long turn's trace stays under the judge's request limit |

### Eval gotchas

- **Never raw `pytest`**, use `deepeval test run`; collection is gated on `ZIRO_EVALS=1`.
- **Serial only.** No `-n` or `--num-processes`; parallel clobbers results with duplicate metrics and partial recording.
- **Results persist only at suite end.** Killing a run mid-suite saves nothing, and a crash during the final summary loses them too.
- **Build `data/faiss_docs` first** or the agent flails and every trace metric tanks.
- **Claude judge** needs an authenticated `claude` CLI; it is slow (a subprocess per metric) and eats Claude quota.
- **Windows UTF-8**: `conftest.py` reconfigures stdout to UTF-8 so deepeval's summary (which prints a warning glyph) does not die with `UnicodeEncodeError` on a cp1252 console.

## Code-first SDK

`ziro.create_agent(...)` (`ziro/agent.py`) builds an agent from pluggable objects
(`LLMAdapter`, `GuardrailBackend`, `BaseTool`, `BaseStore`, …) via the frozen
`AgentSpec` tree in `ziro/spec.py`. `SpecProfile` adapts a spec to the
`AgentProfile` duck-type, and `ziro.profiles.load(<id-or-path>)` parses YAML into
an `AgentSpec`.

SDK agents are **hermetic**: no project config layers, no flavours, and plugins
and project memory default off. Opt in with
`plugins=True | ["cc/x"] | PluginConfig`.

This is the `ziro-core` distribution; `pip install ziro-core` gets the embeddable
SDK without the TUI.

## Planning docs

`docs/planning/` holds feature plans and `roadmap.md`, the internal sequencing,
`docs/audit-log.md` the shell audit sink and sandbox launcher templates,
`docs/chat-compression.md` the compaction design, `docs/tui-peek.md` the UI review
workflow, and `docs/superpowers/{specs,plans}/` the design documents for the
reactive TUI, LLM adapter, subagents, flavours, background execution, and plugins.
