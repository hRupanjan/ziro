# Tool Permission System (MCP) Plan

> Roadmap card: **F6 — Tool Permission System (MCP)** · Track B · Wave 2 · Size L
> Hard deps: **01 Hooks Framework**, **02 HITL Interrupt Plumbing**
> Coordinates `app/graph/state.py` field additions with **08 Task Execution / Todo**.
> The deferred **10 Shell Execution** plan depends on this system being **default-deny**.

## Context

Today every tool the LLM calls is dispatched, unconditionally, at a single choke
point — `make_dynamic_tool_node` in `app/graph/nodes.py`. The dispatch loop maps
the LLM's requested tool name to a `BaseTool` and awaits it:

```python
# app/graph/nodes.py — dynamic_tool_node (~lines 249-298, abridged)
for tc in last.tool_calls:
    name = tc["name"]
    args = dict(tc.get("args", {}))
    call_id = tc.get("id", "")

    if name not in tool_map:                       # ~254-262: the "unknown tool" path
        out_messages.append(ToolMessage(
            f"Tool '{name}' is not active. "
            "Use search_tools() to find it, then load_tools() to activate.",
            tool_call_id=call_id, status="error",
        ))
        continue

    invoke_name = invoke_name_map.get(name, name)  # ~269: normalized dispatch name
    result = await tool_map[name].ainvoke(         # ~270: THE dispatch — ungated today
        {"type": "tool_call", "name": invoke_name, "id": call_id,
         "args": {**args, "state": state}},
        config,
    )
```

There is exactly **one** safety lever in the whole tool surface today: the
`denylist` in `make_meta_tools` (`app/tools/meta_tools.py` ~lines 41, 69-74),
which only stops a tool from being **activated** by `load_tools()`. It is binary
(blocked / not blocked), applies only at *load* time (not at *call* time), and a
tool already in `active_tools` — e.g. a `core_tool`, or anything loaded earlier
in the thread — is never re-checked. There is no human-approval path, no
allow-once / allow-always memory, and no per-namespace policy. MCP tools, which
are the most likely to be side-effecting (write to a remote system, send a
message, browse the web), flow straight through `await tool.ainvoke` with no gate.

This plan adds a **call-time permission gate** at that choke point. Each tool
call is classified `allow | deny | ask` by a per-agent policy keyed on the
**resolved qualified name** (`namespace:tool`, e.g. `playwright:browser_navigate`):

- **allow** → dispatch as today.
- **deny** → never dispatched; an error `ToolMessage` is returned in the *same
  shape* as the existing "not active" path, so the LLM gets a clean, recoverable
  signal and the turn continues.
- **ask** → raise the **shared HITL interrupt** (from plan 02); the CLI driver
  renders the request, the human answers, and the graph resumes. On approval the
  tool runs; the grant can be remembered **allow-once** (this turn only),
  **allow-this-thread** (`tool_permissions` in `AgentState`, carried by the
  checkpointer), or **allow-always** (durable in the store, per user+agent).

The permission decision is implemented as a **`pre_tool` hook** (from plan 01),
so this feature adds a hook registration rather than a new graph edge. That keeps
the dispatch loop's structure intact and lets shell auditing (plan 10) and future
policies layer onto the same `pre_tool` event.

### The enabling observations

1. **The choke point is already singular and already normalizes names.**
   `make_dynamic_tool_node` builds `invoke_name_map` (~lines 221-240) precisely
   so that qualified (`namespace:tool`), underscore-normalized (`namespace_tool`),
   and raw (`tool`) names all resolve to the same underlying tool. The permission
   check **must enforce on the resolved qualified name**, not the raw `tc["name"]`
   — otherwise a model that calls `browser_navigate` (raw) instead of
   `playwright:browser_navigate` (qualified) would bypass a namespace rule. The
   normalization machinery to resolve this already exists; we extend it to also
   produce the canonical qualified name for the policy key.

2. **MCP tools already carry a namespace.** `ingest_mcp_tools`
   (`app/tools/bootstrap.py` ~lines 43-45) registers every MCP tool under its
   server name as the namespace (`registry.register(tool, namespace=server_name,
   source="mcp")`). Local tools register under `rag` / `memory`. So
   `ToolDescriptor.namespace` and `ToolDescriptor.qualified_name`
   (`app/tools/registry.py` ~lines 13-19, 66-67) are a ready-made, stable
   permission key — `permissions.yaml` rules are globs over exactly this string.

3. **State already has a custom-merge list precedent.** `active_tools` uses the
   `_merge_unique` reducer + `ReplaceActiveTools` sentinel
   (`app/graph/state.py` ~lines 9-33). `tool_permissions` (allow-this-thread
   grants) is the same shape: a thread-accumulated set of qualified names that
   should union across turns and survive the checkpoint round-trip.

4. **Durable per-user/agent storage already has a pattern.** Long-term memory is
   keyed `("memory", user_id, agent_id)` in `app/memory/store.py`. Allow-always
   grants reuse that exact shape under a `("permissions", user_id, agent_id)`
   namespace — working identically on `SqliteStore` (dev) and `PostgresStore`
   (prod).

## Key Abstraction(s)

