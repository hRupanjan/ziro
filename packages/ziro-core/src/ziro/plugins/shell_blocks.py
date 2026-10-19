"""Run a trusted plugin command's shell blocks through ``shell:run_shell``.

The caller (``ziro_cli.commands.prompt_macros``) only reaches this module for a
plugin that passed ``trust.plugin_dangerous_allowed`` (never under
ZIRO_STRICT_SECURITY or headless: the trust gate itself is inert there); the
blocks it hands over are already quoted by ``invocables``. This module adds the
per-block permission verdict, the approval chip and the run. Nothing here writes
stdout or stderr: it is driven from the graph loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.store.base import BaseStore

    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.modes.models import ModesConfig
    from ziro.permissions.models import PermissionDecision
    from ziro.sources.subagents import ProfileLike
    from ziro.tools.registry import ToolRegistry

_QNAME = "shell:run_shell"
_FIRST_LINE_MAX = 200

ApproveFn = Callable[["InterruptRequest"], Awaitable["InterruptResponse"]]
SubmitFn = Callable[[Coroutine[object, object, str]], Awaitable[str]]


class MacroAborted(Exception):
    """A plugin command stopped before its turn: the notice is shown, no turn runs."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class MacroSession(Protocol):
    @property
    def profile(self) -> ProfileLike: ...
    @property
    def modes_config(self) -> ModesConfig | None: ...
    @property
    def tool_registry(self) -> ToolRegistry | None: ...
    @property
    def config(self) -> RunnableConfig: ...
    @property
    def store(self) -> BaseStore | None: ...


def _durable_grants(session: MacroSession) -> set[str]:
    store = session.store
    if store is None:
        return set()
    from ziro.permissions.store import load_durable_grants

    conf = session.config.get("configurable") or {}
    try:
        return load_durable_grants(store, str(conf.get("user_id") or ""), str(conf.get("agent_id") or ""))
    except Exception:  # noqa: BLE001 - an unreadable grant store means no grants (fail closed)
        return set()


async def block_verdict(session: MacroSession, command: str) -> PermissionDecision:
    """The permission verdict for one block, as the graph gate would give it for the
    agent's own ``shell:run_shell`` call. Durable grants count; thread grants are
    not consulted (a block is never remembered)."""
    from ziro.permissions.git import classify_git, script_reader
    from ziro.permissions.mode import apply_mode, resolve_spec
    from ziro.permissions.models import PermissionDecision
    from ziro.subagents.ceiling import DEFAULT_MUTATING_GLOBS

    modes_config = session.modes_config
    spec = resolve_spec(session.config, modes_config)
    mutating = tuple(modes_config.mutating_globs) if modes_config else DEFAULT_MUTATING_GLOBS
    durable = await asyncio.to_thread(_durable_grants, session)
    decision = apply_mode(session.profile.load_permissions(), spec, _QNAME, "local",
                          set(), durable, mutating)
    if decision.action == "deny" or spec.preset == "auto":
        return decision
    # shortcut: no `git checkout <branch>` exemption (it needs the shell session's cwd), so it asks.
    kind = await asyncio.to_thread(
        classify_git, command, script_reader(session.config, None), None)
    if kind in ("commit", "destructive"):
        return PermissionDecision(action="ask", reason=f"git {kind}", scope="once")
    return decision


def shell_request(plugin_id: str, command: str) -> InterruptRequest:
    """The approval prompt for one block. Plugin-controlled text is stripped of
    control characters; the command keeps its newlines and is shown in full (the
    user approves exactly what runs, so no truncation)."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    safe_id = printable_ascii(plugin_id)
    shown = "\n".join(printable_ascii(line) for line in command.split("\n"))
    return InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason=f"plugin command {safe_id}: approve shell step",
        payload={"tool": _QNAME, "args": {"command": shown},
                 "chip": "plugin command", "plugin_id": safe_id},
        options=["allow", "deny"],
        default_action="deny",
    )


def _stdout_section(lines: list[str]) -> str:
    for i, line in enumerate(lines):
        if line in ("stdout:", "output:"):
            rest = lines[i + 1:]
            if "stderr:" in rest:
                rest = rest[:rest.index("stderr:")]
            return "\n".join(rest).rstrip("\n")
    return ""


async def run_block(session: MacroSession, command: str) -> str:
    """Run one already-approved block through the agent's own ``shell:run_shell``
    (foreground, never escalated to a background job) and return its stdout."""
    registry = session.tool_registry
    tools = registry.get([_QNAME]) if registry is not None else []
    if not tools:
        raise MacroAborted(
            "shell is not enabled for this agent, so this plugin command cannot run its shell step")
    conf = dict(session.config.get("configurable") or {})
    conf["interactive"] = False  # a timeout kills the command, it never escalates
    out = await tools[0].ainvoke({"command": command}, config={**session.config, "configurable": conf})
    text = out if isinstance(out, str) else str(getattr(out, "content", out))
    lines = text.split("\n")
    first = lines[0]
    if not first.startswith("exit_code="):
        raise MacroAborted(f"shell step did not run: {printable_ascii(first)[:_FIRST_LINE_MAX]}")
    code = first[len("exit_code="):].strip()
    if code != "0":
        raise MacroAborted(f"shell step failed (exit {printable_ascii(code)[:20]})")
    return _stdout_section(lines[1:])


async def run_shell_blocks(
    commands: Sequence[str], *, plugin_id: str, session: MacroSession,
    approve: ApproveFn, submit: SubmitFn,
) -> list[str]:
    """Run ``commands`` in order, stopping at the first block that is denied, not
    approved or fails; returns each block's stdout."""
    outputs: list[str] = []
    for i, command in enumerate(commands, 1):
        decision = await block_verdict(session, command)
        if decision.action == "deny":
            raise MacroAborted(
                f"shell step {i} is not permitted by policy ({printable_ascii(decision.reason)})")
        if decision.action == "ask":
            resp = await approve(shell_request(plugin_id, command))
            if resp.action != "allow":
                raise MacroAborted(f"shell step {i} was not approved")
        outputs.append(await submit(run_block(session, command)))
    return outputs
