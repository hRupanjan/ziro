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

A Ziro agent is a **folder of small YAML files, one file per concern.** There is
no monolith. A missing file simply means "use built-in defaults," so the safest
change is the smallest: edit only the file that owns the thing you're changing.

Those files are looked up **most-specific-first across three roots**, first hit wins:

```
1. <project>/.ziro/agents/<id>/<file>      ← this repo/workspace (project override)
2. ~/.ziro/agents/<id>/<file>              ← per-user (your machine)
3. <bundled package>/ziro/agents/<id>/<file>   ← shipped defaults
```
(each root also has a bare `<root>/<file>` fallback shared by all agents).

**→ Where you write depends on the deployment:**

| Your setup | Edit / create files under |
|---|---|
| **Source checkout** of this repo (developing Ziro itself) | `packages/ziro-core/src/ziro/agents/<id>/` |
| **Installed** Ziro (`pip`/`pipx`), configuring for yourself | `~/.ziro/agents/<id>/` |
| Per-project override (any setup) | `<project>/.ziro/agents/<id>/` |

You never have to edit the installed package. To add or override an agent on an
installed Ziro, create `~/.ziro/agents/<my-agent>/` and drop files in it — they
shadow the bundled ones by the layer rule above. **Security note:** a *dangerous*
file (`permissions.yaml`, `mcp_servers.yaml`, `hooks.yaml`, `plugin_config.yaml`)
is ignored from an **untrusted** project `.ziro/` layer, so an untrusted project
can't widen permissions or spawn shell/stdio-MCP. See `authoring-agents.md`.

### Commands differ by setup
The `python -m app.cli.*` / `python -m app.main` forms below work only in a
**source checkout**. On an **installed** Ziro (pipx/pip) use the console scripts:

| Action | Source checkout | Installed Ziro |
|---|---|---|
| Manage agents | `python -m app.cli.manage_agents <cmd>` | `ziro agents <cmd>` (or `manage-agents <cmd>`) |
| Single-shot turn | `python -m app.cli.chat_once …` | `ziro-once …` |
| Launch chat | `python -m app.main --user … [--agent …]` | `ziro --user … [--agent …]` |
| Wizard / plugins | `python -m app.main setup` / `… plugin …` | `ziro setup` / `ziro plugin …` |

Below, recipes use the source-checkout spelling; translate via this table for an
installed Ziro. (Agent management by hand — editing `~/.ziro/agents/…` — always
works regardless of which CLI is present.)

## Golden rules

1. **One concern, one file.** New model → only `meta.yaml`. Allow a tool → only
   `permissions.yaml`. Don't touch unrelated files.
2. **Missing file = defaults.** Delete/`enabled: false` to turn a feature off;
   add/enable its file to turn it on.
3. **Prefer the CLI/wizard when one exists** — they write valid files:
   `manage_agents` (create/model/enable/default/subagent) and `ziro setup`
   (keys, model, provider, custom provider, theme).
4. **Restart to apply.** Config loads at build time. After editing, restart the
   session — or use the matching `/` command (`/agent`, `/model`, `/settings`),
   which rebuilds. Editing mid-turn does nothing until rebuild.
5. **Valid YAML only** — two-space indent, no tabs. A malformed **security** file
   (permissions/guardrails/plugin) fails **closed** (locks down) by design.
6. **Back up before a big edit:** `cp meta.yaml meta.yaml.bak`.

## Which file do I edit? (lookup)

| I want to… | File | Key knobs |
|---|---|---|
| Change personality / instructions | `agent_config.yaml` | `intro`, `system_prompt`, `soul_prompt`, `fallback_messages` |
| Change model / provider / on-off | `meta.yaml` | `model`, `provider`, `enabled`, `retry` |
| Choose always-available tools | `tool_policy.yaml` | `core_tools`, `max_active`, `denylist`, tool-round budgets |
| Allow / block / ask-before a tool | `permissions.yaml` | `allow`, `deny`, `ask`, `default_action` |
| Turn on web fetching | `webfetch_policy.yaml` | `enabled` |
| Web search (native, no API key) | `websearch_policy.yaml` | `enabled`, `provider` (duckduckgo/searxng), `max_results` |
| Turn on shell commands | `shell_policy.yaml` **+** `permissions.yaml` | `enabled`, `mode`; allow+ask `shell:run_shell` |
| Let it write/edit files | `fs_policy.yaml` **+** `permissions.yaml` | `allow_write`; ask on `fs_write:*` |
| Connect an external MCP server | `mcp_servers.yaml` | `servers:` (transport, command/url, `enabled`) |
| Input/output safety filters | `guardrails_policy.yaml` | `backends`, `input_rules`, `output_rules` |
| Long-conversation compression | `compaction_policy.yaml` | `enabled`, `trigger_pct`, `keep_recent_min` |
| Let it spawn subagents | `subagent_policy.yaml` | `enabled`, `allowed_children`, `max_depth` |
| Run subagents in the background | `subagent_policy.yaml` | `background`, `timeout_s`, `max_background`, `notify_on_completion`, `auto_reinvoke` |
| Keep background shells across restarts | `shell_policy.yaml` | `persist_background`, `bg_shell_ttl_hours` |
| Operating modes w/ per-mode permissions | `modes_policy.yaml` | `default`, `mutating_globs`, `modes:` (preset + per-mode `deny`/`ask`/`allow`, `plan_gate`) |
| Attach images | `attachment_policy.yaml` | `enabled`, `max_image_bytes` |
| Voice (speech in/out) | `voice_policy.yaml` | `enabled`, `tts_backend`, `tts_model` |
| Background job queue | `queue_policy.yaml` | worker `enabled` |
| Handoff / clarifying-question tools | `handoff_policy.yaml` / `clarify_policy.yaml` | `enabled` |
| How facts are remembered | `memory_policy.yaml` | extraction / reflection; project-memory |
| Which plugins this agent may use | `plugin_config.yaml` | `enabled`, `allow`, `deny` |
| Lifecycle hooks (audit, guards) | `hooks.yaml` | `hooks:` (event, matcher, callable) |

