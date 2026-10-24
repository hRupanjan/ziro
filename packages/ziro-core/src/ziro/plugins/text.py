"""Make plugin-controlled strings safe to show in a terminal or prompt."""

from __future__ import annotations

import re

# C0, DEL and C1: ESC/CR/LF/BEL and friends would let a plugin repaint or forge lines.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def printable_ascii(text: str) -> str:
    """Drop control characters, then escape non-ASCII (``\\xe9``, ``\\u202e``)."""
    return _CONTROL.sub("", text).encode("ascii", "backslashreplace").decode("ascii")
