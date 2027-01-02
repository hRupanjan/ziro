"""The spawn permission ceiling (embeddable sources 5.3).

A subagent evaluates its OWN permission policy, so a HITL-gated parent must never
yield a shell-capable or write-capable child that bypasses its gate. ``SpawnCeiling``
captures the parent's policy (plus its execution-mode overlay) where the parent
graph is built, and the pure ``ceiling_withheld`` verdict runs once per spawn
inside ``run_subagent`` to strip the offending tools from the rights a child may
inherit.

The verdict is fail-closed: loading the parent's durable grants with a broken
store yields NO grants (more withholding), never "no ceiling". Of the tools the
parent holds only the mutating surface is evaluated; a read-only ask-gated one (an MCP
tool under ``mcp_default_ask``) passes through, where the child's own policy still gates
it. A tool the child declares and the parent does NOT hold is always evaluated.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from ziro.permissions.models import PermissionPolicy

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.store.base import BaseStore

    from ziro.modes.models import ModesConfig

# ``ModesConfig.mutating_globs`` default (modes/models.py); spelled out here so a
# profile without a modes config still gets the same surface.
DEFAULT_MUTATING_GLOBS: tuple[str, ...] = ("fs_write:*", "shell:*")


@dataclass(frozen=True)
class SpawnCeiling:
    """The parent's permission surface a spawn is evaluated against: its
    ``PermissionPolicy``, its ``ModesConfig`` (or None), the mutating globs those
    two define, and the agent id its durable grants are keyed on."""

    policy: "PermissionPolicy"
    modes_config: "ModesConfig | None"
    mutating_globs: tuple[str, ...]
    agent_id: str
    denylist: tuple[str, ...] = ()  # the parent's ``tools.denylist``: never handed to a child that declares one


def default_spawn_ceiling() -> SpawnCeiling:
    """The fail-closed default: the library ``PermissionPolicy`` (``shell:*``
    dangerous-default-deny) plus ``fs_write:*`` gated to ask, so neither shell nor
    writes pass; no mode overlay."""
    return SpawnCeiling(
        policy=PermissionPolicy(ask=["fs_write:*"]),
        modes_config=None,
        mutating_globs=DEFAULT_MUTATING_GLOBS,
        agent_id="default",
    )


def build_spawn_ceiling(profile: object) -> SpawnCeiling:
    """Build the ceiling from the parent profile (the ``graph.py`` ``_load_modes``
    pattern: a missing loader degrades to the same default a missing file gives).
    """
    load_permissions = getattr(profile, "load_permissions", None)
    policy: PermissionPolicy = (
        load_permissions() if callable(load_permissions) else default_spawn_ceiling().policy
    )
    load_modes = getattr(profile, "load_modes_config", None)
    modes_config: "ModesConfig | None" = load_modes() if callable(load_modes) else None
    mutating_globs: tuple[str, ...] = (
        tuple(modes_config.mutating_globs) if modes_config else DEFAULT_MUTATING_GLOBS
    )
    agent_id: str = getattr(profile, "agent_id", "default")
    load_tools = getattr(profile, "load_tool_policy", None)
    return SpawnCeiling(
        policy=policy,
        modes_config=modes_config,
        mutating_globs=mutating_globs,
        agent_id=agent_id,
        denylist=tuple(load_tools().denylist) if callable(load_tools) else (),
    )


def ceiling_withheld(
    ceiling: SpawnCeiling,
    qnames: Iterable[str],
    *,
    config: "RunnableConfig",
    source_of: Callable[[str], str],
    thread_grants: set[str],
    durable_grants: set[str],
    session_grants: frozenset[str] = frozenset(),
    not_held: frozenset[str] = frozenset(),
) -> set[str]:
    """The tools the ceiling strips from a spawn's inherited rights.

    A name is withheld when it matches ``mutating_globs`` or the policy's
    ``dangerous_default_deny`` AND its parent verdict (mode overlay included) is
    ``ask`` or ``deny``. Other names the parent holds are never evaluated, so a read-only
    ask-gated tool passes through untouched. ``not_held`` names (declared by the child, not
    held by the parent) are withheld on ``ask`` or ``deny`` whatever they match, and when
    the parent's ``denylist`` names them.
    """
    from ziro.permissions.mode import apply_mode, resolve_spec

    spec = resolve_spec(config, ceiling.modes_config)
    withheld: set[str] = set()
    for qname in qnames:
        if qname in not_held and qname in ceiling.denylist:
            withheld.add(qname)
            continue
        risky = qname in not_held or any(fnmatch.fnmatchcase(qname, g) for g in ceiling.mutating_globs) or any(
            fnmatch.fnmatchcase(qname, g) for g in ceiling.policy.dangerous_default_deny
        )
        if not risky:
            continue
        decision = apply_mode(
            ceiling.policy,
            spec,
            qname,
            source_of(qname),
            set(thread_grants),
            set(durable_grants),
            ceiling.mutating_globs,
            session_grants,
        )
        if decision.action in ("ask", "deny"):
            withheld.add(qname)
    return withheld


def load_parent_durable_grants(
    store: object, config: "RunnableConfig", ceiling: SpawnCeiling
) -> set[str]:
    """The parent's allow-always grants, so an approved tool is honoured at spawn.

    Same key the tool node reads (``graph/nodes.py`` ``perm_agent``): the run
    config's ``user_id``/``agent_id``. Fail-closed: a missing or raising store
    yields NO grants (more withholding), never an error."""
    if store is None:
        return set()
    from ziro.permissions.store import load_durable_grants

    try:
        conf = config.get("configurable") or {}
        user: str = conf.get("user_id", "default")
        agent: str = conf.get("agent_id") or ceiling.agent_id
        return load_durable_grants(cast("BaseStore", store), user, agent)
    except Exception:  # noqa: BLE001 — a broken grants store must not lift the ceiling
        return set()
