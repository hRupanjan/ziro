# Roadmap

What we are building next, in rough order. Each item links to an issue where the
design and discussion live; comment there if it matters to you.

Nothing here is a promise or a date. Plans change as we learn, and this page is
updated when they do. For what has already shipped, see the
[releases](https://github.com/hRupanjan/ziro/releases).

## Now

- **Cross-OS sandbox.** Run every shell command, background shell and plugin
  monitor behind an OS sandbox: writes confined to the workspace, credential
  directories unreadable, network off unless allowlisted. The `srt` backend for
  Linux and macOS is in review; native backends follow.
  [#202](https://github.com/hRupanjan/ziro/issues/202)
- **Steer a running turn.** Correct the agent mid-turn with `/steer` instead of
  waiting for it to finish, on top of a reworked message queue.
  [#197](https://github.com/hRupanjan/ziro/issues/197)

## Next

- **Secrets out of the agent's reach.** API keys and tokens set through a
  dialog or the CLI, stored encrypted outside any file the agent can read, and
  used by Ziro on the agent's behalf.
  [#196](https://github.com/hRupanjan/ziro/issues/196)
- **Prompt caching for Claude models.** Send cache hints natively and through
  OpenRouter, and stop tool-list changes from invalidating the cache.
  [#208](https://github.com/hRupanjan/ziro/issues/208),
  [#209](https://github.com/hRupanjan/ziro/issues/209)
- **Windows in CI.** Run the test suite on Windows for every pull request.
  [#175](https://github.com/hRupanjan/ziro/issues/175)
- **Subagent approvals and steering.** Finish per-subagent approval gates, then
  let you redirect a background subagent while it runs.
  [#193](https://github.com/hRupanjan/ziro/issues/193),
  [#194](https://github.com/hRupanjan/ziro/issues/194)

## Later

Ideas we intend to explore. Scope and order are open.

- **Editor integration** through the Agent Client Protocol (ACP).
  [#199](https://github.com/hRupanjan/ziro/issues/199),
  [#206](https://github.com/hRupanjan/ziro/issues/206)
- **Agent teams**: a lead agent with teammates, a shared task list and a
  mailbox. [#259](https://github.com/hRupanjan/ziro/issues/259)
- **Scheduled runs**: wakeups and cron schedules.
  [#198](https://github.com/hRupanjan/ziro/issues/198)
- **External agents as subagents**: delegate to other coding agents from Ziro.
  [#200](https://github.com/hRupanjan/ziro/issues/200)
- **Smarter approvals**: a classifier that suggests whether a tool call needs
  your sign-off. [#195](https://github.com/hRupanjan/ziro/issues/195)
- **Modular install**: install only the parts you use.
  [#201](https://github.com/hRupanjan/ziro/issues/201)
- **Plugin panel in the TUI** and publishing plugins.
  [#203](https://github.com/hRupanjan/ziro/issues/203),
  [#204](https://github.com/hRupanjan/ziro/issues/204)
- **Standalone binaries** for Linux, macOS and Windows.
  [#207](https://github.com/hRupanjan/ziro/issues/207)
- **Dynamic subagents** defined at runtime through a code interpreter.
  [#205](https://github.com/hRupanjan/ziro/issues/205)

## Suggesting something

Open a [feature request](https://github.com/hRupanjan/ziro/issues/new/choose).
Items that describe a real workflow, or come with an offer to build them, move
up fastest.