### `PermissionPolicy` + `PermissionDecision`

The policy never touches the tool node directly. It is a pure function from
*(qualified name, source, thread grants, durable grants)* → a typed verdict.
Swapping policy = editing `permissions.yaml`, not code — mirroring the
`guardrails_policy.yaml` / `GuardrailBackend` split.

```
permissions.yaml
   └─► PermissionPolicy (Pydantic)            # allow / deny / ask globs + defaults
          └─► evaluate(qname, source, ...) → PermissionDecision(action, reason, scope)
                 └─► permission_pre_tool_hook  (a pre_tool Hook from plan 01)
                        └─► dynamic_tool_node gate, before `await tool.ainvoke`
```

`PermissionDecision.action ∈ {allow, deny, ask}` is the immediate verdict.
`PermissionDecision.scope` (only meaningful on the resolved `ask` path) records
how an approval should be remembered: `once | thread | always`.

### Permission as a `pre_tool` hook (the integration contract with plan 01)

Plan 01 (Hooks Framework) defines a `Hook` with an `event`, a `matcher`
(tool/namespace glob), and a callable returning `allow | deny | modify |
interrupt`. Permission is **one such hook** registered on the `pre_tool` event.
The mapping from `PermissionDecision` to the hook protocol:

| `PermissionDecision.action` | `pre_tool` hook return | Effect in dispatch loop |
|---|---|---|
| `allow` | `HookResult(allow)` | fall through to `await tool.ainvoke` |
| `deny` | `HookResult(deny, message=...)` | error `ToolMessage`, `continue` |
| `ask` | `HookResult(interrupt, payload=PermissionRequest)` | raise shared HITL interrupt |

If plan 01 is not yet merged when this work starts, the same logic ships as a
**standalone gate function** called inline in the dispatch loop (see
*Fallback wiring* under Integration points), with an identical signature, so the
later migration to the hook runner is a registration change, not a rewrite. This
matches the ROADMAP's "wire standalone node first, migrate to a hook later"
guidance for Wave-0-dependent features.

### The shared HITL interrupt (the integration contract with plan 02)

Plan 02 defines a typed interrupt payload `(kind, reason, payload)` raised via
LangGraph `interrupt()`, a driver loop in `main.py` / `chat_once.py` that detects
`__interrupt__` and re-invokes with `Command(resume=...)`, and helpers in a new
`app/graph/interrupts.py`. The `ask` path raises:

```python
# conceptual — exact constructor lives in app/graph/interrupts.py (plan 02)
raise_hitl_interrupt(kind="tool_permission", reason=decision.reason,
                     payload=PermissionRequest(qualified_name=qname,
                                               namespace=ns, args=args,
                                               source=source))
```

The human's resume payload is a `PermissionResume(approved: bool,
scope: Literal["once","thread","always"])`. For non-interactive `chat_once`,
plan 02's contract is **default-deny** on an unanswered interrupt — which is
exactly the safe default this feature wants.

## Architecture

The graph topology is **unchanged** — no new node, no new edge. The gate lives
*inside* `dynamic_tool_node`'s existing per-call loop. The only structural
addition is the `interrupt()` raised on the `ask` path, which LangGraph surfaces
to the driver loop that plan 02 already adds.

```
                       dynamic_tool_node  (app/graph/nodes.py)
  ┌──────────────────────────────────────────────────────────────────────┐
  │ for tc in last.tool_calls:                                            │
  │     name  = tc["name"]                                                │
  │     qname = resolve_qualified(name, invoke_name_map, registry)  ◀── enforce on RESOLVED name
  │                                                                       │
  │     ┌── permission gate (pre_tool hook / standalone) ──────────────┐ │
  │     │  decision = policy.evaluate(qname, source,                   │ │
  │     │                   thread_grants=state["tool_permissions"],   │ │
  │     │                   durable_grants=load_durable(store,user,ag))│ │
  │     │                                                              │ │
  │     │   allow ──────────────────────────────► fall through        │ │
  │     │   deny  ─► error ToolMessage (same shape as "not active") ─► continue
  │     │   ask   ─► interrupt(PermissionRequest) ──┐                  │ │
  │     └────────────────────────────────────────── │ ─────────────────┘ │
  │                                                  ▼                    │
  │                                   ╔══════════════════════════╗        │
  │                                   ║  HITL driver (plan 02)   ║        │
  │                                   ║  render → human decides  ║        │
  │                                   ║  Command(resume=...)     ║        │
  │                                   ╚════════════╤═════════════╝        │
  │                                                ▼                      │
  │                       approved? ── no ─► error ToolMessage ─► continue│
  │                                  └─ yes ─► (persist grant per scope)  │
  │                                            await tool.ainvoke ───────►│  result ToolMessage
  └──────────────────────────────────────────────────────────────────────┘

  grant scopes:
    once    → not persisted; valid only for this resolved call
    thread  → state_update["tool_permissions"] += [qname]   (carried by checkpointer)
    always  → store.put(("permissions", user_id, agent_id), qname, {...})  (durable)
