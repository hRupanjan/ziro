---
name: configuring-ziro-agents
description: Use when creating, authoring, or editing anything in a Ziro agent framework — a new agent persona, subagent, or flavour; the model/provider/tools/permissions/guardrails/MCP/shell/memory/modes or any per-agent `*.yaml` policy; a custom LLM provider; or code-first `create_agent` setup. Works for any Ziro deployment (source checkout, pip-installed, or the Ziro repo itself). For any agent harness or person configuring Ziro, novice or not.
---

# Configuring & Authoring Ziro Agents

## What this skill is

A complete, self-contained guide for changing **any** Ziro configuration on
**any** Ziro deployment — without reading the source. Use it to create a new
agent persona from scratch, add a subagent or flavour, wire tools/permissions/
guardrails/MCP/shell, add an LLM provider, or drive Ziro code-first. It works
whether Ziro is a source checkout, a `pip install ziro`, or this very repo.

**Companion files in this skill folder — read the one you need:**
- `config-files-reference.md` — exhaustive field-by-field reference for **every**
  config file (per-agent YAML + global files). Open before hand-editing a file.
- `authoring-agents.md` — the deep guide: config-layer model, writing a persona,
  building a full agent, subagents (`*.agent.md`), flavours, the code-first
  `create_agent` / `AgentSpec` path, and the validation loop.

## The one thing to understand first: config layers

A Ziro agent is a **folder with one `settings.yaml`, one optional section per
concern** (`persona:`, `permissions:`, `shell:`, `mcp:`, …). A missing section
means "use built-in defaults," so the safest change is the smallest: edit only
the section that owns the thing you're changing.

> **Dual-read (backward compat).** The old layout — one split file per concern
> (`agent_config.yaml`, `permissions.yaml`, `shell_policy.yaml`, …) — still works.
> At each layer Ziro reads a concern from that layer's `settings.yaml` section
> **or** its matching split file. Each section key is the split file name minus
> its `_policy` / `_servers` / `_config` suffix: `shell_policy.yaml` → `shell:`,
> `mcp_servers.yaml` → `mcp:`, `agent_config.yaml` → `persona:`,
> `plugin_config.yaml` → `plugins:`. The bundled agents now ship as one
> `settings.yaml`; run `ziro migrate-config` to fold your own split files.

Config is looked up **most-specific-first across three roots**:

```
1. <project>/.ziro/agents/<id>/      ← this repo/workspace (project override)
2. ~/.ziro/agents/<id>/              ← per-user (your machine)
3. <bundled package>/ziro/agents/<id>/   ← shipped defaults
```
(each root also has a bare `<root>/settings.yaml` for the app-level tier below.)

**Per section, deep-merged across layers.** Unlike the old whole-file replace,
each section now **deep-merges** most-specific-last: a project `settings.yaml`
that sets only `shell.timeout_s` inherits the rest of the bundled `shell`
section. You cannot silently drop a guardrail by omitting a key.

### App-level tier (top-level `resources` / `security` / MCP catalog)

Some knobs bound the **whole application**, not one persona — how many subagents
fan out, the background job pool, scratch/background-shell GC, and the shared MCP
server catalog. Because a thread can switch agents mid-conversation, these live in
a **layer-root** `settings.yaml` (`~/.ziro/settings.yaml`,
`<project>/.ziro/settings.yaml`, or bundled), NOT on any agent:

