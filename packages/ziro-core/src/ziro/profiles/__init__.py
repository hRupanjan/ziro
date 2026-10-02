"""YAML profiles → ``AgentSpec`` (monorepo phase 3).

``load("researcher")`` resolves an agent id through the layered registry
(authoritative for ``str`` targets — a cwd-relative directory of the same name
can never shadow it); ``load(Path(".../my-agent-folder"))`` reads a
self-contained agent folder (``meta.yaml`` + config YAMLs) directly, and a
``str`` only falls back to that folder branch when it is *not* a known
registry id but does resolve to a directory. Either way the result is a plain
:class:`~ziro.spec.AgentSpec` — "parse YAML → construct spec objects", so the
code-first and YAML config paths bottom out in the same object tree.

The folder form is **self-contained**: every config file is read from that
folder only (or the underlying loader's library default when the file is
absent) — there is no layered-registry fallback, so a folder that happens to
share a name with a shipped agent (e.g. ``researcher``) never inherits that
shipped agent's permissions/subagent policy/hooks. A path that does not exist
(or is not a directory) raises rather than silently serving a defaults-only
profile.

``load()`` is also flavour-independent: it snapshots, clears, and restores the
process-global active flavour around resolution, so the loaded spec never
bakes in whichever flavour happens to be active in the calling process.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Union

if TYPE_CHECKING:
    from ziro.core.agent_models import PersonaConfig, ToolPolicy
    from ziro.tools.mcp_models import McpSelector
    from ziro.compaction.models import CompactionConfig
    from ziro.core.agent_profiles import AgentProfile
    from ziro.guardrails.models import PolicyConfig
    from ziro.hooks.models import HooksConfig
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.spec import AgentSpec
    from ziro.subagents.models import SpawnPolicy

__all__ = ["load", "from_profile"]


class _FolderProfile:
    """Self-contained profile for the ``load(Path)`` folder branch.

    Reads each config file from the given folder ONLY, via the same
    ``ziro.core.config``/``ziro.guardrails.policy_loader`` loaders
    ``AgentProfile`` uses — a missing file degrades to that loader's library
    default (never a layered-registry fallback, and never a flavour overlay).
    Exposes exactly the attribute/method surface ``from_profile`` consumes.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        from ziro.core.agent_models import parse_meta
        from ziro.core.agent_profiles import _read_yaml

        meta_path = folder / "meta.yaml"
        raw = _read_yaml(meta_path) if meta_path.exists() else None
        meta = parse_meta(raw, source=str(meta_path))
        self.agent_id = folder.name
        self.name = meta.name or folder.name
        self.description = meta.description
        self.enabled = meta.enabled
        self.model = meta.model
        self.provider = meta.provider
        self.reasoning_effort = meta.reasoning_effort

    def _path(self, filename: str) -> Path:
        return self._folder / filename

    def load_agent_config(self) -> "PersonaConfig":
        from ziro.core.config import load_agent_config

        return load_agent_config(self._path("agent_config.yaml"))

    def load_tool_policy(self) -> "ToolPolicy":
        from ziro.core.config import load_tool_policy

        return load_tool_policy(self._path("tool_policy.yaml"))

    def load_mcp_config(self) -> "McpSelector":
        from ziro.core.config import load_mcp_config

        return load_mcp_config(self._path("mcp_servers.yaml"))

    def load_policies(self) -> "PolicyConfig":
        from ziro.guardrails.policy_loader import load_policies

        return load_policies(self._path("guardrails_policy.yaml"))

    def load_compaction_config(self) -> "CompactionConfig":
        from ziro.core.config import load_compaction_config

        return load_compaction_config(self._path("compaction_policy.yaml"))

    def load_permissions(self) -> "PermissionPolicy":
        from ziro.core.config import load_permissions_policy

        return load_permissions_policy(self._path("permissions.yaml"))

    def load_subagent_policy(self) -> "SpawnPolicy":
        from ziro.core.config import load_subagent_policy

        return load_subagent_policy(self._path("subagent_policy.yaml"))

    def load_hooks_config(self) -> "HooksConfig":
        from ziro.core.config import load_hooks_config

        return load_hooks_config(self._path("hooks.yaml"))

    def load_memory_config(self) -> "MemoryConfig":
        from ziro.core.config import load_memory_config

        return load_memory_config(self._path("memory_policy.yaml"))


