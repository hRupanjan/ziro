"""Run a trusted plugin command's shell blocks through ``shell:run_shell``.

The caller (``ziro_cli.commands.prompt_macros``) only reaches this module for a
plugin that passed ``trust.plugin_dangerous_allowed`` (never under
ZIRO_STRICT_SECURITY or headless: the trust gate itself is inert there); the
blocks it hands over are already quoted by ``invocables``. This module adds the
per-block permission verdict, the approval chip, the ``pre_tool``/``post_tool``
hooks (so a deny hook, the shell audit sink and the runaway-shell guards apply
exactly as for the agent's own call) and the run. Nothing here writes stdout or
stderr: it is driven from the graph loop.

Known gaps:
- Blocks share the agent's persistent shell session (``thread_id``): a block's
  ``cd``/``export`` leaks into later agent shell calls, and a block timeout kills
  that session, losing the agent's shell state.
- The hooks run on a fresh ``HookRunner`` (state-keeping guards restart per block)
  with an empty graph state, and a hook ``modify`` is ignored: what runs is what
  the user approved.
- No ``git checkout <branch>`` exemption in the git overlay: it asks.
- A program whose stdout has a ``stderr:`` line and that writes nothing to stderr
  loses the text after that line: the tool's framing is identical to a real stderr
  section, so only the last ``stderr:`` line is treated as the tool's own.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.store.base import BaseStore

    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.modes.models import ModesConfig
    from ziro.permissions.commands import CommandVerdict
    from ziro.permissions.models import PermissionDecision
    from ziro.sources.subagents import ProfileLike
    from ziro.tools.registry import ToolRegistry

_QNAME = "shell:run_shell"
_FIRST_LINE_MAX = 200
_COMMAND_RULES = "permissions.commands"  # starts the `matched_pattern` of a verdict the command rules decided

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


def _session_grants(session: MacroSession) -> frozenset[str]:
    store = session.store
    if store is None:
        return frozenset()
    from ziro.permissions.store import load_session_grants, session_of

    conf = session.config.get("configurable") or {}
    session_id = session_of(conf)
    try:
        return frozenset(load_session_grants(store, session_id)) if session_id else frozenset()
    except Exception:  # noqa: BLE001 - an unreadable grant store means no grants (fail closed)
        return frozenset()


async def _command_rules(session: MacroSession, command: str) -> CommandVerdict | None:
    from ziro.permissions.commands import command_verdict, rules_on
    from ziro.permissions.mode import resolve_spec

    policy = session.profile.load_permissions()
    if not rules_on(policy, session.config):
        return None
    return await asyncio.to_thread(
        command_verdict, command, policy, resolve_spec(session.config, session.modes_config),
        session.config, shell_config=session.profile.load_shell_config())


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
    session_grants = await asyncio.to_thread(_session_grants, session)
    registry = session.tool_registry
    source = registry.source_of(_QNAME) if registry is not None else "local"
    decision = apply_mode(session.profile.load_permissions(), spec, _QNAME, source,
                          set(), durable, mutating, session_grants)
    if decision.action == "deny":
        return decision
    rules = await _command_rules(session, command)
    if rules is not None and rules.action in ("ask", "ask_once", "deny"):
        # ask_once asks each time: a block is never remembered
        return PermissionDecision(action="deny" if rules.action == "deny" or spec.ask_denies else "ask",
                                  reason=rules.why, scope="once", matched_pattern=f"{_COMMAND_RULES} {rules.token}")
    if spec.preset == "auto":
        return decision
    # shortcut: no `git checkout <branch>` exemption (it needs the shell session's cwd), so it asks.
    kind = await asyncio.to_thread(
        classify_git, command, script_reader(session.config, None), None)
    if kind in ("commit", "destructive"):
        return PermissionDecision(action="ask", reason=f"git {kind}", scope="once")
    return decision


_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
_ESCAPES = {"\t": "\\t", "\r": "\\r"}


def _visible(line: str) -> str:
    """Control characters shown as escapes (``\\x1b``, ``\\t``), non-ASCII as ``\\uXXXX``."""
    shown = _CONTROL.sub(lambda m: _ESCAPES.get(m[0], f"\\x{ord(m[0]):02x}"), line)
    return shown.encode("ascii", "backslashreplace").decode("ascii")


def shell_request(plugin_id: str, command: str, why: str = "") -> InterruptRequest:
    """The approval prompt for one block. The plugin id is stripped of control
    characters; the command keeps its newlines, shows every other control character
    as an escape and is shown in full (the user approves exactly what runs, so no
    truncation)."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    safe_id = printable_ascii(plugin_id)
    shown = "\n".join(_visible(line) for line in command.split("\n"))
    return InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason=f"plugin command {safe_id}: approve shell step" + (f". {why}" if why else ""),
        payload={"tool": _QNAME, "args": {"command": shown},
                 "chip": "plugin command", "plugin_id": safe_id},
        options=["allow", "deny"],
        default_action="deny",
    )


