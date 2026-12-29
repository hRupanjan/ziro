"""One path to judge and run a tool call: the tool node's gate and run code, for one call.

``judge`` decides whether a call may run (turn exclusions, the F06 policy, prompts, hooks) and ``execute`` runs one it
planned. The tool node loops over both and keeps what belongs to the round: its two passes, saving grants, the
``PostToolBatch`` hook, the media follow-up and the notices. A call written in code (F60) takes the same two steps.
"""

from __future__ import annotations

import asyncio
import copy
import threading
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command
from loguru import logger

from ziro.code.config import CODE_CALLS, RUN_CODE_QNAME
from ziro.graph import nodes  # tests patch REATTACH_TOOLS and _lsp_after_tool there: read those two through the module
from ziro.graph.approvals import OWNS_KEY
from ziro.graph.interrupts import CURRENT_CALL, MisroutedAnswer, ToolCall
from ziro.graph.journal import INTERRUPTED, PROMPT_TOOLS, CallJournal
from ziro.graph.journal import replay as journal_replay
from ziro.graph.nodes import (
    _COMMAND_CHANGED,
    _GIT_CHANGED,
    _LSP_READ_FAILED,
    _MISROUTED,
    _MISROUTED_TOOL,
    _RETRY_HINT,
    _SKILL_READ_TOOLS,
    _TASK_TOOLS,
    _apply_task_hooks,
    _f06_verdict,
    _Gate,
    _hook_data,
    _hook_reason,
    _LspRound,
    _not_approved_message,
    _refusal_message,
    _retry_offered,
    _tool_content_text,
)
from ziro.graph.state import AgentState
from ziro.hooks import HookContext, HookEvent, HookRunner
from ziro.hooks.models import hook_context
from ziro.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langgraph.store.base import BaseStore

    from ziro.code.bridge import CallRecord
    from ziro.lsp.manager import LspManager
    from ziro.modes.models import ModesConfig
    from ziro.permissions.commands import CommandVerdict
    from ziro.permissions.models import PermissionPolicy
    from ziro.tools.shell_models import ShellConfig


@dataclass(frozen=True)
class CallRequest:
    name: str
    args: dict[str, object]
    call_id: str
    origin: Literal["model", "code"] = "model"


@dataclass
class ScriptApproval:
    """The one question a script asks under ``approvals: script`` (F60), and its answer. It is no grant: it lives
    and ends with the script."""

    key: str  # its journal row
    token: str  # names the code the answer was given for
    code: str  # as the prompt shows it
    secrets: str = ""  # names of the secrets its shell calls get
    answer: Literal["allow", "deny"] | None = None


@dataclass
class RoundContext:
    """What the calls of one round share. Built once per round; ``judge`` and ``execute`` update it in place."""

    state: AgentState
    config: RunnableConfig
    registry: ToolRegistry
    tool_map: dict[str, BaseTool]  # every name a call may use this turn -> its tool
    invoke_name_map: dict[str, str]  # the same names -> the tool's own name
    qualified_name_map: dict[str, str]  # the same names -> "namespace:tool", which the policy keys on
    runner: HookRunner
    error_text: Callable[[Exception], Awaitable[str]]  # a tool's exception as text, secrets already out
    redactor: Callable[[str], str] | None = None
    excluded: set[str] = field(default_factory=set)
    policy: PermissionPolicy | None = None
    modes_config: ModesConfig | None = None
    store: BaseStore | None = None
    load_shell_config: Callable[[], ShellConfig] | None = None
    perm_user: str = "default"
    perm_agent: str = "default"
    queue_path: bool = False  # the host has an approval queue: prompts wait in place, the gate is journaled
    lsp_manager: LspManager | None = None
    lsp_budget: _LspRound | None = None
    durable_grants: set[str] = field(default_factory=set)
    session_grants: set[str] = field(default_factory=set)
    journal: CallJournal | None = None
    # what the round has done so far
    notices: list[str] = field(default_factory=list)  # hook notices for the user
    state_update: dict = field(default_factory=dict)  # tools' updates, and grants under "tool_permissions"
    new_durable: list[str] = field(default_factory=list)  # grants the node saves once the round has run
    new_session: dict[str, str] = field(default_factory=dict)
    revalidate_git: set[str] = field(default_factory=set)
    ran_any: bool = False
    todos_now: list = field(default_factory=list)  # the list as this round's task tools leave it
    # set in the copy the calls of one script share:
    script: ScriptApproval | None = None
    code_calls: Callable[[], list[CallRecord]] | None = None  # the script's calls so far, for hooks



