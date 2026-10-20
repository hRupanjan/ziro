"""MessageDisplay (D78): a hook may rewrite the final answer as the user sees it. The stored message, the
checkpoint and the model keep the original; only what a front-end prints changes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from loguru import logger

from ziro.hooks.models import HookEvent, hook_context

if TYPE_CHECKING:
    from ziro.hooks.runner import HookRunner

MAX_DISPLAY_CHARS = 100_000  # a replacement is plugin text; a hook cannot flood the terminal


def _clean(text: str) -> str:
    """`printable_ascii` per line and tab-separated cell, so the reply keeps its layout (newlines, tabs in code and
    tables) but a plugin cannot inject escape sequences."""
    from ziro.plugins.text import printable_ascii

    return "\n".join("\t".join(printable_ascii(cell) for cell in line.split("\t")) for line in text.split("\n"))[:MAX_DISPLAY_CHARS]


def display_text(
    runner: "HookRunner | None", config: Mapping[str, object], reply: str, *, message_id: str, turn_id: str,
) -> str:
    """The text to print for ``reply``. Sync: callers run it with ``asyncio.to_thread``. Never raises."""
    if runner is None or not reply:
        return reply
    try:
        ctx = hook_context(HookEvent.message_display, config, event_data={
            "index": 0, "final": True, "delta": reply, "turn_id": turn_id, "message_id": message_id})
        payload = runner.run(HookEvent.message_display, ctx).payload
        shown = payload.get("display_content") if isinstance(payload, dict) else None
        cleaned = _clean(shown) if isinstance(shown, str) else ""
        return cleaned if cleaned.strip() else reply  # an empty replacement is no change, in the TUI and `-p` alike
    except Exception as exc:  # noqa: BLE001 - a display hook never costs the user the answer
        logger.debug("message display hook failed: {}", type(exc).__name__)
        return reply
