"""``AgentSpec`` — the frozen object tree that IS an agent (monorepo phase 3).

Code-first single source of truth: ``create_agent(**kwargs)`` builds one,
``ziro.profiles.load(<agent-id-or-path>)`` parses YAML into one, and
``SpecProfile`` (``ziro.profiles.spec_profile``) adapts one to the
``AgentProfile`` duck-type the engine already consumes. Everything optional
falls back to today's defaults (env model, sqlite store/checkpointer, library
policy defaults).

Import cost: this module is dataclasses + typing only — no torch, no graph
stack, no pydantic at import time (config-model types are TYPE_CHECKING-only).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Mapping, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from ziro.usage import UsageListener, check_usage_listener

if TYPE_CHECKING:
    from pathlib import Path

    from langchain_core.tools import BaseTool
    from ziro.secrets import SecretStore
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore

    from ziro.compaction.models import CompactionConfig
    from ziro.agents_md import AgentsMdConfig
    from ziro.context import ContextProvider
    from ziro.guardrails.models import GuardrailBackend, PolicyConfig
    from ziro.hooks.models import Hook, HooksConfig
    from ziro.llm.adapter import LLMAdapter
    from ziro.memory.extract import ExtractFn
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import MemoryProvider
    from ziro.permissions.models import PermissionPolicy
    from ziro.sources import SkillDiscovery, Source
    from ziro.subagents.models import SpawnPolicy

__all__ = ["AgentSpec", "ToolConfig", "Guardrails", "PluginConfig"]


@dataclass(frozen=True)
class ToolConfig:
    """Tool surface tiers. ``core`` entries are qualified names (``"rag:search_rag"``,
    ``"tasks"``, ``"fs:*"``) and/or ``BaseTool`` objects (registered under the
    ``custom`` namespace and bound every turn). ``deferred`` objects are registered
    but only activate via the ``load_tools`` discovery surface. Numeric defaults
    mirror ``load_tool_policy()``'s missing-file defaults."""

    core: tuple[Union[str, "BaseTool"], ...] = ()
    deferred: tuple["BaseTool", ...] = ()
    search_k: int = 5
    max_active: int = 20
    denylist: tuple[str, ...] = ()


@dataclass(frozen=True)
class PluginConfig:
    """Plugin policy — what plugin surfacing is PERMITTED for an agent.

    Used at both ends: what ``create_agent(plugins=...)`` accepts, and what
    ``plugin_config.yaml`` parses into. Policy only — the per-thread/global
    toggles (``threads.json`` overrides, ``plugins_state.json``) keep expressing
    what is currently ON; this expresses the ceiling they operate under.

    Every field is optional, and **unset is distinct from an explicit False**:
    ``enabled=None`` defers to the next layer, ``enabled=False`` means no
    plugins. ``allow`` / ``deny`` hold plugin ids or globs, matched with F06
    permission semantics (``ziro.permissions.policy._matches``).
    """

    enabled: bool | None = None
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    preapproved_marketplaces: tuple[str, ...] = ()
    agent_shell: tuple[str, ...] = ()
    # D101: the opt-in that lets a plugin monitor line start a TUI turn. Off by
    # default: a monitor line then only reaches the model on the next turn (D56).
    # The REPL never starts a turn by itself.
    monitor_wake: bool = False


def _none_is_empty(value: object) -> object:
    # ``allow:`` with no value (its last item commented out) has always meant none.
    return [] if value is None else value


_GlobList = Annotated[
    list[str], BeforeValidator(_none_is_empty, json_schema_input_type=list[str] | None)
]


class PluginsSection(BaseModel):
    """The ``plugins`` section as written (``plugin_config.yaml``). Strict, with
    unknown keys rejected: any invalid value makes the loader fail closed as a
    whole, because dropping one field (an ``allow`` or ``deny``) would widen the
    plugin set. The runtime type stays the frozen ``PluginConfig``."""

    model_config = ConfigDict(strict=True, extra="forbid")

    enabled: bool | None = Field(
        default=None,
        description="false surfaces no plugins for this agent. Unset leaves the gate open "
        "(allow and deny still apply).",
    )
    allow: _GlobList = Field(default_factory=list, description="Plugin id globs this agent may use.")
    deny: _GlobList = Field(
        default_factory=list, description="Plugin id globs this agent never uses; deny wins over allow."
    )
    preapproved_marketplaces: _GlobList = Field(
        default_factory=list,
        description="Marketplace URLs registered as fetch origins. Consent and trust still apply.",
    )
    agent_shell: _GlobList = Field(
        default_factory=list,
        description='Plugin ids, or "*", whose agents may use shell under the parent\'s shell rules. '
        "Trusted plugins only; a parent that asks before shell still withholds it.",
    )
    monitor_wake: bool = Field(
        default=False,
        description="In the TUI, a plugin monitor line that arrives while idle starts a turn "
        "(at most once per 30 s per monitor, and at most 3 wake turns per 5 minutes); "
        "lines during a turn wait for its end. "
        "The REPL never starts a turn by itself.",
    )


