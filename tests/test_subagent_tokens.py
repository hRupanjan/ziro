"""A finished child's token total is saved in its result before its thread is dropped.

Child threads are deleted when they finish (``_drop_child_thread``), so this is the only
place a child's usage survives: the eval report (evals/harbor/report.py) reads it back
from ``spawn_record``.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.ai import UsageMetadata
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph

from langgraph.store.memory import InMemoryStore

from ziro.permissions.models import PermissionPolicy
from ziro.sources import SubagentLibrary
from ziro.spec import AgentSpec
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, _thread_tokens, run_subagent
from ziro.tools.registry import ToolRegistry

CFG = {"configurable": {"thread_id": "root", "user_id": "u1", "agent_id": "default"}}


def _ctx(lib: SubagentLibrary) -> SpawnContext:
    return SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry(),
        parent_core=[], subagents=lib, skills=None,
        ceiling=SpawnCeiling(policy=PermissionPolicy(), modes_config=None,
                             mutating_globs=("fs_write:*", "shell:*"), agent_id="default"),
    )


def _usage(total: int) -> UsageMetadata:
    return {"input_tokens": total, "output_tokens": 0, "total_tokens": total}


def _child_graph(saver: InMemorySaver):
    """A real one-node graph whose replies carry usage, checkpointed on ``saver``."""

    def reply(_state):  # unannotated like test_checkpoint_retention: add_node overloads reject a typed node
        return MessagesState(messages=[AIMessage("looked", usage_metadata=_usage(30)),
                             AIMessage("done", usage_metadata=_usage(12))])

    g = StateGraph(MessagesState)
    g.add_node("reply", reply)
    g.add_edge(START, "reply")
    g.add_edge("reply", END)
    return g.compile(checkpointer=saver)


async def test_completed_child_result_carries_its_tokens():
    saver = InMemorySaver()
    lib = SubagentLibrary([], specs=[AgentSpec(name="helper", compiled=_child_graph(saver))])
    result = await run_subagent("helper", "go", state={"subagent_runs": []}, config=CFG,
                                spawn_ctx=_ctx(lib), policy=SpawnPolicy())
    assert result.status == "completed"
    assert result.tokens == 42
    assert "tokens" not in result.to_ref()  # the parent never sees it


async def test_tokens_are_none_without_a_readable_thread():
    assert await _thread_tokens(None, {"configurable": {"thread_id": "x"}}) is None
    assert await _thread_tokens(InMemorySaver(), {"configurable": {"thread_id": "missing"}}) is None


async def test_tokens_sum_every_reply_on_the_thread():
    saver = InMemorySaver()
    graph = _child_graph(saver)
    cfg = {"configurable": {"thread_id": "t"}}
    await graph.ainvoke({"messages": [HumanMessage("a")]}, cfg)
    await graph.ainvoke({"messages": [HumanMessage("b")]}, cfg)  # a Stop-hook continuation
    assert await _thread_tokens(saver, cfg) == 84