```yaml
# <layer>/settings.yaml
resources:                 # CEILINGS: a project may lower, never raise; ignored from an untrusted project
  subagents: { max_parallel: 3, max_background: 4 }
  jobs:      { workers: 2, max_depth: 32, inflight_max_depth: 16, result_ttl_days: 7 }
  scratch:   { ttl_days: 7, clear_on_resume: false, max_scratch_bytes: 268435456 }
  background_shells: { ttl_hours: 24, persist_default: false }
security:                  # FLOOR: ADDED to the shipped secret denials, never subtractable
  fs_deny_paths: ["build_secrets/*"]
skills:                    # file types load_skill_ref may list/read (default shown; [] = none; ignored from an untrusted project)
  ref_extensions: [".md", ".txt", ".py", ".sh", ".ps1", ".js", ".mjs", ".cjs", ".ts", ".html", ".dot", ".json", ".yaml", ".yml", ""]  # "" = no extension
mcp:                       # shared MCP catalog — server DEFINITIONS live here once
  servers:
    github: { transport: stdio, command: npx, args: ["-y","@modelcontextprotocol/server-github"], env: { GITHUB_TOKEN: ${GITHUB_TOKEN} } }
```

Where a `resources` knob is unset, it falls back to the matching per-agent
section (`subagents`, `queue`, `fs`), so existing configs keep working. The
per-agent `mcp:` section is then a **selector** over the catalog
(`enable`/`deny` globs + optional inline `servers:`).

**→ Where you write depends on the deployment:**

| Your setup | Edit / create files under |
|---|---|
| **Source checkout** of this repo (developing Ziro itself) | `packages/ziro-core/src/ziro/agents/<id>/` |
| **Installed** Ziro (`pip`/`pipx`), configuring for yourself | `~/.ziro/agents/<id>/` |
| Per-project override (any setup) | `<project>/.ziro/agents/<id>/` |

You never have to edit the installed package. To add or override an agent on an
installed Ziro, create `~/.ziro/agents/<my-agent>/` and drop files in it — they
shadow the bundled ones by the layer rule above. **Security note:** a *dangerous*
section (`permissions`, `mcp`, `hooks`, `plugins`) is ignored from an
**untrusted** project `.ziro/` layer, so an untrusted project can't widen
permissions or spawn shell/stdio-MCP. The app-level `resources` block is likewise
ignored from an untrusted project. See `authoring-agents.md`.

### Commands differ by setup
The `python -m ziro_cli.cli.*` / `python -m ziro_cli.main` forms below work only in a
**source checkout**. On an **installed** Ziro (pipx/pip) use the console scripts:

| Action | Source checkout | Installed Ziro |
|---|---|---|
| Manage agents | `python -m ziro_cli.cli.manage_agents <cmd>` | `ziro agents <cmd>` (or `manage-agents <cmd>`) |
| Single-shot turn | `python -m ziro_cli.cli.chat_once …` | `ziro-once …` |
| Launch chat | `python -m ziro_cli.main --user … [--agent …]` | `ziro --user … [--agent …]` |
| Wizard / plugins | `python -m ziro_cli.main setup` / `… plugin …` | `ziro setup` / `ziro plugin …` |
| Check config | `python -m ziro_cli.main config doctor` | `ziro config doctor` |

Below, recipes use the source-checkout spelling; translate via this table for an
installed Ziro. (Agent management by hand — editing `~/.ziro/agents/…` — always
works regardless of which CLI is present.)

## Golden rules

1. **One concern, one section.** New model → only the `meta:` section. Allow a
   tool → only `permissions:`. Don't touch unrelated sections. (Split files still
   work: editing `permissions.yaml` is equivalent to the `permissions:` section.)
2. **Missing section = defaults.** Delete/`enabled: false` to turn a feature off;
   add/enable its section to turn it on.
3. **Prefer the CLI/wizard when one exists** — they write valid files:
   `manage_agents` (create/model/enable/default/subagent) and `ziro setup`
   (keys, model, provider, custom provider, theme).
4. **Restart to apply.** Config loads at build time. After editing, restart the
   session — or use the matching `/` command (`/agent`, `/model`, `/settings`),
   which rebuilds. Editing mid-turn does nothing until rebuild.
