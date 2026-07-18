---
name: configuring-ziro-agents
description: Use when creating or editing a Ziro agent's configuration — its persona, model, provider, tools, permissions, guardrails, MCP servers, shell, memory, modes, or any per-agent `*.yaml` policy file, or setting up a custom LLM provider. For anyone (novice included) who is unsure which file controls what, where the files live, or how to change an agent safely.
---

# Configuring Ziro Agents

## Overview

A **Ziro agent** is a folder of small YAML files — one file per concern. You
configure an agent by editing those files (or letting a CLI/wizard edit them for
you). There is no single giant config; each capability (model, tools, guardrails,
shell, …) has its own file, and **a missing file just means "use the built-in
defaults."** So the safest change is the smallest one: touch only the file that
owns the thing you want to change.

This skill tells a novice **which file to edit, what to put in it, and how to
check it worked** — without needing to read the source.

## Where agents live

Each agent is a folder:

```
packages/ziro-core/src/ziro/agents/<agent_id>/
```

Shipped agents: `default` (the Generalist), `life_coach`, `researcher`,
`researcher_docker`. `registry.yaml` (in the `agents/` folder) records the
default agent.

> **Note on paths:** older docs say `app/agents/<id>/`. That's a historical
> import alias — the real files are under `packages/ziro-core/src/ziro/agents/`.
> Always edit the files at that real path.

Global (per-user, not per-agent) settings live in your home dir:
- `~/.ziro/.env` — API keys, default model, database URL (managed by `ziro setup`)
- `~/.ziro/custom_providers.json` — custom LLM endpoints (see recipe below)

## Golden rules (read before editing)

1. **One concern, one file.** Want a different model? Edit only `meta.yaml`.
   Want to allow a tool? Edit only `permissions.yaml`. Don't touch unrelated files.
2. **Missing file = defaults.** If an agent has no `shell_policy.yaml`, shell is
   simply off. To turn a feature *off*, you can often just delete its file (or
   set `enabled: false`); to turn it *on*, add/enable the file.
3. **Prefer the CLI when one exists.** `manage_agents` and the `ziro setup` wizard
   write these files correctly for you — use them for create/model/enable/default.
4. **Restart to apply.** Config is read when the agent builds. After editing a
   file, restart the session (or use the matching in-session `/` command, which
   rebuilds). Editing a file mid-turn does nothing until rebuild.
5. **Keep it valid YAML.** Two-space indent, no tabs. A malformed *security* file
   (permissions/guardrails/plugin) fails **closed** (locks things down) — good for
   safety, confusing if unexpected. Validate after editing (see Verify below).
6. **Back up before a big edit:** `cp meta.yaml meta.yaml.bak`.

## Which file do I edit? (novice lookup)

| I want to… | Edit this file | Key knobs |
|---|---|---|
| Change the agent's personality / instructions | `agent_config.yaml` | `intro`, `system_prompt`, `soul_prompt`, `fallback_messages` |
| Change the model, provider, or on/off state | `meta.yaml` | `model`, `provider`, `enabled`, `retry` |
| Choose which tools are always available | `tool_policy.yaml` | `core_tools`, `max_active`, `denylist` |
| Allow / block / ask-before a tool | `permissions.yaml` | `allow`, `deny`, `ask`, `default_action` |
| Turn on web page fetching | `webfetch_policy.yaml` | `enabled` |
| Turn on running shell commands | `shell_policy.yaml` **+** `permissions.yaml` | `enabled`, `mode`; allow `shell:run_shell` |
| Let the agent write/edit files | `fs_policy.yaml` **+** `permissions.yaml` | `allow_write`; ask on `fs_write:*` |
| Connect an external MCP server | `mcp_servers.yaml` | `servers:` (transport, command/url, `enabled`) |
| Filter unsafe input/output (guardrails) | `guardrails_policy.yaml` | `backends`, `input_rules`, `output_rules` |
| Control long-conversation compression | `compaction_policy.yaml` | `enabled`, `trigger_pct`, `keep_recent_min` |
| Let the agent spawn subagents | `subagent_policy.yaml` | `enabled`, `allowed_children`, `max_depth` |
| Add operating modes (plan / auto / ask) | `modes_policy.yaml` | `default`, `modes:` (preset, `plan_gate`) |
| Attach images | `attachment_policy.yaml` | `enabled`, `max_image_bytes` |
| Enable voice (speech in/out) | `voice_policy.yaml` | `enabled`, `tts_backend`, `tts_model` |
| Enable background job queue | `queue_policy.yaml` | worker `enabled` |
| Human handoff / ask-a-question tools | `handoff_policy.yaml` / `clarify_policy.yaml` | `enabled` |
| How facts are remembered | `memory_policy.yaml` | extraction / reflection knobs |
| Which plugins this agent may use | `plugin_config.yaml` | `enabled`, `allow`, `deny` |
| Lifecycle hooks (audit, guards) | `hooks.yaml` | `hooks:` (event, matcher, callable) |

**Full annotated reference for every file** (each field, valid values, and a
copy-paste example): see `config-files-reference.md` in this skill folder. Read
it before hand-editing a file you're unsure about.

## Top recipes (step by step)

### Create a new agent
```bash
# Scaffolds packages/ziro-core/src/ziro/agents/my-agent/ seeded from `default`
python -m app.cli.manage_agents add my-agent --name "My Agent"
```
Then edit `agent_config.yaml` (persona) and any policy files you want to change.
Verify: `python -m app.cli.manage_agents list`.

