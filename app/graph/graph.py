"""Build and compile the LangGraph agent graph."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore

from app.graph.nodes import _schema_bytes, make_agent_node, make_dynamic_tool_node
from app.graph.state import AgentState
from app.guardrails import (
    GuardrailEvaluator,
    make_input_guard_node,
    make_output_guard_node,
    route_after_input_guard,
)
from app.tools.meta_tools import make_meta_tools
from app.tools.registry import ToolRegistry


def _build_compaction_node(profile, registry, core_tools, meta_tools, store):
    """Construct the compaction node, or return None when disabled.

    Window resolution and trigger/target math happen once here (graph build), so
    the per-turn path is count-only. The summarizer uses a clean, tool-free LLM
    on the agent's model (``meta.yaml`` ``model`` → ``OPENROUTER_MODEL``).
    """
    cfg = profile.load_compaction_config()
    if not cfg.enabled:
        return None

    from app.compaction.node import make_compaction_node
    from app.compaction.summarizer import make_summarizer
    from app.compaction.tokenizer import count_tokens
    from app.compaction.window import resolve_context_window
    from app.core.config import OPENROUTER_MODEL, get_summary_llm
    from app.graph.nodes import BASE_SYSTEM

    model = profile.model or OPENROUTER_MODEL
    window = resolve_context_window(model, cfg)

    summarizer = None
    if cfg.strategy == "hybrid":
        summarizer = make_summarizer(get_summary_llm(cfg, model), cfg)

    already_bound = {t.name for t in core_tools + meta_tools}

    def schema_bytes_fn(active_names: list[str]) -> int:
        active = [t for t in registry.get(active_names) if t.name not in already_bound]
        return _schema_bytes(core_tools + meta_tools + active)

    # Token cost of the rendered persona/system prompt — the largest *fixed*
    # request component. The agent node builds it from BASE_SYSTEM + soul +
    # custom instructions every turn; the running summary and per-user memories
    # ride on top (summary is counted per-turn in the node, memories are absorbed
    # by ``schema_headroom_pct``). Counting it once here keeps the trigger honest
    # without re-rendering the prompt on the hot path.
    base_system_tokens = 0
    try:
        agent_cfg = profile.load_agent_config()
        namespaces = sorted({d.namespace for d in registry.all_descriptors()})
        namespace_str = ", ".join(namespaces) if namespaces else "none registered"
        base_prompt = BASE_SYSTEM.format(
            memories="None yet.",
            namespaces=namespace_str,
            soul_prompt=agent_cfg.get("soul_prompt", "").strip(),
        )
        custom = agent_cfg.get("system_prompt", "")
        if custom:
            base_prompt = base_prompt + "\n\n## Additional Instructions\n" + custom
        base_system_tokens = count_tokens(base_prompt, model)
    except Exception:
        base_system_tokens = 0

    return make_compaction_node(
        summarizer, cfg, model, window, schema_bytes_fn, store, base_system_tokens
    )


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

    # The tool-output ingestion cap is a compaction concern but applies even when
    # compaction's master flag is off (it bounds a single oversized ToolMessage
    # regardless). When enabled, tighten it to the model's window via
    # ``resolve_tool_message_cap`` so a big tool dump scales per-model.
    _compaction_cfg = profile.load_compaction_config()
    if _compaction_cfg.enabled:
        from app.compaction.window import resolve_context_window, resolve_tool_message_cap
        from app.core.config import OPENROUTER_MODEL

        _model = profile.model or OPENROUTER_MODEL
        _window = resolve_context_window(_model, _compaction_cfg)
        _tool_cap = resolve_tool_message_cap(_window, _compaction_cfg, _model)
    else:
        _tool_cap = None

    agent_node = make_agent_node(llm, registry, core_tools, meta_tools, store, profile)
    tool_node = make_dynamic_tool_node(core_tools, meta_tools, registry, _tool_cap)

    policies = profile.load_policies()
    evaluator = GuardrailEvaluator.from_policies(policies)

    # --- Compaction node (optional, gated by compaction_policy.yaml `enabled`) ---
    compaction_node = _build_compaction_node(profile, registry, core_tools, meta_tools, store)

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)

    # The allowed entry branch routes through `compaction` (when enabled) before
    # reaching `agent`; otherwise straight to `agent`. Both START→ and
    # input_guard→ branches must be wired identically.
    entry_target = "compaction" if compaction_node is not None else "agent"
    if compaction_node is not None:
        graph.add_node("compaction", compaction_node)
        graph.add_edge("compaction", "agent")

    if policies.enable_input_guard:
        graph.add_node("input_guard", make_input_guard_node(evaluator))
        graph.add_edge(START, "input_guard")
        graph.add_conditional_edges(
            "input_guard",
            route_after_input_guard,
            {"agent": entry_target, "__guardrail_blocked__": END},
        )
    else:
        graph.add_edge(START, entry_target)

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
