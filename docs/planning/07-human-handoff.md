# Human Handoff Plan

> Wave 2 · Track B · Size M · Hard dep: [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md)
> Soft synergy: guardrails (`app/guardrails/`). **Shares files with [`06-tool-permission-system.md`](06-tool-permission-system.md)** (`app/graph/nodes.py`, `app/graph/graph.py`, `app/graph/state.py`) — see *Sequencing & merge-conflict avoidance*.

## Context

The agent today has exactly two terminal outcomes for a user turn:

1. **A normal LLM reply** — `agent → output_guard → END` (or `agent → END`).
2. **A guardrail refusal** — `input_guard`/`output_guard` short-circuits to `END` with a canned `AIMessage` refusal and **no LLM call** (`app/guardrails/nodes.py:34`, `:56`).

Both outcomes are *fully autonomous*: the graph always runs to `END` in a single `graph.ainvoke(...)` call, and the driver (`app/main.py:74`, `app/cli/chat_once.py:69`) reads `result["messages"][-1]` and prints it. There is **no path that pauses the run, surfaces it to a human operator, and resumes with a human-authored answer.**

That gap matters for the cases where a canned refusal is the *wrong* response — a self-harm disclosure, a financial/legal decision, an account action the agent must not take unilaterally. Today the guardrail's only lever is "refuse and end." Human Handoff adds a third terminal-but-resumable outcome:

```
escalate → pause (interrupt) → notify a human → collect a human reply → resume → human reply becomes the assistant turn
```

The escalation can be triggered two ways:

- **Agent-initiated** — a new core tool, `request_handoff(reason)`, that the LLM calls when it judges a conversation needs a human (registered exactly like `save_memory` in `app/tools/bootstrap.py:30`).
- **Policy-initiated** — a guardrail category (e.g. `self_harm`, `financial_advice`) routes to handoff **instead of** a refusal, when the agent's policy marks that rule `action: handoff`.

This plan is the **escalation consumer** of the shared HITL interrupt contract defined in [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md). Plan 02 owns `interrupt()` plumbing, the typed interrupt payload, and the driver-side resume loop; plan 06 (tool permissions) is the *other* consumer. This plan adds `kind="handoff"` payloads and the handoff-specific state, node, tool, and config.

### Dependency status (important)

At the time of writing, [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md) is **listed but not yet authored** (the file is referenced in [`README.md`](README.md) Wave 0 but does not exist on disk). This plan therefore (a) **specifies the shared contract it needs from 02** so 02 can be written against it, and (b) marks every 02-owned surface with `[02]`. If 02 ships a different field name, only the marked lines change here.

**Contract this plan requires from 02** (the minimum surface):

```python
# app/graph/interrupts.py    (owned by plan 02)
from typing import Literal, TypedDict

class HITLRequest(TypedDict):
    kind: Literal["handoff", "tool_permission"]   # 06 adds "tool_permission"
    reason: str            # human-readable why-we-paused
    payload: dict          # kind-specific data (handoff: {category, thread_id, ...})

class HITLResponse(TypedDict):
    kind: Literal["handoff", "tool_permission"]
    action: str            # handoff: "reply" | "takeover" | "abort"
    text: str              # the human-authored message (handoff: the reply to inject)

def raise_hitl(req: HITLRequest):
    """Thin wrapper over langgraph.types.interrupt(req); returns the resume value."""
    from langgraph.types import interrupt
    return interrupt(req)   # value supplied by Command(resume=HITLResponse) on the driver side
```

If 02 is not yet merged when this work starts, ship `app/graph/interrupts.py` here as a **stub** carrying only the two TypedDicts + `raise_hitl`, and let 02 absorb it.

## Key Abstraction(s)

### 1. `request_handoff` core tool — the agent-initiated escalation

A plain `@tool` registered under the `handoff` namespace via `make_handoff_tools(...)`, wired in `build_local_registry` exactly like `make_memory_tools` (`app/tools/bootstrap.py:24-31`). It does **not** return a `ToolMessage` string the way `save_memory` does — it raises the shared HITL interrupt and, on resume, returns the human's reply so the dynamic tool node turns it into the tool result.

```
LLM calls request_handoff(reason)
  → DynamicToolNode.ainvoke (app/graph/nodes.py:217)
  → tool body calls raise_hitl({kind:"handoff", reason, payload})
  → interrupt() suspends the graph at this checkpoint   [02]
  → driver sees __interrupt__, prompts/notifies the human, collects reply  [02 + main.py]
  → driver resumes: Command(resume={kind:"handoff", action:"reply", text:<human>})  [02]
  → interrupt() returns that value; tool body returns text → becomes the ToolMessage
  → agent node runs again with the human's words already in history
```

