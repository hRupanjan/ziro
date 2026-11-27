# Ziro config files — full reference

An agent is one **`settings.yaml`** with an optional **section** per concern.
Config resolves **most-specific-first** across three roots and **deep-merges each
section** most-specific-last: `<project>/.ziro/agents/<id>/` →
`~/.ziro/agents/<id>/` → the bundled package
(`packages/ziro-core/src/ziro/agents/<id>/` in a source checkout). Edit the layer
that matches your setup — see `authoring-agents.md` §1. Every section is optional:
absent at every layer ⇒ built-in defaults for that concern. Indent two spaces,
never tabs.

Each heading below names a **split file** (e.g. `shell_policy.yaml`). That file
is still read per-layer via **dual-read**, but the same content now lives as a
`settings.yaml` **section** whose key is the file name minus its
`_policy`/`_servers`/`_config` suffix (`shell_policy.yaml` → `shell:`,
`mcp_servers.yaml` → `mcp:`, `agent_config.yaml` → `persona:`,
`plugin_config.yaml` → `plugins:`, `meta.yaml` → `meta:`). So this whole file
doubles as the per-**section** reference — read a heading's body, nest it under
its section key. Run `ziro migrate-config` to fold split files into `settings.yaml`.

Host-resource ceilings, the fs security floor, and the shared MCP server catalog
are **app-level**, not per-agent — see **"App-level tier"** at the bottom.

**Validation.** Every file has a JSON Schema at
`https://ziro-agent.com/schemas/v1/` (Ziro writes the `# yaml-language-server:
$schema=...` line for you), and `ziro config doctor` checks every file with file,
line and runtime effect. Runtime models ignore unknown keys, so check after
editing. Read generously (not errors): one string where a list of names is
expected (`denylist: web:web_fetch`, `allowlist: search`, `deny: "gh*"`,
`ref_extensions: md`) is a one-item list; a number or mapping in such a list is
read as text; `allow:` with no value is an empty list; text fields in `meta` and
`persona` accept numbers, and YAML false there means unset.

For authoring *workflows* (personas, subagents, flavours, code-first), see
`authoring-agents.md`. This file is the per-section/per-file field reference.

Legend: **(default OFF)** = the feature does nothing until you add/enable the
section. **(default ON)** = shipped enabled unless you set `enabled: false`.

---

## meta.yaml — identity, model, provider, on/off

```yaml
name: My Agent                 # shown in the picker
description: One-line summary of what this agent is for.
enabled: true                  # false → hidden from pickers, rejected by --agent
model: minimax/minimax-m3      # provider model id; omit / null → global default model
                               # may be a tier token: ${PLANNING_MODEL} | ${EXECUTION_MODEL} | ${FAST_EXECUTION_MODEL}
provider: openrouter           # openrouter | anthropic | openai | <custom label>; omit → ZIRO_LLM_PROVIDER
retry:                         # optional; transient-failure transport retry (timeout/429/5xx)
  enabled: true                # false or max_attempts:1 → fail fast
  max_attempts: 3
  exponential_jitter: true
  base_delay: 1.0
  max_delay: 20.0
  max_elapsed: 60.0
```
`reasoning_effort: low|medium|high` may also be set here (per-agent override of
`ZIRO_REASONING_EFFORT`).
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
The shipped `default` agent also cores `websearch:web_search` (search-by-default,
no discovery round-trip) and `fs_write:write_file` / `fs_write:edit_file` — the
writes stay HITL via `ask: fs_write:*` in `permissions.yaml`.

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
dangerous_default_deny: ["shell:*"]   # (repeated for completeness) highest precedence
mcp_default_ask: true          # unmatched MCP-server tools default to ask (not default_action)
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
models need `python -m ziro_cli.cli.startup` to download. `fail_open: true` = allow if
the backend errors; `false` = block on error.

---

## mcp — MCP servers: shared catalog + per-agent selector  (default: none)

Server **definitions** are a workspace resource, so they live **once** in the
`mcp.servers` catalog of a **layer-root** `settings.yaml` (bundled, plugin, and
project catalogs merge into one; `${VAR}` interpolated). See "App-level tier"
below for the catalog schema. The per-agent `mcp` section is a **selector** over
that catalog:

```yaml
# agents/<id>/settings.yaml
mcp:
  enable: [github, "team-*"]   # globs over catalog ids; no enable → NOTHING surfaces
  deny: []                     # globs subtracted after enable
  servers: {}                  # optional inline PRIVATE servers for just this agent
                               #   (same schema as a catalog entry; wins an id clash)
```

