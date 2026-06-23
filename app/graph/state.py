from dataclasses import dataclass
from typing import Annotated, Union

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

# F08 (Task Execution): reducer + schema live in their owning package; state.py
# stays a thin wiring point (mirrors the active_tools / _merge_unique precedent).
from app.tasks.models import Todo
from app.tasks.reducer import _merge_todos


@dataclass
class ReplaceActiveTools:
    """Signals full replacement of active_tools list (bypasses union reducer).

    Used by unload_tools and load_tools when LRU eviction trims the active set.
    Wrap the desired final list; _merge_unique will return it verbatim.
    """

    tools: list[str]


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


def extract_text(content) -> str:
    """Extract plain text from message content that may be a string or a list of blocks (e.g. with reasoning blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content if block.get("type") == "text")
    return str(content)


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]  # qualified names activated this thread
    # Compaction: condensed older history, injected into the system prompt (never
    # inline in `messages`), so it survives trimming and the checkpoint round-trip.
    running_summary: str          # last-write-wins scalar; restored on --thread resume
    last_compaction_index: int    # bookkeeping/telemetry: how many msgs collapsed so far
    # F08 (Task Execution): explicit task plan; replace-by-id reducer, persisted by
    # the checkpointer (survives --thread resume + compaction, like running_summary).
    todos: Annotated[list[Todo], _merge_todos]
    # Self-Improving Memory: gates the post-turn reflection pass cadence. Plain int
    # → last-write-wins on a scalar (no reducer needed) → JSON-serializable, so it
    # survives the checkpoint round-trip and is restored on --thread resume.
    reflect_turn_count: int
    # HITL (F02): optional, additive telemetry. The interrupt itself lives in the
    # checkpoint (surfaced via the runtime's `__interrupt__` key), NOT here — this
    # is purely for inspection (e.g. a `--thread` resume or a Langfuse span seeing
    # *why* a thread is parked). Last-write-wins, no reducer; `{}` when none pending.
    # Set when raising, cleared (`{}`) on resume by the raising node.
    pending_interrupt: dict
    # F06 (Tool Permissions): qualified names granted "allow-this-thread" via a HITL
    # approval. Reuses the active_tools `_merge_unique` reducer verbatim — a
    # thread-accumulated, deduped set of strings that unions across turns and
    # survives the checkpoint round-trip (honored on --thread resume).
    tool_permissions: Annotated[list[str], _merge_unique]
    # F07 (Human Handoff): "a human is/was in the loop on this thread." Plain
    # scalars → last-write-wins, no reducer → JSON-serializable, so they survive
    # the checkpoint round-trip and are restored on --thread resume (and let a
    # separate Prod operator pick the thread up). Mirrors running_summary above.
    handoff_active: bool          # a human has been looped into this thread
    handoff_reason: str           # why we escalated (tool reason or guardrail category)
