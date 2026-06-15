from typing import Annotated, Union

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class ReplaceActiveTools:
    """Signals full replacement of active_tools list (bypasses union reducer).

    Used by unload_tools and load_tools when LRU eviction trims the active set.
    Wrap the desired final list; _merge_unique will return it verbatim.
    """

    def __init__(self, tools: list[str]) -> None:
        self.tools = tools


def _merge_unique(old: list[str], new: Union[list[str], ReplaceActiveTools]) -> list[str]:
    """Union reducer for active_tools — accumulates qualified names, no duplicates.

    Accepts ReplaceActiveTools to support full replacement (unload / LRU eviction).
    """
    if isinstance(new, ReplaceActiveTools):
        return [t for t in new.tools if isinstance(t, str)]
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
