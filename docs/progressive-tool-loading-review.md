# Progressive Tool Loading — Verification Review

## Verdict

The feature **does not work at runtime**, despite a passing test suite. Discovery (`search_tools`, `list_tools`) works, but the activation path — the whole point of progressive loading — is broken: in the compiled graph the model can never actually load a deferred tool. The unit tests pass because they exercise every component *except* the one that's wrong (`dynamic_tool_node`), and never drive `active_tools` through a real checkpointer.

Three defects, all reproduced empirically against the installed stack (langchain-core / langgraph 1.x, `AsyncSqliteSaver`). The recommended fix collapses all three into a single change and is verified end-to-end.

## What is correct

These are sound and need no change:

- `ToolRegistry` — register, qualified-name resolution, `resolve_qualified_name` ambiguity handling, `get`/`select`/`all_descriptors`.
- Discovery — semantic search over the `"tools"` collection with a keyword-scoring fallback when the index is unavailable; `index_descriptions` cache invalidation.
- Namespacing (`namespace:tool`) and collision handling.
- `tools/mcp_client.py` — eager metadata fetch, lazy binding, per-server allowlist, concurrent fetch, non-fatal degradation on a down server.
- Async migration — `AsyncSqliteSaver` / `AsyncPostgresSaver`, `async main.py`, `graph.ainvoke`.
- `load_tools` / `unload_tools` *internal logic* — denylist, idempotency, LRU eviction math, ack rendering — all correct **when invoked directly** (which is the problem; see below).

## Defects

### 1. CRITICAL — `dynamic_tool_node` cannot invoke `load_tools` / `unload_tools`

**Location:** `agent/nodes.py`, `dynamic_tool_node` (~line 145).

```python
tool_input = {**args, "tool_call_id": call_id, "state": state}
result = tool_map[name].invoke(tool_input, config)
```

Any tool annotated with `InjectedToolCallId` / `InjectedState` — exactly `load_tools` and `unload_tools` — cannot be invoked with a flat merged dict. Reproduced:

```
ValueError: When tool includes an InjectedToolCallId argument, tool must always be
invoked with a full model ToolCall of the form:
{'args': {...}, 'name': '...', 'type': 'tool_call', 'tool_call_id': '...'}
```

The surrounding `except Exception` swallows the error and returns it as an error `ToolMessage`, so the agent appears functional while **every activation silently fails**. The discovery loop (`search_tools → load_tools → call tool`) can never complete its second step.

**Root cause:** the node was deliberately hand-rolled "without needing the LangGraph runtime context, making it testable standalone." That runtime context is precisely what injects `InjectedState` / `InjectedToolCallId`. The design goal and the framework contract are in direct conflict.

**Impact:** progressive tool loading is non-functional end-to-end. Only the always-bound core + meta tools are usable; no deferred tool can ever be activated.

### 2. HIGH — `ReplaceActiveTools` is not checkpoint-serializable

**Location:** `agent/state.py` — `ReplaceActiveTools` is a plain Python class.

LangGraph serializes pending channel writes with msgpack. When a node returns `{"active_tools": ReplaceActiveTools([...])}`, persisting that write fails. Reproduced inside a compiled graph + `AsyncSqliteSaver`:

```
TypeError: Type is not msgpack serializable: ReplaceActiveTools
```

**Impact:** every `unload_tools` call crashes the graph, and so does any `load_tools` that trips LRU eviction (active set exceeding `max_active`, default 20). Both are advertised features.

**Root cause / why tests missed it:** the tests call the reducer `_merge_unique(...)` directly with a `ReplaceActiveTools` instance — which works in-process — but never route it through a checkpointer, where serialization happens.

### 3. MEDIUM — multi-tool-call turn discards outputs

**Location:** `agent/nodes.py`, `dynamic_tool_node` (~line 152).

```python
if isinstance(result, Command):
    return result
```

Returning on the first `Command` throws away `ToolMessage`s already accumulated for earlier tool calls in the same turn and skips any remaining calls. When a model batches `load_tools` alongside another call, the unanswered `tool_call_id`s violate the provider contract (every `tool_call` needs a reply) and raise a 400 on the next turn.

**Status:** currently *masked* by Defect 1 — `load_tools` errors before it can return a `Command`, so this never fires today. It surfaces the moment Defect 1 is fixed by manually constructing ToolCalls in the hand-rolled node. The recommended fix below avoids it entirely.

## Recommended fix

All three defects collapse into one change: stop hand-rolling tool dispatch and delegate to a per-call `ToolNode`. `ToolNode` injects `InjectedState` / `InjectedToolCallId` from the runtime, merges multiple `Command` updates, and answers every `tool_call`.

