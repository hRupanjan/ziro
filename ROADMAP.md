# DeepAgent Feature Roadmap

This roadmap sequences nine planned capabilities against the current LangGraph
architecture. It is grounded in the existing code (`app/graph/`, `app/tools/`,
`app/core/`, `app/memory/`, `app/guardrails/`, `app/compaction/`) so that each
feature names the exact modules it touches, the features it depends on, and
whether it can be built in parallel with others.

The guiding constraint from the request: **some features must be built in
parallel based on codebase impact.** The biggest source of contention is
`app/graph/graph.py` (the graph topology) and `app/graph/state.py` (the
`AgentState` TypedDict). Features that change graph topology are sequenced;
features that only add additive `AgentState` fields or live in new packages are
parallelized.

---

## 1. Current Architecture Snapshot

The runtime is a compiled LangGraph state machine built in
[graph.py](app/graph/graph.py):

```
START
  → [input_guard]?        (conditional, app/guardrails/nodes.py)
  → [compaction]?         (conditional, app/compaction/node.py)
  → agent                 (make_agent_node, app/graph/nodes.py)
      ├─ tool_calls  → tools (make_dynamic_tool_node) → agent
      ├─ empty reply → reprompt → agent  (≤ MAX_EMPTY_REPROMPTS)
      ├─ empty reply → reply_fallback
      └─ done        → [output_guard]? → END
```

Key facts the roadmap builds on:

- **State** — [`AgentState`](app/graph/state.py) is a `TypedDict` with reducers:
  `messages` (`add_messages`), `active_tools` (`_merge_unique` /
  `ReplaceActiveTools`), plus guardrail + compaction scalars. New features that
  need persisted state add fields here.
- **Tools** — unified in [`ToolRegistry`](app/tools/registry.py). Tiers: core
  (always bound), meta (`search_tools`/`load_tools`/`list_tools`/`unload_tools`
  in [meta_tools.py](app/tools/meta_tools.py)), deferred (loaded on demand).
  Dispatch happens in `make_dynamic_tool_node`
  ([nodes.py](app/graph/nodes.py)) via `await tool.ainvoke(...)`.
- **MCP** — [mcp_client.py](app/tools/mcp_client.py) fetches tools eagerly,
  allowlist-filters them, and [bootstrap.py](app/tools/bootstrap.py) registers
  them under the server namespace. Binding stays lazy.
- **Profiles** — [`AgentProfile`](app/core/agent_profiles.py) resolves per-agent
  config folders (`app/agents/<id>/`). `build_graph(..., profile=...)` is the
  single entry point that wires everything.
- **Persistence** — checkpointer ([checkpointer.py](app/memory/checkpointer.py))
  enables `--thread` resume; store ([store.py](app/memory/store.py)) holds
  user/agent-scoped long-term memory. **The checkpointer already supports
  LangGraph `interrupt()` / `Command(resume=...)`** — this is the backbone for
  Human Handoff and the Tool Permission system.
- **LLM** — [config.py](app/core/config.py) `get_llm()` / `get_agent_llm()`
  build the `ChatOpenAI` (OpenRouter) client. No retry/backoff today.
- **Resilience** — empty-reply handling exists (`reprompt`/`reply_fallback`),
  but there is **no API-failure retry** and **no tool-call gating**.

---

## 2. Feature Dependency Graph

