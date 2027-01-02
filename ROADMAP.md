# Roadmap

What we are building next, in rough order. Each item links to an issue where the
design and discussion live; comment there if it matters to you.

Nothing here is a promise or a date. Plans change as we learn, and this page is
updated when they do. For what has already shipped, see the
[releases](https://github.com/hRupanjan/ziro/releases).

## Now

- **Prompt caching for Claude models.** Send cache hints natively and through
  OpenRouter, and stop tool-list changes from invalidating the cache.
  [#208](https://github.com/hRupanjan/ziro/issues/208),
  [#209](https://github.com/hRupanjan/ziro/issues/209)
- **An easier sandbox.** The `srt` sandbox for Linux and macOS works today.
  Next come simpler setup and running more than shell commands inside it.
  Native backends follow later.
  [#202](https://github.com/hRupanjan/ziro/issues/202)

## Next

- **Provider login.** Choose a provider such as Ollama, DeepSeek or OpenCode
  Zen/Go from a list and sign in, instead of typing addresses and keys into a
  settings page.
  [#331](https://github.com/hRupanjan/ziro/issues/331)
- **Usage stats.** `/usage` shows the tokens used in a chat or over time, how much
  came from the cache, and the cost where the provider reports it. Apps built on
  the SDK get the same numbers as events.
  [#334](https://github.com/hRupanjan/ziro/issues/334)
- **Local guardrails that are quick to set up** and fast enough to leave on.
  [#297](https://github.com/hRupanjan/ziro/issues/297)
- **Subagent steering.** Redirect a background subagent while it runs.
  [#194](https://github.com/hRupanjan/ziro/issues/194)
- **Programmatic tool calling.** The agent writes a short script that runs the
  tool calls, and only the result returns to the model. Every call keeps its
  permission checks. Optional, off by default.
  [#296](https://github.com/hRupanjan/ziro/issues/296)
- **Your own tools in the SDK.** Give them their own namespaces, or replace a
  built-in one. [#243](https://github.com/hRupanjan/ziro/issues/243)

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