```

**Why the gate is *inside* the loop, not a separate node:** a single turn can
emit several `tool_calls`. Some may be `allow`, some `ask`, some `deny`. A node
boundary could only gate the whole batch. Gating per-call inside the existing
`for tc in last.tool_calls` loop lets each call get its own verdict, and lets an
`ask` for call *N* interrupt while calls *1..N-1* have already produced their
`ToolMessage`s. Resume semantics for partially-completed batches are handled
below (*Risks — partial-batch resume*).

## Key Abstractions — data shapes

```python
# app/permissions/models.py
from typing import Literal
from pydantic import BaseModel, field_validator

Action = Literal["allow", "deny", "ask"]
Scope  = Literal["once", "thread", "always"]

class PermissionRule(BaseModel):
    pattern: str                      # glob over qualified name, e.g. "playwright:*", "*:browser_*"
    action: Action

class PermissionPolicy(BaseModel):
    version: str = "1"
    enabled: bool = True              # master flag: false → every tool allowed (today's behavior)
    default_action: Action = "allow"  # verdict when no rule and no grant matches
    # Ordered, first-match-wins within each list is NOT used; instead deny > ask > allow
    # precedence is applied across all matching rules (see evaluate()).
    deny:  list[str] = []             # globs forced to deny  (highest precedence)
    ask:   list[str] = []             # globs requiring approval
    allow: list[str] = []             # globs explicitly allowed (lowest precedence)
    dangerous_default_deny: list[str] = ["shell:*"]  # always-deny unless explicitly allow-listed
    remember_default_scope: Scope = "thread"         # default remembered scope on approval

    @field_validator("deny", "ask", "allow", "dangerous_default_deny")
    @classmethod
    def _nonempty(cls, v): return [g for g in v if g and g.strip()]

class PermissionDecision(BaseModel):
    action: Action
    reason: str = ""
    scope: Scope = "once"             # only meaningful for ask→approved path
    matched_pattern: str = ""

class PermissionRequest(BaseModel):  # interrupt payload (consumed by plan 02 renderer)
    qualified_name: str
    namespace: str
    source: Literal["local", "mcp"]
    args_preview: dict                # redacted/truncated tool args for the human

class PermissionResume(BaseModel):   # resume payload (produced by plan 02 driver)
    approved: bool
    scope: Scope = "once"
```

**Precedence (the safety core), evaluated in `PermissionPolicy.evaluate`:**

1. If `enabled is False` → `allow` (feature fully bypassed; today's behavior).
2. If qname matches any glob in `dangerous_default_deny` **and** matches no glob
   in `allow` → `deny`. (Shell and flagged-dangerous tools are deny-unless-allowlisted.)
3. If qname is in `durable_grants` (store) or `thread_grants` (state) → `allow`.
   (Remembered approvals short-circuit before re-prompting — kills approval fatigue.)
4. If qname matches any `deny` glob → `deny`.
5. If qname matches any `ask` glob → `ask`.
6. If qname matches any `allow` glob → `allow`.
7. Otherwise → `default_action`.

`deny > ask > allow` so a broad `ask: ["mcp_*:*"]` can't be silently overridden
by a narrow `allow`. Step 2 is *above* the remembered-grant check so a dangerous
tool can never be permanently allow-always'd by accident unless it is **also**
explicitly in the `allow` list (defense in depth for plan 10 / shell).

Glob matching uses `fnmatch.fnmatchcase` over the qualified name; both
`namespace:*` and `*:tool` and `ns:tool_*` forms work, satisfying the
"MCP namespace globs work" acceptance criterion.

## New / Changed Files

```
app/permissions/
  __init__.py            # re-exports: PermissionPolicy, evaluate, make_permission_hook, durable grant helpers
  models.py              # PermissionPolicy, PermissionDecision, PermissionRequest, PermissionResume, Action, Scope
  policy.py              # evaluate(policy, qname, source, thread_grants, durable_grants) -> PermissionDecision
  store.py               # load_durable_grants / save_durable_grant  (("permissions", user_id, agent_id) namespace)
  hook.py                # make_permission_pre_tool_hook(policy, store) -> Hook (plan 01 protocol)
  gate.py                # check_permission(...) standalone gate (fallback when plan 01 not merged)

app/agents/<agent_id>/permissions.yaml    # per-agent allow/deny/ask globs (NEW config file)

app/core/config.py        # + load_permissions_policy(path) -> PermissionPolicy
app/core/agent_profiles.py# + AgentProfile.load_permissions()  (per-file root fallback)
app/graph/state.py        # + tool_permissions: Annotated[list[str], _merge_unique]  (coordinate w/ plan 08)
app/graph/nodes.py        # resolve qualified name + permission gate before `await tool.ainvoke`
app/graph/graph.py        # build policy from profile; pass into make_dynamic_tool_node
app/graph/interrupts.py   # (plan 02) raise_hitl_interrupt — consumed, not created here
tests/test_permissions.py
```

### `app/permissions/policy.py`

```python
import fnmatch
from app.permissions.models import PermissionPolicy, PermissionDecision

def _matches(qname: str, globs: list[str]) -> str | None:
    for g in globs:
        if fnmatch.fnmatchcase(qname, g):
            return g
    return None