Dual-read compatibility: a plain `mcp_servers.yaml` split file that lists
`servers:` directly still works — for that agent it is **both** catalog and
selection (every listed server surfaces), the pre-consolidation behavior.

`${VAR}` interpolates from `~/.ziro/.env`. An untrusted project's catalog is
ignored wholesale. Server failures are non-fatal. MCP tools are deferred
(discovered, not auto-bound). Manage live with `/mcp` / Ctrl+O in the TUI.
Per-server `timeout_s` matters for remote servers — they reconnect on every
call, so a slow/unreachable one would otherwise freeze the turn.
Each server entry accepts only its transport's fields (`command`/`args`/`env` for
stdio; `url`/`headers`/`auth` for sse and streamable_http); a missing `transport`
means stdio, except in a per-agent overlay of a lower layer's server, which keeps
that server's transport. A server is **not used** (with a warning) when its `auth`
is present but invalid (OAuth only, sse/streamable_http only), its `args` is neither
a list nor a string, or its `transport` is unknown. `auth` without `type` is OAuth;
`auth: null` is none. Numbers in `args` are passed as text. `allowlist` and `deny`
take one string as a one-item list.
**Filesystem and web search are native now** (`fs:*` / `fs_write:*` +
`websearch:web_search`); the old filesystem and Tavily MCP entries are gone.

---

## shell_policy.yaml — run real commands  (default OFF)

```yaml
enabled: true                  # registers shell:run_shell (STILL default-deny at F06)
mode: host                     # host | sandbox
workdir: null                  # default cwd for commands; null → project root
confine: false                 # true → cwd must stay under project/scratch
allow: []                      # empty = allow-all subject to permissions + denylist
deny: []                       # extra denylist on top of the shipped hardened defaults
timeout_s: 120                 # matches Claude Code's Bash default (see background note below)
max_output_bytes: 16000        # ~4k tokens; capped again at ingestion
interpreter: bash              # bash (cross-platform, default) | host (cmd.exe/sh)
bash_path: null                # explicit bash binary (interpreter: bash); null → auto-probe
session: oneshot               # oneshot | persistent (keeps cd/env across calls; bash+host)
use_shell: true                # interpreter: host only — run via the OS shell
shell_executable: null         # interpreter: host only — pin the interpreter binary
env_passthrough: [PATH, HOME, USERPROFILE, TEMP, TMP]   # only these reach the child
# one run_shell(command, background=False) tool, not a foreground/background pair:
background: auto        # auto | always | never
max_background: 4       # concurrent DETACHED shells; inline runs do not count
persist_background: false      # true → bg output is file-backed, so a shell survives a
                               # ziro restart and is reattached next session (PID-reuse guarded)
bg_shell_ttl_hours: 24         # GC bound for a tracked still-running orphan record
# sandbox mode only:
sandbox_launcher: "docker run --rm --network none -v {workdir}:/work -w /work {image}"
sandbox_image: "ziro-pdf:latest"   # filled into {image}; also {cwd}/{scratch} tokens
```
`background: auto` honors the model's `background` argument to `run_shell`;
`always`/`never` override it. A foreground run that outlives `timeout_s` is
not killed under `auto`; it keeps running and its handle comes back instead.
Read/stop any run, foreground or background, with `read_shell` / `kill_shell`.
`session: persistent` always kills on timeout and never registers a run: there
is no bash session left to hand back a handle to.
**Enabling `enabled: true` is not enough** — you must also allow `shell:run_shell`
in `permissions.yaml` (recommended: `allow` + `ask`). Copy the `researcher`
agent's `shell_policy.yaml` + `permissions.yaml` as a known-good pair. Sandbox
image: `docker compose build pdf-sandbox`.

---

## sandbox_policy.yaml: the OS boundary for `mode: sandbox`  (F53)

`shell.mode: sandbox` picks WHO wraps a command; this section is the boundary
itself. Both live in the same `settings.yaml` and are read per layer like every
other section. A `sandbox` key nested **under `shell:`**, or in a flavour
override, is ignored: the `sandbox:` section (or the split `sandbox_policy.yaml`)
is the only source.

