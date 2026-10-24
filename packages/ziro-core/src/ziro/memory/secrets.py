"""Narrow secret detector for memory saves.

Reject only: a hit refuses the save, nothing is redacted or rewritten. The
pattern set is deliberately small to keep false positives low. It is
independent of ``hooks/guards.py`` ``_SENSITIVE_REF`` (that one masks
references to sensitive paths in commands).
"""

from __future__ import annotations

import re

_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")

_TOKEN_PREFIX = re.compile(
    r"(?<![A-Za-z0-9_-])(?:sk-ant-|sk-|sk_live_|ghp_|gho_|github_pat_|xox[bp]-|AIza|hf_|gsk_)[A-Za-z0-9_-]{20,}"
)

_AWS_KEY_ID = re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![0-9A-Z])")

_ASSIGNMENT = re.compile(
    r'(?i)\b[A-Z0-9_]*(?:_KEY|_TOKEN|_SECRET|PASSWORD)\s*=\s*["\']?[^\s"\']{16,}'
)

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\.")

_URL_CREDENTIALS = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/:@\"']+:[^\s/:@\"']{8,}@")

_PASSWORD_VALUE = re.compile(r"(?i)\b(?:pwd|password)\s*[=:]\s*[\"']?[^\s;\"']{16,}")

_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{20,}")

_PATTERNS = (
    _PEM_BLOCK,
    _TOKEN_PREFIX,
    _AWS_KEY_ID,
    _ASSIGNMENT,
    _JWT,
    _URL_CREDENTIALS,
    _PASSWORD_VALUE,
    _BEARER,
)


def looks_like_secret(text: str) -> bool:
    """True when ``text`` looks like it carries a credential or private key."""
    return any(pattern.search(text) for pattern in _PATTERNS)


__all__ = ["looks_like_secret"]
