"""Claude Code plugin agent profiles."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ziro.core.agent_md import AgentDefinition
from ziro.core.agent_profiles import AgentProfile
from ziro.memory.scopes import AgentMemory
from ziro.plugins.model_map import cc_effort_to_ziro, cc_model_to_token
from ziro.plugins.tool_map import cc_to_ziro
from ziro.skills.frontmatter import parse_agent_frontmatter
from ziro.spec import PluginConfig


def _plugin_details(agent_id: str) -> tuple[str | None, Path | None, set[str], dict[str, object] | None]:
    """Return owner, root, declared MCP server names and the trust-bound marketplace entry, failing closed."""
    try:
        from ziro.plugins import discovery

        owner = discovery.plugin_subagent_owners().get(agent_id)
        if owner is None:
            return None, None, set(), None
        plugin = next((p for p in discovery._surface_plugins() if p.id == owner), None)
        if plugin is None:
            return owner, None, set(), None
        base = discovery._plugin_dir(plugin)
        servers = {component.name for component in plugin.components if component.kind == "mcp_server"}
        return owner, base, servers, plugin.trust_entry
    except Exception:  # noqa: BLE001 - profile discovery fails closed
        return None, None, set(), None


def agent_shell_allowed(plugin_id: str, gate: PluginConfig | None) -> bool:
    """D94: exact plugin ids or ``"*"`` (no globs) listed in ``agent_shell``."""
    return gate is not None and ("*" in gate.agent_shell or plugin_id in gate.agent_shell)


def cc_memory_scope(value: str | None) -> AgentMemory | None:
    """D99: CC ``memory`` to Ziro's agent scope; ``local`` has no Ziro layer and behaves like ``project``."""
    if value == "user":
        return "user"
    return "project" if value in ("project", "local") else None


def _own_mcp(entries: tuple[str, ...], *, namespace: str, servers: set[str]) -> list[str]:
    """Map CC tool names; only names that came from ``mcp__`` entries may be rewritten onto the plugin's own server."""
    result: list[str] = []
    for entry in entries:
        for name in cc_to_ziro((entry,)):
            parts = name.split(":")
            if entry.startswith("mcp__") and len(parts) == 2 and parts[0] in servers:
                name = f"{namespace}:{name}"
            if name not in result:
                result.append(name)
    return result


def plugin_agent_profile(
    agent_id: str,
    frontmatter: Mapping[str, object],
    *,
    agent_md_path: Path | None,
    definition: AgentDefinition | None,
) -> AgentProfile:
    fm = parse_agent_frontmatter(frontmatter)
    segment = agent_id.split(":", 1)[0]
    owner, base, servers, entry = _plugin_details(agent_id)
    namespace = segment
    tools = None if fm.tools is None else tuple(_own_mcp(fm.tools, namespace=namespace, servers=servers))
    disallowed = tuple(_own_mcp(fm.disallowed_tools, namespace=namespace, servers=servers))
    return AgentProfile(
        agent_id=agent_id,
        name=fm.name or agent_id,
        description=fm.description or f"Agent from {segment} plugin",
        config_dir=None,
        enabled=bool(frontmatter.get("enabled", True)),
        model=cc_model_to_token(fm.model),
        provider=None,
        reasoning_effort=cc_effort_to_ziro(fm.effort),
        agent_md_path=agent_md_path,
        definition=definition,
        omit_agents_md=fm.omit_claude_md,
        plugin_owner=owner or segment,
        plugin_dir=base,
        plugin_entry=entry,
        plugin_tools=tools,
        disallowed_tools=disallowed,
        max_turns=fm.max_turns,
        preload_skills=fm.skills,
        force_background=fm.background,
        color=fm.color,
        auto_compact_window=fm.auto_compact_window,
        agent_memory=cc_memory_scope(fm.memory),
    )