```yaml
sandbox:
  backend: null            # srt | template; null = template when shell.sandbox_launcher
                           #   is set, else srt
  network: off             # off | allowlist | on (srt refuses on: it is allow-only)
  allowed_domains: []      # network: allowlist only, e.g. pypi.org,
                           #   files.pythonhosted.org, registry.npmjs.org, github.com
  deny_read: []            # absolute, workspace-relative or ~ paths and globs,
                           #   ADDED to the built-ins
  deny_write: []           # absolute or workspace-relative paths, ADDED; a glob
                           #   is a pattern (macOS only, Linux drops it)
  extra_write_roots: []    # absolute paths outside the workspace and scratch
```

Install for the default `srt` backend:

```bash
npm install -g @anthropic-ai/sandbox-runtime
```

Needs Node `>= 22.12` and `srt >= 0.0.83`. On Linux also `bubblewrap`, `socat`
and `ripgrep`; on Ubuntu 24.04+ allow user namespaces with
`kernel.apparmor_restrict_unprivileged_userns=0` and unload the
`bwrap-userns-restrict` AppArmor profile
(`sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict`): it attaches
to `/usr/bin/bwrap` and strips the capabilities the nested user namespace srt's
`apply-seccomp` creates needs. A newer `srt` works, and the doctor warns that it
is newer than tested. On Windows `srt` is unavailable: use `backend: template`
or WSL.

Built-in write roots are the workspace and the thread's scratch (`TMPDIR` points
at `<scratch>/tmp`); built-in write denies are `.git/hooks`, `.git/config`,
`.git/modules`, `.github`, `.ziro`, `.claude` (Ziro reads `settings*.json` and
`skills/` there, so a write could turn a host-running plugin on) and the data
directory when it is inside a write root. Built-in read denies are `~/.ssh`,
`~/.aws`, `~/.gnupg`, `~/.netrc`, `~/.kube`, `~/.docker/config.json`,
`~/.config/gh`, every child of the user root (`~/.ziro` or `$ZIRO_HOME`) except
`versions/`, `bin/`, `skills/` and `plugins/`
minus `plugins/data` and `plugins/config.json*`, and
`.env` / `.pem` / `.key` / `id_rsa*` / `id_ed25519*` inside the workspace, which
are write-denied too (a seatbelt read deny does not deny a write into a write
root). A `deny_read` entry is made absolute before `srt` sees it: `~` is
expanded and a relative entry is resolved against the workspace, glob characters
included. Every list above only adds to those.

On macOS, HTTPS clients that verify certificates through the system trust
service (system `curl`, Go programs such as `gh`) fail certificate checks inside
the sandbox: `srt` blocks that service unless its weaker network isolation
(`enableWeakerNetworkIsolation`, an exfiltration vector) is enabled, which Ziro
does not do. There is no CA-bundle workaround: a bundle on disk does not help,
so expect `gh` and other Go programs to fail TLS against an allowed domain.

**Fail closed.** If a check fails or the first-use probe cannot start a sandbox,
every `run_shell`, background shell and plugin monitor in sandbox mode returns
`Error: sandbox unavailable (<reason>). The command was not run.` and nothing
runs on the host. `network: on` is refused under `srt` (the reason names
`allowlist`). `/agent` into a sandboxed agent stops the monitors started outside
that boundary; the next turn starts them again inside it. A background shell keeps
the boundary it started in. `ziro config doctor`
prints the resolved backend, the reason and the gaps; `system_info` reports
`none`, `srt (network: <mode>)` or `template (launcher-defined)`.

| Protects | Does not protect |
|---|---|
| Writes outside the workspace and scratch | Damage inside the workspace |
| Writes to `.git/hooks`, `.git/config`, `.ziro/`, policy and secret files | Reads of files not on the deny list |
| Reads of the listed credential directories | Anything started by MCP, hooks or LSP |
| Network to any host not on the allowlist | Data sent to an allowed host |
| | Kernel or `srt` bugs; `srt` is beta |

Limits, listed by `ziro config doctor`:

1. `.git` stays readable, and writable except `hooks`, `config` and `modules`.
   `git remote add` and `git push -u` write `.git/config` and fail.
2. In a git worktree `.git` is a file, so the deny entries under `.git/` do not
   apply. The worktree's real git dir is outside the write roots, so a commit
   made inside the sandbox fails.
3. Policy files outside `<root>/.ziro` (`*_policy.yaml`, `permissions.yaml`,
   `hooks.yaml`) are not write-protected by the sandbox. `write_file` still
   refuses them, and the gate plus approvals are the control there.
4. On Linux a read-deny glob covers only files that exist when the command is
   wrapped. A `.env` written by an earlier command is covered from the next
   command on.