5. **Valid YAML only:** two-space indent, no tabs. Loaders are forgiving, so a
   typo is often *ignored* rather than reported: **run `ziro config doctor` after
   every hand edit** (see "Verify"). What a bad value does depends on the section:
   `meta`/`persona`/`tools`/`mcp` fall back to the default; `plugins` disables
   plugins for the agent (fails closed, also for an unparseable `settings.yaml`);
   `modes` disables modes; every other section (`shell`, `permissions`,
   `guardrails`, ...) makes the agent's config **fail to load**.
6. **Back up before a big edit:** `cp meta.yaml meta.yaml.bak`.
7. **Keep the schema line.** Ziro writes `# yaml-language-server: $schema=...` as
   line 1 of every config file; with a YAML language server (VS Code: Red Hat YAML)
   it gives completion and flags typos as you type. Add it to hand-made files:
   `https://ziro-agent.com/schemas/v1/agent-settings.schema.json` for an agent's
   `settings.yaml` (others: `layer-settings`, `registry`, `flavour`, `theme`,
   `sections/<section>` for a split file).

## Which section do I edit? (lookup)

In `agents/<id>/settings.yaml`. The **Legacy file** column is the equivalent
split file (still dual-read) — the section key is that name minus its suffix.

| I want to… | Section | Legacy file | Key knobs |
|---|---|---|---|
| Change personality / instructions | `persona` | `agent_config.yaml` | `intro`, `system_prompt`, `soul_prompt`, `fallback_messages` |
| Change model / provider / on-off | `meta` | `meta.yaml` | `model`, `provider`, `enabled`, `retry` |
| Choose always-available tools | `tools` | `tool_policy.yaml` | `core_tools`, `max_active`, `denylist`, tool-round budgets |
| Allow / block / ask-before a tool | `permissions` | `permissions.yaml` | `allow`, `deny`, `ask`, `default_action` |
| Turn on web fetching | `webfetch` | `webfetch_policy.yaml` | `enabled` |
| Web search (native, no API key) | `websearch` | `websearch_policy.yaml` | `enabled`, `provider` (duckduckgo/searxng), `max_results` |
| Turn on shell commands | `shell` **+** `permissions` | `shell_policy.yaml` | `enabled`, `mode`; allow+ask `shell:run_shell` |
| Run shell commands in an OS sandbox | `sandbox` **+** `shell` | `sandbox_policy.yaml` | `backend`, `network`, `allowed_domains`; needs `srt` |
| Let it write/edit files | `fs` **+** `permissions` | `fs_policy.yaml` | `allow_write`; ask on `fs_write:*` |
| Select MCP servers for this agent | `mcp` | `mcp_servers.yaml` | `enable`/`deny` globs over the catalog + inline `servers:` |
| Input/output safety filters | `guardrails` | `guardrails_policy.yaml` | `backends`, `input_rules`, `output_rules` |
| Long-conversation compression | `compaction` | `compaction_policy.yaml` | `enabled`, `trigger_pct`, `keep_recent_min` |
| Let it spawn subagents | `subagents` | `subagent_policy.yaml` | `enabled`, `allowed_children`, `max_depth` |
| Run subagents in the background | `subagents` | `subagent_policy.yaml` | `background`, `timeout_s`, `notify_on_completion`, `auto_reinvoke` |
| Operating modes w/ per-mode permissions | `modes` | `modes_policy.yaml` | `default`, `mutating_globs`, `modes:` (preset + per-mode `deny`/`ask`/`allow`, `plan_gate`) |
| `@` file references and media input | `attachments` | `attachment_policy.yaml` | `enabled` (gates media only), `max_refs_per_turn`, `max_bytes` |
| Voice (speech in/out) | `voice` | `voice_policy.yaml` | `enabled`, `tts_backend`, `tts_model` |
| Handoff / clarifying-question tools | `handoff` / `clarify` | `handoff_policy.yaml` / `clarify_policy.yaml` | `enabled` |
| How facts are remembered | `memory` | `memory_policy.yaml` | extraction / reflection; project-memory |
| Which plugins this agent may use | `plugins` | `plugin_config.yaml` | `enabled`, `allow`, `deny` |
| Lifecycle hooks (audit, guards) | `hooks` | `hooks.yaml` | `hooks:` (event, matcher, callable) |

