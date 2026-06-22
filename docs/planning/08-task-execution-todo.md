# Task Execution / Todo List Plan

> Plan **08** · Track **D** (Orchestration) · Wave **2** · Size **M**
> Hard deps: none beyond a coordinated `app/graph/state.py` field batch.
> Consumed by: [09 — Subagents](09-subagents.md) (delegates todo items as subtasks).

## Context

The agent has no explicit, durable notion of *a plan*. Multi-step work today lives
only in the rolling `messages` transcript and the model's own working memory of it.
That has three failure modes on long, multi-step tasks:

1. **Plan drift / dropped steps** — across several tool turns (and especially across
   a compaction that summarizes older messages) the model forgets a step it intended
   to do, or silently re-does one. There is no first-class structure that says "these
   are the steps, this one is in progress, these are done."
2. **No machine-readable task surface** — nothing downstream can read "what is the
   agent trying to do, step by step." [09 — Subagents](09-subagents.md) needs exactly
   this: a `spawn_subagent(agent_id, task)` call wants to delegate **a todo item** as
   the child's task, and mark it `done` when the child returns.
3. **Opaque progress** — the operator/CLI sees only prose; there is no rendered
   checklist of where the agent is in a plan.

This plan adds an explicit **todo list** the agent creates and updates through tools,
carried in `AgentState` so it **persists via the checkpointer** (Sqlite dev /
Postgres prod) and survives `--thread` resume — no backend-specific work, because it
rides the same state-serialization path as `messages`, `active_tools`, and
`running_summary`.

### The enabling observation (the pattern we copy)

The agent node already injects two pieces of *out-of-band context* into the **system
prompt** — not into the `messages` list — exactly so they survive trimming and the
checkpoint round-trip:

```python
# app/graph/nodes.py:104-124  (today)
memories = load_memories(store, user_id, agent_id)
memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."
prompt = BASE_SYSTEM.format(
    memories=memory_str, namespaces=namespace_str, soul_prompt=soul.strip()
)
...
summary = state.get("running_summary", "")
if summary:
    prompt = prompt + "\n\n## Summary of earlier conversation\n" + summary
```

We adopt the **identical shape** for the todo list: it lives in `state`, and a
rendered view of it is appended to the system prompt next to the memory and summary
blocks. The model never has to scroll the transcript to recall its plan — the current
list is always at the top of context, freshly rendered each turn from the canonical
state. This reuses a pattern already proven twice in the codebase (memory injection,
compaction summary injection).

### Reference model: Deep Agents `TodoList`

This is a direct port of the **Deep Agents `TodoList` planning pattern** (the project
ships the `langchain-skills:deep-agents-orchestration` knowledge). In Deep Agents the
`write_todos` tool maintains a planning checklist in agent state that the model reads
and rewrites as it executes; the list is purely a **reasoning/coordination aid**, not
an execution engine. We keep that philosophy: todos *structure* the agent's plan and
*surface* it to the prompt, but the LLM remains the executor — there is no separate
scheduler. The two divergences from the upstream pattern are deliberate and
codebase-driven:

- **Replace-by-id reducer** instead of whole-list replacement, so a tool call can
  flip one item's status without re-emitting the entire list (and so [09](09-subagents.md)
  can mark a single delegated item `done` without racing the rest).
- **System-prompt injection** of the rendered list (mirroring memory/summary), rather
  than relying on the tool's return value alone to keep the list in context.

## Key Abstraction(s)

### `Todo` — the task record

A single, precisely-specified schema, because **[09 — Subagents](09-subagents.md)
consumes `Todo` items as delegated tasks** and must rely on these fields:

```python
# app/tasks/models.py
from typing import Literal
from typing_extensions import TypedDict

TodoStatus = Literal["pending", "in_progress", "done", "cancelled"]

class Todo(TypedDict, total=False):
    id: str                 # stable unique id (assigned by write_todos if omitted)
    content: str            # the task, imperative ("Fetch the Q3 revenue figures")
    status: TodoStatus      # lifecycle state; default "pending"
    # --- optional, populated by/for plan 09 (Subagents) ---
    result: str             # short outcome note when status reaches done/cancelled
    agent_id: str           # if delegated, the child profile that owns this item
```

- `id` is the **reducer key** (replace-by-id). It is a stable string; `write_todos`
  assigns one (`t1`, `t2`, … or a short uuid) for any item the model supplies without
  an id, so the model can create items without inventing ids.