CURRENT_ROUND: ContextVar[RoundContext | None] = ContextVar("ziro_current_round", default=None)
"""The round of the tool that is running, for the one that runs others itself (``run_code``)."""


@dataclass(frozen=True)
class Refused:
    message: str
    kind: Literal["policy", "human", "hook", "excluded", "inactive", "interrupted"]


@dataclass(frozen=True)
class Planned:
    request: CallRequest
    qname: str
    source: str
    args: dict[str, object]
    pre_context: str | None
    git_check: tuple[Path, str] | None
    command: CommandVerdict | None = None  # what the command rules said, checked again before it runs


@dataclass
class CallOutcome:
    """``text`` is the tool's own text. Unless ``failed``, it is neither redacted nor capped: the caller does both."""

    ok: bool
    result: object
    text: str
    artifact: object | None = None
    hook_text: str = ""  # raw context from this call's hooks
    diagnostics: str = ""  # the language server's block
    failed: bool = False  # the call never ran, or raised: ``text`` is the final error message, already redacted

    @property
    def extra(self) -> str:
        """What hooks and the language server attached, labelled and escaped. Not redacted, not capped."""
        return "\n\n".join(p for p in (_hook_data([self.hook_text], None), self.diagnostics) if p)


def _failed(text: str, hook_text: str = "") -> CallOutcome:
    return CallOutcome(ok=False, result=None, text=text, hook_text=hook_text, failed=True)


def _succeeded(qname: str, source: str, result: object) -> bool:
    """Whether a call that returned did what it was asked. ``result`` is the tool's own answer, before any hook
    rewrote it. Ziro's own tools report a failure as text; another server's text is only text."""
    if isinstance(result, Command):
        return not any(isinstance(m, ToolMessage) and m.status == "error" for m in (result.update or {}).get("messages", []))
    if isinstance(result, ToolMessage) and result.status == "error":  # an MCP tool's error arrives this way
        return False
    if source != "local":
        return True
    text = _tool_content_text(result.content if isinstance(result, ToolMessage) else result)
    if qname == "shell:run_shell":  # only these two mean it worked: a timeout, a block or no sandbox reads otherwise
        return text.split("\n", 1)[0] == "exit_code=0" or text.startswith("Started background command as ")
    if qname.endswith(":run_shell") and text.startswith("exit_code="):
        return text.split("\n", 1)[0] == "exit_code=0"
    return not text.startswith(_LSP_READ_FAILED)


def merge_update(into: dict[str, object], update: Mapping[str, object]) -> None:
    """Add one tool's state update to a round's. Messages are the caller's.

    Several tools of one round may patch the same list channel (two update_todo calls), so lists are joined and
    every patch reaches the state reducer. Sentinels and scalars (ReplaceTodos, strings) replace."""
    for key, value in update.items():
        if key == "messages":
            continue
        old = into.get(key)
        into[key] = old + value if isinstance(old, list) and isinstance(value, list) else value


_SCRIPT_REASON = ("Approve this script: its calls that need approval then run without asking again. "
                  "What they are given may be worked out while it runs.")


def _script_decides(ctx: RoundContext, gate: _Gate) -> bool:
    """Whether the script's one answer may settle this question. What must be confirmed by itself is never settled
    by it: destructive git, and whatever the command rules ask about."""
    return ctx.script is not None and not gate.every_time and not gate.command_asks


def _script_allows(ctx: RoundContext, gate: _Gate) -> bool:
    return ctx.script is not None and ctx.script.answer == "allow" and _script_decides(ctx, gate)


def _call_hook_context(ctx: RoundContext, name: str, call_id: str, qname: str, tool_source: str) -> Callable[..., HookContext]:
    def _hctx(event: HookEvent, **kw) -> HookContext:
        state: Mapping[str, object] = ctx.state
        if ctx.code_calls is not None and (calls := ctx.code_calls()):
            # a script's calls get into the thread only when it ends, and the loop guards look for them there
            so_far = ToolMessage("", tool_call_id="", additional_kwargs={CODE_CALLS: [asdict(c) for c in calls]})
            state = {**state, "messages": [*(ctx.state.get("messages") or []), so_far]}
        return hook_context(
            event, ctx.config, state=state, modes_config=ctx.modes_config, tool_name=name, qualified_name=qname,
            bare_name=ctx.invoke_name_map.get(name), tool_source=tool_source, tool_use_id=call_id, **kw)
    return _hctx


def shown_code(code: str, redactor: Callable[[str], str] | None) -> str:
    """Code for a prompt: whole, and nothing in it can move the cursor, hide or reorder what is read. Blocking."""
    code = redactor(code) if redactor is not None else code
    return "".join(c if c in "\n\t" or c.isprintable() else c.encode("unicode_escape").decode() for c in code)


