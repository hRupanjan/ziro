# `ziro config doctor`: find and explain config problems

Design. Agreed with the user 2026-10-02 on `feat/config-doctor`. Follow-up to
`docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (the schema
rollout, PRs #113 to #118).

## Goal

The loaders are lenient: a bad value falls back to its default and the warning
goes to the `ziro.config` logger, which nobody sees outside the TUI's
`tui.log`. A user who misspells `enabeld:` gets silently ignored config. `ziro
config doctor` finds every config file Ziro reads, points at each problem by file
and line, and says what Ziro does about it at runtime.

Success: running it on a project with a typo, a wrong type and a YAML error lists
all three with their file and line and effect, exits 1, and changes no file. On
the bundled config it reports nothing and exits 0.

## Decisions

| # | Decision | Choice |
|---|---|---|
| D1 | Name | `ziro config doctor` (a `config` command group with one subcommand). |
| D2 | What is reported | Schema problems and their runtime effect, plus a few cross-file checks. No fixing (no `--fix`). |
| D3 | How files are validated | In process, with the same Pydantic models the loaders use, strict about unknown keys. No `jsonschema` at runtime (it is a dev-only dependency), no network. |
| D4 | Output | A human report by default, `--json` for scripts. Exit 0 when clean or only warnings, 1 on any error. |
| D5 | Read-only | The doctor never writes a file and never records trust. |
| D6 | Layers | Every layer Ziro reads (project, user, bundled), each file labelled with its layer. |

## 1. Command

```
ziro config doctor [--json] [--project DIR]
```

- `--project DIR` checks the project at `DIR` (sets the project root the same way
  `ZIRO_PROJECT` does). Default: the project found from the current directory,
  as every other command.
- Prints nothing else. Loader warnings raised while checking stay on the
  `ziro.config` logger (NullHandler), so they never mix into the report.
- `ziro config` with no subcommand prints usage and exits 2.

## 2. What it checks

### Files

For each layer from `resolve_config_layers()` (most specific first):

| Kind | Path | Model |
|---|---|---|
| layer settings | `<layer>/settings.yaml` | `LayerSettings` |
| agent settings | `<agents-root>/<id>/settings.yaml` | `AgentSettings` |
| legacy split file | `<agents-root>/<id>/<file>` and `<layer>/<file>` for each `SECTION_MAP` file | that section's model (`section_model`) |
| registry | `<agents-root>/registry.yaml` | `RegistrySpec` |
| flavour | `<flavours-root>/<name>/flavour.yaml` | `FlavourSpec`, then each overlay against its section model |
| theme | bundled `app/tui/themes/`, `<project>/themes/`, `~/.ziro/themes/` | `PaletteModel` (registered by the CLI, see section 4) |

The agents and flavours roots follow `_agents_root` / `_flavours_root` (the
bundled layer keeps them inside the package).

### Issues

Each issue: `file`, `line` (1-based, or none), `layer`, `severity`, `path` (the
dotted key, e.g. `shell.timeout_s`), `message` (what is wrong) and `effect` (what
Ziro does about it).

**Errors** (the file says one thing, Ziro does another):

| Problem | Effect text |
|---|---|
| YAML syntax error | per file kind, e.g. agent settings: "meta and persona use lower layers or defaults, plugins are disabled, every other section of this agent fails to load"; theme: "theme skipped"; flavour: "flavour loads with defaults" |
| file is not a mapping | "file ignored" |
| unknown key | "ignored" |
| wrong type or invalid value | per section, see the effect table below |
| MCP server `auth` invalid, or `args` not a list | "server not used" |
| theme missing a colour slot | "theme skipped" |
| theme colour that Textual or Rich cannot parse | "built-in Ziro colour used for this slot" |
| flavour overlay for an unknown policy file, or not a mapping | "overlay ignored" |

Effect of an invalid value, by section (derived from the current loaders):

| Sections | Effect |
|---|---|
| `meta`, `persona`, `tools`, `mcp`, `registry`, layer `security` / `skills`, flavour fields, flavour overlay values | "ignored, default used" (lenient) |
| `plugins` | "plugins disabled for this agent" (fails closed as a whole) |
| `modes` | "execution modes disabled for this agent" |
| every other agent section (`shell`, `permissions`, `guardrails`, `compaction`, `fs`, ...) and layer `resources` | "this agent's config fails to load" (the loader raises) |

**Warnings** (legal, but probably not what was meant):

- `registry.yaml` names a default agent that no layer defines: "the first
  enabled agent is used instead".
- A flavour lists an agent, or a `default_agent`, that no layer defines: "not
  shown in this flavour".
- An untrusted project layer has dangerous config (`DANGEROUS_SECTIONS` in a
  settings.yaml, or a `DANGEROUS_PROJECT_FILES` split file; also an `mcp.servers`
  catalog or `skills` in the layer settings): "ignored until the project is
  trusted (`ziro` asks on first run)".
- A legacy split file in a directory whose `settings.yaml` already defines that
  section: "shadowed by settings.yaml in the same layer".

## 3. How it validates

- **Strict about unknown keys.** `Model.model_validate(data, extra="forbid")`
  (Pydantic 2.13 validate-time override) flags an unknown key at any depth,
  including inside an MCP server entry. `AttachmentConfig` is a plain dataclass
  that the override does not reach; its unknown keys are found by comparing
  against `dataclasses.fields`.
- **Same coercions as runtime.** The models' own `BeforeValidator`s still run,
  so whatever the loaders accept (a one-string list, a `${VAR}` token, a missing
  MCP `transport`, a guardrails backend without `type`) is not flagged.
- **All errors, not the first.** Each Pydantic error becomes one issue; the
  validator reports every error in one pass.
- **Overlays.** A flavour overlay is validated against its section model the
  same way, with the guardrails `type` default applied first, exactly as
  `prune_overlay` does.
- **Line numbers.** The file is parsed once with `yaml.compose`; an issue's
  `loc` path is walked through the node tree and the deepest existing node's
  `start_mark.line + 1` is reported. A YAML syntax error uses the parser's own
  mark.
- **No side effects.** No file is written, trust is only read
  (`trust.is_trusted`), and nothing is printed while checking.

## 4. Code layout

- `packages/ziro-core/src/ziro/config_doctor/` (ziro-core; never imports `app`):
  - `report.py`: `Issue` (frozen dataclass) and `Report` (issues plus files
    checked; `has_errors`, `to_json()`).
  - `locate.py`: YAML load with node marks, `line_of(node, loc)`.
  - `checks.py`: one function per file kind, each returning issues; the effect
    tables from section 2.
  - `discover.py`: walks the layers and yields `(kind, path, layer)`.
  - `__init__.py`: `run_doctor(*, extra_checks=()) -> Report`. `extra_checks`
    lets `app/` add the theme check.
- `app/cli/config.py`: argparse, the theme check (uses `PaletteModel` and the
  three theme roots from `app/tui/theme.py`), the human renderer and `--json`.
  Wired in `app/main.py` as `argv[0] == "config"`, like `schema`.
- **Related fix.** `load_modes_config` prints `[ziro] ignoring malformed ...` to
  stderr when a modes section is invalid. It runs during the graph build, on the
  TUI's background thread, the exact stderr-from-a-loader case AGENTS.md forbids.
  It moves to the `ziro.config` logger in this PR.

## 5. Output

Human (default), grouped by file, errors before warnings:

```
.ziro/agents/coder/settings.yaml  (project)
  error   line 41  shell.enabeld: unknown key. Ignored.
  error   line 44  shell.timeout_s: expected a number, got 'soon'. This agent's config fails to load.
