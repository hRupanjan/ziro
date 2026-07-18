# Ziro config files — full reference

Per-agent files resolve **most-specific-first** across three roots (first hit
wins): `<project>/.ziro/agents/<id>/` → `~/.ziro/agents/<id>/` → the bundled
package (`packages/ziro-core/src/ziro/agents/<id>/` in a source checkout). Edit
the layer that matches your setup — see `authoring-agents.md` §1. Every file is
optional: absent at every layer ⇒ built-in defaults for that concern. Indent with
two spaces, never tabs.

For authoring *workflows* (personas, subagents, flavours, code-first), see
`authoring-agents.md`. This file is the per-file field reference.

Legend: **(default OFF)** = the feature does nothing until you add/enable the
file. **(default ON)** = shipped enabled unless you set `enabled: false`.

---

## meta.yaml — identity, model, provider, on/off

```yaml
name: My Agent                 # shown in the picker
description: One-line summary of what this agent is for.
enabled: true                  # false → hidden from pickers, rejected by --agent
model: minimax/minimax-m3      # provider model id; omit / null → global default model
                               # may be a tier token: ${PLANNING_MODEL} | ${EXECUTION_MODEL} | ${FAST_EXECUTION_MODEL}
provider: openrouter           # openrouter | anthropic | openai | <custom label>; omit → ZIRO_LLM_PROVIDER
retry:                         # optional; transient-failure transport retry
  enabled: true
  max_attempts: 3
  base_delay: 1.0
  max_delay: 20.0
  max_elapsed: 60.0
```
CLI shortcuts: `manage_agents set-model <id> <model|none>`,
`enable|disable <id>`, `set-default <id>`.

---

## agent_config.yaml — persona / instructions (the "voice")

```yaml
intro: |
  You are a capable, autonomous assistant.        # one-line identity, opens the system prompt
system_prompt: |
  Longer behavioural instructions: how to think, plan, act, when to use tools…
soul_prompt: |
  A short durable description of who this agent is (survives compaction).
fallback_messages:                                 # used if a turn produces no reply
  - "I hit a snag — let me restate where things stand."
```
This is the file you edit to change **what the agent does and how it talks**.

---

## tool_policy.yaml — which tools are in hand

```yaml
core_tools:                    # always bound every turn (qualified names ns:tool)
  - "rag:search_rag"
  - "rag:search_skills"
  - "memory:save_memory"
  - "fs:read_file"
  - "fs:grep"
  - "fs:glob_files"
search_k: 5                    # results per tool-discovery search
max_active: 20                 # max simultaneously-loaded deferred tools (LRU evicts)
denylist: []                   # tools this agent may never load
soft_tool_round_budget: 40     # nudge to wrap up after N tool rounds (null disables)
hard_tool_round_budget: 60     # force an answer after N rounds — runaway-loop backstop
```
Tools NOT in `core_tools` are **deferred** — the agent discovers them at runtime
via `search_tools` → `load_tools`. Put a tool in `core_tools` to guarantee it is
always available (and inheritable by subagents).

---

## permissions.yaml — allow / deny / ask per tool  (default ON)

Precedence, highest first: `dangerous_default_deny` → `deny` → `ask` → `allow`
→ `default_action`.

```yaml
version: "1"
enabled: true
default_action: allow          # verdict when nothing matches; set "ask" to lock down
dangerous_default_deny:
  - "shell:*"                   # deny-unless-explicitly-allowed
deny:
  - "*:*delete*"               # glob over ns:tool qualified names
ask:                           # raises a human approval (TUI modal / REPL prompt)
  - "shell:run_shell"
  - "fs_write:*"               # ask before any write_file / edit_file
allow:
  - "rag:*"
  - "memory:*"
  - "shell:run_shell"          # lifts the shell:* default-deny (still ask-gated)
remember_default_scope: thread  # once | thread | always — how long an approval sticks
```
`chat_once` (headless) auto-**denies** an `ask` (fail-closed), so scripted runs
never hang.

---

## guardrails_policy.yaml — input/output safety filters

```yaml
version: "1"
enable_input_guard: true       # scan the user message before the LLM
enable_output_guard: true      # scan the reply before the user sees it
backends:                      # named, reusable — reference them from rules
  regex_injection: { type: regex_injection, detect_base64: true }
  deberta:  { type: local_classifier, model_name: protectai/deberta-v3-base-prompt-injection, threshold: 0.5, fail_open: true }
  presidio: { type: presidio, entities: [EMAIL_ADDRESS, US_SSN, CREDIT_CARD], fail_open: false }
  llama_guard: { type: llama_guard, model_path: ./data/models/Llama-Guard-3-1B.Q4_K_M.gguf, block_categories: [S1, S10] }
input_rules:
  - { name: injection, backend: regex_injection, enabled: true, severity: block }
output_rules:
  - { name: pii, backend: presidio, enabled: false, severity: block }
```
Backend types: `regex_injection` (zero-dep patterns), `local_classifier` (HF ML),
`presidio` (PII), `llama_guard` (content safety, GGUF), `openai` (LLM judge).
Multiple backends run concurrently; first block in declaration order wins. Local
models need `python -m app.cli.startup` to download. `fail_open: true` = allow if
the backend errors; `false` = block on error.

