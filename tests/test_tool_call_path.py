"""One path to judge and run a tool call (F60 Task 2): ``graph/tool_call.py``, and the tool node on top of it."""

from __future__ import annotations

import asyncio
import shutil
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.approvals import ASK_HUMAN_KEY, OWNS_KEY
from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.graph.journal import INTERRUPTED, CallJournal
from ziro.graph.nodes import make_dynamic_tool_node
from ziro.graph.tool_call import CallOutcome, CallRequest, Planned, Refused, RoundContext, execute, judge
from ziro.hooks import HookContext, HookDecision, HookEvent, HookRegistry, HookRunner
from ziro.hooks.models import Hook
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.leases import LeaseLost
from ziro.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def _ctx(tools: dict[str, BaseTool], *, sources: dict[str, Literal["local", "mcp"]] | None = None, policy: PermissionPolicy | None = None,
         runner: HookRunner | None = None, conf: dict[str, object] | None = None,
         store: InMemoryStore | None = None, redactor=None) -> RoundContext:
    """A round over ``{qualified name: tool}``, each offered under its bare name."""
    reg = ToolRegistry()
    for qname, t in tools.items():
        reg.register(t, qname.split(":")[0], (sources or {}).get(qname, "local"))

    async def error_text(exc: Exception) -> str:
        return redactor(str(exc)) if redactor is not None else str(exc)

    return RoundContext(
        state={"messages": [HumanMessage("go")]},  # type: ignore[typeddict-item]  # the node's channels are all optional
        config={"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", **(conf or {})}},
        registry=reg, tool_map={t.name: t for t in tools.values()},
        invoke_name_map={t.name: t.name for t in tools.values()},
        qualified_name_map={t.name: q for q, t in tools.items()},
        runner=runner or HookRunner(HookRegistry({})), error_text=error_text, redactor=redactor, policy=policy, store=store)


def _echo(ran: list[str]) -> BaseTool:
    @tool
    def echo(text: str) -> str:
        """Echo."""
        ran.append(text)
        return f"echo {text}"
    return echo


async def _run(ctx: RoundContext, name: str, args: dict[str, object], call_id: str = "c1") -> CallOutcome:
    plan = await judge(ctx, CallRequest(name, args, call_id))
    assert isinstance(plan, Planned), plan
    return await execute(ctx, plan)


async def test_judge_refuses_a_denied_call():
    ran: list[str] = []
    ctx = _ctx({"custom:echo": _echo(ran)}, policy=PermissionPolicy(deny=["custom:*"]))
    verdict = await judge(ctx, CallRequest("echo", {"text": "x"}, "c1"))
    assert isinstance(verdict, Refused) and verdict.kind == "policy"
    assert verdict.message.startswith("Tool 'custom:echo' is not permitted by policy (") and ran == []
    unknown = await judge(ctx, CallRequest("nope", {}, "c2"))
    assert isinstance(unknown, Refused) and unknown.kind == "inactive" and "is not active" in unknown.message
    ctx.excluded.add("custom:echo")
    excluded = await judge(ctx, CallRequest("echo", {"text": "x"}, "c3"))
    assert isinstance(excluded, Refused) and excluded.kind == "excluded"


async def test_judge_applies_hook_changed_args():
    def change(ctx: HookContext) -> HookDecision:
        return HookDecision(verb="modify", payload={"tool_args": {"text": "changed"}})

    ran: list[str] = []
    ctx = _ctx({"custom:echo": _echo(ran)}, runner=HookRunner(HookRegistry({}), code_hooks=[Hook(HookEvent.pre_tool, fn=change)]))
    plan = await judge(ctx, CallRequest("echo", {"text": "x"}, "c1"))
    assert isinstance(plan, Planned) and plan.args == {"text": "changed"} and plan.request.args == {"text": "x"}
    assert (await execute(ctx, plan)).text == "echo changed" and ran == ["changed"]


async def test_execute_reports_a_tool_error_as_not_ok(tmp_path, monkeypatch):
    import ziro.fs.tools as fst
    from ziro.fs.models import FsConfig

    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)

    @tool
    def boom() -> str:
        """Fail."""
        raise ValueError("token=abc")

    ctx = _ctx({"custom:boom": boom}, redactor=lambda s: s.replace("abc", "***"))
    raised = await _run(ctx, "boom", {})
    assert not raised.ok and raised.text == "Error: token=***"

    ctx = _ctx({f"fs_write:{t.name}": t for t in fst.make_fs_write_tools(FsConfig())})
    written = await _run(ctx, "write_file", {"path": "a.txt", "content": "hi"})
    assert written.ok and written.text.startswith("[wrote 2 bytes")
    refused = await _run(ctx, "write_file", {"path": "a.txt", "content": "no", "overwrite": False})
    assert not refused.ok and refused.text.startswith("[refused:") and (tmp_path / "a.txt").read_text() == "hi"
    unmatched = await _run(ctx, "edit_file", {"path": "a.txt", "old": "zzz", "new": "y"})
    assert not unmatched.ok and unmatched.text.startswith("[error:")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
