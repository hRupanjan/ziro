"""Build and compile the LangGraph agent graph."""

from langgraph.graph import START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.store.base import BaseStore

from agent.nodes import make_agent_node, make_memory_tools
from agent.state import AgentState
from rag.retriever import make_rag_tools


def build_graph(llm, store: BaseStore, checkpointer):
    rag_tools = make_rag_tools()
    memory_tools = make_memory_tools(store)
    all_tools = rag_tools + memory_tools

    llm_with_tools = llm.bind_tools(all_tools)
    agent_node = make_agent_node(llm_with_tools, store)

    graph = (
        StateGraph(AgentState)
        .add_node("agent", agent_node)
        .add_node("tools", ToolNode(all_tools))
        .add_edge(START, "agent")
        .add_conditional_edges("agent", tools_condition)
        .add_edge("tools", "agent")
        .compile(checkpointer=checkpointer, store=store)
    )
    return graph
