"""The spawn tools — built like ``make_meta_tools`` (F09).

``make_subagent_tools(spawn_ctx, policy)`` returns ``[spawn_subagent,
dispatch_subagents, get_subagent_transcript]``. Each is async and returns a
``Command`` so the result ``ToolMessage`` and the ``subagent_runs`` ledger update
apply atomically — exactly the pattern ``load_tools`` / ``write_todos`` use, so the
existing tool-node Command merge handles them with no special casing.
"""

from __future__ import annotations

from typing import Annotated

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from ziro.subagents.models import SpawnPolicy, SubagentRunResult
from ziro.subagents.orchestrator import (
    SpawnContext,
    load_transcript,
    run_subagent,
    run_subagents,
)


def _enumerate_children(policy: SpawnPolicy) -> str:
    """A short menu of dispatchable children for the tool description."""
    from ziro.core.agent_profiles import list_subagent_profiles

    lines = []
    for p in list_subagent_profiles():
        if p.agent_id in policy.denylist:
            continue
        if policy.allowed_children and p.agent_id not in policy.allowed_children:
            continue
        lines.append(f"{p.agent_id}: {p.description or p.name}")
    return "; ".join(lines) if lines else "(none configured)"


def _render(result: SubagentRunResult) -> str:
    if result.status == "completed":
        return f"[subagent {result.agent_id} → {result.run_id}]\n{result.summary}"
    return f"[subagent {result.agent_id} {result.status}] {result.summary}" + (
        f" ({result.error})" if result.error else ""
    )


def _render_many(results: list[SubagentRunResult]) -> str:
    return "\n\n".join(_render(r) for r in results)


def _plugin_gate(agent_id: str, config: RunnableConfig) -> str | None:
    """If ``agent_id`` is a plugin-owned subagent inactive for this thread, return a
    decline message; else None. Never raises (surfacing is best-effort)."""
    try:
        from ziro.plugins.discovery import (
            active_ids_from_configurable,
            plugin_subagent_owners,
        )

        owner = plugin_subagent_owners().get(agent_id)
        if owner is None:
            return None
        active = active_ids_from_configurable((config or {}).get("configurable", {}))
        if owner not in active:
            return (f"Subagent '{agent_id}' belongs to plugin '{owner}', which is not "
                    f"active in this thread (/plugins enable {owner}).")
    except Exception:  # noqa: BLE001
        return None
    return None


def make_subagent_tools(spawn_ctx: SpawnContext, policy: SpawnPolicy) -> list:
    child_menu = _enumerate_children(policy)

    @tool
    async def spawn_subagent(
        agent_id: str,
        task: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> Command:
        """Delegate a self-contained subtask to a specialized child agent that runs in
        ISOLATED context and returns one concise result. The child CANNOT see this
        conversation; pass everything it needs in `task`. Use for research, review, or
        focused work you want kept out of this context."""
        gate = _plugin_gate(agent_id, config)
        if gate is not None:
            return Command(update={"messages": [ToolMessage(gate, tool_call_id=tool_call_id)]})
        result = await run_subagent(
            agent_id, task, state=state, config=config, spawn_ctx=spawn_ctx, policy=policy
        )
        return Command(update={
            "messages": [ToolMessage(_render(result), tool_call_id=tool_call_id)],
            "subagent_runs": [result.to_ref()],  # _append_runs dedupes by run_id
        })

    @tool
    async def dispatch_subagents(
        tasks: list[dict],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> Command:
        """Parallel fan-out: run several children concurrently. tasks=[{agent_id, task}].
        Gated by enable_parallel; capped by max_parallel. Returns one result block per
        child. Prefer spawn_subagent for a single child."""
        if not policy.enable_parallel:
            return Command(update={"messages": [ToolMessage(
                "Parallel dispatch is disabled (subagent_policy.enable_parallel=false). "
                "Use spawn_subagent for one child at a time.",
                tool_call_id=tool_call_id,
            )]})
        blocked = [t for t in tasks if _plugin_gate(str(t.get("agent_id", "")), config)]
        if blocked:
            names = ", ".join(str(t.get("agent_id", "")) for t in blocked)
            return Command(update={"messages": [ToolMessage(
                f"These subagents are inactive plugins in this thread: {names}. "
                "Enable them with /plugins enable <id> or drop them.",
                tool_call_id=tool_call_id)]})
        results = await run_subagents(
            tasks, state=state, config=config, spawn_ctx=spawn_ctx, policy=policy
        )
        return Command(update={
            "messages": [ToolMessage(_render_many(results), tool_call_id=tool_call_id)],
            "subagent_runs": [r.to_ref() for r in results],
        })

    @tool
    async def get_subagent_transcript(
        run_id: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Pull a past child run's full transcript by run_id (capped). Use ONLY when the
        compact result is insufficient — keeps the default path lean."""
        return load_transcript(spawn_ctx.store, config, run_id, policy.transcript_max_chars)

    # Append the enumerated child menu to the spawn tool's description so the parent
    # LLM sees which children are dispatchable (docstrings must be literals, so we
    # extend the resolved tool description here rather than at definition time).
    spawn_subagent.description = f"{spawn_subagent.description}\nChildren available: {child_menu}"

    return [spawn_subagent, dispatch_subagents, get_subagent_transcript]
