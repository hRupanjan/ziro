# Folder Architecture

The Python side is a `uv` workspace (`[tool.uv.workspace] members = ["packages/*"]`).
Each member is its own distribution with its own `pyproject.toml` and wheel; the
repo root is a code-free meta-distribution that ties them together.

## Layout

```
ziro/                              # repo root
├── pyproject.toml                 # `ziro` meta-dist: no code; depends on ziro-core + ziro-cli,
│                                  #   declares the ziro / ziro-once / manage-agents scripts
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
│   └── ziro-cli/                  # dist `ziro-cli`, import package `ziro_cli` (the CLI front-end)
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
- **The root holds no code.** It exists so `pipx install ziro` gives the console
  scripts: pipx only links the scripts of the distribution you name, so they are
  declared on the root even though the code lives in `ziro_cli`.
- **Every front-end bootstraps HF offline mode.** `configure_hf_offline()` must
  run in the package `__init__` before anything imports `huggingface_hub`; the
  flag is frozen at first import.
- **Versions move in lockstep.** Every member takes its version from the repo's
  git tag (hatch-vcs, `raw-options = { root = "../.." }`). `ziro upgrade` and the
  install scripts pin each member to the same version.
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
`ziro.<pkg>` by the hook loader; nothing else resolves `app.*`.