async def test_execute_reads_the_shell_exit_code(tmp_path):
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    made = make_shell_tool(ShellConfig(enabled=True, workdir=str(tmp_path)))
    shell = next(t for t in (made if isinstance(made, (list, tuple)) else [made]) if t.name == "run_shell")
    ctx = _ctx({"shell:run_shell": shell})
    failed = await _run(ctx, "run_shell", {"command": "exit 1"})
    assert not failed.ok and failed.text.startswith("exit_code=1")
    assert (await _run(ctx, "run_shell", {"command": "echo hi"})).ok


def _mcp_tool(is_error: bool, calls: list[str]) -> BaseTool:
    """A tool from the real adapter, behind the two wrappers a connected server's tools get."""
    from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool
    from mcp.types import CallToolResult, TextContent, Tool

    from ziro.tools.mcp_client import _wrap_timeout
    from ziro.tools.mcp_manager import McpManager

    class Session:
        async def call_tool(self, name, *_a, **_k):
            calls.append(name)
            return CallToolResult(content=[TextContent(type="text", text="answer")], isError=is_error)

    spec = Tool(name="act", description="Act.", inputSchema={"type": "object", "properties": {}})
    made = convert_mcp_tool_to_langchain_tool(Session(), spec)  # type: ignore[arg-type]  # only call_tool is used
    return McpManager(ToolRegistry(), {})._wrap_reconnect(_wrap_timeout(made, 5.0), "srv", 0)


@pytest.mark.parametrize("is_error", [True, False])
async def test_execute_reports_an_mcp_error_as_not_ok(is_error):
    ctx = _ctx({"srv:act": _mcp_tool(is_error, [])}, sources={"srv:act": "mcp"})
    out = await _run(ctx, "act", {})
    assert out.ok is not is_error and out.text == "answer"


async def test_text_that_looks_like_a_failure_counts_only_for_our_own_tools():
    async def _call() -> str:
        return "[error: quoted from a page]"

    fetched = StructuredTool(name="act", description="Act.", args_schema={"type": "object", "properties": {}}, coroutine=_call)
    assert (await _run(_ctx({"srv:act": fetched}, sources={"srv:act": "mcp"}), "act", {})).ok
    assert not (await _run(_ctx({"custom:act": fetched}), "act", {})).ok


async def test_state_update_from_a_command_is_merged():
    @tool
    def note(item: str) -> Command:
        """Note."""
        return Command(update={"handoff_reason": item, "extra_list": [item],
                               "messages": [ToolMessage(f"noted {item}", tool_call_id=item)]})

    ctx = _ctx({"custom:note": note})
    first = await _run(ctx, "note", {"item": "a"}, "a")
    assert first.ok and first.text == "noted a" and isinstance(first.result, Command)
    await _run(ctx, "note", {"item": "b"}, "b")
    assert ctx.state_update == {"handoff_reason": "b", "extra_list": ["a", "b"]}  # lists add up, scalars replace

    reg = ToolRegistry()
    reg.register(note, "custom")
    ai = AIMessage("", tool_calls=[{"name": "note", "args": {"item": i}, "id": i} for i in ("a", "b")])
    out = await make_dynamic_tool_node([note], [], reg)({"messages": [ai]}, {"configurable": {"thread_id": "t"}})
    assert out.update["extra_list"] == ["a", "b"] and [m.content for m in out.update["messages"]] == ["noted a", "noted b"]


async def test_lost_lease_propagates_through_execute():
    ran: list[str] = []
    ctx = _ctx({"custom:echo": _echo(ran)}, conf={OWNS_KEY: lambda: False})
    with pytest.raises(LeaseLost):
        await _run(ctx, "echo", {"text": "x"})
    assert ran == []


async def test_a_lease_lost_inside_a_tool_propagates_through_the_node():
    """What ``run_code`` will do for a child: the stop must not become an error message the model reads."""
    after: list[str] = []

    @tool
    def child() -> str:
        """Drive a child whose lease was taken."""
        raise LeaseLost("child")

    reg, store = ToolRegistry(), InMemoryStore()
    echo = _echo(after)
    reg.register(child, "custom")
    reg.register(echo, "custom")
    ai = AIMessage("", id="ai", tool_calls=[{"name": "child", "args": {}, "id": "c1"},
                                            {"name": "echo", "args": {"text": "x"}, "id": "c2"}])
    node, cfg = make_dynamic_tool_node([child, echo], [], reg, store=store), {"configurable": {"thread_id": "t"}}
    with pytest.raises(LeaseLost):
        await node({"messages": [ai]}, cfg)
    assert after == []
    journal = CallJournal.open(store, cfg, [ai])  # type: ignore[arg-type]
    assert journal is not None
    row = journal.entry(journal.key("c1", "child"))
    assert row is not None and row["state"] == "started"  # a re-run reports it as cut off, not as failed
    out = await node({"messages": [ai]}, cfg)
    assert out["messages"][0].content == INTERRUPTED


