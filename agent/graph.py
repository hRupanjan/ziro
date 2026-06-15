"""Build and compile the LangGraph agent graph."""

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.store.base import BaseStore

from agent.nodes import make_agent_node, make_memory_tools
from agent.state import AgentState
from guardrails import (
    GuardrailEvaluator,
    load_policies,
    make_input_guard_node,
    make_output_guard_node,
    route_after_input_guard,
)
from rag.retriever import make_rag_tools


def _make_agent_router(enable_output_guard: bool):
    """Replaces tools_condition. Routes agent output to tools, output_guard, or END."""
    def route(state: AgentState) -> str:
        last = state["messages"][-1]
        if hasattr(last, "tool_calls") and last.tool_calls:
            return "tools"
        return "output_guard" if enable_output_guard else END
    return route


def build_graph(llm, store: BaseStore, checkpointer):
    rag_tools = make_rag_tools()
    memory_tools = make_memory_tools(store)
    all_tools = rag_tools + memory_tools

    llm_with_tools = llm.bind_tools(all_tools)
    agent_node = make_agent_node(llm_with_tools, store)

    policies = load_policies()
    evaluator = GuardrailEvaluator.from_policies(policies)

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(all_tools))

    if policies.enable_input_guard:
        graph.add_node("input_guard", make_input_guard_node(evaluator))
        graph.add_edge(START, "input_guard")
        graph.add_conditional_edges(
            "input_guard",
            route_after_input_guard,
            {"agent": "agent", "__guardrail_blocked__": END},
        )
    else:
        graph.add_edge(START, "agent")

    agent_paths: dict = {"tools": "tools"}
    if policies.enable_output_guard:
        agent_paths["output_guard"] = "output_guard"
    else:
        agent_paths[END] = END
    graph.add_conditional_edges("agent", _make_agent_router(policies.enable_output_guard), agent_paths)
    graph.add_edge("tools", "agent")

    if policies.enable_output_guard:
        graph.add_node("output_guard", make_output_guard_node(evaluator))
        graph.add_edge("output_guard", END)

    return graph.compile(checkpointer=checkpointer, store=store)
