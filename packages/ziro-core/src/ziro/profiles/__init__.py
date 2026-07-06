"""YAML profiles → ``AgentSpec`` (monorepo phase 3).

``load("researcher")`` resolves an agent id through the layered registry
(authoritative for ``str`` targets — a cwd-relative directory of the same name
can never shadow it); ``load(Path(".../my-agent-folder"))`` reads a
self-contained agent folder (``meta.yaml`` + config YAMLs) directly, and a
``str`` only falls back to that folder branch when it is *not* a known
registry id but does resolve to a directory. Either way the result is a plain
:class:`~ziro.spec.AgentSpec` — "parse YAML → construct spec objects", so the
code-first and YAML config paths bottom out in the same object tree.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Union

if TYPE_CHECKING:
    from ziro.core.agent_profiles import AgentProfile
    from ziro.spec import AgentSpec

__all__ = ["load", "from_profile"]


def _profile_from_folder(p: Path) -> "AgentProfile":
    from ziro.core.agent_profiles import AgentProfile

    import yaml

    meta: dict = {}
    meta_path = p / "meta.yaml"
    if meta_path.exists():
        with meta_path.open() as f:
            meta = yaml.safe_load(f) or {}
    return AgentProfile(
        agent_id=p.name,
        name=str(meta.get("name", p.name)),
        description=str(meta.get("description", "")),
        config_dir=p,
        enabled=bool(meta.get("enabled", True)),
        model=meta.get("model") or None,
        provider=meta.get("provider") or None,
        reasoning_effort=meta.get("reasoning_effort") or None,
    )


def _profile_for(target: Union[str, Path]) -> "AgentProfile":
    from ziro.core.agent_profiles import get_agent_profile

    if isinstance(target, Path):
        return _profile_from_folder(target)

    # str target: the layered registry is authoritative — a cwd-relative
    # directory of the same name must never shadow a known agent id. Only
    # fall back to the folder branch when the id is genuinely unknown.
    try:
        return get_agent_profile(target)
    except ValueError:
        p = Path(target)
        if p.is_dir():
            return _profile_from_folder(p)
        raise


def from_profile(profile: "AgentProfile") -> "AgentSpec":
    """Parse an ``AgentProfile``'s YAML surfaces into a spec. Surfaces AgentSpec
    does not model (attachments, voice, shell, ...) stay library defaults —
    ``SpecProfile`` serves those; the TUI keeps reading them from the profile."""
    from ziro.spec import AgentSpec, ToolConfig

    cfg = profile.load_agent_config()
    pol = profile.load_tool_policy()
    return AgentSpec(
        name=profile.agent_id,
        description=profile.description,
        llm=profile.model,
        system_prompt=cfg.get("system_prompt"),
        soul_prompt=cfg.get("soul_prompt"),
        intro=cfg.get("intro"),
        fallback_messages=tuple(cfg.get("fallback_messages", []) or []),
        tools=ToolConfig(
            core=tuple(pol.get("core_tools", [])),
            search_k=int(pol.get("search_k", 5)),
            max_active=int(pol.get("max_active", 20)),
            denylist=tuple(pol.get("denylist", []) or []),
        ),
        guardrail_policy=profile.load_policies(),
        compaction=profile.load_compaction_config(),
        permissions=profile.load_permissions(),
        subagents=profile.load_subagent_policy(),
        mcp_servers=dict(profile.load_mcp_config().get("servers", {})),
        hooks=profile.load_hooks_config(),
        reasoning_effort=profile.reasoning_effort,
    )


def load(agent_id_or_path: Union[str, Path]) -> "AgentSpec":
    return from_profile(_profile_for(agent_id_or_path))
