# Subagents — Implementation Plan (Wave 3, Track D)

> **Reconciliation with [`../subagents.md`](../subagents.md).** That 32k design doc
> ("Subagents Plan") is the conceptual origin of this feature and remains the
> reference for the *mental model* (context isolation by delegation, tier table,
> isolated-vs-shared matrix, `Command`-based result return, transcript-on-demand).
> This plan **refines and partially supersedes** it on three points that changed
> after it was written:
>
> 1. **A subagent is a child *agent profile*, not a bespoke `*.agent.md` persona.**
>    The original doc predates the multi-agent restructure
>    ([`app/core/agent_profiles.py`](../../app/core/agent_profiles.py)). Every agent
>    is now already a self-contained profile (`app/agents/<id>/` with persona, tool
>    policy, MCP, guardrails, compaction). A subagent therefore **reuses
>    `AgentProfile` + `build_graph` verbatim** — we do **not** introduce a parallel
>    `subagents/*.agent.md` format, a `SubagentRegistry`, a `"subagents"` vector
>    collection, or a generalized `build_subagent_graph`. This removes ~4 of the
>    files that doc proposed and eliminates the "two divergent loops" risk it
>    worried about — there is exactly one loop (`build_graph`) and it is already
>    parametrized by profile.
> 2. **Discovery is the existing agent picker surface, not new `search_subagents`/
>    `list_subagents` meta-tools.** The set of dispatchable children is
>    `list_agent_profiles()`; the parent learns them from the `spawn_subagent` tool
>    description (enumerated child ids + descriptions). The original doc's two-level
>    lazy `"subagents"` embedding collection is **dropped** as redundant — profiles
>    are already lazy (configs read on demand) and few in number.
> 3. **Permission inheritance is first-class (dependency on plan 06), not just a
>    per-persona `tools:` allowlist.** The child's tool rights are the **intersection**
>    of its own profile policy and the parent's *current* rights — inherit, never
>    widen — implemented as a `registry` **view** + a meta-tool `allow` predicate.
>
> Everything else from `../subagents.md` is **kept**: final-summary return with
> transcript-on-demand (§"Parent context update semantics"), the isolated/shared
> matrix (§"Execution model"), `Command`-based atomic result+state update, depth
> bounding, `asyncio.gather` parallel fan-out behind a flag, and the
> shared-store/shared-RAG/isolated-messages split. Where this plan says "as in the
> original doc," consult that doc for the deeper rationale.

---

## Context

DeepAgent runs **one** LangGraph loop per session: a single `AgentState`
(`messages`, `active_tools`, guardrail + compaction fields — see
[`app/graph/state.py`](../../app/graph/state.py)), one persona, one progressively-loaded
toolset. Three context-pressure valves already exist and are *orthogonal*:

| Valve | Mechanism | Doc |
|-------|-----------|-----|
| Progressive tool loading | defer tool schemas behind `search_tools`/`load_tools` | progressive-tool-loading.md |
| Chat compression | summarize old turns into a running summary | [chat-compression.md](../chat-compression.md) |
| Guardrails | gate I/O at graph edges | [guardrails.md](../guardrails.md) |

**Subagents add a fourth, orthogonal valve: context isolation by delegation.**
The parent spawns a *separate* graph — a different agent profile, its own message
history, its own thread, a **restricted** toolset — runs a self-contained subtask
there, and folds back only a compact result as a single `ToolMessage`. The
parent's window never sees the child's intermediate reasoning, tool chatter, or
retrieved chunks. This is the Claude-Code `Task` model.

The enabling observation (post-restructure): **the multi-agent system already
gives us everything a child needs.** [`AgentProfile`](../../app/core/agent_profiles.py)
resolves a full config set for any agent id; [`build_graph(llm, store,
checkpointer, registry, profile)`](../../app/graph/graph.py) compiles a complete,
guardrailed, compacting loop from a profile; the tool node is **already async**
(`ainvoke`, [`app/graph/nodes.py:217`](../../app/graph/nodes.py)) so children run
without new plumbing; and long-term memory is **already isolated/shared** by the
`("memory", user_id, agent_id)` key
([`app/memory/store.py:25`](../../app/memory/store.py)). A subagent is therefore
**a second `build_graph` invocation on a different profile, a different
checkpoint thread, and a restricted registry view** — composed, not invented.

**Dependencies.** This is Wave-3 (`README` index: hard deps **08** Task/Todo and
**06** Tool-Permission; soft **01** Hooks). Plans 06 and 08 are not yet committed
as files; this plan references their **intended contracts** and degrades cleanly
if they ship later (see *Dependencies*).

---

## Key abstractions