With `backend: template` the launcher alone defines the boundary; this section's
other keys are not applied (the doctor warns when one is set). The `sandbox:`
section of an untrusted project layer is ignored, so a cloned repo cannot widen
its own sandbox, and a write root must stay outside the user root.

---

## fs_policy.yaml — file read/write tools  (default ON, read-only writes gated)

```yaml
enabled: true                  # master: off → fs tools not registered
confine: true                  # refuse any path outside the project root
respect_gitignore: true        # skip .gitignore-d paths on reads/grep/glob
deny_paths: []                 # extra path globs always refused (e.g. ".env", "secrets/**")
max_read_bytes: 256000
max_read_lines: 2000
max_grep_matches: 200
max_glob_results: 200
ignore_dirs: [.git, node_modules, .venv, __pycache__]   # pruned by grep/glob
allow_write: true              # register write_file / edit_file (fs_write namespace)
max_write_bytes: 512000        # larger than reads (generated scripts/reports)
scratch_enabled: true          # off → tmp:// per-thread scratchpad refused
ttl_days: 7                    # GC: delete thread scratch dirs older than this
clear_on_resume: false         # wipe a thread's scratch when it is resumed
max_scratch_bytes: 268435456   # 256 MB per thread; writes past it refused
```
Reads are `allow`; writes go under the separate `fs_write:*` namespace so
`permissions.yaml` can `ask` on them. Set `allow_write: false` for a read-only
agent. `deny_paths` + `respect_gitignore` keep secrets/ignored files out of reads.

---

## webfetch_policy.yaml — fetch web pages  (default OFF)

```yaml
enabled: true                  # off = web_fetch tool is never registered
timeout_seconds: 15.0
max_redirects: 5
max_content_chars: 20000       # cap fold-back text (truncated with a marker)
allowed_schemes: [http, https]
block_private_hosts: true      # SSRF guard: refuse loopback/private/link-local/reserved
denylist_hosts: []             # substring host blocklist
user_agent: "ziro-webfetch/1.0 (+https://example.invalid/bot)"
```

---

## websearch_policy.yaml — native web search  (default ON)

```yaml
enabled: true                  # off = web_search tool is never registered
provider: duckduckgo           # duckduckgo (keyless, needs the `ddgs` lib) | searxng
max_results: 5
timeout_seconds: 15.0
max_snippet_chars: 500         # cap each result's snippet in the fold-back text
# --- duckduckgo knobs ---
region: wt-wt                  # region code, e.g. "us-en"; "wt-wt" = none
safesearch: moderate           # on | moderate | off
# --- searxng knobs (provider: searxng only) ---
searxng_url: ""                # e.g. "https://searx.example.org" — REQUIRED for searxng
searxng_categories: general    # comma-separated SearXNG categories
```
Replaces the old Tavily MCP server (no API key). Search returns snippets; pair it
with `web_fetch` to read a page. `websearch:web_search` is in the shipped
`default` agent's `core_tools`, so it is bound every turn (and inherited by
children) rather than discovered.

---

## compaction_policy.yaml — long-conversation compression  (default ON)

```yaml
enabled: true                  # false = never compress (exact un-compacted behavior)
strategy: hybrid               # hybrid (summarize dropped span) | trim (drop only)
trigger_pct: 0.75              # compress when request > this fraction of usable budget
target_pct: 0.50               # compress down toward this fraction (hysteresis)
keep_recent_min: 6             # newest N messages always kept verbatim
# --- budget resolution (model-aware; usually leave as-is) ---
reserved_output_tokens: null   # explicit output reservation; null → auto-derive
auto_output_ceiling: 32768     # ceiling when auto-deriving the output budget (also <= window / 4)
schema_headroom_pct: 0.05      # cushion for system prompt + bound tool schemas
model_context_window: null     # explicit window override; null → resolve from catalog
default_context_window: 32000  # fallback when catalog resolution fails
absolute_trigger_cap: null     # optional cost cap: effective = min(pct-budget, cap)
# --- summariser (strategy: hybrid) ---
summary_model: null            # null → reuse the agent's model; set a cheaper/faster one
summary_max_tokens: 512        # cap on the running summary itself
# --- single-ToolMessage cap (applies even when enabled: false) ---
max_tool_message_tokens: 4000  # cap one oversized ToolMessage at ingestion
max_tool_message_pct: null     # alternative % cap (of usable budget)
extract_facts: false           # also push durable facts to long-term store on compact
```
Budget math is model-aware (reads the provider `/models` catalog). See
`docs/chat-compression.md`.

