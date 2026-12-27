# Command rules

**Status:** built. **Code:** `ziro/permissions/commands.py`. **Config:** `permissions.commands`.

## Why

`researcher` runs shell commands with no approval, and it reads web pages. Routine commands should not wait for a
person; a command that deletes, installs, connects out, reads secrets, or changes the system should. The rules are fixed
code, not a model: text on a web page can talk a model round.

## Config

Any agent, any layer that may set `permissions` (an untrusted project may not), and the SDK's `PermissionPolicy`.

```yaml
permissions:
  commands:
    enabled: true          # default false: nothing changes
    categories:            # unset ones keep the default shown
      read: allow
      write: allow         # inside the project or scratch
      delete: ask
      install: ask
      network: ask
      secrets: ask
      system: ask
      outside: ask         # writes outside the project and scratch
      other: sandbox       # not recognised, inline code, scripts
    no_sandbox: ask_once   # ask_once | ask | allow | deny
    rules:                 # first match wins, before the categories
      - match: "npm run *"
        action: allow
```

| Action | Meaning |
|---|---|
| `allow` | Run |
| `sandbox` | Run this one call in the agent's OS sandbox. Where none can start, `no_sandbox` decides |
| `ask_once` | Ask, then remember for this conversation, for that category or rule only |
| `ask` | Ask every time. No grant skips it |
| `deny` | Refuse |

`no_sandbox` covers only the parts whose action is `sandbox`. `allow` runs them on the host without asking, also when
nobody is there; a delete, install or network command still asks. It does not apply to an agent whose own `shell.mode` is
`sandbox`: that one never runs on the host. `allow` counts as an unguarded shell for R1 where no sandbox can start.

## How it decides

- The line is split into simple commands (`;`, `&&`, pipes, `$(...)`, backticks, redirects, wrappers, `bash -c`, `find
  -exec`, script files), read once as POSIX and once as Windows. The strictest part decides.
- A rule matches one simple command. Its redirects and substitutions are still judged.
- Inline code and scripts are `other`; a text scan raises them to `network`, `delete` and so on.
- Every path word and redirect, read or written, goes through one check (`_Judge.look`): network share, `/dev/tcp`, raw
  device, secret. It never touches a network path (that alone connects to the host) and reads only regular files up to
  256 KB. A glob is looked up in the folder.
- Names in `security.fs_deny_paths` count as `secrets`. Ziro's own policy files do not.
- Not asked about: `chmod +x` in the project, `kill` of the shell's own job, a delete inside the scratch folder and a
  write to the system temp folder (both named in full), names only from `docker compose` and `Get-Variable`.
- What cannot be parsed is `other`, or a sensitive category it mentions.

## What holds

- Rules only tighten: a policy `ask` or `deny`, and the git overlay, still apply.
- One function (`command_verdict`) serves the tool node, plugin shell blocks and plugin monitors. A subagent is judged by
  its own rules and those of every agent above it.
- `auto` mode skips the asks and keeps `deny`, `no_sandbox: deny` included.
- With nobody to ask, `ask` and `ask_once` are refused, the message says so, and the turn goes on.
- An approval is used only while the command still means what was approved (a script may be rewritten in between): the
  approval carries a hash of the scripts that were read.

## What it does not do

It is a backstop, not a boundary. It cannot see into a module a script imports, a Makefile or `package.json` script, a
program it does not know, code built at run time, a script over 256 KB, or the files a recursive search opens. It reads
each call alone: in a persistent bash session a function, alias or `PATH` set by an approved `other` command stays, and a
later `ls` may run it. For a boundary use `shell.mode: sandbox`.
