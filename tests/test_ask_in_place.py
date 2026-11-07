"""Queue-backed prompts stay in the tool node instead of becoming interrupts."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.approvals import ApprovalQueue, make_ask_human, consume
from ziro.graph.interrupts import InterruptResponse
from ziro.permissions.models import PermissionPolicy


def _graph(policy: PermissionPolicy, toolset: tuple):
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        def with_retry(self, *args, **kwargs):
            return self

        def invoke(self, messages, *args, **kwargs):
            if any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage("done")
            calls = [{"name": t.name, "args": args, "id": ident}
                     for t, args, ident in toolset]
            return AIMessage("", tool_calls=calls)

        async def ainvoke(self, messages, *args, **kwargs):
            return self.invoke(messages)

    spec = AgentSpec(name="test", tools=ToolConfig(core=tuple(t for t, _, _ in toolset)), permissions=policy)
    return build_graph(Model(), InMemoryStore(), InMemorySaver(), profile=SpecProfile(spec))


def _config(queue: ApprovalQueue):
    return {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "test",
                              "ask_human": make_ask_human(queue, scope="turn:t1", depth=0, lineage=())}}


def test_allow_then_deny_waits_in_place():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    @tool
    def wipe(target: str) -> str:
        """Wipe."""
        ran.append("wipe")
        return "wiped"

    async def scenario():
        queue = ApprovalQueue()
        answers = iter(["allow", "deny"])
        async def render(req):
            return InterruptResponse(action=next(answers))
        consumer = asyncio.create_task(consume(queue, render))
        graph = _graph(PermissionPolicy(ask=["custom:*"]),
                       ((deploy, {"target": "prod"}, "c1"), (wipe, {"target": "prod"}, "c2")))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        assert not out.get("__interrupt__")
        assert ran == ["deploy"]
        assert not (await graph.aget_state(_config(queue))).interrupts
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    asyncio.run(scenario())


def test_no_ask_human_uses_interrupt():
    """Hosts that do not opt into the queue retain standard LangGraph interrupts."""
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    async def scenario():
        graph = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = {"configurable": {"thread_id": "fallback", "user_id": "u", "agent_id": "test"}}
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert out.get("__interrupt__")
        item = out["__interrupt__"][0]
        answer = resume_value(InterruptRequest(**item.value), InterruptResponse(action="allow"))
        out = await graph.ainvoke(Command(resume={item.id: answer}), cfg)
        assert ran == ["deploy"]
        assert not out.get("__interrupt__")
    asyncio.run(scenario())