**App-level tier** — in a **layer-root** `settings.yaml`, not per-agent:

| I want to… | Section | Key knobs |
|---|---|---|
| Subagent fan-out ceilings | `resources.subagents` | `max_parallel`, `max_background` |
| Background job pool | `resources.jobs` | `workers`, `max_depth`, `inflight_max_depth`, `result_ttl_days` |
| Scratchpad GC / quota | `resources.scratch` | `ttl_days`, `clear_on_resume`, `max_scratch_bytes` |
| Keep background shells across restarts | `resources.background_shells` | `ttl_hours`, `persist_default` |
| Extra fs denials (floor, never subtractable) | `security.fs_deny_paths` | list of globs |
| Which skill reference/script file types the agent may load | `skills.ref_extensions` | list of extensions |
| Define an MCP server once, share it | `mcp.servers` | catalog: `transport`, `command`/`url`, `env` |

Full schema for each → `config-files-reference.md`.

## Recipes

### Create a new agent (CLI, fastest)
```bash
python -m ziro_cli.cli.manage_agents add my-agent --name "My Agent"
# scaffolds a full agent folder seeded from `default`; then edit what you want
```
On an installed Ziro without that CLI, create the folder by hand — see
"Build a full agent from scratch" in `authoring-agents.md`.

### Write / change the persona
Edit the `persona:` section (or a `agent_config.yaml` split file). Four fields,
each with a distinct job — see the **"Writing a persona"** section of
`authoring-agents.md` for what each does, how they compose, and a full annotated
template. Minimal:
```yaml
# agents/<id>/settings.yaml
persona:
  intro: |
    You are <one-line identity that opens the system prompt>.
  system_prompt: |
    <how the agent thinks, plans, uses tools, and behaves — the bulk of the persona>
  soul_prompt: |
    <a short durable description of who this agent is; survives compaction>
  fallback_messages:
    - "I hit a snag — let me restate where things stand."
```

### Change model / provider
```bash
python -m ziro_cli.cli.manage_agents set-model my-agent <model|none>   # model only
```
Or hand-edit `meta.yaml`. **A model id must match its provider's naming** (they're
a coupled pair):
- `openrouter` → vendor-prefixed: `anthropic/claude-sonnet-4-5`, `google/gemini-2.5-flash`
- `anthropic` → bare Anthropic id: `claude-sonnet-4-5`
- `openai` → bare OpenAI id: `gpt-5`
- custom label → whatever your endpoint's `/models` returns

> `set-model` changes only `model`. To switch provider, also set `provider:` in
> `meta.yaml` and put that provider's key in `~/.ziro/.env`. Anthropic example:
> ```yaml
> provider: anthropic
> model: claude-sonnet-4-5      # bare id, NOT anthropic/claude-...
> ```

### Add a custom LLM provider (any OpenAI-/Anthropic-compatible endpoint, no code)
Easiest: `ziro setup` → **"add a custom provider"**. By hand, create
`~/.ziro/custom_providers.json` (`$ZIRO_HOME/custom_providers.json` when `ZIRO_HOME` is set):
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
Add `MYLAB_API_KEY=...` to `~/.ziro/.env`, then set `provider: mylab` in any
agent. `style` = `openai` or `anthropic` (the wire format). Label can't be a
built-in name; a broken file is ignored, never crashes.

### Turn on web fetching
`webfetch_policy.yaml` → `enabled: true`. Done (SSRF guard stays on).

### Turn on shell — SAFELY (two files, on purpose)
1. `shell_policy.yaml` → `enabled: true` (use `mode: host` until a sandbox is set
   up. `mode: sandbox` uses the OS sandbox when `srt` is installed, or a
   `sandbox_launcher` template when one is set; with neither it refuses to run).
