# Permissions, shell, sandbox, files, modes, trust

Goal: the agent may do what the person asked for, and no more. When something is refused, explain
what and why. Change these settings only after the person agreed to that exact change.

## How a tool call is decided

`permissions` is checked in this order. The first match decides.

1. `enabled: false`: everything is allowed. Never use this to fix a problem.
2. The tool matches `dangerous_default_deny` (default `["shell:*"]`) and is not in `allow`: refused.
3. `deny`: refused. No remembered approval can lift it.
4. The person approved it before (for this chat or for good): allowed.
5. `ask`: a person must approve.
6. `allow`: allowed.
7. A tool from an MCP server, with `mcp_default_ask: true`: a person must approve.
8. `default_action` (default `allow`).

Names are `namespace:tool` with `*` as wildcard, for example `fs_write:*` or `*:*delete*`. "Ask" with
nobody there (`ziro -p`, a job, a script) means refused. `remember_default_scope` is what the prompt
offers first: `once`, `thread` or `always`.

```yaml
# ~/.ziro/agents/helper/settings.yaml
meta:
  name: Helper
shell:
  enabled: true
  confine: true
permissions:
  default_action: ask
  allow: ["fs:*", "rag:*", "tasks:*", "memory:*", "clarify:*", "system:*", "shell:run_shell", "shell:read_shell", "shell:kill_shell"]
  ask: ["fs_write:*", "shell:run_shell"]
  deny: ["*:*delete*"]
```

`shell:run_shell` is in `allow` **and** `ask`: `allow` lifts the default refusal, `ask` still asks.

## Rules per shell command

`permissions.commands` looks at what each command does. It needs `shell:run_shell` in `allow` and
**not** in `ask`, because rules only tighten: with `ask`, every command asks whatever a rule says.

| Category | What | Default |
| --- | --- | --- |
| `read` | Known read-only commands (`ls`, `rg`, `git status`) | `allow` |
| `write` | Changes files in the project or scratch folder | `allow` |
| `delete` | Deletes or overwrites files | `ask` |
| `install` | Package managers | `ask` |
| `network` | `curl`, `ssh`, `git push`, `git pull` | `ask` |
| `secrets` | Reads credentials or the environment | `ask` |
| `system` | `sudo`, services, `chmod`, registry | `ask` |
| `outside` | Writes outside the project | `ask` |
| `other` | Everything unknown, scripts and inline code | `sandbox` |

Actions, from loose to strict: `allow`, `sandbox`, `ask_once` (once per chat), `ask`, `deny`. `rules` come
before the categories, and the first matching rule wins. A `match` is a pattern for **one** simple
command. A line such as `npm test && git push` is taken apart and the strictest part decides.

**"Run the tests without asking, never push, ask for the rest":**

```yaml
# ~/.ziro/agents/default/settings.yaml
permissions:
  allow: ["rag:*", "memory:*", "tasks:*", "shell:run_shell", "shell:read_shell", "shell:kill_shell"]
  ask: ["playwright:*", "telegram:*", "fs_write:*"]   # the bundled list without shell:run_shell
  commands:
    enabled: true
    rules:
      - { match: "git push*", action: deny }
      - { match: "git * push*", action: deny }
      - { match: "npm test", action: allow }
      - { match: "npm test *", action: allow }
    categories:
      read: ask
      write: ask
      other: ask
```

- Start from the `allow` and `ask` lists the agent has now (look in the lower layer) and keep every other
  entry, because your list replaces the old one. Take out only `shell:run_shell` from `ask`.
- `read`, `write` and `other` are set to `ask`, because moving `run_shell` out of `ask` would otherwise make
  them looser than before. If the person wants fewer questions, remove `read: ask` first.
- Tell the person that `npm test` runs whatever `package.json` says, so an agent that can edit that file can
  decide what runs. Keep writes on `ask`.
- The bundled `coder` allows the shell without asking (it refuses `git push` through `shell.deny`), so its
  `ask` list is already empty. The rules above would make it stricter.

**When no sandbox can start,** a command with action `sandbox` follows `no_sandbox`: `ask_once` (default,
refused when nobody can answer), `ask`, `allow` (runs on this machine, no question) or `deny`. Do not choose
`allow` to get rid of a question.

Good to know: git commands that can lose work ask by themselves, also without these rules. `auto` mode skips
every question but keeps every `deny`. A mistake anywhere in `commands` stops the agent from loading. The
bundled `researcher` has the rules on. They catch mistakes and most tricks, not a determined attacker.

## Shell

