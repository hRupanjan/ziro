# Config JSON Schemas: generated from the models, published on ziro-agent.com

Design. Locked with the user 2026-10-01 on `feat/config-json-schemas`.

## Goal

Users who hand-edit Ziro's YAML config get completion, hover docs and typo
detection in their editor with nothing to install beyond a YAML language
server. Success looks like this: opening any bundled or scaffolded
`settings.yaml` in VS Code validates it against the live schema, and a
misspelled key is flagged.

## Decisions

| # | Decision | Choice |
|---|---|---|
| D1 | Source of truth | The Pydantic models. Schemas are generated, never hand-written. |
| D2 | Hosting | `apps/web/public/schemas/v1/`, served at `https://ziro-agent.com/schemas/v1/`. The committed JSON is the only copy, like the install scripts. |
| D3 | Versioning | Major version in the path. `v1` changes are additive only. |
| D4 | Strictness | `additionalProperties: false` in the published schema only. Runtime stays `extra="ignore"`. |
| D5 | Required sections | None. Layered files may be partial. |
| D6 | Coverage | Full. Untyped sections and files get Pydantic models and their loaders switch to them. |
| D7 | Failure behaviour of newly typed loaders | Preserve each file's current behaviour. Invalid fields fall back to defaults with a `logging` warning. |
| D8 | Schema discovery | Modelines written by every config writer. SchemaStore is a separate follow-up. |
| D9 | Generator location | Builder in ziro-core (`ziro/schemas/`), thin `ziro schema` command in `app/cli/`. |

Out of scope: SchemaStore catalog entry; changing the failure behaviour of
loaders that already use models; a breaking-change detector for `v1`.

## 1. Schema set

There are two different `settings.yaml` files, with different section sets and
a conflicting `mcp` shape (per-agent selector vs layer-root server catalog), so
they get separate schemas.

| Published file | Validates | Root model |
|---|---|---|
| `agent-settings.schema.json` | `<layer>/agents/<id>/settings.yaml` | `AgentSettings`: one optional field per `SECTION_MAP` section |
| `layer-settings.schema.json` | `<layer>/settings.yaml` | `LayerSettings`: `resources`, `security`, `skills`, `mcp` |
| `flavour.schema.json` | `flavours/<name>/flavour.yaml` | `FlavourSpec` |
| `registry.schema.json` | `agents/registry.yaml` | `RegistrySpec` |
| `theme.schema.json` | `tui/themes/*.yaml` | `PaletteModel` (in `app/`) |
| `sections/<section>.schema.json` | each legacy split file (`permissions.yaml`, `shell_policy.yaml`, ...) | wrapper: a single `$ref` to `../agent-settings.schema.json#/properties/<section>` (nullable, so an empty split file validates) |

The wrappers exist because a fragment inside a modeline `$schema` URL is not
reliably resolved by yaml-language-server, while a cross-file `$ref` is
standard. Definitions live only in `agent-settings`. Until their models land, `flavour`, `registry` and `theme`
publish as open `{"type": "object"}` placeholders, like the untyped sections.

### Model coverage

Reused unchanged: `CompactionConfig`, `AttachmentConfig`, `HooksConfig`,
`PermissionPolicy`, `ModesConfig`, `HandoffConfig`, `MemoryConfig`,
`SpawnPolicy`, `WebFetchConfig`, `WebSearchConfig`, `ClarifyConfig`,
`AgentsMdConfig`, `FsConfig`, `ShellConfig`, `VoiceConfig`, `QueueConfig`,
guardrails `PolicyConfig`, `ResourcesConfig`, `RetryConfig` (as `meta.retry`).

New, with their loaders switched over: `meta`, `persona`, `tools`, `mcp`
selector, `mcp` catalog, `plugins`, `security`, `skills`, `FlavourSpec`,
`RegistrySpec`, `PaletteModel`.

`FlavourSpec` and `PaletteModel` sit beside the existing frozen dataclasses
(`FlavourManifest`, `Palette`). The loader validates into the model and builds
the dataclass from it, so downstream consumers do not change.

### Dynamic maps: free keys, typed values

Collections keyed by a user-chosen name are typed as `dict[str, <Model>]`. Any
key is accepted, and every value is validated against the entry model, unknown
keys inside an entry included. The generated schema is
`"additionalProperties": {"$ref": "#/$defs/<Model>"}`.

- **MCP servers** (`mcp.servers` in the layer catalog and inline in the
  per-agent selector): `dict[str, McpServerSpec]`. `McpServerSpec` is a union
  discriminated on `transport`, so a stdio entry (`command`, `args`, `env`, ...)
  and an HTTP entry (`url`, `headers`, `timeout_s`, ...) each accept only their
  own fields.
