from dataclasses import dataclass
from typing import Annotated, Union

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

# F08 (Task Execution): reducer + schema live in their owning package; state.py
# stays a thin wiring point (mirrors the active_tools / _merge_unique precedent).
from ziro.code.config import CODE_CALLS
from ziro.tasks.models import Todo
from ziro.tasks.reducer import _merge_todos
from ziro.context import ContextPin

# Message-id prefix of the runner's step-limit notice. The agent node leaves
# these out of the model's input and the compaction summarizer leaves them out
# of the running summary: a model that sees one in its own voice copies it and
# stops early.
STEP_LIMIT_NOTICE_PREFIX = "ziro-step-limit-"

# HumanMessage.additional_kwargs key carrying a `#` run's per-turn model, effort and
# disallowed-tools overrides (ziro.plugins.invocables.turn_overrides).
TURN_OVERRIDES_KEY = "ziro_turn_overrides"


def is_step_limit_notice(message: object) -> bool:
    return str(getattr(message, "id", "") or "").startswith(STEP_LIMIT_NOTICE_PREFIX)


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


# F09 (Subagents): parent-side ledger of child runs. Lightweight refs only — the
# full child transcript lives in the store ("subagent_runs", parent_thread), so
# the checkpoint stays small. Mirrors the ReplaceActiveTools / _merge_unique
# precedent: an append+dedupe reducer with a _ReplaceRuns escape hatch for a reset.
@dataclass
class _ReplaceRuns:
    """Signals full replacement of subagent_runs (bypasses the append reducer)."""

    runs: list


def _append_runs(old: list, new: Union[list, "_ReplaceRuns"]) -> list:
    """Append SubagentRunRefs, dedupe by run_id (last-write-wins per run_id).

    Same custom-reducer shape as _merge_unique / _merge_todos: accepts a
    _ReplaceRuns to support a full reset. JSON-serializable refs → survive the
    checkpoint round-trip and --thread resume.
    """
    if isinstance(new, _ReplaceRuns):
        return list(new.runs)
    by_id = {r["run_id"]: r for r in old}
    for r in new:
        by_id[r["run_id"]] = r
    return list(by_id.values())


def extract_text(content) -> str:
    """Extract plain text from message content that may be a string or a list of blocks (e.g. with reasoning blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content if block.get("type") == "text")
    return str(content)


MEDIA_FOLLOWUP = "ziro_media_followup"  # media a tool returned, re-attached user-side
REF_INLINE = "ziro_ref_inline"  # @refs inlined for an agent without fs tools
REF_EXPAND = "ziro_ref_expand"  # AI tool-call message that reads @refs before the first agent turn
CONTEXT_TAG = "ziro_context"
HOOK_BLOCK_TAG = "ziro_hook_block"  # AI refusal a UserPromptSubmit hook produced; the turn ends there
STOP_CONTINUE_TAG = "ziro_stop_continue"  # human-role message a Stop hook injected to keep the turn going
MONITOR_WAKE = "ziro_monitor_wake"  # human-role message a plugin monitor wake injected (D101)
# F58: a human-role correction delivered into a turn that is already running. It is
# NOT synthetic: compaction, memory extraction and transcripts must keep it. It is
# also not a turn boundary, so the boundary scans skip it (see is_turn_boundary_human).
# The value is the steer's token, which is how delivery is confirmed in state.
STEER = "ziro_steer"
_SYNTHETIC_HUMAN_TAGS = (
    "reprompt_nudge",
    "budget_nudge",
    MEDIA_FOLLOWUP,
    REF_INLINE,
    CONTEXT_TAG,
    STOP_CONTINUE_TAG,
    MONITOR_WAKE,
)


def is_synthetic_human(m: object) -> bool:
    """A user-role message the graph injected, not something the user typed.

    A CONTENT scan (compaction, memory extraction, export, replay, titles) uses
    this and keeps a steer. A TURN-BOUNDARY scan ("the latest real user message",
    a turn start, a per-turn budget, the turn reply) uses
    ``is_turn_boundary_human`` instead, which skips these AND steers."""
    if getattr(m, "type", None) != "human":
        return False
    ak = getattr(m, "additional_kwargs", None) or {}
    return any(ak.get(t) for t in _SYNTHETIC_HUMAN_TAGS)


def is_steer(m: object) -> bool:
    """A steer: the user's correction delivered into a turn already running (F58).

    It reads as a user turn to anything that keeps content, and as part of the
    running turn to anything that finds where a turn began."""
    if getattr(m, "type", None) != "human":
        return False
    ak = getattr(m, "additional_kwargs", None) or {}
    return bool(ak.get(STEER))


def is_turn_boundary_human(m: object) -> bool:
    """A human message that begins a turn: the user typed it, and it is not a steer.

    The one predicate for "where does the current turn begin": a scan that resets
    a per-turn budget or locates the turn start uses this, so a steer taken
    mid-turn neither starts a new turn nor resets anything. A scan that reads
    content keeps is_synthetic_human instead, and so keeps the steer."""
    return getattr(m, "type", None) == "human" and not is_synthetic_human(m) and not is_steer(m)


def is_turn_start(messages: list[BaseMessage]) -> bool:
    """True when no real AI reply exists since the last real user message.

    AIMessages tagged REF_EXPAND (the @ref pre-read) do not count, so pre_turn
    still fires on turns that begin with a ref expansion.

    A MONITOR WAKE (D101) counts as a turn start even though its message is
    synthetic: the wake IS a turn (the model is called), so the context must
    refresh - that is how the model reads the monitor output.

    A steer (F58) is not a turn start: it continues the turn already running,
    so a turn-boundary scan looks past it to the message the user sent."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.type == "human":
            ak = getattr(m, "additional_kwargs", None) or {}
            if ak.get(MONITOR_WAKE):
                return True
            if is_turn_boundary_human(m):
                return not any(
                    x.type == "ai" and not x.additional_kwargs.get(REF_EXPAND) for x in messages[i + 1 :]
                )
    return False


