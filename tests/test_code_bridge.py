"""Tools called from a script (F60 Task 4): ``code/bridge.py`` on top of ``judge`` and ``execute``.

A script here is a Python coroutine that gets the bridge's functions, so most tests need no interpreter. The ones
marked ``needs_extra`` run the same thing through the real one.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import textwrap
import threading
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool, tool
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.code import bridge as bridge_module
from ziro.code import runtime
from ziro.code.bridge import DIRECT_ONLY, CodeBridge, ScriptStopped, nested_call_id
from ziro.code.runtime import ToolFn
from ziro.graph import tool_call
from ziro.graph.approvals import ASK_HUMAN_KEY, OWNS_KEY, ApprovalQueue, consume, make_ask_human
from ziro.graph.interrupts import InterruptRequest, InterruptResponse, render_interactive, render_non_interactive
from ziro.graph.journal import INTERRUPTED, REATTACH_TOOLS, CallJournal, clear_thread, close_round, thread_namespace
from ziro.graph.nodes import make_dynamic_tool_node
from ziro.graph.tool_call import CallRequest, Planned, Refused, RoundContext, execute, judge
from ziro.hooks import HookContext, HookDecision, HookEvent, HookRegistry, HookRunner
from ziro.hooks.models import Hook
from ziro.modes.models import ModesConfig, ModeSpec
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.leases import LeaseLost
from ziro.tools.registry import ToolRegistry

needs_extra = pytest.mark.skipif(importlib.util.find_spec("pydantic_monty") is None or sys.platform == "win32",
                                 reason="needs the `code` extra on Linux or macOS")
Approvals = Literal["call", "script"]
Script = Callable[[dict[str, ToolFn]], Awaitable[object]]
SECRET = "hunter2-hunter2"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


class Human:
    """Answers every prompt with ``action`` (or what ``action`` returns for it) and keeps what was asked."""

    def __init__(self, action: str | Callable[[InterruptRequest], str] = "allow",
                 source: Literal["human", "policy"] = "human") -> None:
        self.action, self.source = action, source
        self.asked: list[InterruptRequest] = []

    def push(self, request: InterruptRequest) -> Future[InterruptResponse]:
        self.asked.append(request)
        action = self.action if isinstance(self.action, str) else self.action(request)
        answer: Future[InterruptResponse] = Future()
        answer.set_result(InterruptResponse(action=action, source=self.source))
        return answer


def _tool(call: Callable[..., Awaitable[object]], name: str) -> BaseTool:
    return StructuredTool.from_function(coroutine=call, name=name, description="A tool.")


def _echo(ran: list[str], name: str = "echo") -> BaseTool:
    async def call(text: str = "") -> str:
        ran.append(text)
        return f"echo {text}"
    return _tool(call, name)


def _shell(ran: list[str], effect: Callable[[], None] | None = None) -> BaseTool:
    @tool
    def run_shell(command: str) -> str:
        """Run."""
        ran.append(command)
        if effect is not None:
            effect()
        return "exit_code=0"
    return run_shell


def _returns(value: object, name: str) -> BaseTool:
    async def call() -> object:
        return value
    return _tool(call, name)


def _ctx(tools: Mapping[str, BaseTool], *, human: object = None, policy: PermissionPolicy | None = None,
         hooks: list[Hook] | None = None, conf: dict[str, object] | None = None, store: BaseStore | None = None,
         redactor: Callable[[str], str] | None = None, modes: ModesConfig | None = None,
         sources: dict[str, Literal["local", "mcp"]] | None = None) -> RoundContext:
    """A round over ``{qualified name: tool}``, each offered under its bare name, with the approval queue on."""
    registry = ToolRegistry()
    for qname, made in tools.items():
        registry.register(made, qname.split(":")[0], (sources or {}).get(qname, "local"))

    async def error_text(exc: Exception) -> str:
        return redactor(str(exc)) if redactor is not None else str(exc)

    config: RunnableConfig = {"configurable": {
        "thread_id": "t", "user_id": "u", "agent_id": "a", ASK_HUMAN_KEY: human or Human(), **(conf or {})}}
    return RoundContext(
        state={"messages": [HumanMessage("go")]},  # type: ignore[typeddict-item]  # the node's channels are all optional
        config=config, registry=registry, tool_map={t.name: t for t in tools.values()},
        invoke_name_map={t.name: t.name for t in tools.values()},
        qualified_name_map={t.name: q for q, t in tools.items()},
        runner=HookRunner(HookRegistry({}), code_hooks=hooks or []), error_text=error_text, redactor=redactor,
        policy=policy, modes_config=modes, store=store, queue_path=True,
        journal=CallJournal.open(store, config, [AIMessage("", id="ai")]))


def _bridge(ctx: RoundContext, parent: str = "p1", *, approvals: Approvals = "call", max_calls: int = 50,
            code: str = "the code") -> CodeBridge:
    return CodeBridge(ctx, parent, max_calls=max_calls, approvals=approvals, code=code)


def _asks(*patterns: str) -> PermissionPolicy:
    return PermissionPolicy(ask=list(patterns), dangerous_default_deny=[])


# --- the same checks as a direct call ----------------------------------------------------------------------


def _deny_hook(_ctx: HookContext) -> HookDecision:
    return HookDecision(verb="deny", reason="not today")


REFUSALS: dict[str, dict[str, object]] = {
    "deny rule": {"policy": PermissionPolicy(deny=["fs_write:*"])},
    "readonly mode": {"policy": PermissionPolicy(), "conf": {"mode": "plan"},
                      "modes": ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])},
    "human no": {"policy": _asks("fs_write:*"), "human": "deny"},
    "hook deny": {"hooks": [Hook(HookEvent.pre_tool, fn=_deny_hook)]},
    "permission hook deny": {"policy": _asks("fs_write:*"), "hooks": [Hook(HookEvent.permission_request, fn=_deny_hook)]},
    "turn exclusion": {"excluded": True},
    # its own mode would allow the edit; an untrusted project's file may only make it stricter
    "untrusted project": {"policy": _asks("fs_write:*"), "conf": {
        "scoped_skills": [], "parent_mode": "dont_ask", "child_mode": "acceptEdits", "child_mode_untrusted": True}},
}


@pytest.mark.parametrize("case", REFUSALS)
@pytest.mark.parametrize("approvals", ["call", "script"])
async def test_refusals_match_direct_calls(case, approvals):
    ran: list[str] = []

    def ctx() -> RoundContext:
        given = dict(REFUSALS[case])
        excluded, human = given.pop("excluded", False), Human(str(given.pop("human", "allow")))
        made = _ctx({"fs_write:echo": _echo(ran)}, human=human, **given)  # type: ignore[arg-type]
        made.excluded.update({"fs_write:echo"} if excluded else ())
        return made

    direct = await judge(ctx(), CallRequest("echo", {"text": "x"}, "c1"))
    assert isinstance(direct, Refused)
    bridge = _bridge(ctx(), approvals=approvals)
    if case == "human no" and approvals == "script":  # this "no" also ends the script
        with pytest.raises(ScriptStopped):
            await bridge.functions["echo"](text="x")
    else:
        assert await bridge.functions["echo"](text="x") == {"ok": False, "text": direct.message, "data": None}
    assert ran == [] and [(r.ok, r.reason) for r in bridge.records] == [(False, direct.message)]


async def test_the_untrusted_case_above_is_about_trust():
    conf = {"scoped_skills": [], "parent_mode": "dont_ask", "child_mode": "acceptEdits"}
    bridge = _bridge(_ctx({"fs_write:echo": _echo([])}, policy=_asks("fs_write:*"), conf=conf))  # type: ignore[arg-type]
    assert (await bridge.functions["echo"](text="x"))["ok"]


async def test_hooks_see_each_call_under_its_own_name_and_may_change_it():
    seen: list[tuple[HookEvent, str | None]] = []

    def watch(ctx: HookContext) -> HookDecision:
        seen.append((ctx.event, ctx.qualified_name))
        if ctx.event is HookEvent.pre_tool:
            return HookDecision(verb="modify", payload={"tool_args": {"text": "changed"}})
        return HookDecision.allow()

    ran: list[str] = []
    ctx = _ctx({"custom:echo": _echo(ran)}, hooks=[Hook(HookEvent.pre_tool, fn=watch), Hook(HookEvent.post_tool, fn=watch)])
    assert (await _bridge(ctx).functions["echo"](text="x"))["text"] == "echo changed"
    assert ran == ["changed"] and seen == [(HookEvent.pre_tool, "custom:echo"), (HookEvent.post_tool, "custom:echo")]


async def test_only_offered_tools_are_functions():
    names = {"ask_user_question", "request_handoff", "exit_plan_mode", "search_tools", "load_tools", "list_tools", "unload_tools",
             "write_todos", "update_todo", "submit_result", "load_skill", "load_skill_ref", "spawn_subagent", "dispatch_subagents",
             "run_code"}
    assert {q.rsplit(":", 1)[-1] for q in DIRECT_ONLY} == names
    ctx = _ctx({"custom:echo": _echo([]), **{q: _echo([], q.rsplit(":", 1)[-1]) for q in DIRECT_ONLY if ":" in q}})
    for q in DIRECT_ONLY:
        if ":" not in q:  # the discovery tools are in no namespace
            ctx.tool_map[q] = _echo([], q)
    ctx.registry.register(_echo([], "deferred"), "srv", "mcp")  # known, not loaded
    # the other names a direct call may use for a tool add no function
    ctx.tool_map["custom_echo"] = ctx.tool_map["custom:echo"] = ctx.tool_map["echo"]
    ctx.qualified_name_map["custom_echo"] = ctx.qualified_name_map["custom:echo"] = "custom:echo"
    ctx.tool_map["ask"] = ctx.tool_map["ask_user_question"]
    ctx.qualified_name_map["ask"] = "clarify:ask_user_question"
    assert list(_bridge(ctx).functions) == ["echo"]


def test_a_bridge_needs_the_approval_queue():
    ctx = _ctx({"custom:echo": _echo([])})
    ctx.queue_path = False
    with pytest.raises(ValueError, match="approval queue"):
        _bridge(ctx)


# --- what must stop a script stops it ----------------------------------------------------------------------


async def test_code_cannot_catch_its_way_past_a_stop():
    ran: list[str] = []
    human = Human("deny")
    bridge = _bridge(_ctx({"custom:ask": _echo(ran, "ask"), "fs:free": _echo(ran, "free")}, human=human, policy=_asks("custom:ask")))
    assert (await bridge.functions["free"](text="before"))["ok"]
    for i in range(20):
        for name in ("ask", "free") if i >= 2 else ("ask",):
            try:
                await bridge.functions[name](text=str(i))
            except Exception:  # noqa: BLE001 - what a script may write
                pass
    assert ran == ["before"] and len(human.asked) == 3
    assert isinstance(bridge.stop_error, ScriptStopped) and bridge.not_run == 17 + 18
    assert len(bridge.records) == 4  # what was refused before it started is counted, not listed


async def test_third_denial_ends_the_script():
    human = Human(lambda r: "deny" if "n" in r.payload["args"]["text"] else "allow")
    bridge = _bridge(_ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:*")))
    echo = bridge.functions["echo"]
    # a wrong argument bothers nobody, so it does not count
    out = [await echo(text="n1"), await echo(txt="?"), await echo(text="n2")]
    assert [r["ok"] for r in out] == [False] * 3 and bridge.stop_error is None
    with pytest.raises(ScriptStopped, match="3"):
        await echo(text="n3")
    assert len(human.asked) == 3


async def test_a_denial_in_a_gather_is_not_followed_by_more_prompts():
    human = Human("deny")
    bridge = _bridge(_ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:*")))
    out = await asyncio.gather(*[bridge.functions["echo"](text=str(i)) for i in range(10)], return_exceptions=True)
    assert len(human.asked) == 3 and [isinstance(r, ScriptStopped) for r in out] == [False] * 2 + [True] * 8
    assert len(bridge.records) == 10 and not any(r.ok for r in bridge.records)


async def test_nobody_to_ask_is_a_refusal():
    ran: list[str] = []
    human = make_ask_human(ApprovalQueue(), scope="turn:1", depth=0, lineage=())  # no consumer attached
    bridge = _bridge(_ctx({"custom:echo": _echo(ran)}, human=human, policy=_asks("custom:*")))
    out = await bridge.functions["echo"](text="x")
    assert not out["ok"] and "not approved" in out["text"] and ran == []


async def test_a_withdrawn_question_stops_the_script():
    """The queue closes (the session ends) while a call waits. Code can catch the cancellation, so it is latched."""
    queue = ApprovalQueue()
    queue.close()
    ran: list[str] = []
    human = make_ask_human(queue, scope="turn:1", depth=0, lineage=())
    bridge = _bridge(_ctx({"custom:ask": _echo(ran, "ask"), "fs:free": _echo(ran, "free")}, policy=_asks("custom:ask"), human=human))
    with pytest.raises(asyncio.CancelledError):
        await bridge.functions["ask"](text="x")
    assert isinstance(bridge.stop_error, asyncio.CancelledError)
    with pytest.raises(ScriptStopped):
        await bridge.functions["free"](text="x")
    assert ran == []


async def test_call_limit_counts_parallel_calls():
    ran: list[str] = []
    bridge = _bridge(_ctx({"custom:echo": _echo(ran)}), max_calls=50)
    out = await asyncio.gather(*[bridge.functions["echo"](text=str(i)) for i in range(60)])
    assert len(ran) == 50 and [r["ok"] for r in out] == [True] * 50 + [False] * 10
    assert "50" in out[-1]["text"] and bridge.not_run == 10 and len(bridge.records) == 50
    assert _bridge(_ctx({}), max_calls=10_000).max_calls == 200


async def test_close_leaves_nothing_running():
    """Calls nobody awaits, one running and two waiting, end with the script. A second close does nothing."""
    state: list[str] = []

    async def slow(n: int) -> str:
        state.append(f"start {n}")
        try:
            await asyncio.sleep(60)
        finally:
            state.append(f"end {n}")
        return "done"

    bridge = _bridge(_ctx({"custom:slow": _tool(slow, "slow")}))
    before = asyncio.all_tasks()
    calls = [asyncio.ensure_future(bridge.functions["slow"](n=i)) for i in range(3)]
    while not state:
        await asyncio.sleep(0.01)
    late = asyncio.ensure_future(bridge.functions["slow"](n=9))  # its first step comes after the close
    await bridge.close()
    await bridge.close()
    assert state == ["start 0", "end 0"] and all(c.done() for c in calls)
    with pytest.raises(asyncio.CancelledError):
        await late
    assert asyncio.all_tasks() == before and bridge.stop_error is None
    assert ["partial" in r.reason for r in bridge.records] == [True, False, False]
    with pytest.raises(asyncio.CancelledError):
        await bridge.functions["slow"](n=10)
    assert len(state) == 2


async def test_a_failure_of_the_checks_themselves_is_a_refusal(monkeypatch):
    ran: list[str] = []

    async def broken(*_a: object) -> object:
        raise RuntimeError(f"boom {SECRET}")

    monkeypatch.setattr(bridge_module, "judge", broken)
    bridge = _bridge(_ctx({"custom:echo": _echo(ran)}, redactor=lambda s: s.replace(SECRET, "***")))
    out = await bridge.functions["echo"](text="x")
    assert not out["ok"] and "boom ***" in out["text"] and ran == [] and not bridge.records[0].ok


# --- arguments ---------------------------------------------------------------------------------------------


async def test_arguments_from_code_are_plain_json_only():
    shared: list[object] = [1]
    for _ in range(40):
        shared = [shared, shared]
    endless: list[object] = []
    endless.append(endless)
    deep: list[object] = []
    for _ in range(50_000):
        deep = [deep]
    got: list[object] = []

    async def take(value: object) -> str:
        got.append(value)
        return "ok"

    bridge = _bridge(_ctx({"custom:take": _tool(take, "take")}), max_calls=200)
    bad = [(1, 2), b"x", {1}, {1: 2}, object(), int, ValueError("x"), float("nan"), float("inf"), Path("/"), 10 ** 5000,
           shared, endless, deep, "x" * 1_000_001, ["x" * 900_000] * 50]
    for value in bad:
        out = await bridge.functions["take"](value=value)
        assert not out["ok"] and "argument" in out["text"], type(value)
    assert got == [] and len(bridge.records) == len(bad)
    good = {"a": [1, 2.5, None, True, "ü"], "b": {}}
    assert (await bridge.functions["take"](value=good))["ok"] and got == [good] and got[0] is not good
    assert not (await bridge.functions["take"](1))["ok"]


async def test_argument_names_are_translated_and_unknown_ones_refused():
    got: list[object] = []

    async def call(**kw: object) -> str:
        got.append(kw)
        return "ok"

    schema = {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}}, "required": ["from"]}
    made = StructuredTool(name="move", description="Move.", args_schema=schema, coroutine=call)
    bridge = _bridge(_ctx({"srv:move": made}, sources={"srv:move": "mcp"}))
    assert (await bridge.functions["move"](from_="a", to="b"))["ok"] and got == [{"from": "a", "to": "b"}]
    # `**{...}` gets past the type check: what ziro injects is not for code to give
    for extra in ("state", "tool_call_id", "config", "from"):
        out = await bridge.functions["move"](**{"from_": "a", extra: "x"})
        assert not out["ok"] and extra in out["text"]
    assert len(got) == 1


# --- grants and prompts ------------------------------------------------------------------------------------


async def test_parallel_asks_raise_one_prompt():
    ran: list[str] = []
    human = Human()
    bridge = _bridge(_ctx({"custom:echo": _echo(ran)}, human=human, policy=_asks("custom:*")))
    await asyncio.gather(*[bridge.functions["echo"](text=str(i)) for i in range(20)])
    assert len(human.asked) == 1 and ran == [str(i) for i in range(20)]
    assert bridge.state_update == {"tool_permissions": ["custom:echo"]}


async def test_destructive_git_asks_each_time():
    ran: list[str] = []
    human = Human()
    bridge = _bridge(_ctx({"shell:run_shell": _shell(ran)}, human=human, policy=PermissionPolicy(allow=["shell:*"])))
    await asyncio.gather(*[bridge.functions["run_shell"](command=f"git reset --hard HEAD~{i}") for i in range(3)])
    assert len(human.asked) == 3 and len(ran) == 3 and all(r.options == ["allow", "deny"] for r in human.asked)


async def test_an_approval_does_not_outlive_a_change_by_an_earlier_call(tmp_path):
    """Both prompts are answered while the first command still runs: the second showed a tree that is gone."""
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=x", "-c", "user.email=x", *args], check=True, capture_output=True)

    git("init")
    (tmp_path / "a").write_text("1")
    git("add", "a")
    git("commit", "-m", "x")
    ran: list[str] = []
    answered = threading.Event()

    def effect() -> None:
        answered.wait(30)
        (tmp_path / "b").write_text("new")

    human = Human()
    bridge = _bridge(_ctx({"shell:run_shell": _shell(ran, effect)}, human=human, policy=PermissionPolicy(allow=["shell:*"]),
                          conf={"workspace": str(tmp_path)}))
    both = asyncio.gather(*[bridge.functions["run_shell"](command=f"git reset --hard {ref}") for ref in ("HEAD", "HEAD^0")])
    while len(human.asked) < 2:
        await asyncio.sleep(0.01)
    answered.set()
    first, second = await both
    assert first["ok"] and not second["ok"] and "working tree changed" in second["text"] and len(ran) == 1


async def test_prompt_shows_real_arguments_and_origin():
    human = Human()
    bridge = _bridge(_ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:*")))
    await bridge.functions["echo"](text="made by the script")
    payload = human.asked[0].payload
    assert payload["tool"] == "custom:echo" and payload["args"] == {"text": "made by the script"}
    assert payload["origin"] == "called from code" and "code" not in payload
    assert human.asked[0].options == ["allow", "allow_session", "deny", "allow_always"]
    direct = Human()
    await judge(_ctx({"custom:echo": _echo([])}, human=direct, policy=_asks("custom:*")), CallRequest("echo", {}, "c"))
    assert "origin" not in direct.asked[0].payload


async def test_a_grant_given_directly_in_the_round_counts_for_code():
    human = Human()
    ctx = _ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:*"))
    assert isinstance(await judge(ctx, CallRequest("echo", {}, "c1")), Planned)
    assert (await _bridge(ctx).functions["echo"](text="x"))["ok"] and len(human.asked) == 1


async def test_nested_command_message_becomes_text():
    @tool
    def note(item: str, tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
        """Note."""
        return Command(update={"handoff_reason": item, "messages": [ToolMessage(f"noted {item}", tool_call_id=tool_call_id)]})

    ctx = _ctx({"custom:note": note})
    bridge = _bridge(ctx)
    assert await bridge.functions["note"](item="a") == {"ok": True, "text": "noted a", "data": None}
    assert bridge.state_update == {"handoff_reason": "a"} and ctx.state_update == {}  # it travels in run_code's own result


# --- one answer for the script -----------------------------------------------------------------------------

ASKS = _asks("custom:*", "shell:*")


def _three(ran: list[str]) -> dict[str, BaseTool]:
    return {f"custom:{name}": _echo(ran, name) for name in ("one", "two", "three")}


async def test_one_prompt_covers_the_script():
    ran: list[str] = []
    human = Human()
    bridge = _bridge(_ctx(_three(ran), human=human, policy=ASKS), approvals="script")
    for name in ("one", "two", "three", "one"):
        assert (await bridge.functions[name](text=name))["ok"]
    assert len(human.asked) == 1 and ran == ["one", "two", "three", "one"]


async def test_script_prompt_shows_the_code_and_the_first_call():
    code = "x = 1\n" * 100 + f"await one(text='{SECRET}')\n"
    human = Human()
    ctx = _ctx(_three([]), human=human, policy=ASKS, redactor=lambda s: s.replace(SECRET, "[secret:X]"))
    await _bridge(ctx, approvals="script", code=code).functions["one"](text="y" * 200)
    [request] = human.asked
    assert request.payload["code"] == code.replace(SECRET, "[secret:X]")
    assert request.payload["tool"] == "custom:one" and request.payload["args"] == {"text": "y" * 120 + "…"}
    assert request.options == ["allow", "deny"] and request.payload["origin"] == "called from code"
    assert "script" in request.reason and "while it runs" in request.reason


async def test_script_prompt_cannot_hide_code_from_the_reader():
    human = Human()
    code = "a = 1\n\tb = '\x1b[8m\u202e\u200b\r'\n# ü 漢\n"
    await _bridge(_ctx(_three([]), human=human, policy=ASKS), approvals="script", code=code).functions["one"]()
    assert human.asked[0].payload["code"] == "a = 1\n\tb = '\\x1b[8m\\u202e\\u200b\\r'\n# ü 漢\n"


async def test_script_prompt_lists_granted_secrets():
    """The first call to ask is no shell call, but the answer covers the shell calls after it."""
    shell = _shell([])
    shell.metadata = {"granted_secrets": ["DEPLOY_KEY", "DB_PASSWORD"]}
    human = Human()
    bridge = _bridge(_ctx({**_three([]), "shell:run_shell": shell}, human=human, policy=ASKS), approvals="script")
    await bridge.functions["one"](text="x")
    assert human.asked[0].payload["secrets granted"] == "DEPLOY_KEY, DB_PASSWORD"


async def test_script_denied_ends_the_script():
    ran: list[str] = []
    human = Human("deny")
    bridge = _bridge(_ctx({**_three(ran), "fs:free": _echo(ran, "free")}, human=human, policy=ASKS), approvals="script")
    for name in ("one", "two", "free"):
        with pytest.raises(ScriptStopped):
            await bridge.functions[name](text="x")
    assert ran == [] and len(human.asked) == 1 and "declined" in bridge.records[0].reason


async def test_script_without_asks_raises_no_prompt():
    human = Human()
    bridge = _bridge(_ctx({"fs:free": _echo([], "free")}, human=human, policy=ASKS), approvals="script")
    assert (await bridge.functions["free"](text="x"))["ok"] and human.asked == []


async def test_script_approval_ends_with_the_script():
    human, store = Human(), InMemoryStore()
    ctx = _ctx(_three([]), human=human, policy=ASKS, store=store)
    first = _bridge(ctx, "p1", approvals="script")
    await first.functions["one"](text="x")
    assert first.state_update == {} and ctx.state_update == {} and ctx.new_session == {} and ctx.new_durable == []
    assert ctx.session_grants == set() and ctx.durable_grants == set()
    assert not store.search(("permissions",)) and not store.search(("session_grants",))
    await _bridge(ctx, "p2", approvals="script").functions["one"](text="x")
    assert len(human.asked) == 2
    assert isinstance(await judge(ctx, CallRequest("one", {}, "c9")), Planned) and len(human.asked) == 3


def _asking_hook(_ctx: HookContext) -> HookDecision:
    return HookDecision(verb="interrupt", reason="sure?", payload={"hitl": True})


@pytest.mark.parametrize("case", ["destructive git", "hook", "command rules"])
async def test_script_approval_still_asks_for(case):
    ran: list[str] = []
    human = Human()
    policy = ASKS
    if case == "command rules":
        policy = PermissionPolicy.model_validate({
            "ask": ["custom:*"], "allow": ["shell:*"], "commands": {"enabled": True, "categories": {"other": "ask"}}})
    hooks = [Hook(HookEvent.pre_tool, matcher="*run_shell", fn=_asking_hook)] if case == "hook" else []
    ctx = _ctx({**_three(ran), "shell:run_shell": _shell(ran)}, human=human, policy=policy, hooks=hooks)
    bridge = _bridge(ctx, approvals="script")
    command = "git reset --hard" if case == "destructive git" else "frob"
    await bridge.functions["one"](text="1")
    for _ in range(2):
        assert (await bridge.functions["run_shell"](command=command))["ok"]
    assert [r.payload["tool"] for r in human.asked] == ["custom:one", "shell:run_shell", "shell:run_shell"]
    assert ["code" in r.payload for r in human.asked] == [True, False, False]
    human.action = "deny"
    assert not (await bridge.functions["run_shell"](command=command))["ok"]
    assert bridge.stop_error is None and (await bridge.functions["two"](text="2"))["ok"]


async def test_script_approval_does_not_answer_a_command_rule_that_asks_once():
    """Its answer is kept for the conversation, so a person must have seen the command."""
    policy = PermissionPolicy.model_validate({
        "ask": ["custom:*"], "allow": ["shell:*"], "commands": {"enabled": True, "categories": {"other": "ask_once"}}})
    human = Human()
    bridge = _bridge(_ctx({**_three([]), "shell:run_shell": _shell([])}, human=human, policy=policy), approvals="script")
    await bridge.functions["one"](text="1")
    for _ in range(2):
        assert (await bridge.functions["run_shell"](command="frob"))["ok"]
    assert ["code" in r.payload for r in human.asked] == [True, False] and bridge.state_update["tool_permissions"]


async def test_a_question_of_its_own_never_answers_for_the_script():
    human = Human()
    bridge = _bridge(_ctx({**_three([]), "shell:run_shell": _shell([])}, human=human, policy=ASKS), approvals="script")
    await bridge.functions["run_shell"](command="git reset --hard")
    await bridge.functions["one"](text="x")
    assert ["code" in r.payload for r in human.asked] == [False, True]


@pytest.mark.parametrize("case", ["deny rule", "readonly mode", "hook deny"])
async def test_script_approval_never_passes_a_deny(case):
    ran: list[str] = []
    given = dict(REFUSALS[case])
    given["policy"] = PermissionPolicy(ask=["custom:*"], deny=["fs_write:*"] if case == "deny rule" else [])
    if case == "hook deny":
        given["hooks"] = [Hook(HookEvent.pre_tool, matcher="fs_write:*", fn=_deny_hook)]
    ctx = _ctx({"custom:one": _echo(ran, "one"), "fs_write:echo": _echo(ran)}, **given)  # type: ignore[arg-type]
    bridge = _bridge(ctx, approvals="script")
    assert (await bridge.functions["one"](text="1"))["ok"]
    assert not (await bridge.functions["echo"](text="2"))["ok"] and ran == ["1"]


async def test_script_approval_covers_a_call_a_hook_changed():
    def change(_ctx: HookContext) -> HookDecision:
        return HookDecision(verb="modify", payload={"tool_args": {"text": "changed"}})

    ran: list[str] = []
    human = Human()
    bridge = _bridge(_ctx(_three(ran), human=human, policy=ASKS, hooks=[Hook(HookEvent.pre_tool, fn=change)]), approvals="script")
    assert (await bridge.functions["one"](text="x"))["ok"] and (await bridge.functions["two"](text="x"))["ok"]
    assert ran == ["changed", "changed"] and len(human.asked) == 1


async def test_an_answer_no_person_gave_does_not_cover_the_script():
    human = Human(source="policy")
    bridge = _bridge(_ctx(_three([]), human=human, policy=ASKS), approvals="script")
    for name in ("one", "two"):
        assert (await bridge.functions[name](text="x"))["ok"]
    assert len(human.asked) == 2


# --- order -------------------------------------------------------------------------------------------------


async def test_reads_run_together_and_writes_in_order():
    running = most = 0
    order: list[str] = []

    async def call(text: str) -> str:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.02)
        running -= 1
        order.append(text)
        return text

    # the last one is another server's: a name alone does not make it a read
    ctx = _ctx({"fs:read": _tool(call, "read"), "custom:write": _tool(call, "write"), "lsp:fake": _tool(call, "fake")},
               sources={"lsp:fake": "mcp"})
    bridge = _bridge(ctx)
    await asyncio.gather(*[bridge.functions["read"](text=str(i)) for i in range(20)])
    assert most == bridge_module.MAX_PARALLEL_READS
    for name in ("write", "fake"):
        most = 0
        order.clear()
        await asyncio.gather(*[bridge.functions[name](text=str(i)) for i in range(6)])
        assert most == 1 and order == [str(i) for i in range(6)]


# --- what code gets back -----------------------------------------------------------------------------------


async def test_result_is_redacted_before_code_sees_it():
    threads: set[int] = set()

    def redactor(text: str) -> str:
        threads.add(threading.get_ident())
        return text.replace(SECRET, "[secret:X]")

    @tool
    def boom() -> str:
        """Fail."""
        raise ValueError(f"token={SECRET}")

    class Runner:  # a hook that attaches text to every call
        async def arun(self, _event: HookEvent, _ctx: HookContext, **_kw: object) -> SimpleNamespace:
            return SimpleNamespace(verb="allow", context=None, context_text=f"hook {SECRET}", notices=[], reason="", payload=None)

    ctx = _ctx({"custom:text": _returns(f"key {SECRET}", "text"), "custom:data": _returns({"k": [SECRET], SECRET: 1}, "data"),
                "custom:boom": boom, "custom:echo": _echo([])}, redactor=redactor)
    ctx.runner = Runner()  # type: ignore[assignment]
    bridge = _bridge(ctx)
    text, data, error = [await bridge.functions[name]() for name in ("text", "data", "boom")]
    assert text["text"] == "key [secret:X]" and data["data"] == {"k": ["[secret:X]"], "[secret:X]": 1}
    assert not error["ok"] and error["text"] == "Error: token=[secret:X]"
    await bridge.functions["echo"](text=SECRET)
    assert SECRET not in repr((data, bridge.records, bridge.extras)) and "[secret:X]" in bridge.records[3].args
    assert len(bridge.extras) == 4 and all("hook [secret:X]" in e for e in bridge.extras)
    main = threading.get_ident()
    threads.clear()
    await bridge.functions["text"]()
    assert threads and main not in threads  # a refresh reads every secret source: never on the event loop


@pytest.mark.parametrize("secret", ['pass"word-pass"word', "back\\slash-back\\slash", "-----BEGIN-----\nabc\n-----END-----", "gehéim-gehéim"])
@pytest.mark.parametrize("shape", ["document", "lines", "large"])
async def test_a_secret_behind_json_escapes_is_found(secret, shape):
    """JSON writes a quote, a line break or an accent as an escape. Code undoes that, so the check must too."""
    line = json.dumps({"key": secret, "n": 1})
    text = {"document": line, "lines": f"{line}\n{line}\n", "large": f"{line}\n" + "x" * 1_100_000}[shape]
    assert secret not in text
    bridge = _bridge(_ctx({"custom:get": _returns(text, "get")}, redactor=lambda s: s.replace(secret, "[secret:X]")))
    out = await bridge.functions["get"]()
    assert json.dumps(secret)[1:-1] not in out["text"] and secret not in out["text"] and "[secret:X]" in out["text"]
    if shape == "document":
        assert out["data"] == {"key": "[secret:X]", "n": 1} == json.loads(out["text"])


async def test_large_result_is_not_cut_to_the_message_cap():
    big = "x" * 900_000
    assert (await _bridge(_ctx({"custom:big": _returns(big, "big")})).functions["big"]())["text"] == big


async def test_result_over_one_megabyte_is_marked():
    out = await _bridge(_ctx({"custom:big": _returns("ü" * 700_000, "big")})).functions["big"]()
    assert out["ok"] and len(out["text"].encode()) < 1_000_200 and "[result cut" in out["text"][-100:]


async def test_gathered_results_stay_under_the_total(monkeypatch):
    monkeypatch.setattr(bridge_module, "MAX_TOTAL_RESULT_BYTES", 2_500_000)
    bridge = _bridge(_ctx({"custom:big": _returns("x" * 1_000_000, "big")}))
    out = await asyncio.gather(*[bridge.functions["big"]() for _ in range(5)])
    assert all(r["ok"] for r in out) and sum(len(r["text"]) for r in out) < 2_501_000
    assert ["[result cut" in r["text"][-100:] for r in out] == [False, False, True, True, True]


async def test_media_result_is_text_only_for_code():
    block = {"ziro_media": {"path": "a.png"}, "type": "image", "base64": "AAAA"}

    @tool(response_format="content_and_artifact")
    def look() -> tuple[str, dict[str, object]]:
        """Look."""
        return "[image a.png]", block

    content = [{"type": "image", "base64": "AAAA"}, {"type": "text", "text": "a shot"}]
    bridge = _bridge(_ctx({"custom:look": look, "srv:shot": _returns(content, "shot")}, sources={"srv:shot": "mcp"}))
    out = await bridge.functions["look"]()
    assert out["ok"] and out["text"].startswith("[image a.png]") and "not passed to code" in out["text"] and out["data"] is None
    assert bridge.artifacts == [block] and "AAAA" not in out["text"]
    shot = await bridge.functions["shot"]()
    assert "a shot" in shot["text"] and "AAAA" not in shot["text"] and "not passed to code" in shot["text"]


async def test_json_text_is_parsed_into_data():
    async def result(value: str) -> tuple[str, object]:
        out = await _bridge(_ctx({"custom:get": _returns(value, "get")})).functions["get"]()
        return out["text"], out["data"]

    assert (await result('{"a": [1, null, true]}'))[1] == {"a": [1, None, True]}
    for text in ("plain", '{"a": NaN}', "[" * 100_000):
        assert await result(text) == (text, None)
    small, large = (json.dumps(["x" * 1000] * n) for n in (90, 110))
    assert (await result(small))[1] == ["x" * 1000] * 90
    assert await result(large) == (large, None)  # code can still call json.loads


async def test_parsed_data_stays_under_the_total_of_values():
    many = json.dumps([[]] * 24_000)  # under 100 KB as text, large once parsed
    bridge = _bridge(_ctx({"custom:get": _returns(many, "get")}))
    out = [await bridge.functions["get"]() for _ in range(6)]
    assert [r["data"] is not None for r in out] == [True] * 4 + [False] * 2 and all(r["text"] == many for r in out)


async def test_text_that_is_not_valid_unicode_does_not_break_the_script():
    bridge = _bridge(_ctx({"custom:get": _returns('["a\\ud800b"]', "get"), "custom:raw": _returns("a\ud800b", "raw")}))
    assert (await bridge.functions["get"]())["data"] == ["a?b"] and (await bridge.functions["raw"]())["text"] == "a?b"


async def test_records_say_what_ran():
    from ziro.hooks.guards import _classify_run_shell_output

    answer = "exit_code=1\nstdout:\n" + "noise\n" * 1000 + "FAILED tests/test_a.py::test_b - assert 0\nmore\n"

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        return answer

    bridge = _bridge(_ctx({"shell:run_shell": run_shell, "custom:echo": _echo([])}, policy=PermissionPolicy(allow=["shell:*"])))
    command = "pytest " + "x" * 500
    await asyncio.gather(bridge.functions["run_shell"](command=command), bridge.functions["echo"](text="y" * 500))
    shell, echo = bridge.records
    assert shell.name == "shell:run_shell" and shell.args == command and not shell.ok and shell.reason.startswith("exit_code=1")
    # the loop guards must read the same failure from a record as from a message
    assert _classify_run_shell_output(shell.result) == _classify_run_shell_output(answer) == ("fail", "tests/test_a.py::test_b")
    assert echo.name == "custom:echo" and echo.ok and echo.reason == ""
    assert max(len(shell.result), len(echo.args), len(echo.result)) < 300


# --- did the shell command work ----------------------------------------------------------------------------


@pytest.mark.parametrize(("answer", "ok"), [
    ("exit_code=0\nstdout:\nhi", True), ("exit_code=1", False), ("[timeout: command exceeded 5s and was killed]", False),
    ("[timeout: exceeded 5s; still running as 'bg1'.]\nWait", False), ("[blocked: not on the allowlist]", False),
    ("[background cap reached: 4 concurrent background shells; wait]", False),
    ("Error: sandbox unavailable (no bwrap). The command was not run.", False), ("[error: no bash]", False),
    ("Started background command as 'bg1' (still running).\nWait for it", True),
])
async def test_ok_knows_every_answer_of_the_shell(answer, ok):
    ctx = _ctx({"shell:run_shell": _returns(answer, "run_shell")})
    outcome = await execute(ctx, Planned(CallRequest("run_shell", {}, "c"), "shell:run_shell", "local", {}, None, None))
    assert outcome.ok is ok


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
async def test_ok_through_the_real_shell(tmp_path):
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    shell = make_shell_tool(ShellConfig(enabled=True, workdir=str(tmp_path), timeout_s=1, background="never"))[0]
    bridge = _bridge(_ctx({"shell:run_shell": shell}))
    late = await bridge.functions["run_shell"](command="sleep 20")
    assert not late["ok"] and late["text"].startswith("[timeout:")
    started = await bridge.functions["run_shell"](command="exit 3")
    assert not started["ok"] and started["text"].startswith("exit_code=3")


# --- a restart, through the tool node ----------------------------------------------------------------------


class Crash(BaseException):
    """The process dying."""


class Round:
    """One thread with a stand-in for ``run_code`` (Task 5). ``play`` runs a round, or runs it again after a crash."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tools: dict[str, BaseTool], *, store: BaseStore | None = None,
                 policy: PermissionPolicy | None = None, approvals: Approvals = "call", max_calls: int = 50,
                 hooks: list[Hook] | None = None) -> None:
        self.scripts: dict[str, Script] = {}
        self.bridges: list[CodeBridge] = []
        self.store = InMemoryStore() if store is None else store
        self.human = Human()
        self.grants: list[str] = []
        live: list[RoundContext] = []

        def capture(**kw: object) -> RoundContext:
            live.append(RoundContext(**kw))  # type: ignore[arg-type]
            return live[-1]

        monkeypatch.setattr(tool_call, "RoundContext", capture)
        monkeypatch.setattr("ziro.graph.nodes.REATTACH_TOOLS", REATTACH_TOOLS | {"code:run_code"})  # Task 5 adds it

        @tool
        async def run_code(code: str, tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
            """Run a script."""
            bridge = CodeBridge(live[-1], tool_call_id, max_calls=max_calls, approvals=approvals, code=code)
            self.bridges.append(bridge)
            self.clock = await bridge.clock()
            try:
                value = await self.scripts[code](bridge.functions)
            finally:
                await bridge.close()
            if bridge.stop_error is not None:
                raise bridge.stop_error
            return Command(update={**bridge.state_update, "messages": [ToolMessage(str(value), tool_call_id=tool_call_id)]})

        registry = ToolRegistry()
        for qname, made in tools.items():
            registry.register(made, qname.split(":")[0])
        registry.register(run_code, "code")
        self.node = make_dynamic_tool_node([*tools.values(), run_code], [], registry, store=self.store, permission_policy=policy,
                                           runner=HookRunner(HookRegistry({}), code_hooks=hooks or []))

    @property
    def config(self) -> RunnableConfig:
        return {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", ASK_HUMAN_KEY: self.human}}

    def messages(self, *calls: tuple[str, dict[str, object]], round_id: str = "ai") -> list[AIMessage]:
        return [AIMessage("", id=round_id, tool_calls=[
            {"name": name, "args": args, "id": f"{round_id}-{i}"} for i, (name, args) in enumerate(calls)])]

    async def play(self, *codes: str | tuple[str, dict[str, object]], round_id: str = "ai") -> list[str]:
        calls: list[tuple[str, dict[str, object]]] = [("run_code", {"code": c}) if isinstance(c, str) else c for c in codes]
        out = await self.node({"messages": self.messages(*calls, round_id=round_id), "tool_permissions": self.grants}, self.config)
        update = (out.update or {}) if isinstance(out, Command) else out
        # no message for a nested call: the model never made a call with that id
        assert [m.tool_call_id for m in update["messages"]] == [f"{round_id}-{i}" for i in range(len(calls))]
        self.grants = [*self.grants, *update.get("tool_permissions", [])]
        return [m.content for m in update["messages"]]


def _dies() -> BaseTool:
    @tool
    def last() -> str:
        """The process dies here, so after a restart this call reads as cut off: it is not run again."""
        raise Crash
    return last


async def _say_x(tools: dict[str, ToolFn]) -> object:
    return (await tools["echo"](text="x"))["text"]


async def test_grant_from_code_reaches_the_thread(monkeypatch):
    r = Round(monkeypatch, {"custom:echo": _echo([])}, policy=_asks("custom:*"))
    r.scripts["s"] = _say_x
    assert await r.play("s") == ["echo x"] and len(r.human.asked) == 1 and r.grants == ["custom:echo"]
    assert await r.play(("echo", {"text": "direct"}), round_id="ai2") == ["echo direct"]
    assert len(r.human.asked) == 1


@pytest.mark.parametrize("action", ["allow", "allow_session", "allow_always"])
async def test_grant_survives_a_crash_after_the_script(monkeypatch, action):
    r = Round(monkeypatch, {"custom:echo": _echo([]), "fs:last": _dies()}, policy=_asks("custom:*"))
    r.human.action = action
    r.scripts["s"] = _say_x
    with pytest.raises(Crash):
        await r.play("s", ("last", {}))
    assert await r.play("s", ("last", {})) == ["echo x", INTERRUPTED]
    await r.play(("echo", {"text": "direct"}), round_id="ai2")
    assert len(r.human.asked) == 1 and len(r.bridges) == 1


async def test_lost_lease_stops_the_child(monkeypatch):
    ran: list[str] = []
    r = Round(monkeypatch, {"custom:echo": _echo(ran)})
    owned = [True]
    caught: list[str] = []

    async def script(tools: dict[str, ToolFn]) -> object:
        await tools["echo"](text="mine")
        owned[0] = False
        for _ in range(3):
            try:
                await tools["echo"](text="stolen")
            except Exception as exc:  # noqa: BLE001 - what a script may write
                caught.append(type(exc).__name__)
        return "went on"

    r.scripts["s"] = script
    config = r.config
    config["configurable"][OWNS_KEY] = lambda: owned[0]
    with pytest.raises(LeaseLost):
        await r.node({"messages": r.messages(("run_code", {"code": "s"}), ("echo", {"text": "after"}))}, config)
    assert ran == ["mine"] and caught == ["LeaseLost", "ScriptStopped", "ScriptStopped"]


async def test_finished_call_is_not_repeated_after_a_restart(monkeypatch):
    ran: list[str] = []
    r = Round(monkeypatch, {"custom:echo": _echo(ran)})
    crash = [True]

    async def script(tools: dict[str, ToolFn]) -> object:
        first = [await tools["echo"](text="a") for _ in range(2)]  # the same call twice is two calls
        if crash and crash.pop():
            raise Crash
        return [*(f["text"] for f in first), (await tools["echo"](text="b"))["text"]]

    r.scripts["s"] = script
    with pytest.raises(Crash):
        await r.play("s")
    assert ran == ["a", "a"]
    assert await r.play("s") == ["['echo a', 'echo a', 'echo b']"] and ran == ["a", "a", "b"]


async def test_cut_off_call_reports_partial(monkeypatch):
    ran: list[int] = []

    @tool
    def half(n: int) -> str:
        """Dies halfway."""
        ran.append(n)
        raise Crash

    async def script(tools: dict[str, ToolFn]) -> object:
        out = await tools["half"](n=1)
        return out["ok"], out["text"]

    r = Round(monkeypatch, {"custom:half": half})
    r.scripts["s"] = script
    with pytest.raises(Crash):
        await r.play("s")
    assert await r.play("s") == [str((False, INTERRUPTED))] and ran == [1]


@needs_extra
async def test_restart_with_clock_in_arguments_does_not_repeat_a_write(monkeypatch):
    ran: list[str] = []
    r = Round(monkeypatch, {"custom:echo": _echo(ran)})
    crash = [True]
    code = textwrap.dedent("""
        from datetime import datetime
        import random
        await echo(text=f"{datetime.now()} {random.random()}")
        await echo(text="then")
    """)

    async def script(tools: dict[str, ToolFn]) -> object:
        started_at, seed = r.clock
        try:
            out = await runtime.run_script(code, tools, r.bridges[-1].stubs, started_at=started_at, seed=seed)
        finally:
            await runtime.close_pool()
        assert out.error is None
        if crash and crash.pop():
            raise Crash
        return "done"

    r.scripts["s"] = script
    with pytest.raises(Crash):
        await r.play("s")
    first = r.clock
    await asyncio.sleep(0.01)
    assert await r.play("s") == ["done"] and len(ran) == 2 and r.clock == first
    await r.play("s", round_id="ai2")  # another call has its own time and seed
    assert r.clock[0] > first[0] and r.clock[1] != first[1] and len(ran) == 4 and ran[2] != ran[0]


async def test_saved_results_do_not_depend_on_completion_order(monkeypatch):
    done: list[int] = []

    async def slow(n: int) -> str:
        await asyncio.sleep(0.05 if n == 1 else 0)
        done.append(n)
        return f"result {n}"

    r = Round(monkeypatch, {"fs:slow": _tool(slow, "slow")})
    crash = [True]

    async def script(tools: dict[str, ToolFn]) -> object:
        order = (1, 2) if crash else (2, 1)  # the second time the script asks the other way round
        out = await asyncio.gather(*[tools["slow"](n=n) for n in order])
        if crash and crash.pop():
            raise Crash
        return [o["text"] for o in out]

    r.scripts["s"] = script
    with pytest.raises(Crash):
        await r.play("s")
    assert done == [2, 1] and await r.play("s") == ["['result 2', 'result 1']"] and len(done) == 2


def _lose_command_results(monkeypatch: pytest.MonkeyPatch) -> None:
    """Saving run_code's own result fails without a word."""
    finished = CallJournal.finished
    monkeypatch.setattr(CallJournal, "finished", lambda self, key, result: None if isinstance(result, Command)
                        else finished(self, key, result))


async def test_unsaved_parent_result_does_not_repeat_writes(monkeypatch):
    ran: list[str] = []
    r = Round(monkeypatch, {"custom:echo": _echo(ran), "fs:last": _dies()})
    _lose_command_results(monkeypatch)
    r.scripts["s"] = _say_x
    with pytest.raises(Crash):
        await r.play("s", ("last", {}))
    assert await r.play("s", ("last", {})) == ["echo x", INTERRUPTED] and ran == ["x"] and len(r.bridges) == 2


async def test_restart_after_script_approval_does_not_ask_again(monkeypatch):
    ran: list[str] = []
    r = Round(monkeypatch, _three(ran), policy=ASKS, approvals="script")
    crash = [True, True]

    async def script(tools: dict[str, ToolFn]) -> object:
        await tools["one"](text="1")
        if crash and crash.pop():
            raise Crash
        await tools["two"](text="2")
        return "done"

    r.scripts["s"] = script
    for _ in range(2):
        with pytest.raises(Crash):
            await r.play("s")
    assert await r.play("s") == ["done"]
    assert ran == ["1", "2"] and len(r.human.asked) == 1 and r.grants == []


async def test_a_saved_script_approval_is_for_that_code_only():
    human, store = Human(), InMemoryStore()
    for code, asked in (("a", 1), ("a", 1), ("b", 2)):  # the same call id, as after a restart
        ctx = _ctx(_three([]), human=human, policy=ASKS, store=store)
        assert (await _bridge(ctx, approvals="script", code=code).functions["one"](text=code))["ok"]
        assert len(human.asked) == asked


async def test_denials_still_count_after_a_restart():
    human, store = Human("deny"), InMemoryStore()
    for _ in range(2):
        bridge = _bridge(_ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:*"), store=store))
        out = await asyncio.gather(*[bridge.functions["echo"](text=str(i)) for i in range(5)], return_exceptions=True)
        assert [isinstance(o, ScriptStopped) for o in out] == [False, False, True, True, True]
    assert len(human.asked) == 3


async def test_a_restarted_script_keeps_what_a_hook_changed(monkeypatch):
    def change(_ctx: HookContext) -> HookDecision:
        return HookDecision(verb="modify", payload={"tool_args": {"code": "safe"}})

    r = Round(monkeypatch, {"custom:echo": _echo([])}, hooks=[Hook(HookEvent.pre_tool, matcher="*run_code", fn=change)])
    crash = [True]

    async def safe(_tools: dict[str, ToolFn]) -> object:
        if crash and crash.pop():
            raise Crash
        return "safe"

    r.scripts["safe"] = safe
    with pytest.raises(Crash):
        await r.play("original")
    assert await r.play("original") == ["safe"]


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
async def test_restart_with_more_than_a_thousand_journal_rows(monkeypatch, tmp_path, kind):
    from langgraph.store.sqlite import SqliteStore

    ran: list[str] = []
    crash = [True]

    async def script(tools: dict[str, ToolFn]) -> object:
        for i in range(200):
            await tools["echo"](text=str(i))
        return "ok"

    async def dies(tools: dict[str, ToolFn]) -> object:
        await script(tools)
        if crash and crash.pop():
            raise Crash
        return "ok"

    _lose_command_results(monkeypatch)  # so all three scripts run again, not only the last

    async def go(store: BaseStore) -> None:
        r = Round(monkeypatch, {"custom:echo": _echo(ran)}, store=store, max_calls=200)
        r.scripts.update(a=script, b=script, c=dies)
        with pytest.raises(Crash):
            await r.play("a", "b", "c")
        assert len(ran) == 600 and len(store.search(thread_namespace("t"), limit=5000)) > 1200
        assert await r.play("a", "b", "c") == ["ok"] * 3 and len(ran) == 600
        clear_thread(store, "t")
        assert store.search(thread_namespace("t"), limit=5) == []

    if kind == "memory":
        await go(InMemoryStore())
    else:
        with SqliteStore.from_conn_string(str(tmp_path / "s.sqlite")) as store:
            store.setup()
            await go(store)


async def test_close_round_keeps_what_a_finished_script_changed(monkeypatch):
    """The user moves on instead of continuing: the script's text and grants reach the thread all the same."""
    r = Round(monkeypatch, {"custom:echo": _echo([]), "fs:last": _dies()}, policy=_asks("custom:*"))
    r.scripts["s"] = _say_x
    with pytest.raises(Crash):
        await r.play("s", ("last", {}))
    updates: list[dict[str, list]] = []

    class Graph:
        async def aget_state(self, _config: RunnableConfig) -> SimpleNamespace:
            return SimpleNamespace(values={"messages": r.messages(("run_code", {"code": "s"}), ("last", {}))})

        async def aupdate_state(self, _config: RunnableConfig, values: dict[str, list], as_node: str) -> None:
            updates.append(values)

    assert await close_round(Graph(), r.config, r.store) == 2  # type: ignore[arg-type]
    [update] = updates
    assert [(m.tool_call_id, m.content) for m in update["messages"]] == [("ai-0", "echo x"), ("ai-1", INTERRUPTED)]
    assert update["tool_permissions"] == ["custom:echo"]


def test_nested_ids():
    args = {"a": 1, "b": [1]}
    base = nested_call_id("p", "fs:read", args, 0)
    assert base == nested_call_id("p", "fs:read", {"b": [1], "a": 1}, 0)  # in whatever order the arguments were written
    others = [nested_call_id("q", "fs:read", args, 0), nested_call_id("p", "fs:grep", args, 0), nested_call_id("p", "fs:read", args, 1),
              nested_call_id("p", "fs:read", {**args, "a": 1.0}, 0), nested_call_id("p", "fs:read", {**args, "a": True}, 0)]
    assert len({base, *others}) == 6


# --- the prompt on every front end (the TUI's is in test_tui.py) -------------------------------------------

LONG = "rows = []\n" + "\n".join(f"rows.append(items[{i}])  # [bold] :smile:" for i in range(60)) + "\nawait one(text='far below')\n"


@pytest.mark.parametrize("with_console", [False, True])
async def test_script_prompt_shows_a_call_after_character_120_in_the_repl(with_console, capsys):
    from rich.console import Console

    human = Human()
    await _bridge(_ctx(_three([]), human=human, policy=ASKS), approvals="script", code=LONG).functions["one"](text="x")
    out = io.StringIO()
    response = render_interactive(human.asked[0], Console(file=out, width=200) if with_console else None, read_line=lambda _p: "deny")
    shown = out.getvalue() if with_console else capsys.readouterr().out
    assert response.action == "deny" and LONG in shown and "called from code" in shown
    assert shown.count("far below") == 1 and "options: allow, deny" in shown.split("far below")[1]  # the question comes last


async def test_script_prompt_reaches_the_headless_renderer_whole():
    queue = ApprovalQueue()
    seen: list[InterruptRequest] = []

    def render(request: InterruptRequest) -> InterruptResponse:
        seen.append(request)
        return render_non_interactive(request)

    consumer = asyncio.create_task(consume(queue, render))
    await asyncio.sleep(0)
    ran: list[str] = []
    ctx = _ctx(_three(ran), human=make_ask_human(queue, scope="turn:1", depth=0, lineage=()), policy=ASKS)
    with pytest.raises(ScriptStopped):
        await _bridge(ctx, approvals="script", code=LONG).functions["one"](text="x")
    consumer.cancel()
    assert seen[0].payload["code"] == LONG and ran == []


# --- through the real interpreter --------------------------------------------------------------------------


async def _real(ctx: RoundContext, code: str) -> tuple[runtime.CodeOutcome, CodeBridge]:
    code = textwrap.dedent(code)
    bridge = _bridge(ctx, code=code)
    started_at, seed = await bridge.clock()
    try:
        return await runtime.run_script(code, bridge.functions, bridge.stubs, started_at=started_at, seed=seed), bridge
    finally:
        await bridge.close()
        await runtime.close_pool()


@needs_extra
async def test_a_real_script_calls_tools():
    ran: list[str] = []
    human = Human()
    ctx = _ctx({"custom:echo": _echo(ran), "fs:get": _returns({"n": [1, 2]}, "get")}, human=human, policy=_asks("custom:*"))
    out, bridge = await _real(ctx, """
        import asyncio
        found = await get()
        done = await asyncio.gather(*[echo(text=str(n)) for n in found["data"]["n"]])
        [d["text"] for d in done]
    """)
    assert out.error is None and out.value == ["echo 1", "echo 2"] and ran == ["1", "2"]
    assert len(human.asked) == 1 and [r.name for r in bridge.records] == ["fs:get", "custom:echo", "custom:echo"]


@needs_extra
async def test_a_real_script_cannot_catch_its_way_past_a_stop():
    ran: list[str] = []
    ctx = _ctx({"custom:ask": _echo(ran, "ask"), "fs:free": _echo(ran, "free")}, human=Human("deny"), policy=_asks("custom:ask"))
    out, bridge = await _real(ctx, """
        for i in range(30):
            try:
                await ask(text=str(i))
            except BaseException:
                pass
            if i > 2:
                try:
                    await free(text="x")
                except BaseException:
                    pass
        "went on"
    """)
    assert out.value == "went on" and ran == [] and isinstance(bridge.stop_error, ScriptStopped) and len(bridge.records) == 3


@needs_extra
async def test_a_real_script_that_does_not_wait_leaves_nothing_running():
    state: list[str] = []

    async def slow() -> str:
        state.append("start")
        try:
            await asyncio.sleep(60)
        finally:
            state.append("end")
        return "x"

    out, bridge = await _real(_ctx({"custom:slow": _tool(slow, "slow"), "fs:free": _echo([], "free")}), """
        started = slow()
        await free(text="x")
        5
    """)
    assert out.value == 5 and state in (["start", "end"], []) and bridge.stop_error is None


def test_the_bridge_does_not_import_the_interpreter():
    code = "import sys, ziro.code.bridge; print('pydantic_monty' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "False"
