"""Build and compile the LangGraph agent graph."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore

from app.graph.nodes import make_agent_node, make_dynamic_tool_node
from app.graph.state import AgentState
from app.guardrails import (
    GuardrailEvaluator,
    make_input_guard_node,
    make_output_guard_node,
    route_after_input_guard,
)
from app.tools.meta_tools import make_meta_tools
from app.tools.registry import ToolRegistry


def _make_agent_router(enable_output_guard: bool):
    def route(state: AgentState) -> str:
        last = state["messages"][-1]
        if hasattr(last, "tool_calls") and last.tool_calls:
            return "tools"
        return "output_guard" if enable_output_guard else END
    return route


def build_graph(
    llm,
    store: BaseStore,
    checkpointer,
    registry: ToolRegistry | None = None,
    profile=None,
):
    """Compile the agent graph.

    Args:
        llm: Bound LLM instance.
        store: Long-term memory store.
        checkpointer: Thread-level checkpoint backend.
        registry: Pre-built ToolRegistry (local + MCP tools already ingested).
                  If None, a local-only registry is built automatically — useful
                  for tests and offline runs where MCP is not needed.
        profile: AgentProfile selecting per-agent config (persona, tool policy,
                 guardrails). If None, the default agent (project-root config
                 files) is used — identical to single-agent behavior.
    """
    if profile is None:
        from app.core.agent_profiles import get_agent_profile

        profile = get_agent_profile("default")

    policy = profile.load_tool_policy()

    if registry is None:
        # Fallback: local-only registry (no MCP). Used by tests and the indexer CLI.
        from app.tools.bootstrap import build_local_registry
        registry = build_local_registry(store)

    # Embed tool descriptions for semantic search (cheap; re-runs on every startup).
    # Falls back to keyword search silently if embedding fails.
    try:
        registry.index_descriptions()
    except Exception as e:
        print(f"Warning: tool description indexing failed (keyword search active): {e}")

    # Resolve core tools from policy (always bound to LLM every turn).
    core_tools = registry.get(policy["core_tools"])

    # Meta-tools: the discovery surface — always bound.
    meta_tools = make_meta_tools(
        registry,
        search_k=policy["search_k"],
        max_active=policy["max_active"],
        denylist=policy.get("denylist", []),
    )

    agent_node = make_agent_node(llm, registry, core_tools, meta_tools, store, profile)
    tool_node = make_dynamic_tool_node(core_tools, meta_tools, registry)

    policies = profile.load_policies()
    evaluator = GuardrailEvaluator.from_policies(policies)

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)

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