---

## subagent_policy.yaml — delegating to child agents  (default ON for YAML agents)

```yaml
enabled: true
allowed_children: [scout, solver, reflector]   # [] = any enabled subagent except self + denylist
denylist: []                   # child ids that can never be spawned
max_depth: 1                   # 1 = child cannot spawn a grandchild; 0 = parent only
max_spawns_per_thread: 8       # hard cap on total spawns in one parent thread
enable_parallel: false         # gate dispatch_subagents (fan-out)
max_parallel: 3                # concurrency cap when parallel enabled
background: auto        # auto | always | never
timeout_s: 300          # inline wait budget before the handle comes back
max_background: 4       # concurrent DETACHED children; inline runs do not count
notify_on_completion: true     # finished bg child writes a transcript notice (false = poll-only)
auto_reinvoke: false           # true → completion fires an event-driven turn immediately
                               # (the agent speaks unprompted and spends tokens: opt-in)
inherit_permissions: true      # intersect child rights with parent's (F06); never widen
child_recursion_count_default: 25   # child graph recursion_limit
transcript_max_chars: 20000    # cap returned by get_subagent_transcript
model_defaults: {}             # per-child, per-provider model fallback:
#   model_defaults:
#     scout:   { openrouter: { model: "google/gemini-2.5-flash", reasoning_effort: low } }
#     default: { anthropic:  { model: "claude-haiku-4-5" } }   # applies to any child
```
There is one `spawn_subagent(agent_id, task, background=False)` tool, not a
foreground/background pair: it registers its run at birth, then either awaits
it up to `timeout_s` or returns a handle right away. `background: auto` honors
the model's `background` argument; `always`/`never` override it, so the
argument carries no weight once one of those is set. Read/stop any run,
foreground or background, with `read_subagent` / `kill_subagent`. A config
with `max_parallel` set higher than `max_background` loads clamped down to it.

`model_defaults` resolves a child's model when its `*.agent.md` pins none:
`model_defaults[child][provider]` → `model_defaults["default"][provider]` → a
`${EXECUTION_MODEL}` tier fallback. `run_subagent` fails over across the resulting
candidate list on a call error.
Children live in `packages/ziro-core/src/ziro/agents/.subagents/<id>.agent.md`.
A child's tool rights are the **intersection** of its declared surface and the
parent's current rights — never wider. Scaffold one:
`manage_agents add-subagent <id> --tools rag:search_rag --namespaces rag --skills deep-research`.
**Background execution is TUI-only** — headless falls back to blocking (the event
loop dies at turn end, so a detached child would have nothing to poll). Running
bg children and bg shells are listed by `/tasks` (a modal in the TUI).
**Security:** a spawned child evaluates its **own** permission policy, so an
HITL-gated parent must not allowlist a shell-/write-capable child (that would run
a command with no approval modal). The shipped `default` agent's
`allowed_children` is a read-only set for exactly this reason.

---

## modes_policy.yaml — operating modes  (`ModesConfig`, default OFF)

An **overlay on the F06 permission layer**: a mode picks a preset baseline, then
optionally layers its own allow/deny/ask globs on top. This is how you build "a
mode with a different permission system."

```yaml
version: "1"
enabled: true                  # false ⇒ modes off; F06 permissions apply as-is
default: normal                # starting mode ("" → first mode, else "normal")
mutating_globs: ["fs_write:*", "shell:*"]   # what the PRESETS treat as "mutating"
modes:
  - name: normal
    label: null                # optional badge text (else NAME upper-cased)
    preset: passthrough        # passthrough | readonly | confirm | auto | accept_edits
    deny:  []                  # per-mode EXTRA deny globs (layered on the preset)
    ask:   []                  # per-mode EXTRA ask globs
    allow: []                  # per-mode EXTRA allow globs
    plan_gate: false           # true → must call exit_plan_mode to leave this mode
    exec_mode: ""              # free-form posture tag (e.g. "ask") read by the runtime
    note: ""                   # injected into the system prompt while in this mode
    badge_color: null          # steel | amber | red | muted (TUI badge colour)
  - name: plan
    preset: readonly
    plan_gate: true
    badge_color: steel
    note: "PLAN MODE: read-only. Present the plan by calling exit_plan_mode."
  - name: locked            # ← example of a CUSTOM per-mode permission system
    preset: confirm         #   confirm baseline…
    deny:  ["shell:*", "*:*delete*"]   # …but hard-deny shell + destructive verbs
    ask:   ["fs_write:*", "playwright:*"]
    allow: ["rag:*", "memory:*"]
    badge_color: amber
```

