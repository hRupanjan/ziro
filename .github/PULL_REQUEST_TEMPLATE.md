<!--
Thanks for contributing. Setup and architecture notes: CONTRIBUTING.md.
Security fix? Do not describe the vulnerability here. Follow SECURITY.md first.
-->

## What and why

<!-- What this changes and the problem it solves. Link the issue: "Closes #123". -->

Closes #

## How it works

<!-- The approach, and anything a reviewer should look at first. Skip for a small fix. -->

## How I tested it

<!-- Commands you ran and what you checked by hand. For a bug fix, say whether the new test fails without the fix. -->

## Checklist

- [ ] `uv run pytest` passes locally.
- [ ] `uv run mypy .` is clean.
- [ ] New behaviour or a fixed bug has a test.
- [ ] Docs, README, or `CONTRIBUTING.md` are updated if user-facing behaviour changed.
- [ ] Config models changed: I ran `ziro schema --write` and committed the schemas.
- [ ] TUI changed: I regenerated snapshots on Linux or WSL (`--snapshot-update`) and checked the diffs.
- [ ] User-facing text has no em-dashes.

## Safety impact

<!-- Tick if this changes what an agent may run, write, or reach on the network. These PRs get a closer review. -->

- [ ] Touches permissions, modes, or approvals.
- [ ] Touches the sandbox, shell gate, or filesystem deny paths.
- [ ] Touches plugin trust, hooks, or MCP subprocesses.
- [ ] Touches web tools or the SSRF guard.

If any box above is ticked, explain why the boundary still holds:
