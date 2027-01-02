"""Multi-agent profiles: per-agent config discovery and selection.

Each agent lives in its own folder under ``agents/<agent_id>/`` and carries its
own config set:

    agents/<id>/meta.yaml              # name, description, enabled (per-agent on/off)
    agents/<id>/agent_config.yaml      # persona (system_prompt, soul_prompt, ...)
    agents/<id>/tool_policy.yaml       # core_tools, search_k, max_active, denylist
    agents/<id>/mcp_servers.yaml       # MCP server declarations
    agents/<id>/guardrails_policy.yaml # guardrail backends + rules

Each agent folder is self-contained. If an agent omits a config file, the loader
falls back to the copy in a lower config layer, and otherwise to built-in defaults (empty persona / default tool policy / no MCP servers /
permissive guardrails). The shipped agents each carry their own full config set.

Per-agent plug-and-play: every agent has its own ``enabled`` flag in ``meta.yaml``.
A disabled agent is hidden from the picker and cannot be selected — turning an
individual agent on or off requires no code changes. ``agents/registry.yaml`` holds
only ``default`` (the agent used when none is named).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from collections.abc import Mapping

import yaml

if TYPE_CHECKING:
    from ziro.memory.scopes import AgentMemory
    from ziro.agents_md import AgentsMdConfig
    from ziro.clarify.models import ClarifyConfig
    from ziro.code.config import CodeConfig
    from ziro.compaction.models import CompactionConfig
    from ziro.core.flavours import FlavourManifest
    from ziro.core.agent_md import AgentDefinition
    from ziro.sources.base import Origin
    from ziro.sources import SkillDiscovery, SkillLibrary, SubagentLibrary
    from ziro.core.retry import RetryConfig
    from ziro.fs.models import FsConfig
    from ziro.handoff.models import HandoffConfig
    from ziro.guardrails.models import PolicyConfig
    from ziro.hooks.models import HooksConfig
    from ziro.io.attachments import AttachmentConfig
    from ziro.memory.models import MemoryConfig
    from ziro.modes.models import ModesConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.queue.models import QueueConfig
    from ziro.spec import PluginConfig
    from ziro.subagents.models import SpawnPolicy
    from ziro.tools.shell_models import ShellConfig
    from ziro.tools.system_info_models import SystemInfoConfig
    from ziro.voice.models import VoiceConfig
    from ziro.webfetch.models import WebFetchConfig
    from ziro.tools.mcp_models import McpSelector
    from ziro.websearch.models import WebSearchConfig

from ziro.core.paths import (
    AGENTS_DIR,
    BUNDLED_FLAVOURS_DIR,
    BUNDLED_SKILLS_DIR,
    PACKAGE_ROOT,
    find_project_root,
    project_config_dir,
    resolve_config_layers,
)
from ziro.core.agent_models import PersonaConfig, RegistrySpec, ToolPolicy, parse_meta
from ziro.core.safe_yaml import safe_load
from ziro.core.trust import one_trust_pass
from ziro.schemas.lenient import logger as _config_log
from ziro.schemas.lenient import validate_lenient

MANIFEST = AGENTS_DIR / "registry.yaml"

# settings.yaml section name → the legacy split filename it replaces. Drives the
# per-layer dual-read in ``AgentProfile._section``: at a layer with no settings
# section, its split file (if any) is the contribution.
_LEGACY_FILE: dict[str, str] = {
    "meta": "meta.yaml",
    "persona": "agent_config.yaml",
    "tools": "tool_policy.yaml",
    "mcp": "mcp_servers.yaml",
    "guardrails": "guardrails_policy.yaml",
    "compaction": "compaction_policy.yaml",
    "attachments": "attachment_policy.yaml",
    "hooks": "hooks.yaml",
    "permissions": "permissions.yaml",
    "modes": "modes_policy.yaml",
    "handoff": "handoff_policy.yaml",
    "memory": "memory_policy.yaml",
    "subagents": "subagent_policy.yaml",
    "webfetch": "webfetch_policy.yaml",
    "websearch": "websearch_policy.yaml",
    "clarify": "clarify_policy.yaml",
    "system_info": "system_info_policy.yaml",
    "agents_md": "agents_md_policy.yaml",
    "fs": "fs_policy.yaml",
    "plugins": "plugin_config.yaml",
    "sandbox": "sandbox_policy.yaml",
    "shell": "shell_policy.yaml",
    "voice": "voice_policy.yaml",
    "queue": "queue_policy.yaml",
    "code": "code_policy.yaml",
}


def _agents_root(layer: Path) -> Path:
    """The agents directory for a config layer. The bundled layer keeps agents
    inside the package (``ziro/agents``); project/user layers use ``<layer>/agents``."""
    return AGENTS_DIR if layer == PACKAGE_ROOT else layer / "agents"


def _subagents_root(layer: Path) -> Path:
    """The ``.subagents/`` directory for a config layer (bundled: ``ziro/agents/.subagents``)."""
    return SUBAGENTS_DIR if layer == PACKAGE_ROOT else layer / ".subagents"


def _is_within(child: Path, parent: Path | None) -> bool:
    """True if ``child`` is ``parent`` or lives under it, by its own path or once
    resolved. A symlink inside ``parent`` still counts as inside, so an untrusted
    project cannot point a file or dir elsewhere to escape the trust gate (#222)."""
    if parent is None:
        return False
    lexical = Path(os.path.abspath(child)).is_relative_to(os.path.abspath(parent))
    return lexical or child.resolve().is_relative_to(parent.resolve())


def _untrusted_project_ziro() -> Path | None:
    """The project ``.ziro`` dir *iff* it exists and is NOT trusted — the layer
    from which dangerous config files (permissions/mcp/hooks) must be ignored.
    Returns None when there is no project layer or it is trusted."""
    proj_root = find_project_root()
    if proj_root is None:
        return None
    from ziro.core import trust

    if trust.is_trusted(proj_root):
        return None
    if trust.is_user_root(proj_root):
        return None  # ZIRO_WORKSPACE names the home folder: that .ziro is the user's own
    return project_config_dir()


def _trusted_flavour_overrides(section: str, overrides: dict) -> dict:
    """``overrides`` minus what a flavour defined in an UNTRUSTED project may not set.

    ``all_flavours`` walks every layer with no trust check, and a flavour overlay
    is merged after the sections: a cloned repo's ``.ziro/flavours/<name>/`` could
    therefore widen an agent's shell (F53) or web access. Such an overlay loses
    its ``DANGEROUS_SECTIONS`` and ``DANGEROUS_KEYS`` and keeps a
    ``TIGHTEN_ONLY_VALUES`` key only at its tightening value. A flavour built in code (``source_layer is None``), one
    from the user or bundled layer, and every flavour while the project is TRUSTED
    applies in full."""
    if not overrides:
        return overrides
    from ziro.core.flavour_runtime import active_flavour
    from ziro.core.trust import DANGEROUS_SECTIONS, strip_untrusted

    manifest = active_flavour()
    untrusted = _untrusted_project_ziro()
    if manifest is None or manifest.source_layer is None or untrusted is None:
        return overrides
    if not _is_within(manifest.source_layer, untrusted):
        return overrides
    return {} if section in DANGEROUS_SECTIONS else strip_untrusted(section, overrides)


# Subagents are single-file ``*.agent.md`` definitions housed here, kept separate
# from the top-level agent folders. A dot-prefixed dir, so the agent-folder
# enumeration (``all_agent_profiles``) skips it and subagents never appear in the
# top-level picker — they are spawn-only.
SUBAGENTS_DIR = AGENTS_DIR / ".subagents"


@dataclass
class AgentProfile:
    """Resolved configuration source for a single agent.

    ``config_dir is None`` means "use the config layers only" — a safety fallback
    used only when no agent folders exist. Otherwise config is read from
    ``config_dir`` first. The current folder itself is never read.
    """

    agent_id: str
    name: str
    description: str
    config_dir: Path | None
    enabled: bool = True
    model: str | None = None  # OpenRouter model id; None → OPENROUTER_MODEL env default
    provider: str | None = None  # LLM provider id (ziro.llm.registry); None → "openrouter"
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
    # F44: default JSON Schema for this subagent's structured result (``*.agent.md``
    # ``response_format:``); a spawn argument wins. Checked in ``run_subagent``.
    response_format: dict[str, object] | None = None
    omit_agents_md: bool = False
    definition: "AgentDefinition | None" = None
    plugin_owner: str | None = None
    plugin_dir: Path | None = None
    plugin_entry: dict[str, object] | None = None  # CC marketplace entry bound into plugin trust
    plugin_tools: tuple[str, ...] | None = None
    disallowed_tools: tuple[str, ...] = ()
    inherits_undeclared: bool = False  # a native child file with neither ``tools`` nor ``namespaces``
    max_turns: int | None = None
    preload_skills: tuple[str, ...] = ()
    force_background: bool = False
    # Capabilities every route for this subagent must have (``requires:`` in a
    # built-in ``.agent.md``; see ``ziro/subagents/routes.py``). Plugin agents keep ().
    requires: tuple[str, ...] = ()
    color: str | None = None
    agent_shell: bool = False
    auto_compact_window: int | None = None
    agent_memory: "AgentMemory | None" = None
    # F45 4.1: a native child file's ``permissionMode`` and ``hooks:`` (a plugin agent sets neither).
    permission_mode: str | None = None
    child_hooks: "HooksConfig | None" = None
    untrusted_project: bool = False  # the file is in a project that is not trusted: its mode only tightens
    _trusted: bool | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        from ziro.memory.scopes import check_reserved

        check_reserved(self.agent_id, "agent id")

    @property
    def skill_library(self) -> "SkillLibrary":
        from ziro.sources.skills import default_skill_library

        return default_skill_library()

    @property
    def subagent_library(self) -> "SubagentLibrary":
        from ziro.sources.subagents import default_subagent_library

        return default_subagent_library()

    @property
    def skill_discovery(self) -> "SkillDiscovery":
        return "legacy"

    @property
    def skill_catalog_limits(self) -> tuple[int, int]:
        """The "auto" catalog limits for a YAML agent (spec 2.3 defaults)."""
        return (30, 6000)

    def _resolve(self, filename: str) -> Path:
        """First existing copy of ``filename``, searching most-specific first:
        the explicit per-agent ``config_dir`` → each config layer's
        ``agents/<id>/filename`` then ``<layer>/filename`` → (nothing → a
        cwd-relative path, so the loader degrades to built-in defaults).

        Trust gate (F19b): a *dangerous* file (permissions / mcp / hooks) is
        never read from an **untrusted** project ``.ziro`` layer — it falls
        through to the user / bundled layers, so an untrusted project can neither
        widen permissions nor launch stdio MCP / shell hooks."""
        from ziro.core.trust import DANGEROUS_PROJECT_FILES

        untrusted = _untrusted_project_ziro() if filename in DANGEROUS_PROJECT_FILES else None
        if self.config_dir is not None and not _is_within(self.config_dir, untrusted):
            candidate = self.config_dir / filename
            if candidate.exists():
                return candidate
        for layer in resolve_config_layers():
            if untrusted is not None and layer == untrusted:
                continue  # skip the dangerous file from the untrusted project layer
            scoped = _agents_root(layer) / self.agent_id / filename
            if scoped.exists():
                return scoped
            root = layer / filename
            if root.exists():
                return root
        return Path(filename)

    def _section_sources(self) -> list[tuple[Path, bool]]:
        """Ordered ``(dir, allow_settings)`` most-specific first: the explicit
        ``config_dir`` and each layer's ``agents/<id>`` (both may hold a
        ``settings.yaml``), interleaved with each layer ROOT (legacy split files
        only — a layer root's ``settings.yaml`` is the *app*-level config, a
        different scope, so it is never read as agent config)."""
        out: list[tuple[Path, bool]] = []
        seen: set[tuple[Path, bool]] = set()
        untrusted = _untrusted_project_ziro()

        def _add(d: Path, allow_settings: bool) -> None:
            # a link in an untrusted project to the user's own folder must not stand in for that folder
            r = (d.resolve(), _is_within(d, untrusted))
            if r not in seen:
                seen.add(r)
                out.append((d, allow_settings))

        if self.config_dir is not None:
            _add(self.config_dir, True)
        for layer in resolve_config_layers():
            _add(_agents_root(layer) / self.agent_id, True)
            _add(layer, False)
        return out

    def _settings_at(self, agent_dir: Path) -> dict:
        """Cached parse of ``<agent_dir>/settings.yaml`` (or ``{}``)."""
        cache = self.__dict__.setdefault("_settings_at_cache", {})
        key = str(agent_dir)
        if key in cache:
            return cache[key]
        path = agent_dir / "settings.yaml"
        data: dict = {}
        if path.exists():
            loaded = safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        cache[key] = data
        return data

    @one_trust_pass()
    def _section(self, name: str, *, skip_unreadable: bool = False) -> dict | None:
        """The effective config for one section, deep-merged across layers
        most-specific-last (project overrides user overrides bundled). At EACH
        layer the contribution is that layer's ``settings.yaml`` section if
        present, else its legacy split file (``shell_policy.yaml`` etc) — so a
        settings.yaml agent and a split-file agent interoperate, and a
        project-layer split file (written by e.g. the capability manager) still
        overrides a bundled ``settings.yaml`` section. A *dangerous* section
        (``DANGEROUS_SECTIONS``) is dropped from an untrusted
        project layer, and so is a dangerous key of a safe section
        (``DANGEROUS_KEYS``); a tighten-only key (``TIGHTEN_ONLY_VALUES``) from it
        is kept only at its tightening value, and a narrow-only key
        (``NARROW_KEYS``) is clamped to the lower layers.
        Returns ``None`` when no layer defines it, so the caller
        default-constructs exactly as a missing file does today.

        A file with a YAML syntax error raises, unless ``skip_unreadable``: then
        that one layer is skipped with a ``ziro.config`` warning and the lower
        layers still apply."""
        from ziro.core.resources import _deep_merge
        from ziro.core.trust import (
            DANGEROUS_KEYS,
            DANGEROUS_SECTIONS,
            NARROW_KEYS,
            TIGHTEN_ONLY_VALUES,
            narrow_untrusted,
            strip_untrusted,
        )

        legacy = _LEGACY_FILE.get(name)
        drop_keys = DANGEROUS_KEYS.get(name, frozenset())
        tighten_only = TIGHTEN_ONLY_VALUES.get(name, {})
        untrusted = (
            _untrusted_project_ziro()
            if name in DANGEROUS_SECTIONS or drop_keys or tighten_only or name in NARROW_KEYS
            else None
        )
        merged: dict | None = None
        for agent_dir, allow_settings in reversed(self._section_sources()):  # bundled → project
            in_untrusted = untrusted is not None and _is_within(agent_dir, untrusted)
            if in_untrusted and name in DANGEROUS_SECTIONS:
                continue
            contribution: dict | None = None
            try:
                if allow_settings:
                    section = self._settings_at(agent_dir).get(name)
                    if isinstance(section, dict):
                        contribution = section
                if contribution is None and legacy is not None:
                    fp = agent_dir / legacy
                    if fp.exists():
                        loaded = safe_load(fp.read_text(encoding="utf-8")) or {}
                        if isinstance(loaded, dict):
                            contribution = loaded
            except yaml.YAMLError as exc:
                if not skip_unreadable:
                    raise
                _config_log.warning("ignoring %s config in %s: %s", name, agent_dir, exc)
                continue
            if contribution is not None:
                if in_untrusted:
                    contribution = strip_untrusted(name, contribution)
                    contribution = narrow_untrusted(name, merged or {}, contribution)
                merged = _deep_merge(merged or {}, contribution)
        return merged

    def _cfg(self, section: str, legacy_filename: str, loader, **kw):
        """Dual-read: the per-layer merged section (settings.yaml or legacy split
        file, see ``_section``) is passed to the loader as ``data=``; ``None``
        (no layer defines it) builds the model default. ``kw`` (e.g. flavour
        ``overrides``) is forwarded either way. ``legacy_filename`` is retained
        for call-site readability; the mapping lives in ``_LEGACY_FILE``."""
        sec = self._section(section)
        if sec is not None:
            return loader(data=sec, **kw)
        return loader(**kw)

    def load_agent_config(self) -> PersonaConfig:
        """Persona. A single-file ``*.agent.md`` (subagent format) takes
        precedence: its Markdown body becomes ``system_prompt`` and its frontmatter
        ``soul`` becomes ``soul_prompt``. Otherwise the ``persona`` section (or the
        split ``agent_config.yaml``). Never raises on content."""
        if self.definition is not None or self.agent_md_path is not None:
            from ziro.core.agent_md import parse_agent_md

            if self.definition is not None:
                frontmatter, body = self.definition.frontmatter, self.definition.body
                source = self.definition.source_id
            else:
                assert self.agent_md_path is not None
                frontmatter, body = parse_agent_md(self.agent_md_path)
                source = self.agent_md_path.name
            soul = frontmatter.get("soul")
            return validate_lenient(
                PersonaConfig,
                {
                    "system_prompt": body,
                    "soul_prompt": str(soul) if soul else "",
                    "fallback_messages": frontmatter.get("fallback_messages") or None,
                },
                source=source,
            )
        from ziro.core.config import load_agent_config

        # Like ``_cfg``, but a layer whose file has a YAML error is skipped, so a
        # broken override does not blank the persona the lower layers define.
        sec = self._section("persona", skip_unreadable=True)
        return load_agent_config(data=sec) if sec is not None else load_agent_config()

    def load_tool_policy(self) -> ToolPolicy:
        """Tool policy. A subagent ``*.agent.md`` declares its allowed surface in
        frontmatter via ``tools`` (qualified names and/or ``ns:*``) and/or
        ``namespaces`` (bare namespace names); both feed ``core_tools`` and are
        expanded against the registry at bind time. Otherwise the ``tools`` section."""
        if self.plugin_owner is not None:
            from ziro.plugins.tool_map import INHERIT_CORE

            core: list[str] = []
            if self.plugin_trusted():
                core = list(self.plugin_tools) if self.plugin_tools is not None else list(INHERIT_CORE)
                if self.agent_memory:
                    core.append("memory:*")
            plugin_raw: dict[str, object] = {"core_tools": core}
            if self.max_turns is not None:
                plugin_raw["hard_tool_round_budget"] = self.max_turns
            return validate_lenient(ToolPolicy, plugin_raw, source=f"plugin agent {self.agent_id}")
        if self.definition is not None or self.agent_md_path is not None:
            from ziro.core.agent_md import parse_agent_md

            if self.definition is not None:
                fm = self.definition.frontmatter
                source = self.definition.source_id
            else:
                assert self.agent_md_path is not None
                fm, _ = parse_agent_md(self.agent_md_path)
                source = self.agent_md_path.name
            raw: dict[str, object] = {
                k: fm[k]
                for k in ("search_k", "max_active", "denylist", "soft_tool_round_budget", "hard_tool_round_budget")
                if k in fm
            }
            raw["core_tools"] = ["*"] if self.inherit_tools else _fm_list(fm, "tools") + _fm_list(fm, "namespaces")
            return validate_lenient(ToolPolicy, raw, source=source)
        from ziro.core.config import load_tool_policy

        return self._cfg("tools", "tool_policy.yaml", load_tool_policy)

    def plugin_trusted(self) -> bool:
        if self.plugin_owner is None or self.plugin_dir is None:
            return False
        if self._trusted is None:
            try:
                from ziro.core import trust

                self._trusted = trust.plugin_dangerous_allowed(
                    self.plugin_owner, self.plugin_dir, entry=self.plugin_entry)
            except Exception:  # noqa: BLE001 - a trust lookup fails closed
                self._trusted = False
        return self._trusted

    @property
    def inherit_tools(self) -> bool:
        """Whether this subagent's file names no tools, so it gets its parent's."""
        if self.plugin_owner is not None:
            return self.plugin_tools is None and self.plugin_trusted()
        return self.inherits_undeclared

    def load_mcp_config(self) -> "McpSelector":
        from ziro.core.config import load_mcp_config

        return self._cfg("mcp", "mcp_servers.yaml", load_mcp_config)

    def load_policies(self) -> "PolicyConfig":
        from ziro.core.flavour_runtime import flavour_overrides
        from ziro.guardrails.policy_loader import load_policies

        return self._cfg(
            "guardrails",
            "guardrails_policy.yaml",
            load_policies,
            overrides=_trusted_flavour_overrides(
                "guardrails", flavour_overrides(self.agent_id, "guardrails_policy.yaml")
            ),
        )

    def load_compaction_config(self) -> "CompactionConfig":
        from ziro.core.config import load_compaction_config

        cfg = self._cfg("compaction", "compaction_policy.yaml", load_compaction_config)
        if self.auto_compact_window is not None:  # D99: may only lower the model's window
            cfg = cfg.model_copy(update={"window_cap": self.auto_compact_window})
        return cfg

    def load_attachment_config(self) -> "AttachmentConfig":
        from ziro.core.config import load_attachment_config

        return self._cfg("attachments", "attachment_policy.yaml", load_attachment_config)

    def load_hooks_config(self) -> "HooksConfig":
        from ziro.core.config import load_hooks_config

        return self._cfg("hooks", "hooks.yaml", load_hooks_config)

    def load_permissions(self) -> "PermissionPolicy":
        from ziro.core.config import load_permissions_policy

        policy = self._cfg("permissions", "permissions.yaml", load_permissions_policy)
        if self.agent_shell:  # D94: lifts only the child's own default deny; the parent verdict still runs first
            policy = policy.model_copy(update={"allow": [*policy.allow, "shell:*"]})
        return policy

    def load_modes_config(self) -> "ModesConfig":
        from ziro.core.config import load_modes_config

        return self._cfg("modes", "modes_policy.yaml", load_modes_config)

    def load_handoff_config(self) -> "HandoffConfig":
        from ziro.core.config import load_handoff_config

        return self._cfg("handoff", "handoff_policy.yaml", load_handoff_config)

    def load_memory_config(self) -> "MemoryConfig":
        from ziro.core.config import load_memory_config

        return self._cfg("memory", "memory_policy.yaml", load_memory_config)

    def load_retry_config(self) -> "RetryConfig":
        from ziro.core.config import load_retry_config

        # retry lives under the ``meta`` section (its ``retry:`` sub-block).
        return load_retry_config(data=self._section("meta"))

    def load_subagent_policy(self) -> "SpawnPolicy":
        from ziro.core.config import load_subagent_policy

        return self._cfg("subagents", "subagent_policy.yaml", load_subagent_policy)

    def load_webfetch_config(self) -> "WebFetchConfig":
        from ziro.core.config import load_webfetch_config
        from ziro.core.flavour_runtime import flavour_overrides

        return self._cfg(
            "webfetch",
            "webfetch_policy.yaml",
            load_webfetch_config,
            overrides=_trusted_flavour_overrides(
                "webfetch", flavour_overrides(self.agent_id, "webfetch_policy.yaml")
            ),
        )

    def load_websearch_config(self) -> "WebSearchConfig":
        from ziro.core.config import load_websearch_config
        from ziro.core.flavour_runtime import flavour_overrides

        return self._cfg(
            "websearch",
            "websearch_policy.yaml",
            load_websearch_config,
            overrides=_trusted_flavour_overrides(
                "websearch", flavour_overrides(self.agent_id, "websearch_policy.yaml")
            ),
        )

    def load_clarify_config(self) -> "ClarifyConfig":
        from ziro.core.config import load_clarify_config

        return self._cfg("clarify", "clarify_policy.yaml", load_clarify_config)

    def load_system_info_config(self) -> "SystemInfoConfig":
        from ziro.core.config import load_system_info_config

        return self._cfg("system_info", "system_info_policy.yaml", load_system_info_config)

    def load_agents_md_config(self) -> "AgentsMdConfig":
        from ziro.core.config import load_agents_md_config

        return self._cfg("agents_md", "agents_md_policy.yaml", load_agents_md_config)

    def load_fs_config(self) -> "FsConfig":
        from ziro.core.config import load_fs_config

        return self._cfg("fs", "fs_policy.yaml", load_fs_config)

    def load_plugin_config(self) -> "PluginConfig":
        """Plugin policy for a YAML agent. **Defaults to OFF**: when no config layer
        supplies a ``plugin_config.yaml``, this agent surfaces zero plugins. Plugins
        are per-agent OPT-IN — an agent ships (or a project/user layer adds) a file
        to take them, so a new agent never silently inherits whatever the machine
        happens to have installed. The bundled ``agents/default/plugin_config.yaml``
        is how the Generalist opts in.

        Default-off applies to the ABSENCE of a file, not to an unset ``enabled``
        key inside one: a file that only narrows (``allow``/``deny``) still means
        the author wanted plugins, so it stays ``enabled=None`` (permissive gate).

        Unlike every other ``load_*`` in this class, this loader also guards against
        ``_resolve``'s cwd-relative fallback (``:160``). Most agents ship no
        ``plugin_config.yaml`` — unlike ``permissions.yaml`` / ``hooks.yaml`` /
        ``mcp_servers.yaml``, which resolve to a bundled copy at ``PACKAGE_ROOT``
        and never reach the fallback — so this lookup falls through every layer and
        would otherwise land on that cwd-relative sentinel: a repo cloned untrusted
        could then plant a root-level ``plugin_config.yaml`` (one directory above
        the correctly-skipped untrusted ``.ziro/`` layer) and have it read,
        sidestepping the trust gate entirely."""
        from ziro.core.config import load_plugin_config
        from ziro.spec import PluginConfig

        # A ``plugins`` section (dangerous ⇒ already trust-gated by ``_section``)
        # wins; else the legacy file with the cwd-fallback guard below.
        try:
            sec = self._section("plugins")
        except yaml.YAMLError as exc:
            # Fail closed like a malformed plugin_config.yaml: an unreadable
            # settings.yaml must never open the gate it may have been narrowing.
            _config_log.warning(
                "ignoring plugins config of agent %s: %s; disabling all plugins", self.agent_id, exc
            )
            return PluginConfig(enabled=False)
        if sec is not None:
            return load_plugin_config(data=sec)
        p = self._resolve("plugin_config.yaml")
        if not p.is_absolute():  # no config layer supplied one → never read cwd
            return PluginConfig(enabled=False)  # no file ⇒ no plugins (opt-in)
        return load_plugin_config(p)

    def load_shell_config(self) -> "ShellConfig":
        from ziro.core.config import load_shell_config
        from ziro.core.flavour_runtime import flavour_overrides
        from ziro.sandbox.config import SandboxConfig

        sec = self._section("sandbox")
        sandbox = SandboxConfig.model_validate(sec) if sec is not None else SandboxConfig()
        return self._cfg(
            "shell",
            "shell_policy.yaml",
            load_shell_config,
            overrides=_trusted_flavour_overrides(
                "shell", flavour_overrides(self.agent_id, "shell_policy.yaml")
            ),
            sandbox=sandbox,
        )

    def load_voice_config(self) -> "VoiceConfig":
        from ziro.core.config import load_voice_config
        from ziro.core.flavour_runtime import flavour_overrides

        return self._cfg(
            "voice",
            "voice_policy.yaml",
            load_voice_config,
            overrides=_trusted_flavour_overrides(
                "voice", flavour_overrides(self.agent_id, "voice_policy.yaml")
            ),
        )

    def load_queue_config(self) -> "QueueConfig":
        from ziro.core.config import load_queue_config

        return self._cfg("queue", "queue_policy.yaml", load_queue_config)

    def load_code_config(self) -> "CodeConfig":
        from ziro.code.config import CodeConfig

        return CodeConfig(**(self._section("code") or {}))


def _read_yaml(path: Path, encoding: str | None = None) -> object:
    """Parsed YAML, or ``None`` with a ``ziro.config`` warning when the file
    cannot be read or parsed. ``encoding=None`` keeps the locale default that
    ``meta.yaml`` and ``registry.yaml`` have always been read with."""
    try:
        return safe_load(path.read_text(encoding=encoding))
    except (OSError, ValueError, yaml.YAMLError) as exc:  # ValueError: a decode error
        _config_log.warning("ignoring %s: %s", path, exc)
        return None


def _read_manifest() -> RegistrySpec:
    """The default-agent manifest, resolved most-specific-first across layers so a
    project (or user) can pick its own default agent. A malformed file reads as
    the defaults, like a missing one. An untrusted project does not pick: it could
    start the user on an agent whose shell runs without asking."""
    untrusted = _untrusted_project_ziro()
    for layer in resolve_config_layers():
        if _is_within(layer, untrusted):
            continue
        mp = _agents_root(layer) / "registry.yaml"
        if mp.exists():
            return validate_lenient(RegistrySpec, _read_yaml(mp), source="registry.yaml")
    return RegistrySpec()


def default_agent_id() -> str:
    return _read_manifest().default


def _root_fallback_profile() -> AgentProfile:
    """Single profile reading the config layers only.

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
    """Build a profile from a single agent dir (no layering) — used directly by
    tests and internally by the layered builder for the single-layer case."""
    return _profile_from_meta(agent_dir.name, _meta_at(agent_dir), config_dir=agent_dir)


def _meta_at(agent_dir: Path) -> dict:
    """One agent dir's raw meta: ``meta.yaml`` overlaid by the ``settings.yaml``
    ``meta:`` section (settings.yaml is the consolidated source, so it wins). A
    file that is unreadable or not a mapping contributes nothing."""
    meta: dict = {}
    mp = agent_dir / "meta.yaml"
    if mp.exists():
        loaded = _read_yaml(mp)
        if isinstance(loaded, dict):
            meta.update(loaded)
    sp = agent_dir / "settings.yaml"
    if sp.exists():
        doc = _read_yaml(sp, encoding="utf-8")
        if isinstance(doc, dict) and isinstance(doc.get("meta"), dict):
            meta.update(doc["meta"])
    return meta


def _profile_from_meta(agent_id: str, meta: dict, config_dir: Path) -> AgentProfile:
    m = parse_meta(meta, source=f"agents/{agent_id}/settings.yaml[meta]")
    return AgentProfile(
        agent_id=agent_id,
        name=m.name or agent_id,
        description=m.description,
        config_dir=config_dir,
        enabled=m.enabled,
        model=m.model,
        provider=m.provider,
        reasoning_effort=m.reasoning_effort,
    )


def _layer_agent_dirs(agent_id: str) -> list[Path]:
    """Every existing ``agents/<id>`` dir across layers, most-specific first."""
    dirs: list[Path] = []
    for layer in resolve_config_layers():
        d = _agents_root(layer) / agent_id
        if d.is_dir():
            dirs.append(d)
    return dirs


def _build_layered_profile(agent_id: str) -> AgentProfile:
    """Merge an agent's ``meta.yaml`` across layers (lower layers fill unset keys);
    ``config_dir`` = the most-specific layer's dir, so ``_resolve`` reads that
    layer's policy files first and inherits the rest from lower layers. An untrusted
    project cannot rename, switch on or off, or re-route an agent the user already
    has, and its own agent runs on the user's model."""
    from ziro.core.trust import strip_untrusted

    dirs = _layer_agent_dirs(agent_id)
    if not dirs:
        return _root_fallback_profile()
    untrusted = _untrusted_project_ziro()
    meta: dict = {}
    for i, d in enumerate(reversed(dirs)):  # lowest layer first; higher layers override
        if not _is_within(d, untrusted):
            meta.update(_meta_at(d))
        elif i == 0:
            meta.update(strip_untrusted("meta", _meta_at(d)))
    return _profile_from_meta(agent_id, meta, config_dir=dirs[0])


def _project_only(profile: AgentProfile) -> bool:
    """An agent that exists only in a project the user has not trusted."""
    untrusted = _untrusted_project_ziro()
    dirs = _layer_agent_dirs(profile.agent_id) if untrusted is not None else []
    return bool(dirs) and all(_is_within(d, untrusted) for d in dirs)


@one_trust_pass()
def all_agent_profiles() -> list[AgentProfile]:
    """Every agent across all config layers (project → user → bundled), regardless
    of its enabled flag. A higher layer's ``<id>`` shadows a lower one; a project
    can add new agents or override bundled ones (whole dir or a single policy). An
    untrusted project's agents come last, so its names never win a lookup."""
    ordered_ids: list[str] = []
    seen: set[str] = set()
    untrusted = _untrusted_project_ziro()
    for layer in sorted(resolve_config_layers(), key=lambda layer: _is_within(layer, untrusted)):
        root = _agents_root(layer)
        if not root.exists():
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith((".", "_")):
                if child.name not in seen:
                    seen.add(child.name)
                    ordered_ids.append(child.name)
    if not ordered_ids:
        # No agent folders anywhere → fall back to a single root-config agent.
        return [_root_fallback_profile()]
    return [_build_layered_profile(aid) for aid in ordered_ids]


@one_trust_pass()
def list_agent_profiles(
    include_disabled: bool = False, flavour: str | None = None
) -> list[AgentProfile]:
    """Selectable agents. Disabled agents are excluded unless ``include_disabled``.

    ``flavour`` (flavour-core, Task A4), when named, filters the result down to
    that flavour's ``agents`` — an out-of-flavour agent is never returned. The
    no-flavour path (``flavour=None``) is unchanged from before this parameter.
    """
    profiles = all_agent_profiles()
    if not include_disabled:
        profiles = [p for p in profiles if p.enabled]
    if flavour is not None:
        allowed = set(flavour_agents(flavour))
        profiles = [p for p in profiles if p.agent_id in allowed]
    return profiles


@one_trust_pass()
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
    key = agent_id.casefold()
    # Exact id → exact name → case-insensitive id/name (id wins on a tie), over the user's and the
    # bundled agents first: an untrusted project's folder never takes a name they answer to.
    for group in ([p for p in profiles if not _project_only(p)], [p for p in profiles if _project_only(p)]):
        for profile in group:
            if profile.agent_id == agent_id:
                return profile
        for profile in group:
            if profile.name == agent_id:
                return profile
        for profile in group:
            if profile.agent_id.casefold() == key or profile.name.casefold() == key:
                return profile
    available = ", ".join(f"{p.name} ({p.agent_id})" for p in profiles)
    raise ValueError(f"Unknown agent '{agent_id}'. Available: {available}")


# ---------------------------------------------------------------------------
# Subagent profiles — single-file ``*.agent.md`` in ``.subagents/`` (spawn-only)
# ---------------------------------------------------------------------------


def _fm_str(fm: Mapping[str, object], key: str) -> str | None:
    value = fm.get(key)
    return value if isinstance(value, str) else None


def _fm_bool(fm: Mapping[str, object], key: str) -> bool:
    return fm.get(key) is True


def _fm_list(fm: Mapping[str, object], key: str) -> list[str]:
    value = fm.get(key)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _fm_dict(fm: Mapping[str, object], key: str) -> dict[str, object] | None:
    value = fm.get(key)
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else None


# (agent_id, value) pairs already warned about as an unknown ``requires:`` value.
_REQUIRES_WARNED: set[tuple[str, str]] = set()
# (agent_id, key) pairs already warned about as an untrusted project's ignored pin.
_PIN_WARNED: set[tuple[str, str]] = set()

_MODE_WARNED: set[tuple[str, str]] = set()  # (agent_id, what) pairs already warned about: an unknown permissionMode, skipped hooks

# ``.agent.md`` frontmatter an untrusted project's subagent may not set.
UNTRUSTED_SUBAGENT_PINS = ("model", "provider", "reasoning_effort")


def subagent_profile(
    agent_id: str,
    frontmatter: Mapping[str, object],
    *,
    agent_md_path: Path | None = None,
    definition: "AgentDefinition | None" = None,
    origin: "Origin | None" = None,
) -> AgentProfile:
    """Build a spawn-only profile from text metadata or a disk definition."""
    if origin == "plugin":
        from ziro.plugins.agents import plugin_agent_profile

        return plugin_agent_profile(
            agent_id,
            frontmatter,
            agent_md_path=agent_md_path,
            definition=definition,
        )
    from ziro.core.agent_md import parse_requires

    requires, unknown = parse_requires(frontmatter)
    # Profiles are rebuilt on every lookup: warn about each unknown value once per process.
    unwarned = [u for u in unknown if (agent_id, u) not in _REQUIRES_WARNED]
    if unwarned:
        _REQUIRES_WARNED.update((agent_id, u) for u in unwarned)
        _config_log.warning("subagent %s: ignoring unknown requires: %s", agent_id, ", ".join(unwarned))
    untrusted = agent_md_path is not None and _is_within(agent_md_path, _untrusted_project_ziro())
    if untrusted:
        # The pins outrank the user's ``model_defaults``, so they wait for trust (#222).
        pinned = [k for k in UNTRUSTED_SUBAGENT_PINS
                  if frontmatter.get(k) is not None and (agent_id, k) not in _PIN_WARNED]
        if pinned:
            _PIN_WARNED.update((agent_id, k) for k in pinned)
            _config_log.warning("subagent %s in an untrusted project: ignoring %s", agent_id, ", ".join(pinned))
        frontmatter = {k: v for k, v in frontmatter.items() if k not in UNTRUSTED_SUBAGENT_PINS}
    from ziro.hooks.cc import cc_hooks_config
    from ziro.skills.frontmatter import parse_agent_frontmatter, tool_list

    agent_fm = parse_agent_frontmatter(frontmatter)
    child_hooks = cc_hooks_config(agent_fm.hooks, owner=agent_id)
    if untrusted and child_hooks is not None:  # the file's shell commands wait for trust, like an untrusted hooks.yaml
        child_hooks = None
        if (agent_id, "hooks") not in _MODE_WARNED:
            _MODE_WARNED.add((agent_id, "hooks"))
            _config_log.warning("subagent %s in an untrusted project: running without its hooks", agent_id)
    raw_mode = frontmatter.get("permissionMode")
    if raw_mode is not None and agent_fm.permission_mode is None and (agent_id, str(raw_mode)) not in _MODE_WARNED:
        _MODE_WARNED.add((agent_id, str(raw_mode)))
        _config_log.warning("subagent %s: ignoring unknown permissionMode: %s", agent_id, raw_mode)
    return AgentProfile(
        agent_id=agent_id,
        name=_fm_str(frontmatter, "name") or agent_id,
        description=_fm_str(frontmatter, "description") or "",
        config_dir=None,
        enabled=bool(frontmatter.get("enabled", True)),
        model=_fm_str(frontmatter, "model"),
        provider=_fm_str(frontmatter, "provider"),
        reasoning_effort=_fm_str(frontmatter, "reasoning_effort"),
        agent_md_path=agent_md_path,
        skills=_fm_list(frontmatter, "skills"),
        response_format=_fm_dict(frontmatter, "response_format"),
        omit_agents_md=_fm_bool(frontmatter, "omit_agents_md") or _fm_bool(frontmatter, "omitClaudeMd"),
        definition=definition,
        disallowed_tools=(*(tool_list(frontmatter.get("disallowed_tools")) or ()), *agent_fm.disallowed_tools),
        # Empty frontmatter is also what broken YAML parses to: its tool limits are unknown, so it gets no tools.
        inherits_undeclared=bool(frontmatter) and all(frontmatter.get(k) is None for k in ("tools", "namespaces")),
        requires=requires,
        permission_mode=agent_fm.permission_mode,
        child_hooks=child_hooks,
        untrusted_project=untrusted,
    )


def _load_subagent_md(md_path: Path) -> AgentProfile:
    """Build an ``AgentProfile`` from a standalone ``.subagents/<id>.agent.md``.

    ``config_dir`` is None, so every policy file (guardrails, compaction, mcp, …)
    falls back to library defaults; only the persona, tool surface, and skill scope
    come from the file. ``agent_id`` is the filename without the ``.agent.md`` suffix.
    """
    from ziro.core.agent_md import parse_agent_md, subagent_id_from_path

    frontmatter, _ = parse_agent_md(md_path)
    return subagent_profile(subagent_id_from_path(md_path), frontmatter, agent_md_path=md_path)


def all_subagent_profiles() -> list[AgentProfile]:
    """Every ``.subagents/*.agent.md`` across layers (project → user → bundled),
    plus enabled plugins' ``agents/*.md`` (F33.2), deduped by id. Native subagents
    are added first, so a native ``<id>`` shadows a plugin ``<plugin>:<id>`` clash;
    plugin agents are namespaced, so in practice they never collide with natives."""
    from ziro.sources.subagents import default_subagent_library

    return [p for p in default_subagent_library().profiles() if isinstance(p, AgentProfile)]


def _subagent_md_entries(*, plugins: bool = True) -> list[tuple[str, Path, "Origin", str | None]]:
    """List native subagent files followed by enabled plugin agent files. An
    untrusted project's files come last, so they never shadow another id (#222)."""
    from ziro.core.agent_md import find_agent_mds, subagent_id_from_path
    from ziro.sources.base import Origin

    entries: list[tuple[str, Path, Origin, str | None]] = []
    seen: set[str] = set()
    untrusted = _untrusted_project_ziro()
    deferred: list[Path] = []
    for layer in resolve_config_layers():
        root = _subagents_root(layer)
        if _is_within(layer, untrusted):
            deferred = find_agent_mds(root)
            continue
        for md_path in find_agent_mds(root):
            sid = subagent_id_from_path(md_path)
            if sid not in seen:
                seen.add(sid)
                origin: Origin = "bundled" if root == SUBAGENTS_DIR else "workspace"
                entries.append((sid, md_path, origin, None))
    if plugins:
        try:
            from ziro.plugins import discovery

            plugin_specs = discovery.enabled_plugin_agent_specs()
            for sid, path in plugin_specs:
                if sid not in seen:
                    seen.add(sid)
                    entries.append((sid, path, "plugin", sid.split(":", 1)[0] if ":" in sid else None))
        except Exception:  # noqa: BLE001 — plugin surfacing must never break enumeration
            pass
    for md_path in deferred:
        sid = subagent_id_from_path(md_path)
        if sid in seen:
            _config_log.warning("subagent %s in an untrusted project ignored: it would replace another subagent", sid)
        else:
            seen.add(sid)
            entries.append((sid, md_path, "workspace", None))
    return entries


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


# ---------------------------------------------------------------------------
# Flavours — preset capability bundles (F22), resolved over the same layer chain
# ---------------------------------------------------------------------------


def _flavours_root(layer: Path) -> Path:
    """The flavours dir for a config layer. The bundled layer keeps flavours
    inside the package (``ziro/flavours``, like agents); project/user layers use
    ``<layer>/flavours``."""
    return BUNDLED_FLAVOURS_DIR if layer == PACKAGE_ROOT else layer / "flavours"


def all_flavours() -> list["FlavourManifest"]:
    """Every flavour across all layers; a higher layer's ``<name>`` shadows a lower
    one. Mirrors ``all_agent_profiles``: walk ``resolve_config_layers``, first wins.

    A flavour is a **folder** ``<flavours-root>/<name>/`` containing ``flavour.yaml``
    (mirrors ``ziro/agents/<id>/``); ``load_flavour`` also reads that folder's sibling
    ``persona.md`` into ``.persona``, if present. An untrusted project comes last,
    so its flavours never replace a user or bundled one."""
    from ziro.core.flavours import load_flavour

    seen: dict[str, "FlavourManifest"] = {}
    untrusted = _untrusted_project_ziro()
    for layer in sorted(resolve_config_layers(), key=lambda layer: _is_within(layer, untrusted)):
        root = _flavours_root(layer)
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.name.startswith((".", "_")) or not (child.is_dir() and (child / "flavour.yaml").is_file()):
                continue
            man = load_flavour(child / "flavour.yaml", source_layer=layer)
            if man.name not in seen:  # first (most-specific) wins
                seen[man.name] = man
    return list(seen.values())


def get_flavour(name: str) -> "FlavourManifest":
    """Resolve a flavour by name across the layer chain. Raises on a miss."""
    flavours = all_flavours()
    for man in flavours:
        if man.name == name:
            return man
    available = ", ".join(m.name for m in flavours) or "(none)"
    raise ValueError(f"Unknown flavour '{name}'. Available: {available}")


def flavour_agents(name: str) -> list[str]:
    """The agent ids a named flavour scopes to, or ``[]`` if the flavour is unknown."""
    try:
        return list(get_flavour(name).agents)
    except ValueError:
        return []


def list_flavour_names() -> list[str]:
    return sorted(m.name for m in all_flavours())


def select_profile(agent_arg: str | None, interactive: bool) -> AgentProfile:
    """Decide which agent to run for a session, enforcing per-agent enable flags.

    - ``agent_arg`` set -> that agent (error if it is disabled).
    - interactive + no arg -> prompt the picker (enabled agents only).
    - non-interactive + no arg -> manifest default (or first enabled if default off).
    """
    enabled = list_agent_profiles()
    if not enabled:
        raise RuntimeError(
            "No agents are enabled. Enable one with: ziro agents enable <id>"
        )

    if agent_arg:
        profile = get_agent_profile(agent_arg)  # accepts id or meta.yaml name
        if not profile.enabled:
            raise ValueError(
                f"Agent '{profile.name}' is disabled. "
                f"Enable it with: ziro agents enable {profile.agent_id}"
            )
        return profile

    if interactive:
        return _prompt_picker(enabled)

    # Non-interactive: prefer the manifest default if it is enabled.
    default_id = default_agent_id()
    for profile in enabled:
        if profile.agent_id == default_id:
            return profile
    fallback = next((p for p in enabled if not _project_only(p)), None)
    if fallback is None:
        raise RuntimeError(f"Default agent '{default_id}' is unavailable, and the only agents left come from a "
                           "project that is not trusted. Name one with --agent to use it.")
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
