"""Interactive turn errors. Keep the traceback in the log and one line in the chat."""
from __future__ import annotations

from loguru import logger
from ziro.plugins.text import clean_notice


def turn_error_text(exc: Exception) -> str:
    logger.opt(exception=exc).error("Chat turn failed")
    return " ".join(clean_notice(str(exc)).split()) or type(exc).__name__
