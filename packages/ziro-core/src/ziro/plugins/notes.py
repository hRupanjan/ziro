"""The shared vocabulary of the plugin import notes.

``Plugin.import_errors`` carries every note a user sees about a plugin. Most of
them are problems, but a few are INFORMATIONAL: they describe a plugin that is
otherwise fine (its Node packages are not installed yet, the marketplace root's
default ``skills/`` folder was ignored because the entry lists the skills it
wants). An informational note never makes a plugin look like it "loaded
nothing", so discovery ignores it in that check: a plugin whose only note is
informational is a plugin that works, not a broken one.
"""

from __future__ import annotations

NODE_NOTE = "dependencies not installed"
"""The note of a plugin whose Node packages are not installed (D60, D93)."""

ROOT_SKILLS_NOTE = (
    "the marketplace root's default skills are ignored because the entry lists skills"
)
"""The note of a marketplace-root entry whose declared skills replace the default ones (K10)."""

NO_SKILLS_NOTE = "the entry lists no usable skills"
"""The note of a marketplace-root entry whose declared skills yielded nothing (K10)."""

INFORMATIONAL_NOTES: frozenset[str] = frozenset({NODE_NOTE, ROOT_SKILLS_NOTE})
"""The notes that describe a plugin that is otherwise fine."""


def is_informational(note: str) -> bool:
    """Whether a note only describes the state of an otherwise fine plugin."""
    return note in INFORMATIONAL_NOTES