2. `permissions.yaml` → keep `shell:*` under `dangerous_default_deny`, then:
   ```yaml
   ask:   ["shell:run_shell"]     # human approves EVERY command (recommended)
   allow: ["shell:run_shell"]     # lifts the default-deny (still ask-gated)
   ```
Copy the shipped `researcher` agent's two files as a known-good template.
> **`mode: sandbox` is fail-closed.** The default `srt` backend needs
> `npm install -g @anthropic-ai/sandbox-runtime` (Node 22.12+; Linux also
> bubblewrap, socat and ripgrep). Until it can start, every command returns
> `Error: sandbox unavailable (<reason>). The command was not run.` Set the
> boundary (`network`, `allowed_domains`, deny lists) in the `sandbox:` section;
> the keys, the install requirements and the protects / does-not-protect table
> are in `config-files-reference.md`.
> `run_shell` is **deferred** — the agent discovers it (`search_tools` →
> `load_tools`) before first use, so give it a task that needs a command. The
> per-call approval only appears in an **interactive** session; `chat_once`
> auto-denies every `ask`, so it can't test this.

### Run work in the background (subagents / shells)
There is one tool per surface, not a foreground/background pair. Routing is
config-first, in `subagent_policy.yaml`:
```yaml
background: auto        # auto | always | never
timeout_s: 300          # inline wait budget before the handle comes back
max_background: 4       # concurrent DETACHED children; inline runs do not count
```
`auto` honors the `background` argument the model passes to
`spawn_subagent(agent_id, task, background=True)`; `always`/`never` override
it, so the argument carries no weight once one of those is set. The same
`spawn_subagent` call registers its run at birth, then either awaits it up to
`timeout_s` or returns a handle right away. Read/stop any run, foreground or
background, with `read_subagent` / `kill_subagent`.

Background shells work the same way, with `shell_policy.yaml`:
```yaml
background: auto        # auto | always | never
timeout_s: 120          # inline wait budget before the handle comes back
max_background: 4       # concurrent DETACHED shells; inline runs do not count
```
The agent calls `run_shell(command, background=True)`; read/stop with
`read_shell` / `kill_shell`. Add `persist_background: true` so a shell
survives a restart and is reattached.

Headless has no event loop past turn end, so a foreground run that hits
`timeout_s` is always killed there, never escalated, on both surfaces. An
explicit `background=True` still differs by surface: subagents always block
headless regardless of the param (nothing would be left to poll), while a
shell still detaches headless on an explicit `background=True`, since the loop
lives for the rest of that turn and `read_shell` can poll it within it.
`/tasks` opens a modal listing what is running (read-only; no kill from there
yet).
> Only allowlist a child in `allowed_children` that you would grant the parent's
> rights to: **a child evaluates its own permission policy**, so an HITL-gated
> parent delegating to a shell-/write-capable child bypasses the approval modal.

### Add an MCP server (define once in the catalog, select per agent)
Server **definitions** are a shared, workspace-level resource — put them in the
`mcp.servers` catalog of a **layer-root** `settings.yaml` (bundled + plugin +
project catalogs merge into one), then each agent **selects** from it:
```yaml
# <layer>/settings.yaml   (the catalog — define once)
mcp:
  servers:
    filesystem:
      transport: stdio      # stdio | sse | streamable_http | websocket
      command: npx
      args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
      enabled: true
```
```yaml
# agents/<id>/settings.yaml   (the per-agent selector)
mcp:
  enable: [filesystem, "team-*"]   # globs over catalog ids; no enable → nothing surfaces
  deny: []
  servers: {}                      # optional inline private servers (win an id clash)
```
`${VAR}` interpolates from `~/.ziro/.env`. An untrusted project's catalog is
ignored wholesale. Live control: `/mcp` / Ctrl+O. (A plain
`mcp_servers.yaml` split file with `servers:` still works as before via
dual-read — it is both catalog and selection for that agent.)

