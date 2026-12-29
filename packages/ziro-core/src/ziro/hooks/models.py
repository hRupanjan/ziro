"""Pydantic models for the hooks framework.

A hook is *data* (a ``HookSpec``) plus a callable. The runner — not the hook —
owns ordering and short-circuit semantics, mirroring how ``GuardrailEvaluator``
owns rule iteration while each rule is just data.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.json_schema import SkipJsonSchema

if TYPE_CHECKING:
    from ziro.modes.models import ModesConfig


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
    subagent_start = "subagent_start"
    post_compact = "post_compact"
    permission_request = "permission_request"
    # D78 events
    setup = "setup"
    prompt_expansion = "prompt_expansion"
    permission_denied = "permission_denied"
    post_tool_batch = "post_tool_batch"
    message_display = "message_display"
    task_created = "task_created"
    task_completed = "task_completed"
    stop_failure = "stop_failure"
    instructions_loaded = "instructions_loaded"
    pre_model_switch = "pre_model_switch"
    post_model_switch = "post_model_switch"


# Events for which a matcher (tool/namespace glob) is meaningful.
TOOL_EVENTS = {HookEvent.pre_tool, HookEvent.post_tool, HookEvent.permission_request,
               HookEvent.permission_denied}

HonoredVerb = Literal["allow", "deny", "modify", "interrupt", "context"]

# What each event's call site acts on; the runner downgrades anything else to allow.
# "context" means a non-empty HookDecision.context is used.
_E = HookEvent
HONORED_VERBS: dict[HookEvent, frozenset[HonoredVerb]] = {
    _E.session_start: frozenset({"allow", "context"}),
    _E.pre_turn: frozenset({"allow", "deny", "interrupt", "context"}),
    _E.post_turn: frozenset({"allow", "deny", "context"}),
    _E.pre_tool: frozenset({"allow", "deny", "modify", "interrupt", "context"}),
    _E.post_tool: frozenset({"allow", "modify", "context"}),
    _E.permission_request: frozenset({"allow", "deny", "modify"}),
    _E.pre_compact: frozenset({"allow", "deny"}),
    _E.subagent_start: frozenset({"allow", "context"}),
    _E.subagent_stop: frozenset({"allow", "deny", "context"}),
    _E.prompt_expansion: frozenset({"allow", "deny", "context"}),
    _E.permission_denied: frozenset({"allow", "modify"}),
    _E.post_tool_batch: frozenset({"allow", "deny", "interrupt", "context"}),
    _E.message_display: frozenset({"allow", "modify"}),
    _E.task_created: frozenset({"allow", "deny"}),
    _E.task_completed: frozenset({"allow", "deny"}),
    _E.pre_model_switch: frozenset({"allow", "deny", "interrupt"}),
    _E.post_model_switch: frozenset({"allow", "context"}),
    **{e: frozenset({"allow"}) for e in (
        _E.pre_model, _E.post_model, _E.post_compact, _E.notification, _E.session_end,
        _E.setup, _E.stop_failure, _E.instructions_loaded)},
}
NOTIFY_ONLY: frozenset[HookEvent] = frozenset(e for e, v in HONORED_VERBS.items() if v == {"allow"})


def is_http_url(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


class CcHandler(BaseModel):
    """One Claude Code hook handler (D48, D49), parsed by ``ziro.hooks.cc.cc_handler``."""

    model_config = ConfigDict(extra="ignore")

    cc_event: str
    hook_type: Literal["command", "http", "mcp_tool", "prompt"] = "command"
    command: str = ""
    args: list[str] | None = None
    shell: Literal["bash", "powershell"] | None = None
    timeout: float | None = None
    run_async: bool = False
    on_failure: Literal["continue", "block"] = "continue"
    status_message: str = ""
    once: bool = False
    if_rule: str = ""
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    allowed_env_vars: list[str] = Field(default_factory=list)
    server: str = ""
    tool: str = ""
    input: dict[str, object] = Field(default_factory=dict)
    prompt: str = ""
    plugin_root: str = ""

    @field_validator("url")
    @classmethod
    def _http_only(cls, url: str) -> str:
        if url and not is_http_url(url):
            raise ValueError("url must be http or https")
        return url


class HookSpec(BaseModel):
    """One declarative hook entry from ``hooks.yaml``."""

    name: str  # unique id; ties break on this
    event: HookEvent
    enabled: bool = True
    matcher: str = "*"  # glob over the called, qualified ("namespace:*") or bare tool name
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
    parallel: bool = Field(
        default=False,
        description="Run this hook at the same time as the event's other parallel hooks. Results merge: any deny wins, "
                    "the last modify in declaration order wins, contexts concatenate.")
    # Plugin-internal Claude Code handler; never written in hooks.yaml, so not in the schema.
    cc: SkipJsonSchema[CcHandler | None] = None


class HooksConfig(BaseModel):
    version: str = "1"
    enabled: bool = True  # master flag: false → no hooks registered at all
    hooks: list[HookSpec] = Field(default_factory=list)
    max_context_chars_per_hook: int = Field(
        default=10000, ge=1,
        description="Characters kept per hook output field before the full text moves to a file.")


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
    qualified_name: str | None = None
    bare_name: str | None = None  # the tool's own name when it is offered under another
    tool_source: str | None = None
    tool_error: bool = False
    tool_use_id: str | None = None
    event_data: dict[str, object] = Field(default_factory=dict)
    channel: object | None = Field(default=None, exclude=True)
    runtime: dict[str, object] = Field(default_factory=dict, exclude=True)

    def apply(self, decision: "HookDecision") -> "HookContext":
        """Fold a ``modify`` decision's payload back into the context."""
        patch = decision.payload or {}
        update: dict[str, Any] = {}
        if "tool_args" in patch:
            kept = self.tool_args or {}
            if "replace" in patch:  # a Claude Code `updatedInput`: the arguments it speaks for are replaced, not merged
                gone = patch["replace"]
                kept = {k: v for k, v in kept.items() if gone is not None and k not in gone}
            update["tool_args"] = {**kept, **patch["tool_args"]}
        if "tool_result" in patch:
            update["tool_result"] = patch["tool_result"]
        return self.model_copy(update=update)