- `status` is a closed enum of four states. `in_progress` should hold for **at most
  one** item at a time by convention (enforced softly in the prompt, not the reducer —
  the reducer stays mechanical). `cancelled` is distinct from `done` so a dropped step
  is auditable.
- `result` and `agent_id` are *reserved for plan 09*: when a subagent is spawned for a
  todo, [09](09-subagents.md) sets `agent_id` to the child profile and writes a short
  `result` when the child returns. They are `total=False` optional now so adding them
  is non-breaking; this plan ships them in the schema so 09 needs **no second state
  migration**.

### `_merge_todos` — the reducer (mirrors `_merge_unique` / `ReplaceActiveTools`)

`active_tools` already establishes the exact precedent: a custom list reducer that
normally **merges** incremental updates, plus a sentinel dataclass that signals **full
replacement**. We mirror it one-for-one:

```python
# app/graph/state.py  (today, for active_tools)
@dataclass
class ReplaceActiveTools:
    tools: list[str]

def _merge_unique(old, new):
    if isinstance(new, ReplaceActiveTools):
        return [t for t in new.tools if isinstance(t, str)]
    ...
```

The todo analogue uses **id as the merge key** (active_tools merges by string value;
todos merge by `id`):

```python
# app/tasks/reducer.py
from dataclasses import dataclass
from app.tasks.models import Todo

@dataclass
class ReplaceTodos:
    """Full-list replacement, bypassing the per-id merge.

    Used by write_todos when the model rewrites the whole plan (Deep-Agents style),
    and to clear the list. Mirrors ReplaceActiveTools for active_tools.
    """
    todos: list[Todo]

def _merge_todos(old: list[Todo], new: "list[Todo] | ReplaceTodos") -> list[Todo]:
    """Replace-by-id reducer for the todo list.

    - ReplaceTodos(...) → return its list verbatim (full plan rewrite / clear).
    - list[Todo]        → upsert each by `id`: an incoming item with an existing
                          id overwrites that item in place (preserving order);
                          a new id is appended. Items already present and not
                          mentioned are left untouched.
    Mirrors _merge_unique's accept-list-or-sentinel contract.
    """
    if isinstance(new, ReplaceTodos):
        return [t for t in new.todos if isinstance(t, dict) and t.get("id")]
    by_id = {t["id"]: i for i, t in enumerate(old) if t.get("id")}
    result = list(old)
    for item in new:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        tid = item["id"]
        if tid in by_id:
            merged = {**result[by_id[tid]], **item}   # field-level patch
            result[by_id[tid]] = merged
        else:
            by_id[tid] = len(result)
            result.append(item)
    return result
```

Two write paths, both keyed off the reducer:

- **`write_todos(todos)`** emits `ReplaceTodos([...])` — the model (re)states the whole
  plan. This is the Deep-Agents call shape and the common case when planning starts.
- **`update_todo(id, status, …)`** emits a single-item list `[{"id": id, "status": …}]`
  — a field-level patch that flips one item without disturbing the rest. This is the
  path [09](09-subagents.md) uses to mark a delegated item `done`.

Keeping both behind one reducer means there is **one source of truth** for the merge
rule and no second code path to keep consistent — exactly the `_merge_unique` /
`ReplaceActiveTools` arrangement.

## Architecture

**Topology is unchanged.** This is the recommended (lower-risk) tool-driven approach
from the roadmap card: no new graph node, no edge rewiring. Todos flow entirely
through the existing `agent ↔ tools` loop and the system-prompt injection point.

```
                        (prompt now also carries the rendered todo list)
                                          │
 START → [input_guard]? → [compaction]? → agent ──[tool_calls]──► tools ──► agent
                                            │  ▲                     │
                                            │  └─ write_todos /  ────┘
                                            │     update_todo emit
                                            │     Command(update={"todos": …})
                                            │     via _merge_todos reducer
                                            │
                                            └──[done]──► [output_guard]? ──► END

 state.todos ──(_merge_todos: replace-by-id)──► persisted by checkpointer
        │                                          (Sqlite dev / Postgres prod)
        └──► rendered into system prompt each turn (next to memory + summary)
                                          ▲
                          survives --thread resume + compaction
```

Why no planner node (the option the card flags as "optional"):

