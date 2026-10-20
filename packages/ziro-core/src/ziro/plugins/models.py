"""Canonical, provider-neutral plugin model (Track J F32)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ziro.plugins.user_config import UserConfigOption

GrantKind = Literal["shell_exec", "process_spawn", "permission_widen", "network"]
ComponentKind = Literal[
    "skill",
    "agent",
    "command",
    "hook",
    "mcp_server",
    "lsp_server",
    "output_style",
    "monitor",
    "theme",
    "workflow",
]
PluginOrigin = Literal["marketplace", "inline", "skills-dir", "claude-code"]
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
    display_name: str = ""
    author_email: str = ""
    author_url: str = ""
    license: str = ""
    keywords: list[str] = Field(default_factory=list)
    repository: str = ""
    default_enabled: bool = True
    settings: dict[str, str] = Field(default_factory=dict)
    has_bin: bool = False
    user_config_schema: dict[str, UserConfigOption] = Field(default_factory=dict)
    import_errors: list[str] = Field(default_factory=list)  # visible import notes
    origin: PluginOrigin = "marketplace"
    # the CC marketplace entry (lives outside the plugin tree), bound into the trust hash
    trust_entry: dict[str, object] | None = Field(default=None, exclude=True)


class Marketplace(BaseModel):
    name: str
    source: PluginSource
    index: list[dict] = Field(default_factory=list)  # raw marketplace.json plugin entries