async def _prompt_args(ctx: RoundContext, qname: str, args: dict[str, object], from_code: bool) -> tuple[dict[str, object], dict[str, object]]:
    """The arguments as a prompt shows them, and what else it says. Code is shown whole: the arguments are cut."""
    from ziro.permissions.gate import redact_args

    extra: dict[str, object] = {"origin": "called from code"} if from_code else {}
    if qname == RUN_CODE_QNAME:
        extra["code"] = await asyncio.to_thread(shown_code, str(args.get("code", "")), ctx.redactor)
        args = {name: value for name, value in args.items() if name != "code"}
    return redact_args(args), extra


async def judge(ctx: RoundContext, call: CallRequest) -> Refused | Planned:
    """Decide one call: every check and prompt, in order, and nothing runs. A call from code also counts the grants
    given earlier in this round; the parallel calls of a direct round each ask for themselves."""
    state, config, registry, journal, queue_path = ctx.state, ctx.config, ctx.registry, ctx.journal, ctx.queue_path
    tool_map, qualified_name_map, excluded = ctx.tool_map, ctx.qualified_name_map, ctx.excluded
    _perm_policy, _modes_config, _perm_store, _runner = ctx.policy, ctx.modes_config, ctx.store, ctx.runner
    perm_user, perm_agent, load_shell_config = ctx.perm_user, ctx.perm_agent, ctx.load_shell_config
    session_grants, state_update, notices = ctx.session_grants, ctx.state_update, ctx.notices
    new_durable, new_session, revalidate_git = ctx.new_durable, ctx.new_session, ctx.revalidate_git
    from_code = call.origin == "code"
    name, call_id = call.name, call.call_id
    git_check = None
    command: CommandVerdict | None = None
    args = dict(call.args)

    if name not in tool_map:
        return Refused(f"Tool '{name}' is not active. "
                       "Use search_tools() to find it, then load_tools() to activate.", "inactive")

    # Resolve qualified name + source now; used by both the permission gate
    # and the state-injection guard below (MCP tools must not receive state).
    qname = (
        qualified_name_map.get(name)
        or registry.resolve_qualified_name(name)
        or name
    )
    tool_source = registry.source_of(qname)
    _hctx = _call_hook_context(ctx, name, call_id, qname, tool_source)

    async def _policy_denial(reason: str, call_args: dict) -> str:
        """The denial text. A PermissionDenied hook may say a retry is fine; the denial still stands and
        a retry is a new call that re-enters the whole gate."""
        text = f"Tool '{qname}' is not permitted by policy ({reason})."
        try:
            pd = await _runner.arun(HookEvent.permission_denied, _hctx(
                HookEvent.permission_denied, tool_args=copy.deepcopy(call_args),
                event_data={"reason": reason, **({"mcp_server": qname.rsplit(":", 1)[0]} if tool_source == "mcp" else {})}))
        except Exception as exc:  # noqa: BLE001 - a hook never turns a denial into a crash
            logger.debug("PermissionDenied hook failed: {}", type(exc).__name__)
            return text
        notices.extend(pd.notices)
        if (pd.payload or {}).get("retry") is not True or _retry_offered(state.get("messages") or [], name, call_args):
            return text
        return text + _RETRY_HINT

    def _recheck(strict: bool):
        """Hook-modified args are a new call: re-run the gate on them (worker thread). ``strict`` also
        refuses an `ask`, since nobody approved the changed call."""
        def check(hctx: HookContext) -> str | None:
            g = _f06_verdict(_perm_policy, _modes_config, config, state, qname, tool_source,
                             dict(hctx.tool_args or {}), grants_now, ctx.durable_grants,
                             frozenset(session_grants), recheck=True, load_shell_config=load_shell_config)
            if g.decision.action == "deny":
                return f"A hook changed this call and policy does not permit it ({g.decision.reason})."
            if strict and g.decision.action == "ask" and not _script_allows(ctx, g):
                return "A hook changed this call and the changed call needs approval it did not get."
            return None
        return check if _perm_policy is not None else None

    gate_key = journal.gate_key(call_id, name) if queue_path and journal is not None else ""
    run_key = journal.key(call_id, name) if queue_path and journal is not None else ""

    if run_key and journal is not None:
        run_entry = journal.entry(run_key)
        if run_entry is not None:
            if run_entry["state"] == "started" and qname not in nodes.REATTACH_TOOLS:
                return Refused(INTERRUPTED, "interrupted")
            planned = journal.gate_entry(gate_key)
            if planned is not None and planned["state"] == "planned":
                args = dict(planned["args"])  # as the hooks left them: running again must not undo that
            return Planned(call, qname, tool_source, args, None, None)

    saved_answer = None
    saved_command = ""
    if gate_key and journal is not None:
        gate_entry = journal.gate_entry(gate_key)
        if gate_entry is not None and gate_entry["state"] == "denied":
            return Refused(gate_entry["message"], gate_entry.get("kind", "policy"))
        if gate_entry is not None and gate_entry["state"] == "planned":
            args = dict(gate_entry["args"])
            pre_context = gate_entry.get("pre_context")
            git_check = gate_entry.get("git_check")
            if isinstance(git_check, tuple) and len(git_check) == 2:
                git_check = (Path(git_check[0]), str(git_check[1]))
            if _perm_policy is not None:
                current_gate = await asyncio.to_thread(
                    _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source,
                    args, set(state_update.get("tool_permissions", [])), ctx.durable_grants,
                    frozenset(session_grants), recheck=True, load_shell_config=load_shell_config)
                if current_gate.decision.action == "deny":
                    message = await _policy_denial(current_gate.decision.reason, args)
                    await asyncio.to_thread(journal.denied, gate_key, message)
                    return Refused(message, "policy")
                if current_gate.command_changed(gate_entry.get("command", "")):
                    message = _COMMAND_CHANGED.format(qname)
                    await asyncio.to_thread(journal.denied, gate_key, message)
                    return Refused(message, "policy")
                command = current_gate.command
            if git_check is not None:
                revalidate_git.add(call_id)
            return Planned(call, qname, tool_source, args, pre_context, git_check, command)
        if gate_entry is not None and gate_entry["state"] == "asked":
            from ziro.graph.interrupts import InterruptResponse

            saved_answer = InterruptResponse(**gate_entry["answer"])
            saved_command = gate_entry.get("command", "")

    if qname in excluded:  # D87: checked before the F06 gate, never widens it
        return Refused(f"Tool '{name}' is disallowed for this turn by the skill that started it.", "excluded")

    grants_now = set(state_update.get("tool_permissions", []))
    if saved_answer is not None and _perm_policy is not None:
        gate = await asyncio.to_thread(
            _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source,
            args, grants_now, ctx.durable_grants, frozenset(session_grants), recheck=True, load_shell_config=load_shell_config)
        decision, command = gate.decision, gate.command
        approved = saved_answer.action in ("allow", "allow_always", "allow_session")
        if approved and decision.action != "deny" and gate.command_changed(saved_command):
            message = _COMMAND_CHANGED.format(qname)
            if journal is not None:
                await asyncio.to_thread(journal.denied, gate_key, message)
            return Refused(message, "policy")
        if decision.action == "deny" or not approved:
            message = (await _policy_denial(decision.reason, args) if decision.action == "deny"
                       else _refusal_message(qname, gate, saved_answer))
            if journal is not None:
                await asyncio.to_thread(
                    journal.denied, gate_key, message, "policy" if decision.action == "deny" else "human")
            return Refused(message, "policy" if decision.action == "deny" else "human")
        if gate.every_time or saved_answer.source != "human":
            pass  # an answer no person gave runs its own call but grants nothing
        elif gate.command_asks:
            state_update["tool_permissions"] = [
                *dict.fromkeys([*state_update.get("tool_permissions", []), *gate.command_grants])]
        elif saved_answer.action == "allow_always" and _perm_store is not None:
            from ziro.permissions.store import load_durable_grants, save_durable_grant

            await asyncio.to_thread(save_durable_grant, _perm_store, perm_user, perm_agent, gate.grant_key)
            ctx.durable_grants = await asyncio.to_thread(
                load_durable_grants, _perm_store, perm_user, perm_agent)
        elif saved_answer.action == "allow_session" and saved_answer.source == "human":
            session_grants.add(gate.grant_key)
            new_session[gate.grant_key] = perm_agent
        elif decision.scope == "thread":
            state_update.setdefault("tool_permissions", [])
            if gate.grant_key not in state_update["tool_permissions"]:
                state_update["tool_permissions"].append(gate.grant_key)
    elif _perm_policy is not None:
        gate = await asyncio.to_thread(
            _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source,
            args, grants_now, ctx.durable_grants, frozenset(session_grants), recheck=from_code,
            load_shell_config=load_shell_config)
        decision, command = gate.decision, gate.command
        if decision.action == "deny":
            if gate_key and journal is not None:
                message = await _policy_denial(decision.reason, args)
                await asyncio.to_thread(journal.denied, gate_key, message)
                return Refused(message, "policy")
            return Refused(await _policy_denial(decision.reason, args), "policy")
        if decision.action == "ask":
            # A permission hook may answer for the human, but only inside what policy would ask about.
            pr = await _runner.arun(
                HookEvent.permission_request, _hctx(HookEvent.permission_request, tool_args=copy.deepcopy(args)),
                recheck=_recheck(False))
            notices.extend(pr.notices)
            if pr.verb == "deny":
                if gate_key and journal is not None:
                    message = f"Tool '{qname}' was denied by a permission hook ({pr.reason or 'no reason given'})."
                    await asyncio.to_thread(journal.denied, gate_key, message, "hook")
                    return Refused(message, "hook")
                return Refused(f"Tool '{qname}' was denied by a permission hook ({pr.reason or 'no reason given'}).", "hook")
            if pr.context is not None and pr.context.tool_args is not None and pr.context.tool_args != args:
                # The changed call is judged afresh: its git class, its verdict, its prompt.
                args = pr.context.tool_args
                gate = await asyncio.to_thread(
                    _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source,
                    args, grants_now, ctx.durable_grants, frozenset(session_grants), recheck=from_code,
                    load_shell_config=load_shell_config)
                decision = gate.decision
                if decision.action == "deny":
                    if gate_key and journal is not None:
                        message = await _policy_denial(decision.reason, args)
                        await asyncio.to_thread(journal.denied, gate_key, message)
                        return Refused(message, "policy")
                    return Refused(await _policy_denial(decision.reason, args), "policy")
            git_kind, grant_key = gate.git_kind, gate.grant_key
            command = gate.command
            # One shot: no grant is kept, and what must be asked every time is never answered by a hook.
            by_hook = (pr.payload or {}).get("behavior") == "allow" and not gate.every_time
            if decision.action == "ask" and not by_hook and not _script_allows(ctx, gate):
                # Raise the shared F02 HITL interrupt. The driver loop renders
                # the request and resumes with the human's decision; chat_once
                # auto-denies (fail-closed) so a single-shot run never hangs.
                from ziro.graph.interrupts import arequest_permission, request_permission

                shown, extra = await _prompt_args(ctx, qname, args, from_code)
                granted = ((getattr(tool_map.get(name), "metadata", None) or {}).get("granted_secrets"))
                if granted:  # F57 item 8: the user sees which secret values the command will get
                    shown = {**shown, "secrets granted": ", ".join(map(str, granted))}
                if gate.command_asks and gate.command is not None:
                    shown = {**shown, "matched part": gate.command.judgement.part}
                if git_kind is not None:
                    from ziro.core.paths import resolve_workspace_root
                    from ziro.permissions.git import change_summary

                    ws = Path(config["configurable"].get("workspace") or resolve_workspace_root())
                    # Two git subprocesses: off the event loop, so a stuck
                    # git can't stall the turn (or the TUI's loop).
                    git_path = ws / str(args.get("cwd") or ".")
                    summary = await asyncio.to_thread(change_summary, git_path)
                    shown = {**shown, "uncommitted_changes": summary}
                    git_check = (git_path, summary)
                reason, options = gate.ask_reason, gate.ask_options
                script = ctx.script if _script_decides(ctx, gate) else None
                if script is not None:
                    if script.answer == "deny":
                        return Refused(_not_approved_message(qname, "deny"), "human")
                    reason, options = _SCRIPT_REASON, ["allow", "deny"]
                    extra["code"] = script.code
                    if script.secrets:
                        extra["secrets granted"] = script.secrets
                # An answer given for what the command was then does not fit what it is now.
                stage = f"permission/{gate.command_token}" if gate.command_asks else "permission"
                try:
                    if queue_path:
                        resp = await arequest_permission(
                            qname, shown, reason=reason, options=options, call_id=call_id,
                            stage=stage, config=config, extra=extra)
                    else:
                        resp = request_permission(
                            qname, shown, reason=gate.ask_reason, options=gate.ask_options, call_id=call_id,
                            stage=stage)
                except MisroutedAnswer:
                    return Refused(_MISROUTED.format(qname), "interrupted")
                approved = resp.action in ("allow", "allow_always", "allow_session")
                # an "allow" no person gave runs its own call only, as everywhere
                by_script = script is not None and (resp.source == "human" or not approved)
                if by_script and script is not None:
                    script.answer = "allow" if approved else "deny"
                if gate_key and journal is not None:
                    if by_script and script is not None:
                        await asyncio.to_thread(journal.asked, script.key, resp.model_dump(), script.token)
                    else:
                        await asyncio.to_thread(journal.asked, gate_key, resp.model_dump(), gate.command_token)
                    if _perm_store is not None:
                        from ziro.permissions.store import load_durable_grants

                        try:
                            ctx.durable_grants = await asyncio.to_thread(
                                load_durable_grants, _perm_store, perm_user, perm_agent)
                        except Exception:
                            ctx.durable_grants = set()
                if not approved:
                    if gate_key and journal is not None:
                        await asyncio.to_thread(journal.denied, gate_key, _refusal_message(qname, gate, resp), "human")
                    return Refused(_refusal_message(qname, gate, resp), "human")
                # Persist the grant per the chosen scope. "allow_always" →
                # durable store; otherwise honor the policy's default thread
                # scope so the rest of the thread skips the prompt.
                # An approval that must be asked every time is for this one call, never kept.
                if by_script or gate.every_time or resp.source != "human":
                    pass  # an answer no person gave runs its own call but grants nothing; a script's ends with it
                elif gate.command_asks:
                    state_update["tool_permissions"] = [
                        *dict.fromkeys([*state_update.get("tool_permissions", []), *gate.command_grants])]
                elif resp.action == "allow_session" and _perm_store is not None:
                    session_grants.add(grant_key)
                    new_session[grant_key] = perm_agent
                elif resp.action == "allow_always" and _perm_store is not None:
                    if not queue_path:
                        new_durable.append(grant_key)
                    ctx.durable_grants.add(grant_key)
                    if queue_path:
                        from ziro.permissions.store import save_durable_grant

                        await asyncio.to_thread(save_durable_grant, _perm_store, perm_user, perm_agent, grant_key)
                elif decision.scope == "thread":
                    state_update.setdefault("tool_permissions", [])
                    if grant_key not in state_update["tool_permissions"]:
                        state_update["tool_permissions"].append(grant_key)
                grants_now = set(state_update.get("tool_permissions", []))

    # ── pre_tool hook (deny / modify / interrupt) ──
    outcome = await _runner.arun(
        HookEvent.pre_tool, _hctx(HookEvent.pre_tool, tool_args=copy.deepcopy(args)), recheck=_recheck(True))
    notices.extend(outcome.notices)
    pre_context = outcome.context_text
    if outcome.verb == "deny":
        message = (outcome.payload or {}).get(
            "message", outcome.reason or f"Tool '{name}' was blocked by policy.")
        if gate_key and journal is not None:
            await asyncio.to_thread(journal.denied, gate_key, message, "hook")
            return Refused(message, "hook")
        return Refused(message, "hook")
    if outcome.verb == "interrupt":
        if (outcome.payload or {}).get("hitl") is True:
            # A plugin hook asks the human (Claude Code `permissionDecision: "ask"`).
            from ziro.graph.interrupts import arequest_permission, request_permission
            shown, extra = await _prompt_args(ctx, qname, args, from_code)
            try:
                if queue_path:
                    resp = await arequest_permission(
                        qname, shown, reason=f"A plugin hook asks to confirm: {_hook_reason((outcome.reason or '').strip().split(chr(10))[0], 200) or qname}",
                        options=["allow", "deny"], call_id=call_id, stage="hook", config=config,
                        extra=extra)
                else:
                    resp = request_permission(
                        qname, shown, reason=f"A plugin hook asks to confirm: {_hook_reason((outcome.reason or '').strip().split(chr(10))[0], 200) or qname}",
                        options=["allow", "deny"], call_id=call_id, stage="hook")
            except MisroutedAnswer:
                return Refused(_MISROUTED.format(qname), "interrupted")
            if resp.action not in ("allow", "allow_always"):
                if gate_key and journal is not None:
                    message = _not_approved_message(qname, resp.action)
                    await asyncio.to_thread(journal.denied, gate_key, message, "human")
                    return Refused(message, "human")
                return Refused(_not_approved_message(qname, resp.action), "human")
        else:
            # A native hook's interrupt degrades to a deny with a notice.
            if gate_key and journal is not None:
                message = outcome.reason or f"Tool '{name}' requires confirmation."
                await asyncio.to_thread(journal.denied, gate_key, message, "hook")
                return Refused(message, "hook")
            return Refused(outcome.reason or f"Tool '{name}' requires confirmation.", "hook")
    elif outcome.context is not None and outcome.context.tool_args is not None:
        changed = args != outcome.context.tool_args
        args = outcome.context.tool_args  # apply arg modifications (re-checked against policy by the runner)
        if changed and _perm_policy is not None:
            command = (await asyncio.to_thread(
                _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source,
                args, grants_now, ctx.durable_grants, frozenset(session_grants), recheck=True,
                load_shell_config=load_shell_config)).command

    if gate_key and journal is not None:
        await asyncio.to_thread(journal.planned, gate_key, args, pre_context, git_check,
                                command.token if command is not None else "")
    return Planned(call, qname, tool_source, args, pre_context, git_check, command)