```
                         ┌──────────────────────┐
                         │  HOOKS FRAMEWORK      │  (foundation: lifecycle
                         │  app/hooks/           │   interception layer)
                         └───────────┬──────────┘
                                     │ enables clean implementation of
            ┌────────────────────────┼─────────────────────────┐
            ▼                        ▼                          ▼
   ┌─────────────────┐     ┌──────────────────┐      ┌────────────────────┐
   │ HITL INTERRUPT  │     │ TOOL PERMISSION  │◀─────│ (permission is a    │
   │ PLUMBING        │────▶│ SYSTEM (MCP)     │      │  pre-tool hook)     │
   │ (shared resume) │     └────────┬─────────┘      └────────────────────┘
   └────────┬────────┘              │
            │                       │ gates
            ▼                       ┆
   ┌─────────────────┐     ┌┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┐
   │ HUMAN HANDOFF   │     │ SHELL EXECUTION  │  (SCHEDULED — Wave 4; deps
   └─────────────────┘     └──────────────────┘   shipped. Claude-Code-like:
                                                   host default + sandbox flip)

   ┌─────────────────┐     ┌──────────────────┐     ┌────────────────────┐
   │ TASK EXECUTION  │────▶│ SUBAGENTS        │     │ SELF-IMPROVING     │
   │ (todo list)     │     │ (spawn children) │     │ MEMORY             │
   └─────────────────┘     └──────────────────┘     └────────────────────┘
        (state-additive)      (uses todos +              (own module +
                               permission propagation)    one graph node)

   ┌─────────────────┐     ┌──────────────────┐
   │ MULTIMODAL INPUT│     │ MESSAGE RETRY    │   (independent, I/O & resilience —
   │ (I/O layer)     │     │ (config + nodes) │    no graph-topology change)
   └─────────────────┘     └──────────────────┘
```

---

## 3. Parallel Tracks (ownership = minimal merge conflict)

Tracks are assigned so that two tracks rarely edit the same file at the same
time. The high-contention files are `graph.py`, `state.py`, and `nodes.py`.

| Track | Theme | Features | Primary files (owned) | Conflict risk |
|-------|-------|----------|------------------------|---------------|
| **A** | I/O & Resilience | Multimodal Input, Message Retry | `main.py`, `cli/chat_once.py`, `config.py`, agent-node body | **Low** — no topology change |
| **B** | Graph Infra | Hooks Framework, HITL plumbing, Tool Permission, Human Handoff | `graph.py`, `app/hooks/`, tool node, new policy files | **High** (serialize within track) |
| **C** | Memory | Self-Improving Memory | `app/memory/`, one new graph node | **Low** — isolated module |
| **D** | Orchestration | Task Execution (todo), Subagents | `app/subagents/`, `app/tasks/`, `state.py` fields, new tools | **Medium** — coordinate `state.py` |

**Rule:** Track B owns `graph.py` topology changes and is internally sequenced
(Hooks → Permission/Handoff). Tracks A, C, D run concurrently with B but
only add *additive* `AgentState` fields and new packages — they never rewire
graph edges. All `state.py` field additions are batched through one coordination
point to avoid reducer collisions.

---

## 4. Phased Execution Plan

### Wave 0 — Shared Foundations (unblocks the rest)
Build the two cross-cutting primitives first so later features plug in cleanly
instead of each re-inventing interception and human-in-the-loop.

1. **Hooks Framework** (Track B)
2. **HITL Interrupt Plumbing** (Track B) — the shared interrupt/resume helper
   used by both Human Handoff and Tool Permission.

These can be developed in parallel with Wave 1 (below), which has zero
dependency on them.

### Wave 1 — Independent Quick Wins (fully parallel, start immediately)
- **Message Sending Failure Retry** (Track A)
- **Multimodal Input** (Track A)
- **Self-Improving Memory** (Track C) — needs only a post-turn node; can use the
  Hooks framework if ready, else wire a standalone node.

### Wave 2 — Interrupt-Dependent + Orchestration (parallel across tracks)
- **Tool Permission System (MCP)** (Track B) — depends on Wave 0.
- **Human Handoff** (Track B) — depends on Wave 0 HITL plumbing.
- **Task Execution / Todo List** (Track D) — depends only on `state.py`.

### Wave 3 — Composed Capabilities (depend on Wave 2)
- **Subagents** (Track D) — depends on Task Execution + Permission propagation.