```yaml
# ~/.ziro/agents/coder/settings.yaml
shell:
  timeout_s: 300
  confine: true
  deny: ['/dev/tcp/', '\bnc\b', '\bncat\b', '\bscp\b', '\bsftp\b', '\bgit\s+push\b', '\.ssh/', '\.aws/credentials', '/etc/shadow', '\bterraform\s+apply\b']
```

- `deny` holds regular expressions on the whole command line. They add to a built-in list, but your list
  replaces the one of a lower layer, so repeat its entries. `allow` does the opposite: if it is not empty,
  a command must match it.
- Commands do not see the environment, except the names in `env_passthrough`. To give a command a key, store
  it as a secret and name it in `shell.secrets: [NAME]`. Every command of that agent can then read it, so ask
  the person first.
- `interpreter: bash` is the same everywhere. On Windows it needs Git Bash or WSL (`bash_path` sets it by
  hand). `interpreter: host` uses `cmd.exe` or `/bin/sh`.
- `session: persistent` keeps the folder and variables between calls. `persist_background: true` lets
  background commands survive a restart.

## Sandbox

`shell.mode: sandbox` runs every command in a sandbox, or refuses it. It never falls back to the open machine.

```yaml
# ~/.ziro/agents/coder/settings.yaml
shell:
  mode: sandbox
sandbox:
  network: allowlist
  allowed_domains: [registry.npmjs.org, pypi.org, files.pythonhosted.org]
  deny_read: ["~/Documents"]
```

| System | What is needed |
| --- | --- |
| Linux | Node 22.12 or newer, `npm install -g @anthropic-ai/sandbox-runtime`, and the packages `bubblewrap`, `socat`, `ripgrep` |
| macOS | Node 22.12 or newer and the same npm package |
| Windows | The built-in one (`srt`) does not run. Run Ziro inside WSL, or use a launcher such as Docker |

`ziro config doctor` says what is missing and which version of the npm package was tested. A launcher:

```yaml
# ~/.ziro/agents/builder/settings.yaml
meta:
  name: Builder
shell:
  enabled: true
  mode: sandbox
  sandbox_launcher: "docker run --rm --network none -v {workdir}:/work -w /work {image}"
  sandbox_image: python:3.12-slim
sandbox:
  backend: template
```

With a launcher, the launcher alone decides about network and files; the other `sandbox` keys do not apply.
Limits of the built-in one: files outside `deny_read` can be read, and MCP servers and hooks run outside it.

## Files

`fs.confine: true` keeps the file tools inside the project. `fs.allow_write: false` removes the writing
tools. Secrets, keys, `.git`, `.ziro` and policy files are always refused: no setting removes that floor.
Add your own for all agents:

```yaml
# ~/.ziro/settings.yaml
security:
  fs_deny_paths: ["private/*", "*.sqlite"]
```

These rules cover the file tools. A shell command can still open a file, so use the sandbox or no shell when
the content matters. `fs.respect_gitignore` hides ignored files from search.

## Modes

A mode changes the rules for a while. `/mode` or `--mode` selects one. Presets: `passthrough` (no change),
`readonly` (blocks `mutating_globs`), `confirm` (asks for them), `accept_edits` (file edits without asking),
`auto` (no questions). `deny` rules hold in every mode.

```yaml
# ~/.ziro/agents/helper/settings.yaml
modes:
  enabled: true
  default: normal
  modes:
    - { name: normal, preset: passthrough }
    - { name: look, label: LOOK ONLY, preset: readonly, badge_color: steel }
    - { name: careful, preset: confirm, badge_color: amber }
```

## What an untrusted project can still do

Without trust, a project file loses the sections `permissions`, `mcp`, `hooks`, `plugins`, `sandbox`, `modes`,
`fs`, `webfetch`, `websearch`, `guardrails`, `voice`, `agents_md`, `system_info`, `memory`, `queue`,
`compaction` and `attachments`. From `shell`, `tools`, `subagents` and `meta` only harmless keys stay, and what
stays can only tighten: `shell.enabled: false`, `shell.mode: sandbox`, `shell.confine: true`, lower subagent
limits, more `fs_deny_paths`. Its agents, subagents, skills and flavours never replace the person's own.
The project's `.env`, MCP catalog and model tiers are ignored too.

Trust is stored per folder in `~/.ziro/trusted.json` together with a fingerprint of the content. To trust a
folder, the person starts `ziro` there in a terminal and answers the question. Do not edit that file, and do
not set `ZIRO_TRUST_ALL=1`.
`ZIRO_STRICT_SECURITY=1` goes the other way: Ziro refuses to start an agent with a risky mix, such as a
shell without approval.
