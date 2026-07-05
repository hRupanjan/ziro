"""Automatic conversation compaction (context compaction).

When a turn's request crosses a configurable percentage of the active model's
context window, older messages are folded into a compact *running summary*
(injected into the system prompt) and dropped from the live history via
``RemoveMessage`` — shrinking both the in-flight request and the persisted
checkpoint. Recent messages are always kept verbatim.

The whole feature is gated by ``CompactionConfig.enabled``; flipping it off
restores the un-compacted behaviour exactly.

See ``docs/chat-compression.md`` for the design rationale.
"""

from ziro.compaction.models import CompactionConfig, CompactionResult
from ziro.compaction.node import make_compaction_node, pick_split
from ziro.compaction.summarizer import make_summarizer
from ziro.compaction.tokenizer import count_request_tokens, count_tokens
from ziro.compaction.window import (
    resolve_context_window,
    resolve_output_budget,
    target_tokens,
    trigger_tokens,
    usable_input_budget,
)

__all__ = [
    "CompactionConfig",
    "CompactionResult",
    "make_compaction_node",
    "pick_split",
    "make_summarizer",
    "count_tokens",
    "count_request_tokens",
    "resolve_context_window",
    "resolve_output_budget",
    "usable_input_budget",
    "trigger_tokens",
    "target_tokens",
]
