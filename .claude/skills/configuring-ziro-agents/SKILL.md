---
name: configuring-ziro-agents
description: Use when creating or changing anything in Ziro's settings, such as an agent, subagent or flavour, its model, provider, tools, permissions, shell command rules, sandbox, guardrails, MCP servers, secrets, hooks, plugins, memory, voice or limits, or when building an agent in Python with create_agent. Works for an installed Ziro, a source checkout and the SDK. Read the whole SKILL.md first, in Ziro with load_skill_ref(skill_name="configuring-ziro-agents", filename="SKILL.md").
---

# Configuring Ziro agents

In Ziro, `search_skills` returns only pieces of a skill. Read this file and the one
or two companion files you need in full with
`load_skill_ref(skill_name="configuring-ziro-agents", filename="<file>")`.

| File | Open it for |
| --- | --- |
| `agents.md` | A new agent, persona, subagent, flavour, theme or default agent |
| `permissions.md` | Approvals, command rules, shell, sandbox, file access, modes, trust |
| `models-and-mcp.md` | Models, providers, keys and secrets, MCP servers |
| `hooks-and-plugins.md` | Hooks, plugins, skills |
| `sections-1.md` | Every field and default of `meta`, `persona`, `tools`, `permissions`, `shell`, `sandbox`, `fs`, `modes`, `subagents`, `mcp`, `hooks`, `plugins` |
| `sections-2.md` | The same for `guardrails`, `memory`, `compaction`, `agents_md`, web, voice, the small sections and the layer files |
| `commands-and-env.md` | Every command, slash command and environment variable |
| `python-sdk.md` | `create_agent`, `AgentSpec`, your own tools and stores |

## Where settings live

Ziro reads the same folder layout from three layers. The first one that sets a
value wins.

1. **Project**: `<project>/.ziro/`. For everyone working in that folder.
2. **User**: `~/.ziro/` (`ZIRO_HOME` or `--home` names another one). For this person, in every project.
3. **Bundled**: inside the installed package. Never edit it: an upgrade replaces it.

| Path in a layer | Holds |
| --- | --- |
| `agents/<id>/settings.yaml` | One agent: up to 24 optional sections |
| `agents/registry.yaml` | `default: <id>`, the agent used when none is named |
| `.subagents/<id>.agent.md` | One subagent (beside `agents/`, not inside it) |
| `flavours/<name>/flavour.yaml` | A named set of agents and overrides |
| `skills/<id>/SKILL.md` | A skill |
| `settings.yaml` | What all agents share: `mcp`, `data`, `resources`, `security`, `skills` |
| `models.yaml` | Model tiers and capabilities |

**Merging.** Sections merge key by key across layers, so a file that holds only the
key you change is correct and best. **Lists are replaced, not joined**: to add one
entry, write the full list. The exception is `security.fs_deny_paths`, where every
layer adds.

**Older files.** Split files such as `permissions.yaml` or `shell_policy.yaml` in an
agent folder still load. In one layer, a section in `settings.yaml` beats its split
file. `ziro migrate-config` folds them together. Do not write new split files.

## Trust

A project folder may come from someone else, so Ziro ignores what could widen its
powers until the person trusts it. Untrusted project files cannot change permissions,
MCP, hooks, plugins, sandbox, modes, file access, web access, guardrails, memory,
voice, compaction or the queue, and cannot pick a model for an agent the person already
has. They can only tighten a few things. A new agent defined by the project still works,
on library defaults for those sections.

- Ziro asks once when it starts in a terminal. `ziro init` trusts the project it creates.
- Trust covers the exact content: a later edit of `.ziro/` needs trust again.
- Runs without a terminal never ask and stay untrusted.
- If a project setting "does nothing", check trust first. `ziro config doctor` names the
  ignored parts. Tell the person what trusting would load and let them decide.

## What do you want to change?

| Goal | Where | Fastest way |
| --- | --- | --- |
| New agent | `agents/<id>/settings.yaml` | `ziro agents add <id> --template <agent>` |
| Model of an agent | `meta.model`, `meta.provider` | `ziro agents set-model`, `set-provider`, or `/model` |
| Thinking effort | `meta.reasoning_effort` | `/think`, `--think` |
| Default agent | `agents/registry.yaml` | `ziro agents set-default <id>` |
| Personality, instructions | `persona` | edit |
| Which tools are always there | `tools.core_tools` | edit |
| Remove a tool | `permissions.deny`, or switch its section off | edit |
| Ask before, or never run, a tool | `permissions` | edit |
| Rules per shell command | `permissions.commands` | edit |
| Shell on or off, timeout, folder | `shell` | edit |
| Run commands in a sandbox | `shell.mode`, `sandbox` | edit |
| Which files tools may touch | `fs`, `security.fs_deny_paths` | edit |
| Read-only, plan or auto mode | `modes` | `/mode`, `--mode` |
| API key or token | the secret store | `ziro secrets set NAME`, `/secrets` |
| External tool server | `mcp.servers` in the layer `settings.yaml`, then `mcp.enable` in the agent | edit |
| Subagent | `.subagents/<id>.agent.md`, `subagents` | `ziro agents add-subagent` |
| Prompt injection, private data checks | `guardrails` | edit, `/capability add guardrails-local` |
| Run code at a certain moment | `hooks` | edit |
| Plugins | `plugins` | `ziro plugin`, `/plugins` |
| Memory | `memory` | edit, `/memory` |
| Long chats | `compaction` | edit |
| Project instructions | `agents_md` | write `AGENTS.md` in the project |
| Voice, web, attachments, queue | `voice`, `webfetch`, `websearch`, `attachments`, `queue` | edit |
| Where chats are saved | `data.location` in `~/.ziro/settings.yaml` | edit |
| Theme of the terminal app | `themes/<name>.yaml` | `/theme` |