@dataclass(frozen=True)
class Guardrails:
    """Injected guardrail backends. Each backend satisfies the
    ``ziro.guardrails.GuardrailBackend`` protocol; every entry becomes one
    ``block``-severity rule on its side."""

    input: tuple["GuardrailBackend", ...] = ()
    output: tuple["GuardrailBackend", ...] = ()
    refusal_message: str = "I'm unable to process that request."


@dataclass(frozen=True)
class AgentSpec:
    """The single source of truth for what an agent is.

    ``llm`` is an ``LLMAdapter`` object (used as-is), a model-id string (built via
    the normal env/provider path), or ``None`` (env default model). ``memory`` is a
    ``BaseStore`` object (injected as THE long-term store), a ``MemoryConfig``
    (reflection policy; store stays the sqlite/postgres default), a
    ``MemoryProvider`` (a host memory backend: it serves index, search, read, save
    and forget and no ziro store is involved), or ``None``.
    ``guardrails`` (injected backend objects) takes precedence over
    ``guardrail_policy`` (a YAML-shaped ``PolicyConfig``, produced by
    ``ziro.profiles.load``).

    ``plugins`` is the plugin policy gate; ``None`` means the surface default
    applies, which for a spec-driven agent is OFF (hermetic — a code-first agent
    must not inherit whatever plugins the developer happens to have installed).
    """

    name: str = "custom"
    description: str = ""
    llm: Union["LLMAdapter", str, None] = None
    system_prompt: str | None = None
    soul_prompt: str | None = None
    intro: str | None = None
    fallback_messages: tuple[str, ...] = ()
    tools: ToolConfig = field(default_factory=ToolConfig)
    guardrails: Guardrails | None = None
    guardrail_policy: "PolicyConfig | None" = None
    memory: Union["BaseStore", "MemoryConfig", "MemoryProvider", None] = None
    checkpointer: "BaseCheckpointSaver | None" = None
    # A prebuilt LangGraph graph an SDK host supplies, run as a child in place of a
    # ziro-compiled graph (F45 phase 5). The orchestrator passes it the
    # ceiling-filtered registry view in ``configurable["registry"]`` (the graph must
    # use that view) and the labelled ``ask_human``; a raw ``interrupt()`` takes the
    # 5.1 fallback. A compiled graph cannot be rebuilt from a spawn record, so
    # recovery of one fails closed.
    compiled: "CompiledStateGraph | None" = None
    compaction: "CompactionConfig | None" = None
    permissions: "PermissionPolicy | None" = None
    subagents: "SpawnPolicy | None" = None
    mcp_servers: Mapping[str, dict] | None = None
    hooks: "HooksConfig | None" = None
    code_hooks: tuple["Hook", ...] = ()  # D27: Python callables, run ahead of the YAML hooks
    reasoning_effort: str | None = None
    plugins: PluginConfig | None = None
    context: tuple["ContextProvider", ...] = ()
    agents_md: "AgentsMdConfig | None" = None
    # Host sources for skills and subagent definitions (2.3). All three None =
    # the ambient default pair; any of them set = an explicit host set. Order:
    # sources, then skills dirs, then agents dirs/specs. ``skill_discovery``
    # selects the skills delivery mode; ``skill_catalog_limits`` bounds "auto".
    sources: tuple["Source", ...] | None = None
    skills: tuple[str | Path, ...] | None = None
    agents: tuple["AgentSpec | str | Path", ...] | None = None
    skill_discovery: "SkillDiscovery" = "legacy"
    skill_catalog_limits: tuple[int, int] = (30, 6000)
    # Host fact extractor (C4). Runs only when ``MemoryConfig.extract`` is true.
    extractor: "ExtractFn | None" = None
    # F57: where this agent reads API keys. Set, only this store is read (not the process env).
    secret_store: "SecretStore | None" = None
    on_usage: UsageListener | None = None

    def __post_init__(self) -> None:
        check_usage_listener(self.on_usage)
