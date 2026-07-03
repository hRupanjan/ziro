"""Multi-agent profiles: per-agent config discovery and selection.

Each agent lives in its own folder under ``agents/<agent_id>/`` and carries its
own config set:

    agents/<id>/meta.yaml              # name, description, enabled (per-agent on/off)
    agents/<id>/agent_config.yaml      # persona (system_prompt, soul_prompt, ...)
    agents/<id>/tool_policy.yaml       # core_tools, search_k, max_active, denylist
    agents/<id>/mcp_servers.yaml       # MCP server declarations
    agents/<id>/guardrails_policy.yaml # guardrail backends + rules

Each agent folder is self-contained. If an agent omits a config file, the loader
falls back to a project-root file of the same name when one exists, and otherwise
to built-in defaults (empty persona / default tool policy / no MCP servers /
permissive guardrails). The shipped agents each carry their own full config set.

Per-agent plug-and-play: every agent has its own ``enabled`` flag in ``meta.yaml``.
A disabled agent is hidden from the picker and cannot be selected — turning an
individual agent on or off requires no code changes. ``agents/registry.yaml`` holds
only ``default`` (the agent used when none is named).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from app.core.config import (
    load_agent_config,
    load_compaction_config,
    load_hooks_config,
    load_mcp_config,
    load_tool_policy,
)

if TYPE_CHECKING:
    from app.clarify.models import ClarifyConfig
    from app.compaction.models import CompactionConfig
    from app.core.retry import RetryConfig
    from app.fs.models import FsConfig
    from app.handoff.models import HandoffConfig
    from app.guardrails.models import PolicyConfig
    from app.hooks.models import HooksConfig
    from app.io.attachments import AttachmentConfig
    from app.memory.models import MemoryConfig
    from app.permissions.models import PermissionPolicy
    from app.queue.models import QueueConfig
    from app.subagents.models import SpawnPolicy
    from app.tools.shell_models import ShellConfig
    from app.voice.models import VoiceConfig
    from app.webfetch.models import WebFetchConfig

from app.core.paths import AGENTS_DIR
MANIFEST = AGENTS_DIR / "registry.yaml"
# Subagents are single-file ``*.agent.md`` definitions housed here, kept separate
# from the top-level agent folders. A dot-prefixed dir, so the agent-folder
# enumeration (``all_agent_profiles``) skips it and subagents never appear in the
# top-level picker — they are spawn-only.
SUBAGENTS_DIR = AGENTS_DIR / ".subagents"


@dataclass
class AgentProfile:
    """Resolved configuration source for a single agent.

    ``config_dir is None`` means "use the project-root config files" — a safety
    fallback used only when no agent folders exist. Otherwise config is read from
    ``config_dir`` with per-file fallback to the project root.
    """

    agent_id: str
    name: str
    description: str
    config_dir: Path | None
    enabled: bool = True
    model: str | None = None  # OpenRouter model id; None → OPENROUTER_MODEL env default
    provider: str | None = None  # LLM provider id (app.llm.factory registry); None → "openrouter"
    # Optional per-agent reasoning effort default (high|medium|low|off). None ⇒ the
    # OPENROUTER_REASONING_EFFORT env default. The runtime /think switch overrides it (F15).
    reasoning_effort: str | None = None
    # Single-file subagent definition (``.subagents/<id>.agent.md``). When set, the
    # persona + tool policy are read from this file's frontmatter/body instead of the
    # split YAML files; all other policy files fall back to library defaults.
    agent_md_path: Path | None = None
    # Scoped skill names (subdirs under skills/) declared in the ``*.agent.md``
    # frontmatter. Empty = unscoped. Enforced for *subagents* only: the orchestrator
    # passes this into the child config so the child's search_skills / load_skill_ref
    # see only these skills. The top-level agent loop never sets the scope.
    skills: list[str] = field(default_factory=list)

    def _resolve(self, filename: str) -> Path:
        """Return the per-agent file if present, else the project-root file."""
        if self.config_dir is not None:
            candidate = self.config_dir / filename
            if candidate.exists():
                return candidate
        return Path(filename)

    def load_agent_config(self) -> dict:
        """Persona dict. A single-file ``*.agent.md`` (subagent format) takes
        precedence: its Markdown body becomes ``system_prompt`` and its frontmatter
        ``soul`` becomes ``soul_prompt``. Otherwise the split ``agent_config.yaml``."""
        if self.agent_md_path is not None:
            from app.core.agent_md import parse_agent_md

            frontmatter, body = parse_agent_md(self.agent_md_path)
            cfg: dict = {}
            if body:
                cfg["system_prompt"] = body
            if frontmatter.get("soul"):
                cfg["soul_prompt"] = str(frontmatter["soul"])
            if frontmatter.get("fallback_messages"):
                cfg["fallback_messages"] = frontmatter["fallback_messages"]
            return cfg
        return load_agent_config(self._resolve("agent_config.yaml"))

    def load_tool_policy(self) -> dict:
        """Tool policy. A subagent ``*.agent.md`` declares its allowed surface in
        frontmatter via ``tools`` (qualified names and/or ``ns:*``) and/or
        ``namespaces`` (bare namespace names); both feed ``core_tools`` and are
        expanded against the registry at bind time. Otherwise ``tool_policy.yaml``."""
        if self.agent_md_path is not None:
            from app.core.agent_md import parse_agent_md

            frontmatter, _ = parse_agent_md(self.agent_md_path)
            core = list(frontmatter.get("tools", []) or [])
            core += list(frontmatter.get("namespaces", []) or [])
            return {
                "core_tools": core,
                "search_k": int(frontmatter.get("search_k", 5)),
                "max_active": int(frontmatter.get("max_active", 20)),
                "denylist": list(frontmatter.get("denylist", []) or []),
            }
        return load_tool_policy(self._resolve("tool_policy.yaml"))

    def load_mcp_config(self) -> dict:
        return load_mcp_config(self._resolve("mcp_servers.yaml"))

    def load_policies(self) -> "PolicyConfig":
        from app.guardrails.policy_loader import load_policies

        return load_policies(self._resolve("guardrails_policy.yaml"))

    def load_compaction_config(self) -> "CompactionConfig":
        return load_compaction_config(self._resolve("compaction_policy.yaml"))

    def load_attachment_config(self) -> "AttachmentConfig":
        from app.core.config import load_attachment_config

        return load_attachment_config(self._resolve("attachment_policy.yaml"))

    def load_hooks_config(self) -> "HooksConfig":
        return load_hooks_config(self._resolve("hooks.yaml"))

    def load_permissions(self) -> "PermissionPolicy":
        from app.core.config import load_permissions_policy

        return load_permissions_policy(self._resolve("permissions.yaml"))

    def load_handoff_config(self) -> "HandoffConfig":
        from app.core.config import load_handoff_config

        return load_handoff_config(self._resolve("handoff_policy.yaml"))

    def load_memory_config(self) -> "MemoryConfig":
        from app.core.config import load_memory_config

        return load_memory_config(self._resolve("memory_policy.yaml"))

    def load_retry_config(self) -> "RetryConfig":
        from app.core.config import load_retry_config

        return load_retry_config(self._resolve("meta.yaml"))

    def load_subagent_policy(self) -> "SpawnPolicy":
        from app.core.config import load_subagent_policy

        return load_subagent_policy(self._resolve("subagent_policy.yaml"))

    def load_webfetch_config(self) -> "WebFetchConfig":
        from app.core.config import load_webfetch_config

        return load_webfetch_config(self._resolve("webfetch_policy.yaml"))

    def load_clarify_config(self) -> "ClarifyConfig":
        from app.core.config import load_clarify_config

        return load_clarify_config(self._resolve("clarify_policy.yaml"))

    def load_fs_config(self) -> "FsConfig":
        from app.core.config import load_fs_config

        return load_fs_config(self._resolve("fs_policy.yaml"))

    def load_shell_config(self) -> "ShellConfig":
        from app.core.config import load_shell_config

        return load_shell_config(self._resolve("shell_policy.yaml"))

    def load_voice_config(self) -> "VoiceConfig":
        from app.core.config import load_voice_config

        return load_voice_config(self._resolve("voice_policy.yaml"))

    def load_queue_config(self) -> "QueueConfig":
        from app.core.config import load_queue_config

        return load_queue_config(self._resolve("queue_policy.yaml"))


def _read_manifest() -> dict:
    if not MANIFEST.exists():
        return {}
    with MANIFEST.open() as f:
        return yaml.safe_load(f) or {}


def default_agent_id() -> str:
    return _read_manifest().get("default", "default")


def _root_fallback_profile() -> AgentProfile:
    """Single profile reading project-root config files.

    Used only when no agent folders exist, so the system still runs.
    """
    return AgentProfile(
        agent_id="default",
        name="Default",
        description="Default agent (project-root config files).",
        config_dir=None,
        enabled=True,
    )


def _load_profile_dir(agent_dir: Path) -> AgentProfile:
    meta: dict = {}
    meta_path = agent_dir / "meta.yaml"
    if meta_path.exists():
        with meta_path.open() as f:
            meta = yaml.safe_load(f) or {}
    agent_id = agent_dir.name
    return AgentProfile(
        agent_id=agent_id,
        name=meta.get("name", agent_id),
        description=meta.get("description", ""),
        config_dir=agent_dir,
        enabled=bool(meta.get("enabled", True)),
        model=(meta.get("model") or None),
        provider=(meta.get("provider") or None),
        reasoning_effort=(meta.get("reasoning_effort") or None),
    )


def all_agent_profiles() -> list[AgentProfile]:
    """Every agent folder, regardless of its enabled flag (for management/lookup)."""
    profiles: list[AgentProfile] = []
    if AGENTS_DIR.exists():
        for child in sorted(AGENTS_DIR.iterdir()):
            if child.is_dir() and not child.name.startswith((".", "_")):
                profiles.append(_load_profile_dir(child))
    if not profiles:
        # No agent folders defined → fall back to a single root-config agent.
        profiles.append(_root_fallback_profile())
    return profiles


def list_agent_profiles(include_disabled: bool = False) -> list[AgentProfile]:
    """Selectable agents. Disabled agents are excluded unless ``include_disabled``."""
    profiles = all_agent_profiles()
    if include_disabled:
        return profiles
    return [p for p in profiles if p.enabled]


def get_agent_profile(agent_id: str | None) -> AgentProfile:
    """Resolve a profile by **id or meta.yaml name**, ignoring the enabled flag.

    ``None`` resolves to the manifest default. Selection accepts either the folder
    id (``default``) or the display name from meta.yaml (``Generalist``), matched
    exact-first then case-insensitively — so ``--agent Generalist`` and
    ``/agent default`` both work. Raises if neither matches. The enabled flag is
    enforced by ``select_profile``, not here, so internal callers (graph build
    fallback) can always resolve the default.
    """
    if agent_id is None:
        agent_id = default_agent_id()
    profiles = all_agent_profiles()
    # Exact id → exact name → case-insensitive id/name (id wins on a tie).
    for profile in profiles:
        if profile.agent_id == agent_id:
            return profile
    for profile in profiles:
        if profile.name == agent_id:
            return profile
    key = agent_id.casefold()
    for profile in profiles:
        if profile.agent_id.casefold() == key or profile.name.casefold() == key:
            return profile
    available = ", ".join(f"{p.name} ({p.agent_id})" for p in profiles)
    raise ValueError(f"Unknown agent '{agent_id}'. Available: {available}")


# ---------------------------------------------------------------------------
# Subagent profiles — single-file ``*.agent.md`` in ``.subagents/`` (spawn-only)
# ---------------------------------------------------------------------------

def _load_subagent_md(md_path: Path) -> AgentProfile:
    """Build an ``AgentProfile`` from a standalone ``.subagents/<id>.agent.md``.

    ``config_dir`` is None, so every policy file (guardrails, compaction, mcp, …)
    falls back to library defaults; only the persona, tool surface, and skill scope
    come from the file. ``agent_id`` is the filename without the ``.agent.md`` suffix.
    """
    from app.core.agent_md import parse_agent_md, subagent_id_from_path

    frontmatter, _ = parse_agent_md(md_path)
    agent_id = subagent_id_from_path(md_path)
    return AgentProfile(
        agent_id=agent_id,
        name=frontmatter.get("name", agent_id),
        description=frontmatter.get("description", ""),
        config_dir=None,
        enabled=bool(frontmatter.get("enabled", True)),
        model=(frontmatter.get("model") or None),
        provider=(frontmatter.get("provider") or None),
        reasoning_effort=(frontmatter.get("reasoning_effort") or None),
        agent_md_path=md_path,
        skills=list(frontmatter.get("skills", []) or []),
    )


def all_subagent_profiles() -> list[AgentProfile]:
    """Every ``.subagents/*.agent.md`` definition, regardless of its enabled flag."""
    from app.core.agent_md import find_agent_mds

    return [_load_subagent_md(p) for p in find_agent_mds(SUBAGENTS_DIR)]


def list_subagent_profiles(include_disabled: bool = False) -> list[AgentProfile]:
    """Spawnable subagents. Disabled ones excluded unless ``include_disabled``."""
    profiles = all_subagent_profiles()
    if include_disabled:
        return profiles
    return [p for p in profiles if p.enabled]


def get_subagent_profile(agent_id: str) -> AgentProfile:
    """Resolve a subagent profile by id (ignores the enabled flag). Raises if unknown."""
    for profile in all_subagent_profiles():
        if profile.agent_id == agent_id:
            return profile
    available = ", ".join(p.agent_id for p in all_subagent_profiles()) or "(none)"
    raise ValueError(f"Unknown subagent '{agent_id}'. Available: {available}")


def select_profile(agent_arg: str | None, interactive: bool) -> AgentProfile:
    """Decide which agent to run for a session, enforcing per-agent enable flags.

    - ``agent_arg`` set -> that agent (error if it is disabled).
    - interactive + no arg -> prompt the picker (enabled agents only).
    - non-interactive + no arg -> manifest default (or first enabled if default off).
    """
    enabled = list_agent_profiles()
    if not enabled:
        raise RuntimeError(
            "No agents are enabled. Enable one with: python manage_agents.py enable <id>"
        )

    if agent_arg:
        profile = get_agent_profile(agent_arg)  # accepts id or meta.yaml name
        if not profile.enabled:
            raise ValueError(
                f"Agent '{profile.name}' is disabled. "
                f"Enable it with: python manage_agents.py enable {profile.agent_id}"
            )
        return profile

    if interactive:
        return _prompt_picker(enabled)

    # Non-interactive: prefer the manifest default if it is enabled.
    default_id = default_agent_id()
    for profile in enabled:
        if profile.agent_id == default_id:
            return profile
    fallback = enabled[0]
    print(
        f"[agents] Default agent '{default_id}' is unavailable/disabled; "
        f"using '{fallback.agent_id}'."
    )
    return fallback


def _prompt_picker(enabled: list[AgentProfile]) -> AgentProfile:
    if len(enabled) == 1:
        return enabled[0]
    default_id = default_agent_id()
    print("Available agents:")
    for idx, profile in enumerate(enabled, 1):
        marker = "  (default)" if profile.agent_id == default_id else ""
        desc = f" - {profile.description}" if profile.description else ""
        model = f" (model: {profile.model})" if profile.model else ""
        print(f"  {idx}. {profile.name} [{profile.agent_id}]{marker}{desc}{model}")
    while True:
        try:
            raw = input(f"Select agent [1-{len(enabled)}, Enter={default_id}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return get_agent_profile(default_id)
        if not raw:
            for profile in enabled:
                if profile.agent_id == default_id:
                    return profile
            return enabled[0]
        if raw.isdigit() and 1 <= int(raw) <= len(enabled):
            return enabled[int(raw) - 1]
        # Accept the id or the meta.yaml name (case-insensitive).
        key = raw.casefold()
        for profile in enabled:
            if key in (profile.agent_id.casefold(), profile.name.casefold()):
                return profile
        print("Invalid selection, try again.")