### 2. The `handoff` guardrail action — the policy-initiated escalation

`PolicyRule` today has `severity: Literal["block","flag"]` (`docs/guardrails.md:33`). Add a new **action** axis so a rule can route to a human instead of refusing. The input/output guard nodes (`app/guardrails/nodes.py`) check it: if a matched, blocking rule carries `action: handoff`, the node **sets handoff state and routes to a `handoff` node** rather than emitting a refusal `AIMessage`.

### 3. `handoff_active` / `handoff_reason` state — "a human is in the loop"

Two `AgentState` fields persist across turns so that **subsequent** turns know a human has been (or is being) looped in. `handoff_active` survives the checkpoint round-trip, so a `--thread` resume of a handed-off conversation still reflects the human-in-loop status (and, in Prod, lets a separate operator pick it up).

### Dev vs. Prod resume — design the payload once, add the transport later

This is the load-bearing constraint (per [`README.md`](README.md) "both, dev-first"):

| | **Dev (in-process)** | **Prod (multi-operator, later)** |
|---|---|---|
| Checkpointer | `SqliteSaver` | `PostgresSaver` |
| Who answers | the **same** operator at the CLI that started the run | a **separate** human, out-of-band (Telegram/web), possibly minutes later, different process |
| Resume mechanism | `graph.ainvoke(Command(resume=...))` in the same `chat()` loop | a worker reads the pending interrupt from the Postgres checkpoint by `thread_id`, then calls `graph.ainvoke(Command(resume=...), config={thread_id})` |
| What this plan builds | **everything** | **nothing new in the graph** — only a new driver/transport that produces the *same* `HITLResponse` payload |

The whole point: **the interrupt payload and the resume payload are identical across Dev and Prod.** The graph never knows whether the human was at the CLI or on Telegram. Prod is "a different process supplies the same `Command(resume=HITLResponse)` keyed by `thread_id`" — an additive driver, not a graph rewrite. We bank this by (a) putting `thread_id` and `category` into `payload` so an out-of-band worker has enough to render the conversation, and (b) keeping the resume value a plain JSON-serializable `HITLResponse`.

## Architecture

Topology adds **one node** (`handoff`) plus a conditional edge out of `agent`/the guards into it. The `interrupt()` itself happens **inside** the `tools` node (for the tool path) or **inside** the `handoff` node (for the policy path) — `interrupt()` is a function call that suspends wherever it runs; it is not a graph edge. So the visible topology change is small; the suspend/resume is a runtime property of the checkpointer.

```
                          ┌──────────────── request_handoff tool raises interrupt() ──────┐
                          │                  (suspends inside `tools`)                     │
                          ▼                                                                │
START → input_guard ─[allowed]─► (compaction) ─► agent ─[tool_calls?]─► tools ─► agent     │
            │                                      │                      ▲                │
            │                                      └─[handoff_active &     │   resume:      │
            │                                         policy action]──► handoff ──► END     │
            │                                                            (interrupt())◄─────┘
            └─[blocked, action=refuse]──────────────────────────────────────────────► END
            └─[blocked, action=handoff]────────────────────────────────────► handoff ─► END
```

Two entry points to `handoff`:

- **Tool path (preferred, no new node strictly required):** `request_handoff` raises the interrupt from *inside* `tools`. The graph never leaves the existing `agent ↔ tools` loop; the interrupt suspends mid-`tools`, the driver resumes, the human's text returns as the `ToolMessage`, and `agent` runs again. This is the minimal, lowest-risk path and the one Phase 1 ships.
- **Policy path (needs the `handoff` node):** a guardrail with `action: handoff` cannot raise the interrupt from `input_guard` cleanly (it would suspend before any agent turn and the resume value has no tool call to attach to). Instead the guard **sets `handoff_active=True` + `handoff_reason` and routes to a dedicated `handoff` node** that raises the interrupt, appends the human reply as an `AIMessage`, and goes to `END`.

**Precedence decision (resolves the "double-routing with guardrail refusals" risk):**

> A guardrail rule's `action` field is the single source of truth. `action: refuse` (default) → today's canned refusal to `END`. `action: handoff` → route to the `handoff` node. **A rule is never both.** Input-guard handoff takes precedence over an agent reply (the run never reaches `agent`). If *both* a guardrail fires `action: handoff` **and** the model later calls `request_handoff` in the same thread, the guardrail wins for that turn (it runs first, at turn entry) and the tool call simply never happens that turn. There is exactly one interrupt per turn.

