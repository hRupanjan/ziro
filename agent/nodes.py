"""Agent node, DynamicToolNode, and memory tools."""

import json
import logging
from typing import Annotated

from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from langgraph.store.base import BaseStore

from agent.state import AgentState
from config import load_agent_config
from memory.store import load_memories
from memory.store import save_memory as _save_memory
from tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def _schema_bytes(tools: list) -> int:
    """Approximate JSON-schema size in bytes for the given tools (proxy for token cost)."""
    total = 0
    for t in tools:
        try:
            total += len(json.dumps(t.get_input_schema().model_json_schema()))
        except Exception:
            pass
    return total

BASE_SYSTEM = """\
You are a helpful, knowledgeable assistant with persistent memory and access to a knowledge base.

Core tools (always available):
- search_rag: Search indexed documents for relevant information
- search_skills: Find specialized task instructions in the skills library
- load_skill_ref: Load a specific reference or script file from a skill (progressive)
- save_memory: Persist important facts about the user for future sessions

Tool discovery (use when a task needs capabilities beyond the core set):
- search_tools: Find available tools by capability keyword
- load_tools: Activate tools by name so they become callable this turn

Discovery loop: search_tools("<keyword>") → pick names → load_tools([...]) → call the tool.
Activated tools persist for the rest of this thread.

Available tool namespaces: {namespaces}

Long-term memories about this user:
{memories}
"""


def make_agent_node(
    llm,
    registry: ToolRegistry,
    core_tools: list,
    meta_tools: list,
    store: BaseStore,
):
    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        active = registry.get(state.get("active_tools", []))
        tools = core_tools + meta_tools + active

        # Observability: log per-turn tool binding metrics
        try:
            all_deferred = registry.get([d.qualified_name for d in registry.all_descriptors()])
            bound_bytes = _schema_bytes(tools)
            all_bytes = _schema_bytes(core_tools + meta_tools + all_deferred)
            savings_bytes = max(0, all_bytes - bound_bytes)
            logger.info(
                "agent_turn bound_tools=%d active_deferred=%d schema_bytes=%d "
                "savings_bytes=%d savings_pct=%.0f active=%s",
                len(tools),
                len(active),
                bound_bytes,
                savings_bytes,
                (savings_bytes / all_bytes * 100) if all_bytes else 0,
                json.dumps(state.get("active_tools", [])),
            )
        except Exception:
            pass

        llm_with_tools = llm.bind_tools(tools)

        user_id = config["configurable"].get("user_id", "default")
        memories = load_memories(store, user_id)
        memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."

        namespaces = sorted({d.namespace for d in registry.all_descriptors()})
        namespace_str = ", ".join(namespaces) if namespaces else "none registered"

        prompt = BASE_SYSTEM.format(memories=memory_str, namespaces=namespace_str)
        custom = load_agent_config().get("system_prompt", "")
        if custom:
            prompt = prompt + "\n\n## Additional Instructions\n" + custom

        system = SystemMessage(content=prompt)
        response = llm_with_tools.invoke([system] + state["messages"], config)
        return {"messages": [response]}

    return agent_node


def make_dynamic_tool_node(
    core_tools: list,
    meta_tools: list,
    registry: ToolRegistry,
):
    """Dispatch tool calls against the turn's active tool set.

    Implements the same contract as ToolNode but without needing the LangGraph
    runtime context, making it testable standalone and usable as a graph node.
    Passes tool_call_id + state to every tool so that tools using InjectedToolCallId
    or InjectedState receive them; tools that don't declare those params ignore extras.
    Tools that return Command (e.g. load_tools) are returned immediately so that
    LangGraph can apply the state update.
    """
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    def dynamic_tool_node(state: AgentState, config: RunnableConfig):
        active = registry.get(state.get("active_tools", []))
        tool_map = {t.name: t for t in core_tools + meta_tools + active}

        last = state["messages"][-1]
        if not (hasattr(last, "tool_calls") and last.tool_calls):
            return {"messages": []}

        out: list = []
        for tc in last.tool_calls:
            name = tc["name"]
            args = dict(tc.get("args", {}))
            call_id = tc.get("id", "")

            if name not in tool_map:
                out.append(ToolMessage(
                    f"Tool '{name}' is not active. "
                    "Use search_tools() to find it, then load_tools() to activate.",
                    tool_call_id=call_id,
                    status="error",
                ))
                continue

            tool_input = {**args, "tool_call_id": call_id, "state": state}
            try:
                result = tool_map[name].invoke(tool_input, config)
            except Exception as exc:
                out.append(ToolMessage(f"Error: {exc}", tool_call_id=call_id, status="error"))
                continue

            if isinstance(result, Command):
                return result  # state-updating tool — let LangGraph process it

            out.append(ToolMessage(str(result), tool_call_id=call_id))

        return {"messages": out}

    return dynamic_tool_node


def make_memory_tools(store: BaseStore) -> list:
    @tool
    def save_memory(
        content: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Save an important fact about the user to long-term memory for future sessions."""
        user_id = config["configurable"].get("user_id", "default")
        _save_memory(store, user_id, content)
        return f"Saved to memory: {content[:100]}"

    return [save_memory]