## The safe order

1. **Look first.** `ziro agents list` shows each agent, its model and the folder its
   settings come from. Read the existing file before you change it.
2. **Pick the layer.** For this person: `~/.ziro`. For the team: the project's `.ziro`.
   If a project file already sets the value, changing the user file has no effect.
3. **Make the smallest change.** Write only the keys that differ. Prefer the command
   from the table: it writes the right file and says when a project overrides it.
4. **Validate.** `ziro config doctor` (add `--project <dir>` for another folder). It
   prints file, line, problem and effect, and changes nothing. Fix every error.
5. **Check that it works.** Start a new session (`ziro --agent <id>`), because a running
   one keeps what it loaded. Look at the thing itself: `/agent`, `/model`, `/mcp`, or
   one harmless call that should be allowed and one that should be refused. The doctor
   does not know whether a model id exists, a key is right or a server starts.
6. **Say what changed**: the file, the old and the new value, and how to undo it.

Example, a complete and valid file that gives the coder a longer shell timeout:

```yaml
# ~/.ziro/agents/coder/settings.yaml
shell:
  timeout_s: 300
```

## If you are an agent running inside Ziro

Your file tools refuse `.ziro/`, `.env*`, keys and policy files on purpose, and
`fs.confine` keeps you inside the project. **Do not work around that**, for example by
writing the file through the shell. Instead:

- run a `ziro agents ...` command, which the person approves like any other command, or
- show the person the full path and the exact text, and ask them to save it.

You never raise your own rights without the person's clear yes.

## Safety rules

1. **No secret in a file or on a command line.** Not in YAML, not in `args`, not in
   `ziro secrets set NAME value`. The person runs `ziro secrets set NAME` and types the
   value at the hidden prompt. Never ask for a key in the chat, and never print one.
2. **Do not widen something to silence an error.** No `enabled: false` on permissions, no
   `default_action: allow`, no `confine: false`, no `no_sandbox: allow`, no
   `inherit_env: true`, no `ZIRO_TRUST_ALL`. A refusal is usually the setting doing its
   job. Say what was refused, what would allow it and the risk, then ask.
3. **Grant the narrowest thing.** One command pattern, one tool, one secret name, one agent.
4. **A subagent is judged by its own permissions and by its parent's.** A tool the parent
   must ask for, or may not use, is taken away from the child. Do not loosen the parent
   to make a child work: give the child read-only tools, or let the parent do that step.
5. **Shell, writing and untrusted text do not belong together** without approval. An agent
   that reads the web or an MCP server can be told by that text to run a command. Set
   `ask` for shell and writes on such an agent.
6. **Command rules and `shell.deny` are a safety net, not a wall.** If something must never
   happen, remove the tool, or use the sandbox and an account without that right.

## Traps that cost the most

- **A mistake is often silent.** An unknown key is ignored. A bad value in `meta`, `persona`,
  `tools` or `mcp` becomes the default. A bad `plugins` or `modes` section turns that feature
  off. A bad value in any other section, and **any** mistake in `permissions.commands`, stops
  the agent from loading. Only the doctor shows all of these.
- **`dangerous_default_deny: ["shell:*"]` wins until `allow` names the tool.** To get shell
  with approval, put `shell:run_shell` in **both** `allow` and `ask`.
- **`ask` beats `allow`**, and command rules only tighten: with `shell:run_shell` in `ask`,
  a command rule that says `allow` still asks.
- **`default_action` defaults to `allow`.** A list of allowed tools alone restricts nothing.
  For a read-only agent also set `fs.allow_write: false` and leave `shell` off.
- **`core_tools` is empty by default** and is not a limit. Other registered tools can still be
  found and loaded, so block with `permissions.deny` or `tools.denylist`.
- **`ask` without a person means no.** `ziro -p`, jobs and scripts refuse what would ask.
- **Provider and model belong together.** Set both when you change the provider, or the model
  id is sent to the wrong service.
- **Write `reasoning_effort: "off"` with quotes.** Bare `off` is `false` in YAML.
- **An MCP server does not see your keys.** Name what it needs under `secrets:`.
- **Nothing is connected by default.** A catalog server needs a match in the agent's
  `mcp.enable`, and an agent without a `plugins` section uses no plugins.
- **Windows:** use forward slashes or single quotes for paths in YAML. `shell.interpreter: bash`
  needs Git Bash or WSL. The built-in sandbox does not run on Windows.
- **The SDK reads none of these files.** See `python-sdk.md`.