**Preset baselines** (what happens to `mutating_globs` = fs writes + shell):
- `passthrough` — no extra gating (F06 as-is).
- `readonly` — block the mutating globs (read-only agent).
- `confirm` — `ask` (human approval) on the mutating globs.
- `auto` — allow the mutating globs to run without confirmation.
- `accept_edits` — allow local `fs_write:*` calls without confirmation; shell stays gated.

**Per-mode `deny`/`ask`/`allow`** layer on top of the preset (F06 precedence:
deny > ask > allow), so you can start from a preset and carve exceptions —
defining a genuinely different permission surface per mode. `mutating_globs`
redefines *which* tools the presets act on. `label`/`badge_color` drive the TUI
badge; `plan_gate` forces an `exit_plan_mode` approval to leave; `note` is
injected while the mode is active. Modes cycle in order (`next_name`), switched
live in-session. **All fields are pydantic: an unknown key is dropped at
runtime**, so a typo (`asks:` for `ask:`) does nothing; `ziro config doctor` (or the
editor schema) flags it. An invalid value disables modes for the agent.

---

## plugin_config.yaml — which plugins this agent may use  (per-agent opt-in)

```yaml
enabled: true                  # true = plugins allowed; ABSENT FILE = zero plugins
allow: []                      # globs; empty = any installed plugin (subject to trust)
deny: []
preapproved_marketplaces: []   # auto-register these fetch origins (still consent-gated)
```
Only the `default` agent ships a permissive copy. A new agent has **no** plugin
file → surfaces zero plugins until you add one. A malformed file **fails closed**:
any unknown key or wrong type (`allow: cc/x`, `enabled: "yes"`) disables plugins
for the agent, and so does an agent `settings.yaml` that does not parse. A list
with no value (`deny:`) is empty, not invalid.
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
A `post_tool` hook that rewrites a `read_file` result changes the text only: the media
artifact (image/audio/video/PDF) is kept, so the model still sees that file.
Powers the F06 permission gate, shell audit, and loop guards
(`ziro.hooks.guards.shell_loop_guard`, `verification_loop_guard`). Advanced —
copy an existing agent's `hooks.yaml` rather than writing from scratch.

---

## memory_policy.yaml — long-term memory + project memory  (default ON)

```yaml
enabled: true                  # off → blind-append (no scoring/dedup/reflection)
top_n: 12                      # max records injected into the prompt
recency_half_life_days: 30.0   # recency weight half-life
salience_weight: 0.6           # score = w*salience + (1-w)*recency
dedup_threshold: 0.88          # cosine sim ≥ this → merge instead of append
dedup_search_k: 5              # nearest neighbours inspected on upsert
reflect_every_k: 6             # run reflection at most every K turns…
reflect_record_threshold: 20   # …or when active records exceed this
reflect_model: null            # null → reuse agent model; set a cheaper one
reflect_max_tokens: 1024
hard_prune: false              # actually delete tombstones (default off)
# --- project memory (the load_project_memory tool + injected index) ---
project_memory_enabled: true   # SDK (SpecProfile) forces false unless opted in
max_index_tokens: 2000         # cap on the injected name — description index
inherit_from_parent: true      # a worktree also reads its main repo's memory
```

---

## attachment_policy.yaml: @ file references and media  (default ON)

```yaml
enabled: true                  # false gates MEDIA only (image/audio/video/PDF refused + notice); text files/folders still pre-read
max_refs_per_turn: 20          # @refs expanded per message; extras stay text + notice
max_bytes:                     # raw-byte cap per kind, BEFORE base64; partial maps merge over defaults
  image: 4000000
  audio: 10000000
  video: 20000000
  file: 20000000
# legacy max_image_bytes is still read at runtime but `ziro config doctor` flags it; migrate to max_bytes.image
# allowed_image_types and the *_notice keys are ignored; other unknown keys are ignored with a warning
```
`@path` / `@"path with spaces"` in the user text pre-reads files and lists folders; `@` and `--attach` may point
outside the project for media files only (absolute, `~`, `..`); outside text/folders are refused with a notice.
Outside `@` works only where the user types the message (TUI, REPL, `-p "msg"`); piped `-p`, queue jobs and the SDK stay project-only. Media goes native only if the model accepts that kind, else a text stub.

---

## voice_policy.yaml — push-to-talk speech I/O  (default OFF)

