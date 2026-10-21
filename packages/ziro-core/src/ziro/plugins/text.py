"""Make plugin-controlled strings safe to show in a terminal or prompt."""

from __future__ import annotations

import re

# C0, DEL and C1: ESC/CR/LF/BEL and friends would let a plugin repaint or forge lines.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

# A line that opens with '#' could forge a prompt section ('## Mode', '## Output
# style'), so a plugin-controlled line may not.
_HEADING = re.compile(r"(?m)^(\s*)#")


def printable_ascii(text: str) -> str:
    """Drop control characters, then escape non-ASCII (``\\xe9``, ``\\u202e``)."""
    return _CONTROL.sub("", text).encode("ascii", "backslashreplace").decode("ascii")


def escape_headings(text: str) -> str:
    """Escape a leading '#' on every line, so plugin text cannot forge a section."""
    return _HEADING.sub(r"\1\\#", text)


def prompt_block(label: str, body: str) -> str:
    """Frame plugin-provided text for the model.

    The label says where the text comes from and what it is for; the body is
    escaped so it cannot forge a prompt section (the same rule the hook text
    follows in ``ziro.context.providers``)."""
    return f"{label}\n{escape_headings(body)}"