def evaluate(
    policy: PermissionPolicy,
    qname: str,
    source: str,                        # "local" | "mcp"
    thread_grants: set[str],
    durable_grants: set[str],
) -> PermissionDecision:
    if not policy.enabled:
        return PermissionDecision(action="allow", reason="permissions disabled")

    # (2) dangerous-default-deny unless explicitly allow-listed
    dpat = _matches(qname, policy.dangerous_default_deny)
    if dpat and _matches(qname, policy.allow) is None:
        return PermissionDecision(action="deny",
            reason=f"'{qname}' is default-deny (dangerous); not in allow list",
            matched_pattern=dpat)

    # (3) remembered grants short-circuit the prompt
    if qname in durable_grants:
        return PermissionDecision(action="allow", reason="allow-always (durable grant)")
    if qname in thread_grants:
        return PermissionDecision(action="allow", reason="allow-this-thread (thread grant)")

    # (4) deny > (5) ask > (6) allow
    if (p := _matches(qname, policy.deny)):
        return PermissionDecision(action="deny", reason=f"denied by rule '{p}'", matched_pattern=p)
    if (p := _matches(qname, policy.ask)):
        return PermissionDecision(action="ask", reason=f"approval required by rule '{p}'",
                                  scope=policy.remember_default_scope, matched_pattern=p)
    if (p := _matches(qname, policy.allow)):
        return PermissionDecision(action="allow", reason=f"allowed by rule '{p}'", matched_pattern=p)

    # (7) default
    return PermissionDecision(action=policy.default_action,
                              reason=f"default action ({policy.default_action})")
```

Pure, synchronous, no I/O — fully unit-testable offline with hand-built grant
sets. The store round-trip lives in `store.py`; the node fetches durable grants
once per turn and passes them in.

### `app/permissions/store.py` — durable allow-always grants

```python
# Mirrors app/memory/store.py exactly: ("permissions", user_id, agent_id) namespace,
# works on SqliteStore (dev) and PostgresStore (prod) with no code difference.

def load_durable_grants(store, user_id: str, agent_id: str) -> set[str]:
    items = store.search(("permissions", user_id, agent_id))
    return {item.value["qualified_name"] for item in items}

def save_durable_grant(store, user_id: str, agent_id: str, qualified_name: str) -> None:
    # key = qualified_name so re-approving is idempotent (overwrites, never duplicates)
    store.put(("permissions", user_id, agent_id), qualified_name,
              {"qualified_name": qualified_name})
```

Keying the store entry on `qualified_name` (not a random uuid like `save_memory`)
makes allow-always **idempotent** — re-approving the same tool overwrites rather
than accumulating. A future `revoke` is a `store.delete((...), qualified_name)`.

### `app/permissions/hook.py` — the `pre_tool` hook (plan 01 integration)

```python
from app.permissions.models import PermissionRequest
from app.permissions.policy import evaluate
from app.permissions.store import load_durable_grants

def make_permission_pre_tool_hook(policy, store):
    """Return a Hook (plan 01 protocol) registered on the `pre_tool` event.

    The hook receives the resolved qualified name + tool args + RunnableConfig
    (carrying user_id/agent_id) + current state. It returns the plan-01 HookResult
    union: allow / deny(message) / interrupt(payload)."""
    def pre_tool(ctx):                     # ctx shape defined by plan 01
        qname   = ctx.qualified_name        # already RESOLVED by the node (see nodes.py change)
        source  = ctx.source
        user_id = ctx.config["configurable"].get("user_id", "default")
        agent_id= ctx.config["configurable"].get("agent_id", "default")
        thread  = set(ctx.state.get("tool_permissions", []))
        durable = load_durable_grants(store, user_id, agent_id)

        d = evaluate(policy, qname, source, thread, durable)
        if d.action == "allow":
            return ctx.allow()
        if d.action == "deny":
            return ctx.deny(message=d.reason)
        # ask → hand off to the shared HITL interrupt (plan 02)
        return ctx.interrupt(PermissionRequest(
            qualified_name=qname, namespace=qname.split(":", 1)[0],
            source=source, args_preview=_redact(ctx.args)))
    return pre_tool
```

When plan 01 is not yet merged, the identical body lives in
`app/permissions/gate.py` as `check_permission(...)` returning a small
`GateResult` enum, called inline from the node (see below).

### `app/agents/<agent_id>/permissions.yaml`

```yaml
version: "1"
enabled: true                 # false → bypass entirely (every tool allowed)
default_action: allow         # verdict when nothing matches; tighten to "ask" for a locked-down agent

# Highest precedence: deny-unless-explicitly-allow-listed. Shell lives here so
# plan 10 (Shell Execution) is default-deny the moment it registers a "shell" tool.
dangerous_default_deny:
  - "shell:*"

deny:
  - "*:browser_run_code_unsafe"     # never let the model run arbitrary code in the browser
  - "*:*delete*"                    # block obviously destructive MCP verbs by glob

ask:
  - "playwright:*"                  # approve any browser action once per thread
  - "telegram:*"                    # approve sending/reacting to messages
  - "*:*write*"                     # approve writes regardless of namespace

allow:
  - "rag:*"                         # local read-only tools always allowed
  - "memory:*"

