# Hooks Framework Plan

> **Wave 0 · Track B · Foundation.** Build this **first**. Plans
> [`06-tool-permission-system.md`](06-tool-permission-system.md) (permission as a
> `pre_tool` hook), [`05-self-improving-memory.md`](05-self-improving-memory.md)
> (reflection on `post_turn`), and the deferred
> [`10-shell-execution.md`](10-shell-execution.md) (`pre_tool`/`post_tool` audit)
> all plug into the surface this plan defines instead of hard-wiring the graph.
> The `interrupt` decision integrates with
> [`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md).

## Context

The graph has exactly one extension seam today: **conditional nodes added at
build time** in `app/graph/graph.py`. Guardrails
([`../guardrails.md`](../guardrails.md)) and compaction
([`../chat-compression.md`](../chat-compression.md)) each followed it —
`input_guard`/`output_guard`/`compaction` are nodes wired in or skipped by a
YAML flag. That pattern works for a node that owns a whole turn phase, but it
does **not** give a clean place to intercept an *individual tool call* mid-loop,
or to fire a side-effect *once per turn*, without each feature editing
`graph.py` and `nodes.py` and reasoning about routing.

The tool dispatch loop is the concrete pain point. In
`make_dynamic_tool_node()` (`app/graph/nodes.py:217`), every tool call is
invoked in a `for tc in last.tool_calls:` loop (`app/graph/nodes.py:249`) with
**no interception seam**: a feature that wants to deny a dangerous tool, rewrite
its args, or audit its result must today edit that loop directly. Three planned
features want exactly that seam:

- **06 Tool Permission** — block/allow a tool call before it runs (`pre_tool`).
- **10 Shell Execution** (deferred) — audit shell `pre_tool`/`post_tool`.
- **05 Self-Improving Memory** — reflect on the finished turn (`post_turn`).

If each hard-wires its own edit to `nodes.py`/`graph.py`, the loop accumulates
feature-specific `if` branches and the routing in `_make_agent_router`
(`app/graph/graph.py:134`) grows a new special case per feature. This plan
builds the **wrapping pattern first** so later features register a hook instead
of touching the graph.

A hook is a declarative lifecycle interceptor: it names an **event**
(`session_start`, `pre_turn`, `post_turn`, `pre_tool`, `post_tool`,
`pre_model`, `post_model`), an optional **matcher** (tool/namespace glob), and a
**callable** (Python or shell) returning an `allow | deny | modify | interrupt`
decision. A `HookRunner` runs the registered hooks for an event in order and
short-circuits on `deny`/`interrupt`. **When no hooks are registered for an
event, the runner is a no-op on the hot path** (a dict lookup that misses) — the
foundation adds zero per-turn cost until a feature uses it.

## Key Abstraction(s)

### `Hook` (protocol) and `HookDecision`

A hook is data + a callable. The callable receives a `HookContext` (the event
name, the `AgentState` snapshot, the `RunnableConfig`, and — for tool events —
the tool name/args/result) and returns a `HookDecision`. The runner, not the
hook, owns ordering and short-circuit semantics — identical in spirit to how
`GuardrailEvaluator._run_rules` (`app/guardrails/evaluator.py`) owns rule
iteration while each rule is just data.

```
hooks.yaml
   └─► HooksConfig (Pydantic)         # app/hooks/models.py
         └─► HookRegistry.from_config(...)   # app/hooks/registry.py
               └─► {event: [Hook, ...]}      # ordered, matcher-filtered
                     └─► HookRunner.run(event, ctx) -> HookOutcome
                           # app/hooks/runner.py — no-op fast path when empty
```

The decision verbs:

| Verb | Meaning | Short-circuits? | Primary consumer |
|------|---------|-----------------|------------------|
| `allow` | proceed unchanged (default) | no | every event |
| `deny` | block this action; supply a replacement payload | **yes** | 06 (permission) |
| `modify` | proceed, but with mutated args/result/state | no (applies + continues) | 06 (arg rewrite), 04 |
| `interrupt` | pause for human input via LangGraph `interrupt()` | **yes** | 02 (HITL), 06, 07 |

`interrupt` is deliberately *not* implemented as a raw `raise` inside the
foundation — it surfaces as a `HookOutcome.interrupt` flag + payload that the
**call site** translates into LangGraph's `interrupt()` once
[`02-hitl-interrupt-plumbing.md`](02-hitl-interrupt-plumbing.md) lands. Until
then `interrupt` degrades to `deny` (documented below), so this foundation is
useful standalone.

### `HookRunner` — ordered execution + no-op fast path

```
HookRunner.run(event, ctx):
    hooks = registry.for_event(event, matcher_key=ctx.tool_name)   # pre-filtered list
    if not hooks:                          # ← HOT PATH: empty → return ALLOW immediately
        return HookOutcome.allow()
    for hook in hooks:                     # deterministic order (config order, then name)
        decision = hook.invoke(ctx)
        if decision.verb == "deny":      return HookOutcome.deny(decision)      # short-circuit
        if decision.verb == "interrupt": return HookOutcome.interrupt(decision) # short-circuit
        if decision.verb == "modify":    ctx = ctx.apply(decision)              # fold + continue
    return HookOutcome.allow(ctx)          # ctx carries any accumulated modifications
```

## Architecture

The hooks layer wraps the **existing** nodes; it adds **no new graph nodes** for
the `pre/post_tool` and `pre/post_model` events (those fire *inside* the agent
and tool nodes). `session_start`/`pre_turn`/`post_turn` fire at turn boundaries
inside the agent node wrapper. Topology is unchanged — guardrail and compaction
wiring untouched.

```
START → input_guard ─[allowed]─► compaction ─► agent ─[tool_calls?]─► tools ─► agent
              │                                  │  ▲                  │  ▲      └─[done]─► output_guard → END
              └─[blocked]──────────────────────► END                  │  │
                                                 │  │                  │  │
   ┌─────────────────────────────────────────────┘  │   ┌─────────────┘  │
   │  agent_node (wrapped)                           │   │ tools_node (wrapped, per tool_call)
   │   session_start (first turn only) ─┐            │   │   pre_tool  ──► [deny|modify|interrupt]
   │   pre_turn  ─┐                      │            │   │      │ allow                            │
   │     pre_model ──► LLM ──► post_model│            │   │      ▼                                  │
   │   post_turn ─┘ (after final reply)  │            │   │   tool.ainvoke()                        │
   └─────────────────────────────────────┘            │   │      ▼                                  │
                                                       │   │   post_tool ──► [modify result]        │
   HookRunner.run(event, ctx) ──► HookOutcome ◄────────┴───┴─────────────────────────────────────────┘
        (no-op fast path when registry.for_event(event) is empty)
```

Event firing points:

| Event | Fires in | When |
|-------|----------|------|
| `session_start` | agent node wrapper | first turn of a thread only (no prior AI message) |
| `pre_turn` | agent node wrapper | start of every agent-node entry that follows a human turn |
| `pre_model` | agent node wrapper | immediately before `llm_with_tools.invoke(...)` |
| `post_model` | agent node wrapper | immediately after the LLM returns, before the empty-reply guard |
| `post_turn` | agent node wrapper | when the turn produces a final reply (no `tool_calls`) |
| `pre_tool` | dynamic tool node | per `tool_call`, before `tool_map[name].ainvoke(...)` |
| `post_tool` | dynamic tool node | per `tool_call`, after the result/`Command` is produced |

## Key Abstraction precedence & ordering

Deterministic ordering is a stated risk. Rule:

1. Hooks fire in **config declaration order** within `hooks.yaml`.
2. Ties (same event, e.g. two from different sources) break by hook **`name`**
   (lexicographic) — stable and config-independent.
3. The registry pre-sorts once at build (`HookRegistry.from_config`), so the
   per-event list returned by `for_event` is already ordered — the runner never
   sorts on the hot path.

This is the same "resolve-once-at-build, cheap-per-turn" discipline compaction
uses (window/trigger math computed in `_build_compaction_node`,
`app/graph/graph.py:40`).

## New Files

```
app/hooks/
  __init__.py        # re-exports: HookRunner, HookRegistry, HookContext, HookDecision, models
  models.py          # Pydantic: HookSpec, HooksConfig, HookContext, HookDecision, HookOutcome, enums
  registry.py        # HookRegistry: build Hook callables from config, index by event + matcher, order
  runner.py          # HookRunner: ordered execution, short-circuit, no-op fast path
  callables.py       # adapters: python dotted-path loader + shell-command hook
app/agents/<agent_id>/hooks.yaml          # per-agent hook declarations (optional)
tests/test_hooks.py
```

### `app/hooks/models.py`

```python
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class HookEvent(str, Enum):
    session_start = "session_start"
    pre_turn = "pre_turn"
    post_turn = "post_turn"
    pre_tool = "pre_tool"
    post_tool = "post_tool"
    pre_model = "pre_model"
    post_model = "post_model"


# Events for which a matcher (tool/namespace glob) is meaningful.
TOOL_EVENTS = {HookEvent.pre_tool, HookEvent.post_tool}


class HookSpec(BaseModel):
    """One declarative hook entry from hooks.yaml."""
    name: str                                  # unique id; ties break on this
    event: HookEvent
    enabled: bool = True
    matcher: str = "*"                         # glob over tool name OR "namespace:*"
    # exactly one of `python` / `shell` is set
    python: str | None = None                  # dotted path "pkg.mod:callable"
    shell: str | None = None                   # shell command; {tool}/{args_json} interpolated
    timeout_s: float = 10.0                    # shell hooks only
    # default decision when the callable yields nothing parseable / errors
    on_error: Literal["allow", "deny"] = "allow"


class HooksConfig(BaseModel):
    version: str = "1"
    enabled: bool = True                       # master flag: false → no hooks registered at all
    hooks: list[HookSpec] = Field(default_factory=list)


class HookContext(BaseModel):
    """Immutable-ish snapshot handed to each hook callable."""
    model_config = {"arbitrary_types_allowed": True}
    event: HookEvent
    state: dict[str, Any]                       # AgentState (TypedDict is a dict at runtime)
    config: dict[str, Any]                      # RunnableConfig["configurable"] subset (user_id, agent_id, thread_id)
    # tool-event fields (None for non-tool events)
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    tool_result: Any | None = None              # set for post_tool only

    def apply(self, decision: "HookDecision") -> "HookContext":
        """Fold a `modify` decision's payload back into the context for the next hook."""
        data = self.model_dump()
        patch = decision.payload or {}
        if "tool_args" in patch:
            data["tool_args"] = {**(self.tool_args or {}), **patch["tool_args"]}
        if "tool_result" in patch:
            data["tool_result"] = patch["tool_result"]
        return HookContext(**data)


class HookDecision(BaseModel):
    verb: Literal["allow", "deny", "modify", "interrupt"] = "allow"
    reason: str = ""
    # for deny: a replacement message string; for modify: {tool_args|tool_result|...};
    # for interrupt: the interrupt request payload handed to LangGraph interrupt()
    payload: dict[str, Any] | None = None

    @classmethod
    def allow(cls) -> "HookDecision":
        return cls(verb="allow")


class HookOutcome(BaseModel):
    """What the call site acts on after a full event run."""
    verb: Literal["allow", "deny", "modify", "interrupt"] = "allow"
    reason: str = ""
    context: HookContext | None = None          # carries accumulated `modify`s on allow/modify
    payload: dict[str, Any] | None = None        # deny replacement / interrupt request

    @classmethod
    def allow(cls, ctx: "HookContext | None" = None) -> "HookOutcome":
        return cls(verb="allow", context=ctx)

    @classmethod
    def deny(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="deny", reason=d.reason, payload=d.payload)

    @classmethod
    def interrupt(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="interrupt", reason=d.reason, payload=d.payload)
```

### `app/hooks/callables.py` — Python + shell adapters

```python
from __future__ import annotations

import importlib
import json
import shlex
import subprocess
from typing import Callable

from app.hooks.models import HookContext, HookDecision, HookSpec


def build_callable(spec: HookSpec) -> Callable[[HookContext], HookDecision]:
    """Turn a HookSpec into an invokable. Python takes precedence over shell."""
    if spec.python:
        fn = _load_python(spec.python)
        return lambda ctx: _coerce(fn(ctx), spec)
    if spec.shell:
        return lambda ctx: _run_shell(spec, ctx)
    # neither set → inert allow (config validation should have caught this)
    return lambda ctx: HookDecision.allow()


def _load_python(dotted: str):
    mod_path, _, attr = dotted.partition(":")
    if not attr:
        raise ValueError(f"hook python path must be 'module:callable', got {dotted!r}")
    mod = importlib.import_module(mod_path)
    return getattr(mod, attr)


def _coerce(ret, spec: HookSpec) -> HookDecision:
    if isinstance(ret, HookDecision):
        return ret
    if ret is None:                       # convention: None == allow
        return HookDecision.allow()
    if isinstance(ret, dict):
        return HookDecision(**ret)
    # any truthy scalar → allow; keeps trivial python hooks (side-effect only) ergonomic
    return HookDecision.allow()


def _run_shell(spec: HookSpec, ctx: HookContext) -> HookDecision:
    cmd = spec.shell.format(
        tool=ctx.tool_name or "",
        args_json=json.dumps(ctx.tool_args or {}),
        event=ctx.event.value,
    )
    try:
        proc = subprocess.run(
            shlex.split(cmd),
            input=ctx.model_dump_json(),
            capture_output=True, text=True, timeout=spec.timeout_s,
        )
    except Exception:
        return HookDecision(verb=spec.on_error, reason="hook shell error")
    # Convention: exit 0 → allow; exit 2 → deny (stderr is the reason); stdout JSON → full decision.
    if proc.returncode == 0:
        out = proc.stdout.strip()
        if out:
            try:
                return HookDecision(**json.loads(out))
            except Exception:
                pass
        return HookDecision.allow()
    if proc.returncode == 2:
        return HookDecision(verb="deny", reason=proc.stderr.strip() or "denied by shell hook")
    return HookDecision(verb=spec.on_error, reason=proc.stderr.strip())
```

### `app/hooks/registry.py`

```python
from __future__ import annotations

import fnmatch

from app.hooks.callables import build_callable
from app.hooks.models import HookEvent, HookSpec, HooksConfig, TOOL_EVENTS


class Hook:
    """A built, ready-to-run hook: spec + bound callable."""
    __slots__ = ("spec", "_fn")

    def __init__(self, spec: HookSpec):
        self.spec = spec
        self._fn = build_callable(spec)

    def matches(self, tool_name: str | None) -> bool:
        if self.spec.event not in TOOL_EVENTS:
            return True                          # non-tool events ignore the matcher
        if tool_name is None:
            return False
        return fnmatch.fnmatch(tool_name, self.spec.matcher)

    def invoke(self, ctx):
        return self._fn(ctx)


class HookRegistry:
    """Event → ordered list of Hook. Built once; cheap to query per turn."""

    def __init__(self, by_event: dict[HookEvent, list[Hook]]):
        self._by_event = by_event

    @classmethod
    def from_config(cls, cfg: HooksConfig) -> "HookRegistry":
        by_event: dict[HookEvent, list[Hook]] = {}
        if not cfg.enabled:
            return cls(by_event)                 # empty → every event is a no-op
        # config order first, then name (deterministic tie-break)
        ordered = sorted(
            (s for s in cfg.hooks if s.enabled),
            key=lambda s: (cfg.hooks.index(s), s.name),
        )
        for spec in ordered:
            by_event.setdefault(spec.event, []).append(Hook(spec))
        return cls(by_event)

    def for_event(self, event: HookEvent, tool_name: str | None = None) -> list[Hook]:
        hooks = self._by_event.get(event)
        if not hooks:
            return []                            # HOT PATH: missing key → empty
        if event in TOOL_EVENTS:
            return [h for h in hooks if h.matches(tool_name)]
        return hooks

    def is_empty(self) -> bool:
        return not self._by_event
```

### `app/hooks/runner.py`

```python
from __future__ import annotations

from app.hooks.models import HookContext, HookEvent, HookOutcome
from app.hooks.registry import HookRegistry


class HookRunner:
    def __init__(self, registry: HookRegistry):
        self._registry = registry

    def run(self, event: HookEvent, ctx: HookContext) -> HookOutcome:
        hooks = self._registry.for_event(event, ctx.tool_name)
        if not hooks:                            # ← NO-OP FAST PATH
            return HookOutcome.allow(ctx)
        for hook in hooks:
            decision = hook.invoke(ctx)
            verb = decision.verb
            if verb == "deny":
                return HookOutcome.deny(decision)
            if verb == "interrupt":
                return HookOutcome.interrupt(decision)
            if verb == "modify":
                ctx = ctx.apply(decision)        # fold and keep going
        return HookOutcome.allow(ctx)
```

### `app/hooks/__init__.py`

```python
from app.hooks.models import (
    HookContext, HookDecision, HookEvent, HookOutcome, HookSpec, HooksConfig,
)
from app.hooks.registry import HookRegistry
from app.hooks.runner import HookRunner

__all__ = [
    "HookContext", "HookDecision", "HookEvent", "HookOutcome", "HookSpec",
    "HooksConfig", "HookRegistry", "HookRunner",
]
```

### `app/agents/<agent_id>/hooks.yaml` (optional, per agent)

```yaml
version: "1"
enabled: true                 # master flag — false disables all hooks for this agent

hooks:
  # ── Plan 06: tool permission as a pre_tool hook (illustrative; 06 ships the callable) ──
  - name: tool_permission
    event: pre_tool
    matcher: "*"              # all tools; 06 narrows by namespace/glob in its own config
    python: app.permissions.hooks:check_permission

  # ── Plan 10 (deferred): shell audit, pre + post ──
  - name: shell_audit_pre
    event: pre_tool
    matcher: "shell:*"
    shell: "/usr/bin/logger -t deepagent-hook 'pre {tool} {args_json}'"
    on_error: allow

  - name: shell_audit_post
    event: post_tool
    matcher: "shell:*"
    python: app.audit.hooks:record_shell_result

  # ── Plan 05: memory reflection once per turn ──
  - name: memory_reflection
    event: post_turn
    python: app.memory.reflection:reflect_on_turn
```

A missing `hooks.yaml` → default `HooksConfig()` (`enabled=True`, `hooks=[]`) →
an empty registry → every event no-ops. Identical to the
"no YAML = no-op" guarantee guardrails/compaction give.

## Changed Files

### `app/core/config.py` — add `load_hooks_config` (mirrors `load_compaction_config`)

Insert directly after `load_compaction_config` (`app/core/config.py:76-90`),
copying its exact shape:

```python
def load_hooks_config(path: str | Path | None = None):
    """Load ``hooks.yaml`` → ``HooksConfig``.

    Mirrors ``load_compaction_config()`` / ``load_tool_policy()``: a missing file
    yields library defaults (feature on, empty hook list → no-op runner).
    """
    from app.hooks.models import HooksConfig

    path = Path(path) if path is not None else Path("hooks.yaml")
    if not path.exists():
        return HooksConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return HooksConfig(**data)
```

### `app/core/agent_profiles.py` — resolve `hooks.yaml` per profile

Add an import (alongside the existing config imports at `app/core/agent_profiles.py:31-36`):

```python
from app.core.config import (
    load_agent_config,
    load_compaction_config,
    load_hooks_config,        # NEW
    load_mcp_config,
    load_tool_policy,
)
```

Add a `TYPE_CHECKING` import (`app/core/agent_profiles.py:38-40`):

```python
if TYPE_CHECKING:
    from app.compaction.models import CompactionConfig
    from app.guardrails.models import PolicyConfig
    from app.hooks.models import HooksConfig       # NEW
```

Add the loader method on `AgentProfile`, after `load_compaction_config`
(`app/core/agent_profiles.py:84-85`) — same `self._resolve(...)` per-file-fallback
the other four loaders use:

```python
    def load_hooks_config(self) -> "HooksConfig":
        return load_hooks_config(self._resolve("hooks.yaml"))
```

`AgentProfile._resolve` (`app/core/agent_profiles.py:62-68`) already does
per-agent → project-root fallback, so no change there.

### `app/graph/nodes.py` — fire hook events inside the agent + tool nodes

`make_agent_node` and `make_dynamic_tool_node` take a new optional `runner`
argument (default `None` → a no-op runner so existing tests/callers are
unaffected).

**`make_agent_node` signature** (`app/graph/nodes.py:55-62`):

```python
def make_agent_node(
    llm, registry, core_tools, meta_tools, store, profile=None,
    runner: "HookRunner | None" = None,        # NEW
):
    from app.hooks import HookContext, HookEvent, HookOutcome
    if runner is None:
        from app.hooks import HookRegistry, HookRunner
        runner = HookRunner(HookRegistry({}))   # empty → all events no-op
```

Inside `agent_node` (`app/graph/nodes.py:77`), wrap the model call. The
`session_start` / `pre_turn` checks key off message history so they fire once per
boundary without a new state field:

```python
    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        cfg = config["configurable"]
        base_ctx = lambda ev, **kw: HookContext(
            event=ev,
            state=dict(state),
            config={k: cfg.get(k) for k in ("user_id", "agent_id", "thread_id")},
            **kw,
        )
        msgs = state["messages"]

        # session_start: no prior AI message in the thread → first model turn.
        if not any(getattr(m, "type", None) == "ai" for m in msgs):
            runner.run(HookEvent.session_start, base_ctx(HookEvent.session_start))

        # pre_turn: this agent entry directly follows a human message (not a tool re-entry).
        if msgs and getattr(msgs[-1], "type", None) == "human":
            runner.run(HookEvent.pre_turn, base_ctx(HookEvent.pre_turn))

        # ... existing tool-binding + prompt assembly (unchanged) ...
        llm_with_tools = llm.bind_tools(tools)
        # ... build `system` and `clean_messages` exactly as today ...

        runner.run(HookEvent.pre_model, base_ctx(HookEvent.pre_model))   # side-effect hook seam
        response = llm_with_tools.invoke([system] + clean_messages, config)
        runner.run(HookEvent.post_model,
                   base_ctx(HookEvent.post_model, tool_result=response))

        # ... existing empty/error-response fallback (unchanged) ...

        # post_turn: a final reply (no tool calls) ends the turn.
        if not getattr(response, "tool_calls", None):
            runner.run(HookEvent.post_turn, base_ctx(HookEvent.post_turn, tool_result=response))

        return {"messages": [response]}
```

> For Wave 0, the agent-level events (`session_start`, `pre_turn`, `post_turn`,
> `pre_model`, `post_model`) are wired as **side-effect / observability seams** —
> the runner's outcome is invoked but `deny`/`modify` on these events is not yet
> consumed by the agent node (the consuming logic belongs to the features that
> need it: 05 reads `post_turn`, 02 reads `interrupt`). `pre_tool`/`post_tool`
> below **do** act on the outcome, because that is the seam 06 requires first.

**`make_dynamic_tool_node` signature** (`app/graph/nodes.py:196-201`):

```python
def make_dynamic_tool_node(
    core_tools, meta_tools, registry,
    max_tool_message_tokens: int | None = None,
    runner: "HookRunner | None" = None,        # NEW
):
    from app.hooks import HookContext, HookEvent
    if runner is None:
        from app.hooks import HookRegistry, HookRunner
        runner = HookRunner(HookRegistry({}))
```

Inside the dispatch loop (`app/graph/nodes.py:249`), insert `pre_tool` before the
`ainvoke` (`app/graph/nodes.py:270`) and `post_tool` after the result is built
(`app/graph/nodes.py:285-298`):

```python
        for tc in last.tool_calls:
            name = tc["name"]
            args = dict(tc.get("args", {}))
            call_id = tc.get("id", "")

            if name not in tool_map:
                # ... existing "tool not active" ToolMessage (unchanged) ...
                continue

            # ── pre_tool hook ──
            pre_ctx = HookContext(
                event=HookEvent.pre_tool,
                state=dict(state),
                config={k: config["configurable"].get(k)
                        for k in ("user_id", "agent_id", "thread_id")},
                tool_name=name, tool_args=args,
            )
            outcome = runner.run(HookEvent.pre_tool, pre_ctx)
            if outcome.verb == "deny":
                out_messages.append(ToolMessage(
                    (outcome.payload or {}).get("message", outcome.reason
                        or f"Tool '{name}' was blocked by policy."),
                    tool_call_id=call_id, status="error",
                ))
                continue
            if outcome.verb == "interrupt":
                # Wave 0: degrade interrupt → deny with a notice. Plan 02 replaces
                # this branch with a real LangGraph interrupt() resume cycle.
                out_messages.append(ToolMessage(
                    outcome.reason or f"Tool '{name}' requires confirmation.",
                    tool_call_id=call_id, status="error",
                ))
                continue
            if outcome.verb in ("allow", "modify") and outcome.context is not None:
                args = outcome.context.tool_args or args     # apply arg modifications

            try:
                invoke_name = invoke_name_map.get(name, name)
                result = await tool_map[name].ainvoke(
                    {"type": "tool_call", "name": invoke_name, "id": call_id,
                     "args": {**args, "state": state}}, config)
            except Exception as exc:
                out_messages.append(ToolMessage(f"Error: {exc}",
                                                tool_call_id=call_id, status="error"))
                continue

            # ── post_tool hook (may modify the result before it becomes a ToolMessage) ──
            post_ctx = HookContext(
                event=HookEvent.post_tool,
                state=dict(state),
                config=pre_ctx.config,
                tool_name=name, tool_args=args, tool_result=result,
            )
            post = runner.run(HookEvent.post_tool, post_ctx)
            if post.verb == "modify" and post.context is not None:
                result = post.context.tool_result

            if isinstance(result, Command):
                # ... existing Command handling (unchanged) ...
            else:
                out_messages.append(ToolMessage(
                    _cap_tool_text(str(result), max_tool_message_tokens),
                    tool_call_id=call_id))
```

> **Async note.** The dispatch loop is `async` (`app/graph/nodes.py:217`).
> `runner.run` is synchronous and fast (Python callables / short shell calls);
> a Python hook that must do I/O should keep it bounded. A future `arun` is a
> trivial add if a hook needs to await — out of scope for Wave 0.

### `app/graph/graph.py` — build the runner once and thread it in

In `build_graph` (`app/graph/graph.py:172-238`), build the registry/runner from
the profile right after the tool policy is loaded (`app/graph/graph.py:197`) and
pass it into both node factories (`app/graph/graph.py:237-238`):

```python
    policy = profile.load_tool_policy()

    # ── Hooks: build once at graph build; empty registry → no-op on the hot path ──
    from app.hooks import HookRegistry, HookRunner
    hooks_cfg = profile.load_hooks_config()
    runner = HookRunner(HookRegistry.from_config(hooks_cfg))

    # ... registry/core_tools/meta_tools/compaction setup (unchanged) ...

    agent_node = make_agent_node(
        llm, registry, core_tools, meta_tools, store, profile, runner=runner,   # + runner
    )
    tool_node = make_dynamic_tool_node(
        core_tools, meta_tools, registry, _tool_cap, runner=runner,             # + runner
    )
```

No new nodes, no new edges, no routing changes — the foundation is purely a
wrapper around the two existing nodes.

## Integration points (file:line)

| Integration | File:line | Change |
|-------------|-----------|--------|
| Config loader symmetry | `app/core/config.py:76-90` (`load_compaction_config`) | add `load_hooks_config` right after |
| Per-profile resolution | `app/core/agent_profiles.py:84-85` (`load_compaction_config`) | add `load_hooks_config` method using `self._resolve("hooks.yaml")` |
| Profile config imports | `app/core/agent_profiles.py:31-36` | add `load_hooks_config` import |
| Runner construction | `app/graph/graph.py:197` (after `profile.load_tool_policy()`) | build `HookRunner` from `profile.load_hooks_config()` |
| Agent node factory call | `app/graph/graph.py:237` (`make_agent_node(...)`) | pass `runner=runner` |
| Tool node factory call | `app/graph/graph.py:238` (`make_dynamic_tool_node(...)`) | pass `runner=runner` |
| Agent node events | `app/graph/nodes.py:77` (`agent_node`), around the `invoke` at `:140` | `session_start`/`pre_turn`/`pre_model`/`post_model`/`post_turn` |
| Tool dispatch events | `app/graph/nodes.py:249` (`for tc in last.tool_calls`), invoke at `:270`, result at `:285-298` | `pre_tool` (deny/modify/interrupt) + `post_tool` (modify result) |
| State snapshot | `app/graph/state.py:45` (`AgentState`) | **read-only** — `HookContext.state` is `dict(state)`; no new field required for Wave 0 |

**Downstream consumers (their plans own the callables, not this one):**

- **06 Tool Permission** (`06-tool-permission-system.md`) — registers a
  `pre_tool` hook (`app.permissions.hooks:check_permission`) returning
  `deny`/`interrupt`. The `pre_tool` deny/interrupt branch above is built **for
  it**.
- **05 Self-Improving Memory** (`05-self-improving-memory.md`) — registers a
  `post_turn` hook to reflect on the finished turn and call `save_memory`.
- **10 Shell Execution** (`10-shell-execution.md`, deferred) — `pre_tool` /
  `post_tool` audit hooks matched by `matcher: "shell:*"`.
- **02 HITL plumbing** (`02-hitl-interrupt-plumbing.md`) — replaces the Wave-0
  `interrupt → deny` degradation in the tool loop with a real LangGraph
  `interrupt()` + `Command(resume=...)` cycle; the `HookOutcome.interrupt`
  payload becomes the interrupt request.

## Dependencies

- **No new third-party dependency.** `fnmatch`, `importlib`, `shlex`,
  `subprocess`, `json` are stdlib; `pydantic` and `pyyaml` are already in the
  stack (used by `app/core/config.py` and every existing `*Config` model).
- Targets the same LangChain/LangGraph 1.x APIs the rest of the graph uses
  (`RunnableConfig`, `ToolMessage`, `Command`).
- **Dev-first, Postgres-clean.** Hooks hold no persistent state of their own;
  `HookContext.state` is a snapshot of `AgentState`, which the existing
  `SqliteSaver` (dev) / `PostgresSaver` (prod) checkpointers already serialize.
  The runner is rebuilt at graph build from YAML, so nothing about it differs
  between Dev and Prod — it carries to `PostgresStore`/PGVector **unchanged**.

## Risks & mitigations

| Risk | Mitigation |
|------|------------|
| **Latency on the hot path** (stated risk) | `HookRegistry.for_event` returns `[]` for any unconfigured event via a dict-miss; `HookRunner.run` returns `HookOutcome.allow` before any iteration. With no `hooks.yaml`, the registry is empty and **every** event is a single dict lookup — zero measurable overhead. Asserted by a benchmark test (acceptance #3). |
| **Non-deterministic ordering** (stated risk) | Ordering resolved **once** at `HookRegistry.from_config`: config-declaration order, ties broken by `name`. The per-event list is pre-sorted; the runner never sorts. Tested with two hooks on one event. |
| **A hook raises / hangs** | Python hooks: `on_error` (`allow`/`deny`) governs an exception (caught in `callables._coerce` path / wrap `invoke` in try/except in a hardening pass). Shell hooks: `timeout_s` bounds the subprocess; non-zero/exception → `on_error`. A buggy hook must never crash a user turn. |
| **`interrupt` before plan 02 exists** | `interrupt` degrades to a `deny`-style notice in the tool loop (documented). Foundation is useful standalone; 02 swaps in the real interrupt cycle at one branch. |
| **Shell hooks = arbitrary command execution** | Hooks are author-controlled config (same trust level as `mcp_servers.yaml` commands), not model-controlled. Document that `hooks.yaml` is privileged. Shell input is passed via stdin (`HookContext` JSON), and `{args_json}` is `json.dumps`-escaped, not shell-interpolated raw. |
| **`modify` corrupting tool args** | `HookContext.apply` only merges declared keys (`tool_args`, `tool_result`); a `modify` payload can't replace the whole context. Plain tools ignore unknown args (pydantic `extra="ignore"`, per the existing dispatch comment at `app/graph/nodes.py:266`). |
| **Event double-fire** (`pre_turn`/`session_start`) | Keyed off message history (no AI message → `session_start`; trailing human → `pre_turn`) rather than a counter, so a `--thread` resume restores correctly and tool re-entries don't re-fire `pre_turn`. Mirrors the empty-reply-streak "derive from messages, no state field" approach (`app/graph/graph.py:113`). |
| **State field contention** (`app/graph/state.py` is the shared seam — README coordination note) | Wave 0 adds **no** `AgentState` field; `HookContext.state` reads a snapshot. If a later feature needs hook-written state, it adds its own custom-merge field following the `active_tools`/`_merge_unique` precedent (`app/graph/state.py:20-33`). |

## Acceptance criteria

1. **A registered `pre_tool` hook can block a tool call.** With a `hooks.yaml`
   declaring a `pre_tool` hook (matcher `"*"`) whose callable returns
   `deny`, invoking a tool yields an error `ToolMessage` (the deny reason) and
   the tool's `ainvoke` is **never** called.
2. **A registered `pre_tool` hook can modify a tool call.** A hook returning
   `modify` with `{"tool_args": {...}}` causes the tool to run with merged args
   (asserted via a spy tool that records the args it received).
3. **A `post_turn` hook fires exactly once per turn.** Across a multi-tool turn
   (agent → tools → agent → final reply), the `post_turn` callable is invoked
   once (on the final, tool-call-free reply), not on intermediate tool-loop
   re-entries.
4. **Zero overhead when unconfigured.** With no `hooks.yaml` (or
   `enabled: false`), the registry is empty, `runner.run` short-circuits on
   every event, and a graph run produces byte-identical message history to a
   build without the hooks wiring. A micro-benchmark shows no statistically
   significant per-turn regression.
5. **Deterministic order.** Two hooks on the same event fire in config order;
   reordering the YAML reorders invocation; equal-position ties break by name.
6. **Per-agent isolation + fallback.** An agent with `hooks.yaml` runs its
   hooks; an agent without one falls back to project-root `hooks.yaml` if
   present, else the empty default — exactly the `load_tool_policy` /
   `load_compaction_config` resolution behavior.
7. **`mypy .` clean** and the full existing suite still green (no behavior
   change for agents without hooks).

## Testing

- **Models / config** — `HooksConfig` parses a full `hooks.yaml`; missing file →
  `load_hooks_config` returns `HooksConfig()` (empty); `enabled: false` →
  `HookRegistry.from_config` yields an empty registry.
- **Registry / ordering** — `from_config` sorts by (config index, name);
  `for_event` returns `[]` for an unconfigured event (fast path); `for_event`
  filters tool events by glob matcher (`"shell:*"` matches `shell:run`, not
  `search_rag`); non-tool events ignore the matcher.
- **Runner semantics** — `deny`/`interrupt` short-circuit (later hooks not
  called); `modify` folds into `ctx` and **continues** (next hook sees the
  mutation); empty registry → `allow` without iterating.
- **Callables** — Python dotted-path loads and runs; `None` return → `allow`;
  dict return → coerced to `HookDecision`; shell hook exit 0 → allow, exit 2 →
  deny (stderr = reason), stdout JSON → full decision, timeout → `on_error`.
- **Node integration** — with a stub runner:
  - `pre_tool` deny → error `ToolMessage`, tool never invoked (acceptance #1).
  - `pre_tool` modify → tool invoked with merged args (acceptance #2).
  - `post_tool` modify → result rewritten before the `ToolMessage` (acceptance #3 result path).
  - `post_turn` fires once over a scripted multi-tool turn (acceptance #3).
  - `interrupt` (Wave 0) → degrades to a notice `ToolMessage`, tool not run.
- **No-op / regression** — build a graph with **no** `hooks.yaml`; assert
  message history is identical to the pre-hooks baseline for a scripted thread
  (acceptance #4) and run a per-turn timing benchmark.
- **Per-agent resolution** — agent folder `hooks.yaml` vs. project-root fallback
  vs. empty default, via `AgentProfile.load_hooks_config` (acceptance #6).
- **Determinism** — two hooks on `pre_tool`; assert invocation order = config
  order; reorder YAML, assert order flips (acceptance #5).
- **Verification gate** — `mypy .` + `pytest tests/test_hooks.py` + the full
  existing suite green.

## Phased task checklist

**Phase 0 — Skeleton (no graph wiring).**
- [ ] `app/hooks/models.py` — `HookEvent`, `HookSpec`, `HooksConfig`,
      `HookContext`, `HookDecision`, `HookOutcome`, `TOOL_EVENTS`.
- [ ] `app/hooks/callables.py` — `build_callable`, Python loader, shell adapter.
- [ ] `app/hooks/registry.py` — `Hook`, `HookRegistry.from_config`/`for_event`.
- [ ] `app/hooks/runner.py` — `HookRunner.run` with the no-op fast path.
- [ ] `app/hooks/__init__.py` — re-exports.
- [ ] `tests/test_hooks.py` — models, registry ordering, runner short-circuit,
      callables (Python + shell). **No graph dependency yet.**

**Phase 1 — Config plumbing.**
- [ ] `app/core/config.py` — `load_hooks_config` (after `load_compaction_config`).
- [ ] `app/core/agent_profiles.py` — `load_hooks_config` import + `TYPE_CHECKING`
      import + `AgentProfile.load_hooks_config` method.
- [ ] Tests: per-agent resolution + missing-file default.

**Phase 2 — Node wiring (the seam).**
- [ ] `app/graph/nodes.py` — `runner` param on `make_agent_node` /
      `make_dynamic_tool_node` (default empty runner).
- [ ] Fire `pre_tool` (deny/modify/interrupt) + `post_tool` (modify) in the
      dispatch loop.
- [ ] Fire `session_start`/`pre_turn`/`pre_model`/`post_model`/`post_turn` in the
      agent node (side-effect seams).
- [ ] `app/graph/graph.py` — build `HookRunner` from the profile; pass into both
      factories.
- [ ] Tests: node integration (acceptance #1–3), no-op regression (#4),
      determinism (#5).

**Phase 3 — Hardening & docs.**
- [ ] Wrap `hook.invoke` in try/except honoring `on_error`; bound shell timeouts;
      add a per-turn timing benchmark (acceptance #4).
- [ ] Ship an example `app/agents/<agent_id>/hooks.yaml` (commented, disabled).
- [ ] `mypy .` clean; full suite green; short README note in `app/hooks/`.

**Handoff to dependents (not in this plan's scope):**
- [ ] 06 registers the `pre_tool` permission hook callable.
- [ ] 02 replaces the Wave-0 `interrupt → deny` degradation with a real
      LangGraph `interrupt()` cycle.
- [ ] 05 registers the `post_turn` reflection hook.
- [ ] 10 (deferred) registers `shell:*` `pre_tool`/`post_tool` audit hooks.
