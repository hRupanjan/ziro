"""Draft validation before a memory save reaches a provider.

Checks run in a fixed order (lengths, control characters, secret check), and
the return value is the reject reason or ``None`` when the draft is valid. A
model-supplied over-length value is rejected, never cut down.
"""

from __future__ import annotations

import re
import unicodedata

from ziro.memory.provider import MemoryDraft
from ziro.memory.secrets import looks_like_secret

TITLE_MAX_CHARS = 80
DESCRIPTION_MAX_CHARS = 200

NAME_MAX_CHARS = 64

_BODY_ALLOWED_CONTROL = frozenset({"\n", "\r", "\t"})
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Cc plus the Unicode line and paragraph separators, which str.splitlines()
# treats as line breaks (frontmatter is parsed with it).
_LINE_BREAKING = frozenset({"Cc", "Zl", "Zp"})


def _has_control(text: str, *, allowed: frozenset[str]) -> bool:
    return any(unicodedata.category(char) in _LINE_BREAKING and char not in allowed for char in text)


def validate_draft(draft: MemoryDraft, *, max_body_chars: int) -> str | None:
    """Return the reject reason for ``draft``, or ``None`` when it is valid."""
    if len(draft.title) > TITLE_MAX_CHARS:
        return "title longer than 80 characters"
    if len(draft.description) > DESCRIPTION_MAX_CHARS:
        return "description longer than 200 characters"
    if len(draft.body) > max_body_chars:
        return f"body longer than {max_body_chars} characters"
    if not draft.body.strip():
        return "empty body"
    name = draft.name or ""
    if any(_has_control(part, allowed=frozenset()) for part in (draft.title, draft.description, name)):
        return "control characters are not allowed"
    if _has_control(draft.body, allowed=_BODY_ALLOWED_CONTROL):
        return "control characters are not allowed"
    if name and (len(name) > NAME_MAX_CHARS or _NAME.fullmatch(name) is None):
        return f"name must be 1-{NAME_MAX_CHARS} characters of letters, digits, '.', '_' or '-'"
    if any(looks_like_secret(part) for part in (draft.title, draft.description, name, draft.body)):
        return "looks like a secret"
    return None


__all__ = ["DESCRIPTION_MAX_CHARS", "NAME_MAX_CHARS", "TITLE_MAX_CHARS", "validate_draft"]