async def execute(ctx: RoundContext, plan: Planned) -> CallOutcome:
    """Run one planned call. ``GraphBubbleUp`` (a pause) and ``LeaseLost`` propagate; any other failure of the
    tool is an outcome."""
    from ziro.subagents.leases import LeaseLost

    state, config, journal, tool_map = ctx.state, ctx.config, ctx.journal, ctx.tool_map
    invoke_name_map, _perm_policy, _modes_config, _runner = ctx.invoke_name_map, ctx.policy, ctx.modes_config, ctx.runner
    session_grants, state_update, notices = ctx.session_grants, ctx.state_update, ctx.notices
    revalidate_git, load_shell_config = ctx.revalidate_git, ctx.load_shell_config
    name, call_id, qname, tool_source, args = plan.request.name, plan.request.call_id, plan.qname, plan.source, plan.args
    pre_context, git_check, command = plan.pre_context, plan.git_check, plan.command
    _hctx = _call_hook_context(ctx, name, call_id, qname, tool_source)

    prompt_tool = qname in PROMPT_TOOLS or name in {
        "ask_user_question", "request_handoff", "exit_plan_mode"}
    jkey = journal.key(call_id, name) if journal is not None else ""
    saved = journal.entry(jkey) if journal is not None else None
    if saved is not None and saved["state"] == "started":
        if qname not in nodes.REATTACH_TOOLS:
            return _failed(INTERRUPTED)
        saved = None  # a cut-off spawn runs again and attaches to its child (6.3)
    if git_check is not None and (ctx.ran_any or call_id in revalidate_git) and saved is None:
        # The prompt showed the tree before this round's earlier calls ran; if they changed it, the
        # approval no longer matches what the call would commit.
        from ziro.permissions.git import change_summary

        if await asyncio.to_thread(change_summary, git_check[0]) != git_check[1]:
            if call_id in revalidate_git and journal is not None:
                await asyncio.to_thread(journal.denied, journal.gate_key(call_id, name), _GIT_CHANGED.format(qname))
            return _failed(_GIT_CHANGED.format(qname))
    if command is not None and ctx.ran_any and saved is None:
        # An earlier call of this round may have written the script this one runs.
        current_gate = await asyncio.to_thread(
            _f06_verdict, _perm_policy, _modes_config, config, state, qname, tool_source, args,
            set(state_update.get("tool_permissions", [])), ctx.durable_grants, frozenset(session_grants),
            recheck=True, load_shell_config=load_shell_config)
        if current_gate.command_changed(command.token):
            return _failed(_COMMAND_CHANGED.format(qname))
        command = current_gate.command
    ctx.ran_any = True
    if not prompt_tool and callable(owns := (config.get("configurable") or {}).get(OWNS_KEY)) and not owns():
        raise LeaseLost(call_id)  # a recovered child whose lease was taken runs no more calls

    # Full ToolCall format: InjectedToolCallId reads from 'id'; InjectedState
    # reads 'state' from args for local tools that declare it. MCP tools receive
    # only their declared args — injecting state into an MCP call sends the full
    # AgentState as a tool argument to the remote server, which breaks the call.
    invoke_args = {**args}
    if tool_source == "local":
        invoke_args["state"] = state
    call_config = config
    if command is not None and command.action == "sandbox":
        from ziro.permissions.commands import FORCE_SANDBOX_KEY

        call_config = {**config, "configurable": {**config["configurable"], FORCE_SANDBOX_KEY: True}}
    try:
        invoke_name = invoke_name_map.get(name, name)
        current = CURRENT_CALL.set(ToolCall(call_id))  # an interrupt inside the tool names its call
        in_round = CURRENT_ROUND.set(ctx)
        try:
            if not prompt_tool:
                from ziro.graph.approvals import CHILD_TOOL_RAN_KEY

                marker = (config.get("configurable") or {}).get(CHILD_TOOL_RAN_KEY)
                if isinstance(marker, threading.Event):
                    marker.set()
            if saved is not None:
                result = journal_replay(saved)
            else:
                if journal is not None and not prompt_tool:
                    await asyncio.to_thread(journal.started, jkey)
                result = await tool_map[name].ainvoke(
                    {
                        "type": "tool_call",
                        "name": invoke_name,
                        "id": call_id,
                        "args": invoke_args,
                    },
                    call_config,
                )
            if journal is not None and saved is None:
                await asyncio.to_thread(journal.finished, jkey, result)
        finally:
            CURRENT_ROUND.reset(in_round)
            CURRENT_CALL.reset(current)
    except GraphBubbleUp:
        if journal is not None and saved is None:
            await asyncio.to_thread(journal.forget, jkey)  # paused for an answer: it runs again on resume
        # GraphInterrupt (raised by interrupt() inside a tool — F02/F07/F-ask)
        # must propagate uncaught so the graph pauses and returns
        # __interrupt__; swallowing it here would silently convert every
        # in-tool interrupt() call into an error ToolMessage instead of a
        # real pause. Mirrors langgraph.prebuilt.tool_node.ToolNode's own
        # `except GraphBubbleUp: raise` guard.
        raise
    except LeaseLost:
        raise  # a tool that drives a child (run_code) lost its lease: the stop is not an error for the model
    except MisroutedAnswer:
        if journal is not None:
            await asyncio.to_thread(journal.failed, jkey, _MISROUTED_TOOL.format(qname))
        return _failed(_MISROUTED_TOOL.format(qname))
    except Exception as exc:
        # F57: an exception message can quote a token (an HTTP error echoing a header)
        exc_text = await ctx.error_text(exc)
        if journal is not None and saved is None:
            await asyncio.to_thread(journal.failed, jkey, exc_text)
        logger.warning("Tool '{}' raised {}: {}", name, type(exc).__name__, exc_text)
        # Failure event: plugin PostToolUseFailure hooks see it, native and code hooks do not.
        failed = await _runner.arun(HookEvent.post_tool, _hctx(
            HookEvent.post_tool, tool_args=copy.deepcopy(args), tool_result=exc_text, tool_error=True))
        notices.extend(failed.notices)
        return _failed(f"Error: {exc_text}", failed.context_text or "")

    # ── post_tool hook (may modify the result before it becomes a ToolMessage) ──
    tool_answer = result  # the tool's own answer; a post_tool hook may rewrite `result` below
    post = await _runner.arun(HookEvent.post_tool, _hctx(
        HookEvent.post_tool, tool_args=copy.deepcopy(args), tool_result=result))
    notices.extend(post.notices)
    # A `modify` decision is folded into the outcome context and surfaced
    # as `allow` by the runner; pick up any rewritten result from there.
    if post.verb in ("allow", "modify") and post.context is not None:
        result = post.context.tool_result

    if tool_source == "local" and qname.rsplit(":", 1)[-1] in _SKILL_READ_TOOLS:
        # D35: a plugin skill's own hooks start with its first successful read (the tool's artifact says so)
        art = getattr(result, "artifact", None)
        for sid in (art.get("skills_loaded") if isinstance(art, dict) else None) or []:
            await asyncio.to_thread(
                _runner.register_skill_hooks, config.get("configurable") or {}, skill_id=str(sid))

    ok = _succeeded(qname, tool_source, tool_answer)
    hook_text = "\n\n".join(e for e in (pre_context, post.context_text) if e)
    if isinstance(result, Command):
        if qname in _TASK_TOOLS:
            result = await _apply_task_hooks(
                _runner, result, prev=ctx.todos_now, qname=qname, config=config, state=state,
                modes_config=_modes_config, notices=notices)
            if "todos" in (result.update or {}):  # a second task call in this round must not re-fire for these
                from ziro.tasks.reducer import _merge_todos

                ctx.todos_now = _merge_todos(ctx.todos_now, result.update["todos"])
        # Collect ack ToolMessage(s) from Command; accumulate state updates. A Command result has no
        # text to append to, so the pre/post hook context of this call is not delivered (notices are).
        cmd_update = result.update or {}
        merge_update(state_update, cmd_update)
        text = "\n".join(_tool_content_text(m.content) for m in cmd_update.get("messages", []) if isinstance(m, ToolMessage))
        return CallOutcome(ok, result, text, hook_text=hook_text)
    raw = result.content if isinstance(result, ToolMessage) else result
    diagnostics = ""
    if ctx.lsp_manager is not None and ctx.lsp_budget is not None:
        diagnostics = await nodes._lsp_after_tool(
            ctx.lsp_manager, qname, tool_source, tool_map[name], args, tool_answer, ctx.lsp_budget)
    # a post_tool rewrite replaces `result` with plain text: the tool's own artifact is the media
    art = getattr(result, "artifact", None) or getattr(tool_answer, "artifact", None)
    return CallOutcome(ok, result, _tool_content_text(raw), artifact=art, hook_text=hook_text, diagnostics=diagnostics)