**Why `interrupt()` and not a custom pause:** LangGraph's `interrupt()` (langgraph 1.x) is the only mechanism that persists the pause into the checkpoint so a `--thread` resume — or, in Prod, a *different* process — can continue. A hand-rolled "return early and re-enter" loses the suspend point across process boundaries, breaking the Prod multi-operator path. This is exactly why 02 is a hard dep.

## New / changed files

```
app/handoff/
  __init__.py
  models.py            # HandoffConfig (pydantic): enabled, prompt text, timeout, fallback
  tools.py             # make_handoff_tools(store?) -> [request_handoff]
app/graph/interrupts.py        # [02] shared HITLRequest/HITLResponse/raise_hitl (stub here if 02 not merged)
app/graph/state.py             # + handoff_active: bool, handoff_reason: str
app/graph/nodes.py             # make_handoff_node(); DynamicToolNode already dispatches the tool (no change needed for tool path)
app/graph/graph.py             # add `handoff` node + conditional edges; route guard action=handoff → handoff
app/guardrails/models.py       # PolicyRule.action: Literal["refuse","handoff"] = "refuse"
app/guardrails/nodes.py        # guards: action=handoff → set handoff state, signal route to handoff
app/tools/bootstrap.py         # build_local_registry: register make_handoff_tools under "handoff"
app/main.py                    # interactive driver: render handoff prompt, collect human reply, resume via Command
app/cli/chat_once.py           # single-shot: --handoff-reply / non-interactive fallback policy
app/agents/<agent_id>/handoff_policy.yaml   # enabled, operator prompt, timeout_seconds, on_timeout fallback
app/core/config.py             # load_handoff_config() (per-file-fallback, mirrors load_compaction_config)
app/core/agent_profiles.py     # AgentProfile.load_handoff_config() (mirrors load_compaction_config @ :84)
tests/test_handoff.py
```

### `app/graph/state.py` — two new fields

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    # NEW (this plan):
    handoff_active: bool          # a human has been looped into this thread
    handoff_reason: str           # why we escalated (tool reason or guardrail category)
```

Both are plain scalars → last-write-wins, no custom reducer → JSON-serializable → survive the SqliteSaver/PostgresSaver round-trip, so `--thread` resume restores "human is in the loop." This follows the exact pattern of `running_summary`/`last_compaction_index` added by chat-compression (`app/graph/state.py:53-54`).

> **State-batch coordination** ([`README.md`](README.md) coordination note): `app/graph/state.py` is the shared contention point for plans 05/06/08/09. These two fields should land in the **same coordinated `AgentState` batch** as plan 06's permission fields to avoid serial merge conflicts. They need no custom merge logic (unlike `active_tools`), so the batch owner can add them verbatim.

### `app/handoff/models.py`

```python
from typing import Literal
from pydantic import BaseModel

class HandoffConfig(BaseModel):
    enabled: bool = True                       # master flag — off → request_handoff tool not registered, action=handoff degrades to refuse
    operator_prompt: str = (                    # shown to the human operator (Dev: CLI)
        "[HUMAN HANDOFF] The agent escalated this conversation.\n"
        "Reason: {reason}\nType your reply to the user (blank = use fallback):"
    )
    timeout_seconds: int | None = None          # None → wait indefinitely (Dev CLI). Prod: bound it.
    on_timeout: Literal["fallback", "refuse", "keep_waiting"] = "fallback"
    fallback_message: str = (                    # used when no human answers within timeout
        "A team member will follow up with you shortly. "
        "In the meantime, is there anything else I can help with?"
    )
    inject_as: Literal["assistant", "tool"] = "assistant"  # tool path → "tool" result; policy path → "assistant"
```

### `app/handoff/tools.py` — the `request_handoff` core tool

```python
from typing import Annotated
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from app.graph.interrupts import raise_hitl   # [02]