```python
# app/subagents/models.py

class SpawnPolicy(BaseModel):
    """app/agents/<parent_id>/subagent_policy.yaml — per-parent rails."""
    enabled: bool = True
    allowed_children: list[str] = []     # [] = any *enabled* profile except self/denylist
    denylist: list[str] = []             # child agent_ids that can never be spawned
    max_depth: int = 1                   # 0 = parent only; child→grandchild blocked at 1
    max_spawns_per_thread: int = 8       # hard cap on total spawns in one parent thread
    enable_parallel: bool = False        # gate dispatch_subagents (fan-out)
    max_parallel: int = 3                # concurrency cap when parallel enabled
    inherit_permissions: bool = True     # intersect child rights with parent's (plan 06)
    child_recursion_count_default: int = 25  # child graph recursion_limit (ainvoke)
    transcript_max_chars: int = 20000    # cap returned by get_subagent_transcript


class SubagentRunRef(TypedDict):
    """Lightweight parent-side record. Full transcript lives in the store."""
    run_id: str
    agent_id: str
    status: str          # "completed" | "error" | "depth_blocked" | "denied" | "cap" | "recursion"
    summary: str         # short final handoff; not the child's messages


class SubagentRunResult(BaseModel):
    """The only thing rendered back into the parent (as one ToolMessage)."""
    run_id: str
    agent_id: str
    status: Literal["completed", "error", "depth_blocked", "denied", "cap", "recursion"]
    summary: str
    artifacts: list[str] = []
    error: str | None = None
```

**Graph cache (the XL concern).** Compiling a child graph per `spawn_subagent`
call is the dominant cost risk. A process-lifetime cache keyed by
`(agent_id, permission_fingerprint)` returns an already-compiled graph:

```python
# app/subagents/orchestrator.py
_GRAPH_CACHE: dict[tuple[str, str], "CompiledGraph"] = {}

def get_child_graph(agent_id, parent_rights, *, llm, store, checkpointer, registry):
    fp = _fingerprint(parent_rights)              # stable hash of the restricted view
    key = (agent_id, fp)
    if key not in _GRAPH_CACHE:
        profile = get_agent_profile(agent_id)      # agent_profiles.py — reuse as-is
        child_registry = registry.view(parent_rights, profile)   # restricted facade
        child_llm = get_agent_llm(profile)         # per-child model from meta.yaml
        _GRAPH_CACHE[key] = build_graph(            # SAME entry point — no new builder
            child_llm, store, checkpointer, registry=child_registry, profile=profile,
        )
    return _GRAPH_CACHE[key]
```

The fingerprint includes parent rights so a child spawned under different
parent-permission contexts gets distinct (correct) graphs, while repeat spawns
under identical rights are free. `store` and `checkpointer` are the **same
backend instances** the parent uses (Sqlite/FAISS in Dev, Postgres/PGVector in
Prod) — children share persistence; only `thread_id` differs.

---

## Architecture

```
PARENT graph (build_graph, profile=default)
  START → input_guard → [compaction] → agent ──tool_calls──► tools ──► agent
                                          │                    │
                                          │      spawn_subagent(agent_id, task)  ── one tool among many
                                          │                    │
                                          │                    ▼
                                          │     ┌──────────── app/subagents/orchestrator.py ───────────┐
                                          │     │ 1. SpawnPolicy: enabled? depth<max? not denied?       │
                                          │     │    spawns_used<cap?   else → SubagentRunResult(status) │
                                          │     │ 2. parent_rights = resolve_parent_rights(state, cfg)   │
                                          │     │ 3. child_graph = get_child_graph(agent_id, rights,…)   │  ← cached
                                          │     │ 4. run_id = f"{parent_thread}::sub::{agent_id}::{n}"   │
                                          │     │ 5. await child_graph.ainvoke(                          │
                                          │     │        {"messages":[HumanMessage(task)]},              │
                                          │     │        {"configurable":{thread_id:run_id,              │
                                          │     │           user_id, agent_id, subagent_depth:d+1,       │
                                          │     │           parent_rights}})                             │
                                          │     │ 6. persist transcript → store ("subagent_runs", …)     │
                                          │     │ 7. return SubagentRunResult                            │
                                          │     └────────────────────────────────────────────────────────┘
                                          │                    │  (Command: append ToolMessage + subagent_runs)
                                          ▼                    ▼
                                       output_guard → END    back to PARENT agent
```

```
CHILD graph = build_graph(child_llm, SAME store, SAME checkpointer,
                          registry=restricted_view, profile=child_profile)
  ── identical topology: input_guard → [compaction] → agent ⇄ tools → output_guard → END
  ── isolated:  messages, active_tools, thread_id, persona, bound toolset
  ── shared:    store (memory + RAG/skills collections), checkpointer backend
```

The child is a **plain `build_graph` output**. No subgraph-as-node embedding, no
new node factories — the orchestrator drives it imperatively from inside the
`spawn_subagent` tool via `ainvoke`. This keeps the parent graph topology
**byte-for-byte unchanged** (guardrails/compaction wiring untouched); subagents
are purely an added tool + an orchestrator module + one state field.

---

## New / changed files

```
app/subagents/
  __init__.py
  models.py          # SpawnPolicy, SubagentRunRef, SubagentRunResult
  orchestrator.py    # get_child_graph() + graph cache; run_subagent(); run_subagents() (parallel);
                     #   resolve_parent_rights(); transcript persist/load; handoff extraction
  tool.py            # make_subagent_tools(...) -> [spawn_subagent, dispatch_subagents,
                     #   get_subagent_transcript]  (built like make_meta_tools)

app/agents/<id>/subagent_policy.yaml   # NEW per-agent policy (per-file fallback, like the others)

# Changed
app/graph/state.py        # + subagent_runs: Annotated[list[SubagentRunRef], _append_runs]
                          #   + _append_runs reducer (append/dedupe by run_id, ReplaceActiveTools precedent)
app/tools/bootstrap.py    # register spawn_subagent + siblings (NEW namespace "subagent")
app/tools/registry.py     # + view(parent_rights, profile) -> restricted ToolRegistry facade
                          # + search(query, k, allow=None) predicate param
app/tools/meta_tools.py   # + allow: Callable[[str], bool] | None on make_meta_tools
                          #   (search/load only surface/activate allowed tools)
app/core/config.py        # + load_subagent_policy(path) (mirrors load_compaction_config)
app/core/agent_profiles.py# + AgentProfile.load_subagent_policy() (per-file fallback wrapper)
app/main.py               # build registry once; pass a shared "spawn context" so the
app/cli/chat_once.py      #   orchestrator can reach llm/store/checkpointer/registry
CLAUDE.md                 # document the subagent layer + commands
docs/                     # this plan; later a docs/subagents-usage.md
tests/test_subagents.py   # policy gating, depth/cap, rights intersection, isolation,
                          #   parallel, transcript, graph-cache hit, thread namespacing
```

### `app/agents/<id>/subagent_policy.yaml`

```yaml
# Per-parent subagent policy. Per-file fallback to project root, then defaults —
# identical convention to tool_policy.yaml / compaction_policy.yaml.
enabled: true

allowed_children: []        # [] = any enabled profile except self + denylist
denylist: []                # agent_ids that can never be spawned
max_depth: 1                # 0 = no spawning; 1 = parent may spawn, child may not
max_spawns_per_thread: 8    # total spawns allowed within one parent thread

enable_parallel: false      # gate dispatch_subagents fan-out
max_parallel: 3             # concurrency cap when parallel is on

inherit_permissions: true   # child rights = intersection(child policy, parent current rights)
child_recursion_count_default: 25
transcript_max_chars: 20000
```

Tune behavior by editing YAML — no code change (same ergonomics as the other
policy files; loaded via the per-file-fallback resolver in
[`agent_profiles.py:62`](../../app/core/agent_profiles.py)).

### `app/subagents/tool.py` — the spawn tool (built like `make_meta_tools`)

```python
def make_subagent_tools(spawn_ctx: "SpawnContext", policy: SpawnPolicy) -> list:
    """spawn_ctx carries llm/store/checkpointer/registry — the shared deps the
    orchestrator needs to build & run a child. Mirrors make_meta_tools(registry,...)."""

    child_menu = _enumerate_children(policy)   # "researcher: factual research aide; …"

    @tool
    async def spawn_subagent(
        agent_id: str,
        task: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> Command:
        f"""Delegate a self-contained subtask to a specialized child agent that runs
        in ISOLATED context and returns one concise result. The child cannot see this
        conversation; pass everything it needs in `task`. Children available:
        {child_menu}
        Use for research, review, or focused work you want kept out of this context."""
        result = await run_subagent(agent_id, task, state=state, config=config,
                                    spawn_ctx=spawn_ctx, policy=policy)
        ref = SubagentRunRef(run_id=result.run_id, agent_id=result.agent_id,
                             status=result.status, summary=result.summary)
        return Command(update={
            "messages": [ToolMessage(_render(result), tool_call_id=tool_call_id)],
            "subagent_runs": [ref],     # _append_runs reducer dedupes by run_id
        })

    @tool
    async def dispatch_subagents(tasks: list[dict], tool_call_id: ..., state: ..., config: ...) -> Command:
        """Parallel fan-out: run several children concurrently. tasks=[{agent_id, task}].
        Gated by enable_parallel; capped by max_parallel. Returns one result block per child."""
        if not policy.enable_parallel:
            return Command(update={"messages": [ToolMessage(
                "Parallel dispatch is disabled (subagent_policy.enable_parallel=false). "
                "Use spawn_subagent for one child at a time.", tool_call_id=tool_call_id)]})
        results = await run_subagents(tasks, state=state, config=config,
                                      spawn_ctx=spawn_ctx, policy=policy)
        refs = [SubagentRunRef(...) for r in results]
        return Command(update={"messages": [ToolMessage(_render_many(results), tool_call_id=tool_call_id)],
                               "subagent_runs": refs})

    @tool
    async def get_subagent_transcript(run_id: str, config: ...) -> str:
        """Pull a past child run's full transcript by run_id (capped). Use only when
        the compact result is insufficient — keeps the default path lean."""
        return load_transcript(spawn_ctx.store, config, run_id, policy.transcript_max_chars)

    return [spawn_subagent, dispatch_subagents, get_subagent_transcript]
```

