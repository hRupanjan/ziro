# CLAUDE.md

The project instructions for this repo live in **[AGENTS.md](AGENTS.md)**. Read
that file first: it is the map (repo layout, subsystems, key modules) plus the
hard-won gotchas, and it is shared by every agent that works here rather than
being Claude-specific.

For human contributor docs see [CONTRIBUTING.md](CONTRIBUTING.md); for install
and usage see [README.md](README.md).

Do not add project instructions here. Anything meant to steer agents belongs in
`AGENTS.md`, which is also what ziro itself ingests when running on this repo
(`ziro/agents_md.py` walks `["AGENTS.md", "CLAUDE.md"]` and takes the first hit,
without following pointers).

Until you have read `AGENTS.md`, these are the invariants that cost the most when
missed:

- **`app/<subsystem>/` paths are import-only.** An `app/__init__.py` meta-path
  finder aliases `app.<mod>` to `ziro.<mod>`, so `import app.graph` works, but
  the directory is `packages/ziro-core/src/ziro/graph/`. Grep and Read there.
  Genuinely under `app/`: `main.py`, `cli/`, `commands/`, `tui/`, `onboarding/`.
- **Never write stdout or stderr from the graph background thread.** It froze
  the TUI once.
- **UI snapshots are Linux-only**; regenerate on Linux or WSL.
- **`RunnableConfig` injects only when annotated exactly `RunnableConfig`.**
  Writing `| None` silently disables injection.
- **Provider and model resolve as one pair**, never independently.
- **A subagent evaluates its own permission policy**, so a HITL-gated parent must
  not allow a shell-capable or write-capable child.
- **No em-dashes in user-facing text.**
- **Keep `mypy .` green**; replace a declared `Any` with the concrete type.
