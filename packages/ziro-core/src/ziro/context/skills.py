"""The ``skills`` context provider (C2 slot): a non-legacy agent's skill catalog
rider for the context channel (embeddable sources 4.3).

``SkillsContextProvider`` renders one ``SkillsSnapshot`` per turn from the run
config's library (so a scoped child gets its own view) and returns it as a
``SkillsContextSnapshot``. That subclass also carries the resolved mode, so a
later turn can rebuild the exact previous ``SkillsSnapshot`` from the stored pin
and delegate to its id-level ``diff``. Legacy agents (the CLI) return ``None``
and see no new context at all.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal, cast

from ziro.context.types import ContextSnapshot, TurnContext
from ziro.sources.snapshot import ResolvedMode, SkillsSnapshot

_NonLegacy = Literal["auto", "catalog", "search"]


@dataclass(frozen=True)
class SkillsContextSnapshot(ContextSnapshot):
    """A skills pin: the ``ContextSnapshot`` fields plus the resolved mode, which
    the pin's text does not carry (an empty library renders one text in every
    mode)."""

    mode: ResolvedMode = "catalog"

    def diff(self, prev: ContextSnapshot | None) -> str | None:
        previous = (
            SkillsSnapshot(
                prev.version,
                SkillsSnapshot.mode_of_text(prev.text),
                prev.text,
                frozenset(prev.ids or ()),
            )
            if prev is not None
            else None
        )
        current = SkillsSnapshot(
            self.version, self.mode, self.text, frozenset(self.ids or ())
        )
        return current.diff(previous)


class SkillsContextProvider:
    key = "skills"
    order = 30

    async def snapshot(self, turn: TurnContext) -> ContextSnapshot | None:
        discovery = getattr(turn.profile, "skill_discovery", "legacy")
        if discovery not in ("auto", "catalog", "search"):
            # "legacy" (the CLI default) or an unknown mode: no skills context.
            return None
        mode = cast("_NonLegacy", discovery)
        from ziro.rag.retriever import resolve_skill_library

        cfg = turn.config.get("configurable") or {}
        library = resolve_skill_library(turn.config)

        def _build() -> "SkillsSnapshot":
            # Both the plugin-state reads and the library build touch disk: off the loop.
            try:
                from ziro.plugins.discovery import active_ids_from_configurable

                active: set[str] | None = active_ids_from_configurable(cfg)
            except Exception:  # noqa: BLE001 -- fails open (no plugin filter), like the retriever; load_skill still blocks per call
                active = None
            return library.context_snapshot(
                cfg.get("scoped_skills") or None,
                mode,
                turn.profile.skill_catalog_limits,
                active,
            )

        snap = await asyncio.to_thread(_build)
        return SkillsContextSnapshot(
            key=self.key,
            version=snap.version,
            text=snap.text,
            ids=tuple(sorted(snap.ids)),
            mode=snap.mode,
        )