```yaml
enabled: false
# --- STT (speech → user message) ---
stt_backend: local             # local (faster-whisper) | a cloud kind
stt_model: base                # whisper size (tiny/base/small/…) or cloud model id
stt_language: null             # null → auto-detect; pin "en" for speed/accuracy
stt_api_key_env: OPENAI_API_KEY   # cloud only; ENV VAR NAME, never the key itself
stt_base_url: null             # cloud only (OpenAI-compatible / Deepgram)
# --- TTS (reply → audio) ---
tts_backend: local             # local (Piper) | a cloud kind
tts_model: en_US-amy-medium    # Piper voice id, or cloud model id
tts_voice: null                # cloud voice name (e.g. "alloy", an ElevenLabs id)
tts_api_key_env: OPENAI_API_KEY
tts_base_url: null
# --- audio / capture ---
sample_rate: 16000             # Whisper expects 16 kHz mono
channels: 1
max_record_seconds: 60.0       # hard cap on one utterance
input_device: null             # null → default mic; pin an index for portability
output_device: null            # null → default speaker
max_tts_chars: 4000
speak_refusals: true
fail_open: true                # a voice error degrades to text, never blocks the turn
```
Also run `uv sync --group voice-local` + `python -m ziro_cli.cli.startup` for the
local models.

---

## queue_policy.yaml — background job worker  (worker default OFF)

```yaml
enabled: false                 # worker pool off unless opted in (session queue always on)
workers: 2                     # asyncio worker-pool size
max_depth: 32                  # bound on QUEUED jobs (backpressure)
inflight_max_depth: 16         # bound on a session queue's typed lines
deliver_when: turn_end         # turn_end | all_idle (hold a mid-turn line until children finish)
job_recursion_limit: 50        # recursion_limit passed to a job's run
requeue_running_on_start: true # recover orphaned RUNNING jobs after a crash
result_ttl_days: 7             # reap DONE/ERROR job rows older than this
```
The pool-sizing knobs (`workers`, `max_depth`, `inflight_max_depth`,
`job_recursion_limit`, `result_ttl_days`) are superseded by the app-level
`resources.jobs` block when it sets them (a thread switches agents, so the pool is
instance-wide); this per-agent section is the fallback. `enabled` stays per-agent.

---

## handoff_policy.yaml — escalate to a human  (default ON)

```yaml
enabled: true                  # off → request_handoff tool not registered
operator_prompt: "Agent needs help: {reason}"   # {reason} interpolated
timeout_seconds: null          # null → wait indefinitely (bound it in prod)
on_timeout: fallback           # fallback | refuse | keep_waiting
fallback_message: "No operator was available; proceeding without input."
inject_as: assistant           # assistant | tool — how the human reply re-enters
```

---

## clarify_policy.yaml — ask_user_question tool  (default ON; no file needed)

```yaml
enabled: true                  # off → ask_user_question tool not registered
non_interactive_default: first_option   # headless: pick the first option
max_questions: 4               # may only tighten below the schema ceiling (4)
max_options: 4                 # per-question ceiling
```

---

## agents_md_policy.yaml — AGENTS.md / CLAUDE.md ingestion  (default ON)

```yaml
enabled: true                  # inject the workspace AGENTS.md as project instructions
max_tokens: 4000               # size cap (chars/4 proxy); over → truncated
fallback: true                 # if no AGENTS.md, fall back to CLAUDE.md
```
Injected top-level turns only, after persona, before memories. Counts against the
compaction budget as fixed system content.

---

## App-level tier — layer-root `settings.yaml` (`resources` / `security` / MCP catalog)

Not per-agent. These bound the **whole application** (a thread can switch agents
mid-conversation) and live in a **layer-root** `settings.yaml`
(`<project>/.ziro/settings.yaml`, `~/.ziro/settings.yaml`, or bundled):

