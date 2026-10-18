# Feature Planning — Index

Detailed, code-grounded implementation plans for the nineteen roadmap features
(see [`../../ROADMAP.md`](../../ROADMAP.md) for the high-level sequencing,
parallel tracks, and dependency graph). Each plan here matches the depth of the
existing design notes ([`../guardrails.md`](../guardrails.md),
[`../chat-compression.md`](../chat-compression.md),
[`../subagents.md`](../subagents.md)): context, key abstractions, architecture,
file-level changes with code, config examples, integration points, risks,
acceptance criteria, testing, and a phased task checklist.

> **Replan 2026-07-03** — plans 01–18 + 24–27 are **SHIPPED** (25 included).
> Pending = **19 + 20–23 only**, replanned against the current code: **19 splits
> into 19a Roots & Data → 19b Layering + Trust → 19c Packaging** (binaries
> deferred); 20–23 carry rescope banners. Locked decisions: binaries → backlog;
> project-layer trust = prompt + narrow-only; guardrails degrade = fail-closed.
> Audit + decisions:
> [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md).

## Decisions locked

- **Sequencing:** dependency-driven order (not business-priority reordered).
- **Deployment:** **both, dev-first** — build/validate in Dev
  (`SqliteSaver` + `SqliteStore` + FAISS), design state/interrupts/permissions/
  memory to carry unchanged to Prod (`PostgresSaver`/`PostgresStore`/PGVector).
- **Shell Execution:** **SCHEDULED (Wave 4)** — deferral preconditions (F06
  Permission, F01 Hooks, F02 HITL) have shipped. Re-scoped to a **Claude-Code-like**
  capability: host execution by default, gated by the permission system + HITL,
  with a config flip to a secure sandboxed shell
  ([`10-shell-execution.md`](10-shell-execution.md)).

## Plans

| # | Plan | Track | Wave | Hard deps | Size |
|---|------|-------|------|-----------|------|
| 01 | [Hooks Framework](01-hooks-framework.md) | B | 0 | — | L |
| 02 | [HITL Interrupt Plumbing](02-hitl-interrupt-plumbing.md) | B | 0 | — | M |
| 03 | [Message Sending Failure Retry](03-message-retry.md) | A | 1 | — | S |
| 04 | [Multimodal Input](04-multimodal-input.md) | A | 1 | — | M |
| 05 | [Self-Improving Memory](05-self-improving-memory.md) | C | 1 | — (soft: 01) | L |
| 06 | [Tool Permission System (MCP)](06-tool-permission-system.md) | B | 2 | 01, 02 | L |
| 07 | [Human Handoff](07-human-handoff.md) | B | 2 | 02 | M |
| 08 | [Task Execution / Todo List](08-task-execution-todo.md) | D | 2 | — (state batch) | M |
| 09 | [Subagents](09-subagents.md) | D | 3 | 08, 06 | XL |
| 10 | [Shell Execution](10-shell-execution.md) | B | 4 | 06, 01, 02 (shipped) | M/L |
| 11 | [Voice Input & Output](11-voice-io.md) | E | 2 | — (soft: 04, 12, 14) | L |
| 12 | [CLI Revamp (TUI + `-p`)](12-cli-revamp.md) | E | 3 | — (soft: 02, 08, 11, 13, 14) | L |
| 13 | [Chat Queue](13-chat-queue.md) | E | 2 | — (soft: 02, 12) | L |
| 14 | [Command System (slash)](14-command-system.md) | E | 1 | — | M |
| 15 | [Thinking Effort Switch](15-thinking-switch.md) | E | 5 | — (soft: 12, 14) | M |
| 16 | [Context Progress Bar](16-context-progress-bar.md) | E | 5 | — (soft: 12) | S/M |
| 17 | [MCP Control Panel](17-mcp-control-panel.md) | E + F | 6 | 18 | L |
| 18 | [Universal MCP Connectors + OAuth](18-universal-mcp-oauth.md) | F | 5 | — | L |
| 19 | [Installable Package + Project Config](19-installable-package.md) — **replanned: 19a/19b/19c, binaries deferred** | G | 8 | — | M+L+M |
| 20 | [SDK Facade & Core/CLI Split](20-sdk-facade.md) — rescoped (lifecycle/interrupt API) | H | 9 | 12, 19a | L |
| 21 | [Capability Registry & Manager](21-capability-registry.md) — rescoped (uv-aware, scoped writes) | H | 9 | 19b, 19c, 14 | XL |
| 22 | [Flavours](22-flavours.md) — rescoped (owns flavour API) | H | 10 | 21 | M |
| 23 | [Capability TUI Panel + Commands](23-capability-tui.md) — rescoped (store-plumbed footer) | H | 10 | 21, 20 | M |
| 24 | [Fast Startup & Background Model Warmup](24-fast-startup.md) | I | — (indep.) | — | L |
| 25 | [Background MCP Connect + Startup Indicator](25-background-mcp-connect.md) — **SHIPPED** | I | — | 24 | M |
| 26 | [Instant Usable TUI](26-instant-usable-tui.md) | I | — | 25 | M/L |
| 27 | [Bash-Parity Shell + `write_file`](27-bash-parity-shell-and-write-file.md) | B | — (post-incident) | 10 (shipped) | M/L |
| 29 | [LLM Provider Registry (pluggable adapters + capability facade)](29-llm-provider-registry.md) | A/LLM | 11 | F-adapter (shipped) | M |
| 30 | [Multistep-Flow E2E Tests](30-multistep-flow-e2e-tests.md) | — (test infra) | — | — | M |
| 31 | [Engineering Flavour Coding-Agent Gaps](31-engineering-coding-agent-gaps.md) (probe-validated findings) | B | — | — | L |