class HookDecision(BaseModel):
    verb: Literal["allow", "deny", "modify", "interrupt"] = "allow"
    reason: str = ""
    # for deny: a replacement message string; for modify: {tool_args|tool_result};
    # for interrupt: the interrupt request payload handed to LangGraph interrupt()
    payload: dict[str, Any] | None = None
    context: str = ""
    notices: list[str] = Field(default_factory=list)
    failed: bool = False

    @classmethod
    def allow(cls) -> "HookDecision":
        return cls(verb="allow")


def coerce_decision(ret: object) -> HookDecision:
    """A python hook's return as a decision: a ``HookDecision``, a dict of one, or ``None`` (allow)."""
    if isinstance(ret, HookDecision):
        return ret
    if isinstance(ret, dict):
        return HookDecision(**ret)
    # None, or any other return → allow; keeps trivial side-effect-only python hooks ergonomic
    return HookDecision.allow()


HookFn = Callable[[HookContext], object]


@dataclass(frozen=True)
class Hook:
    """A code hook (D27): a Python callable, sync or async, run before deciding subscribers and native hooks.
    ``matcher`` is a glob over the qualified tool name on tool events and ignored elsewhere."""

    event: HookEvent
    matcher: str = "*"
    fn: HookFn | None = None
    name: str = ""
    on_error: Literal["allow", "deny"] = "allow"
    timeout_s: float | None = 30.0  # finite by default; None waits forever, so a hung hook would hold the turn
    parallel: bool = False  # run with the event's other parallel code hooks as one group (D100)
    # shortcut: a sync fn is not interrupted by timeout_s (it only releases the turn), upgrade if hosts need a kill

    def __post_init__(self) -> None:
        if self.fn is None:
            raise TypeError("Hook needs fn")
        if self.event in NOTIFY_ONLY:
            raise ValueError(f"{self.event.value} hooks cannot decide (notify-only); observe it with agent.events.subscribe")
        if not self.name:
            object.__setattr__(self, "name", getattr(self.fn, "__qualname__", "") or type(self.fn).__name__)


class HookOutcome(BaseModel):
    """What the call site acts on after a full event run."""

    verb: Literal["allow", "deny", "modify", "interrupt"] = "allow"
    reason: str = ""
    context: HookContext | None = None  # carries accumulated `modify`s on allow
    payload: dict[str, Any] | None = None  # deny replacement / interrupt request
    context_text: str = ""
    notices: list[str] = Field(default_factory=list)
    decided_by: str = ""

    @classmethod
    def allow(cls, ctx: "HookContext | None" = None) -> "HookOutcome":
        return cls(verb="allow", context=ctx)

    @classmethod
    def deny(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="deny", reason=d.reason, payload=d.payload)

    @classmethod
    def interrupt(cls, d: HookDecision) -> "HookOutcome":
        return cls(verb="interrupt", reason=d.reason, payload=d.payload)


def hook_context(
    event: HookEvent,
    config: Mapping[str, object] | None,
    *,
    state: Mapping[str, object] | None = None,
    modes_config: "ModesConfig | None" = None,
    tool_name: str | None = None,
    qualified_name: str | None = None,
    bare_name: str | None = None,
    tool_source: str | None = None,
    tool_args: dict[str, object] | None = None,
    tool_result: object = None,
    tool_error: bool = False,
    tool_use_id: str | None = None,
    event_data: Mapping[str, object] | None = None,
) -> HookContext:
    """Build a HookContext from a run config; the one place call sites share."""
    conf = c if isinstance(c := (config or {}).get("configurable"), Mapping) else {}
    ident: dict[str, Any] = {k: conf.get(k) for k in ("user_id", "agent_id", "thread_id")}
    if conf.get("session_id"):
        ident["session_id"] = conf["session_id"]
    for k in ("workspace", "subagent_depth"):
        if conf.get(k):
            ident[k] = conf[k]
    runtime: dict[str, object] = {
        k: conf.get(k) for k in ("provider", "reasoning_effort", "parent_thread_id")}
    if modes_config is not None:
        from ziro.permissions.mode import resolve_spec
        runtime["permission_mode"] = resolve_spec(config, modes_config).preset
    return HookContext(
        event=event, state=dict(state or {}), config=ident, tool_name=tool_name,
        qualified_name=qualified_name, bare_name=bare_name, tool_source=tool_source, tool_args=tool_args,
        tool_result=tool_result, tool_error=tool_error, tool_use_id=tool_use_id,
        event_data=dict(event_data or {}), channel=conf.get("event_channel"), runtime=runtime)