`spawn_subagent` is **async** — and that is precisely why it slots in cleanly: the
tool node already `await`s every tool via `ainvoke`
([`app/graph/nodes.py:270`](../../app/graph/nodes.py)), so an async tool that
internally `await`s a child `graph.ainvoke` needs **zero** changes to the
dispatch loop. The result is returned as a `Command` so the result `ToolMessage`
**and** the `subagent_runs` update apply atomically — exactly the pattern
`load_tools` already uses ([`app/tools/meta_tools.py:110`](../../app/tools/meta_tools.py)).

### `app/subagents/orchestrator.py` — run, isolate, persist

```python
async def run_subagent(agent_id, task, *, state, config, spawn_ctx, policy) -> SubagentRunResult:
    cfg = config["configurable"]
    depth = cfg.get("subagent_depth", 0)
    parent_thread = cfg["thread_id"]

    # --- gating (cheap, before any compile/LLM) ---
    if not policy.enabled or depth >= policy.max_depth:
        return SubagentRunResult(run_id="-", agent_id=agent_id, status="depth_blocked",
                                 summary="Subagent dispatch not permitted at this depth.")
    if agent_id in policy.denylist or not _is_allowed(agent_id, policy):
        return SubagentRunResult(..., status="denied", summary=f"'{agent_id}' may not be spawned here.")
    spawns_used = len(state.get("subagent_runs", []))
    if spawns_used >= policy.max_spawns_per_thread:
        return SubagentRunResult(..., status="cap", summary="Spawn budget exhausted for this thread.")

    # --- permission inheritance (plan 06): child can only NARROW parent rights ---
    parent_rights = resolve_parent_rights(state, config, spawn_ctx, policy)

    # --- cached compile + isolated thread ---
    child_graph = get_child_graph(agent_id, parent_rights, llm=spawn_ctx.llm, store=spawn_ctx.store,
                                  checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry)
    run_id = f"{parent_thread}::sub::{agent_id}::{spawns_used + 1}"   # namespaced child thread
    child_config: RunnableConfig = {"configurable": {
        "thread_id": run_id,
        "user_id": cfg.get("user_id", "default"),
        "agent_id": agent_id,                 # memory keyed ("memory", user_id, agent_id) — child-scoped
        "subagent_depth": depth + 1,
        "parent_rights": parent_rights,       # consumed by the child's restricted meta-tools
    }, "recursion_limit": policy.child_recursion_count_default,
       "callbacks": config.get("callbacks", []), "metadata": config.get("metadata", {})}

    try:
        final = await child_graph.ainvoke(
            {"messages": [HumanMessage(content=task)]},   # fresh, EMPTY child state
            child_config,
        )
    except GraphRecursionError:
        return SubagentRunResult(run_id=run_id, agent_id=agent_id, status="recursion",
                                 summary="Child hit its step limit before finishing.")
    except Exception as exc:
        return SubagentRunResult(run_id=run_id, agent_id=agent_id, status="error",
                                 summary="Child run failed.", error=str(exc))

    summary, artifacts = _extract_handoff(final["messages"][-1])
    _persist_transcript(spawn_ctx.store, parent_thread, run_id, agent_id, final["messages"])
    return SubagentRunResult(run_id=run_id, agent_id=agent_id, status="completed",
                             summary=summary, artifacts=artifacts)


async def run_subagents(tasks, *, state, config, spawn_ctx, policy) -> list[SubagentRunResult]:
    sem = asyncio.Semaphore(policy.max_parallel)
    async def _one(t):
        async with sem:
            return await run_subagent(t["agent_id"], t["task"], state=state, config=config,
                                      spawn_ctx=spawn_ctx, policy=policy)
    return await asyncio.gather(*[_one(t) for t in tasks])   # gather-and-batch (no mid-run dribble)
```

**Transcript persistence** uses the shared store under namespace
`("subagent_runs", parent_thread)`, key `run_id` (Sqlite Dev / Postgres Prod —
same `BaseStore` API as memory). Parent state holds only short `SubagentRunRef`s,
so checkpoints stay small (the original doc's "Memento" / checkpoint-bloat
mitigation, retained).

