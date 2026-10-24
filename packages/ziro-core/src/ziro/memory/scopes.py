from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import Scope, ScopeKind
    from ziro.sources import ProfileLike

RESERVED_SEGMENTS: frozenset[str] = frozenset({"_user", "_ws"})
AgentMemory = Literal["user", "project"]


def check_reserved(name: str, what: str) -> None:
    if name in RESERVED_SEGMENTS:
        raise ValueError(f"{what} '{name}' is reserved for memory namespaces")


def agent_scope(configurable: Mapping[str, object], fallback_agent_id: str = "default") -> Scope:
    from ziro.memory.provider import Scope

    user_id_value = configurable.get("user_id")
    user_id = user_id_value if isinstance(user_id_value, str) and user_id_value else "default"
    agent_id_value = configurable.get("flavour") or configurable.get("agent_id") or fallback_agent_id
    agent_id = agent_id_value if isinstance(agent_id_value, str) else fallback_agent_id
    check_reserved(agent_id, "agent or flavour id")
    workspace_value = configurable.get("workspace")
    workspace = workspace_value if isinstance(workspace_value, str) and workspace_value else None
    return Scope("agent", agent_id, user_id, None if configurable.get("agent_memory") == "user" else workspace)


def resolve_scopes(config: RunnableConfig, profile: ProfileLike, cfg: MemoryConfig) -> list[Scope]:
    from ziro.core.paths import workspace_key
    from ziro.memory.provider import Scope

    raw_configurable = config.get("configurable")
    configurable: Mapping[str, object] = raw_configurable if isinstance(raw_configurable, Mapping) else {}
    user_id_value = configurable.get("user_id")
    user_id = user_id_value if isinstance(user_id_value, str) and user_id_value else "default"
    workspace_value = configurable.get("workspace")
    workspace = workspace_value if isinstance(workspace_value, str) and workspace_value else None

    agent_memory = configurable.get("agent_memory")
    scopes = [Scope("user", user_id, user_id)]
    if workspace is not None and cfg.project_memory_enabled:
        scopes.append(Scope("project", workspace_key(Path(workspace)), user_id, workspace))
    agent_id = configurable.get("flavour") or configurable.get("agent_id") or profile.agent_id
    if not isinstance(agent_id, str):
        agent_id = profile.agent_id
    check_reserved(agent_id, "agent or flavour id")
    if agent_memory in ("user", "project"):  # D99: a plugin agent sees only its own agent scope
        scopes = [Scope("agent", agent_id, user_id, None if agent_memory == "user" else workspace)]
    else:
        scopes.append(Scope("agent", agent_id, user_id, workspace))
    return [scope for scope in scopes if cfg.scopes is None or scope.kind in cfg.scopes]


__all__ = ["RESERVED_SEGMENTS", "AgentMemory", "agent_scope", "check_reserved", "resolve_scopes"]