```python
from langgraph.prebuilt import ToolNode

def make_dynamic_tool_node(core_tools, meta_tools, registry):
    def node(state, config):
        active = registry.get(state.get("active_tools", []))
        tool_map = {t.name: t for t in core_tools + meta_tools + active}

        # Preserve the friendly "not active" rejection: answer unknown calls
        # ourselves, delegate the rest to ToolNode.
        last = state["messages"][-1]
        unknown = [tc for tc in getattr(last, "tool_calls", []) if tc["name"] not in tool_map]
        if unknown:
            errs = [ToolMessage(
                f"Tool '{tc['name']}' is not active. Use search_tools() then load_tools().",
                tool_call_id=tc["id"], status="error") for tc in unknown]
            # ... optionally strip unknown calls before delegating; or short-circuit ...

        return ToolNode(core_tools + meta_tools + active).invoke(state, config)  # config MUST be threaded
    return node
```

Verified end-to-end (compiled graph + `AsyncSqliteSaver`): a `load_tools(["github:x"])` call activates correctly and persists — `active_tools == ["github:x"]` with the proper ack `ToolMessage`. The earlier `ValueError` was the hand-rolled invocation, not `load_tools` itself.

> Threading `config` into the nested `ToolNode.invoke(state, config)` is required — without it the call raises `Missing required config key`.

Then make the replacement marker serializable (one line; verified to round-trip through the checkpointer):

```python
from dataclasses import dataclass

@dataclass
class ReplaceActiveTools:
    tools: list[str]
```

LangGraph's serializer handles dataclasses (and pydantic models) but not plain classes. With this, `unload_tools` and LRU eviction stop crashing and the replacement reducer applies as intended.

## Test-coverage gaps

The two gaps that allowed Defects 1 and 2 to ship green:

1. **No test drives `load_tools` / `unload_tools` *through* `dynamic_tool_node`.** The node tests use a plain `greet` tool (no injected args); the meta-tool tests invoke the tools directly with hand-built injection. Neither covers the real runtime path. → Add a node test that dispatches a `load_tools` tool call and asserts `active_tools` grows.
2. **No test writes `active_tools` through a compiled graph + checkpointer.** The reducer is tested in isolation. → Add an integration test: compile with `AsyncSqliteSaver`, run a turn that activates tools and a turn that evicts/unloads, assert no serialization error and correct final state, then resume the thread and assert `active_tools` restored.

Both should be added alongside the fix so the regression can't silently return.

## Minor

- **Observability cost (`agent/nodes.py` 66–82).** The per-turn metrics block recomputes `get_input_schema().model_json_schema()` for *every* deferred tool each turn (`registry.get([all descriptors]) → _schema_bytes`). For a large MCP registry this reintroduces per-turn cost the feature exists to avoid. Compute `all_bytes` once at build and close over it; keep only the cheap `bound_bytes` per turn.
- **Injection fragility (post-fix moot).** The flat-dict pattern also relied on pydantic ignoring extra `state` / `tool_call_id` keys for core tools — a tool with a legitimately-named `state` parameter would collide. Delegating to `ToolNode` removes this concern.

## Fix checklist

- [ ] Replace `dynamic_tool_node` body with per-call `ToolNode` delegation (`config` threaded); keep the "not active" rejection for unknown tool names. *(Defects 1 + 3)*
- [ ] Make `ReplaceActiveTools` a `@dataclass`. *(Defect 2)*
- [ ] Cache `all_bytes` at build; drop the per-turn all-tools schema recompute. *(Minor)*
- [ ] Add node-level test: `load_tools` dispatched through the node activates `active_tools`.
- [ ] Add integration test: activation + eviction/unload through a compiled graph + checkpointer, including thread resume.
- [ ] Re-run `mypy .` and the full suite.

## Evidence appendix

All findings reproduced against installed langchain-core / langgraph 1.x:

| Probe | Result |
|-------|--------|
| `load_tools.invoke({**args, "tool_call_id":…, "state":…})` | `ValueError: …must be invoked with a full model ToolCall…` |
| Node returns first `Command` on a 2-call turn | earlier call's `ToolMessage` dropped; `tool_call_id` orphaned |
| `{"active_tools": ReplaceActiveTools([...])}` through `AsyncSqliteSaver` | `TypeError: Type is not msgpack serializable: ReplaceActiveTools` |
| `@dataclass ReplaceActiveTools` through `AsyncSqliteSaver` | round-trips; final `active_tools == ['x:2']` |
| `ToolNode([load_tools]).invoke(state, config)` in compiled graph | activates; `active_tools == ['github:x']`, ack ToolMessage present |