**Handoff extraction** (`_extract_handoff`): parse a trailing `HANDOFF:` block if
the child emitted one; otherwise fall back to the last AI message's
`extract_text(...)` ([`app/graph/state.py:36`](../../app/graph/state.py)) — never
return empty to the parent. Child personas *should* include a handoff convention
in their `agent_config.yaml` `system_prompt`; the orchestrator does **not**
require it (resilience over the strict-JSON contract — the original doc's Open
Question #1, resolved toward the lenient option).

### `app/tools/registry.py` — restricted view + allow predicate

```python
def view(self, parent_rights: "Rights", profile) -> "ToolRegistry":
    """Return a facade exposing only tools allowed by BOTH the child profile's
    tool_policy AND parent_rights (intersection — inherit, never widen).
    Backed by the SAME _tools dict (no duplication); a filtered _descriptors view."""
    allowed = self._resolve_allowed(profile.load_tool_policy(), parent_rights)
    v = ToolRegistry()
    v._tools = self._tools                                # shared backing store
    v._descriptors = {q: d for q, d in self._descriptors.items() if q in allowed}
    v._allow = lambda q: q in allowed
    return v

def search(self, query, k=5, allow=None):                # add `allow`
    ...  # filter hits by allow(qn) before returning, so least-privilege holds
         # even through the child's progressive search_tools/load_tools discovery
```

`make_meta_tools(registry, ..., allow=registry._allow)` threads the predicate so a
child's `search_tools`/`load_tools` can never surface or activate a tool outside
its intersected rights — the original doc's "least-privilege through progressive
discovery," now grounded in plan 06's `Rights`.

### `app/graph/state.py` — one new channel

```python
@dataclass
class _ReplaceRuns:                  # parity with ReplaceActiveTools, if a reset is ever needed
    runs: list

def _append_runs(old, new):
    """Append SubagentRunRefs, dedupe by run_id (last-write-wins per run_id).
    Same custom-reducer shape as _merge_unique for active_tools."""
    if isinstance(new, _ReplaceRuns):
        return list(new.runs)
    by_id = {r["run_id"]: r for r in old}
    for r in new:
        by_id[r["run_id"]] = r
    return list(by_id.values())

class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    subagent_runs: Annotated[list[SubagentRunRef], _append_runs]   # NEW (parent uses it; child harmless)
```

`AgentState` is **shared** by parent and child graphs (the child just never
populates `subagent_runs` unless it spawns grandchildren — bounded by `max_depth`).
This is JSON-serializable, so it survives the Sqlite/Postgres checkpoint
round-trip and `--thread` resume.

---

## Integration points (exact `file:line` refs)

| What | Where | Change |
|------|-------|--------|
| Async tool dispatch — child runs need no new plumbing | [`app/graph/nodes.py:217`](../../app/graph/nodes.py) `dynamic_tool_node` is `async`; [`:270`](../../app/graph/nodes.py) `await tool_map[name].ainvoke(...)` | None — `spawn_subagent` is just another async tool; verify `state`/`config` injection (`InjectedState`/`InjectedToolArg`) reaches it (`:271-277`). |
| `Command` result merge (append ToolMessage + state update) | [`app/graph/nodes.py:285-301`](../../app/graph/nodes.py) | None — already accumulates `Command.update` keys other than `messages`; `subagent_runs` flows through unchanged. |
| Registry build (the instance children share) | [`app/tools/bootstrap.py:22`](../../app/tools/bootstrap.py) `build_local_registry` | Register `spawn_subagent` + siblings here under namespace `"subagent"`; needs a `SpawnContext` (deps below). |
| Single graph entry point children reuse | [`app/graph/graph.py:172`](../../app/graph/graph.py) `build_graph(llm, store, checkpointer, registry, profile)` | None — called as-is by `get_child_graph`; do **not** fork it. |
| Profile resolution for a named child | [`app/core/agent_profiles.py:151`](../../app/core/agent_profiles.py) `get_agent_profile`; [`:143`](../../app/core/agent_profiles.py) `list_agent_profiles` | Reuse to resolve/enumerate children; enforce `enabled` (disabled child → `denied`). |
| Per-child model | [`app/core/config.py`](../../app/core/config.py) `get_agent_llm(profile)` (used at [`app/main.py:40`](../../app/main.py)) | Reuse — each child's `meta.yaml` `model` flows through `AgentProfile.model`. |
| Memory isolation key | [`app/memory/store.py:25`](../../app/memory/store.py) `("memory", user_id, agent_id)` | None — child passes its own `agent_id`; facts auto-scope per child. Already correct. |
| Memory/agent_id from config | [`app/graph/nodes.py:102-104`](../../app/graph/nodes.py) reads `user_id`/`agent_id` from `config["configurable"]` | None — child config sets both; `load_memories` keys correctly. |
| Core-tool resolution from policy | [`app/graph/graph.py:212`](../../app/graph/graph.py) `core_tools = registry.get(policy["core_tools"])` | Child uses its **restricted** registry view, so core tools are auto-narrowed. |
| Meta-tool construction | [`app/graph/graph.py:215`](../../app/graph/graph.py) `make_meta_tools(...)` | Thread `allow=` predicate through `build_graph` when a restricted view is in play (see *meta_tools* change). |
| State contention | [`app/graph/state.py:45`](../../app/graph/state.py) `AgentState`; reducer precedent [`:20`](../../app/graph/state.py) `_merge_unique` | Add `subagent_runs` + `_append_runs` — **coordinate with plans 05/06/08** (shared `AgentState` batch, per `planning/README.md` coordination note). |
| Checkpointer (child thread, same backend) | [`app/memory/checkpointer.py:8`](../../app/memory/checkpointer.py) `get_checkpointer` (Async Sqlite/Postgres) | None — child reuses the same instance; only `thread_id` (`parent::sub::…`) differs. |
| Wiring the SpawnContext | [`app/main.py:46-49`](../../app/main.py) and `app/cli/chat_once.py` | After `build_local_registry`/`ingest_mcp_tools`, construct `SpawnContext(llm, store, checkpointer, registry)` and pass it where `spawn_subagent` is registered (see *Dependencies → bootstrap ordering*). |

---

## Dependencies

**Hard (per `README` index): 08 Task/Todo, 06 Tool-Permission.** Neither is a
committed file yet; this plan consumes their **contracts** and degrades:

- **Plan 08 (Todo schema).** Ideal `task` argument is a Todo item id/payload, so a
  parent can delegate one checklist entry to a child and record the child's
  `run_id`/status back on the Todo. **Contract assumed:** an `AgentState` Todo
  list of `{id, title, status, ...}` and a way to mark an item done. **Degradation
  (08 absent):** `spawn_subagent(agent_id, task)` takes a free-text `task` string;
  no Todo linkage. Feature is fully functional; only the "delegate-a-todo-item"
  convenience is deferred. **No code coupling** — `task: str` is the stable surface.

- **Plan 06 (permission propagation).** Children must **inherit, never widen**
  tool rights. **Contract assumed:** a `Rights` object resolvable from parent state
  (`resolve_parent_rights`) and intersectable against a profile's tool policy
  (`registry.view(parent_rights, profile)`). **Degradation (06 absent):**
  `resolve_parent_rights` returns the parent's *bound + active* tool set
  (core_tools + meta_tools + `active_tools`) as the ceiling, and `view` intersects
  the child profile's `tool_policy.core_tools`/`denylist` with that ceiling. This
  already enforces "never wider than the parent right now" using only today's
  registry — plan 06 later replaces the ad-hoc ceiling with its formal `Rights`
  without changing the orchestrator. **The `allow` predicate + `view` facade ship
  regardless**, so the *escalation* risk is closed even before 06 lands.

**Soft: 01 Hooks** — subagent lifecycle telemetry (`on_subagent_start/end`).
Emit Langfuse spans now (the `callbacks`/`metadata` already thread through
`child_config`); swap to hook events when 01 lands. Non-blocking.

**Bootstrap ordering note.** `build_local_registry`
([`app/tools/bootstrap.py:22`](../../app/tools/bootstrap.py)) currently takes only
`store`. `spawn_subagent` needs `llm`/`checkpointer`/`registry` too, but the
registry is what we are building — a chicken-and-egg. **Resolution:** register
`spawn_subagent` with a `SpawnContext` that is **populated after** the registry +
graph exist (late-bind via a small mutable holder set in `main.py`/`chat_once.py`
right before the loop), or register the subagent tools in a *second* pass after
`build_graph`. Either keeps `build_local_registry` callers that don't want
subagents (tests, indexer CLI) working with subagents simply absent.

**No new third-party dependency.** Everything composes from `langgraph`
(subgraph `ainvoke`, `Command`, `GraphRecursionError`, checkpointer), `langchain-core`
(tools/messages), `pydantic`, and the existing FAISS/PGVector + Sqlite/Postgres
backends — consistent with the original doc's "Dependencies to add: None."

---

## Risks & mitigations

| Risk | Mitigation |
|------|-----------|
| **Runaway recursion / agent trees** | `max_depth` (default 1) checked from `config["subagent_depth"]` **before** any compile/LLM; child config carries `depth+1`. `dispatch_subagent` is in a child's toolset only if its profile policy allows namespace `subagent` — recursion is opt-in *and* depth-bounded. |
| **Runaway cost / spawn storms** | `max_spawns_per_thread` cap (counted from `len(subagent_runs)`); `enable_parallel` defaults **off**; `max_parallel` semaphore bounds concurrency. Each child also has `recursion_limit` (`child_recursion_count_default`) so a stuck child can't loop forever — surfaces as `status="recursion"`. |
| **Permission escalation** | Child rights = **intersection** of child policy and parent's current rights (`registry.view` + `allow` predicate). Even with plan 06 absent, the parent's bound+active set is the hard ceiling — children can only narrow. Disabled child profiles are rejected (`denied`). |
| **Checkpointer thread proliferation** | Child threads are **namespaced** `parent_thread::sub::<agent_id>::<n>` — deterministic, greppable, and clearly subordinate. Transcripts go to the **store**, not parent state; parent keeps only short `SubagentRunRef`s, so parent checkpoints stay small. |
| **Graph rebuild per call (XL perf)** | `_GRAPH_CACHE` keyed by `(agent_id, permission_fingerprint)` — repeat spawns under identical rights reuse the compiled graph. Profile configs are read once at compile; cache is process-lifetime. Editing a child's config mid-session won't reload (note a `reset_subagent_cache()` dev hook). |
| **Parent context pollution** | The crux requirement (original doc §"Parent context update semantics"): during a child run the parent is suspended *inside* the `spawn_subagent` tool; **no child message touches parent `messages`**. On resolution the parent gains exactly **one** `ToolMessage`. Full transcript never auto-injects — pulled only via `get_subagent_transcript(run_id)`. |
| **Store write races (parallel `save_memory`)** | `BaseStore` is the serialization point; last-write-wins accepted and documented (original doc, retained). Memory is per-`agent_id`-keyed, so parallel children writing *different* child scopes don't collide; same-scope is rare. |
| **Guardrail double-charge / latency** | Child reuses its profile's `guardrails_policy.yaml`; a trusted internal child can disable input guard (keep output guard on, so the handoff re-entering the parent is still checked). Same node factories — no new guard code. |
| **Empty / malformed handoff** | `_extract_handoff` falls back to last-AI-message text; never returns nothing. |
| **Prod vs Dev parity** | `store`/`checkpointer` are injected (not constructed in the orchestrator), so the same code runs on Sqlite/FAISS (Dev) and Postgres/PGVector (Prod). Thread namespacing and store namespaces are backend-agnostic strings. Tested in Dev; Prod path exercised by the same orchestrator with the Postgres fixtures. |
| **Bootstrap chicken-and-egg** | Late-bound `SpawnContext` (populated after registry+graph exist); subagent tools simply absent when no context is supplied (tests/indexer unaffected). |

---

## Acceptance criteria

1. **Delegation round-trip.** From the `default` agent, the model calls
   `spawn_subagent("researcher", "<task>")`; the parent receives **one**
   `ToolMessage` with the child's concise summary, and `state["subagent_runs"]`
   gains one `SubagentRunRef`. Parent `messages` contain **zero** child messages.
2. **Isolation.** The child ran on thread `…::sub::researcher::1`, with an
   **empty** initial `messages`/`active_tools`, its own persona, and a toolset that
   is a **subset** of the parent's rights (assert no tool outside the intersection
   was bound or loadable).