> **Shell Execution is now SCHEDULED.** Its deferral preconditions (Tool
> Permission F6, Hooks F4/F1, HITL F2) have all shipped, so F10 moves into Wave 4.
> The design was re-scoped to a **Claude-Code-like** capability: host execution by
> default, gated by the permission system + HITL, with a config flip to a secure
> sandboxed shell. See [`docs/planning/10-shell-execution.md`](docs/planning/10-shell-execution.md).

```
Time →
Wave 0:  [Hooks] [HITL plumbing] ──────────────┐
Wave 1:  [Retry] [Multimodal] [Self-Improving Memory]   (parallel, no deps)
Wave 2:                 [Tool Permission] [Human Handoff] [Task/Todo]
Wave 3:                          [Subagents]
Wave 4:                                   [Shell Execution]   (deps shipped)
```

---

## 5. Feature Cards

Each card: **Goal · Codebase impact · Files touched · Approach · Depends on ·
Parallel-safe · Risks · Acceptance · Size.**

---

### F1 — Message Sending Failure Retry  *(Track A · Wave 1)*

- **Goal:** Survive transient OpenRouter/network failures (timeouts, 429, 5xx)
  with bounded exponential backoff instead of surfacing an error turn.
- **Codebase impact:** Low, localized. The agent node already handles
  `finish_reason == "error"` and empty replies
  ([nodes.py:142-166](app/graph/nodes.py)); this adds the *transport* retry layer
  beneath it.
- **Files:** [config.py](app/core/config.py) (`get_llm` — attach retry),
  [nodes.py](app/graph/nodes.py) (wrap `llm_with_tools.invoke`).
