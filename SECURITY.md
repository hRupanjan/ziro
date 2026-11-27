# Security policy

Ziro runs shell commands, edits files, and loads third-party plugins on your
machine, so we treat a break in any of its safety boundaries as a security bug.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Report it privately, either way:

- GitHub: the **Report a vulnerability** button under the
  [Security tab](https://github.com/hRupanjan/ziro/security/advisories/new).
- Email: <hrupanjan@gmail.com>, with `ziro security` in the subject.

Include the Ziro version, your OS, the relevant config
(agent, flavour, `shell.mode`, permission policy), and the smallest set of steps
that reproduces the problem. A proof of concept helps a lot.

You should get an acknowledgement within 3 working days and an assessment within
10. We will keep you updated until a fix ships, and we credit reporters in the
release notes unless you ask us not to. Please give us up to 90 days before
disclosing publicly.

## Supported versions

Fixes land in the latest release on [PyPI](https://pypi.org/project/ziro/).
Older releases are not patched, so upgrade before reporting.

## What counts

A report is in scope when it crosses a boundary Ziro claims to enforce:

- **OS sandbox**: a command run with `shell.mode: sandbox` that writes outside
  the workspace and scratch, reads a credential directory, reaches the network
  without an allowlisted domain, or falls back to the host.
- **Permissions and modes**: a tool call that runs despite a `deny` rule, skips
  an `ask` approval, or acts in `plan` mode before approval. This includes a
  subagent that ends up with wider permissions than its parent.
- **Control plane**: an agent writing to secrets, policy files, `.git`, or
  `.ziro` through the filesystem tools.
- **Plugin trust**: a plugin shell hook or stdio MCP subprocess that runs
  before the user trusts it, or keeps trust after its files change.
- **Web tools**: a `web_fetch` request that gets past the SSRF guard.
- **Secrets**: API keys or tokens written to logs, memory, or thread storage.

## What does not count

- Anything a command can do under `shell.mode: host`, or that a tool does after
  you approved it or set its policy to `allow`. That is the configured
  behaviour.
- A guardrail (injection, PII, content safety) missing a particular input.
  These are best-effort filters, not boundaries. Please file those as normal
  issues.
- Prompt injection that changes what the model says without crossing one of the
  boundaries above.
- Bugs in a third-party plugin, MCP server, model provider, or in `srt` itself.
  Report those upstream. We do want to hear if Ziro configures `srt` in a way
  that weakens it.