3. **Depth limit.** With `max_depth: 1`, a child attempting to spawn a grandchild
   gets `status="depth_blocked"` and no grandchild graph is compiled.
4. **Permission inheritance.** A child whose profile would allow a tool the parent
   lacks **cannot** bind or `load_tools` it — rights are intersected, never widened.
5. **Cost bounds.** `max_spawns_per_thread` rejects the (N+1)th spawn
   (`status="cap"`); `enable_parallel: false` makes `dispatch_subagents` refuse;
   a child exceeding `recursion_limit` returns `status="recursion"` (no hang).
6. **Transcript on demand.** `get_subagent_transcript(run_id)` returns the child's
   full message history from the store, capped at `transcript_max_chars`; nothing
   was auto-injected into the parent.
7. **Graph cache.** A second spawn of the same child under identical rights reuses
   the cached compiled graph (assert `build_graph` invoked once).
8. **Prod parity.** All of the above pass unchanged with `DATABASE_URL` set
   (Postgres store/checkpointer), thread/store namespacing intact.

---

## Testing

Deterministic, offline — **fake registry + fake LLM** (canned tool-call
sequences), matching the existing `tests/` style and the original doc's testing
strategy.

- **Policy gating** — `enabled:false` → spawn refused; `denylist`/`allowed_children`
  enforcement; disabled child profile → `denied`; `max_depth` at depth 0/1;
  `max_spawns_per_thread` (N then N+1 → `cap`).
