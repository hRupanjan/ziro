"""How a marketplace entry names the marketplace root (K10).

One place resolves an entry's ``source``, so the marketplace parser, the skill
scanner and the import rule cannot disagree about which entries point at the
marketplace root itself.

The resolution is the one the marketplace parser uses (a relative source is
resolved against the marketplace base), so EVERY spelling of the root is the
root: ``""``, ``"."``, ``"./"``, ``"local"``, ``"./."`` and the object form
``{"source": "local", "path": "."}``. A rule that decided "is root" from a list
of spellings would miss the others, and a marketplace root that smuggles a
skill past the list its entry declares is exactly what K10 exists to stop.

The base is the marketplace dir for the parser and the plugin tree for the
import: a root entry's tree IS a copy of the base, so the relative resolution
gives the same answer for both.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ziro.core.safepath import UnsafePathError, check_rel_path

ROOT_SOURCE = "./"
"""The canonical spelling of "the marketplace root"."""

# The source kinds that name a path inside the marketplace.
_LOCAL_KINDS: frozenset[str] = frozenset({"", "local"})


def _resolved(path: Path) -> Path | None:
    """The resolved form of a path (None when it cannot be resolved)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):  # a symlink loop, an unreadable parent
        return None


def _relative_target(base: Path, text: str) -> Path | None:
    """The path a relative source names, resolved against ``base``.

    A path the marketplace parser refuses (one that climbs out with ``..``) is
    None: it is never the root."""
    root = _resolved(base)
    if root is None:
        return None
    candidate = Path(text)
    if candidate.is_absolute():
        return _resolved(candidate)
    rel = text.removeprefix("./")
    if not rel:
        return root  # "./" is the base (the marketplace's own spelling)
    try:
        rel = check_rel_path(rel)
    except UnsafePathError:
        return None
    return _resolved(root / rel)


def _string_target(base: Path, raw: str) -> Path | None:
    """The path a string source names.

    The marketplace maps the empty source and the word ``"local"`` onto the
    marketplace base itself; every other string is a path inside it."""
    text = raw.strip()
    if not text or text == "local":
        return _resolved(base)
    return _relative_target(base, text)


def source_resolves_to_root(source: object, base: Path | None) -> bool:
    """Whether an entry's ``source`` names the marketplace base itself.

    ``base`` is the marketplace dir for the parser and the plugin tree for the
    import. Every source kind that is not a path (a git url, an npm package, a
    command) is never the root."""
    if base is None:
        return False
    if isinstance(source, str):
        return _string_target(base, source) == _resolved(base)
    if isinstance(source, Mapping):
        kind = str(source.get("source", "")).strip().lower()
        if kind not in _LOCAL_KINDS:
            return False
        raw = source.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return False
        return _relative_target(base, raw) == _resolved(base)
    return False
