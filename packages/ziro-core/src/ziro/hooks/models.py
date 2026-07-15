"""Pydantic models for the hooks framework.

A hook is *data* (a ``HookSpec``) plus a callable. The runner — not the hook —
owns ordering and short-circuit semantics, mirroring how ``GuardrailEvaluator``
owns rule iteration while each rule is just data.
"""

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
    session_end = "session_end"       # F30: session teardown
    pre_compact = "pre_compact"       # F30: before compaction folds/drops
    subagent_stop = "subagent_stop"   # F30: after a child subagent run
    notification = "notification"     # F30: agent needs human attention (HITL raised)


# Events for which a matcher (tool/namespace glob) is meaningful.
TOOL_EVENTS = {HookEvent.pre_tool, HookEvent.post_tool}


class HookSpec(BaseModel):
    """One declarative hook entry from ``hooks.yaml``."""

    name: str  # unique id; ties break on this
    event: HookEvent
    enabled: bool = True
    matcher: str = "*"  # glob over tool name OR "namespace:*"
    # exactly one of `python` / `shell` is set
    python: str | None = None  # dotted path "pkg.mod:callable"
    shell: str | None = None  # shell command; {tool}/{args_json} interpolated
    timeout_s: float = 10.0  # shell hooks only
    # default decision when the callable yields nothing parseable / errors
    on_error: Literal["allow", "deny"] = "allow"
    # F33.5: knobs for surfacing a foreign (Claude-Code plugin) shell hook. Defaults
    # preserve native behaviour exactly, so existing hooks.yaml specs are unchanged.
    interpolate: bool = True  # False → run `shell` verbatim (no {tool}/{braces} format)
    use_bash: bool = False  # True → run through bash -lc (cross-OS ${VAR}/pipes)
    env: dict[str, str] = Field(default_factory=dict)  # extra env for the subprocess
    cwd: str | None = None  # working dir for the subprocess (None → inherit)
    stdin: Literal["ziro", "claude_code"] = "ziro"  # stdin JSON schema fed to `shell`
    # Thread-scoped plugins: set for a plugin-surfaced hook so the runner can no-op
    # it when its owning plugin is inactive for the current thread. None → native
    # hook (never gated).
    plugin_id: str | None = None


class HooksConfig(BaseModel):
    version: str = "1"
    enabled: bool = True  # master flag: false → no hooks registered at all
    hooks: list[HookSpec] = Field(default_factory=list)


class HookContext(BaseModel):
    """Immutable-ish snapshot handed to each hook callable."""

    model_config = {"arbitrary_types_allowed": True}

    event: HookEvent
    state: dict[str, Any]  # AgentState (TypedDict is a dict at runtime)
    config: dict[str, Any]  # RunnableConfig["configurable"] subset
    # tool-event fields (None for non-tool events)
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    tool_result: Any | None = None  # set for post_tool only

    def apply(self, decision: "HookDecision") -> "HookContext":
        """Fold a ``modify`` decision's payload back into the context."""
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
    # for deny: a replacement message string; for modify: {tool_args|tool_result};
    # for interrupt: the interrupt request payload handed to LangGraph interrupt()
    payload: dict[str, Any] | None = None

    @classmethod
    def allow(cls) -> "HookDecision":
        return cls(verb="allow")


class HookOutcome(BaseModel):
    """What the call site acts on after a full event run."""

    verb: Literal["allow", "deny", "modify", "interrupt"] = "allow"
    reason: str = ""
    context: HookContext | None = None  # carries accumulated `modify`s on allow
    payload: dict[str, Any] | None = None  # deny replacement / interrupt request

    @classmethod
    def allow(cls, ctx: "HookContext | None" = None) -> "HookOutcome":
        return cls(verb="allow", context=ctx)

    @classmethod
    def deny(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="deny", reason=d.reason, payload=d.payload)

    @classmethod
    def interrupt(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="interrupt", reason=d.reason, payload=d.payload)
