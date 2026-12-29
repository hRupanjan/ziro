# Hooks, plugins, skills

## Hooks

A hook runs a command or a Python function when something happens. It runs with the person's rights, outside
the sandbox, so show them the exact command first.

```yaml
# ~/.ziro/agents/coder/settings.yaml
hooks:
  hooks:
    - name: shell-audit-intent
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.tools.shell_audit:log_intent
    - name: shell-audit-outcome
      event: post_tool
      matcher: "*run_shell"
      python: ziro.tools.shell_audit:log_outcome
    - name: egress-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:egress_guard
    - name: shell-loop-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:shell_loop_guard
    - name: verification-loop-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:verification_loop_guard
    - name: sleep-poll-guard
      event: pre_tool
      matcher: "*run_shell"
      python: ziro.hooks.guards:sleep_poll_guard
    - name: format-after-edit
      event: post_tool
      matcher: "fs_write:*"
      shell: ruff format .
      timeout_s: 30
```

**The list replaces the one below it.** The bundled agents with a shell come with guard hooks, the first six
here. Copy the ones your agent has (look in the lower layer) and add yours, or you switch the guards off.

- Give each hook a `name`, an `event`, and either `python` (`module:function`) or `shell`.
- `matcher` is a pattern on the tool name and counts only for tool events. It is tried on the full name
  (`gh:search`, so `gh:*` works) and on the short name (`search`); either one is enough.
- A `shell` hook gets JSON on stdin. Exit code 0 allows, 2 refuses (stderr is the reason), any other counts as
  a failed hook. With 0 it may print JSON such as `{"verb": "deny", "reason": "..."}`. `{tool}` and
  `{args_json}` in the command are filled in. Set `interpolate: false` if the command has braces of its own.
- A `python` hook gets a `HookContext` and returns nothing (allow) or a dict or `HookDecision` with `verb`
  `allow`, `deny`, `modify` or `interrupt`.
- If the hook itself fails, `on_error` decides: `allow` (default) or `deny`. Use `deny` for a hook that protects
  something.
- `parallel: true` runs it together with the other parallel hooks of that event.

| Event | May answer besides allow |
| --- | --- |
| `pre_tool` | deny, modify, interrupt, context |
| `post_tool` | modify, context |
| `pre_turn` | deny, interrupt, context |
| `post_turn`, `prompt_expansion`, `subagent_stop` | deny, context |
| `post_tool_batch` | deny, interrupt, context |
| `permission_request` | deny, modify |
| `permission_denied`, `message_display` | modify |
| `pre_compact`, `task_created`, `task_completed` | deny |
| `pre_model_switch` | deny, interrupt |
| `session_start`, `subagent_start`, `post_model_switch` | context |
| `pre_model`, `post_model`, `post_compact`, `notification`, `session_end`, `setup`, `stop_failure`, `instructions_loaded` | nothing, they only inform |

"Context" is extra text for the model. Any other answer counts as allow.

## Plugins

A plugin brings skills, subagents, commands, MCP servers and hooks. Ziro reads Claude Code plugins.

```bash
ziro plugin marketplace add team https://github.com/example/plugins
ziro plugin marketplace search review
ziro plugin install team:reviewer        # shows what it wants and asks
ziro plugin list
ziro plugin info team/reviewer
ziro plugin disable team/reviewer
```

The person reads the list of rights and answers. Do not add `--yes` for them. `--safe` installs it with the
dangerous parts (hooks, local servers, permissions) switched off. A changed plugin loses its trust until
`ziro plugin retrust <id>`. Options are set with `ziro plugin config <id> --set KEY=VALUE`, and a secret option is
asked for at a hidden prompt.

Which plugins an agent may use:

```yaml
# ~/.ziro/agents/coder/settings.yaml
plugins:
  enabled: true
  allow: ["team/*"]
  deny: ["team/experimental"]
```

An agent without a `plugins` section in any layer uses none. `deny` beats `allow`, and an empty `allow` means all
installed ones. `agent_shell` lets the agents of a trusted plugin use the shell: a real grant, so ask first.
`monitor_wake: true` lets a plugin's monitor start a turn by itself. Try a plugin in development with
`ziro --plugin-dir <folder>`, and check it with `ziro plugin validate <folder>`.

## Skills

A skill is `<layer>/skills/<id>/SKILL.md` with `name` and `description` between `---` lines, plus files beside it
or in `references/` and `scripts/`. The agent finds it by the words in it, so describe **when** to use it. Edits
count from the next search on, `/skills` lists them, and `/reload-skills` forces a new look.

```markdown
<!-- ~/.ziro/skills/release-notes/SKILL.md -->
---
name: release-notes
description: Use when writing release notes or a changelog entry for this product.
---

# Release notes

1. Read the merged changes since the last tag.
2. Write one line per change that a user can notice.
```

`disable-model-invocation: true` hides a skill from the model; only the person can start it. A file of a type that
`load_skill_ref` does not read by default is allowed per layer:

```yaml
# ~/.ziro/settings.yaml
skills:
  ref_extensions: [".md", ".txt", ".py", ".sql"]
```

That list replaces the built-in one.