```yaml
resources:                   # CEILINGS: a project layer may LOWER, never raise; the whole
                             #   block is ignored from an UNTRUSTED project. Unset knob → falls
                             #   back to the matching per-agent section (subagents/queue/fs).
  subagents:
    max_parallel: 3          # dispatch_subagents fan-out semaphore
    max_background: 4        # concurrent detached children
  jobs:                      # background worker queue (was queue_policy.yaml, per-agent)
    workers: 2
    max_depth: 32
    inflight_max_depth: 16
    job_recursion_limit: 50
    result_ttl_days: 7
  scratch:                   # tmp:// per-thread scratchpad GC / quota (was fs_policy.yaml)
    ttl_days: 7
    clear_on_resume: false
    max_scratch_bytes: 268435456   # 256 MB / thread
  background_shells:         # durable background-shell GC (was shell_policy.yaml)
    ttl_hours: 24
    persist_default: false
security:
  fs_deny_paths: ["build_secrets/*"]   # FLOOR: ADDED to the shipped non-removable secret
                                       #   denials; a project/agent can tighten, never open a hole
skills:
  ref_extensions: [".md", ".txt", ".py", ".sh", ".ps1", ".js", ".mjs", ".cjs", ".ts", ".html", ".dot",
                   ".json", ".yaml", ".yml", ""]
                                         # file types load_skill_ref lists and reads from
                                         #   anywhere in a skill's folder (the default shown);
                                         #   most-specific layer's list REPLACES, [] allows none;
                                         #   ignored from an UNTRUSTED project
mcp:
  servers:                   # the SHARED catalog — server definitions live here ONCE
    github:
      transport: stdio       # stdio | sse | streamable_http | websocket
      command: npx
      args: ["-y", "@modelcontextprotocol/server-github"]
      env: { GITHUB_TOKEN: ${GITHUB_TOKEN} }
      allowlist: []          # optional: only surface these raw tool names; empty = all
      enabled: true
    github-pat:              # static-header auth (Bearer PAT)
      transport: streamable_http
      url: "https://api.githubcopilot.com/mcp/"
      headers: { Authorization: "Bearer ${GITHUB_TOKEN}" }
      timeout_s: 90          # per-call timeout (default 60; 0 disables the bound)
      enabled: false
    linear:                  # OAuth-protected example
      transport: streamable_http
      url: "https://mcp.linear.app/mcp"
      auth: { type: oauth, client_id: "${LINEAR_CLIENT_ID}", flow: auto }
      enabled: true
```

- **`resources`** are host-resource ceilings. A project may lower a knob but never
  raise it above the user layer, and an untrusted project's block is dropped
  entirely. Where a knob is unset the consumer falls back to the legacy per-agent
  field (`subagents`/`queue`/`fs` section), so old configs keep working.
- **`security.fs_deny_paths`** is the symmetric floor: it only ever ADDS to the
  shipped secret denials, so a project (or an agent's own `fs` section) can tighten
  what the fs tools refuse but never subtract from the non-removable baseline.
- **`skills.ref_extensions`** controls which reference/script files the agent can
  pull on demand: `search_skills` lists only matching files and `load_skill_ref`
  refuses any other type. Entries may omit the dot and match case-insensitively;
  `""` allows files with no extension (e.g. bash helpers with a shebang). The
  default covers docs, scripts and data files. Any folder in a skill works
  (`assets/`, `examples/`, `agents/`, ...): a file next to SKILL.md or directly in
  `references/`/`scripts/` loads by bare name, anything else by its path from the
  skill folder (`examples/stdio-server.json`, `scripts/office/unpack.py`). Hidden files/dirs, `__pycache__` and
  `node_modules` are never offered or loaded.
  An untrusted project's `skills:` section is ignored, since the list also governs
  user and bundled skills.
  Reference files are never read ahead of time; each is read only when the agent
  calls `load_skill_ref`.
- **`mcp.servers`** is the shared catalog each agent's `mcp` selector draws from
  (see the `mcp` section above). Bundled + plugin + project catalogs merge;
  `${VAR}` interpolates from `.env`; an untrusted project catalog is ignored.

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
Lives in the current home: `$ZIRO_HOME/custom_providers.json` when `ZIRO_HOME` is set.
Adds providers with no code change. Each label reuses a native adapter (`style`)
pointed at your endpoint:
```json
{
  "mylab": {
    "style": "openai",
    "base_url": "https://api.mylab.example/v1",
    "headers": { "X-Org": "acme" },
    "models": ["mylab-large", "mylab-fast"],
    "input_modalities": ["text", "image"]
  }
}
```
- `input_modalities` (optional): media kinds the model accepts (`text`, `image`, `audio`, `video`, `file`); default text only.
- `style`: `openai` or `anthropic` (the wire format).
- `models`: fallback list used when the endpoint's live `/models` can't be fetched.
- Add `MYLAB_API_KEY` to `.env`. Label can't be a built-in name. Malformed →
  silently ignored. Easiest path: `ziro setup` → **add a custom provider**.

### agents/registry.yaml
Records the default agent id. Prefer `manage_agents set-default <id>` over
hand-editing.
