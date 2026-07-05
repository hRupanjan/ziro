"""`ChatSession` — the mutable live state of one interactive run.

The flat `chat()` body (app/main.py) becomes this object so the session-control
commands (`/agent`, `/model`, `/thread`, `/clear`) can rebuild llm / tool-registry
/ graph / config in place. The loop always reads `session.graph` / `session.config`,
so a mid-loop rebuild is transparent.

Note: `commands` is the *command* registry (the slash-command dispatch table);
`tool_registry` is the *tool* registry (`build_local_registry`). The plan text
conflated the two under one `registry` field — they are deliberately separate here.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Awaitable

from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore

    from app.commands.registry import CommandRegistry
    from ziro.core.agent_profiles import AgentProfile
    from ziro.core.flavour_apply import ApplyFlavourResult
    from ziro.core.flavours import FlavourManifest
    from ziro.io.attachments import AttachmentConfig
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry
    from ziro.voice.pipeline import VoiceSession


def _short_uuid() -> str:
    return uuid.uuid4().hex[:8]


def _empty_config() -> RunnableConfig:
    return {}


@dataclass
class ChatSession:
    """Live, mutable state of one interactive run."""

    user_id: str
    profile: "AgentProfile"
    thread_id: str
    # long-lived deps — opened once by the loop's `async with`, reused across switches
    store: "BaseStore"
    checkpointer: "BaseCheckpointSaver"
    langfuse_handler: "BaseCallbackHandler | None" = None
    # flavour-core (Phase B): the flavour selected at launch (None ⇒ no flavour
    # scoping — backward-compatible). Activated once in __post_init__.
    flavour: str | None = None

    # the slash-command dispatch table (handlers reach it via session.commands)
    commands: "CommandRegistry | None" = None

    # rebuilt objects (reassigned on a switch)
    llm: "BaseChatModel | None" = None
    tool_registry: "ToolRegistry | None" = None
    # F18: live MCP connection manager (owns sessions; a /mcp command + the F17
    # panel drive it). Rebuilt on /agent; preserved across /model.
    mcp_manager: "McpManager | None" = None
    graph: "CompiledStateGraph | None" = None
    config: RunnableConfig = field(default_factory=_empty_config)
    attach_cfg: "AttachmentConfig | None" = None
    active_model: str | None = None
    # F15: live reasoning effort (None ⇒ env / meta.yaml default). The /think command
    # mutates this and rebuilds; /model and /agent preserve it across their rebuilds.
    reasoning_effort: str | None = None

    # loop-coordination fields: a handler may queue an awaitable for the loop to
    # await (rebuilds are async), or a turn for the loop to invoke (/img).
    pending_coro: "Awaitable[None] | None" = None
    pending_human: "HumanMessage | None" = None

    # The turn task currently in flight (the REPL loop runs each turn as a task and
    # parks it here so /stop can cancel it mid-flight). None between turns.
    current_turn: "asyncio.Task[bool] | None" = None

    # F11 Voice I/O: a built VoiceSession (or None if voice is off/unavailable) and
    # the live on/off toggle the `/voice` command flips. The driver loop reads
    # `voice_on` each iteration to decide capture (mic vs console) and playback.
    voice_session: "VoiceSession | None" = None
    voice_on: bool = False

    # F22: the last-applied flavour (its capability results + pending notices). The
    # driver loop / TUI footer read `active_flavour` after an apply.
    _last_flavour: "ApplyFlavourResult | None" = None

    def __post_init__(self) -> None:
        """flavour-core (Phase B): resolve + activate ``flavour`` once, at build —
        so every load_*_config() call this session makes (starting with the
        rebuild_for_agent the caller runs right after construction) sees the
        right overlay from turn one. Authoritative either way — a None flavour
        clears any leftover active flavour rather than silently inheriting one."""
        from ziro.runtime.runner import _activate_flavour

        _activate_flavour(self.flavour)

    # ---- turn control ----

    def request_stop(self) -> bool:
        """Cancel the in-flight turn, if any. Returns True if a live turn was
        cancelled, False if nothing was running. Safe to call from any task."""
        turn = self.current_turn
        if turn is not None and not turn.done():
            turn.cancel()
            return True
        return False

    def reset_langfuse(self) -> None:
        """Recover the tracer after a stopped turn, and/or pick up a Langfuse
        key change made mid-session (/settings, F28): flush any old client and
        resolve a FRESH handler from the CURRENT env, then rebuild the config.

        ``reset_langfuse_handler()`` reads creds dynamically, so this is a
        plain (not ``or``-guarded) assignment: ``None`` now genuinely means
        "Langfuse is unconfigured" rather than "the fresh build happened to
        fail transiently" — the old ``or self.langfuse_handler`` fallback
        would have kept a stale handler alive and silently defeated turning
        tracing off (or on, since the old code short-circuited entirely when
        no handler was attached yet — see the removed early-return above)."""
        from ziro.core.config import reset_langfuse_handler

        self.langfuse_handler = reset_langfuse_handler()
        self.config = self._make_config()

    # ---- config ----

    def _make_config(self) -> RunnableConfig:
        """Rebuild the RunnableConfig from the current user/thread/agent."""
        from ziro.runtime.runner import _foreground_recursion_limit

        cfg: RunnableConfig = {
            # F27: bound the foreground graph so a stuck loop can't run forever.
            "recursion_limit": _foreground_recursion_limit(),
            "configurable": {
                "thread_id": self.thread_id,
                "user_id": self.user_id,
                "agent_id": self.profile.agent_id,
                # flavour-core (Phase C): graph nodes key memory/threads by this —
                # a thread keeps the memory of the flavour it was started under
                # even after an in-place /agent switch (every agent in a flavour
                # shares one memory), superseding the retired N2 agent-pinned
                # memory-key mechanism. None (no flavour) falls back to agent_id.
                "flavour": self.flavour,
            },
        }
        if self.langfuse_handler is not None:
            cfg["callbacks"] = [self.langfuse_handler]
            cfg["metadata"] = {
                "langfuse_user_id": self.user_id,
                "langfuse_session_id": self.thread_id,
            }
        return cfg

    # ---- builders (the heart of "full session control") ----

    async def rebuild_for_agent(self, agent_id: str) -> None:
        """/agent <id>: switch agent -> new profile, llm, tool-registry, graph, config.

        Mirrors the flat chat() startup sequence (build_local_registry + MCP ingest
        + register_subagent_tools + build_graph), now callable on demand. KEEPS the
        current thread + its history (N2's sticky-thread behavior) — memory is
        keyed by flavour (flavour-core, Phase C), so every agent in the SAME
        flavour already shares one memory and the new agent never cross-
        contaminates with (or loses) those memories."""
        from ziro.core.agent_profiles import get_agent_profile
        from ziro.core.config import get_agent_llm, get_default_model
        from ziro.graph.graph import build_graph
        from ziro.subagents.orchestrator import SpawnContext
        from ziro.tools.bootstrap import (
            build_local_registry,
            register_subagent_tools,
        )
        from ziro.tools.mcp_manager import McpManager

        profile = get_agent_profile(agent_id)  # raises ValueError if unknown
        if not profile.enabled:
            raise ValueError(f"Agent '{agent_id}' is disabled.")
        # Defense-in-depth (flavour-core invariant): every ChatSession agent build
        # flows through here (initial + /agent switches), so this is the single
        # chokepoint that keeps an out-of-flavour agent from ever running under the
        # active flavour's policy overlay — corrected to the flavour default.
        from ziro.runtime.runner import _flavour_safe_agent_id

        safe_id = _flavour_safe_agent_id(self.flavour, profile.agent_id)
        if safe_id != profile.agent_id:
            profile = get_agent_profile(safe_id)
        self.profile = profile

        # F15: preserve the live effort across an agent swap; get_agent_llm falls
        # back to the NEW agent's meta.yaml default when self.reasoning_effort is None.
        self.llm = get_agent_llm(profile, reasoning_effort=self.reasoning_effort)
        self.attach_cfg = profile.load_attachment_config()
        self.active_model = profile.model or get_default_model()

        self.tool_registry = build_local_registry(self.store, profile=profile)
        # F24: warm the embedding model on the provider's daemon thread so the first
        # search_tools/search_rag doesn't pay the cold model load. It overlaps the
        # (often slow) MCP connect below, hiding the cost; consumers block-until-ready
        # during warmup rather than degrading.
        from ziro.core.embeddings import get_provider

        get_provider().start_warming()
        # F18: live MCP connection manager replaces the stateless build+ingest. A
        # prior manager (agent switch) is torn down first. connect_all is non-fatal.
        if self.mcp_manager is not None:
            await self.mcp_manager.aclose()
        self.mcp_manager = McpManager(self.tool_registry, profile.load_mcp_config())
        await self.mcp_manager.connect_all()
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.tool_registry,
            parent_core=list(profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.tool_registry, spawn_ctx, profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.tool_registry, profile=profile,
        )
        self.config = self._make_config()

    async def rebuild_for_model(self, model: str) -> None:
        """/model <id>: change the model -> rebuild the llm (and the graph that binds
        it). Tool-registry is unchanged; only the bound model differs."""
        from ziro.compaction.window import resolve_output_budget
        from ziro.core.config import get_llm
        from ziro.graph.graph import build_graph
        from ziro.subagents.orchestrator import SpawnContext
        from ziro.tools.bootstrap import register_subagent_tools

        # Mirror get_agent_llm's budget math, but for an OVERRIDE model id.
        cfg = self.profile.load_compaction_config()
        max_out = resolve_output_budget(model, cfg)
        # F15: thread the CURRENT effort so a /model swap preserves the chosen effort.
        self.llm = get_llm(model, max_tokens=max_out,
                           reasoning_effort=self.reasoning_effort)
        self.active_model = model
        # Re-bind the subagent SpawnContext to the new llm, then rebuild the graph.
        assert self.tool_registry is not None  # rebuild_for_agent runs first at startup
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.tool_registry,
            parent_core=list(self.profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.tool_registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.tool_registry, profile=self.profile,
        )
        self.config = self._make_config()

    async def rebuild_for_effort(self, effort: str) -> None:
        """/think <high|medium|low|off>: re-bind the LLM at a new reasoning effort and
        rebuild the graph that binds it. Tool-registry unchanged (mirrors
        rebuild_for_model). Re-binds the CURRENT model (active_model override > the
        agent's pinned model > env) so /think and /model compose (F15)."""
        from ziro.compaction.window import resolve_output_budget
        from ziro.core.config import get_default_model, get_llm
        from ziro.graph.graph import build_graph
        from ziro.subagents.orchestrator import SpawnContext
        from ziro.tools.bootstrap import register_subagent_tools

        self.reasoning_effort = effort
        model = self.active_model or self.profile.model or get_default_model()
        max_out = resolve_output_budget(model, self.profile.load_compaction_config())
        self.llm = get_llm(model, max_tokens=max_out, reasoning_effort=effort)
        assert self.tool_registry is not None  # rebuild_for_agent runs first at startup
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.tool_registry,
            parent_core=list(self.profile.load_tool_policy().get("core_tools", [])),
        )
        register_subagent_tools(self.tool_registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.tool_registry, profile=self.profile,
        )
        self.config = self._make_config()

    # ---- flavours (F22 — this feature OWNS the flavour session API) ----

    def list_flavours(self) -> list["FlavourManifest"]:
        """All flavours across the config layers (most-specific first)."""
        from ziro.core.agent_profiles import all_flavours

        return all_flavours()

    @property
    def active_flavour(self) -> str | None:
        """The name of the last-applied flavour (F23 footer reads this), or None."""
        return self._last_flavour.flavour.name if self._last_flavour else None

    async def use_flavour(self, manifest: "FlavourManifest") -> "ApplyFlavourResult":
        """/flavour use <name>: apply a flavour to this live session — write its policy
        overrides into the project layer, ensure its capabilities via the F21 manager
        (guided fallback, never hard-fails), then swap the agent via rebuild_for_agent
        (+ model / effort when the manifest sets them). NOTE: like /agent, this starts
        a FRESH thread and reconnects MCP (rebuild_for_agent)."""
        from ziro.capabilities.manager import build_session_manager
        from ziro.core.flavour_apply import apply_flavour

        assert self.tool_registry is not None  # rebuild_for_agent runs first at startup
        manager = build_session_manager(self.profile, self.tool_registry, self.store)
        self._last_flavour = await apply_flavour(manifest, self, manager, mode="auto")
        return self._last_flavour

    async def rebuild_for_flavour(self, name: str) -> None:
        """/flavour <name> (flavour-core, Phase C): re-scope the WHOLE session to
        a different flavour — a heavier switch than /agent. Activates the
        flavour process-wide, rebuilds under its default agent, starts a FRESH
        thread (a flavour switch is a new memory/thread world, not sticky like
        an in-flavour /agent switch), and remembers it as the user's last
        flavour. Distinct from ``use_flavour`` (F22's project-bake capability
        system) — this is the scope-only runtime overlay (flavour_runtime)."""
        from ziro.core.agent_profiles import get_flavour
        from ziro.core.flavour_runtime import set_active_flavour
        from ziro.state.users import set_last_flavour

        manifest = get_flavour(name)  # raises ValueError if unknown
        set_active_flavour(manifest)
        self.flavour = name
        await self.rebuild_for_agent(manifest.default_agent)
        self.clear_thread()  # a flavour switch always starts fresh
        set_last_flavour(self.user_id, name)

    def switch_thread(self, thread_id: str) -> None:
        """/thread <id>: resume/switch a thread. The checkpointer already persists
        per-thread state; we only swap the id in the RunnableConfig — no rebuild of
        llm/registry/graph needed (same agent, same model)."""
        self._close_bash_session()
        self.thread_id = thread_id
        self.config = self._make_config()

    def clear_thread(self) -> None:
        """/clear: start a fresh thread on the SAME agent/model (drops in-context
        history for the new turns; old checkpoints remain resumable by id)."""
        self._close_bash_session()
        self.thread_id = f"{self.user_id}_{self.profile.agent_id}_{_short_uuid()}"
        self.config = self._make_config()

    async def delete_thread(self, thread_id: str) -> bool:
        """/threads (Del) · REPL ``/thread delete <n|id>``: permanently delete a
        thread's index entry + checkpointed conversation (never memory), via the
        live checkpointer. If it was the CURRENT thread, follow with the fresh-
        thread path — the session can't keep pointing at a purged thread."""
        from ziro.memory.checkpointer import delete_thread as _del

        ok = await _del(thread_id, checkpointer=self.checkpointer)
        if thread_id == self.thread_id:
            self.clear_thread()
        return ok

    async def rebuild_for_user(self, user_id: str) -> None:
        """/user <id>: switch the memory scope. Always a FRESH thread — another
        user's thread is never implicitly resumed. Graph/llm/registry are
        untouched (user flows through the RunnableConfig, not the build)."""
        from ziro.state.users import touch_user

        touch_user(user_id)  # validates + stamps + sets last_user
        self._close_bash_session()
        self.user_id = user_id
        self.thread_id = f"{user_id}_{self.profile.agent_id}_{_short_uuid()}"
        self.config = self._make_config()

    async def get_state_messages(self) -> list:
        """Read the live thread's checkpointed messages (empty list on any miss).

        Mirrors ``TurnRunner.get_state_messages`` — the REPL's ``/threads`` resume
        (A3 history replay) and any future transcript export need the same ASYNC
        state read (the checkpointer is async; a sync ``get_state`` would raise)."""
        try:
            assert self.graph is not None
            snapshot = await self.graph.aget_state(self.config)
            return list(snapshot.values.get("messages", [])) if snapshot else []
        except Exception:  # noqa: BLE001 — never let a transcript read crash the caller
            return []

    def _close_bash_session(self) -> None:
        """F27: tear down any persistent bash session bound to the CURRENT thread
        before we leave it, so a poisoned env / stray `cd` never leaks into the next
        thread. No-op unless shell ran in ``session: persistent`` mode."""
        from ziro.tools.shell import close_bash_session

        close_bash_session(self.thread_id)