- A planner node would change topology and re-open the conditional-routing surface
  that guardrails + compaction already share (`route_after_input_guard`, the
  `agent_paths` dict, the `entry_target` chaining in `graph.py:257-280`). That is the
  high-contention zone the roadmap explicitly serializes Track B around.
- Tool-driven todos keep **all** of this plan additive: new state field + new tools +
  a prompt block. Track D never touches a graph edge — matching the roadmap's
  parallel-safety contract for Wave 2.

**Decision: tool-driven, no planner node.** (Planner node noted as a future option in
Phased rollout, Phase 4.)

### Where the write actually happens (reuse, no new dispatch code)

`write_todos` / `update_todo` are **state-mutating tools** that return a
`Command(update=…)` — the exact pattern `load_tools` / `unload_tools` already use in
`app/tools/meta_tools.py`. The existing `make_dynamic_tool_node` already knows how to
collect `Command` updates from a tool result and merge them into state:

```python
# app/graph/nodes.py:285-302  (today — already handles our case)
if isinstance(result, Command):
    cmd_update = result.update or {}
    out_messages.extend(cmd_update.get("messages", []))
    for k, v in cmd_update.items():
        if k != "messages":
            state_update[k] = v       # ← "todos" rides here, hits _merge_todos
else:
    ...
if state_update:
    return Command(update={**state_update, "messages": out_messages})
```

So `state_update["todos"]` flows straight through the reducer with **zero changes to
the tool node**. This is why the feature is M-sized: it plugs into two existing
mechanisms (the `Command(update=…)` tool pattern and system-prompt injection) and adds
no machinery of its own.

## New / Changed Files

```
app/tasks/                          # NEW package (Track D owns it)
  __init__.py                       # re-exports Todo, ReplaceTodos, make_todo_tools, render_todos
  models.py                         # Todo TypedDict + TodoStatus literal
  reducer.py                        # ReplaceTodos sentinel + _merge_todos
  tools.py                          # make_todo_tools(): write_todos, update_todo (Command-returning)
  render.py                         # render_todos(todos, cap) -> str  (prompt block, size-capped)

app/graph/state.py                  # + todos: Annotated[list[Todo], _merge_todos]
app/graph/nodes.py                  # agent_node injects rendered todos into the system prompt
app/tools/bootstrap.py              # register write_todos / update_todo into the registry ("tasks" ns)

app/agents/<agent_id>/tool_policy.yaml   # add the two todo tools to core_tools (per agent)

tests/test_tasks.py                 # reducer, tools, render, persistence, prompt injection
```

### `app/tasks/models.py`

```python
from typing import Literal
from typing_extensions import TypedDict

TodoStatus = Literal["pending", "in_progress", "done", "cancelled"]

class Todo(TypedDict, total=False):
    id: str
    content: str
    status: TodoStatus
    result: str       # reserved for plan 09 (subagent outcome note)
    agent_id: str     # reserved for plan 09 (delegated child profile)
```

### `app/tasks/reducer.py`

`ReplaceTodos` + `_merge_todos` exactly as in *Key Abstractions* above. It imports
`Todo` from `models.py` and nothing from the graph layer, so it stays a leaf module
(no import cycle with `state.py`).

### `app/tasks/render.py` — the prompt block (size-capped)

```python
from app.tasks.models import Todo

_STATUS_GLYPH = {
    "pending": "[ ]",
    "in_progress": "[~]",
    "done": "[x]",
    "cancelled": "[-]",
}

def render_todos(todos: list[Todo], max_items: int = 50, max_chars: int = 2000) -> str:
    """Render the todo list for the system prompt. Returns "" when empty.

    Caps both item count and total characters so a runaway plan can't bloat the
    prompt (and skew compaction's token accounting). Mirrors the chars-budget
    discipline of _cap_tool_text in app/graph/nodes.py.
    """
    if not todos:
        return ""
    lines: list[str] = []
    for t in todos[:max_items]:
        glyph = _STATUS_GLYPH.get(t.get("status", "pending"), "[ ]")
        line = f"{glyph} ({t.get('id','?')}) {t.get('content','').strip()}"
        if t.get("status") in ("done", "cancelled") and t.get("result"):
            line += f"  — {t['result']}"
        lines.append(line)
    if len(todos) > max_items:
        lines.append(f"... (+{len(todos) - max_items} more not shown)")
    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[:max_chars] + "\n... (todo list truncated)"
    return block
```