remember_default_scope: thread      # on approval, remember for the rest of this thread by default
```

A missing file → `PermissionPolicy()` defaults: `enabled=True`,
`default_action="allow"`, `dangerous_default_deny=["shell:*"]`, empty
allow/deny/ask. Net effect for an agent with no MCP and no shell: **identical to
today** (everything allowed) — zero behavior change until an operator writes
rules. The `researcher` agent (no active MCP) needs no `permissions.yaml`; the
`default` agent can ship one with the read-only allow block above.

### `app/core/config.py` — loader

```python
def load_permissions_policy(path: str | Path | None = None):
    """Load permissions.yaml → PermissionPolicy.  Mirrors load_compaction_config /
    load_policies: a missing file yields safe defaults (enabled, default allow,
    shell default-deny)."""
    from app.permissions.models import PermissionPolicy
    path = Path(path) if path is not None else Path("permissions.yaml")
    if not path.exists():
        return PermissionPolicy()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return PermissionPolicy(**data)
```

### `app/core/agent_profiles.py` — per-agent resolution

```python
def load_permissions(self) -> "PermissionPolicy":
    from app.core.config import load_permissions_policy
    return load_permissions_policy(self._resolve("permissions.yaml"))
```

Identical to `load_policies` / `load_compaction_config` (~lines 79-85): per-file
fallback to project root via the existing `self._resolve(...)`.

### `app/graph/state.py` — the thread-grant field

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    # NEW (this plan) — coordinate the addition with plan 08's `todos` in one batch:
    tool_permissions: Annotated[list[str], _merge_unique]   # qualified names granted this thread
```

`tool_permissions` reuses the **existing** `_merge_unique` reducer +
`ReplaceActiveTools` sentinel (~lines 9-33) verbatim — it is a thread-accumulated
set of qualified names exactly like `active_tools`. Being a JSON list of strings,
it survives the SqliteSaver/PostgresSaver checkpoint round-trip, so a
`--thread`-resumed session keeps its thread grants. **Coordination note (per the
README + ROADMAP):** plans 05, 06, 08, 09 all add `AgentState` fields; batch this
addition with plan 08's `todos` field through a single owner to avoid merge
churn. No new reducer is introduced — both new custom-merge fields follow the
`active_tools` precedent.

## Integration points (exact file:line refs)

### 1. `app/graph/nodes.py` — resolve the qualified name, then gate

The dispatch loop already computes `invoke_name`
(`invoke_name_map.get(name, name)`, ~line 269) but throws away the *qualified*
form. We add a resolution that yields the canonical `namespace:tool` for the
policy key, reusing the same maps the node already builds at ~lines 220-240.

**Resolution (enforce on RESOLVED name — the anti-bypass requirement):**

- `tool_map` / `invoke_name_map` (~220-240) already register, for each active
  tool, the qualified name (`qname`), its underscore alias (`qname.replace(":","_")`),
  and the raw tool name — all pointing at the same object. We add a parallel
  `qualified_name_map: dict[str, str]` filled in the *same* loop (~228-240) that
  maps **every** alias → the canonical `qname`. For `core_tools` / `meta_tools`
  (which have no namespace prefix in `tool_map`), look up the registry:
  `registry.resolve_qualified_name(name)` (`app/tools/registry.py` ~105-110)
  returns the canonical `namespace:tool` or `None` for ambiguous/unknown.

**Gate placement** — between the unknown-tool guard (~254-262) and the
`await tool.ainvoke` (~270):

```python
for tc in last.tool_calls:
    name = tc["name"]
    args = dict(tc.get("args", {}))
    call_id = tc.get("id", "")

    if name not in tool_map:                       # existing ~254-262, unchanged
        out_messages.append(ToolMessage(... "is not active" ..., status="error"))
        continue

    # NEW: resolve canonical qualified name for the policy key
    qname = qualified_name_map.get(name) or registry.resolve_qualified_name(name) or name
    source = registry.source_of(qname)             # tiny helper added to ToolRegistry

    # NEW: permission gate (pre_tool hook from plan 01, or standalone gate fallback)
    decision = check_permission(
        permission_policy, qname, source,
        thread_grants=set(state.get("tool_permissions", [])),
        durable_grants=durable_grants,             # fetched once per turn (see below)
    )
    if decision.action == "deny":
        out_messages.append(ToolMessage(
            f"Tool '{qname}' is not permitted by policy ({decision.reason}).",
            tool_call_id=call_id, status="error",   # SAME shape as the "not active" path
        ))
        continue
    if decision.action == "ask":
        resume = interrupt(PermissionRequest(       # plan 02 helper; pauses graph here
            qualified_name=qname, namespace=qname.split(":",1)[0],
            source=source, args_preview=_redact(args)).model_dump())
        approved = bool(resume and resume.get("approved"))
        if not approved:
            out_messages.append(ToolMessage(
                f"Tool '{qname}' was not approved.",
                tool_call_id=call_id, status="error"))
            continue
        scope = resume.get("scope", "once")
        if scope == "thread":
            state_update.setdefault("tool_permissions", [])
            state_update["tool_permissions"].append(qname)   # merged by _merge_unique
        elif scope == "always":
            save_durable_grant(store, user_id, agent_id, qname)
        # scope == "once" → run without remembering
    # allow (or approved ask) → fall through to existing dispatch

    invoke_name = invoke_name_map.get(name, name)  # existing ~269
    result = await tool_map[name].ainvoke(...)     # existing ~270, unchanged
```

