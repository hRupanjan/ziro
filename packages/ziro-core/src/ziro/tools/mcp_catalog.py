"""Shared MCP server catalog (config consolidation, Phase 4).

Native MCP server *definitions* + tokens are a workspace/instance resource, not
persona: they live once in the ``mcp.servers`` map of a layer-root
``settings.yaml`` (merged project > user > bundled), and the per-agent ``mcp``
section is demoted to a **selector** (``enable``/``deny`` globs over catalog ids)
plus optional inline private ``servers``. ``resolve_agent_mcp`` expands the
selector against the catalog before the existing plugin merge; the manager is
untouched.

Non-breaking: with no catalog, an agent's inline ``servers`` resolve exactly as
its old ``mcp_servers.yaml`` did.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

import fnmatch

import yaml

from ziro.core.agent_profiles import _is_within, _untrusted_project_ziro
from ziro.core.paths import resolve_config_layers


def load_mcp_catalog() -> dict[str, dict]:
    """The merged ``mcp.servers`` catalog across layers (``{id: server_cfg}``),
    project overriding user overriding bundled, with tokens interpolated. The
    whole catalog from an **untrusted** project layer is skipped, mirroring the
    ``mcp_servers.yaml`` trust gate (a project cannot add a server, stdio or http,
    until trusted)."""
    untrusted = _untrusted_project_ziro()
    merged: dict[str, dict] = {}
    for layer in reversed(resolve_config_layers()):  # bundled → user → project
        if untrusted is not None and _is_within(layer, untrusted):
            continue
        path = layer / "settings.yaml"
        if not path.exists():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        servers = (doc.get("mcp") or {}).get("servers")
        if isinstance(servers, dict):
            merged.update(servers)  # project last wins per id
    if not merged:
        return {}
    # Reuse the loader's token interpolation (path tokens + ${ENV}) by feeding the
    # merged servers back through it.
    from ziro.core.config import load_mcp_config
    from ziro.tools.mcp_models import server_dicts

    return server_dicts(load_mcp_config(data={"servers": merged}).servers)


def resolve_agent_mcp(profile) -> dict:
    """The effective ``{"servers": {...}}`` for an agent: catalog entries its
    ``enable``/``deny`` selector matches, plus its inline private ``servers``
    (inline wins an id clash). An agent with no ``enable`` pulls nothing from the
    catalog, so no agent silently fans out to every server on the machine."""
    from ziro.tools.mcp_models import server_dicts

    catalog = load_mcp_catalog()
    agent = profile.load_mcp_config()
    selected: dict[str, dict] = {}
    if agent.enable:
        for cid, cfg in catalog.items():
            if any(fnmatch.fnmatch(cid, g) for g in agent.enable) and not any(
                fnmatch.fnmatch(cid, g) for g in agent.deny
            ):
                selected[cid] = cfg
    return {"servers": {**selected, **server_dicts(agent.servers)}}
