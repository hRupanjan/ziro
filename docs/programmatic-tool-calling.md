# Tools called from code

The agent can write a short Python script that calls its tools, instead of calling them one by one. The script
runs in a separate, closed interpreter. Only its result goes back to the model, so long tool output that the
script filtered never fills the context.

**It is off by default.** You turn it on for each agent.

| | |
| --- | --- |
| Needs | The `code` extra: `pip install "ziro[code]"` |
| Linux | Tested |
| macOS | Meant to work, never tested |
| Windows | Off for now. The setting has no effect there |
| Measured with real models | No. See [What has not been measured](#what-has-not-been-measured) |

## Turn it on

1. Install the extra: `pip install "ziro[code]"`. If it is missing, Ziro tells you once in the chat, with the
   exact command for your installation, and the agent keeps its normal tools.
2. Add this to `~/.ziro/agents/<id>/settings.yaml`:

   ```yaml
   code:
     mode: mixed        # off | mixed | only
     approvals: call    # call | script
     max_calls: 50      # tool calls one script may make, up to 200
   ```

3. Start a new session.

| `mode` | What the agent gets |
| --- | --- |
| `off` | Its tools, as always. Nothing changes |
| `mixed` | Its tools, and `run_code` beside them. It chooses. Start with this one |
| `only` | `run_code`, and direct calls only for what needs you or its own judgement: questions to you, todos, loading tools and skills, subagents |

A subagent does not inherit the setting. Give it its own in `agents/<subagent id>/settings.yaml`.

## When it helps, and when not

It helps when a task needs many calls and most of what they return is not interesting:

- Search, then read every file that matches, and report only some lines of each.
- Fetch ten pages and compare one number.
- Make the same small edit in many files.

It does not help when:

- One call is enough. A script only adds text around it.
- The agent must read each result before it can choose the next step. Then every script holds one call.
- You want to look at each step. A chat with direct calls is easier to follow.

## What you see

In the terminal UI, each script is one line with the number of lines of code. **F2** (or a click on it) opens the
code. Below it is one line for each call, with its result: `ok`, or why it failed. `/stop` ends the script and the
call that is running. No later call starts. What a finished call did stays done.

`ziro -p --json` and `ziro-once` list the calls under `code_calls`. The plain chat (`--no-tui`) shows no tool calls
at all, direct or from code, but its approval questions say "called from code".

## Approvals

Your permissions, modes, hooks and limits apply to **each call** a script makes, exactly as to a direct call.
A denied call does not run, and the script is told why. `approvals` only sets how often you are asked.

| | `call` (default) | `script` |
| --- | --- | --- |
| You are asked | For each tool that needs approval | Once for each script, at the first call that needs approval |
| You see | That call, with its real arguments | All of the code, and the call that raised the question |
| "Allow" covers | That tool, as in any chat | This script. Nothing after it |
| "Deny" means | That call does not run. After three denials the script ends | The script ends |

### What `script` gives up

**You approve the code, not what it will do.** In `write_file(path=p, content=c)`, `p` and `c` can come from a file or
a web page the script read a moment earlier. The question tells you that they may be worked out while it runs, but it
cannot show you the values. Someone who controls that file or page may be able to choose them. Use `call` when the
agent reads things you do not trust.

`script` never covers these. They ask on their own each time:

- destructive git commands
- commands that your [command rules](https://docs.ziro-agent.com/guides/permissions) say must ask
- a call that a hook wants confirmed

It does not loosen `deny` rules or read-only modes either.

`run_code` itself does not ask, because it can do nothing without its calls. To forbid it, name it:

```yaml
permissions:
  deny: ["code:*"]
```

When nobody can answer, as with `ziro -p`, a call that would ask is denied, as always.

## What code cannot do

The script has no files, no network, no environment variables and no processes of its own. It reaches the outside
only through the tools the agent has.

| Limit | Value |
| --- | --- |
| Tool calls | 50, or what you set in `max_calls` |
| Computing time | 10 seconds. Waiting for tools does not count |
| Memory | 128 MB |
| Code | 32 KB |
| One tool result | 1 MB. All results of a script: 16 MB |

- **It is a part of Python.** There are no installed packages and only some standard modules. Classes cannot inherit
  from built-in ones, and `yield`, `del`, `async with` and `map` do not work, among others. The model is told, and the
  script is checked before it runs: a wrong function name or argument is an error, and nothing has run.
- **Nothing is kept** between two scripts.
- **Some tools stay direct**: questions to you, a handoff to a person, todos, loading tools and skills, leaving plan
  mode, and starting subagents.
- **Reads run side by side**, at most 8 at once. Writes, shell commands and MCP tools run one at a time, in order.

### Secrets

Ziro takes known secrets out of a result **before** the script gets it, so a script cannot pass on a key it read. But
it only finds a secret in the form it knows. **A secret in another encoding, such as base64, reaches the script**, and
the script can decode it. The same text also reaches the model with a direct call. Keep files with secrets out of reach
with [`security.fs_deny_paths`](https://docs.ziro-agent.com/guides/shell-and-files).

## What has not been measured

- **No real model has used this yet.** All tests use a scripted model. We do not know if tasks succeed as often as
  without it, how many tokens it saves, or how much time.
- `only` is the least tried. The model sees the signatures of its tools there, not their full descriptions.
- macOS has not been tested at all.

The comparison is ready to run, but it costs money: `--ak code=off|mixed|only` in
[`evals/harbor`](../evals/harbor/README.md) and `./scripts/eval-smoke.sh harness --code mixed`. The default changes
only if success does not drop and billed tokens fall by at least 15% on at least three models.

## For contributors

- Design: [spec](superpowers/specs/2026-12-25-programmatic-tool-calling-design.md), and the
  [trial of the interpreter](superpowers/research/2026-12-25-code-runtime-spike.md).
- Engine: `packages/ziro-core/src/ziro/code/`. A script's call goes through the same `judge` and `execute` as a direct
  one (`ziro/graph/tool_call.py`).
- A running script writes `code_start`, `code_call_start` and `code_call_end` to LangGraph's `custom` stream. The
  finished calls are on the result message, under `ziro_code_calls`.
- Set up a checkout with `uv sync --all-packages --extra code`. Real TUI runs against a scripted model are in
  `tests/e2e/hermetic/test_g7_code.py`.
