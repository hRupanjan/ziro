"""Running-summary builder (Factory pattern, matching the codebase).

Folding ``existing_summary + dropped`` is what makes it a *running* summary:
each compaction extends the prior one, since the raw messages are already gone.

The summarizer **must** use a clean, tool-free LLM (see
``ziro.core.config.get_summary_llm``). A tool-bound LLM can emit tool calls
instead of prose; the reasoning-configured ``get_llm()`` adds latency the
summary doesn't need.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from langchain_core.messages import BaseMessage

from ziro.compaction.models import CompactionConfig
from ziro.io.media_filter import media_description
from ziro.graph.state import extract_text, is_step_limit_notice, is_synthetic_human

SUMMARY_PROMPT = """\
You are compacting a conversation to fit a context budget.
Update the running summary so a future assistant turn retains all decisions,
facts, user goals, open questions, and tool outcomes needed to continue.
Be faithful and concise; do not invent. Preserve names, IDs, numbers, file paths.

Existing summary (may be empty):
{summary}

New messages to fold in:
{transcript}

Return the updated summary only."""

# Map LangChain message types → readable role labels for the transcript.
_ROLE = {"human": "User", "ai": "Assistant", "tool": "Tool", "system": "System"}


def _render_transcript(messages: Sequence[BaseMessage]) -> str:
    lines: list[str] = []
    for m in messages:
        if is_step_limit_notice(m) or is_synthetic_human(m):
            continue  # never reaches the model, by either route
        role = _ROLE.get(getattr(m, "type", ""), getattr(m, "type", "msg").title())
        text = extract_text(m.content)
        if media := media_description(m.content):
            text = f"{text}\n{media}" if text else media
        tool_calls = getattr(m, "tool_calls", None)
        if tool_calls:
            calls = "; ".join(
                f"{c.get('name')}({c.get('args')})" for c in tool_calls
            )
            text = (text + "\n" if text else "") + f"[tool_calls: {calls}]"
        lines.append(f"{role}: {text}".rstrip())
    return "\n".join(lines)


FOCUS_LINE = "The user asked the summary to focus on: {instructions}\n\n"


class SummarizeFn(Protocol):
    """Two-argument test doubles stay valid: ``instructions`` is passed only when non-empty."""

    def __call__(self, existing_summary: str, dropped: Sequence[BaseMessage], instructions: str = "") -> str: ...


def make_summarizer(summary_llm, cfg: CompactionConfig) -> SummarizeFn:
    """Return a ``summarize(existing_summary, dropped, instructions="") -> new_summary`` runnable.

    ``summary_llm`` is a plain (tool-free, reasoning-off) chat model. If the
    model wraps the summary in preface text, we still treat the whole return as
    the new summary — the faithful-only prompt minimizes this.
    """

    def summarize(existing_summary: str, dropped: Sequence[BaseMessage], instructions: str = "") -> str:
        transcript = _render_transcript(dropped)
        prompt = SUMMARY_PROMPT.format(
            summary=existing_summary or "(none)",
            transcript=transcript,
        )
        if instructions.strip():  # user-typed `/compact <instructions>`, appended after format() so braces stay literal
            tail = "Return the updated summary only."
            prompt = prompt[: -len(tail)] + FOCUS_LINE.format(instructions=instructions.strip()) + tail
        response = summary_llm.invoke(prompt)
        new_summary = extract_text(getattr(response, "content", response)).strip()
        return new_summary or existing_summary

    return summarize