### Change an agent's model
```bash
python -m app.cli.manage_agents set-model my-agent google/gemini-2.5-flash
# or set-model my-agent none   → fall back to the env default model
```
Or hand-edit `meta.yaml` → `model:`. Omit / `null` = use the global default.
**A model id must match its provider's own naming**, because provider + model are
a coupled pair:
- `openrouter` → vendor-prefixed, e.g. `anthropic/claude-sonnet-4-5`, `google/gemini-2.5-flash`
- `anthropic`  → the bare Anthropic id, e.g. `claude-sonnet-4-5`
- `openai`     → the bare OpenAI id, e.g. `gpt-5`
- custom label → whatever your endpoint's `/models` returns

> `set-model` only changes `model` — it does **not** touch `provider`. If you're
> also switching providers, hand-edit `provider:` in `meta.yaml` too (next recipe).

### Switch an agent to a different provider
In `meta.yaml`, set `provider:` to a registered provider (`openrouter`,
`anthropic`, `openai`, or a custom label), **and** set `model:` to an id that
provider serves (see the naming rules above), or leave `model` unset to use the
provider's default. Make sure that provider's API key is in `~/.ziro/.env`
(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, …). Full Anthropic example:
```yaml
# meta.yaml
provider: anthropic
model: claude-sonnet-4-5      # bare Anthropic id, NOT anthropic/claude-...
```

### Add a custom LLM provider (any OpenAI-/Anthropic-compatible endpoint)
Easiest: run `ziro setup` and choose **"add a custom provider"** — the wizard
writes the file and key for you. To do it by hand, create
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
Then add the key to `~/.ziro/.env`: `MYLAB_API_KEY=sk-...`. Now `mylab` is a
first-class provider — set `provider: mylab` in an agent's `meta.yaml`.
- `style`: `openai` or `anthropic` — which wire format your endpoint speaks.
- The label can't be `openrouter` / `anthropic` / `openai` (reserved).
- A missing/broken file is ignored, never crashes the app.

### Turn on web fetching
In `webfetch_policy.yaml` set `enabled: true`. That's it — the `web_fetch` tool
becomes discoverable. (SSRF protection stays on by default.)

### Turn on shell — SAFELY (two files)
Shell is powerful and off by default. Enabling it takes two edits **on purpose**:
1. `shell_policy.yaml` → `enabled: true` (use `mode: host` unless you have Docker
   set up for `mode: sandbox`).
2. `permissions.yaml` → keep `shell:*` under `dangerous_default_deny`, then
   **allow** and **ask** the specific tool:
   ```yaml
   ask:
     - "shell:run_shell"     # human approves EVERY command (recommended)
   allow:
     - "shell:run_shell"     # lifts the default-deny (still gated by `ask`)
   ```
Copy the shipped `researcher` agent's two files as a known-good template. For
extra isolation use `mode: sandbox` (needs Docker; see the reference file).

> `run_shell` is a **deferred** tool — the agent discovers it via `search_tools`
> then `load_tools` before the first use, so give it a task that actually needs a
> command. And you can only see the per-call approval prompt in an **interactive**
> session: `chat_once` (headless) auto-denies every `ask`, so it can't test this.

### Add an MCP server
Add an entry under `servers:` in `mcp_servers.yaml`, then restart:
```yaml
servers:
  filesystem:
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
    enabled: true
```
Env vars like `${TAVILY_API_KEY}` interpolate from `~/.ziro/.env`. Transports:
`stdio`, `sse`, `streamable_http`, `websocket` (+ OAuth). In-session: `/mcp`.

### Make an agent the default
```bash
python -m app.cli.manage_agents set-default my-agent
```

### Enable / disable an agent
```bash
python -m app.cli.manage_agents enable  my-agent
python -m app.cli.manage_agents disable my-agent
```
Or `meta.yaml` → `enabled: true|false`. A disabled agent is hidden from pickers.

## Verify your change worked

```bash
python -m app.cli.manage_agents list                     # agents + on/off + model
python -m app.cli.chat_once --user test --agent my-agent --message "hi"   # one real turn, JSON out
```
- If the agent vanished from `list`, you likely broke its YAML — check indentation.
- For provider/model changes, a bad key or unreachable endpoint shows as an
  error in the `chat_once` JSON, not a crash.
- **`ask`-gated tools (shell, writes) can't be tested with `chat_once`** — it
  auto-denies every approval. Test those in an interactive session, where you'll
  get the approval prompt per call.
- In an interactive session, `/settings`, `/model`, `/agent`, `/skills`, `/mcp`
  reflect and switch config live.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Edited a file, nothing changed | Config only loads at build | Restart the session (or use the matching `/` command) |
| Enabled shell, agent still can't run it | Only edited `shell_policy.yaml` | Also allow+ask `shell:run_shell` in `permissions.yaml` |
| Agent disappeared from the picker | Invalid YAML or `enabled: false` | Fix indentation / set `enabled: true` |
| Custom provider not offered | No `<LABEL>_API_KEY`, or label reserved/collides | Add the key to `.env`; rename the label |
| Editing files under `app/agents/…` does nothing | That path is an alias | Edit `packages/ziro-core/src/ziro/agents/<id>/` |
| Tool `deny`/`ask` seems ignored | Precedence: `deny` > `ask` > `allow` > `default_action` | Check a higher-precedence list isn't matching first |
| Provider switched but 404s | Model doesn't belong to that provider | Pick a compatible model, or unset `model` |
```