- **Approach:** Use LangChain's `.with_retry(stop_after_attempt=…,
  wait_exponential_jitter=True, retry_if_exception_type=(...))` on the
  `ChatOpenAI` instance in `get_llm`. Classify retryable exceptions (httpx
  timeout, `RateLimitError`, 5xx) vs terminal (auth, 400). Make attempt count +
  base delay config-driven via a new `retry:` block in `meta.yaml` or env
  (`OPENROUTER_MAX_RETRIES`). Keep the existing empty/error fallback as the
  last-resort net after retries exhaust.
- **Depends on:** Nothing.
- **Parallel-safe:** Yes — only `config.py` + agent-node body.
- **Risks:** Double-billing on non-idempotent retries (low for chat
  completions); retry storms under sustained outage → cap total wall-clock.
- **Acceptance:** Injected 429/timeout recovers within N attempts; terminal 400
  fails fast; Langfuse trace shows retry spans.
- **Size:** S.

---

### F2 — Multimodal Input  *(Track A · Wave 1)*

- **Goal:** Accept images (and later audio/PDF) alongside text in a turn, sent
  as multimodal content blocks to vision-capable models.
- **Codebase impact:** Low on the graph; the message-content path already
  tolerates block lists — [`extract_text`](app/graph/state.py) skips non-text
  blocks, and the agent node passes content through untouched.
- **Files:** [main.py](app/main.py) + [cli/chat_once.py](app/cli/chat_once.py)
  (input parsing → build `HumanMessage` with content blocks),
  [config.py](app/core/config.py) (model capability check via
  [model_specs.py](app/core/model_specs.py) `supports_parameter`-style guard),
  optionally [guardrails](app/guardrails/) (image-aware input guard later).
- **Approach:** Extend the CLI input to accept attachment syntax
  (`/img <path>`, drag-drop path, or `--attach`). Build LangChain multimodal
  content: `[{"type":"text",...},{"type":"image_url","image_url":{"url":
  data-uri}}]`. Add a `supports_multimodal(model)` gate in `model_specs.py`;
  refuse/transcode gracefully when the agent's model is text-only. Telegram
  channel already downloads attachments (`download_attachment`) — reuse that path
  for the MCP/Telegram entry point.
- **Depends on:** Nothing (model must be vision-capable — config concern).
- **Parallel-safe:** Yes — I/O layer + capability table; no topology change.
- **Risks:** Token blow-up from large images (coordinate with compaction's
  `max_tool_message_tokens` philosophy — cap encoded size); model-capability
  drift.
- **Acceptance:** An image+text turn reaches a vision model and gets a grounded
  answer; text-only model degrades with a clear message; size cap enforced.
- **Size:** M.

---

### F3 — Self-Improving Memory  *(Track C · Wave 1)*

- **Goal:** Move from append-only memory to a memory that **deduplicates,
  consolidates, supersedes stale facts, and reflects** after turns — raising
  precision of the injected `Long-term memories` block.
- **Codebase impact:** Today [store.py](app/memory/store.py) is a thin
  `put`/`search`; `load_memories` returns raw strings injected verbatim
  ([nodes.py:104-105](app/graph/nodes.py)). This is the weakest current piece and
  is self-contained.
- **Files:** [store.py](app/memory/store.py) (richer schema: id, content,
  embedding, salience, created/updated, supersedes), new
  `app/memory/reflection.py` (consolidation LLM pass), one new graph node in
  [graph.py](app/graph/graph.py) (post-turn `reflect_memory`), small change in
  [nodes.py](app/graph/nodes.py) `save_memory` tool.
- **Approach:** (1) Upgrade stored value to structured records keyed in the same
  `("memory", user_id, agent_id)` namespace. (2) On `save_memory`, embed and
  check semantic near-duplicates → merge/update instead of blind append. (3) Add
  a periodic **reflection node** (every K turns or via Hooks `post_turn`) that
  uses a clean summary-style LLM (mirror [`get_summary_llm`](app/core/config.py))
  to consolidate, rank by salience, and prune. (4) `load_memories` returns
  top-N by salience/recency rather than everything.
- **Depends on:** Nothing hard; *optionally* rides the Hooks framework
  (`post_turn`) — wire standalone node first, migrate to a hook later.
- **Parallel-safe:** Yes — owns `app/memory/`; the single graph edge it adds is
  coordinated with Track B (one append, no rewire).
- **Risks:** Reflection cost/latency (gate frequency); over-aggressive pruning
  losing facts (keep an audit/superseded log, never hard-delete first).
- **Acceptance:** Duplicate facts collapse; contradictory new fact supersedes
  old; injected memory block stays bounded and high-signal across long sessions.
- **Size:** L.

---

### F4 — Hooks Framework  *(Track B · Wave 0, foundation)*

- **Goal:** A declarative lifecycle-interception layer
  (`session_start`, `pre_turn`, `post_turn`, `pre_tool`, `post_tool`,
  `pre_model`, `post_model`) that other features (permission, shell audit, memory
  reflection, retry telemetry) plug into instead of hard-wiring the graph.
- **Codebase impact:** Cross-cutting — wraps the agent node and tool node. This
  is why it is built **first**: it establishes the wrapping pattern so later
  graph-touching features add a hook registration, not a new edge each.
- **Files:** new `app/hooks/` package (`registry.py`, `models.py`,
  `runner.py`), [graph.py](app/graph/graph.py) (invoke hook runner around
  `agent_node` / `dynamic_tool_node`), [nodes.py](app/graph/nodes.py) (hook
  points inside the tool dispatch loop), per-agent `hooks.yaml` resolved by
  [agent_profiles.py](app/core/agent_profiles.py) (mirror the existing
  `load_tool_policy` / `load_policies` pattern).
- **Approach:** Define a `Hook` protocol with `event`, `matcher` (tool/namespace
  glob), and a callable returning an `allow | deny | modify | interrupt`
  decision. `HookRunner` executes registered hooks for an event in order and
  short-circuits on `deny`/`interrupt`. Hooks may be Python callables or shell
  commands (so this also seeds Shell tooling auditing). Resolve hook config per
  profile, identical to the four existing config loaders.
- **Depends on:** Nothing.
- **Parallel-safe:** Within Track B it is **first**; other tracks don't touch
  it. Additive to graph (wraps existing nodes; no edge removal).
- **Risks:** Wrapping the hot path adds latency (keep no-op fast path when no
  hooks registered); ordering/precedence bugs (define deterministic order).
- **Acceptance:** A registered `pre_tool` hook can block/modify a tool call; a
  `post_turn` hook fires once per turn; zero overhead when unconfigured.
- **Size:** L.

---

### F5 — HITL Interrupt Plumbing  *(Track B · Wave 0, foundation)*

- **Goal:** One reusable interrupt/resume mechanism (LangGraph
  `interrupt()` + `Command(resume=…)`) consumed by both Tool Permission and
  Human Handoff, plus the CLI loop changes to surface and answer interrupts.
- **Codebase impact:** Moderate. The checkpointer already persists state across
  interrupts; the missing piece is the **driver loop**. `graph.ainvoke` in
  [main.py:74](app/main.py) must detect `__interrupt__` and prompt for resume.
- **Files:** [main.py](app/main.py) + [cli/chat_once.py](app/cli/chat_once.py)
  (interrupt-aware invoke loop; `chat_once` needs a resume contract or
  auto-deny), new `app/graph/interrupts.py` (helpers: raise typed interrupts,
  shape resume payloads), [state.py](app/graph/state.py) (optional
  `pending_interrupt` field).
- **Approach:** Wrap the invoke in a loop: if result contains interrupts, render
  the request, collect a human decision, re-invoke with `Command(resume=...)`.
  Define a typed interrupt payload (`kind`, `reason`, `payload`) so permission
  and handoff share rendering/resume code. For non-interactive `chat_once`,
  default policy = deny/queue.
- **Depends on:** Nothing (checkpointer exists).
- **Parallel-safe:** Track-B-internal; pairs with Hooks. Other tracks unaffected.
- **Risks:** Interrupts + compaction/checkpoint round-trip ordering; ensure the
  reprompt/empty-reply machinery doesn't fight interrupts.
- **Acceptance:** A graph node can interrupt; CLI prompts; resume continues the
  same thread with state intact across process restart.
- **Size:** M.

---

### F6 — Tool Permission System (MCP)  *(Track B · Wave 2)*

- **Goal:** Gate tool calls — especially MCP and other side-effecting tools —
  behind a policy that can `allow` / `deny` / `ask` (human approval) per
  tool/namespace, with allow-once / allow-always memory.
- **Codebase impact:** Centered on `make_dynamic_tool_node`
  ([nodes.py:217-302](app/graph/nodes.py)) — the single choke point where every
  tool is dispatched. MCP tools already carry a namespace
  ([bootstrap.py](app/tools/bootstrap.py)), giving a natural permission key.
- **Files:** [nodes.py](app/graph/nodes.py) (permission check before
  `await tool.ainvoke`), new per-agent `permissions.yaml`
  (allow/deny/ask lists by `namespace:tool` glob) loaded via
  [agent_profiles.py](app/core/agent_profiles.py), [state.py](app/graph/state.py)
  (`tool_permissions` granted-this-thread set), reuses **F4 Hooks** (`pre_tool`)
  and **F5 HITL** (the `ask` path interrupts for approval). Extends the existing
  `denylist` concept already in [meta_tools.py](app/tools/meta_tools.py)/tool
  policy into a richer model.
- **Approach:** Implement permission as a `pre_tool` hook returning
  `allow|deny|ask`. `ask` raises the shared HITL interrupt; on approval,
  optionally persist `allow-always` into `tool_permissions` (thread) or the
  store (durable per user/agent). `deny` returns an error `ToolMessage` (same
  shape as the existing "not active" path). Default-deny for `shell` and any
  tool flagged dangerous.
- **Depends on:** F4 Hooks, F5 HITL plumbing.
- **Parallel-safe:** Built after Wave 0 within Track B; coordinate the
  `state.py` field addition with Track D's todo fields (single batch).
- **Risks:** Approval fatigue (support allow-always + sensible defaults);
  bypass via raw vs qualified tool names — enforce on the resolved qualified name
  (`invoke_name_map` already normalizes these).
- **Acceptance:** An `ask` tool prompts and only runs on approval; `deny`
  blocks with a clean message; allow-always skips future prompts; MCP namespace
  globs work.
- **Size:** L.

---

### F7 — Human Handoff  *(Track B · Wave 2)*

- **Goal:** Let the agent (or a guardrail/policy) escalate a conversation to a
  human operator — pause, notify, accept a human-authored reply, then resume.
- **Codebase impact:** Moderate; reuses F5 plumbing. A new `request_handoff`
  core tool + an escalation route. Naturally complements guardrails
  ([guardrails/nodes.py](app/guardrails/nodes.py)) which already short-circuit to
  refusals — handoff is the "route to human" alternative to a flat refusal.
- **Files:** new `request_handoff` tool (register like memory tools in
  [bootstrap.py](app/tools/bootstrap.py)), [graph.py](app/graph/graph.py)
  (handoff branch / interrupt), [state.py](app/graph/state.py)
  (`handoff_active`, `handoff_reason`), [main.py](app/main.py) (render handoff,
  inject human reply via resume), optional Telegram/PushNotification surface for
  the operator.
- **Approach:** The tool (or a guardrail category like "self-harm/financial")
  triggers the shared HITL interrupt with `kind=handoff`. The driver notifies a
  human (CLI prompt now; PushNotification/Telegram later), collects the reply,
  and resumes with the human message appended as the assistant turn. Track
  handoff state so subsequent turns know a human is in the loop.
- **Depends on:** F5 HITL plumbing (hard). Soft synergy with guardrails.
- **Parallel-safe:** Concurrent with F6 inside Track B *after* Wave 0, but both
  edit `nodes.py`/`graph.py` — sequence F6 then F7, or split files carefully.
- **Risks:** Operator-availability/timeout (define fallback when no human
  answers); double-routing with guardrail refusals (decide precedence).
- **Acceptance:** Agent escalates → conversation pauses → human reply is
  injected → thread resumes with context; works across `--thread` resume.
- **Size:** M.

---

### F8 — Task Execution (Todo List)  *(Track D · Wave 2)*

- **Goal:** Give the agent an explicit plan/todo structure it can create, update,
  and execute step-by-step — improving multi-step reliability and enabling
  Subagents to consume tasks.
- **Codebase impact:** Mostly additive state + new tools; no topology rewrite.
  Mirrors the Deep Agents `TodoList` pattern (the project ships
  `langchain-skills:deep-agents-orchestration` knowledge).
- **Files:** [state.py](app/graph/state.py) (`todos: list[Todo]` with an
  appropriate reducer), new `app/tasks/` package + todo tools
  (`write_todos`, `update_todo`) registered as core/meta tools in
  [bootstrap.py](app/tools/bootstrap.py), agent-node prompt addition in
  [nodes.py](app/graph/nodes.py) (surface current todos like memory/summary are
  injected today).
- **Approach:** Add a `todos` field with a merge reducer (replace-by-id).
  Provide tools to write/update the list; inject the active todo list into the
  system prompt next to the existing memory/summary blocks
  ([nodes.py:112-124](app/graph/nodes.py)). Optionally add a lightweight planner
  node, but tool-driven todos keep topology unchanged (lower risk).
- **Depends on:** Only `state.py` (coordinate field batch with F6).
- **Parallel-safe:** Yes — Track D owns `app/tasks/`; the single `state.py`
  field + prompt block are coordinated.
- **Risks:** Reducer collision if multiple features add `state` fields
  unbatched; prompt bloat (cap injected todo size).
- **Acceptance:** Agent plans a multi-step task, marks steps done across turns,
  and the list survives checkpoint resume.
- **Size:** M.

---

### F9 — Subagents  *(Track D · Wave 3)*

- **Goal:** Let the main agent spawn specialized child agents to handle subtasks
  in isolated context, returning results to the parent.
- **Codebase impact:** High but well-bounded by existing abstractions — every
  agent is already a self-contained `AgentProfile` + compiled graph
  ([agent_profiles.py](app/core/agent_profiles.py),
  [graph.py](app/graph/graph.py) `build_graph`). A subagent = a child
  `build_graph` invocation behind a tool.
- **Files:** new `app/subagents/` (spawn orchestration), a `spawn_subagent`
  tool registered in [bootstrap.py](app/tools/bootstrap.py),
  [state.py](app/graph/state.py) (subagent results channel),
  reuse [agent_profiles.py](app/core/agent_profiles.py) to pick the child
  profile, and **propagate F6 permissions** so children inherit/restrict tool
  rights. Memory isolation already exists via the `("memory", user_id,
  agent_id)` keying.
- **Approach:** A `spawn_subagent(agent_id, task)` tool builds (or reuses a
  cached) child graph for the named profile, runs it on a fresh thread with the
  task (ideally a todo item from F8), and returns the final message to the parent
  as a `ToolMessage`. Run children via `ainvoke` (the tool node is already
  async). Enforce depth limit + permission inheritance so a child can't exceed
  the parent's tool rights.
- **Depends on:** F8 Task Execution (tasks to delegate), F6 Tool Permission
  (rights propagation). Soft: F4 Hooks (subagent lifecycle telemetry).
- **Parallel-safe:** Track D, but **after** Wave 2 (needs F8 + F6).
- **Risks:** Runaway recursion/cost (hard depth + spawn caps); checkpointer
  thread proliferation (namespace child threads); permission escalation (inherit,
  never widen).
- **Acceptance:** Parent delegates a subtask to a `researcher` child, gets a
  result back, respects depth/permission limits, and stays cost-bounded.
- **Size:** XL.

---

### F10 — Shell Execution  *(SCHEDULED — Wave 4; deps shipped)*

> **Status: scheduled.** Deferral preconditions met (F6 Permission, F4/F1 Hooks,
> F2 HITL all shipped). Re-scoped to a **Claude-Code-like** capability per user
> decision: host execution by default, config flip to a secure sandboxed shell.
> Full plan: [`docs/planning/10-shell-execution.md`](docs/planning/10-shell-execution.md).

- **Goal:** A `run_shell` tool that runs real shell commands **on the host by
  default** (project root, pipelines on), gated by the permission system + HITL,
  with a config flip (`mode: sandbox`) routing execution through a pluggable
  sandbox launcher (Docker/WSL/nsjail).
- **Gating:** Permission-system primary (F6 ask/allow/deny + HITL). F6 already
  ships `dangerous_default_deny=["shell:*"]`, so registering under the `shell`
  namespace (`shell:run_shell`) is default-deny-unless-allowlisted for free.
  Optional per-agent regex allowlist; always-on hardcoded denylist backstop.
- **Files:** `app/tools/shell.py` + `shell_models.py` (NEW), `shell_audit.py`
  (NEW), `app/agents/<id>/shell_policy.yaml` (NEW, `enabled:false`),
  `load_shell_config()` in [config.py](app/core/config.py) +
  [agent_profiles.py](app/core/agent_profiles.py), conditional registration in
  [bootstrap.py](app/tools/bootstrap.py) under `shell` ns, `permissions.yaml`
  allow+ask recipe, `hooks.yaml` audit entries. **No graph/node change** — the
  inline F6 gate + pre/post_tool hooks already wrap every call.
- **Approach:** Async subprocess tool with timeout, process-tree kill, output cap
  (twice), env scrubbing, optional cwd confinement, and a `ShellGate` backstop.
  Pluggable executor: host (`create_subprocess_shell`) vs sandbox (launcher prefix
  + `create_subprocess_exec`) behind the same `GateDecision`.
- **Depends on:** F6 Tool Permission (SHIPPED), F4/F1 Hooks (SHIPPED), F2 HITL
  (SHIPPED). All present on the current branch.
- **Risks:** Host blast radius is by design (Claude-Code trust model = human
  approves). Mitigated by HITL approval, denylist backstop, env scrub, timeout,
  audit. Containment is the opt-in `mode: sandbox`.
- **Acceptance:** Default off; permission-gated; host + sandbox execution both
  work; timeout/size-bounded; denylist enforced; fully audited; secrets not
  leaked; cross-platform; zero regression when disabled.
- **Size:** M (code) / L (hardening + sandbox + review). Four phases.

---

## 6. Cross-Cutting Concerns

- **Deployment target — both, dev-first:** Build and validate every feature in
  Dev mode (`SqliteSaver` + `SqliteStore` + FAISS), but design state shape,
  interrupt payloads (F5), durable permissions (F6), and memory records (F3) so
  they carry unchanged to Prod (`PostgresSaver`/`PostgresStore`/PGVector) — the
  store/checkpointer split in [store.py](app/memory/store.py) /
  [checkpointer.py](app/memory/checkpointer.py) already abstracts the backend.
  Multi-operator Human Handoff (F7) is a Prod-only capability; in Dev the same
  interrupt resumes in-process. Accept the small abstraction cost of not binding
  to SQLite-specific behavior.
- **`state.py` coordination point:** F3, F6, F8, F9 all add `AgentState` fields.
  Batch these additions through one PR/owner to avoid reducer/merge collisions.
  New fields needing custom merge (like `todos`, `tool_permissions`) follow the
  `active_tools` / `_merge_unique` precedent.
- **Config loader symmetry:** Every new policy file (`hooks.yaml`,
  `permissions.yaml`, `retry`) must follow the established
  [agent_profiles.py](app/core/agent_profiles.py) per-file-fallback pattern and
  add a `load_*` to [config.py](app/core/config.py) — keep the four-loader
  symmetry.
- **Compaction interaction:** Interrupts (F5/F6/F7) and new injected prompt
  blocks (F3 memory, F8 todos) ride alongside the compaction summary
  ([nodes.py:119-126](app/graph/nodes.py)). Verify token accounting in
  [compaction/window.py](app/compaction/window.py) still holds with the new
  fixed prompt additions.
- **Guardrails interaction:** Human Handoff (F7) overlaps with the guardrail
  refusal path ([guardrails/nodes.py](app/guardrails/nodes.py)); define
  precedence (escalate vs refuse).
- **Observability:** Every feature should emit Langfuse spans (handler already
  wired in [main.py:33-38](app/main.py)) — retries, permission decisions,
  handoffs, subagent runs, hook firings.
- **Testing:** Mirror existing test entry points
  ([cli/run_scenarios.py](app/cli/run_scenarios.py), `mypy .`). Each interrupt-
  based feature needs a resume test; permission/shell need an explicit
  default-deny test.

---

## 7. Sequencing Summary

| Order | Feature | Track | Wave | Hard deps | Size |
|-------|---------|-------|------|-----------|------|
| 1 | Hooks Framework | B | 0 | — | L |
| 1 | HITL Interrupt Plumbing | B | 0 | — | M |
| 1 | Message Retry | A | 1 | — | S |
| 1 | Multimodal Input | A | 1 | — | M |
| 1 | Self-Improving Memory | C | 1 | — (soft: Hooks) | L |
| 2 | Tool Permission (MCP) | B | 2 | Hooks, HITL | L |
| 2 | Human Handoff | B | 2 | HITL | M |
| 2 | Task Execution (Todo) | D | 2 | — (state batch) | M |
| 3 | Subagents | D | 3 | Task, Permission | XL |
| 4 | Shell Execution | B | 4 | Permission, Hooks, HITL (all shipped) | M/L |

**Parallel start (day one):** Hooks + HITL (B), Retry + Multimodal (A),
Self-Improving Memory (C) — five workstreams with no cross-dependencies.
Task Execution (D) can also start immediately since it only needs a coordinated
`state.py` field. Permission, Handoff, Subagents, and Shell join as their
dependencies land.