Full schema for each → `config-files-reference.md`.

## Recipes

### Create a new agent (CLI, fastest)
```bash
python -m app.cli.manage_agents add my-agent --name "My Agent"
# scaffolds a full agent folder seeded from `default`; then edit what you want
```
On an installed Ziro without that CLI, create the folder by hand — see
"Build a full agent from scratch" in `authoring-agents.md`.

### Write / change the persona
Edit `agent_config.yaml`. Four fields, each with a distinct job — see the
**"Writing a persona"** section of `authoring-agents.md` for what each does, how
they compose, and a full annotated template. Minimal:
```yaml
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
python -m app.cli.manage_agents set-model my-agent <model|none>   # model only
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
`~/.ziro/custom_providers.json`:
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
1. `shell_policy.yaml` → `enabled: true` (use `mode: host` unless Docker is set
   up for `mode: sandbox`).
2. `permissions.yaml` → keep `shell:*` under `dangerous_default_deny`, then:
   ```yaml
   ask:   ["shell:run_shell"]     # human approves EVERY command (recommended)
   allow: ["shell:run_shell"]     # lifts the default-deny (still ask-gated)
   ```
Copy the shipped `researcher` agent's two files as a known-good template.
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

### Add an MCP server
Add under `servers:` in `mcp_servers.yaml`, restart:
```yaml
servers:
  filesystem:
    transport: stdio        # stdio | sse | streamable_http | websocket
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
    enabled: true
```
`${VAR}` interpolates from `~/.ziro/.env`. Live control: `/mcp` / Ctrl+O.

### Add a subagent, a flavour, or configure Ziro from code
These are larger — full instructions in `authoring-agents.md`:
- **Subagent** (`manage_agents add-subagent …` → a single `*.agent.md` file).
- **Flavour** (a `flavours/<name>/` folder that scopes agents + overlays policy).
- **Code-first** (`create_agent(...)` / `AgentSpec` — build an agent in Python
  with no YAML at all).

### Make default / enable / disable an agent
```bash
python -m app.cli.manage_agents set-default my-agent
python -m app.cli.manage_agents enable|disable my-agent
```

## Verify your change worked

```bash
python -m app.cli.manage_agents list                 # agents + on/off + model
python -m app.cli.chat_once --user test --agent my-agent --message "hi"   # one real turn (JSON)
```
- Agent vanished from `list`? Broken YAML — check indentation.
- Provider/model issues surface as an error in the `chat_once` JSON, not a crash.
- **`ask`-gated tools (shell, writes) can't be tested with `chat_once`** — it
  auto-denies. Test those interactively (you'll get the approval prompt).
- Interactive `/settings`, `/model`, `/agent`, `/skills`, `/mcp` reflect/switch config live.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Edited a file, nothing changed | Config loads at build | Restart / use the matching `/` command |
| Enabled shell, still can't run it | Only edited `shell_policy.yaml` | Also allow+ask `shell:run_shell` in `permissions.yaml` |
| Agent gone from the picker | Invalid YAML or `enabled: false` | Fix indentation / `enabled: true` |
| Change to installed Ziro ignored | Edited the wrong layer | Put files under `~/.ziro/agents/<id>/` (see layers) |
| Custom provider not offered | No `<LABEL>_API_KEY`, or reserved/colliding label | Add key to `.env`; rename label |
| `deny`/`ask` seems ignored | Precedence: `dangerous_default_deny` > `deny` > `ask` > `allow` > `default_action` | A higher list is matching first |
| Provider switched but 404s | Model isn't that provider's | Use a matching model, or unset `model` |
| Project `.ziro` permissions/mcp/hooks ignored | Untrusted project layer (F19b) | Trust the folder, or use `~/.ziro`/package layer |