def _latest_turn(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Every message after the last one that started a turn."""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage) and is_turn_boundary_human(messages[i]):
            return messages[i + 1:]
    return messages


def collect_code_calls(messages: list[BaseMessage]) -> list[dict[str, object]]:
    """The tool calls this turn's scripts made (F60), as the thread keeps them: in order and without secrets. What
    a compaction took out of the thread during the turn is not in it."""
    return [{"parent_call_id": msg.tool_call_id, **call} for msg in _latest_turn(messages) if isinstance(msg, ToolMessage)
            for call in msg.additional_kwargs.get(CODE_CALLS) or []]


def collect_turn_reply(messages: list[BaseMessage]) -> str:
    """Assemble the user-visible reply from *all* assistant text produced this turn.

    A turn is every message after the last HumanMessage. The model frequently
    bundles substantive answer text into the SAME AIMessage as a tool call (e.g.
    summarizing files while flipping a todo to ``done``), then emits a thin
    closing message once the tool loop settles. Reading only ``messages[-1]``
    therefore drops the real answer and surfaces the closer — the bug behind the
    "content was missing" reports.

    We instead concatenate the text of every AIMessage in the turn span, skipping
    pure tool-call messages (empty text). This is robust to where the model places
    the prose: alongside tool calls, before the closer, or split across several
    assistant turns. Falls back to the last message's text if the span yields
    nothing (e.g. an empty-reply turn whose only content is the fallback message).

    The span is bounded by a turn BOUNDARY human message, not by every human
    message: a steer (F58) arrives mid-turn, and the answer text the model gave
    before it is part of the same reply.
    """
    parts: list[str] = []
    for msg in _latest_turn(messages):
        if isinstance(msg, AIMessage):
            text = extract_text(msg.content).strip()
            if text:
                parts.append(text)
    if parts:
        return "\n\n".join(parts)
    return extract_text(messages[-1].content) if messages else ""


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    context: dict[str, "ContextPin"]
    context_owner: str
    context_reset: bool
    extract_cursor: str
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
    # F09 (Subagents): parent-side ledger of delegated child runs (run_id, agent_id,
    # status, summary). Append+dedupe via _append_runs (ReplaceActiveTools precedent).
    # The parent reads len(subagent_runs) for the per-thread spawn cap; the child
    # never populates it unless it spawns grandchildren (bounded by max_depth). Refs
    # are tiny + JSON-serializable, so checkpoints stay small and survive resume.
    subagent_runs: Annotated[list[dict], _append_runs]
    # @refs / media: user-visible notices for THIS turn (attached files, refusals,
    # stubs, media retries). Reset by each turn's invoke input; writers append by
    # returning the old list plus theirs. The TUI renders new entries from
    # `values` snapshots; -p prints them to stderr.
    turn_notices: list[str]
    # F58 (session queue): the tokens of the steers this turn's agent steps
    # delivered. Written by `agent_node` in the same update as the steer messages
    # and read once the turn has ended (SessionQueue.settle), so delivery is
    # confirmed by token rather than by scanning messages that compaction or a
    # resume could have moved. Plain overwrite, reset by each turn's invoke input
    # alongside turn_notices; a writer appends to the old list and only when it
    # delivered something, so a later step cannot wipe this turn's tokens.
    steers_delivered: list[str]
