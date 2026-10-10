# Folder Architecture

The Python side is a `uv` workspace (`[tool.uv.workspace] members = ["packages/*"]`)
whose root is virtual: it publishes nothing and only holds shared dev tooling.
Each member is a distribution with its own `pyproject.toml` and wheel: `ziro`
(`packages/ziro-cli`, the CLI) and `ziro-core` (`packages/ziro-core`, the engine).

## Layout

```
ziro/                              # repo root
├── pyproject.toml                 # virtual workspace root: dev groups, mypy/pytest/coverage config
├── uv.lock
├── packages/
│   ├── ziro-core/                 # dist `ziro-core`, import package `ziro` (the engine SDK)
│   │   └── src/ziro/
│   │       ├── core/              # config, paths, agent profiles (depends on no domain pkg)
│   │       ├── graph/ guardrails/ memory/ rag/ tools/ llm/ hooks/ permissions/ ...
│   │       ├── io/                # attachments, @ references, turn_stream (display events)
│   │       ├── runtime/           # TurnRunner, the shared turn core every front-end drives
│   │       ├── state/             # env layers, threads/projects index, users
│   │       ├── agents/ flavours/  # bundled per-agent config and flavours
│   │       └── skills/            # bundled SKILL.md content + loader.py (skills index)
│   └── ziro-cli/                  # dist `ziro`, import package `ziro_cli` (the CLI front-end);
│       │                          #   declares the ziro / ziro-once / manage-agents scripts
│       └── src/ziro_cli/
│           ├── main.py            # interactive entry point (python -m ziro_cli.main)
│           ├── cli/               # thin entry points: chat_once, manage_agents, upgrade, ...
│           ├── commands/          # slash-command registry + builtins
│           ├── onboarding/        # setup flow (torch-free and config-free)
│           └── tui/               # Textual app, widgets, screens, themes
├── apps/                          # JS/TS workspace (docs site, landing page); separate tooling
├── tests/
└── docs/
```

## Principles

- **Dependency direction is one-way.** A front-end depends on `ziro-core`;
  `ziro-core` never imports `ziro_cli`. Code shared by more than one front-end
  (for example `ziro.io.turn_stream`) lives in the engine.
- **The CLI member publishes as `ziro`.** The directory is `ziro-cli` but the
  dist name stays `ziro`, so `pipx install ziro` gives the console scripts and
  the TUI; `pip install ziro-core` gives the SDK alone. A future front-end that
  must not pull in the TUI (F49 `ziro-acp`) becomes a `packages/*` member that
  depends on `ziro-core` only.
- **Every front-end bootstraps HF offline mode.** `configure_hf_offline()` must
  run in the package `__init__` before anything imports `huggingface_hub`; the
  flag is frozen at first import.
- **The `ziro` README is a copy.** Hatchling cannot read a readme outside the
  member, so `packages/ziro-cli/README.md` copies the repo README (the PyPI page);
  `tests/test_cli_readme_sync.py` fails if they drift.
- **Versions move in lockstep.** Every member takes its version from the repo's
  git tag (hatch-vcs, `raw-options = { root = "../.." }`). `ziro
  upgrade` and the install scripts pin `ziro` and `ziro-core` to the same version.
- **Bundled content ships with the engine.** Agent YAML, flavours and the
  builtin skills sit inside `ziro`, so an engine-only install has them too.

## Running from a checkout

```
python -m ziro_cli.main --user <id> --agent <agent>
python -m ziro_cli.cli.chat_once --user <id> --agent <agent> --message "<msg>"
python -m ziro_cli.cli.manage_agents list
python -m ziro.rag.indexer <path>
python -m ziro.tools.indexer
python -m ziro.skills.loader
```

## History

The original flat layout was migrated into one `app/` package, then the engine
moved into `packages/ziro-core` behind an `app.* -> ziro.*` import alias (F20).
F48 moved the remaining front-end out of `app/` into `packages/ziro-cli` and
deleted the alias. hooks.yaml files that still name `app.<pkg>:fn` are mapped to
`ziro.<pkg>` by the hook loader, falling back to `ziro_cli.<pkg>` for front-end
modules; nothing else resolves `app.*`.