~/.ziro/agents/registry.yaml  (user)
  warning line 1   default: agent 'helper' does not exist. The first enabled agent is used instead.

27 files checked: 2 errors, 1 warning.
```

`--json`: `{"files_checked": int, "errors": int, "warnings": int, "issues": [Issue, ...]}`
with each issue's fields from section 2. No colour codes in either form when
stdout is not a terminal.

## 6. Testing

- Every bundled config file reports no issue (agents, flavours, registry,
  themes, the repo's `.ziro/`), so a future bundled-file typo fails CI.
- One fixture per issue kind in section 2, asserting severity, `path`, line
  and effect text.
- Accepted-at-runtime inputs are not flagged: a one-string list, `${VAR}` in
  `timeout_s`, a server without `transport`, a guardrails backend without `type`.
- Exit codes (0 clean, 0 warnings only, 1 errors) and the `--json` shape.
- Read-only: the tree's file hashes are the same after a run; `trust.json` is
  untouched.
- Nothing printed except the report (stdout), nothing on stderr.
- `load_modes_config` with an invalid section writes nothing to stderr.

## Out of scope

- `--fix` or any file rewriting.
- Checking files Ziro does not read (other YAML in the project).
- Validating `.env` / environment variables, `*.agent.md` subagent frontmatter,
  plugin manifests.
- Making the failing loaders in the effect table lenient. The doctor reports
  what they do today.
