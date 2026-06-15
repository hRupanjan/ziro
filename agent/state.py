from typing import Annotated

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


def _merge_unique(old: list[str], new: list[str]) -> list[str]:
    """Union reducer for active_tools — accumulates qualified names, no duplicates."""
    seen = set(old)
    result = list(old)
    for item in new:
        if isinstance(item, str) and item not in seen:
            seen.add(item)
            result.append(item)
    return result


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]  # qualified names activated this thread
