"""Draft validation before a memory save reaches a provider.

Checks run in a fixed order (lengths, control characters, secret check), and
the return value is the reject reason or ``None`` when the draft is valid. A
model-supplied over-length value is rejected, never cut down.
"""

from __future__ import annotations

import unicodedata

from ziro.memory.provider import MemoryDraft
from ziro.memory.secrets import looks_like_secret

TITLE_MAX_CHARS = 80
DESCRIPTION_MAX_CHARS = 200

_BODY_ALLOWED_CONTROL = frozenset({"\n", "\r", "\t"})


def _has_control(text: str, *, allowed: frozenset[str]) -> bool:
    return any(unicodedata.category(char) == "Cc" and char not in allowed for char in text)


def validate_draft(draft: MemoryDraft, *, max_body_chars: int) -> str | None:
    """Return the reject reason for ``draft``, or ``None`` when it is valid."""
    if len(draft.title) > TITLE_MAX_CHARS:
        return "title longer than 80 characters"
    if len(draft.description) > DESCRIPTION_MAX_CHARS:
        return "description longer than 200 characters"
    if len(draft.body) > max_body_chars:
        return f"body longer than {max_body_chars} characters"
    if _has_control(draft.title, allowed=frozenset()) or _has_control(
        draft.description, allowed=frozenset()
    ):
        return "control characters are not allowed"
    if _has_control(draft.body, allowed=_BODY_ALLOWED_CONTROL):
        return "control characters are not allowed"
    if any(looks_like_secret(part) for part in (draft.title, draft.description, draft.body)):
        return "looks like a secret"
    return None


__all__ = ["DESCRIPTION_MAX_CHARS", "TITLE_MAX_CHARS", "validate_draft"]