Notes:
- The `deny` `ToolMessage` deliberately reuses `status="error"` and the
  continue-the-loop shape of the existing unknown-tool branch (~254-262), so the
  LLM treats it as a recoverable tool failure and can choose another path.
- `durable_grants`, `user_id`, `agent_id`, `store`, and `permission_policy` are
  closed over by the node factory (see graph.py change) and `durable_grants` is
  fetched **once at the top of `dynamic_tool_node`** (one `store.search` per turn),
  not per call.
- `state_update` already exists in the node (~247) and is already returned as a
  `Command(update=...)` when non-empty (~300-301); `tool_permissions` rides that
  same mechanism, so the thread grant is persisted by the checkpointer exactly
  like `active_tools` updates from `load_tools`.

### 2. `ToolRegistry` — a tiny `source_of` helper

`app/tools/registry.py` already stores `ToolDescriptor.source` (~line 18). Add:

```python
def source_of(self, qualified_name: str) -> str:
    d = self._descriptors.get(qualified_name)
    return d.source if d else "local"
```

### 3. `app/graph/graph.py` — build the policy, thread it into the node

`make_dynamic_tool_node` is constructed at `app/graph/graph.py` ~line 238
(`tool_node = make_dynamic_tool_node(core_tools, meta_tools, registry, _tool_cap)`).
Extend its signature to accept the policy + store, built from the profile right
after the tool policy is loaded (~line 197):

```python
permission_policy = profile.load_permissions()
...
tool_node = make_dynamic_tool_node(
    core_tools, meta_tools, registry, _tool_cap,
    permission_policy=permission_policy, store=store,
)
```

When plan 01's `HookRunner` is available, the node instead receives the runner
and calls `runner.run("pre_tool", ctx)`; `make_permission_pre_tool_hook(policy,
store)` is registered into that runner at graph build. Either way `graph.py`
owns constructing the policy from the profile — symmetric with how it builds the
guardrail evaluator (~240-241) and compaction node (~244).

### 4. `app/main.py` / `app/cli/chat_once.py` — interrupt driver (owned by plan 02)

This plan **consumes** plan 02's driver loop; it does not modify `main.py`
itself. Plan 02 wraps `graph.ainvoke` (`app/main.py` ~line 74) to detect
`__interrupt__`, render the `PermissionRequest`, collect a decision, and resume
with `Command(resume=PermissionResume(...).model_dump())`. For `chat_once`
(non-interactive), plan 02's default-deny-on-interrupt contract means an `ask`
tool auto-denies in single-shot mode — the safe default. This plan only supplies
the `PermissionRequest` renderer text (a short helper plan 02 can call to format
the prompt: tool name, namespace, redacted args, and the `once/thread/always`
options).

### Fallback wiring (plan 01 not yet merged)

If F4 Hooks is unmerged when F6 starts, ship `check_permission(...)` in
`app/permissions/gate.py` with the exact signature shown in the nodes.py snippet
above and call it inline. The later migration to plan 01 is: move the body into
`make_permission_pre_tool_hook`, register it on `pre_tool`, and replace the inline
call with `runner.run("pre_tool", ...)`. No data-shape changes.

## Dependencies

- **Hard:** `01-hooks-framework.md` (the `pre_tool` event + `Hook` protocol +
  `HookRunner`), `02-hitl-interrupt-plumbing.md` (the typed interrupt, the driver
  loop, `Command(resume=...)`, and `app/graph/interrupts.py` helpers). Both are
  Wave 0; this is Wave 2. The fallback wiring above lets F6 *start* against
  intended contracts before F4 lands, but it cannot *ship the ask path* without
  F5's driver loop.
- **Coordination (not blocking):** `08-task-execution-todo.md` — batch the
  `tool_permissions` `AgentState` field with plan 08's `todos` field.
- **Downstream:** `10-shell-execution.md` relies on this system being
  **default-deny for shell** — the `dangerous_default_deny: ["shell:*"]` default
  is what makes a shell tool ungated-by-default impossible. Do not relax that
  default without revisiting plan 10.
- **No new pip dependency.** `fnmatch` is stdlib; `interrupt` / `Command` come
  from `langgraph` (already installed); the store API
  (`store.put/search/delete`) is already used by `app/memory/store.py`.

## Risks & mitigations

- **Bypass via raw vs qualified tool names.** A model calling `browser_navigate`
  instead of `playwright:browser_navigate` could dodge a `playwright:*` rule if
  the gate keyed on `tc["name"]`. **Mitigation:** the gate keys on the
  **resolved** qualified name from `qualified_name_map` /
  `registry.resolve_qualified_name`, built from the same `invoke_name_map`
  machinery (`app/graph/nodes.py` ~220-240) that already proves these aliases all
  point at one tool. Dedicated test: call the same MCP tool by raw, underscore,
  and qualified name — all three must hit the same verdict.