def _stdout_section(body: str) -> str:
    """``body`` is the tool's output after the ``exit_code=`` line. The tool appends
    its own ``stderr:`` section last, so split at the last one (a program's own
    ``stderr:`` line stays); the merged ``output:`` form has no such section."""
    if body.startswith("output:\n"):
        return body[len("output:\n"):].rstrip("\n")
    if body.startswith("stdout:\n"):
        out = body[len("stdout:\n"):]
        cut = out.rfind("\nstderr:\n")
        return (out if cut < 0 else out[:cut]).rstrip("\n")
    return ""


def _hook_runner(session: MacroSession):
    """The graph's top-level hook set: the agent's ``hooks.yaml`` plus enabled plugin hooks."""
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.plugins.discovery import _resolve_plugin_gate

    cfg = _fold_plugin_hooks(session.profile.load_hooks_config(),
                             _resolve_plugin_gate(session.profile), headless=False)
    return HookRunner(HookRegistry.from_config(cfg))


async def run_block(session: MacroSession, command: str, approved: str = "") -> str:
    """Run one already-approved block through the agent's own ``shell:run_shell``
    (foreground, never escalated to a background job) and return its stdout. The
    ``pre_tool`` hooks run first (a deny or interrupt aborts), ``post_tool`` after.
    ``approved`` is the ``matched_pattern`` of the command rules' verdict the user said yes to."""
    from ziro.hooks import HookEvent
    from ziro.hooks.models import hook_context

    registry = session.tool_registry
    tools = registry.get([_QNAME]) if registry is not None else []
    if not tools:
        raise MacroAborted(
            "shell is not enabled for this agent, so this plugin command cannot run its shell step")
    conf = dict(session.config.get("configurable") or {})
    conf["interactive"] = False  # a timeout kills the command, it never escalates
    rules = await _command_rules(session, command)
    if rules is not None and rules.action in ("ask", "ask_once", "deny") and approved != f"{_COMMAND_RULES} {rules.token}":
        raise MacroAborted("shell step changed after it was approved: a script it runs or a file it names is different now")
    if rules is not None and rules.action == "sandbox":
        from ziro.permissions.commands import FORCE_SANDBOX_KEY

        conf[FORCE_SANDBOX_KEY] = True
    args: dict[str, object] = {"command": command}
    runner = _hook_runner(session)
    # the qualified name and source are what Claude Code matchers (`Bash`, `mcp__...`) resolve through
    tool_name, source = tools[0].name, registry.source_of(_QNAME) if registry is not None else "local"
    pre = await asyncio.to_thread(runner.run, HookEvent.pre_tool, hook_context(
        HookEvent.pre_tool, {"configurable": conf}, tool_name=tool_name, qualified_name=_QNAME, tool_source=source,
        tool_args=args))
    if pre.verb in ("deny", "interrupt"):
        why = (pre.payload or {}).get("message") or pre.reason or "blocked by a hook"
        raise MacroAborted(f"shell step blocked by a hook: {printable_ascii(str(why))[:_FIRST_LINE_MAX]}")
    out = await tools[0].ainvoke(args, config={**session.config, "configurable": conf})
    text = out if isinstance(out, str) else str(getattr(out, "content", out))
    await asyncio.to_thread(runner.run, HookEvent.post_tool, hook_context(
        HookEvent.post_tool, {"configurable": conf}, tool_name=tool_name, qualified_name=_QNAME, tool_source=source,
        tool_args=args, tool_result=text))
    first, _, body = text.partition("\n")
    if not first.startswith("exit_code="):
        raise MacroAborted(f"shell step did not run: {printable_ascii(first)[:_FIRST_LINE_MAX]}")
    code = first[len("exit_code="):].strip()
    if code != "0":
        raise MacroAborted(f"shell step failed (exit {printable_ascii(code)[:20]})")
    return _stdout_section(body)


async def run_shell_blocks(
    commands: Sequence[str], *, plugin_id: str, session: MacroSession,
    approve: ApproveFn, submit: SubmitFn, trusted: bool,
) -> list[str]:
    """Run ``commands`` in order, stopping at the first block that is denied, not
    approved or fails; returns each block's stdout. ``trusted`` is the caller's
    ``trust.plugin_dangerous_allowed`` result (defence in depth: False runs nothing).
    Only ``MacroAborted`` escapes (cancellation aside); the message never carries
    exception text, which may hold command output."""
    if not trusted:
        raise MacroAborted("this plugin is not trusted to run shell steps")
    outputs: list[str] = []
    for i, command in enumerate(commands, 1):
        try:
            decision = await block_verdict(session, command)
            by_rules = decision.matched_pattern.startswith(_COMMAND_RULES)
            if decision.action == "deny":
                raise MacroAborted(
                    f"shell step {i} is not permitted by policy ({printable_ascii(decision.reason)})")
            if decision.action == "ask":
                resp = await approve(shell_request(
                    plugin_id, command, decision.reason if by_rules else ""))
                if resp.action != "allow":
                    raise MacroAborted(f"shell step {i} was not approved")
            outputs.append(await submit(run_block(session, command, *([decision.matched_pattern] if by_rules else []))))
        except (MacroAborted, asyncio.CancelledError):
            raise
        except Exception:  # noqa: BLE001 - callers only ever see MacroAborted
            failed = True
        else:
            failed = False
        if failed:  # raised outside the except block: no exception chain carries output
            raise MacroAborted(f"shell step {i} failed")
    return outputs
