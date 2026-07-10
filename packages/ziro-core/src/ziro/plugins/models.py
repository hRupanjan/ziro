"""Canonical, provider-neutral plugin model (Track J F32)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

GrantKind = Literal["shell_exec", "process_spawn", "permission_widen", "network"]
ComponentKind = Literal["skill", "agent", "command", "hook", "mcp_server"]
SourceKind = Literal["git", "local", "marketplace"]
Scope = Literal["user", "project"]


class Grant(BaseModel):
    """A trust-relevant fact extracted from a component (drives the consent manifest)."""

    kind: GrantKind
    detail: str = ""


class PluginComponent(BaseModel):
    kind: ComponentKind
    name: str
    path: str  # repo-relative source path
    payload: dict = Field(default_factory=dict)  # kind-specific parsed data
    grants: list[Grant] = Field(default_factory=list)


class PluginSource(BaseModel):
    kind: SourceKind
    locator: str  # git url / filesystem path / "marketplace:plugin"
    ref: str | None = None  # pinned commit/tag


class Plugin(BaseModel):
    id: str  # "<marketplace-or-owner>/<name>"
    name: str
    version: str = ""
    source: PluginSource | None = None
    description: str = ""
    author: str = ""
    homepage: str = ""
    components: list[PluginComponent] = Field(default_factory=list)
    trust_hash: str = ""
    scope: Scope = "user"
    enabled: bool = True


class Marketplace(BaseModel):
    name: str
    source: PluginSource
    index: list[dict] = Field(default_factory=list)  # raw marketplace.json plugin entries