### `app/tasks/tools.py` — the two tools (Command-returning, mirrors `meta_tools.py`)

```python
from __future__ import annotations
import uuid
from typing import Annotated

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from app.tasks.models import Todo, TodoStatus
from app.tasks.reducer import ReplaceTodos

_VALID_STATUS = {"pending", "in_progress", "done", "cancelled"}

def make_todo_tools() -> list:
    @tool
    def write_todos(
        todos: list[dict],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command:
        """Create or fully rewrite the task plan as a checklist.

        Pass the WHOLE plan as a list of items, each {"content": str,
        "status": "pending|in_progress|done|cancelled"}. Omit "id" to have one
        assigned. Use this to lay out a multi-step task before starting, and to
        re-plan. Keep at most one item "in_progress". Use update_todo to flip a
        single item's status without resending the whole list."""
        normalized: list[Todo] = []
        for raw in todos:
            status = raw.get("status", "pending")
            if status not in _VALID_STATUS:
                status = "pending"
            item: Todo = {
                "id": str(raw.get("id") or f"t{len(normalized)+1}-{uuid.uuid4().hex[:4]}"),
                "content": str(raw.get("content", "")).strip(),
                "status": status,  # type: ignore[typeddict-item]
            }
            if raw.get("result"):
                item["result"] = str(raw["result"])
            if raw.get("agent_id"):
                item["agent_id"] = str(raw["agent_id"])
            normalized.append(item)
        ack = f"Wrote plan with {len(normalized)} task(s)."
        return Command(update={
            "todos": ReplaceTodos(normalized),     # full replacement → _merge_todos
            "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
        })

    @tool
    def update_todo(
        id: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        status: str = "",
        content: str = "",
        result: str = "",
    ) -> Command:
        """Update ONE task by id without resending the whole plan.

        Typical use: mark a step started (status="in_progress") or finished
        (status="done"), optionally with a short result note. Only the fields you
        pass are changed; the rest of the item and the rest of the list are
        untouched."""
        existing_ids = {t.get("id") for t in state.get("todos", [])}
        if id not in existing_ids:
            return Command(update={"messages": [ToolMessage(
                f"No task with id '{id}'. Use write_todos to (re)create the plan.",
                tool_call_id=tool_call_id, status="error")]})
        patch: Todo = {"id": id}
        if status:
            patch["status"] = (status if status in _VALID_STATUS else "pending")  # type: ignore[typeddict-item]
        if content:
            patch["content"] = content.strip()
        if result:
            patch["result"] = result.strip()
        ack = f"Updated task {id}" + (f" → {patch.get('status')}" if status else "") + "."
        return Command(update={
            "todos": [patch],                      # single-item list → per-id merge
            "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
        })

    return [write_todos, update_todo]
```

Notes:
- `write_todos` does **not** read state (it replaces the plan), so it omits
  `InjectedState` — just like a fresh write. `update_todo` **does** take
  `InjectedState` to validate the id, mirroring `load_tools` reading `active_tools`
  from `state` in `app/tools/meta_tools.py:53-62`.
- Both return `Command(update=…)` with a `messages` ack, so the multi-call merge in
  `make_dynamic_tool_node` (`app/graph/nodes.py:285-302`) answers every `tool_call_id`
  and applies the `todos` update in one pass — no special handling.

### `app/graph/state.py` — the one field (batched with plan 06)

```python
# add near the active_tools reducer imports
from app.tasks.reducer import _merge_todos          # noqa: keeps state.py the wiring point
from app.tasks.models import Todo

class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    # NEW (plan 08): explicit task plan; replace-by-id reducer, persisted by checkpointer
    todos: Annotated[list[Todo], _merge_todos]
```

`todos` is a list of plain dicts (TypedDict) → JSON-serializable → survives the
SqliteSaver/PostgresSaver checkpoint round-trip unchanged, so **resuming a thread
(`--thread`) restores the plan**. No backend-specific work — identical persistence
path to `messages` / `running_summary`.

> **Coordination (state.py contention):** plans 05, 06, 08, 09 all add `AgentState`
> fields. Add `todos` in the **same batch** as plan 06's `tool_permissions` field so
> the two custom-merge fields land together and neither reducer is silently dropped by
> a merge conflict (the README + ROADMAP cross-cutting note). Both follow the
> `active_tools` / `_merge_unique` precedent; keep the reducer functions in their owning
> packages (`app/tasks/`, the permission package) and import them into `state.py`, so
> `state.py` stays a thin wiring point.