> **Batch 2 (15–19)** adds two new tracks — **F** (MCP & Connectivity, plan 18)
> and **G** (Distribution & Packaging, plan 19) — plus three Track-E TUI add-ons
> (15, 16, 17). Decisions locked for this batch: **packaging = pipx/PyPI primary +
> standalone binaries later**; **project config = layered discovery**
> (`./.ziro/` → `~/.ziro/` → bundled package defaults).

> **Batch 3 (20–23)** adds **Track H — Embeddability & Extensibility**: Ziro
> becomes a **library + CLI over one core** (F20 SDK facade), gains a **unified
> capability plane** (F21 — add voice/guardrails/shell/webfetch *after* install via
> command or TUI button: pip extra + model download + policy flip, managed with a
> guided fallback for frozen/locked envs; the four existing features refactor into
> it), **flavours** (F22 — named preset bundles), and the **capability panel/commands**
> (F23). Locked decisions: **both SDK + CLI**; **managed install with guard rails**;
> **flavour = preset bundle**; **refactor the four features into one registry**.
> Full design (shared by all four cards):
> [`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md).
> Per-feature plans (`20`–`23`) to be written via the writing-plans flow.

> **Numbering note (28–29)** — plan **28** is intentionally absent: First-Run
> Onboarding & Session Pickers (F28) shipped as a superpowers spec
> ([`../superpowers/specs/2026-07-04-first-run-onboarding-design.md`](../superpowers/specs/2026-07-04-first-run-onboarding-design.md)),
> not a numbered planning doc. **Batch 4 (29)** — **LLM Provider Registry** (F29):
> pluggable per-provider adapters + a capability facade over the shipped LLM adapter
> layer. Design + TDD plan:
> [`../superpowers/specs/2026-07-07-llm-provider-registry-design.md`](../superpowers/specs/2026-07-07-llm-provider-registry-design.md)
> · [`../superpowers/plans/2026-07-07-llm-provider-registry.md`](../superpowers/plans/2026-07-07-llm-provider-registry.md).

## Build order

```
Wave 0:  01 Hooks · 02 HITL plumbing
Wave 1:  03 Retry · 04 Multimodal · 05 Self-Improving Memory · 14 Command System   (parallel, no deps)
Wave 2:  06 Tool Permission · 07 Human Handoff · 08 Task/Todo · 11 Voice · 13 Chat Queue
Wave 3:  09 Subagents · 12 CLI Revamp (TUI + -p)
Wave 4:  10 Shell Execution   (deps 06/01/02 shipped)
Wave 5:  15 Thinking Switch ✓ · 16 Context Bar ✓ · 18 Universal MCP+OAuth ✓   (SHIPPED)
Wave 6:  17 MCP Control Panel ✓   (SHIPPED)
Wave 8:  19a Roots & Data ──▶ 19b Layering + Trust   (19c Packaging ∥ after 19a; 19d Binaries DEFERRED)
Wave 9:  20 SDK Facade (needs 19a) ∥ 21 Capability Registry+Manager (needs 19b+19c)
Wave 10: 22 Flavours ──▶ 23 Capability TUI+Cmds
```

Day-one parallel starts: 01, 02 (Track B) · 03, 04 (Track A) · 05 (Track C) ·
08 (Track D, needs only a coordinated `app/graph/state.py` field batch) ·
14 (Track E foundation — the slash-command registry the rest of Track E plugs into).

Batch-2 parallel starts (after F12 TUI shipped): 15, 16 (Track E TUI add-ons) ·
18 (Track F, MCP client layer) · 19 (Track G, packaging + layered config) — four
workstreams, three tracks, no cross-deps. 17 follows 18 (Wave 6).

Batch-3 starts (after 19/14/12 shipped): 20 (SDK facade, owns new `ziro/`)
and 21 (capability plane, owns new `app/capabilities/`) run in parallel; 22
(flavours) follows 21; 23 (capability TUI/commands) follows 21 + 20. Track H adds
packages and re-points front doors — no graph topology or `AgentState` change.

**Track E (Interface & UX)** — plans 11–14 never touch graph topology but all
converge on `app/main.py` / `app/cli/chat_once.py`, so the track is internally
serialized: **14 Commands → 11 Voice / 13 Queue → 12 CLI Revamp** (the Textual
TUI rewrite lands last so it renders every other surface — todos, interrupts,
voice state, queue depth, the command palette).

## Coordination notes

- **`app/graph/state.py` is the shared contention point** — plans 05, 06, 08, 09
  all add `AgentState` fields. Batch additions through one owner; custom-merge
  fields follow the `active_tools` / `_merge_unique` precedent.
- **Config loaders stay symmetric** — every new policy file (`hooks.yaml`,
  `permissions.yaml`, `voice_policy.yaml`, `queue_policy.yaml`, retry block)
  follows the per-file-fallback pattern in
  [`app/core/agent_profiles.py`](../../app/core/agent_profiles.py) + a `load_*` in
  [`app/core/config.py`](../../app/core/config.py).
- **`app/main.py` / `app/cli/chat_once.py` are the Track-E contention point** —
  plans 11, 12, 13, 14 all edit the driver loop. Serialize within Track E
  (14 → 11/13 → 12). Plan 12 extracts the shared turn core into
  `app/cli/runner.py`; land it mindful that 11/13/14 also touch these files.
- **`app/tui/` is the Batch-2 Track-E contention point** — plans 15 (footer
  effort indicator), 16 (`ContextMeter` widget), and 17 (MCP panel modal) all add
  to `app/tui/app.py` / `widgets.py` / `styles.tcss`. They are additive (new
  widgets/screens, no rewire of the shipped F12 TUI); batch the `app.py` edits
  through one owner like the `main.py` rule above.
- **`app/tools/mcp_client.py` becomes stateful (plan 18)** — the open/close-per-
  call client gains a long-lived `McpManager` + OAuth. Reconnect must re-ingest
  tools **idempotently** into the shared `ToolRegistry`; plan 17 drives the
  manager API, never the client directly. Coordinate the `reingest_mcp_server`
  addition with `app/tools/bootstrap.py`.
- **`app/core/agent_profiles.py` config resolution generalizes (plan 19)** — the
  per-file fallback becomes a **layer chain** (`./.ziro/` → `~/.ziro/` →
  bundled defaults) via an additive `resolve_config_layers()`. Land it so every
  existing `load_*` keeps working unchanged; audit `app/core/paths.py` consumers
  before repointing `PROJECT_ROOT` / `DATA_DIR`. Plans 17/18 read MCP config via
  the profile, so keep the resolver backward-compatible.
- **`ziro/` SDK is the public seam (plan 20)** — the importable package is
  the only semver'd surface; `app.*` stays internal. The CLI / TUI / `chat_once`
  re-point to construct via the SDK, which owns "profile → `build_graph` →
  `TurnRunner`" (the F12 shared core), so the re-wire keeps the `-p`/JSON contract
  byte-identical. Pin `ziro.__all__` with a surface test.
- **`app/capabilities/` is a new front door over existing switches (plan 21)** —
  the `CapabilityManager` only flips existing policy YAML (loaders already read it)
  and re-registers tools/backends through existing seams (`build_local_registry`,
  voice backends). In-process pip targets the active interpreter **only** when a
  venv/pipx + writable site-packages + non-frozen env is detected; otherwise it
  falls back to guided (model download + policy flip still done). Only
  registry-declared extras are ever installed. Refactoring 10/11/guardrails/
  webfetch into descriptors must preserve their default-off posture and
  function-local heavy imports.
- **Flavours resolve through the F19 layer chain (plan 22)** — `flavours/<name>.yaml`
  is discovered most-specific-first like agents; a project can ship or shadow one.
  A flavour requesting an unavailable capability surfaces the guided steps rather
  than hard-failing the switch.