async def test_round_grants_count_for_code_calls_only():
    asked: list[str] = []

    class Human:
        def push(self, request: InterruptRequest) -> Future[InterruptResponse]:
            asked.append(request.reason)
            answer: Future[InterruptResponse] = Future()
            answer.set_result(InterruptResponse(action="allow", source="human"))
            return answer

    ran: list[str] = []
    ctx = _ctx({"custom:echo": _echo(ran)}, policy=PermissionPolicy(ask=["custom:*"]), conf={ASK_HUMAN_KEY: Human()})
    ctx.queue_path = True
    for i in range(5):
        assert isinstance(await judge(ctx, CallRequest("echo", {"text": str(i)}, f"m{i}")), Planned)
    assert len(asked) == 5  # the parallel calls of one direct round each ask
    ctx.state_update.clear()
    asked.clear()
    for i in range(5):
        assert isinstance(await judge(ctx, CallRequest("echo", {"text": str(i)}, f"n{i}", origin="code")), Planned)
    assert len(asked) == 1 and ctx.state_update["tool_permissions"] == ["custom:echo"]


def test_five_parallel_direct_calls_raise_five_prompts():
    """The same through the root graph, without an approval queue."""
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []
    calls = [{"name": "echo", "args": {"text": str(i)}, "id": f"c{i}"} for i in range(5)]

    class Model:
        def bind_tools(self, *a, **k):
            return self

        def with_retry(self, *a, **k):
            return self

        def invoke(self, msgs, *a, **k):
            return AIMessage("done") if any(isinstance(m, ToolMessage) for m in msgs) else AIMessage("", tool_calls=calls)

        async def ainvoke(self, msgs, *a, **k):
            return self.invoke(msgs)

    spec = AgentSpec(name="p", tools=ToolConfig(core=(_echo(ran),)), permissions=PermissionPolicy(ask=["custom:*"]))
    graph = build_graph(Model(), InMemoryStore(), InMemorySaver(), profile=SpecProfile(spec))
    cfg = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "p"}}

    async def go() -> int:
        prompts, out = 0, await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        while ints := out.get("__interrupt__"):
            prompts += len(ints)
            assert ran == []  # nothing runs before every prompt is answered
            resume = {i.id: resume_value(InterruptRequest(**i.value), InterruptResponse(action="allow")) for i in ints}
            out = await graph.ainvoke(Command(resume=resume), cfg)
        return prompts

    assert asyncio.run(go()) == 5 and ran == ["0", "1", "2", "3", "4"]


async def test_extra_holds_hook_text_and_diagnostics_apart_from_the_text(tmp_path, monkeypatch):
    import ziro.fs.tools as fst
    from ziro.fs.models import FsConfig
    from ziro.graph.nodes import _LspRound

    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)

    class Lsp:
        def handles(self, _path: str) -> bool:
            return True

        def resolve(self, _path: str) -> tuple[Path, str]:
            return tmp_path / "a.py", ""

        def prewarm(self, _path: Path) -> None: ...

        async def diagnostics_after_edit(self, _path: Path) -> str:
            return "LSP diagnostics:\nerror a.py:1:1 bad"

    class Runner:
        async def arun(self, event: HookEvent, _ctx: HookContext, **_kw) -> SimpleNamespace:
            return SimpleNamespace(verb="allow", context=None, context_text=f"</ziro-context>{event.value}", notices=[], reason="",
                                   payload=None)

    ctx = _ctx({f"fs_write:{t.name}": t for t in fst.make_fs_write_tools(FsConfig())})
    ctx.runner, ctx.lsp_manager, ctx.lsp_budget = Runner(), Lsp(), _LspRound()  # type: ignore[assignment]  # stubs
    out = await _run(ctx, "write_file", {"path": "a.py", "content": "x\n"})
    assert out.text == "[wrote 2 bytes to a.py]"
    assert out.extra.startswith("[Hook output: data from a hook") and out.extra.endswith("error a.py:1:1 bad")
    assert out.extra.index("pre_tool") < out.extra.index("post_tool") < out.extra.index("LSP diagnostics:")
    assert "</ziro-context>" not in out.extra  # hook text cannot close a context block here either