- **Approval fatigue.** Asking on every call trains users to rubber-stamp.
  **Mitigations:** (a) remembered grants (`thread` / `always`) short-circuit the
  prompt in `evaluate` step 3, *above* the `ask` check; (b) sensible
  `allow: ["rag:*","memory:*"]` defaults so read-only local tools never prompt;
  (c) `remember_default_scope: thread` so one approval covers the rest of the
  thread.
- **Partial-batch resume.** A turn with `[allow A, ask B, allow C]` interrupts at
  B; on resume LangGraph re-enters `dynamic_tool_node` from the top. **Mitigation:**
  the node is **idempotent across resume** — A and C already produced their
  `ToolMessage`s in the prior (pre-interrupt) `out_messages`, which the
  `add_messages` reducer persisted; on resume the loop must skip `tool_calls`
  whose `tool_call_id` already has a `ToolMessage` in `state["messages"]`. Add a
  guard at loop top: `answered = {m.tool_call_id for m in state["messages"] if
  isinstance(m, ToolMessage)}; if call_id in answered: continue`. (This is also
  generally robust against double-dispatch.) Test with a 3-call batch where the
  middle call interrupts.
- **Dangerous tool allow-always'd by accident.** **Mitigation:**
  `dangerous_default_deny` is checked (step 2) *before* the remembered-grant
  check (step 3), so a shell-class tool stays denied unless it is **explicitly**
  in `allow`. An approval prompt for such a tool never offers `always` unless the
  policy author opted in.
- **Hot-path latency.** Gating every call adds a glob scan + (per-turn) one
  `store.search`. **Mitigation:** `enabled=False` returns `allow` on the first
  line (zero overhead when unconfigured, matching the hooks "zero overhead"
  acceptance bar); durable grants are fetched **once per turn**, not per call;
  glob lists are short. Same fast-path discipline as the empty `denylist` today.
- **Args leakage in the prompt.** The `PermissionRequest.args_preview` could
  surface secrets (tokens, PII) to the operator/log. **Mitigation:** `_redact`
  truncates long values and masks keys matching `*token*|*key*|*secret*|*password*`
  before the args enter the interrupt payload.
- **Interrupt vs compaction/reprompt machinery.** Plan 02 already flags ordering
  with compaction and the empty-reply reprompt loop (`app/graph/graph.py`
  ~134-169). **Mitigation:** the gate raises `interrupt` only inside
  `dynamic_tool_node` (the `tools` node), never inside `agent`; compaction runs
  at *turn entry* before `agent` and defers when the last message has pending
  `tool_calls`, so a mid-batch interrupt cannot collide with a compaction pass.
- **`chat_once` cannot prompt.** **Mitigation:** plan 02's non-interactive
  default-deny — an `ask` tool auto-denies in single-shot mode and returns the
  clean deny `ToolMessage`; the run never hangs.
- **Store divergence dev vs prod.** **Mitigation:** durable grants use the same
  `store.put/search` API and the same `(ns, user_id, agent_id)` keying as
  `app/memory/store.py`, which already works on both `SqliteStore` and
  `PostgresStore`. No backend-specific code.

## Acceptance criteria

1. An `ask` tool **prompts** (raises the HITL interrupt; CLI renders it) and
   **only runs on approval**; on denial it returns a clean error `ToolMessage`
   and the turn continues.
2. A `deny` tool is **never dispatched** and returns an error `ToolMessage` in
   the same shape (`status="error"`, loop continues) as the existing "not active"
   path.
3. **allow-always** (`scope="always"`) skips future prompts for that tool across
   sessions (durable in the store, per user+agent); **allow-this-thread**
   (`scope="thread"`) skips prompts for the rest of the thread (survives
   `--thread` resume via the checkpointer); **allow-once** runs without
   remembering.
4. **MCP namespace globs work** — `playwright:*`, `*:browser_*`, and `telegram:*`
   all classify their tools correctly.
5. The gate enforces on the **resolved qualified name**: the same MCP tool called
   by raw / underscore / qualified name yields the same verdict.
6. **shell is default-deny** without any explicit rule
   (`dangerous_default_deny: ["shell:*"]`), satisfying plan 10's precondition.
7. `enabled: false` (or a missing `permissions.yaml`) → behavior **identical to
   today**: every tool allowed, zero added latency on the fast path.
8. `mypy .` clean; existing scenarios in `tmp/` (via
   `python -m app.cli.run_scenarios`) still pass.

## Testing

**Unit — `evaluate` (pure, offline):**
- `enabled=False` → always `allow`.
- Precedence: `deny` beats `ask` beats `allow`; `dangerous_default_deny` beats a
  remembered grant; explicit `allow` lifts a tool out of `dangerous_default_deny`.
- Remembered grants (thread / durable) short-circuit to `allow` above the `ask`
  rule.
- Glob forms: `ns:*`, `*:tool`, `ns:tool_*`, `*:*write*` all match as expected.
- `default_action` applies only when nothing else matches.

**Unit — durable store (`store.py`):**
- `save_durable_grant` then `load_durable_grants` round-trips on a real
  `SqliteStore`; re-saving the same qname is idempotent (no duplicate). Run the
  same test against `PostgresStore` in CI if a DB is available (mark skip
  otherwise).

