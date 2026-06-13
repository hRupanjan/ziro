"""Agent node and memory tools."""

from typing import Annotated

from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from langgraph.store.base import BaseStore

from agent.state import AgentState
from config import load_agent_config
from memory.store import load_memories
from memory.store import save_memory as _save_memory

BASE_SYSTEM = """\
You are a helpful, knowledgeable assistant with persistent memory and access to a knowledge base.

Available tools:
- search_rag: Search indexed documents for relevant information
- search_skills: Find specialized task instructions in the skills library
- load_skill_ref: Load a specific reference or script file from a skill (progressive — only load what the current step needs)
- save_memory: Persist important facts about the user for future sessions

Guidelines:
- Use search_rag when the user asks about topics that may be in the knowledge base.
- Use search_skills when the user needs step-by-step guidance on a complex task.
- Use load_skill_ref when search_skills lists available references and you need one for the current task step.
- Use save_memory when the user shares important facts (name, goals, preferences) worth remembering.

Long-term memories about this user:
{memories}
"""


def make_agent_node(llm_with_tools, store: BaseStore):
    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        user_id = config["configurable"].get("user_id", "default")
        memories = load_memories(store, user_id)
        memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."
        prompt = BASE_SYSTEM.format(memories=memory_str)
        custom = load_agent_config().get("system_prompt", "")
        if custom:
            prompt = prompt + "\n\n## Additional Instructions\n" + custom
        system = SystemMessage(content=prompt)
        response = llm_with_tools.invoke([system] + state["messages"], config)
        return {"messages": [response]}

    return agent_node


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
