"""Optional wall-clock budget for one run, shown to the model on every call.

``ZIRO_TIME_BUDGET`` (seconds) is set by whoever runs ziro under a deadline, such
as a benchmark harness. Unset, nothing is added, so chat sessions are unchanged.
The note rides as the LAST message of the request, never in the system prompt, so
the cached prompt prefix stays intact.
"""

from __future__ import annotations

import os
import time

from loguru import logger

# shortcut: the clock starts when the graph module loads, a few seconds after the
# process starts; a harness passes its limit minus a margin to cover that.
_START = time.monotonic()
_FINISH_SHARE = 0.2  # under this share of the budget left, tell the model to wrap up
_warned = False


def _budget_s() -> float | None:
    global _warned
    raw = os.environ.get("ZIRO_TIME_BUDGET", "").strip()
    if not raw:
        return None
    try:
        budget = float(raw)
    except ValueError:
        budget = 0.0
    if budget <= 0:
        if not _warned:
            _warned = True
            logger.warning("ZIRO_TIME_BUDGET={!r} is not a positive number of seconds; ignored", raw)
        return None
    return budget


def time_left_note(now: float | None = None) -> str | None:
    """The line to show the model, or None when no budget is set."""
    budget = _budget_s()
    if budget is None:
        return None
    left = budget - ((time.monotonic() if now is None else now) - _START)
    mins, total = max(0, int(left // 60)), max(1, round(budget / 60))
    if left <= budget * _FINISH_SHARE:
        return (
            f"[Time left: {mins} of {total} min. Finish now: make sure your change is in "
            "place, run one focused check, then stop.]"
        )
    return f"[Time left: {mins} of {total} min.]"