**Node — `dynamic_tool_node` (with a stub policy + in-memory store):**
- `allow` → tool dispatched, result `ToolMessage` returned.
- `deny` → no dispatch; error `ToolMessage`, `status="error"`; loop continues to
  the next call in the batch.
- `ask` + resume-approved (`once`) → tool runs, no grant persisted.
- `ask` + resume-approved (`thread`) → `Command.update["tool_permissions"]`
  contains the qname; a second call in a later turn does **not** re-prompt.
- `ask` + resume-approved (`always`) → `save_durable_grant` called; a fresh
  thread (new state, same user+agent) does **not** re-prompt.
- `ask` + resume-denied → error `ToolMessage`, no dispatch.
- **Anti-bypass:** dispatch the same MCP tool by raw, underscore, and qualified
  name; assert all three hit the same verdict.
- **Partial-batch resume:** a 3-call batch `[allow, ask, allow]`; simulate
  interrupt+resume; assert the two `allow` calls are not double-dispatched
  (answered-id guard) and all three `tool_call_id`s end with exactly one
  `ToolMessage`.

**Integration:**
- `permissions.yaml` with `ask: ["playwright:*"]`; scripted approve → tool runs;
  scripted deny → clean refusal; resume `--thread` and assert a `thread`-scoped
  grant from the prior session is honored (no re-prompt) — proves checkpoint +
  store carry-over.
- Missing `permissions.yaml` → run a normal tool-using scenario unchanged
  (regression: today's behavior preserved).
- `chat_once` against an `ask` tool → auto-deny, clean message, no hang.

**Verification gate:** `mypy .` + `pytest tests/test_permissions.py` +
`python -m app.cli.run_scenarios` (no regressions) + a manual smoke test:
`python -m app.main --user test` → trigger an `ask` MCP tool → approve once →
deny next → allow-always → confirm the fourth call skips the prompt.

## Phased task checklist

**Phase 0 — Contracts & scaffolding (can start before F4/F5 merge).**
- [ ] `app/permissions/models.py` — `PermissionPolicy`, `PermissionDecision`,
      `PermissionRequest`, `PermissionResume`, `Action`, `Scope`.
- [ ] `app/permissions/policy.py` — `evaluate(...)` with the 7-step precedence;
      full unit tests (pure, offline).
- [ ] `app/permissions/store.py` — `load_durable_grants` / `save_durable_grant`
      (`("permissions", user_id, agent_id)`); round-trip test on `SqliteStore`.
- [ ] `app/core/config.py` — `load_permissions_policy` (missing → safe defaults).
- [ ] `app/core/agent_profiles.py` — `AgentProfile.load_permissions`.
- [ ] `app/agents/default/permissions.yaml` — read-only allow block + shell
      default-deny example.

**Phase 1 — State + standalone gate (deny/allow, no ask yet).**
- [ ] `app/graph/state.py` — add `tool_permissions` (reuse `_merge_unique`);
      **batch with plan 08's `todos`**.
- [ ] `ToolRegistry.source_of`.
- [ ] `app/graph/nodes.py` — build `qualified_name_map`; fetch durable grants
      once/turn; gate `allow`/`deny` before `await tool.ainvoke`; deny
      `ToolMessage` mirrors the "not active" shape; answered-id guard at loop top.
- [ ] `app/permissions/gate.py` — `check_permission(...)` standalone fallback.
- [ ] `app/graph/graph.py` — build `permission_policy` from profile; thread into
      `make_dynamic_tool_node`.
- [ ] Node tests: allow dispatches, deny blocks, anti-bypass (raw/underscore/qualified).

**Phase 2 — The ask path (depends on F5 HITL plumbing).**
- [ ] Raise the shared interrupt with `PermissionRequest` on `ask`; consume
      `PermissionResume` on resume.
- [ ] Persist grants by scope: `once` (none), `thread` (`state_update`),
      `always` (`save_durable_grant`).
- [ ] `_redact` for `args_preview`.
- [ ] Node tests: approve(once/thread/always), deny, partial-batch resume,
      allow-always skips on a fresh thread.
- [ ] `chat_once` auto-deny path (plan 02 contract) verified.

**Phase 3 — Hook migration (depends on F4 Hooks).**
- [ ] `app/permissions/hook.py` — `make_permission_pre_tool_hook(policy, store)`
      returning a plan-01 `Hook`.
- [ ] Register the hook on `pre_tool` in `graph.py`; replace the inline
      `check_permission` call with `runner.run("pre_tool", ctx)`.
- [ ] Confirm zero behavior change vs the Phase 1/2 inline gate (parity test).

**Phase 4 — Polish & observability.**
- [ ] Langfuse span / log line per decision (qname, action, matched_pattern,
      scope) — wire into the existing Langfuse handler.
- [ ] Optional `revoke` helper (`store.delete`) + a `manage_agents`-style CLI to
      list/clear durable grants per user+agent.
- [ ] Tune `default` agent `permissions.yaml` against real MCP servers
      (playwright, telegram, langfuse) once they are wired.
- [ ] Document the `dangerous_default_deny` contract in CLAUDE.md and cross-link
      from `10-shell-execution.md`.
```