### `app/graph/nodes.py` — inject the rendered todos (next to memory + summary)

Insert immediately after the running-summary injection block
(`app/graph/nodes.py:119-124`), so all three out-of-band context blocks sit together:

```python
# after the summary block at nodes.py:122-124
from app.tasks.render import render_todos   # local import keeps nodes.py import-light

todos_block = render_todos(state.get("todos", []))
if todos_block:
    prompt = prompt + (
        "\n\n## Current task plan\n"
        "Your working checklist. Update it with write_todos/update_todo as you "
        "make progress; keep at most one task in_progress.\n"
        + todos_block
    )
```

Identical mechanism to memory (`nodes.py:104-113`) and summary (`nodes.py:119-124`):
the list rides in the system prompt, outside the trimmable `messages` window, rebuilt
each turn from canonical state. The `render_todos` cap keeps this block bounded so it
does not bloat the prompt or skew compaction's token accounting (see Risks).

### `app/tools/bootstrap.py` — register the tools

```python
def build_local_registry(store: BaseStore) -> ToolRegistry:
    from app.graph.nodes import make_memory_tools
    from app.rag.retriever import make_rag_tools
    from app.tasks.tools import make_todo_tools          # NEW

    registry = ToolRegistry()
    for t in make_rag_tools():
        registry.register(t, "rag")
    for t in make_memory_tools(store):
        registry.register(t, "memory")
    for t in make_todo_tools():                          # NEW
        registry.register(t, "tasks")
    return registry
```

Registered under the `tasks` namespace, exactly as memory tools register under
`memory` and rag tools under `rag` (`app/tools/bootstrap.py:27-32`).

### Config — `app/agents/<agent_id>/tool_policy.yaml`

The todo tools should be **core** (always bound every turn), like the memory tools —
the model must be able to plan without first discovering the tools. Add them to each
agent's `core_tools`:

```yaml
# app/agents/<agent_id>/tool_policy.yaml
core_tools:
  - search_rag
  - search_skills
  - load_skill_ref
  - save_memory
  - write_todos        # NEW (tasks namespace)
  - update_todo        # NEW (tasks namespace)
# search_k / max_active / denylist unchanged
```

`build_graph` resolves core tools via `registry.get(policy["core_tools"])`
(`app/graph/graph.py:212`), so listing them here binds them every turn with no graph
change. An agent that should not plan (e.g. a minimal `researcher` variant) simply
omits them — per-agent, opt-in, matching the per-agent plug-and-play model.

## Integration points (exact file:line references)

| Integration | File:line (today) | Change |
|---|---|---|
| Reducer precedent to mirror | `app/graph/state.py:9-33` (`ReplaceActiveTools`, `_merge_unique`) | Mirror as `ReplaceTodos` / `_merge_todos` in `app/tasks/reducer.py`; key by `id` |
| New state field | `app/graph/state.py:45-54` (`AgentState`) | Add `todos: Annotated[list[Todo], _merge_todos]` (batch with plan 06) |
| Prompt injection site | `app/graph/nodes.py:119-124` (summary block) | Append `## Current task plan` block right after, via `render_todos(state.get("todos", []))` |
| State read in node | `app/graph/nodes.py:77` (`agent_node(state, config)`) | `state.get("todos", [])` already available — no signature change |
| Command-update tool pattern | `app/tools/meta_tools.py:52-110` (`load_tools` returns `Command(update=…)` with `InjectedState`+`InjectedToolCallId`) | Copy shape for `write_todos`/`update_todo` |
| Tool-node Command merge | `app/graph/nodes.py:285-302` | **No change** — already collects `cmd_update` keys (`todos`) into `state_update` and re-emits |
| Tool registration | `app/tools/bootstrap.py:22-32` (`build_local_registry`) | Add `make_todo_tools()` under the `tasks` namespace |
| Core-tool binding | `app/graph/graph.py:212` (`core_tools = registry.get(policy["core_tools"])`) | Driven by `tool_policy.yaml` — add tool names, no code change |
| Config resolution | `app/core/agent_profiles.py:73-74` (`load_tool_policy`) | Already resolves per-agent `tool_policy.yaml` with root fallback — no change |
| Compaction token accounting | `app/graph/graph.py:77-92` (base-system token count) / `app/graph/nodes.py:119-126` | The injected todo block adds to the fixed system-prompt size; `render_todos` cap bounds it (see Risks) |
| Consumer (downstream) | [09 — Subagents](09-subagents.md) | `spawn_subagent` reads a `Todo`, sets `agent_id`/`result`, calls `update_todo(id, status="done", result=…)` |