### Fold split files into settings.yaml (`migrate-config`)
```bash
ziro migrate-config --dry-run     # report what would fold, write nothing
ziro migrate-config               # fold each agent's split files into settings.yaml
ziro migrate-config --path <dir>  # a single agent dir
```
Folding is safe: an agent resolves identically before and after. Originals are
kept as `*.migrated` backups (`--delete` removes them).

### Add a subagent, a flavour, or configure Ziro from code
These are larger — full instructions in `authoring-agents.md`:
- **Subagent** (`manage_agents add-subagent …` → a single `*.agent.md` file).
- **Flavour** (a `flavours/<name>/` folder that scopes agents + overlays policy).
- **Code-first** (`create_agent(...)` / `AgentSpec` — build an agent in Python
  with no YAML at all).
- **Embedding ziro-core** (`authoring-agents.md`, "Embedding ziro-core":
  `sources=` / `skills=` / `agents=`, `skill_discovery`, the spawn permission
  ceiling, and `Agent.submit`).

### Make default / enable / disable an agent
```bash
python -m ziro_cli.cli.manage_agents set-default my-agent
python -m ziro_cli.cli.manage_agents enable|disable my-agent
```

## Verify your change worked

```bash
ziro config doctor                                   # every config problem: file, line, effect (exit 1 on errors)
python -m ziro_cli.cli.manage_agents list                 # agents + on/off + model
python -m ziro_cli.cli.chat_once --user test --agent my-agent --message "hi"   # one real turn (JSON)
```
- `ziro config doctor` finds the project from the current folder (`--project DIR`
  for another one, `--json` for scripts). It is read-only. Treat every **error** as
  real: each line says what the runtime does (e.g. "Ignored.", "This agent's config
  fails to load."). **Warnings** flag legal-but-suspicious config (missing default
  agent, untrusted project, a split file shadowed by `settings.yaml`).
- Agent vanished from `list`? Broken YAML — check indentation.
- Provider/model issues surface as an error in the `chat_once` JSON, not a crash.
- **`ask`-gated tools (shell, writes) can't be tested with `chat_once`** — it
  auto-denies. Test those interactively (you'll get the approval prompt).
- Interactive `/settings`, `/model`, `/agent`, `/skills`, `/mcp` reflect/switch config live.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Edited a file, nothing changed | Config loads at build | Restart / use the matching `/` command |
| A setting has no effect | Typo or wrong type: the key is ignored | `ziro config doctor` names the key and line |
| Edited `shell_policy.yaml`, nothing changed | Same folder's `settings.yaml` has a `shell:` section, which wins | Edit the section (doctor warns "shadowed") |
| Enabled shell, still can't run it | Only edited `shell_policy.yaml` | Also allow+ask `shell:run_shell` in `permissions.yaml` |
| Agent gone from the picker | Invalid YAML or `enabled: false` | Fix indentation / `enabled: true` |
| Change to installed Ziro ignored | Edited the wrong layer | Put files under `~/.ziro/agents/<id>/` (see layers) |
| Custom provider not offered | No `<LABEL>_API_KEY`, or reserved/colliding label | Add key to `.env`; rename label |
| `deny`/`ask` seems ignored | Precedence: `dangerous_default_deny` > `deny` > `ask` > `allow` > `default_action` | A higher list is matching first |
| Provider switched but 404s | Model isn't that provider's | Use a matching model, or unset `model` |
| Project `.ziro` permissions/mcp/hooks ignored | Untrusted project layer (F19b) | Trust the folder, or use `~/.ziro`/package layer |
| All plugins gone for one agent | Invalid `plugins` section, or that agent's `settings.yaml` does not parse | `ziro config doctor` |

## For Ziro contributors

The schemas are generated from the config models. After changing any config model,
run `ziro schema --write` and commit `apps/web/public/schemas/v1/`;
`tests/test_config_schemas.py` fails on drift. `v1` is additive-only. When a
loader's failure mode changes, update `ziro/config_doctor/effects.py` too.
