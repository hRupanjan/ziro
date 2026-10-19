"""``context: fork`` for ``#`` plugin skills: the run is a subagent spawned through the
normal orchestrator, so every spawn ceiling applies unchanged (inherited rights never
widen, the parent's permission ceiling, ``turn_exclude_tools``, ``agent_memory``).

Nothing here writes stdout or stderr: it is driven from the graph loop."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from ziro.core.agent_md import AgentDefinition
from ziro.core.agent_profiles import AgentProfile
from ziro.plugins.model_map import cc_effort_to_ziro, cc_model_to_token
from ziro.plugins.shell_blocks import MacroAborted
from ziro.plugins.tool_map import cc_to_ziro
from ziro.sources import AgentMeta, ProfileLike, SubagentLibrary, default_subagent_library
from ziro.subagents.models import SpawnPolicy, SubagentRunResult
from ziro.subagents.orchestrator import (
    SpawnContext,
    count_background_subagents,
    count_thread_spawns,
    run_subagent,
    start_background_subagent,
)

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

    from ziro.plugins.invocables import PluginInvocable

FORK_AGENT_ID = "fork"


@dataclass(frozen=True)
class ForkOutcome:
    handle: str | None
    result: SubagentRunResult | None
    agent_id: str


class _ForkLibrary(SubagentLibrary):
    """The base library plus this run's child profiles (never persisted or shared)."""

    def __init__(self, base: SubagentLibrary, extra: Mapping[str, ProfileLike]) -> None:
        super().__init__(base.sources, base.specs, max_entries=base.max_entries)
        self._base = base
        self._extra = dict(extra)

    def profile(self, agent_id: str) -> ProfileLike:
        return self._extra[agent_id] if agent_id in self._extra else self._base.profile(agent_id)

    def catalog(self, include_disabled: bool = True) -> list[AgentMeta]:
        metas = [m for m in self._base.catalog(include_disabled) if m.agent_id not in self._extra]
        return metas + [AgentMeta(i, p.name, p.description, True, "fork", "host", None) for i, p in self._extra.items()]


def _child(
    inv: PluginInvocable, base: SubagentLibrary, parent_profile: ProfileLike,
) -> tuple[str, dict[str, ProfileLike]]:
    """The child id and the profile overrides for this run (decision 26)."""
    fm = inv.frontmatter
    model, effort = cc_model_to_token(fm.model), cc_effort_to_ziro(fm.effort)
    exclude = tuple(cc_to_ziro(fm.disallowed_tools))
    if fm.agent:
        ids = {m.agent_id for m in base.catalog()}
        seg = inv.plugin_id.rsplit("/", 1)[-1]
        named = next((i for i in (fm.agent, f"{seg}:{fm.agent}") if i in ids), None)
        if named is not None:
            profile = base.profile(named)
            if not isinstance(profile, AgentProfile):
                return named, {}  # an SDK SpecProfile takes no override
            # a model override is a tier token on the active provider, so the pin is dropped with it
            return named, {named: dataclasses.replace(
                profile, disallowed_tools=(*profile.disallowed_tools, *exclude),
                model=model or profile.model, provider=None if model else profile.provider,
                reasoning_effort=effort or profile.reasoning_effort)}
    persona = parent_profile.load_agent_config().system_prompt
    generic = AgentProfile(
        agent_id=FORK_AGENT_ID, name=inv.name, description=f"Forked context for #{inv.name}", config_dir=None,
        model=model, provider=None, reasoning_effort=effort,
        definition=AgentDefinition({}, persona, FORK_AGENT_ID),
        plugin_owner=inv.plugin_id, plugin_dir=inv.plugin_root, plugin_tools=None, disallowed_tools=exclude,
    )
    return FORK_AGENT_ID, {FORK_AGENT_ID: generic}


async def run_skill_fork(
    inv: PluginInvocable,
    task: str,
    *,
    spawn_ctx: SpawnContext | None,
    config: RunnableConfig,
    parent_profile: ProfileLike,
    state: Mapping[str, object],
) -> ForkOutcome:
    if spawn_ctx is None:
        raise MacroAborted("subagents are not available in this session")
    load_policy = getattr(parent_profile, "load_subagent_policy", None)
    policy = cast(SpawnPolicy, load_policy()) if callable(load_policy) else SpawnPolicy()
    base = spawn_ctx.subagents or default_subagent_library()
    child_id, extra = _child(inv, base, parent_profile)
    if child_id == FORK_AGENT_ID and policy.allowed_children:
        policy = policy.model_copy(update={"allowed_children": [*policy.allowed_children, FORK_AGENT_ID]})
    ctx = dataclasses.replace(spawn_ctx, subagents=_ForkLibrary(base, extra))
    # the skill's disallowed-tools also bind this child's descendants (their rights come from
    # spawn_ctx.parent_core, not from the child), exactly as for an inline # run
    configurable = dict(config.get("configurable") or {})
    exclude = cc_to_ziro(inv.frontmatter.disallowed_tools)
    if exclude:
        configurable["turn_exclude_tools"] = list(dict.fromkeys([*(configurable.get("turn_exclude_tools") or []), *exclude]))
    run_config: RunnableConfig = {**config, "configurable": configurable}
    run_state = {"subagent_runs": [], **state}
    thread_id = str(configurable.get("thread_id") or "_default")
    if inv.frontmatter.background and bool(configurable.get("interactive")):
        from ziro.core.resources import subagent_caps

        _, max_background = subagent_caps(policy)
        if count_background_subagents(thread_id) >= max_background or count_thread_spawns(thread_id) >= policy.max_spawns_per_thread:
            return ForkOutcome(None, SubagentRunResult(
                run_id="-", agent_id=child_id, status="cap",
                summary="Background subagent budget exhausted for this thread."), child_id)
        handle = start_background_subagent(
            child_id, task, state=run_state, config=run_config, spawn_ctx=ctx, policy=policy,
            on_done=ctx.on_subagent_done, detached=True,
        )
        return ForkOutcome(handle, None, child_id)
    result = await run_subagent(child_id, task, state=run_state, config=run_config, spawn_ctx=ctx, policy=policy)
    return ForkOutcome(None, result, child_id)


def render_fork_result(name: str, outcome: ForkOutcome) -> str:
    from ziro.subagents.tool import _render

    assert outcome.result is not None
    return f"Result of #{name}:\n" + _render(outcome.result)
