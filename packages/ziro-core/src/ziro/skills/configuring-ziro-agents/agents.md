# Agents, subagents, flavours, themes

## Make an agent

An agent is one file, `<layer>/agents/<id>/settings.yaml`. The folder name is the id.

```bash
ziro agents add notes --name "Notes" --description "Keeps meeting notes" --template default
ziro agents list
ziro --agent notes
```

`add` writes to `~/.ziro/agents/<id>/`. It copies the settings of the template (the default
agent if you name none), **including its permissions, hooks and persona**, so read the result.
`--no-copy` creates a file with only `meta`. An agent without a section gets that section's
defaults from `sections-1.md` and `sections-2.md`, not the settings of the `default` agent.

For an agent with tight rights, write the file yourself. Every line is then on purpose. This one
reads and reports. It cannot change a file, run a command, use the web or start a subagent:

```yaml
# ~/.ziro/agents/code_reviewer/settings.yaml
meta:
  name: Code Reviewer
  description: Reads code and reports problems. Changes nothing.
  provider: openrouter
  model: google/gemini-3.5-flash
persona:
  intro: You are Code Reviewer, a careful reader of code.
  soul_prompt: Skeptical, precise and brief. Praises only what earned it.
  system_prompt: |
    Review the change or the files you are given.
    1. Read the uncommitted changes with git_diff, then the code around them.
    2. Report only problems you can show: file, line, what goes wrong and when.
    3. Order them by damage. Say plainly when you found nothing.
    You cannot edit files or run commands. If a check needs that, say which one.
tools:
  core_tools:
    - fs:read_file
    - fs:grep
    - fs:glob_files
    - fs:git_diff
    - rag:search_skills
    - rag:load_skill_ref
fs:
  allow_write: false
shell:
  enabled: false
subagents:
  enabled: false
webfetch:
  enabled: false
websearch:
  enabled: false
permissions:
  deny: ["fs_write:*", "shell:*"]
```

Two locks on purpose: `fs.allow_write: false` and `shell.enabled: false` remove the tools, and
`deny` still holds if someone later switches them on. An MCP server or plugin added later can
bring tools that write, so give this agent none.

To change a **bundled** agent, create a file with the same id that holds only the difference.
`ziro agents remove <id>` deletes your file and the bundled agent is back. To hide one:
`ziro agents disable <id>`.

Bundled agents: `default`, `coder`, `researcher`, `analyst`, `architect`, `product_manager`,
`writer`. (`solver` and `tester` only hold settings for the subagents of the same name.)

## Write a persona

- `intro`: one sentence, who the agent is.
- `soul_prompt`: character and tone, a few sentences.
- `system_prompt`: the job. Steps, rules, what to return, what to do when stuck.
- `fallback_messages`: replies used when the model returns nothing.