# Either a real ``AgentProfile`` (str/registry branch) or the self-contained
# ``_FolderProfile`` (Path/folder branch) — ``from_profile`` only relies on
# the shared duck-typed surface both expose.
_AnyProfile = Union["AgentProfile", _FolderProfile]


def _profile_from_folder(p: Path) -> _FolderProfile:
    if not p.is_dir():
        raise FileNotFoundError(f"Agent folder not found: {p}")
    return _FolderProfile(p)


def _profile_for(target: Union[str, Path]) -> _AnyProfile:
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


def from_profile(profile: _AnyProfile) -> "AgentSpec":
    """Parse an ``AgentProfile``'s YAML surfaces into a spec. Surfaces AgentSpec
    does not model (attachments, voice, shell, ...) stay library defaults —
    ``SpecProfile`` serves those; the TUI keeps reading them from the profile.

    ``plugins`` is deliberately in that same left-at-defaults set, even though
    ``AgentSpec`` *does* model it (unlike attachments/voice/shell) — naively
    threading ``profile.load_plugin_config()`` here would be actively dangerous,
    not just an oversight. ``AgentProfile.load_plugin_config()`` returns
    ``PluginConfig()`` (every field unset) when no ``plugin_config.yaml`` exists,
    and threading that would set ``spec.plugins`` to a non-None *unset* config.
    ``SpecProfile.load_plugin_config()`` only substitutes its own SDK
    default-off (``PluginConfig(enabled=False)``) when ``spec.plugins is None``
    — so a threaded-but-unset config would sail through unchanged and invert
    SDK-default-off for every agent loaded via ``ziro.profiles.load()``. Leaving
    ``spec.plugins`` as ``None`` is what keeps that inversion from happening."""
    from ziro.spec import AgentSpec, ToolConfig
    from ziro.tools.mcp_models import server_dicts

    cfg = profile.load_agent_config()
    pol = profile.load_tool_policy()
    return AgentSpec(
        name=profile.agent_id,
        description=profile.description,
        llm=profile.model,
        system_prompt=cfg.system_prompt or None,
        soul_prompt=cfg.soul_prompt or None,
        intro=cfg.intro or None,
        fallback_messages=tuple(cfg.fallback_messages or []),
        tools=ToolConfig(
            core=tuple(pol.core_tools),
            search_k=pol.search_k,
            max_active=pol.max_active,
            denylist=tuple(pol.denylist),
        ),
        guardrail_policy=profile.load_policies(),
        compaction=profile.load_compaction_config(),
        permissions=profile.load_permissions(),
        subagents=profile.load_subagent_policy(),
        mcp_servers=server_dicts(profile.load_mcp_config().servers),
        hooks=profile.load_hooks_config(),
        memory=profile.load_memory_config(),
        reasoning_effort=profile.reasoning_effort,
    )


def load(agent_id_or_path: Union[str, Path]) -> "AgentSpec":
    """Resolve ``agent_id_or_path`` and parse it into an ``AgentSpec``.

    Flavour-independent: the process-global active flavour (if any) is
    snapshotted, cleared for the duration of resolution, and restored
    afterward — so the loaded spec never bakes in a flavour overlay that
    happens to be active in the calling process.
    """
    from ziro.core.flavour_runtime import active_flavour, set_active_flavour

    prev = active_flavour()
    set_active_flavour(None)
    try:
        return from_profile(_profile_for(agent_id_or_path))
    finally:
        set_active_flavour(prev)
