"""``SpecProfile`` — adapt an ``AgentSpec`` to the ``AgentProfile`` duck-type.

The engine consumes agents through ``profile.load_*()`` + a handful of
attributes; this class serves those from spec objects instead of YAML files.
Invariant: a ``SpecProfile`` NEVER reads project config layers — every ``load_*``
returns the spec's object or a **library default** (loaders called with a
guaranteed-missing sentinel path), so a spec-driven agent behaves identically
regardless of cwd. Flavour overlays deliberately do not apply here.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ziro.core.agent_models import PersonaConfig, ToolPolicy
from ziro.spec import AgentSpec

if TYPE_CHECKING:
    from ziro.agents_md import AgentsMdConfig
from ziro.tools.mcp_models import McpSelector, validate_mcp

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from ziro.clarify.models import ClarifyConfig
    from ziro.compaction.models import CompactionConfig
    from ziro.fs.models import FsConfig
    from ziro.guardrails.models import GuardrailBackend, PolicyConfig
    from ziro.handoff.models import HandoffConfig
    from ziro.hooks.models import Hook, HooksConfig
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import MemoryProvider
    from ziro.modes.models import ModesConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.queue.models import QueueConfig
    from ziro.spec import PluginConfig
    from ziro.subagents.models import SpawnPolicy
    from ziro.tools.shell_models import ShellConfig
    from ziro.tools.system_info_models import SystemInfoConfig
    from ziro.voice.models import VoiceConfig
    from ziro.webfetch.models import WebFetchConfig
    from ziro.websearch.models import WebSearchConfig
    from ziro.sources import SkillDiscovery, SkillLibrary, Source, SubagentLibrary

__all__ = ["SpecProfile", "CUSTOM_NAMESPACE", "host_sources"]

# Injected BaseTool objects register under this namespace; their qualified
# names are ``custom:<tool.name>``.
CUSTOM_NAMESPACE = "custom"

# Never exists on disk → every ziro.core.config loader takes its missing-file
# branch and returns pure library defaults (no project-layer fallback). Anchored
# to this file's own location (not cwd) so a coincidentally-named file in the
# caller's working directory can never be picked up as config.
_MISSING = Path(__file__).resolve().parent / "__ziro_missing__" / "__ziro_spec_defaults__.yaml"


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    return slug or "custom"


def host_sources(spec: AgentSpec) -> list["Source"]:
    """The host's ``Source`` objects in order (2.3): ``sources`` first, then one
    ``DirectorySource(layout="skills")`` per ``skills`` path, then one
    ``DirectorySource(layout="agents")`` per path in ``agents``. ``AgentSpec``
    entries in ``agents`` are code-defined children; they ride as the
    ``SubagentLibrary``'s ``specs``, never as a source. Paths were validated to
    exist by ``create_agent``'s ``_validate_sources``."""
    from ziro.sources.base import Source
    from ziro.sources.impl import DirectorySource

    out: list[Source] = []
    for source in spec.sources or ():
        out.append(source)
    for path in spec.skills or ():
        out.append(DirectorySource(path, layout="skills"))
    for entry in spec.agents or ():
        if not isinstance(entry, AgentSpec):
            out.append(DirectorySource(entry, layout="agents"))
    return out


