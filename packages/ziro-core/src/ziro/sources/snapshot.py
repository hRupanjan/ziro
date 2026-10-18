"""``SkillsSnapshot`` — the frozen skills context value (embeddable sources 4.3).

The skills catalog is delivered through the context channel, not ``BASE_SYSTEM``,
so it can change at turn boundaries without invalidating the prompt cache mid-turn.
``build_skills_snapshot`` renders the value from a library's catalog; ``diff`` is
the change text between two turns (an id diff, or the full text when the resolved
mode flips). Pure and byte-stable: no I/O here.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ziro.sources.skills import SkillMeta

ResolvedMode = Literal["catalog", "search"]

# Descriptions are cut to this many chars in the always-on catalog (5.5).
DESCRIPTION_CUT = 200
_EMPTY_TEXT = "no skills available"
_SEARCH_RE = re.compile(
    r"^\d+ skills available; call search_skills before producing any artifact$"
)


def _search_text(count: int) -> str:
    return f"{count} skills available; call search_skills before producing any artifact"


@dataclass(frozen=True)
class SkillsSnapshot:
    """One turn's pinned view of a skill library: the rendered ``text``, the
    ``mode`` it resolved to, the skill ``ids`` behind it, and a ``version`` the
    context channel stores as the turn pin."""

    version: str
    mode: ResolvedMode
    text: str
    ids: frozenset[str]

    def diff(self, previous: "SkillsSnapshot | None") -> str | None:
        """Change text against the previous turn's snapshot; ``None`` when the
        model needs no new message."""
        if previous is not None and previous.version == self.version:
            return None
        if previous is None or previous.mode != self.mode:
            return self.text
        added = sorted(self.ids - previous.ids)
        removed = sorted(previous.ids - self.ids)
        if not added and not removed:
            return None if self.text == previous.text else self.text
        parts: list[str] = []
        if added:
            parts.append("added: " + ", ".join(added))
        if removed:
            parts.append("removed: " + ", ".join(removed))
        return "skills " + "; ".join(parts)

    @staticmethod
    def mode_of_text(text: str) -> ResolvedMode:
        """Rebuild the resolved mode from a pinned text (the pin stores only the
        rendered line). ``"search"`` iff the text is the search line."""
        return "search" if _SEARCH_RE.match(text) else "catalog"


def build_skills_snapshot(
    library_version: str,
    metas: Sequence["SkillMeta"],
    *,
    view: Collection[str] | None,
    mode: Literal["auto", "catalog", "search"],
    limits: tuple[int, int],
    active_plugin_ids: Collection[str] | None,
) -> SkillsSnapshot:
    """Render one snapshot.

    ``view`` (a scoped child's allowlist) filters first; then plugin-origin
    entries whose owner is in neither ``active_plugin_ids`` nor those ids' last
    ``/`` segments are dropped (skipped entirely when ``active_plugin_ids`` is
    ``None``, meaning "no plugin filter"). ``auto`` resolves to ``catalog`` while
    the library renders within ``limits`` (max skills, max chars), else to
    ``search``; an empty library always renders ``"no skills available"``.
    """
    selected = [m for m in metas if view is None or m.skill_id in view]
    if active_plugin_ids is not None:
        accepted = set(active_plugin_ids) | {
            str(active).rsplit("/", 1)[-1] for active in active_plugin_ids
        }
        selected = [
            m
            for m in selected
            if m.origin != "plugin" or (m.plugin is not None and m.plugin in accepted)
        ]
    ids = frozenset(m.skill_id for m in selected)
    ordered = sorted(selected, key=lambda m: m.skill_id)
    catalog_text = "\n".join(
        f"- {m.skill_id}: {' '.join(m.description.split())[:DESCRIPTION_CUT]}"
        for m in ordered
    )
    resolved: ResolvedMode
    if not selected:
        text = _EMPTY_TEXT
        if mode == "auto":
            resolved = "catalog"
        else:
            resolved = mode
    elif mode == "catalog" or (
        mode == "auto" and len(selected) <= limits[0] and len(catalog_text) <= limits[1]
    ):
        resolved = "catalog"
        text = catalog_text
    else:
        resolved = "search"
        text = _search_text(len(selected))
    version = hashlib.sha1(
        "\x00".join([library_version, resolved, *sorted(ids)]).encode()
    ).hexdigest()
    return SkillsSnapshot(version=version, mode=resolved, text=text, ids=ids)
