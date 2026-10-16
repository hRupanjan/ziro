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


def write_kinds(config: RunnableConfig, cfg: MemoryConfig) -> frozenset[ScopeKind]:
    """Scope kinds this run may write.

    A top-level run writes ``cfg.write_scopes`` (default: all kinds). A child
    run (``configurable["subagent_depth"]``) writes only the ceiling its parent
    threaded into ``configurable["memory_write_kinds"]``, defaulting to its own
    ``agent`` scope.
    """
    raw_configurable = config.get("configurable")
    configurable: Mapping[str, object] = (
        raw_configurable if isinstance(raw_configurable, Mapping) else {}
    )
    if not configurable.get("subagent_depth"):
        return frozenset(cfg.write_scopes or ALL_KINDS)
    kinds = kinds_from(configurable.get("memory_write_kinds"))
    return kinds or _AGENT_ONLY


def profile_write_kinds(profile: object) -> frozenset[ScopeKind]:
    """A profile's top-level write kinds: its ``write_scopes`` when it can load a
    ``MemoryConfig``, else all kinds (test doubles without the loader)."""
    load = getattr(profile, "load_memory_config", None)
    if callable(load):
        return frozenset(load().write_scopes or ALL_KINDS)
    return frozenset(ALL_KINDS)


def child_write_kinds(
    child_cfg: MemoryConfig, parent_kinds: frozenset[ScopeKind]
) -> list[ScopeKind]:
    """The write ceiling for a child: its own ``write_scopes`` (default its own
    ``agent`` scope) intersected with the parent's kinds, plus the child's own
    ``agent`` scope. Never wider than the parent."""
    requested = set(child_cfg.write_scopes or [_AGENT])
    return sorted((requested & parent_kinds) | {_AGENT})


__all__ = ["ALL_KINDS", "child_write_kinds", "kinds_from", "profile_write_kinds", "write_kinds"]
