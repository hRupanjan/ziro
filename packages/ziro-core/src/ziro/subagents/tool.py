"""The spawn tools — built like ``make_meta_tools`` (F09).

``make_subagent_tools(spawn_ctx, policy)`` returns ``[spawn_subagent,
dispatch_subagents, get_subagent_transcript, read_subagent, kill_subagent]``, all
registered unconditionally. ``spawn_subagent`` and ``dispatch_subagents`` return a
``Command`` so the result ``ToolMessage`` and the ``subagent_runs`` ledger update
apply atomically — exactly the pattern ``load_tools`` / ``write_todos`` use, so the
existing tool-node Command merge handles them with no special casing. Every child,
foreground or background, is registered in the orchestrator's handle registry at
birth, so it is always pollable and killable regardless of how it was spawned.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from ziro.sources import SubagentLibrary
    from ziro.subagents.ceiling import SpawnCeiling
    from ziro.tools.registry import ToolRegistry

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from ziro.core.background import resolve_background
from ziro.subagents.models import SpawnPolicy, SubagentRunResult
from ziro.subagents.orchestrator import (
    SpawnContext,
    count_background_subagents,
    count_thread_spawns,
    drop_background_subagent,
    get_background_subagent,
    kill_background_subagent,
    load_transcript,
    read_background_subagent,
    run_subagents,
    start_background_subagent,
)


def _enumerate_children(
    policy: SpawnPolicy,
    subagents: "SubagentLibrary | None" = None,
    ceiling: "SpawnCeiling | None" = None,
    registry: "ToolRegistry | None" = None,
) -> str:
    """A short menu of dispatchable children for the tool description.

    When ``ceiling`` is given, each declared tool the ceiling would withhold
    under the parent's build-time mode (the default mode: a menu is rendered at
    build, with no thread yet) is marked ``(withheld)``. The authoritative check
    still runs at spawn (4.5/5.3): mode and grants can change after build."""
    from ziro.subagents.ceiling import ceiling_withheld
    from ziro.subagents.orchestrator import _spawnable_profiles

    lines = []
    verdicts: dict[tuple[object, object], bool | None] = {}  # one tree hash per plugin, not per agent
    for p in _spawnable_profiles(subagents):
        if p.agent_id in policy.denylist:
            continue
        if policy.allowed_children and p.agent_id not in policy.allowed_children:
            continue
        owner = getattr(p, "plugin_owner", None)
        key = (owner, getattr(p, "plugin_dir", None))
        if owner is not None and key in verdicts:
            setattr(p, "_trusted", verdicts[key])  # noqa: B010 - the profile caches its verdict here
        # Name the child's tools: a description alone let the parent send local
        # file reads to scout (web-only), which could not do them.
        try:
            declared = list(p.load_tool_policy().core_tools)
        except Exception:  # noqa: BLE001 -- a malformed child file must not hide the menu
            declared = []
        if owner is not None:
            verdicts.setdefault(key, getattr(p, "_trusted", None))
        tools: list[str] = []
        for entry in declared:
            label = entry.split(":")[-1]
            if ceiling is not None:
                qname = entry if ":" in entry else f"{entry}:*"
                if ":" not in entry and registry is not None and entry not in registry.namespaces():
                    # A bare concrete tool name: judge its qualified form, as a namespace token is.
                    qname = registry.resolve_qualified_name(entry) or qname
                if ceiling_withheld(
                    ceiling,
                    [qname],
                    config={"configurable": {}},
                    source_of=lambda _q: "local",
                    thread_grants=set(),
                    durable_grants=set(),
                ):
                    label = f"{label} (withheld)"
            tools.append(label)
        if getattr(p, "inherit_tools", False):
            suffix = " [tools: inherited from parent]"
        else:
            suffix = f" [tools: {', '.join(tools)}]" if tools else ""
        lines.append(f"{p.agent_id}: {p.description or p.name}{suffix}")
    return "; ".join(lines) if lines else "(none configured)"


def _render(result: SubagentRunResult) -> str:
    if result.status == "completed":
        text = f"[subagent {result.agent_id} → {result.run_id}]\n{result.summary}"
    else:
        text = f"[subagent {result.agent_id} {result.status}] {result.summary}" + (
            f" ({result.error})" if result.error else ""
        )
    if result.withheld:
        text += "\ntools withheld by parent ceiling: " + ", ".join(result.withheld)
    return text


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
    child_menu = _enumerate_children(
        policy,
        getattr(spawn_ctx, "subagents", None),
        getattr(spawn_ctx, "ceiling", None),
        getattr(spawn_ctx, "registry", None),
    )

    @tool
    async def spawn_subagent(
        agent_id: str,
        task: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
        background: bool = False,
    ) -> Command:
        """Delegate a self-contained subtask to a specialized child agent that runs
        in ISOLATED context and returns one concise result. The child CANNOT see
        this conversation; pass everything it needs in `task`. Use for research,
        review, or focused work you want kept out of this context.

        Set ``background=True`` for a long subtask you do not want to block this
        turn on: it returns a handle at once, and you read it with
        ``read_subagent(handle)`` or stop it with ``kill_subagent(handle)``. A
        child run in the foreground that outlives the configured timeout is not
        cancelled; it keeps running and you get its handle back instead.

        Note: this agent's subagent policy may force foreground or background
        regardless of what you pass here, and a headless run always blocks.
        """
        gate = _plugin_gate(agent_id, config)
        if gate is not None:
            return Command(update={"messages": [ToolMessage(gate, tool_call_id=tool_call_id)]})
        configurable = config.get("configurable") or {}
        thread_id = configurable.get("thread_id") or "_default"
        from ziro.core.resources import subagent_caps

        max_parallel, max_background = subagent_caps(policy)
        # Headless has no event loop after turn end, so a detached child would
        # have nothing to poll. Headless is therefore always `never`.
        interactive = bool(configurable.get("interactive"))
        # A plugin agent with `background: true` asks to detach; `never` and headless still win.
        try:
            from ziro.subagents.orchestrator import _child_profile

            forced = bool(getattr(_child_profile(agent_id, spawn_ctx.subagents), "force_background", False))
        except Exception:  # noqa: BLE001 - an unknown child must not break the spawn
            forced = False
        detach = interactive and resolve_background(policy.background, background or forced)

        if detach and count_background_subagents(thread_id) >= max_background:
            return Command(update={"messages": [ToolMessage(
                f"[background cap reached: {max_background} concurrent "
                f"subagents; wait for one to finish or kill_subagent one]",
                tool_call_id=tool_call_id,
            )]})
        if detach and count_thread_spawns(thread_id) >= policy.max_spawns_per_thread:
            return Command(update={"messages": [ToolMessage(
                f"[spawn budget reached: max_spawns_per_thread="
                f"{policy.max_spawns_per_thread} already spawned in this thread; "
                f"start a new thread or wait for existing runs to finish]",
                tool_call_id=tool_call_id,
            )]})

        handle = start_background_subagent(
            agent_id, task, state=state, config=config,
            spawn_ctx=spawn_ctx, policy=policy,
            on_done=getattr(spawn_ctx, "on_subagent_done", None),
            detached=detach,
        )
        if detach:
            return Command(update={"messages": [ToolMessage(
                f"Started subagent '{agent_id}' in the background as {handle!r} "
                f"(still running). Wait for it with read_subagent({handle!r}, wait_s=60); "
                f"stop with kill_subagent({handle!r}).",
                tool_call_id=tool_call_id,
            )]})

        bg = get_background_subagent(thread_id, handle)
        assert bg is not None  # just registered
        try:
            await asyncio.wait_for(bg.wait(), policy.timeout_s)
        except asyncio.TimeoutError:
            # Headless cannot poll a handle, and `never` opted out of detaching,
            # so both cancel instead of escalating.
            if not interactive or policy.background == "never":
                kill_background_subagent(thread_id, handle)
                return Command(update={"messages": [ToolMessage(
                    f"[subagent '{agent_id}' exceeded {policy.timeout_s:g}s and was "
                    f"cancelled]",
                    tool_call_id=tool_call_id,
                )]})
            if count_background_subagents(thread_id) >= max_background:
                kill_background_subagent(thread_id, handle)
                return Command(update={"messages": [ToolMessage(
                    f"[subagent '{agent_id}' exceeded {policy.timeout_s:g}s; background "
                    f"is full ({max_background}/{max_background}), so it "
                    f"was cancelled. Kill one with kill_subagent(<handle>) and retry.]",
                    tool_call_id=tool_call_id,
                )]})
            bg.detached = True
            return Command(update={"messages": [ToolMessage(
                f"[subagent {agent_id} exceeded {policy.timeout_s:g}s; still running "
                f"as {handle!r}. Wait for it with read_subagent({handle!r}, wait_s=60); stop with "
                f"kill_subagent({handle!r}).]",
                tool_call_id=tool_call_id,
            )]})
        except asyncio.CancelledError:
            # The turn itself was cancelled while we awaited inline. bg.wait()
            # shields the child's task, so it keeps running; without this the
            # registry entry would strand forever with detached=False, never
            # tripping the cap and never leaving _SUB_BG. Reclaim it: kill a
            # still-running child, drop one that finished in the meantime.
            if bg.status == "running":
                kill_background_subagent(thread_id, handle)
            else:
                drop_background_subagent(thread_id, handle)
            raise

        result = bg.result
        drop_background_subagent(thread_id, handle)
        if result is None:
            return Command(update={"messages": [ToolMessage(
                f"[subagent '{agent_id}' {bg.status} with no result]",
                tool_call_id=tool_call_id,
            )]})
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
        Gated by enable_parallel; max_parallel bounds how many run at once. Returns a
        handle per child, which you wait on with read_subagent(handle, wait_s=60).
        A headless run blocks and returns one result block per child instead. Prefer
        spawn_subagent for a single child."""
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

        configurable = config.get("configurable") or {}
        interactive = bool(configurable.get("interactive"))
        if not interactive:
            # Headless: no loop survives turn end, so gather inline as before.
            results = await run_subagents(
                tasks, state=state, config=config, spawn_ctx=spawn_ctx, policy=policy
            )
            return Command(update={
                "messages": [ToolMessage(_render_many(results), tool_call_id=tool_call_id)],
                "subagent_runs": [r.to_ref() for r in results],
            })

        # Interactive: every child detaches. max_parallel still bounds how many
        # RUN at once (the thread semaphore); the rest sit queued, which is why
        # queued runs are excluded from the max_background count.
        thread_id = configurable.get("thread_id") or "_default"
        from ziro.core.resources import subagent_caps

        max_parallel, max_background = subagent_caps(policy)
        running = count_background_subagents(thread_id)
        if running + len(tasks) > max_background:
            return Command(update={"messages": [ToolMessage(
                f"[background cap reached: {max_background} concurrent "
                f"subagents; {running} already running and this batch of "
                f"{len(tasks)} would exceed it. Wait for one to finish, "
                f"kill_subagent one, or split the batch.]",
                tool_call_id=tool_call_id,
            )]})
        # Detached children never write back into state["subagent_runs"], so
        # run_subagent's own len(state["subagent_runs"]) check never trips for
        # a fan-out. _SUB_SEQ counts every child ever registered for this
        # thread, so use that instead to bound total spawns.
        used = count_thread_spawns(thread_id)
        if used + len(tasks) > policy.max_spawns_per_thread:
            return Command(update={"messages": [ToolMessage(
                f"[spawn budget reached: max_spawns_per_thread="
                f"{policy.max_spawns_per_thread}; {used} already spawned in this "
                f"thread and this batch of {len(tasks)} would exceed it. Start a "
                f"new thread or wait for existing runs to finish.]",
                tool_call_id=tool_call_id,
            )]})

        # Each child gets the same per-index __pending_j padding run_subagents
        # uses, so run_subagent's max_spawns_per_thread check (which reads
        # len(state["subagent_runs"])) still sees the whole batch, not just
        # the unmodified parent state every child would otherwise share.
        handles = []
        for i, t in enumerate(tasks):
            local_state = dict(state)
            local_state["subagent_runs"] = list(state.get("subagent_runs", []) or []) + [
                {"run_id": f"__pending_{j}", "agent_id": "?", "status": "pending", "summary": ""}
                for j in range(i)
            ]
            handles.append(start_background_subagent(
                str(t["agent_id"]), str(t["task"]), state=local_state, config=config,
                spawn_ctx=spawn_ctx, policy=policy,
                on_done=getattr(spawn_ctx, "on_subagent_done", None),
                detached=True, gate_parallel=True,
            ))
        listing = "\n".join(
            f"  {h}: {t['agent_id']}" for h, t in zip(handles, tasks)
        )
        return Command(update={"messages": [ToolMessage(
            f"Dispatched {len(handles)} subagents in the background "
            f"({max_parallel} run at a time):\n{listing}\n"
            f"Wait on each with read_subagent(<handle>, wait_s=60); stop one with "
            f"kill_subagent(<handle>).",
            tool_call_id=tool_call_id,
        )]})

    @tool
    async def get_subagent_transcript(
        run_id: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Pull a past child run's full transcript by run_id (capped). Use ONLY when the
        compact result is insufficient — keeps the default path lean."""
        return load_transcript(spawn_ctx.store, config, run_id, policy.transcript_max_chars)

    @tool
    async def read_subagent(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        wait_s: float = 0,
    ) -> str:
        """Read a running child's status; once finished, its concise result. Pass
        wait_s (seconds) to block until the child finishes or the wait runs out,
        instead of polling in a loop. Use get_subagent_transcript(run_id) for the
        full transcript if needed."""
        thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
        # Waiting here costs one tool round; polling costs one per check, and a
        # harness eval caught a parent spending its whole step budget on
        # "[running]" replies. Capped at the policy's child timeout.
        deadline = time.monotonic() + max(0.0, min(float(wait_s), float(policy.timeout_s)))
        while True:
            status, result = read_background_subagent(thread_id, handle)
            if status == "unknown":
                return f"[no such subagent: {handle!r}]"
            if result is not None:  # completed / failed / terminal
                return _render(result)
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)
        return (
            f"[subagent {handle} {status}] Call read_subagent({handle!r}, wait_s=60) "
            "to wait for it instead of polling repeatedly."
        )

    @tool
    async def kill_subagent(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Cancel a running child and drop its handle. Works whether it was
        started in the background or is being awaited by this turn."""
        thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
        if kill_background_subagent(thread_id, handle):
            return f"Killed subagent {handle!r}."
        return f"[no such subagent: {handle!r}]"

    # Append the enumerated child menu to the spawn tool's description so the parent
    # LLM sees which children are dispatchable (docstrings must be literals, so we
    # extend the resolved tool description here rather than at definition time).
    spawn_subagent.description = f"{spawn_subagent.description}\nChildren available: {child_menu}"

    # Every tool registers unconditionally. Gating read/kill on a background flag
    # is what made a blocking child unstoppable.
    return [
        spawn_subagent, dispatch_subagents, get_subagent_transcript,
        read_subagent, kill_subagent,
    ]
