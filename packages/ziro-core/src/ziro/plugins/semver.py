"""Semver ranges for the plugin dependency versions (D60).

A dependency declares a version RANGE. The range is matched against the
versions of the dependency's git tags (``<plugin>--v<version>``), so the
installer can pick the highest tag that satisfies it (decision 27).

The grammar:

=======================  ==================================================
``x.y.z``                the exact version
``^x.y.z``               ``>=x.y.z <(x+1).0.0`` (``<0.(y+1).0`` when x is 0,
                         ``<0.0.(z+1)`` when x and y are 0)
``~x.y.z``               ``>=x.y.z <x.(y+1).0``
``x.x`` / ``x.*`` / ``x``   ``>=x.0.0 <(x+1).0.0``
``x.y.x``                ``>=x.y.0 <x.(y+1).0``
``>=x.y.z`` ``>`` ``<=`` ``<`` ``=``   a comparator (``=`` is the exact version)
``a b``                  AND (a space between two comparators)
``a || b``               OR
=======================  ==================================================

A pre-release version (``1.0.0-beta``) satisfies ONLY an exact pin of the
same full version: a range never matches a pre-release.

Import-light (stdlib only).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# A version or range part longer than this is never a version (the text comes from a
# remote's tag names and a manifest: ``int()`` of a 5000 digit string raises).
MAX_VERSION_CHARS = 64

# ``v1.2.3``, ``1.2.3``, ``1.2``, ``1`` (a missing part is 0), with an optional
# pre-release and build suffix.
_VERSION_RE = re.compile(
    r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")
# The parts of a range version: a number or a wildcard (``1``, ``1.2``, ``1.x``).
_RANGE_RE = re.compile(
    r"^v?(\d+|[xX*])(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")

# An operator followed by a space (``>= 1.2.3``, ``^ 1``): the space is dropped.
_OPERATOR_GAP = re.compile(r"(>=|<=|>|<|=|\^|~)\s+")

# A parsed version: (major, minor, patch, prerelease).
Version = tuple[int, int, int, str]
# A comparator: (operator, version).
Comparator = tuple[str, Version]


def parse_version(s: str) -> Version | None:
    """``(major, minor, patch, prerelease)`` of a version string.

    None when the string is not a version. A leading ``v`` is allowed and a
    missing minor or patch part is 0. Never raises.
    """
    text = (s or "").strip()
    if len(text) > MAX_VERSION_CHARS:
        return None
    match = _VERSION_RE.match(text)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2) or 0), int(match.group(3) or 0),
            match.group(4) or "")


def _full(version: Version) -> str:
    """The version as one canonical string (``1.2.3`` / ``1.2.3-beta``)."""
    base = f"{version[0]}.{version[1]}.{version[2]}"
    return f"{base}-{version[3]}" if version[3] else base


def _sort_key(version: Version) -> tuple[int, int, int, int, str]:
    """The sort key of a version: a pre-release sorts BELOW its release."""
    return (version[0], version[1], version[2], 0 if version[3] else 1, version[3])


def _range_parts(text: str) -> tuple[int, int | None, int | None, str] | None:
    """The parts of a range version (``1``, ``1.2``, ``1.x``); None when the text
    is not one. A wildcard part is None."""
    match = _RANGE_RE.match(text) if len(text) <= MAX_VERSION_CHARS else None
    if match is None:
        return None

    def number(raw: str | None) -> int | None:
        if raw is None or raw in ("x", "X", "*"):
            return None
        return int(raw)

    major = number(match.group(1))
    if major is None:
        return None
    return (major, number(match.group(2)), number(match.group(3)), match.group(4) or "")


def _expand_caret(text: str) -> list[Comparator] | None:
    """``^x.y.z`` -> the two comparators of the caret range."""
    parts = _range_parts(text)
    if parts is None:
        return None
    major, minor, patch, pre = parts
    low: Version = (major, minor or 0, patch or 0, pre)
    if major > 0:
        high: Version = (major + 1, 0, 0, "")
    elif minor is None:
        high = (1, 0, 0, "")
    elif minor > 0:
        high = (0, minor + 1, 0, "")
    elif patch is None:
        high = (0, 1, 0, "")
    else:
        high = (0, 0, patch + 1, "")
    return [(">=", low), ("<", high)]


def _expand_tilde(text: str) -> list[Comparator] | None:
    """``~x.y.z`` -> the two comparators of the tilde range."""
    parts = _range_parts(text)
    if parts is None:
        return None
    major, minor, patch, pre = parts
    low: Version = (major, minor or 0, patch or 0, pre)
    high: Version = (major + 1, 0, 0, "") if minor is None else (major, minor + 1, 0, "")
    return [(">=", low), ("<", high)]


def _expand_bare(text: str) -> list[Comparator] | None:
    """A version without an operator: an exact pin, or a wildcard range."""
    parts = _range_parts(text)
    if parts is None:
        return None
    major, minor, patch, pre = parts
    if minor is None:  # "1", "1.x", "1.*"
        return [(">=", (major, 0, 0, "")), ("<", (major + 1, 0, 0, ""))]
    if patch is None:  # "1.2", "1.2.x"
        return [(">=", (major, minor, 0, "")), ("<", (major, minor + 1, 0, ""))]
    return [("=", (major, minor, patch, pre))]


def _expand(token: str) -> list[Comparator] | None:
    """The comparators of one range token (None when the token is not a range).

    An empty token (the ``*`` wildcard) expands to no comparator at all: it
    matches every version.
    """
    text = token.strip()
    if not text or text in ("*", "x", "X"):
        return []
    for operator in (">=", "<=", ">", "<", "="):
        if text.startswith(operator):
            parsed = parse_version(text[len(operator):].strip())
            if parsed is None:
                return None
            return [(operator, parsed)]
    if text.startswith("^"):
        return _expand_caret(text[1:].strip())
    if text.startswith("~"):
        return _expand_tilde(text[1:].strip())
    return _expand_bare(text)


def _compare(version: Version, operator: str, target: Version) -> bool:
    """Whether ``version`` satisfies one comparator."""
    left = _sort_key(version)
    right = _sort_key(target)
    if operator == "=":
        return left == right
    if operator == ">=":
        return left >= right
    if operator == ">":
        return left > right
    if operator == "<=":
        return left <= right
    if operator == "<":
        return left < right
    return False


def _satisfies_alternative(version: Version, alternative: str) -> bool:
    """Whether a version satisfies one alternative of a range (the ``||`` parts)."""
    # ">= 1.2.3" is one comparator: an operator joins the version that follows it
    tokens = _OPERATOR_GAP.sub(r"\1", alternative).split()
    comparators: list[Comparator] = []
    exact: str | None = None
    for token in tokens:
        expanded = _expand(token)
        if expanded is None:
            return False
        if len(expanded) == 1 and expanded[0][0] == "=":
            exact = token
        comparators.extend(expanded)
    if version[3]:
        # A pre-release matches ONLY an exact pin of the same full version: a
        # range never matches a pre-release.
        if len(tokens) != 1 or exact is None:
            return False
        pinned = _expand(exact)
        if not pinned or len(pinned) != 1:
            return False
        return _full(version) == _full(pinned[0][1])
    return all(_compare(version, operator, target) for operator, target in comparators)


def satisfies(version: str, range_: str) -> bool:
    """Whether a version satisfies a version range.

    ``range_`` is one of the forms above (``||`` separates the alternatives, a
    space separates the AND-ed comparators). An empty range matches every
    version. A version that is not a version never matches. Never raises.
    """
    parsed = parse_version(version)
    if parsed is None:
        return False
    text = (range_ or "").strip()
    if not text:
        return True
    if len(text) > 4 * MAX_VERSION_CHARS:
        return False
    for alternative in text.split("||"):
        candidate = alternative.strip()
        if not candidate:
            continue
        if _satisfies_alternative(parsed, candidate):
            return True
    return False


def best_tag(tags: Iterable[str], plugin: str, range_: str) -> str | None:
    """The highest tag of ``plugin`` that satisfies ``range_``.

    The tags are the names ``<plugin>--v<version>``, with or without a
    ``refs/tags/`` prefix (the form ``git ls-remote`` prints). None when no tag
    matches. Never raises.
    """
    prefix = f"{plugin}--v"
    best_name: str | None = None
    best_key: tuple[int, int, int, int, str] | None = None
    for raw in tags:
        name = (raw or "").strip()
        if name.startswith("refs/tags/"):
            name = name[len("refs/tags/"):]
        if not name.startswith(prefix):
            continue
        try:
            parsed = parse_version(name[len(prefix):])
            if parsed is None or not satisfies(name[len(prefix):], range_):
                continue  # a tag that is not a version is skipped, never an error
        except Exception:  # noqa: BLE001 - a hostile tag name must never raise
            continue
        key = _sort_key(parsed)
        if best_key is None or key > best_key:
            best_key = key
            best_name = name
    return best_name