Name a tool only if the agent has it. Do not write a permission as an instruction ("never
push"): put it in `permissions`, and mention it so the agent does not keep trying.

## Built-in tools

| Tools | Exist when |
| --- | --- |
| `fs:read_file`, `fs:grep`, `fs:glob_files`, `fs:git_diff` | `fs.enabled` |
| `fs_write:write_file`, `fs_write:edit_file` | `fs.enabled` and `fs.allow_write` |
| `shell:run_shell`, `shell:read_shell`, `shell:kill_shell` | `shell.enabled` |
| `rag:search_skills`, `rag:load_skill_ref`, `rag:search_rag` | always (`search_rag` after documents were indexed) |
| `memory:save_memory`, `search_memory`, `read_memory`, `forget_memory`, `load_project_memory` | `memory.enabled` |
| `tasks:write_todos`, `tasks:update_todo` | always |
| `subagent:spawn_subagent`, `dispatch_subagents`, `read_subagent`, `kill_subagent`, `get_subagent_transcript` | `subagents.enabled` |
| `webfetch:web_fetch`, `websearch:web_search` | that section is enabled |
| `clarify:ask_user_question`, `handoff:request_handoff`, `system:system_info` | that section is enabled |

The full name (`namespace:tool`) is what `tools`, `permissions`, `modes` and hooks use. Tools
of an MCP server are `<server id>:<tool>`. Tools in `tools.core_tools` are offered on every
turn. The agent finds the others with `search_tools` and loads them with `load_tools`.

## Subagents

A subagent is a helper that an agent starts for one task. It has its own context and sees only
the task text. It is one file, `<layer>/.subagents/<id>.agent.md`: settings between the `---`
lines, then the instructions.

```markdown
<!-- ~/.ziro/.subagents/log_reader.agent.md -->
---
name: Log Reader
description: Reads long log files and returns the first real error with its context. Use for any log over a few hundred lines.
model: ${FAST_EXECUTION_MODEL}
tools:
  - fs:read_file
  - fs:grep
  - fs:glob_files
skills: []
soul: |
  Patient and literal. Quotes lines instead of describing them.
hard_tool_round_budget: 20
---
You are Log Reader. You work alone: everything you need is in the task.

- Find the first error that is not a consequence of an earlier one.
- Quote it with its file, line number and the lines around it.
- End with a line that starts with `HANDOFF:` and holds the answer for the parent.
```

(Leave out the comment line in the real file: `---` must be the first line.)

| Key | Meaning |
| --- | --- |
| `name`, `description`, `enabled` | The parent chooses by `description`, so say when to use it |
| `model`, `provider`, `reasoning_effort` | Prefer a tier such as `${EXECUTION_MODEL}`. The doctor warns about a fixed model id |
| `requires` | What the model must have: `vision`, `reasoning`, `long_context` |
| `tools`, `namespaces` | Exact names or `ns:*`, and whole namespaces. Without both keys: the parent's tools. `tools: []`: none. A tool the parent must ask for or is denied is withheld |
| `disallowed_tools` | Names or `ns:*` to take away from the declared or inherited tools |
| `skills` | Limit the skills it can find. Empty or absent: all |
| `soul`, `fallback_messages` | As in `persona` |
| `permissionMode` | `default`, `plan`, `acceptEdits`, `auto`, `dontAsk` and others. Never wider than the parent's mode |
| `hooks` | Hooks in the Claude Code form, only for this child |
| `response_format` | A JSON Schema the result must match |
| `omit_agents_md` | `true`: the child does not get the project instructions |
| `search_k`, `max_active`, `denylist`, `soft_tool_round_budget`, `hard_tool_round_budget` | As in `tools` |

`ziro agents add-subagent <id> --description "..." --tools fs:read_file,fs:grep` writes a start
version to `~/.ziro/.subagents/`. Bundled: `scout`, `fact_checker`, `reflector`, `summarizer`,
`planner`, `solver`, `tester`, `reviewer`, `doc_writer`.

If `agents/<id>/settings.yaml` exists for the same id, its other sections (such as `permissions`
or `shell`) apply to the subagent. That is how `solver` gets its shell.

**Rights.** The child follows its own permissions **and** a ceiling from the parent: a tool that
changes something, and that the parent must ask for or may not use, is not given to the child.
`subagents.inherit_permissions` does nothing, the ceiling always holds. The parent's command rules
apply to the child as well.

**Which helpers a parent may start:**

```yaml
# ~/.ziro/agents/coder/settings.yaml
subagents:
  allowed_children: [scout, tester, reviewer, log_reader]   # the full list, it replaces the old one
  max_parallel: 3
  max_spawns_per_thread: 10
  timeout_s: 600
```

An empty `allowed_children` means every enabled agent and subagent, except itself and `denylist`.
Without `subagent:spawn_subagent` and `subagent:dispatch_subagents` in `core_tools`, the parent has
to find the tool first.

## Flavours

A flavour is a named team: which agents are shown, which one starts, and what is different while
it runs. Bundled: `chat`, `development`, `engineering`, `research`, `safe`.

```yaml
# ~/.ziro/flavours/docs/flavour.yaml
name: docs
description: Writing team. A writer and a reviewer, no shell.
default_agent: writer
agents: [writer, code_reviewer]
shared_policies:
  shell_policy.yaml:
    enabled: false
policies:
  writer/websearch_policy.yaml:
    enabled: true
```

Start it with `ziro --flavour docs`, or pick it with `ziro flavour`. The policy keys use the older file names, for
example `shell_policy.yaml` for `shell`, `permissions.yaml` for `permissions` (all names are in
`sections-1.md` and `sections-2.md`). `policies` beats `shared_policies`. A flavour may also set `provider`, `model`,
`reasoning_effort` and `capabilities`. Text in `persona.md` beside it is added to the persona.

## Default agent and theme

```yaml
# ~/.ziro/agents/registry.yaml
default: code_reviewer
```

```yaml
# ~/.ziro/themes/dusk.yaml
name: dusk
label: Dusk
background: "#1E1E28"
surface: "#28283A"
panel: "#303046"
foreground: "#E6E6F0"
primary: "#F0A050"
secondary: "#7890B0"
muted: "#70708A"
error: "#D06060"
```

Choose it with `/theme dusk` or `ziro --theme dusk`. All eight colours are needed.