- **`${ENV}` tokens.** The loader interpolates `${VAR}` before use, so a
  non-string field (for example `timeout_s`) also accepts a string matching
  `^\$\{[A-Za-z_][A-Za-z0-9_]*\}$`. A literal wrong type is still flagged.
- **Flavour `shared_policies`**: keys are the legacy filenames from
  `SECTION_MAP`, each a named property `$ref`-ing that section's model
  (`shell_policy.yaml` -> `ShellConfig`). An unknown filename is flagged.
- **Flavour `policies`**: keys are `<agent_id>/<filename>`. One
  `patternProperties` entry per `SECTION_MAP` filename
  (`^[A-Za-z0-9_-]+/shell_policy\.yaml$` -> `ShellConfig`), plus
  `additionalProperties: false`, so a misspelled filename is flagged.
- **Plugins**: the `plugins` section is only the gate (`enabled`, `allow`,
  `deny`, `preapproved_marketplaces`), fixed keys with string lists. Installed
  plugins are state, not config, and are not in these files.

Flavour overlays are partial by design: an overlay sets a few keys and the rest
come from the agent's own config. So at runtime `FlavourSpec` keeps each overlay
as the raw dict after `validate_lenient` has dropped invalid keys. It must
**never** be replaced by `model_dump()`, which would materialize defaults and
override the agent's own settings. The typing above is enforced through the
schema and the lenient drop, not by round-tripping through the model.

No map is open in both keys and values. The remaining free-form maps have open
keys but typed scalar values: MCP `env` / `headers` and persona template
variables are `dict[str, str]`.

### Strictness pass

The builder walks each generated schema and sets `additionalProperties: false`
on every object that came from a model and has no `additionalProperties` of
its own. It never overwrites an existing `additionalProperties` schema, so the
typed-value maps above keep validating their entries. A test asserts that every
`dict[str, <Model>]` field still has its `$ref` after the pass.

## 2. Generation, publishing, CI

### Builder: `ziro/schemas/` (ziro-core)

- Constants `SCHEMA_VERSION = "v1"` and `SCHEMA_BASE_URL`. The only place `v1`
  is spelled; the modeline writer imports them.
- `build_schemas() -> dict[str, dict]` returns `agent-settings`,
  `layer-settings`, `flavour`, `registry` and the `sections/*` wrappers.
- Per schema: `model_json_schema(mode="validation")`, then `$schema` (draft
  2020-12), `$id` (its public URL), `title`, `description` from the model
  docstring, then the strictness pass.
- `finalize_schema(...)` (the post-processing) is public so `app/` can reuse it.
- `validate_lenient(...)` (section 3) lives here too.
- ziro-core never imports `app`.

### Theme schema

`app/tui/theme.py` exposes `theme_schema()`, built with `finalize_schema`.

### Command: `ziro schema` (`app/cli/schema.py`)

- `--write`: writes all schemas to `apps/web/public/schemas/v1/`. Sorted keys,
  2-space indent, trailing newline, so output is deterministic.
- `--check`: generates in memory, compares byte-for-byte with the committed
  files, lists any that differ, exits 1 on drift.
- `--out DIR`: write anywhere (air-gapped or SDK users).
- No flag: print usage.
- `--write` / `--check` locate `apps/web/public/` from the repo root and fail
  with a clear message outside a source checkout.

### Drift test

`tests/test_config_schemas.py` runs the `--check` comparison and names the fix
(`ziro schema --write`) in its failure message. Runs in the existing
`tests.yml`.

### Web serving

`apps/web/next.config.ts` gets a second `headers()` entry for
`/schemas/:path*`:

- `Content-Type: application/schema+json; charset=utf-8`
- `Access-Control-Allow-Origin: *` (browser-based editors fetch cross-origin)
- `Cache-Control: public, max-age=300, must-revalidate`

The Vercel build is unchanged and runs no Python. `apps/web/README.md` gains
"It serves the config schemas": the committed files are the only copy, how to
regenerate, the additive-only rule, and a `curl -sI` post-deploy check.

### Versioning rule

Allowed within `v1`: new optional fields, new sections, widened enums,
description changes. Anything else (removing or renaming a key, narrowing a
type or enum, making a field required) creates `v2/` and leaves `v1/` in place.
Stated in the README and the `ziro/schemas/__init__.py` docstring. Enforced by
review; the drift test cannot detect a breaking change.

## 3. Loader migration and failure handling

Invariant: every config that loads today loads to the same values afterwards.

### `validate_lenient(model, data, *, source) -> Model`