---

## mcp_servers.yaml — external MCP tool servers  (default: none)

```yaml
servers:
  filesystem:
    transport: stdio                 # stdio | sse | streamable_http | websocket
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
    enabled: true
  tavily:
    transport: streamable_http
    url: "https://mcp.tavily.com/mcp/?tavilyApiKey=${TAVILY_API_KEY}"
    enabled: true
  linear:                            # OAuth-protected example
    transport: streamable_http
    url: "https://mcp.linear.app/mcp"
    auth: { type: oauth, client_id: "${LINEAR_CLIENT_ID}", flow: auto }
    enabled: true
```
`${VAR}` interpolates from `~/.ziro/.env`. Server failures are non-fatal. MCP
tools are deferred (discovered, not auto-bound). Manage live with `/mcp` /
Ctrl+O in the TUI.

---

## shell_policy.yaml — run real commands  (default OFF)

```yaml
enabled: true                  # registers shell:run_shell (STILL default-deny at F06)
mode: host                     # host | sandbox
interpreter: bash              # bash (cross-platform, default) | host (cmd.exe/sh)
confine: false                 # true → cwd must stay under project/scratch
allow: []                      # empty = allow-all subject to permissions + denylist
deny: []                       # extra denylist on top of the shipped hardened defaults
timeout_s: 30
max_output_bytes: 16000
session: oneshot               # oneshot | persistent (keeps cd/env across calls)
env_passthrough: [PATH, HOME, USERPROFILE, TEMP, TMP]   # only these reach the child
# sandbox mode only:
sandbox_launcher: "docker run --rm --network none -v {workdir}:/work -w /work {image}"
sandbox_image: "ziro-pdf:latest"
```
**Enabling `enabled: true` is not enough** — you must also allow `shell:run_shell`
in `permissions.yaml` (recommended: `allow` + `ask`). Copy the `researcher`
agent's `shell_policy.yaml` + `permissions.yaml` as a known-good pair. Sandbox
image: `docker compose build pdf-sandbox`.

---

## fs_policy.yaml — file read/write tools  (default ON, read-only writes gated)

```yaml
enabled: true                  # read_file / grep / glob_files (core)
confine: true                  # refuse any path outside the project root
allow_write: true              # register write_file / edit_file (fs_write namespace)
max_read_bytes: 262144
max_read_lines: 2000
max_write_bytes: 524288
max_grep_matches: 200
max_glob_results: 500
ignore_dirs: [.git, node_modules, .venv, __pycache__]
scratch_enabled: true          # allow tmp:// per-thread scratchpad
max_scratch_bytes: 268435456
```
Reads are `allow`; writes go under the separate `fs_write:*` namespace so
`permissions.yaml` can `ask` on them. Set `allow_write: false` for a read-only agent.

---

## webfetch_policy.yaml — fetch web pages  (default OFF)

```yaml
enabled: true                  # off = web_fetch tool is never registered
block_private_hosts: true      # SSRF guard: refuse loopback/private/link-local
allowed_schemes: [http, https]
denylist_hosts: []
max_content_chars: 20000
```

---

## compaction_policy.yaml — long-conversation compression  (default ON)

```yaml
enabled: true                  # false = never compress (exact un-compacted behavior)
strategy: hybrid               # hybrid (summarize dropped span) | trim (drop only)
trigger_pct: 0.8               # compress when request > this fraction of usable budget
keep_recent_min: 6             # newest N messages always kept verbatim
max_tool_message_tokens: 4000  # cap one oversized ToolMessage (applies even if off)
```
Budget math is model-aware (reads the provider `/models` catalog). See
`docs/chat-compression.md`.

---

## subagent_policy.yaml — delegating to child agents  (default ON for YAML agents)

```yaml
enabled: true
allowed_children: [scout, solver, reflector]   # spawn-only *.agent.md ids
denylist: []
max_depth: 1                   # 1 = child cannot spawn a grandchild
max_spawns_per_thread: 20
enable_parallel: true
max_parallel: 4
```
Children live in `packages/ziro-core/src/ziro/agents/.subagents/<id>.agent.md`.
A child's tool rights are the **intersection** of its declared surface and the
parent's current rights — never wider. Scaffold one:
`manage_agents add-subagent <id> --tools rag:search_rag --namespaces rag --skills deep-research`.

---

## modes_policy.yaml — operating modes (plan / auto / ask)  (default ON)

