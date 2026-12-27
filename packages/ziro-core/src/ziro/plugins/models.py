"""Canonical, provider-neutral plugin model (Track J F32)."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


class PluginDependency(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    marketplace: str = ""
    version: str = ""

    def label(self) -> str:
        return f"{self.name}@{self.marketplace}" if self.marketplace else self.name


_DEP_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}")  # one safe segment: no "/", "..", control chars
_DEP_VERSION = re.compile(r"[0-9A-Za-z.^~<>=*|, +-]{0,64}")  # a semver range, never control chars
MAX_DEPENDENCIES = 64
MAX_NOTES = 200  # import notes kept per plugin; the rest are counted in one closing line


def parse_dependencies(raw: object) -> tuple[list[PluginDependency], list[str]]:
    """``dependencies`` from a manifest: ``name``, ``name@market`` or ``{name, marketplace?, version?}``.
    Names become plugin ids, so each must be one safe segment. Never raises."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["dependencies must be an array"]
    deps: list[PluginDependency] = []
    errors: list[str] = []
    if len(raw) > MAX_DEPENDENCIES:
        errors.append(f"dependencies has more than {MAX_DEPENDENCIES} entries; the rest are ignored")
        raw = raw[:MAX_DEPENDENCIES]
    seen: set[tuple[str, str]] = set()
    for item in raw:
        name, market, version = None, "", ""
        if isinstance(item, str):
            name, _, market = item.partition("@")
        elif isinstance(item, dict):
            name, market, version = item.get("name"), item.get("marketplace") or "", item.get("version") or ""
        if (isinstance(name, str) and isinstance(market, str) and isinstance(version, str)
                and _DEP_ID.fullmatch(name) and (not market or _DEP_ID.fullmatch(market))
                and _DEP_VERSION.fullmatch(version)):
            if (name, market) not in seen:
                seen.add((name, market))
                deps.append(PluginDependency(name=name, marketplace=market, version=version))
        else:
            errors.append(f"dependencies entry is invalid: {json.dumps(item[:80] if isinstance(item, str) else item if isinstance(item, (int, float, bool, type(None))) else repr(item)[:80])[:80]}")
    return deps, errors


def cap_notes(notes: list[str]) -> list[str]:
    """``notes`` limited to ``MAX_NOTES`` entries, the last one counting what was left out."""
    if len(notes) <= MAX_NOTES:
        return notes
    return [*notes[:MAX_NOTES - 1], f"{len(notes) - MAX_NOTES + 1} more notes not shown"]


def add_note(plugin: "Plugin", note: str) -> None:
    """Append a runtime note once, and never past the cap."""
    if note not in plugin.import_errors and len(plugin.import_errors) < MAX_NOTES:
        plugin.import_errors.append(note)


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
    dependencies: list[PluginDependency] = Field(default_factory=list)
    import_errors: list[str] = Field(default_factory=list)  # visible import notes
    origin: PluginOrigin = "marketplace"
    # the CC marketplace entry (lives outside the plugin tree), bound into the trust hash
    trust_entry: dict[str, object] | None = Field(default=None, exclude=True)
    # the canonical hash of the marketplace SOURCE behind the id ("" for a plugin with none): options,
    # keyring secrets and the data dir belong to (id, origin_key), never to the local marketplace alias
    origin_key: str = Field(default="", exclude=True)
    # found inside a project folder the user has not trusted: off by default, and even a remote server needs consent
    untrusted_project: bool = Field(default=False, exclude=True)


class Marketplace(BaseModel):
    name: str
    source: PluginSource
    index: list[dict] = Field(default_factory=list)  # raw marketplace.json plugin entries
    # the marketplace metadata (K4). Every value comes from an untrusted
    # marketplace.json: the parser bounds and sanitizes them before they land here.
    description: str = ""
    owner: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, object] = Field(default_factory=dict)
    renames: dict[str, str | None] = Field(default_factory=dict)
    force_remove_deleted_plugins: bool = False
    allow_cross_marketplace_dependencies_on: list[str] = Field(default_factory=list)