- **Rights intersection** — `registry.view(parent_rights, profile)` exposes only
  `intersection`; child `search_tools`/`load_tools` (via `allow` predicate) cannot
  surface or activate an out-of-rights tool; widening attempt is a no-op.
- **Isolation (core)** — after `spawn_subagent`, parent `messages` gained exactly
  one `ToolMessage`, zero child messages; `subagent_runs` has one ref; child ran
  with empty initial state and the namespaced `run_id`.
- **Async path** — `spawn_subagent` resolves through the existing async tool node
  without modifying it; `Command` merge appends `ToolMessage` + `subagent_runs`.
- **Parallel** — with `enable_parallel:true`, two children run under the
  `max_parallel` semaphore and gather in order; flag off → tool refuses cleanly.
- **Transcript** — `_persist_transcript` writes to `("subagent_runs", parent_thread)`;
  `get_subagent_transcript(run_id)` reads it back, respects `transcript_max_chars`;
  not auto-injected.
- **Handoff extraction** — `HANDOFF:` block parsed; missing block → fallback to
  last AI text; never empty.
- **Graph cache** — second identical spawn → `build_graph` called once
  (mock/spy); different rights fingerprint → distinct compile.
- **Thread namespacing** — `run_id == f"{parent_thread}::sub::{agent_id}::{n}"`;
  child checkpoint isolated from parent.