```yaml
enabled: true
default: normal                # mode the agent starts in
modes:
  - { name: normal, preset: passthrough }                       # no extra gating
  - { name: plan,   preset: readonly, plan_gate: true, exec_mode: ask, badge_color: steel,
      note: "PLAN MODE: read-only; present the plan by calling exit_plan_mode." }
  - { name: auto,   preset: auto,    badge_color: red,   note: "AUTO MODE: edits/shell run without confirmation." }
  - { name: ask,    preset: confirm, badge_color: amber, note: "ASK MODE: writes/shell need approval per call." }
```
Presets: `passthrough` (nothing extra), `readonly` (block writes+shell),
`confirm` (ask per call), `auto` (run without confirm). `note` is injected into
the prompt; `badge_color` colours the TUI mode badge; `plan_gate: true` requires
an `exit_plan_mode` approval to leave the mode. Switch modes live in-session.

---

## plugin_config.yaml — which plugins this agent may use  (per-agent opt-in)

```yaml
enabled: true                  # true = plugins allowed; ABSENT FILE = zero plugins
allow: []                      # globs; empty = any installed plugin (subject to trust)
deny: []
preapproved_marketplaces: []   # auto-register these fetch origins (still consent-gated)
```
Only the `default` agent ships a permissive copy. A new agent has **no** plugin
file → surfaces zero plugins until you add one. A malformed file **fails closed**.
Installing/trusting plugins is separate (`/plugins`, `ziro plugin …`).

**To make an agent surface no plugins:** the idiomatic way is to **omit the file
entirely** (absent ⇒ zero plugins). Only write an explicit `enabled: false` file
if you want the intent self-documenting in the folder — same effect either way.

---

## hooks.yaml — lifecycle interception (audit, guards)  (default: none)

```yaml
hooks:
  - name: shell-audit-intent
    event: pre_tool            # session_start|pre_turn|post_turn|pre_tool|post_tool|pre_model|post_model|session_end|pre_compact|subagent_stop|notification
    matcher: "*run_shell"      # fnmatch over tool qualified names (tool events only)
    callable: "ziro.tools.shell_audit.log_intent"   # python dotted path OR shell command
    on_error: allow            # allow | deny
```
Powers the F06 permission gate, shell audit, and loop guards
(`ziro.hooks.guards.shell_loop_guard`, `verification_loop_guard`). Advanced —
copy an existing agent's `hooks.yaml` rather than writing from scratch.

---

## Smaller policy files

| File | Default | What it gates | Common knobs |
|---|---|---|---|
| `memory_policy.yaml` | ON | How facts are extracted from a turn and reflected into long-term memory; also project-memory | `project_memory_enabled`, `max_index_tokens` |
| `attachment_policy.yaml` | ON | Image attachments (`/img`, `--attach`) | `enabled`, `max_image_bytes`, `allowed_image_types` |
| `voice_policy.yaml` | OFF | Push-to-talk speech I/O | `enabled`, `stt_backend`, `tts_backend`, `tts_model` |
| `queue_policy.yaml` | worker OFF | Background job worker (in-flight buffer always on) | worker `enabled`, `max_workers` |
| `handoff_policy.yaml` | ON | `request_handoff` (escalate to a human) | `enabled`, `operator_prompt`, `timeout_seconds`, `inject_as` |
| `clarify_policy.yaml` | ON (defaults) | `ask_user_question` clarifying tool | `enabled`, `max_questions`, `max_options` |

For voice, also run `uv sync --group voice-local` then
`python -m app.cli.startup` to download the default Piper voice.

---

## Global (per-user) files — not per-agent

### ~/.ziro/.env
Written by `ziro setup`. Keys and defaults:
```env
OPENROUTER_API_KEY=sk-or-...          # required when active provider is openrouter
OPENROUTER_MODEL=google/gemini-2.5-flash-lite
ANTHROPIC_API_KEY=sk-ant-...          # + ANTHROPIC_MODEL
OPENAI_API_KEY=sk-...                 # + OPENAI_MODEL
MYLAB_API_KEY=...                     # <LABEL>_API_KEY for a custom provider
ZIRO_LLM_PROVIDER=openrouter          # global default provider
ZIRO_REASONING_EFFORT=medium          # low|medium|high; empty disables reasoning
DATABASE_URL=postgres://…             # set → production PostgreSQL + pgvector backends
```

### ~/.ziro/custom_providers.json
Adds providers with no code change. Each label reuses a native adapter (`style`)
pointed at your endpoint:
```json
{
  "mylab": {
    "style": "openai",
    "base_url": "https://api.mylab.example/v1",
    "headers": { "X-Org": "acme" },
    "models": ["mylab-large", "mylab-fast"]
  }
}
```
- `style`: `openai` or `anthropic` (the wire format).
- `models`: fallback list used when the endpoint's live `/models` can't be fetched.
- Add `MYLAB_API_KEY` to `.env`. Label can't be a built-in name. Malformed →
  silently ignored. Easiest path: `ziro setup` → **add a custom provider**.

### agents/registry.yaml
Records the default agent id. Prefer `manage_agents set-default <id>` over
hand-editing.