1. `model.model_validate(data)`; return on success.
2. On `ValidationError`, delete the deepest offending key from each error's
   `loc` (a bad `meta.retry.max_attempts` drops only that value), then retry.
3. Bounded number of passes; if still failing, return `model()`.
4. One warning per dropped key via `logging.getLogger("ziro.config")`, e.g.
   `ignoring invalid settings.yaml[meta].retry.max_attempts: <reason>`. Never
   stdout or stderr: loaders can run on the graph background thread.

### Per-file behaviour

| File or section | Whole file malformed (not a mapping, YAML error) | Invalid field |
|---|---|---|
| `meta`, `persona`, `tools`, `mcp`, `security`, `skills`, `registry` | defaults, as a missing file today | field falls back to default |
| `plugins` | fails closed, zero plugins (unchanged) | field falls back to default; still fails closed if the gate itself is invalid |
| `flavour.yaml` | degrades, never raises, `name` from folder (unchanged) | field falls back to default |
| themes | palette skipped (unchanged) | colour falls back to the base palette value |

Loaders that already use models (`CompactionConfig(**data)` and the rest) are
not changed.

### Coercion

New models use Pydantic lax mode. Where the old dict code read a value through
`bool(x)` / `str(x)`, the field gets a `BeforeValidator` with the same
coercion, so truthiness is identical.

### Characterization tests

Before a loader switches, a test captures the old dict loader's output for
every bundled agent, flavour, theme and the registry, plus fixtures with odd
but valid input. The new loader must produce the same values. Each migration
PR lands with its characterization test green before and after.

### Types

Loaders return concrete models instead of `dict`, removing declared
`dict` / `Any` returns at the call sites. `mypy .` stays green per PR.

## 4. Modelines and editor wiring

### One writer

`settings_io.dump_config(doc, schema: str) -> str` writes
`# yaml-language-server: $schema=<url>` then the existing block-style dump.
Every config writer routes through it:

- `settings_io.write_section` / `fold_agent_dir` (via `_dump`)
- `capabilities/manager.py:366` (split policy files)
- `app/cli/init.py:30,34,44` (`meta.yaml`, `registry.yaml`, policy file)
- `app/cli/manage_agents.py:65,90` (`meta.yaml`)

`manage_agents.py:231` writes agent `.md` frontmatter, not a config file, and
is allowlisted. A test greps `ziro/` and `app/` for `yaml.safe_dump` /
`yaml.dump` and fails on any config writer that bypasses `dump_config`.

### Bundled files

Modelines added once by hand: bundled agent `settings.yaml` files, the four
`flavour.yaml`, `registry.yaml`, the four themes, and
`.ziro/agents/default/agents_md_policy.yaml`. A test asserts every bundled
config file starts with the modeline for its schema.

### Contributors

`.vscode/settings.json` maps `yaml.schemas` to the local
`apps/web/public/schemas/v1/` files, so a field added in a PR is recognized
before deploy. `CONTRIBUTING.md` gets one line about the Red Hat YAML
extension.

## 5. Rollout

One PR each:

1. Builder, strictness pass, section wrappers, `ziro schema`, drift test,
   `next.config.ts` headers, web README section, VS Code mapping. Covers the
   already-modelled sections; untyped ones publish as open
   `{"type": "object"}` placeholders.
2. `validate_lenient`, `dump_config`, the writer-bypass test, bundled-file
   modelines.
3. `meta` (with `retry`), `persona` and `RegistrySpec` (moved up from PR 5 on
   2026-10-01: `registry.yaml` holds one key, so it costs little here).
4. `tools`, `mcp` selector and catalog.
5. `plugins`, `security`, `skills`.
6. `FlavourSpec`, `PaletteModel`.

All six shipped by 2026-10-02 (#113 to #117, then this PR). The follow-up
`ziro config check` command (validate every config file against the published
schemas) is its own PR.

Replacing a placeholder with a model in PRs 3 to 6 tightens only previously
untyped keys. Every key a loader actually reads is in its model, so any file
that worked still validates; `additionalProperties: false` flags only keys the
loader never read. These stay within `v1`.

## 6. Testing summary

- Schema drift (`--check` equivalent).
- Writer bypass grep.
- Typed-value maps keep their `$ref` after the strictness pass; a typo inside an MCP server entry or a flavour overlay is rejected.
- Flavour overlays stay partial at runtime (no defaults materialized).
- Bundled-file modelines.
- Characterization test per migrated loader.
- `validate_lenient`: deepest-key drop, pass bound, logs only via `ziro.config`.
- Every bundled config validates against its published schema with
  `jsonschema` (test-only dependency; already in `uv.lock` transitively).
