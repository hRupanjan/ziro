# Plugin Config — project-level plugin policy + SDK opt-in

**Date:** 2026-07-14
**Status:** implemented (see `docs/superpowers/plans/2026-07-14-plugin-config.md`)

**Implementation note (post-hoc, Task 9):** three details below shifted during
implementation and are corrected here rather than silently left wrong:

1. **`_resolve_plugin_gate` lives in `ziro/plugins/discovery.py`, not
   `ziro/runtime/runner.py`.** `runner.py` imports `graph.graph` at module
   level, so `graph.py` (which also needs the gate, to gate hooks at fold time)
   cannot import it back from `runner.py` — moving it to `discovery.py` broke
   the cycle. `runner.py` re-exports the name for back-compat, so
   `R._resolve_plugin_gate` call sites are unaffected.
2. **The "Seam: MCP" row's call site is incomplete.** There are **three**
   engine drivers that resolve the gate and thread `configurable["plugin_gate"]`
   independently from their own profile — `TurnRunner`, `ChatSession`
   (`app/commands/session.py`, the rich REPL), and `WorkerPool`
   (`ziro/queue/worker.py`, F13 background jobs) — not just `TurnRunner` as the
   Architecture section's seam table implies. `preapproved_marketplaces` is
   likewise registered from three places (`app/cli/plugin.py::run()`,
   `TurnRunner.__init__`, `ChatSession.__post_init__`); `WorkerPool`
   deliberately does not (a background job never installs plugins).

3. **The Enforcement section's "the gate lands in exactly one place" no longer
   holds, and its `Hooks | ziro/hooks/registry.py:50` row is wrong.** Four seams
   (skills, subagents, MCP, macros) do funnel through
   `effective_active_ids`/`active_ids_from_configurable`. **Hooks do not.**
   `HookContext.config` is not the `RunnableConfig` — it is a flat dict
   hand-picking only `user_id`/`agent_id`/`thread_id`, rebuilt at **seven**
   sites, one of which (`graph/interrupts.py:99`) passes `{}` outright. So
   `plugin_gate` never reaches `registry.py:50`, and a runtime gate there would
   silently **fail open**. The hooks policy gate is therefore enforced by a
   structurally distinct mechanism: `graph.py::_fold_plugin_hooks` calls
   `apply_plugin_gate` on hook-owner plugin ids at **graph-build time**, so a
   gate-denied plugin's hooks are never registered at all. `Hook.invoke`'s
   `plugin_id` check at `registry.py:50` still runs, but it enforces only the
   pre-existing per-thread *activation* state, never this file's *policy* gate.
   The reasoning under "Enforcement" is sound; the "one place" claim and that
   one table row are not.

The rest of the Architecture section (the `PluginConfig` type, resolution
chain, file format, trust, and error handling) matches the shipped
implementation as written.

## Problem

Plugin activation today resolves per-thread through
`ziro.plugins.discovery.effective_active_ids(thread_id)`:

```
thread override (threads.json) → global default (plugins_state.json) → installed-on
```

Two gaps follow from that chain having no policy layer above it.

**1. `create_agent` is not hermetic.** `CLAUDE.md` states spec-driven agents
"never read project config layers (spec fields or library defaults only)". They
do not — for config *files*. But plugins reach them anyway, because plugin
surfacing is keyed on machine-global state (`plugins_state.json`,
`~/.claude/plugins`) rather than on the spec. `Agent._ensure_runner` builds its
`TurnRunner` with `interactive=False`, so `headless=True` flows downstream and
the dangerous surfaces do fail closed — but the safe ones do not:

| Surface | `create_agent` today |
|---|---|
| Plugin skills | **ON** — `combined_skill_roots()` joins plugin skill dirs |
| Plugin subagents | **ON** — `all_subagent_profiles()` includes plugin `agents/*.md` |
| Plugin MCP http/sse | **ON** — merged into the agent's mcp config |
| Plugin MCP stdio | OFF — `process_spawn` + headless → `plugin_dangerous_allowed` False |
| Plugin shell hooks | OFF — same headless fail-close |
| Prompt macros | n/a — TUI/REPL command surface only |

A code-first agent built from an explicit `AgentSpec` inherits skills and
subagents from whatever the developer happens to have installed. That is a
reproducibility hole, not just a security one: the same script behaves
differently on two machines.

**2. There is no project-level plugin policy.** The only global control is
`ziro plugin enable|disable <id>`, one plugin at a time, writing a per-user
JSON ledger. A repo cannot express "this project uses these plugins" or "no
plugins here", and a team cannot ship a marketplace list without every member
running `ziro plugin marketplace add` by hand.

## Decisions

Settled during brainstorming, recorded here because each closed a real fork:

1. **SDK default off, opt-in** — `create_agent` surfaces zero plugins unless
   asked. Breaking for existing SDK users; the Phase-3 window is the time to
   take it.
2. **`plugin_config.yaml` binds every surface, including spec agents** — one
   mechanism, not two. Hermeticity becomes the *default* rather than a
   guarantee, which is acceptable because the F19b trust gate already blunts
   the threat: a cloned repo is untrusted, so its plugin config is inert until
   the folder is trusted.
3. **Preapproved marketplaces are discovery-only** — they auto-register fetch
   origins. They do not skip the consent manifest and do not grant trust.
   Rejected: auto-trust, which would chain `.ziro/plugin_config.yaml` in a
   trusted folder → remote URL → arbitrary shell execution with no human in the
   loop, and would hand back the bypass that content-hash auto-revoke exists to
   prevent.
4. **Project layer may set `preapproved_marketplaces`** — under the existing
   trust gate. Rejected user-layer-only: it splits one file's keys across two
   authority levels, a subtle rule people trip on.
5. **Config is a gate; state stays state** — `plugin_config.yaml` expresses
   policy (what is permitted). `plugins_state.json` and thread overrides keep
   expressing toggles (what is currently on). Rejected: folding the state
   ledger into the config file, which would make `/plugins enable` rewrite a
   hand-edited, commented YAML file and break the F19b read-only-config model.

## Architecture

### `PluginConfig`

One frozen policy type, defined in `ziro/spec.py`, used at both ends: it is what
a developer passes to `create_agent(plugins=...)` **and** what
`plugin_config.yaml` parses into. There is no second resolved type — "the gate"
below is a role, not a class: it means a resolved `PluginConfig` instance.

| Field | Type | Meaning when unset |
|---|---|---|
| `enabled` | `bool \| None` | defer to the next layer |
| `allow` | `tuple[str, ...]` | no allowlist — all pass |
| `deny` | `tuple[str, ...]` | no denylist |
| `preapproved_marketplaces` | `tuple[str, ...]` | none |

Every field is optional. **Unset is distinct from an explicit `false`** — that
distinction is what lets the layer chain defer correctly.

`allow` / `deny` hold plugin ids or globs, matched the same way F06 permission
globs are.

### Resolution

Per agent, most-specific first:

```
create_agent(plugins=)  →  plugin_config.yaml  →  surface default
                           (per-agent dir → project/.ziro → ~/.ziro → bundled)
```

The file lookup rides `AgentProfile._resolve("plugin_config.yaml")` unchanged,
which supplies per-agent scoping, layer fallback, and the trust gate for free.

`AgentProfile.load_plugin_config()` returns the parsed `PluginConfig`.
`SpecProfile.load_plugin_config()` overrides it from `AgentSpec.plugins`, so the
kwarg wins by construction rather than by a branch in the resolver.

**Surface default** — where decision 1 lives:

- `SpecProfile` with `spec.plugins is None` → `PluginConfig(enabled=False)`
- `AgentProfile` (TUI / CLI / YAML agents) → `PluginConfig(enabled=True)`

**No bundled `plugin_config.yaml` ships.** `resolve_config_layers` always ends
at `PACKAGE_ROOT`, so a bundled file would win over the surface default on every
lookup and silently defeat SDK-default-off. The bundled layer must carry no such
file — its absence is what lets the surface default apply.

> **Superseded (post-implementation).** The rationale above is **wrong**, and the
> constraint has been relaxed. A bundled file cannot defeat SDK-default-off:
> that default lives in `SpecProfile.load_plugin_config()`, which never calls
> `_resolve` and never reads a config file at all — so no bundled file, at any
> layer, can reach it. `agents/default/plugin_config.yaml` now ships as the
> Generalist's documented default. Two real constraints replace the imagined one:
>
> 1. **A bundled copy must be behavior-identical to no file** — `enabled: true`
>    with empty `allow`/`deny` is permissive, exactly like an unset gate. A
>    bundled `enabled: false` or a non-empty `allow` would silently disable
>    users' plugins on upgrade. Pinned by
>    `test_bundled_generalist_policy_is_permissive`.
> 2. **A bundled copy shadows `_resolve`'s cwd sentinel for that agent**, which
>    would silently make the Finding-1 security regression tests vacuous. They
>    therefore use a synthetic `NO_BUNDLED_AGENT` id plus a precondition guard
>    that fails loudly if a layer ever starts supplying the file for it.
>
> Precedence is unaffected: a project or user copy still beats the bundled one,
> which remains the last resort.

Implementing SDK-default-off in `SpecProfile` rather than in
`effective_active_ids` keeps the active-set walk surface-agnostic.

### Enforcement

All five surfacing seams already funnel through one pair of functions, so the
gate lands in exactly one place:

| Seam | Call site |
|---|---|
| Skills | `ziro/rag/retriever.py:142` |
| Subagents | `ziro/subagents/tool.py:60` |
| Hooks | `ziro/hooks/registry.py:50` |
| MCP | `ziro/runtime/runner.py:353` |
| Macros | `enabled_plugin_command_specs` (app layer) |

`effective_active_ids(thread_id, *, gate=None)` gains a filter stage after its
existing precedence walk:

```
per plugin:  thread override → plugins_state.json → installed-on
then gate:   enabled=False → ∅ | allow → intersect | deny → subtract
```

`TurnRunner` resolves the `PluginConfig` once at build and places it in
`configurable["plugin_gate"]`, alongside the `flavour` / `plugin_active_ids`
keys already threaded there. Seams read it through
`active_ids_from_configurable`, whose signature does not change.

Subagent inheritance still short-circuits on an explicit `plugin_active_ids`:
the parent already applied the gate, so a child cannot widen past it.

`preapproved_marketplaces` is read by the marketplace registry only, never by
the active-set walk. Discovery and activation stay separate concerns.

### Public API

```python
create_agent(plugins=...)  # PluginConfig | bool | Sequence[str] | None
```

Mirrors how `tools=` / `subagents=` / `hooks=` already accept object-or-shorthand:

- `None` → defer to the chain above (SDK → off)
- `False` → no plugins
- `True` → all installed plugins
- `["cc/ralph-loop"]` → that allowlist
- `PluginConfig(...)` → full control

New `AgentSpec.plugins: PluginConfig | None` field. The bool/sequence shorthands
normalize to a `PluginConfig` in `create_agent`, the same way `tools=` normalizes
to `ToolConfig` and `subagents=` to `SpawnPolicy` today — `AgentSpec` itself only
ever holds the object form.

### File format

`<project>/.ziro/plugin_config.yaml` (or `~/.ziro/`, or a per-agent dir):

```yaml
enabled: true
allow:
  - cc/ralph-loop
  - cc/caveman
deny:
  - some/untrusted-plugin
preapproved_marketplaces:
  - https://github.com/acme/ziro-marketplace
```

### Trust

`plugin_config.yaml` joins `DANGEROUS_PROJECT_FILES` in `ziro/core/trust.py`.
An untrusted project layer has the file skipped wholesale, falling through to
user/bundled — the conservative posture already applied to `permissions.yaml` /
`mcp_servers.yaml` / `hooks.yaml`.

Nothing in this design grants trust. `plugin_dangerous_allowed` keeps its
headless + `ZIRO_STRICT_SECURITY` fail-close untouched.

## Error handling

| Case | Behavior |
|---|---|
| Malformed `plugin_config.yaml` | **Fail closed** — `PluginConfig(enabled=False)` + one loud warning naming the file and parse error |
| Untrusted project layer | File skipped wholesale (existing `_resolve` trust gate) |
| Unknown id in `allow` / `deny` | Ignored silently — ids may be installed later; denying a not-yet-installed plugin is legitimate |
| Gate-denied `/plugins enable <id>` | Refuse loudly, naming the file that denied it. No thread override written |
| `preapproved_marketplaces` fetch failure | Non-fatal (existing marketplace tolerance) |

Fail-closed on a malformed file is deliberate: the file existing at all means
the author intended to constrain something. Deferring to the next layer on a
YAML typo would silently hand back the plugins they were fencing off. The cost
— a typo disables all plugins until fixed — is acceptable because it is loud.

## Testing

- **Gate resolution** — precedence table (kwarg → project → user → bundled →
  surface default); unset-vs-explicit-`false` distinction
- **Filter matrix** — `effective_active_ids` under master-off / allow / deny /
  thread-override interaction
- **SDK default** — `create_agent()` surfaces zero plugins; `plugins=True` /
  `["cc/x"]` / `False` each honored
- **Trust** — untrusted project `plugin_config.yaml` ignored;
  `DANGEROUS_PROJECT_FILES` membership asserted
- **Seam coverage** — one integration test per surface (skills / subagents /
  hooks / MCP / macros) proving each honors a master-off gate. Cheap now that
  the chokepoint is shared
- **Regression** — TUI/YAML path with no `plugin_config.yaml` anywhere yields
  an active set identical to today's
- **Isolation** — the existing autouse `_reset_plugin_registry` fixture already
  prevents tests from scanning the real `~/.claude`

## Out of scope

- Retiring `plugins_state.json` (decision 5 keeps state and policy separate)
- A `plugins=` field on YAML `meta.yaml` — per-agent `plugin_config.yaml`
  already covers it via `_resolve`
- Marketplace trust delegation of any kind (decision 3)
