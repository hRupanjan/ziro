"""Memory write scopes and the subagent write ceiling (C3).

``write_kinds`` answers "which scope kinds may this run write" from the run
config and its ``MemoryConfig``; ``child_write_kinds`` computes the ceiling a
parent threads into a child's config. The ceiling mirrors the permission
intersection: a child can only narrow its parent, plus its own ``agent``
scope, which is always writable.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ziro.memory.provider import ScopeKind

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

    from ziro.memory.models import MemoryConfig

ALL_KINDS: tuple[ScopeKind, ...] = ("user", "project", "agent")
_AGENT: ScopeKind = "agent"
_AGENT_ONLY: frozenset[ScopeKind] = frozenset({_AGENT})


def kinds_from(value: object) -> frozenset[ScopeKind]:
    """Narrow a config value to the known scope kinds (unknown entries dropped)."""
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(kind for kind in ALL_KINDS if kind in value)
    return frozenset()


def _top_level_kinds(cfg: MemoryConfig) -> frozenset[ScopeKind]:
    """``cfg.write_scopes`` when set (an empty list means none), else all kinds."""
    return frozenset(ALL_KINDS if cfg.write_scopes is None else cfg.write_scopes)


def write_kinds(config: RunnableConfig, cfg: MemoryConfig) -> frozenset[ScopeKind]:
    """Scope kinds this run may write.

    A top-level run writes ``cfg.write_scopes`` (unset: all kinds; ``[]``:
    none). A child run writes only the ceiling its parent threaded into
    ``configurable["memory_write_kinds"]``, defaulting to its own ``agent``
    scope. Either marker (the ceiling key or ``subagent_depth``) makes a run a
    child, so a missing one fails closed.
    """
    raw_configurable = config.get("configurable")
    configurable: Mapping[str, object] = (
        raw_configurable if isinstance(raw_configurable, Mapping) else {}
    )
    if "memory_write_kinds" not in configurable and configurable.get("subagent_depth") is None:
        return _top_level_kinds(cfg)
    kinds = kinds_from(configurable.get("memory_write_kinds"))
    return kinds or _AGENT_ONLY


def profile_write_kinds(profile: object) -> frozenset[ScopeKind]:
    """A profile's top-level write kinds: its ``write_scopes`` when it can load a
    ``MemoryConfig``, else all kinds (test doubles without the loader)."""
    load = getattr(profile, "load_memory_config", None)
    if callable(load):
        return _top_level_kinds(load())
    return frozenset(ALL_KINDS)


def child_write_kinds(
    child_cfg: MemoryConfig, parent_kinds: frozenset[ScopeKind]
) -> list[ScopeKind]:
    """The write ceiling for a child: its own ``write_scopes`` (default its own
    ``agent`` scope) intersected with the parent's kinds, plus the child's own
    ``agent`` scope. Never wider than the parent."""
    requested = set([_AGENT] if child_cfg.write_scopes is None else child_cfg.write_scopes)
    return sorted((requested & parent_kinds) | {_AGENT})


__all__ = ["ALL_KINDS", "child_write_kinds", "kinds_from", "profile_write_kinds", "write_kinds"]