def make_handoff_tools(cfg) -> list:
    @tool
    def request_handoff(
        reason: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Escalate this conversation to a human operator when it needs human
        judgement (sensitive personal, financial, legal, or safety matters, or an
        action you must not take alone). Provide a short reason. The human's reply
        is delivered back to the user."""
        thread_id = config["configurable"].get("thread_id", "")
        # Suspends the graph here; resume value is the operator's HITLResponse. [02]
        resp = raise_hitl({
            "kind": "handoff",
            "reason": reason,
            "payload": {"category": "agent_request", "thread_id": thread_id},
        })
        # On resume, return the human text → DynamicToolNode wraps it as the ToolMessage,
        # so the next agent turn already has the human's words in history.
        action = (resp or {}).get("action", "reply")
        if action == "abort":
            return "Handoff aborted by operator; continue assisting normally."
        return (resp or {}).get("text") or cfg.fallback_message

    return [request_handoff]
```

Note the **`config` injection mirrors `save_memory`** exactly (`app/graph/nodes.py:309-317`) — `Annotated[RunnableConfig, InjectedToolArg]`, read `config["configurable"]`. The `DynamicToolNode` already passes `config` and uses `ainvoke` (`app/graph/nodes.py:270`), and already routes a non-`Command` return into a `ToolMessage` (`app/graph/nodes.py:293-298`), so **no tool-node change is needed for the tool path** — `interrupt()` raised inside `ainvoke` propagates up and suspends the graph correctly.

### `app/tools/bootstrap.py` — register like memory tools

```python
def build_local_registry(store: BaseStore, profile=None) -> ToolRegistry:
    from app.graph.nodes import make_memory_tools
    from app.rag.retriever import make_rag_tools
    from app.handoff.tools import make_handoff_tools          # NEW
    from app.core.config import load_handoff_config           # NEW

    registry = ToolRegistry()
    for t in make_rag_tools():
        registry.register(t, "rag")
    for t in make_memory_tools(store):
        registry.register(t, "memory")
    # NEW — gated by handoff_policy.yaml `enabled`
    hcfg = (profile.load_handoff_config() if profile else load_handoff_config())
    if hcfg.enabled:
        for t in make_handoff_tools(hcfg):
            registry.register(t, "handoff")
    return registry
```

`request_handoff` must also be added to each agent's `tool_policy.yaml` `core_tools` so it is **always bound** (it is useless as a deferred tool — the model must be able to reach for it any turn). `build_local_registry` is called in `app/main.py:45`, `app/cli/chat_once.py:63`, and the `build_graph` fallback (`app/graph/graph.py:201`); pass `profile` through so per-agent enablement works (the fallback call already has `profile` in scope).

### `app/graph/nodes.py` — the policy-path `handoff` node

(The tool path needs no node-level change; this node serves the guardrail `action: handoff` path only.)

```python
def make_handoff_node(cfg):
    """Policy-initiated handoff: raise the shared interrupt, append the human reply
    as an assistant message, then END."""
    from langchain_core.messages import AIMessage
    from app.graph.interrupts import raise_hitl   # [02]

    def handoff_node(state: AgentState, config: RunnableConfig) -> dict:
        reason = state.get("handoff_reason", "") or "policy escalation"
        thread_id = config["configurable"].get("thread_id", "")
        resp = raise_hitl({
            "kind": "handoff",
            "reason": reason,
            "payload": {
                "category": state.get("guardrail_category", ""),
                "thread_id": thread_id,
            },
        })
        text = (resp or {}).get("text") or cfg.fallback_message
        return {
            "messages": [AIMessage(content=text)],
            "handoff_active": True,
            "handoff_reason": reason,
        }
    return handoff_node
```

### `app/guardrails/models.py` + `app/guardrails/nodes.py` — the `action` axis

`models.py`: add `action: Literal["refuse", "handoff"] = "refuse"` to `PolicyRule` (alongside the existing `severity`). Default `refuse` → **today's behavior is byte-for-byte unchanged** for every existing policy file.

`nodes.py` — in `make_input_guard_node`, when `blocked` and the matched rule's `action == "handoff"`, do not emit a refusal; instead set handoff state and let routing send it to the `handoff` node:

```python
def input_guard(state: AgentState) -> dict:
    last = state["messages"][-1]
    text = extract_text(last.content)
    blocked, reason, category = evaluator.evaluate_input(text)
    if blocked:
        action = evaluator.action_for(category)          # NEW helper on evaluator
        if action == "handoff":
            return {                                      # NO refusal AIMessage
                "guardrail_blocked": False,               # not a block — a redirect
                "handoff_active": True,
                "handoff_reason": f"guardrail:{category}",
                "guardrail_category": category,
            }
        refusal = _refusal_for_rule(evaluator._policies, category, reason)
        return {"messages": [AIMessage(content=refusal)],
                "guardrail_blocked": True, "guardrail_reason": reason,
                "guardrail_category": category}
    return {"guardrail_blocked": False, "guardrail_reason": "", "guardrail_category": ""}
```

`route_after_input_guard` (referenced at `app/graph/graph.py:266`) must learn a third branch: `handoff_active → "handoff"`, alongside the existing `"agent"`/`"__guardrail_blocked__"`. The output guard gets the symmetric treatment (an `action: handoff` *output* rule replaces the to-be-removed AIMessage with a handoff instead of a refusal — see `app/guardrails/nodes.py:51-71` which already uses `RemoveMessage`).

### `app/graph/graph.py` — wiring

Add the node and edges near the existing guard wiring (`app/graph/graph.py:262-288`):

```python
hcfg = profile.load_handoff_config()
handoff_enabled = hcfg.enabled

if handoff_enabled:
    graph.add_node("handoff", make_handoff_node(hcfg))
    graph.add_edge("handoff", END)

# input-guard routing gains the handoff branch:
if policies.enable_input_guard:
    graph.add_node("input_guard", make_input_guard_node(evaluator))
    graph.add_edge(START, "input_guard")
    routes = {"agent": entry_target, "__guardrail_blocked__": END}
    if handoff_enabled:
        routes["__handoff__"] = "handoff"
    graph.add_conditional_edges("input_guard", route_after_input_guard, routes)
```

For the **agent-router** path: `request_handoff` is a normal tool call, so `_make_agent_router` already routes `agent → tools` on `tool_calls` (`app/graph/graph.py:140`). The interrupt fires inside `tools`; no router change is needed. The only router consideration is **after** resume the loop continues normally (`tools → agent`), which it already does (`app/graph/graph.py:281`).

### `app/main.py` — render handoff, collect reply, resume

The interactive loop (`app/main.py:61-81`) must detect a suspended run and drive the human. `graph.ainvoke` returns a state containing `__interrupt__` when the graph suspended (langgraph 1.x). Replace the single `ainvoke` with a resume loop:

```python
from langgraph.types import Command

async def _run_turn(graph, inputs, config, console, hcfg):
    result = await graph.ainvoke(inputs, config=config)
    while "__interrupt__" in result:
        intr = result["__interrupt__"][0].value          # HITLRequest [02]
        if intr.get("kind") != "handoff":
            # tool-permission interrupts (plan 06) handled by their own driver branch
            raise RuntimeError(f"unhandled interrupt kind={intr.get('kind')}")
        console.print(f"\n[bold yellow]{hcfg.operator_prompt.format(reason=intr['reason'])}[/bold yellow]")
        try:
            human = console.input("[bold yellow]Operator:[/bold yellow] ").strip()
        except (EOFError, KeyboardInterrupt):
            human = ""
        resp = {"kind": "handoff",
                "action": "reply" if human else "abort",
                "text": human or hcfg.fallback_message}
        result = await graph.ainvoke(Command(resume=resp), config=config)   # SAME config → SAME thread
        return result   # one human turn per escalation; loop guards against re-suspend
    return result
```

Key properties:
- **Same `config` (so same `thread_id`)** on the resume `ainvoke` — this is what makes the resume land on the suspended checkpoint, and is *identical* to what a Prod out-of-band worker would do.
- The driver only knows `kind == "handoff"`; it does not know whether the escalation came from the tool or a policy. One render path.
- The blank-input → `fallback_message` path covers the operator-unavailable case at the CLI.

### `app/cli/chat_once.py` — single-shot / non-interactive

`chat_once` has no interactive console, so it must resolve a handoff from arguments or fall back. Add `--handoff-reply <TEXT>` (pre-supplied human answer) and an `--on-handoff {fallback,error}` policy:

```python
parser.add_argument("--handoff-reply", default=None,
                    help="Pre-supplied human reply; used if the agent escalates.")
parser.add_argument("--on-handoff", choices=["fallback", "error"], default="fallback")
...
result = await graph.ainvoke(inputs, config=config)
if "__interrupt__" in result:
    intr = result["__interrupt__"][0].value
    if args.handoff_reply is not None:
        resp = {"kind": "handoff", "action": "reply", "text": args.handoff_reply}
    elif args.on_handoff == "error":
        print(json.dumps({"error": "handoff_required", "reason": intr["reason"],
                          "thread_id": thread_id}), file=sys.stderr); sys.exit(2)
    else:
        resp = {"kind": "handoff", "action": "reply",
                "text": load_handoff_config().fallback_message}
    result = await graph.ainvoke(Command(resume=resp), config=config)
```

The JSON output gains `"handoff": true/false` and `"handoff_reason"` so an LLM-driven caller can detect escalations (the `chat_once` JSON shape already carries `guardrail_*`, `app/cli/chat_once.py:74-82`). `exit(2)` for `--on-handoff error` distinguishes "needs a human" from the existing `exit(1)` "error".

## Config — `app/agents/<agent_id>/handoff_policy.yaml`

```yaml
enabled: true                  # master flag — false → request_handoff unregistered; action=handoff degrades to refuse
operator_prompt: |
  [HUMAN HANDOFF] The agent escalated this conversation.
  Reason: {reason}
  Type your reply to the user (blank = use fallback):
timeout_seconds: null          # null → wait indefinitely (Dev CLI). Prod worker should set a bound.
on_timeout: fallback           # fallback | refuse | keep_waiting
fallback_message: >
  A team member will follow up with you shortly. In the meantime,
  is there anything else I can help with?
inject_as: assistant           # assistant | tool
```

And the guardrail action lives in the **existing** `guardrails_policy.yaml` (no new file for it):

```yaml
input_rules:
  - name: self_harm
    enabled: true
    severity: block
    action: handoff            # NEW — route to a human instead of refusing
    description: "Expressions of self-harm or crisis."
    refusal_message: "..."     # still present; used only if handoff is disabled (graceful degrade)
```

Loaded via `app/core/config.load_handoff_config()` + `AgentProfile.load_handoff_config()`, mirroring `load_compaction_config` (`app/core/agent_profiles.py:84`) with the same per-file root fallback (`AgentProfile._resolve`, `:62`). When `enabled: false`, an `action: handoff` rule **degrades to `refuse`** (uses its `refusal_message`) so a misconfigured combination never dead-ends.

## Integration points (exact file:line references)

| Where | File:line | Change |
|---|---|---|
| Register `request_handoff` | `app/tools/bootstrap.py:24-31` | add `make_handoff_tools` block under namespace `"handoff"`, gated by `enabled` |
| Tool dispatch (no change) | `app/graph/nodes.py:217-302` | `ainvoke` + non-`Command` → `ToolMessage` already handles the tool path; `interrupt()` propagates through `ainvoke` |
| `save_memory` injection precedent | `app/graph/nodes.py:307-319` | copy the `Annotated[RunnableConfig, InjectedToolArg]` + `config["configurable"]` pattern |
| New `handoff` node | `app/graph/nodes.py` (new `make_handoff_node`) | policy-path interrupt + AIMessage |
| State fields | `app/graph/state.py:45-54` | add `handoff_active`, `handoff_reason` (same batch as plan 06) |
| Input guard refusal → redirect | `app/guardrails/nodes.py:34-46` | branch on `action == "handoff"` |
| Output guard refusal → redirect | `app/guardrails/nodes.py:56-69` | symmetric branch (uses existing `RemoveMessage`) |
| `PolicyRule.action` | `app/guardrails/models.py` (`docs/guardrails.md:33`) | add `action: Literal["refuse","handoff"] = "refuse"` |
| Input-guard route table | `app/graph/graph.py:265-269` | add `__handoff__ → "handoff"` branch |
| Node + edge wiring | `app/graph/graph.py:262-288` | add `handoff` node + `handoff → END` |
| Interactive resume loop | `app/main.py:74-81` | replace single `ainvoke` with interrupt-detect + `Command(resume=...)` loop |
| Single-shot resume | `app/cli/chat_once.py:69-82` | `--handoff-reply` / `--on-handoff`; emit `handoff` in JSON |
| Config loader | `app/core/config.py` (near `load_compaction_config`) | `load_handoff_config()` |
| Profile loader | `app/core/agent_profiles.py:84-85` | `AgentProfile.load_handoff_config()` |

## Dependencies

- **Hard:** [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md) — `interrupt()`/`Command(resume=...)` plumbing, `HITLRequest`/`HITLResponse`, `raise_hitl`, and the driver-side interrupt-detection helper. If 02 is unmerged, ship `app/graph/interrupts.py` as the stub above and let 02 absorb it.
- **Soft:** guardrails (`app/guardrails/`) — only touched to add the `action` axis; the system functions with the tool path alone if guardrail integration is deferred.
- **Runtime libraries:** none new. `langgraph.types.interrupt` / `Command` are in the installed langgraph 1.x (same version the compaction plan targets, `docs/chat-compression.md:453`). No new `pyproject.toml` entry.
- **Optional later (Prod transport):** `PushNotification` / Telegram MCP surfaces (already available as deferred tools) for operator notification — additive, not required for Dev.

## Risks & mitigations

- **Operator unavailable / timeout (Dev forever-wait).** With `timeout_seconds: null`, a Dev CLI `ainvoke` blocks on `console.input` indefinitely — acceptable single-operator behavior. Mitigation: blank input → `fallback_message` (operator can dismiss). Prod: the worker sets `timeout_seconds` and `on_timeout: fallback`, resolving the interrupt with the fallback so the thread never wedges. **Document that `null` timeout is Dev-only.**
- **Double-routing with guardrail refusals.** Resolved by the **precedence rule**: `PolicyRule.action` is the single switch; a rule is `refuse` *or* `handoff`, never both; input-guard handoff runs first and pre-empts any same-turn `request_handoff`. Exactly one interrupt per turn.
- **Interrupt-kind collision with plan 06.** Both consume the shared interrupt; the driver dispatches on `kind`. The `main.py`/`chat_once.py` loop must branch on `kind` and not assume handoff. Mitigation: the driver checks `kind == "handoff"` and raises on unknown kinds until 06's branch lands (shown above).
- **Resume on the wrong checkpoint.** A resume `ainvoke` with a different `config`/`thread_id` lands nowhere. Mitigation: the driver reuses the *same* `config` object; a test asserts `thread_id` identity across suspend→resume.
- **Empty/blocked interaction.** The empty-reply guard (`reprompt`/`reply_fallback`, `app/graph/graph.py:152-169`) sees the injected human reply as a normal non-empty AIMessage/ToolMessage, so it never misfires on a handoff. Verified by test.
- **Checkpoint bloat / stale pending interrupts (Prod).** A handed-off-but-never-answered thread leaves a pending interrupt in Postgres. Mitigation (Prod phase): a sweeper that resolves interrupts older than `timeout_seconds` with the fallback. Out of scope for Dev.
- **Tool path returns a `ToolMessage`, not an assistant turn.** After resume the model runs again and may paraphrase/ignore the human text. Mitigation: `inject_as` lets a policy force the policy-path AIMessage injection; for the tool path, the system prompt note ("deliver the human's reply faithfully") plus the literal `ToolMessage` content steer it. Acceptance test checks the human text reaches the user.
- **Sequencing / merge conflict with plan 06.** Both edit `nodes.py`, `graph.py`, `state.py`. **Recommendation: land 06 first, then 07** (06 is `L`, builds the broader interrupt-consumer scaffolding 07 reuses), *or* split the graph wiring: 06 owns the `tool_permission` interrupt branch, 07 owns the `handoff` branch, both added as independent conditional-edge entries so the diffs don't overlap. The `AgentState` field additions for both should go in **one coordinated batch** ([`README.md`](README.md) coordination note).

## Acceptance criteria

1. **Agent-initiated, Dev:** model calls `request_handoff("reason")` → run pauses → CLI shows the operator prompt with the reason → operator types a reply → thread resumes → the operator's text reaches the user. (`python -m app.main`)
2. **Policy-initiated, Dev:** a `guardrails_policy.yaml` rule with `action: handoff` fires on matching input → run routes to `handoff` (no canned refusal) → operator reply injected → user sees it.
3. **State persistence:** after a handoff, `handoff_active == True` and `handoff_reason` are set in the checkpoint; resuming the same conversation with `--thread` reflects them.
4. **Resume across `--thread`:** suspend a run, exit, re-launch with `--thread <id>`, and the pending handoff resumes (Dev: same operator finishes it).
5. **Operator-unavailable fallback:** blank operator input (or `timeout` in Prod) injects `fallback_message`; the thread never wedges.
6. **Single-shot:** `chat_once --handoff-reply "<text>"` resolves an escalation non-interactively; without it and with `--on-handoff error`, exits `2` with `{"error":"handoff_required",...}`; JSON output carries `handoff` + `handoff_reason`.
7. **Precedence:** a turn with both a fired `action: handoff` guard and a model `request_handoff` produces exactly one interrupt (the guard's).
8. **Degrade off:** `handoff_policy.yaml enabled: false` → `request_handoff` not registered, `action: handoff` rules fall back to `refuse`; behavior identical to pre-feature.
9. **Prod-readiness (design, not impl):** the resume payload is a plain JSON `HITLResponse` keyed only by `thread_id` — demonstrably re-suppliable by a separate process (a test resumes via a fresh `graph.ainvoke(Command(...), config)` not produced by the original loop).

## Testing

- **Unit — tool.** `request_handoff` calls `raise_hitl` with `kind="handoff"`, the given `reason`, and `payload.thread_id` from config; on a stubbed resume value returns `text`; on `action:"abort"` returns the continue string. (Stub `raise_hitl` to return a fixed `HITLResponse` so no real interrupt is needed.)
- **Unit — handoff node.** `make_handoff_node` returns an `AIMessage(fallback)` when resume `text` is empty, sets `handoff_active=True`/`handoff_reason`.
- **Unit — guardrail action.** `PolicyRule(action="handoff")` round-trips; `action_for(category)` returns it; input guard with a handoff rule returns handoff state (no refusal `AIMessage`); default `action` is `refuse` (regression: existing policies unchanged).
- **Unit — config.** `load_handoff_config()` per-file fallback (agent dir → root); `enabled:false` path; band/literal validation.
- **Integration — tool path (interrupt).** Compile a graph with a fake LLM scripted to call `request_handoff`, `ainvoke` → assert `__interrupt__` present with the handoff payload; `ainvoke(Command(resume={...text:"H"}))` with the **same config** → assert the human text appears in `result["messages"]` and the run reaches a normal end. Use `MemorySaver`/`SqliteSaver` so the suspend persists.
- **Integration — policy path.** Input matching a `action: handoff` rule → graph routes to `handoff` → resume → human text in the final message; assert no canned refusal was emitted.
- **Integration — thread resume.** Suspend, drop the graph object, rebuild from the **same checkpointer + thread_id**, resume → completes. Proves the Prod "different process, same payload" model.
- **Integration — precedence.** Guard fires `action:handoff` and the (scripted) model would also call `request_handoff`: exactly one `__interrupt__`, from the guard.
- **Driver — main.py.** Monkeypatch `console.input` to return a canned operator reply; assert the loop resumes and prints the human text. Blank input → `fallback_message`.
- **Driver — chat_once.** `--handoff-reply` resolves; `--on-handoff error` → exit 2 + JSON error; success JSON includes `handoff`.
- **Regression.** Full suite + `mypy .`; with handoff `enabled:false` the existing guardrail/agent/compaction tests pass unchanged.

## Phased task checklist

**Phase 1 — Tool-path handoff, Dev, in-process (the MVP).**
- [ ] `app/graph/interrupts.py` — `HITLRequest`/`HITLResponse`/`raise_hitl` (stub if 02 unmerged; mark `[02]`).
- [ ] `app/handoff/models.py` — `HandoffConfig`.
- [ ] `app/handoff/tools.py` — `make_handoff_tools` / `request_handoff`.
- [ ] `app/graph/state.py` — `handoff_active`, `handoff_reason` (coordinate the batch with 06).
- [ ] `app/core/config.py` + `app/core/agent_profiles.py` — `load_handoff_config` (mirror `load_compaction_config`).
- [ ] `app/tools/bootstrap.py` — register under `"handoff"`, gated by `enabled`; thread `profile` through the three call sites.
- [ ] `app/agents/default/handoff_policy.yaml` + add `request_handoff` to `core_tools` in each agent's `tool_policy.yaml`.
- [ ] `app/main.py` — interrupt-detect + `Command(resume=...)` loop, blank → fallback.
- [ ] Unit + tool-path integration tests; `mypy .`.

**Phase 2 — Policy-path handoff (guardrail integration).**
- [ ] `app/guardrails/models.py` — `PolicyRule.action`.
- [ ] `app/guardrails/nodes.py` — input/output guard `action: handoff` branch + `evaluator.action_for`.
- [ ] `app/graph/nodes.py` — `make_handoff_node`.
- [ ] `app/graph/graph.py` — `handoff` node, `handoff → END`, `route_after_input_guard` third branch.
- [ ] Precedence rule enforced + tested; policy-path + precedence integration tests.

**Phase 3 — Single-shot + resume-across-thread hardening.**
- [ ] `app/cli/chat_once.py` — `--handoff-reply` / `--on-handoff`; JSON `handoff` fields.
- [ ] Thread-resume integration test (rebuild graph, same checkpointer/thread_id).
- [ ] `enabled:false` graceful-degrade test (action → refuse, tool unregistered).

**Phase 4 — Prod multi-operator transport (additive, later).**
- [ ] Out-of-band operator notification surface (`PushNotification` / Telegram MCP) carrying `reason` + `thread_id`.
- [ ] Worker that reads a pending interrupt from `PostgresSaver` by `thread_id` and resumes with the **same `HITLResponse`** payload (no graph change).
- [ ] `timeout_seconds` + `on_timeout` sweeper for stale pending interrupts.
- [ ] Langfuse span per handoff (reason, category, wait time, resolution).
```