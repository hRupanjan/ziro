# Feature Planning — Index

Detailed, code-grounded implementation plans for the fourteen roadmap features
(see [`../../ROADMAP.md`](../../ROADMAP.md) for the high-level sequencing,
parallel tracks, and dependency graph). Each plan here matches the depth of the
existing design notes ([`../guardrails.md`](../guardrails.md),
[`../chat-compression.md`](../chat-compression.md),
[`../subagents.md`](../subagents.md)): context, key abstractions, architecture,
file-level changes with code, config examples, integration points, risks,
acceptance criteria, testing, and a phased task checklist.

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

## Build order

```
Wave 0:  01 Hooks · 02 HITL plumbing
Wave 1:  03 Retry · 04 Multimodal · 05 Self-Improving Memory · 14 Command System   (parallel, no deps)
Wave 2:  06 Tool Permission · 07 Human Handoff · 08 Task/Todo · 11 Voice · 13 Chat Queue
Wave 3:  09 Subagents · 12 CLI Revamp (TUI + -p)
Wave 4:  10 Shell Execution   (deps 06/01/02 shipped)
```

Day-one parallel starts: 01, 02 (Track B) · 03, 04 (Track A) · 05 (Track C) ·
08 (Track D, needs only a coordinated `app/graph/state.py` field batch) ·
14 (Track E foundation — the slash-command registry the rest of Track E plugs into).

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