class SpecProfile:
    """Profile duck-type over an ``AgentSpec`` (see ``AgentProfile`` for the
    contract). Plus two injection hooks the engine seams consume:
    ``extra_tool_entries()`` and ``guardrail_backend_objects()``."""

    provider: str | None = None
    enabled: bool = True
    config_dir: Path | None = None
    agent_md_path: Path | None = None
    omit_agents_md: bool = False

    def __init__(self, spec: AgentSpec) -> None:
        self.spec = spec
        self.agent_id = _slug(spec.name)
        # F45 phase 5: a spec may register a prebuilt graph the orchestrator runs as
        # a child instead of compiling one. Exposed for the ``ProfileLike`` duck-type.
        self.compiled = spec.compiled
        from ziro.memory.scopes import check_reserved

        check_reserved(self.agent_id, "agent id")
        self.name = spec.name
        self.description = spec.description
        self.model = spec.llm if isinstance(spec.llm, str) else None
        self.reasoning_effort = spec.reasoning_effort
        self.skills: list[str] = []
        # Host libraries (2.3): any explicit sources/skills/agents argument is
        # the FULL set (never the ambient default pair, never ambient
        # ref_extensions), and empty means empty. Code-defined AgentSpecs in
        # agents= are the library's specs (a spec beats a file).
        from ziro.sources.skills import SkillLibrary, default_skill_library
        from ziro.sources.subagents import SubagentLibrary, default_subagent_library

        if any(v is not None for v in (spec.sources, spec.skills, spec.agents)):
            sources = host_sources(spec)
            self._skill_library: SkillLibrary = SkillLibrary(sources)
            self._subagent_library: SubagentLibrary = SubagentLibrary(
                sources,
                specs=tuple(a for a in (spec.agents or ()) if isinstance(a, AgentSpec)),
            )
        else:
            self._skill_library = default_skill_library()
            self._subagent_library = default_subagent_library()

    @property
    def skill_library(self) -> "SkillLibrary":
        return self._skill_library

    @property
    def subagent_library(self) -> "SubagentLibrary":
        return self._subagent_library

    @property
    def skill_discovery(self) -> "SkillDiscovery":
        return self.spec.skill_discovery

    @property
    def skill_catalog_limits(self) -> tuple[int, int]:
        return self.spec.skill_catalog_limits

    # ---- persona / tools -------------------------------------------------

    def load_agent_config(self) -> PersonaConfig:
        s = self.spec
        return PersonaConfig(
            system_prompt=s.system_prompt or "",
            soul_prompt=s.soul_prompt or "",
            intro=s.intro or "",
            fallback_messages=list(s.fallback_messages) or None,
        )

    def load_tool_policy(self) -> ToolPolicy:
        t = self.spec.tools
        core = [
            entry if isinstance(entry, str) else f"{CUSTOM_NAMESPACE}:{entry.name}"
            for entry in t.core
        ]
        if self.spec.skill_discovery != "legacy":
            # Non-legacy skill discovery (4.1/4.2): the three skill tools are
            # always core-bound, whatever "auto" resolves to.
            from ziro.rag.retriever import SKILL_CORE_TOOLS

            for qname in SKILL_CORE_TOOLS:
                if qname not in core:
                    core.append(qname)
        return ToolPolicy(
            core_tools=core, search_k=t.search_k, max_active=t.max_active, denylist=list(t.denylist)
        )

    def extra_tool_entries(self) -> "list[tuple[BaseTool, str]]":
        t = self.spec.tools
        objs = [entry for entry in t.core if not isinstance(entry, str)]
        return [(obj, CUSTOM_NAMESPACE) for obj in objs] + [
            (obj, CUSTOM_NAMESPACE) for obj in t.deferred
        ]

    # ---- guardrails --------------------------------------------------------

    def load_policies(self) -> "PolicyConfig":
        s = self.spec
        if s.guardrails is not None:
            return self._synthesized_policy()
        if s.guardrail_policy is not None:
            return s.guardrail_policy
        from ziro.guardrails.policy_loader import load_policies

        return load_policies(_MISSING)

    def _synthesized_policy(self) -> "PolicyConfig":
        from ziro.guardrails.models import PolicyConfig, PolicyRule

        g = self.spec.guardrails
        assert g is not None

        def rules(side: str, count: int) -> list[PolicyRule]:
            return [
                PolicyRule(
                    name=f"{side}_{i}",
                    description=f"injected {side} backend {i}",
                    refusal_message=g.refusal_message,
                    backend=f"{side}_{i}",
                )
                for i in range(count)
            ]

        return PolicyConfig(
            enable_input_guard=bool(g.input),
            enable_output_guard=bool(g.output),
            backends={},
            input_rules=rules("custom_input", len(g.input)),
            output_rules=rules("custom_output", len(g.output)),
        )

    def guardrail_backend_objects(self) -> "dict[str, GuardrailBackend]":
        g = self.spec.guardrails
        if g is None:
            return {}
        out: "dict[str, GuardrailBackend]" = {
            f"custom_input_{i}": b for i, b in enumerate(g.input)
        }
        out.update({f"custom_output_{i}": b for i, b in enumerate(g.output)})
        return out

    # ---- policy objects: spec override or library default ------------------

    def load_mcp_config(self) -> McpSelector:
        return validate_mcp(
            McpSelector, {"servers": dict(self.spec.mcp_servers or {})}, source="AgentSpec.mcp_servers"
        )

    def load_compaction_config(self) -> "CompactionConfig":
        if self.spec.compaction is not None:
            return self.spec.compaction
        from ziro.core.config import load_compaction_config

        return load_compaction_config(_MISSING)

    def load_permissions(self) -> "PermissionPolicy":
        if self.spec.permissions is not None:
            return self.spec.permissions
        from ziro.core.config import load_permissions_policy

        return load_permissions_policy(_MISSING)

    @property
    def code_hooks(self) -> "tuple[Hook, ...]":
        return self.spec.code_hooks

    def load_hooks_config(self) -> "HooksConfig":
        if self.spec.hooks is not None:
            return self.spec.hooks
        from ziro.core.config import load_hooks_config

        return load_hooks_config(_MISSING)

    def load_subagent_policy(self) -> "SpawnPolicy":
        if self.spec.subagents is not None:
            return self.spec.subagents
        from ziro.core.config import load_subagent_policy

        return load_subagent_policy(_MISSING)

    def load_memory_config(self) -> "MemoryConfig":
        from ziro.memory.models import MemoryConfig

        if isinstance(self.spec.memory, MemoryConfig):
            return self.spec.memory  # explicit opt-in (may enable project memory)
        from ziro.core.config import load_memory_config

        # SDK stays hermetic (D8): a code-first agent never absorbs whatever
        # project-memory files happen to sit under ~/.ziro. Force OFF unless the
        # spec's MemoryConfig explicitly turns it on above.
        return load_memory_config(_MISSING).model_copy(
            update={"project_memory_enabled": False}
        )

    @property
    def host_memory_provider(self) -> "MemoryProvider | None":
        """A consumer-supplied memory backend, or ``None``.

        ``spec.memory`` is a host provider when it is set and is neither a
        ``BaseStore`` (store injection) nor a ``MemoryConfig`` (policy).
        """
        from langgraph.store.base import BaseStore

        from ziro.memory.models import MemoryConfig

        memory = self.spec.memory
        if memory is None or isinstance(memory, (MemoryConfig, BaseStore)):
            return None
        return cast("MemoryProvider", memory)

    def load_agents_md_config(self) -> "AgentsMdConfig":
        from ziro.agents_md import AgentsMdConfig

        return self.spec.agents_md or AgentsMdConfig(enabled=False)

    # ---- pure library defaults (not modeled on AgentSpec) -------------------

    def load_attachment_config(self):
        from ziro.core.config import load_attachment_config

        return load_attachment_config(_MISSING)

    def load_retry_config(self):
        from ziro.core.config import load_retry_config

        return load_retry_config(_MISSING)

    def load_webfetch_config(self) -> "WebFetchConfig":
        from ziro.core.config import load_webfetch_config

        return load_webfetch_config(_MISSING)

    def load_websearch_config(self) -> "WebSearchConfig":
        from ziro.core.config import load_websearch_config

        return load_websearch_config(_MISSING)

    def load_clarify_config(self) -> "ClarifyConfig":
        from ziro.core.config import load_clarify_config

        return load_clarify_config(_MISSING)

    def load_system_info_config(self) -> "SystemInfoConfig":
        from ziro.core.config import load_system_info_config

        return load_system_info_config(_MISSING)

    def load_fs_config(self) -> "FsConfig":
        from ziro.core.config import load_fs_config

        return load_fs_config(_MISSING)

    def load_plugin_config(self) -> "PluginConfig":
        """Plugin policy for a spec-driven agent. **Defaults to OFF** — a code-first
        agent surfaces zero plugins unless ``plugins=`` asked for them, so the same
        script behaves identically on two machines regardless of what is installed.
        Deliberately does NOT fall through to ``_MISSING``/library defaults: the
        library default (``PluginConfig()``, unset) is a permissive gate."""
        from ziro.spec import PluginConfig

        if self.spec.plugins is not None:
            return self.spec.plugins
        return PluginConfig(enabled=False)

    def load_shell_config(self) -> "ShellConfig":
        from ziro.core.config import load_shell_config

        return load_shell_config(_MISSING)

    def load_voice_config(self) -> "VoiceConfig":
        from ziro.core.config import load_voice_config

        return load_voice_config(_MISSING)

    def load_queue_config(self) -> "QueueConfig":
        from ziro.core.config import load_queue_config

        return load_queue_config(_MISSING)

    def load_handoff_config(self) -> "HandoffConfig":
        from ziro.core.config import load_handoff_config

        return load_handoff_config(_MISSING)

    def load_modes_config(self) -> "ModesConfig":
        """Execution modes for a spec-driven agent. A missing file already
        yields ``ModesConfig(enabled=False)`` (see ``load_modes_config``'s
        docstring), so the ``_MISSING`` sentinel gives the same hermetic
        off-by-default behavior as every other pure-library-default loader
        above — no special-casing needed (unlike ``load_plugin_config``,
        whose *unset* library default is permissive)."""
        from ziro.core.config import load_modes_config

        return load_modes_config(_MISSING)