## Dependencies

**No new third-party dependency.** Everything used is already in the installed stack:

- `langgraph.types.Command`, `langgraph.prebuilt.InjectedState`,
  `langchain_core.tools.{tool, InjectedToolCallId}`, `langchain_core.messages.ToolMessage`
  — all already imported by `app/tools/meta_tools.py`.
- `dataclasses`, `typing_extensions.TypedDict`, `uuid`, `Literal` — stdlib / already
  used in `app/graph/state.py`.

**Internal dependency:** only `app/graph/state.py` (the one new field). Coordinate that
field addition with **plan 06 (Tool Permission)**'s `tool_permissions` field in a
single `state.py` batch (ROADMAP §6 cross-cutting note). No dependency on plans 01–07
for functionality.

**Reverse dependency:** [plan 09 (Subagents)](09-subagents.md) hard-depends on this
plan — it delegates `Todo` items and uses `update_todo` / the `agent_id` + `result`
fields. Shipping those two optional fields **now** means 09 needs no second state
migration.

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| **Reducer collision** — multiple Wave-2 features add `state.py` fields unbatched; a merge drops one custom reducer | Batch `todos` with plan 06's `tool_permissions` through one `state.py` owner/PR (ROADMAP §6). Reducers live in their own packages and are imported into `state.py`, so the diff is a one-line field addition each — easy to merge cleanly. |
| **Prompt bloat** — a runaway plan (dozens of long items) inflates the system prompt every turn and skews compaction's token math | `render_todos` caps both item count (`max_items=50`) and total chars (`max_chars=2000`), and elides finished-item detail. The block is a *fixed* per-turn prompt cost counted by compaction's base-system accounting (`app/graph/graph.py:77-92`); the cap keeps it small relative to `schema_headroom_pct`. |
| **Stale `in_progress`** — model leaves several items `in_progress` or never marks done | Soft-enforced in the tool docstrings + the injected prompt ("keep at most one in_progress"). Not enforced in the reducer (kept mechanical) — over-enforcing would fight legitimate re-planning. |
| **Orphaned ids** — `update_todo` called with an id not in the list | `update_todo` validates against `state["todos"]` and returns an error `ToolMessage` instead of silently creating a ghost item (the meta-tools "not found" pattern). |
| **Plan lost across compaction** — older messages summarized, but the plan must survive | Todos live in `state.todos`, **not** in `messages` — compaction never touches them. Same guarantee as memory and the running summary. |
| **Empty `content` / bad `status`** | `write_todos`/`update_todo` normalize: unknown status → `pending`; ids auto-assigned; empty contents tolerated (rendered as blank, not crashing). |
| **Concurrent single-turn updates** (model calls both tools in one turn) | The tool-node merge loop (`nodes.py:285-302`) applies each `Command`'s `todos` value through `_merge_todos` in sequence; a `ReplaceTodos` followed by a single-item patch composes correctly (replace, then upsert). |

## Acceptance criteria

1. **Plans a multi-step task.** Given a multi-step request, the agent calls
   `write_todos([...])` and the rendered checklist appears in the next turn's system
   prompt (`## Current task plan`).
2. **Marks steps done across turns.** Across subsequent tool turns the agent calls
   `update_todo(id, status="in_progress" / "done")`; the rendered list reflects the new
   statuses, and unmentioned items are unchanged (replace-by-id verified).
3. **Survives checkpoint resume.** After `--thread` resume, `state["todos"]` is restored
   intact (correct statuses, ids, results) on both Sqlite (dev) and Postgres (prod) —
   no backend-specific code path.
4. **Survives compaction.** With compaction enabled and a long thread that triggers it,
   the todo list is unchanged (it is not in `messages`).
5. **Per-agent opt-in.** An agent whose `tool_policy.yaml` omits the todo tools never
   binds them and shows no task-plan block; an agent that lists them does.
