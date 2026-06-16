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
    # Compute once at build; registry is stable after graph construction.
    try:
        _all_deferred = registry.get([d.qualified_name for d in registry.all_descriptors()])
        _all_bytes = _schema_bytes(core_tools + meta_tools + _all_deferred)
    except Exception:
        _all_bytes = 0

    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        active = registry.get(state.get("active_tools", []))
        tools = core_tools + meta_tools + active

        # Observability: log per-turn tool binding metrics
        try:
            bound_bytes = _schema_bytes(tools)
            savings_bytes = max(0, _all_bytes - bound_bytes)
            logger.info(
                "agent_turn bound_tools=%d active_deferred=%d schema_bytes=%d "
                "savings_bytes=%d savings_pct=%.0f active=%s",
                len(tools),
                len(active),
                bound_bytes,
                savings_bytes,
                (savings_bytes / _all_bytes * 100) if _all_bytes else 0,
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

    Uses the full ToolCall invocation format so that InjectedToolCallId receives
    its value from the 'id' field (fixes the silent ValueError the flat-dict approach
    produced). InjectedState is passed explicitly in args; plain tools ignore the
    extra field (pydantic v2 extra="ignore" default). Command returns from state-
    mutating tools (load_tools / unload_tools) are collected and merged so that
    multi-call turns answer every tool_call_id and apply every state update.
    """
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    def dynamic_tool_node(state: AgentState, config: RunnableConfig):
        active = registry.get(state.get("active_tools", []))
        tool_map = {t.name: t for t in core_tools + meta_tools + active}

        last = state["messages"][-1]
        if not (hasattr(last, "tool_calls") and last.tool_calls):
            return {"messages": []}

        out_messages: list = []
        state_update: dict = {}

        for tc in last.tool_calls:
            name = tc["name"]
            args = dict(tc.get("args", {}))
            call_id = tc.get("id", "")

            if name not in tool_map:
                out_messages.append(ToolMessage(
                    f"Tool '{name}' is not active. "
                    "Use search_tools() to find it, then load_tools() to activate.",
                    tool_call_id=call_id,
                    status="error",
                ))
                continue

            # Full ToolCall format: InjectedToolCallId reads from 'id'; InjectedState
            # reads 'state' from args. Extra fields are ignored by pydantic for plain tools.
            try:
                result = tool_map[name].invoke({
                    "type": "tool_call",
                    "name": name,
                    "id": call_id,
                    "args": {**args, "state": state},
                }, config)
            except Exception as exc:
                out_messages.append(ToolMessage(f"Error: {exc}", tool_call_id=call_id, status="error"))
                continue

            if isinstance(result, Command):
                # Collect ack ToolMessage(s) from Command; accumulate state updates.
                cmd_update = result.update or {}
                out_messages.extend(cmd_update.get("messages", []))
                for k, v in cmd_update.items():
                    if k != "messages":
                        state_update[k] = v
            else:
                out_messages.append(ToolMessage(str(result), tool_call_id=call_id))

        if state_update:
            return Command(update={**state_update, "messages": out_messages})
        return {"messages": out_messages}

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