- **State reducer** — `_append_runs` dedupes by `run_id`, `_ReplaceRuns` resets.
- **Prod fixture** — run the isolation + transcript tests against a Postgres
  store/checkpointer fixture to prove Dev/Prod parity.
- **Verification gate** — `mypy .` clean; full suite green; one manual smoke test
  (`python -m app.main --user test` → ask a question that triggers a researcher
  delegation; confirm the parent transcript shows only the summary).

---

## Phased task checklist

**Phase 0 — State + policy scaffolding (coordinated `AgentState` batch).**
- [ ] `app/subagents/models.py`: `SpawnPolicy`, `SubagentRunRef`, `SubagentRunResult`.
- [ ] `app/graph/state.py`: `subagent_runs` field + `_append_runs` reducer (+ `_ReplaceRuns`), coordinated with plans 05/06/08 owners.
- [ ] `app/core/config.py`: `load_subagent_policy(path)`; `app/core/agent_profiles.py`: `AgentProfile.load_subagent_policy()` (per-file fallback).
- [ ] `app/agents/default/subagent_policy.yaml` + `app/agents/researcher/subagent_policy.yaml` (researcher `enabled:false` to avoid researcher→researcher loops, or `max_depth:0`).
- [ ] Tests: policy load/defaults, reducer.

**Phase 1 — Restricted registry view + allow predicate (closes escalation early).**
- [ ] `app/tools/registry.py`: `view(parent_rights, profile)` facade + `search(..., allow=)`.
- [ ] `app/tools/meta_tools.py`: `allow` param on `make_meta_tools` (filter `search_tools`/`load_tools`).
- [ ] `app/graph/graph.py`: thread `allow` through when a restricted view is in use (child builds only).
- [ ] Tests: intersection correctness; progressive-discovery cannot widen.

**Phase 2 — Orchestrator + sequential spawn (the core).**
- [ ] `app/subagents/orchestrator.py`: `SpawnContext`, `_GRAPH_CACHE`/`get_child_graph` (reuse `build_graph`), `resolve_parent_rights`, `run_subagent` (gating + namespaced thread + `ainvoke`), `_extract_handoff`, `_persist_transcript`.
- [ ] `app/subagents/tool.py`: `make_subagent_tools` → `spawn_subagent` (+ stubs for siblings).
- [ ] `app/tools/bootstrap.py`: register `spawn_subagent` under `"subagent"`; late-bound `SpawnContext`.
- [ ] `app/main.py` + `app/cli/chat_once.py`: construct + bind `SpawnContext` after registry/graph build.
- [ ] Tests: round-trip, isolation, depth, cap, graph-cache hit, thread namespacing.

**Phase 3 — Transcript on demand.**
- [ ] `get_subagent_transcript` tool + `load_transcript` store read path (cap).
- [ ] Tests: persist→read round-trip, cap, no auto-injection.

**Phase 4 — Parallel fan-out (flagged).**
- [ ] `run_subagents` (`asyncio.gather` + `max_parallel` semaphore); `dispatch_subagents` tool (refuse when `enable_parallel:false`).
- [ ] Tests: concurrency cap, ordered gather, flag-off refusal.

**Phase 5 — Safety, telemetry, docs.**
- [ ] Langfuse span per spawn (depth, agent_id, status, tokens, latency); swap to hooks when **01** lands.
- [ ] Todo linkage when **08** lands; `Rights` swap when **06** lands (orchestrator surface unchanged).
- [ ] `reset_subagent_cache()` dev hook; Prod (Postgres) parity test pass.
- [ ] `CLAUDE.md` + `docs/subagents-usage.md`; example child personas verified (`researcher` as the canonical child).

## Open questions

1. **Todo coupling depth (plan 08).** Should `spawn_subagent` write the child's
   `run_id`/status straight back onto a Todo item, or stay decoupled (`task: str`)
   until 08 stabilizes? *Lean:* decoupled now; add an optional `todo_id` arg in
   Phase 5.
2. **Handoff contract.** Lenient `HANDOFF:`-text + fallback (chosen) vs. structured
   JSON via the child's `output_guard`/structured output. *Lean:* lenient; revisit
   if extraction proves unreliable (original doc Open Q #1).
3. **Cache invalidation on config edit.** Process-lifetime cache won't pick up
   mid-session `.yaml` edits. Acceptable for a session; `reset_subagent_cache()` is
   the dev escape hatch. Auto-invalidate on file mtime if it bites.
4. **Permission fingerprint stability.** The `_fingerprint(parent_rights)` must be
   order-insensitive and stable across turns so the cache actually hits; define it
   as a sorted-hash of qualified names. Validate once plan 06's `Rights` lands.
