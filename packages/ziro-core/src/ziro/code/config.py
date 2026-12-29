"""The ``code`` setting: whether the model may call tools from Python it writes (F60)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from ziro.sources.subagents import ProfileLike

CodeMode = Literal["off", "mixed", "only"]

RUN_CODE = "run_code"
RUN_CODE_QNAME = "code:run_code"
CODE_CALLS = "ziro_code_calls"
"""``additional_kwargs`` key of a ``run_code`` result: the calls its script made, for the loop guards and the UI."""
CODE_EVENTS = ("code_start", "code_call_start", "code_call_end")
"""``type`` of what a running script writes to the ``custom`` stream, for the front-ends."""

# They talk to the person, change what the model itself sees, or start another agent.
DIRECT_ONLY = frozenset({
    "clarify:ask_user_question", "handoff:request_handoff", "mode:exit_plan_mode",
    "search_tools", "load_tools", "list_tools", "unload_tools",
    "tasks:write_todos", "tasks:update_todo", "submit_result", "rag:load_skill", "rag:load_skill_ref",
    "subagent:spawn_subagent", "subagent:dispatch_subagents", "code:run_code",
})


class CodeConfig(BaseModel):
    """One agent's ``code:`` section. Off by default, which leaves the agent exactly as it is without it."""

    # mixed: run_code joins the other tools. only: the model calls nearly every tool from code
    mode: CodeMode = "off"
    # script: one approval covers a script's calls that would ask, but for what is asked every time
    approvals: Literal["call", "script"] = "call"
    max_calls: int = Field(default=50, ge=1, le=200)  # tool calls one script may make

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_off(cls, value: object) -> object:
        return "off" if value is False else value  # YAML reads a bare `off` as false


def load_code_config(profile: ProfileLike) -> CodeConfig:
    """The profile's setting, or off for one that does not know it (a host's own, an ``AgentSpec``)."""
    load = getattr(profile, "load_code_config", None)
    config = load() if callable(load) else None
    return config if isinstance(config, CodeConfig) else CodeConfig()


def usable_mode(profile: ProfileLike) -> tuple[CodeMode, str]:
    """The mode the profile gets on this machine, and why it is off although the setting asks for it."""
    mode = load_code_config(profile).mode
    if mode == "off":
        return "off", ""
    from ziro.code.runtime import unavailable_reason

    reason = unavailable_reason()
    return ("off", reason) if reason else (mode, "")


def turn_mode(mode: CodeMode, configurable: Mapping[str, object]) -> CodeMode:
    """``mode`` for one turn: a script cannot be paused and played back, so without an approval queue it is off."""
    from ziro.graph.approvals import ASK_HUMAN_KEY

    return mode if ASK_HUMAN_KEY in configurable else "off"