6. **Schema ready for plan 09.** A `Todo` carries `agent_id` and `result` fields that
   round-trip through the reducer and checkpoint without loss.
7. **`mypy .` clean** and the new test module passes.

## Testing

`tests/test_tasks.py`, mirroring the existing test entry points (`mypy .`,
`app/cli/run_scenarios.py`):

- **Reducer (`_merge_todos`)**
  - `ReplaceTodos([...])` returns the list verbatim; drops items without an `id`.
  - Incoming `[{"id":"t1","status":"done"}]` patches only `t1`'s `status`, preserves its
    `content`, leaves `t2` untouched, preserves order.
  - A new id is appended; an existing id is updated in place.
  - Empty `old` + single patch behaves as insert.
- **Tools**
  - `write_todos` assigns ids for items missing them; normalizes a bad status to
    `pending`; returns a `Command` whose `update["todos"]` is a `ReplaceTodos`.
  - `update_todo` on a known id returns a single-item `[patch]`; on an unknown id returns
    an error `ToolMessage` and no `todos` update.
  - Both return a `messages` ack keyed to the injected `tool_call_id`.
- **Render**
  - Empty list → `""` (no prompt block added).
  - Status glyphs correct; `done`/`cancelled` items show their `result`.
  - `max_items` and `max_chars` caps engage (truncation marker present).
- **Prompt injection (node-level)** — build `agent_node`, run with a state carrying
  todos, assert the system prompt contains `## Current task plan` and the rendered lines
  (stub the LLM; assert on the `SystemMessage` content passed to `invoke`).
- **Tool-node integration** — drive `make_dynamic_tool_node` with an `AIMessage` whose
  `tool_calls` invoke `write_todos` then `update_todo`; assert the returned `Command`
  carries the merged `todos` and answers both `tool_call_id`s (exercises
  `nodes.py:285-302` unchanged).
- **Persistence / resume** — compile a graph with the dev `SqliteSaver`, run a turn that
  writes todos, re-invoke on the same `thread_id`, assert `state["todos"]` restored.
- **Compaction coexistence** — with compaction enabled and a thread crossing the trigger,
  assert `todos` unchanged after a compaction turn.
- **Determinism** — all tests use a stub LLM / direct tool invocation; no live model
  needed (todo mechanics are fully deterministic).

## Phased task checklist

**Phase 1 — Schema + reducer (offline, no graph).**
- [ ] `app/tasks/__init__.py`, `models.py` (`Todo`, `TodoStatus`).
- [ ] `app/tasks/reducer.py` (`ReplaceTodos`, `_merge_todos`) — mirror
      `ReplaceActiveTools` / `_merge_unique`, keyed by `id`.
- [ ] Unit tests for the reducer (merge, replace, upsert, order, bad input).
- [ ] `mypy .` clean.

**Phase 2 — Tools + registration.**
- [ ] `app/tasks/tools.py` (`make_todo_tools`: `write_todos`, `update_todo`,
      `Command`-returning, mirroring `meta_tools.py`).
- [ ] `app/tasks/render.py` (`render_todos`, capped).
- [ ] Register under `tasks` namespace in `app/tools/bootstrap.py`.
- [ ] Tool + render unit tests.

**Phase 3 — State + prompt wiring (the coordinated `state.py` touch).**
- [ ] Add `todos` field to `AgentState` (`app/graph/state.py`) — **batch with plan 06**.
- [ ] Inject the `## Current task plan` block in `agent_node`
      (`app/graph/nodes.py`, right after the summary block).
- [ ] Add `write_todos` / `update_todo` to each agent's `tool_policy.yaml` `core_tools`.
- [ ] Node-level prompt-injection test; tool-node integration test.

**Phase 4 — Persistence + acceptance + (optional) extensions.**
- [ ] Sqlite resume test; compaction-coexistence test.
- [ ] Run the acceptance scenarios end-to-end (a real multi-step task, statuses flipped
      across turns, `--thread` resume).
- [ ] **(Optional, deferred)** Lightweight planner node that pre-seeds `write_todos`
      from the first user turn — only if tool-driven planning proves unreliable; it
      *does* change topology, so weigh against Track B's `graph.py` contention.
- [ ] **(Handoff to plan 09)** Confirm `agent_id` + `result` round-trip; document the
      `update_todo(id, status="done", result=…)` contract subagents will call.
