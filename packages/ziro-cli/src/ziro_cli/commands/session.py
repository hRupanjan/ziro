"""`ChatSession` — the mutable live state of one interactive run.

The flat `chat()` body (ziro_cli/main.py) becomes this object so the session-control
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
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable, Literal, cast

from langchain_core.runnables import RunnableConfig

from ziro.core.trust import one_trust_pass

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore

    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.repl_input import ReplInput
    from ziro.core.agent_profiles import AgentProfile
    from ziro.lsp.manager import LspManager
    from ziro.plugins.invocables import PendingMacro
    from ziro.core.flavour_apply import ApplyFlavourResult
    from ziro.core.flavours import FlavourManifest
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.graph.approvals import ApprovalQueue
    from ziro.hooks.runner import HookRunner
    from ziro.fs.models import FsConfig
    from ziro.io.attachments import AttachmentConfig
    from ziro.modes.models import ModesConfig
    from ziro.spec import PluginConfig
    from ziro.state.fork import ForkPoint
    from ziro.subagents.orchestrator import SpawnContext
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry
    from ziro.voice.pipeline import VoiceSession


def _new_thread_id() -> str:
    return uuid.uuid4().hex


def _empty_config() -> RunnableConfig:
    return {}


def _move_monitors(
    old_thread_id: str, new_thread_id: str, *, drop_lines: bool = False
) -> None:
    """The plugin monitors follow the thread that is now active.

    They are session level (a thread switch does not stop them), so their
    lines are re-keyed to the new thread: the model of that thread reads them
    and the REPL prints them there. ``drop_lines`` drops them instead
    (``/clear``: the conversation was cleared).

    Never raises: a broken monitor state must not break the switch."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().switch_thread(
            old_thread_id, new_thread_id, drop_pending=drop_lines
        )
    except Exception:  # noqa: BLE001 - a clear must never raise
        pass


def _drop_monitor_lines(thread_id: str) -> None:
    """Drop the monitor lines a cleared conversation had not read.

    Never raises: a broken monitor state must not break the clear."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().drop_thread_lines(thread_id)
    except Exception:  # noqa: BLE001 - a clear must never raise
        pass


def build_graph(*args: Any, **kwargs: Any) -> Any:
    """Thin, lazily-importing forwarder to ``ziro.graph.graph.build_graph``.

    A REAL module-level name (unlike the function-local imports the rest of
    this file deliberately keeps — see the module docstring) so tests can
    ``monkeypatch.setattr(ziro_cli.commands.session, "build_graph", ...)`` the way
    they already do for ``ziro.core.config``/``ziro.tools.bootstrap`` symbols.
    The import itself stays deferred to CALL time: merely importing this
    module (as ``ziro_cli.commands.builtins`` does, and — critically — the TUI's
    ``ZiroTUI._register_commands()``, called eagerly whenever a runner is
    provided at construction, e.g. the demo app / tests) must stay torch-free
    (F26) — ``ziro.graph.graph`` pulls in the graph stack (→ torch) the moment
    it's actually imported, not merely referenced."""
    from ziro.graph.graph import build_graph as _build_graph

    return _build_graph(*args, **kwargs)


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
    approval_queue: "ApprovalQueue" = field(init=False, repr=False)

    # the slash-command dispatch table (handlers reach it via session.commands)
    commands: "CommandRegistry | None" = None

    # rebuilt objects (reassigned on a switch)
    llm: "BaseChatModel | None" = None
    tool_registry: "ToolRegistry | None" = None
    # F18: live MCP connection manager (owns sessions; a /mcp command + the F17
    # panel drive it). Rebuilt on /agent; preserved across /model.
    mcp_manager: "McpManager | None" = None
    # PR 8: plugin language servers of this session (ziro/lsp/); None until a trusted, active plugin
    # declares one. One manager per session: reconciled on a rebuild/switch, ended by shutdown_lsp.
    lsp_manager: "LspManager | None" = None
    spawn_ctx: "SpawnContext | None" = None
    # the one hook runner of this session (graph, spawn context, model-switch events); rebuilt with the graph
    _hook_runner: "HookRunner | None" = field(default=None, init=False, repr=False)
    graph: "CompiledStateGraph | None" = None
    config: RunnableConfig = field(default_factory=_empty_config)
    attach_cfg: "AttachmentConfig | None" = None
    fs_cfg: "FsConfig | None" = None  # the file policy of the last agent build: `read_file` and the lsp tools share it
    # plugin-config: the plugin policy ceiling for this agent (None ⇒ no gating,
    # today's behavior). Resolved once in __post_init__ (AFTER flavour activation
    # — flavour activation changes what the config loaders see, same invariant as
    # TurnRunner) and re-resolved in rebuild_for_agent (a different agent has a
    # different plugin_config.yaml). Read by ziro_cli.commands.prompt_macros._session_gate
    # so the REPL enforces plugin policy exactly like the TUI's TurnRunner.plugin_gate.
    plugin_gate: "PluginConfig | None" = None
    active_model: str | None = None
    # F: provider↔model coupling (REPL parity with TurnRunner) — the provider the
    # CURRENT active_model actually belongs to. Set by rebuild_for_agent/
    # rebuild_for_model (inferred/resolved) and restored by switch_thread from the
    # thread's persisted choice (threads_index.set_thread_llm/thread_llm).
    active_provider: str | None = None
    # F15: live reasoning effort (None ⇒ env / meta.yaml default). The /think command
    # mutates this and rebuilds; /model and /agent preserve it across their rebuilds.
    reasoning_effort: str | None = None
    # Modes (Spec B): this agent's execution-mode config + the thread's live mode
    # name. Resolved in __post_init__ (mirrors plugin_gate) and re-resolved on an
    # agent/thread switch (rebuild_for_agent / switch_thread); reset to "normal" on
    # a brand-new thread (clear_thread / rebuild_for_user).
    modes_config: "ModesConfig | None" = None
    mode: str = "normal"
    # /side (F44): this session's side Q&As per thread, in memory only (never saved).
    side_history: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    # loop-coordination fields: a handler may queue an awaitable for the loop to
    # await (rebuilds are async), or a turn for the loop to invoke (e.g. a handler-built
    # human message). `@path` references are expanded in the graph, not here.
    pending_coro: "Awaitable[None] | None" = None
    pending_human: "HumanMessage | None" = None
    # a # run with trusted shell blocks or `context: fork`: the front-end finishes it
    pending_macro: "PendingMacro | None" = None
    # F34.3: a staged (fetched, not-yet-committed) plugin install awaiting a
    # /plugins confirm|cancel decision (surface-agnostic consent, no blocking).
    pending_plugin_install: "Any" = None
    # A command source waiting for its ask-first yes: (install arg, ref, exact command text).
    pending_plugin_command: tuple[str, str | None, str] | None = None
    # An installed plugin whose update is pending trust, waiting for /plugins confirm.
    pending_plugin_retrust: tuple[str, str] | None = None
    # The REPL's ONE reader of the terminal (the producer task in ziro_cli/main.py
    # owns it). A slash command that needs an answer (e.g. `/plugins config`)
    # asks THIS reader, so exactly one reader consumes each line: a second reader
    # on the same stdin races the chat reader and the typed answer is sent to the
    # model as a chat message. None outside the REPL (the TUI has its own input).
    repl_input: "ReplInput | None" = None
    # `/plugins trust <id>` step one: (plugin id, content hash) whose grants were shown
    pending_plugin_trust: tuple[str, str] | None = None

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
        from ziro.graph.approvals import ApprovalQueue

        self.approval_queue = ApprovalQueue()

        _activate_flavour(self.flavour)
        # plugin-config: resolve the plugin policy gate AFTER the flavour is
        # activated (same ordering invariant as TurnRunner.__init__) so it sees
        # the right config-layer overlay. Without this, ChatSession has no
        # ``plugin_gate`` attribute and _session_gate() silently falls through to
        # permissive (None) for every REPL-dispatched slash command.
        from ziro.plugins.discovery import _resolve_plugin_gate

        self.plugin_gate = _resolve_plugin_gate(self.profile)
        # Modes (Spec B): resolve this agent's mode config + the thread's stored
        # mode once at build (mirrors plugin_gate directly above; no reset-to-
        # default reconciliation here — that's only meaningful on a SWITCH, see
        # _refresh_mode, since a mismatch on first build has nothing to correct).
        from ziro.state.threads_index import thread_mode

        self.modes_config = self._load_modes_config()
        self.mode = thread_mode(self.thread_id, self.modes_config.start_name())
        # plugin-config: register any preapproved marketplaces as fetch origins,
        # mirroring TurnRunner.__init__ (the driver-mirror convention this class
        # already documents above) so a REPL-only user — no TurnRunner ever
        # built in this process — gets the same benefit. Discovery-only:
        # consent + trust are untouched. Best-effort.
        try:
            from ziro.plugins.marketplace import register_preapproved

            register_preapproved(self.plugin_gate)
        except Exception:  # noqa: BLE001 — never break a build on a marketplace
            pass

    # ---- turn control ----

    def _plugins_headless(self) -> bool:
        """The REPL is attended (the config says ``plugins_headless: False``), so trust may be recorded."""
        return False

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

    # ---- modes (Spec B) ----

    def _load_modes_config(self) -> "ModesConfig":
        """Load ``self.profile``'s modes config, defensively — a test double
        (e.g. ``FakeProfile`` in tests/test_commands.py) may not implement
        ``load_modes_config`` at all, unlike the real ``AgentProfile``/
        ``SpecProfile``, so a missing method degrades to the same opt-in-off
        default the loader itself returns for a missing file."""
        from ziro.modes.models import ModesConfig

        loader = getattr(self.profile, "load_modes_config", None)
        return loader() if loader is not None else ModesConfig(enabled=False)

    def _refresh_mode(self) -> None:
        """Reload ``modes_config`` from the (possibly new) profile and re-resolve
        the thread's stored mode against it. Used on an agent/thread switch — a
        stored mode name the new config doesn't define resets to its default and
        persists the correction; a disabled/mode-less config is left alone (no
        spurious write)."""
        from ziro.state.threads_index import set_thread_mode, thread_mode

        self.modes_config = self._load_modes_config()
        self.mode = thread_mode(self.thread_id, self.modes_config.start_name())
        if (
            self.modes_config.enabled
            and self.modes_config.modes
            and self.modes_config.by_name(self.mode) is None
        ):
            self.mode = self.modes_config.default_name()
            set_thread_mode(self.thread_id, self.mode)

    def set_mode(self, name: str) -> None:
        """Persist a live mode switch (``/mode``) and update the in-memory
        badge/cycle state to match."""
        from ziro.state.threads_index import set_thread_mode

        set_thread_mode(self.thread_id, name)
        self.mode = name
        # D56: the mode is part of the chain a plugin monitor is vetted with,
        # so a monitor that runs under the new mode is vetted again (and one
        # the new mode refuses is stopped).
        self._revalidate_monitors()

    def cycle_mode(self) -> str:
        """Advance to the next mode in the agent's list (wrapping) and persist
        it. A no-op — returns the current mode unchanged — when the agent has
        modes disabled or declares none."""
        if self.modes_config is None or not self.modes_config.enabled or not self.modes_config.modes:
            return self.mode
        self.set_mode(self.modes_config.next_name(self.mode))
        return self.mode

    # ---- config ----

    def _make_config(self) -> RunnableConfig:
        """Rebuild the RunnableConfig from the current user/thread/agent."""
        from ziro.core.paths import resolve_workspace_root
        from ziro.runtime.runner import _foreground_recursion_limit

        cfg: RunnableConfig = {
            # F27: bound the foreground graph so a stuck loop can't run forever.
            "recursion_limit": _foreground_recursion_limit(self.profile),
            "configurable": {
                "thread_id": self.thread_id,
                "session_id": self.thread_id,
                "user_id": self.user_id,
                "agent_id": self.profile.agent_id,
                # Gateway seam: memory/scratch resolvers read this instead of
                # falling back to process cwd (Task 7).
                "workspace": str(resolve_workspace_root()),
                # flavour-core (Phase C): graph nodes key memory/threads by this —
                # a thread keeps the memory of the flavour it was started under
                # even after an in-place /agent switch (every agent in a flavour
                # shares one memory), superseding the retired N2 agent-pinned
                # memory-key mechanism. None (no flavour) falls back to agent_id.
                "flavour": self.flavour,
                # Subagents inherit the session's live provider (they never pin one).
                "provider": self.active_provider,
                # plugin-config: the policy ceiling every surfacing seam filters
                # the thread's active plugin set through (active_ids_from_configurable).
                # None ⇒ no gating (today's behavior).
                "plugin_gate": self.plugin_gate,
                # The REPL is an interactive session: trusted plugin agents keep tools.
                "plugins_headless": False,
                # D56: the REPL is an interactive session, so plugin monitors run
                # here (the key is the single start seam's gate). `-p`, a queue
                # job and the SDK never set it.
                "monitors": True,
            },
        }
        if self.lsp_manager is not None:  # PR 8: the graph seam and the child config read it
            cfg["configurable"]["lsp_manager"] = self.lsp_manager
        if self.langfuse_handler is not None:
            cfg["callbacks"] = [self.langfuse_handler]
            cfg["metadata"] = {
                "langfuse_user_id": self.user_id,
                "langfuse_session_id": self.thread_id,
            }
        return cfg

    # ---- shared build helpers (DRY tail for rebuild_for_agent/_model/_effort
    # and switch_thread's light restore-rebind) ----

    def _thread_pair(self) -> tuple[str, str, bool]:
        """Resolve the thread before building an adapter, including on REPL startup."""
        from ziro.core.config import compatible_model, get_default_provider
        from ziro.llm.capabilities import model_owner
        from ziro.llm.model_tiers import resolve_model_token
        from ziro.state.threads_index import thread_llm

        stored_provider, stored_model = thread_llm(self.thread_id)
        provider = stored_provider or self.profile.provider or get_default_provider()
        if stored_model:
            provider = stored_provider or model_owner(stored_model, provider)
            return provider, resolve_model_token(stored_model, provider) or stored_model, True
        model = compatible_model(self.profile.model, provider, self.profile.provider)
        return provider, model, bool(stored_provider)

    def _build_override_llm(self, model: str, provider: str | None) -> None:
        """Build ``self.llm`` for an explicit (model, provider) pair: model-aware
        output budget + the CURRENT reasoning effort + the agent's retry policy.
        Shared by rebuild_for_model, rebuild_for_effort, and switch_thread's
        restore-rebind."""
        from ziro.compaction.window import resolve_output_budget
        from ziro.core.config import get_llm

        max_out = resolve_output_budget(model, self.profile.load_compaction_config(), provider)
        self.llm = get_llm(
            model, max_tokens=max_out, reasoning_effort=self.reasoning_effort,
            provider=provider, retry_cfg=self.profile.load_retry_config(),
        )

    @one_trust_pass()
    def _bind_graph(self) -> None:
        """(Re)bind the F09 subagent SpawnContext to ``self.llm`` + rebuild the graph
        over the live tool_registry, then refresh the RunnableConfig. The identical
        tail shared by rebuild_for_agent / rebuild_for_model / rebuild_for_effort and
        switch_thread's restore. Sync (no MCP touch) — safe on the light path."""
        from ziro.memory.write_scopes import profile_write_kinds
        from ziro.subagents.ceiling import build_spawn_ceiling
        from ziro.subagents.orchestrator import SpawnContext
        from ziro.tools.bootstrap import register_subagent_tools

        assert self.tool_registry is not None  # rebuild_for_agent runs first at startup
        from ziro.graph.graph import build_hook_runner

        # One runner per session, as in TurnRunner._wire_graph: build_hook_runner tolerates a
        # profile without load_hooks_config (a test double), which gets no native hooks.
        hook_runner = build_hook_runner(self.profile, headless=self._plugins_headless(), top_level=True)
        hook_runner.adopt_session(self._hook_runner)  # a rebuild is not a new session
        self._hook_runner = hook_runner
        spawn_ctx = SpawnContext(
            llm=self.llm, store=self.store, checkpointer=self.checkpointer,
            registry=self.tool_registry,
            parent_core=list(self.profile.load_tool_policy().core_tools),
            subagents=getattr(self.profile, "subagent_library", None),
            skills=getattr(self.profile, "skill_library", None),
            memory_write_kinds=profile_write_kinds(self.profile),
            ceiling=build_spawn_ceiling(self.profile),
            runner=hook_runner,
        )
        self.spawn_ctx = spawn_ctx
        register_subagent_tools(self.tool_registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            self.llm, self.store, self.checkpointer,
            registry=self.tool_registry, profile=self.profile,
            model=self.active_model, provider=self.active_provider,
            hook_runner=hook_runner,
        )
        self.config = self._make_config()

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
        from ziro.core.config import get_agent_llm
        from ziro.tools.bootstrap import build_local_registry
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

        self.active_provider, self.active_model, overridden = self._thread_pair()
        if overridden:
            self._build_override_llm(self.active_model, self.active_provider)
        else:
            self.llm = get_agent_llm(profile, reasoning_effort=self.reasoning_effort)
        self.attach_cfg = profile.load_attachment_config()
        # plugin-config: re-resolve for the NEW profile — a different agent has a
        # different plugin_config.yaml; keeping the old gate around would leak the
        # previous agent's policy (mirrors TurnRunner.switch_agent).
        from ziro.plugins.discovery import _resolve_plugin_gate

        self.plugin_gate = _resolve_plugin_gate(self.profile)
        # Modes (Spec B): a different agent has a different modes_policy.yaml (or
        # none) — reload it and reset the thread's stored mode if the new agent
        # doesn't define it (mirrors the plugin_gate re-resolve directly above).
        self._refresh_mode()

        self.fs_cfg = profile.load_fs_config()
        self.tool_registry = build_local_registry(self.store, profile=profile)
        # PR 8: plugin LSP servers + lsp:* tools for the new agent (the following _bind_graph
        # rebuilds self.config, which carries the manager).
        self._resync_plugin_lsp()
        # F18: live MCP connection manager replaces the stateless build+ingest.
        # connect_all is non-fatal.
        # F33.4: fold enabled plugins' MCP servers in (http/sse always; stdio only
        # when the plugin is trusted). The REPL is interactive → headless=False.
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )

        from ziro.tools.mcp_catalog import resolve_agent_mcp

        mcp_cfg = merge_plugin_mcp_servers(
            resolve_agent_mcp(profile), headless=False,
            active_ids=effective_active_ids(self.thread_id, gate=self.plugin_gate))
        if self.mcp_manager is None:
            self.mcp_manager = McpManager(self.tool_registry, mcp_cfg)
        else:  # an agent switch: a server both agents use stays connected
            await self.mcp_manager.rebind(self.tool_registry, mcp_cfg)
        await self.mcp_manager.connect_all()
        self._bind_graph()
        # D56: the new agent has its own shell policy, so the plugin monitors
        # that are running are vetted again (and one the new agent refuses is
        # stopped).
        self._revalidate_monitors()

    def _revalidate_monitors(self) -> None:
        """Re-vet the running plugin monitors (an agent or a mode switch)."""
        try:
            from ziro.core.paths import resolve_workspace_root
            from ziro.plugins.monitors import revalidate_monitors

            revalidate_monitors({
                "agent_id": getattr(self.profile, "agent_id", None),
                "thread_id": getattr(self, "thread_id", None),
                "workspace": str(resolve_workspace_root()),
            })
        except Exception:  # noqa: BLE001 - a broken chain holds nothing back
            pass

    async def _state_messages(self) -> list:
        """The live thread's checkpointed messages (empty on any miss), for the model-switch events."""
        try:
            assert self.graph is not None
            snapshot = await self.graph.aget_state(self.config)
            return list(snapshot.values.get("messages", [])) if snapshot else []
        except Exception:  # noqa: BLE001 - a hook payload detail, never worth failing a switch
            return []

    async def rebuild_for_model(
        self, model: str, provider: str | None = None, *, source: Literal["command", "picker"] | None = None,
        approve: Callable[[InterruptRequest], Awaitable[InterruptResponse]] | None = None,
    ) -> None:
        """/model <id>: change the model -> rebuild the llm (and the graph that binds
        it). Tool-registry is unchanged; only the bound model + provider differ.

        The thread keeps the chosen provider and model across agent changes and resumes.

        ``source`` marks a switch the user asked for (D78, mirrors TurnRunner.switch_model):
        PreModelSwitch may refuse it (``ModelSwitchRefused``) or ask the human via ``approve``,
        PostModelSwitch follows. ``None`` is an internal rebind and fires nothing."""
        from ziro.core.config import get_default_provider
        from ziro.llm.capabilities import model_owner
        from ziro.llm.model_tiers import resolve_model_token

        provider = provider or model_owner(
            model, self.active_provider or self.profile.provider or get_default_provider(),
        )
        prev, data = self.active_model or "", None
        if source is not None and self._hook_runner is not None:
            from ziro.hooks.model_switch import gate_model_switch, model_switch_data

            data = model_switch_data(prev, model, model, source, await self._state_messages())
            await gate_model_switch(self._hook_runner, self.config, data, approve)
        # F15: _build_override_llm threads the CURRENT effort so a /model swap
        # preserves the chosen effort.
        model = resolve_model_token(model, provider) or model
        self._build_override_llm(model, provider)
        self.active_model = model
        self.active_provider = provider
        from ziro.state.threads_index import set_thread_llm

        set_thread_llm(self.thread_id, provider, model)
        self._bind_graph()
        if data is not None and self._hook_runner is not None:
            from ziro.hooks.model_switch import post_model_switch

            await post_model_switch(
                self._hook_runner, self.config, self.thread_id, {**data, "to_model": model})

    def hold_pair(self) -> None:
        """Store the pair this thread runs on with it, so it stays when the defaults move."""
        from ziro.state.threads_index import set_thread_llm

        set_thread_llm(self.thread_id, self.active_provider, self.active_model or None)

    def keep_pair(self) -> None:
        """Hold the pair of a chat that had a provider, when the defaults moved or its provider is
        signed out. Twin of ``TurnRunner.keep_pair``."""
        from ziro.llm.custom import connection_problem
        from ziro.llm.not_connected import NotConnectedAdapter

        if self.llm is None or not self.active_provider or isinstance(self.llm, NotConnectedAdapter):
            return
        pair = (self.active_provider, self.active_model or "")
        if self._thread_pair()[:2] != pair or connection_problem(*pair):
            self.hold_pair()

    async def rebind(self) -> None:
        """Build the adapter and the graph again after a login changed. Stores nothing."""
        self.active_provider, self.active_model, _ = self._thread_pair()
        self._build_override_llm(self.active_model, self.active_provider)
        self._bind_graph()

    async def waits_for(self) -> str | None:
        """Why this chat cannot send now (a text for the user), or None. A login saved since the
        last turn is picked up here. Twin of ``TurnRunner.waits_for``."""
        from ziro.llm.custom import connection_problem, sync_custom_provider
        from ziro.llm.registry import login_changed

        self.keep_pair()
        provider, model, _ = self._thread_pair()
        problem = connection_problem(provider, model)
        if problem is None and login_changed(self.llm, provider):
            sync_custom_provider(provider)
            await self.rebind()
        return problem

    async def rebuild_for_effort(self, effort: str) -> None:
        """/think <high|medium|low|off>: re-bind the LLM at a new reasoning effort and
        rebuild the graph that binds it. Tool-registry unchanged (mirrors
        rebuild_for_model). Re-binds the CURRENT model (active_model override > the
        agent's pinned model > env) so /think and /model compose (F15). Re-binds
        under the CURRENT active_provider (set by the rebuild_for_agent/
        rebuild_for_model that must already have run) — effort is orthogonal to
        provider, so it's threaded through unchanged, never re-derived here."""
        from ziro.core.config import get_default_model

        self.keep_pair()
        self.reasoning_effort = effort
        model = self.active_model or self.profile.model or get_default_model(self.active_provider)
        self._build_override_llm(model, self.active_provider)
        self.active_model = model
        self._bind_graph()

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

    @asynccontextmanager
    async def turn_overrides(self, overrides: "Mapping[str, object] | None") -> AsyncIterator[None]:
        """D87, REPL twin of ``TurnRunner._turn_overrides``: a ``#`` run's model,
        effort and disallowed-tools apply to the turn it starts, then restore. The
        model pins to the active provider (one pair); tools are only ever removed;
        ``set_thread_llm`` is never called, so the thread's own choice is untouched."""
        if not overrides:
            yield
            return
        from ziro.core.config import get_default_model
        from ziro.llm.model_tiers import resolve_model_token

        saved = (self.llm, self.active_model, self.reasoning_effort)
        model, effort, exclude = (overrides.get(k) for k in ("model", "effort", "exclude_tools"))
        rebuilt = bool(model or effort)
        try:
            if effort:
                self.reasoning_effort = str(effort)
            if rebuilt:
                current = self.active_model or self.profile.model or get_default_model(self.active_provider)
                target = (resolve_model_token(str(model), self.active_provider) if model and self.active_provider else None) or current
                self._build_override_llm(target, self.active_provider)
                self.active_model = target
                self._bind_graph()
            if exclude:
                self.config["configurable"]["turn_exclude_tools"] = list(cast("list[str]", exclude))
            yield
        finally:
            try:
                self.llm, self.active_model, self.reasoning_effort = saved
                if rebuilt:
                    self._bind_graph()
            finally:
                self.config["configurable"].pop("turn_exclude_tools", None)

    def switch_thread(self, thread_id: str) -> None:
        """/thread <id>: resume/switch a thread — restore its stored (provider,
        model) choice AND rebind the llm/graph to it when the pair actually
        changed (mirrors TurnRunner.switch_thread; reuses the live tool_registry).
        A thread with no explicit choice (stored (None, None)) resolves to the
        agent's current default pair. Also schedules a per-thread MCP reconcile on
        ``pending_coro`` (thread-scoped plugins) — the live McpManager is
        reconciled to the resumed thread's active plugin set at the next
        turn-end boundary."""
        prev = (self.active_provider, self.active_model)
        self._close_bash_session()
        old_thread = getattr(self, "thread_id", "")
        from ziro.runtime.turns import release_own_turn

        release_own_turn(old_thread, getattr(getattr(self, "checkpointer", None), "spawn_records", None))
        self.thread_id = thread_id
        self.pending_macro = None  # a queued macro belongs to the thread it was typed in
        self.pending_plugin_trust = None
        # The plugin monitors are session level: their lines follow the thread
        # that is now active (the model of that thread reads them).
        _move_monitors(old_thread, thread_id)
        provider, model, _ = self._thread_pair()
        self.active_provider, self.active_model = provider, model
        # Modes (Spec B): same agent, but a DIFFERENT thread has its own stored
        # mode — reload + reconcile it against this (unchanged) agent's config.
        self._refresh_mode()
        if (provider, model) != prev and self.tool_registry is not None:
            self._build_override_llm(model, provider)
            self._bind_graph()
        else:
            self.config = self._make_config()
        if (provider, model) != prev and self._hook_runner is not None:
            from ziro.hooks.model_switch import fire_resume_switch, model_switch_data

            fire_resume_switch(self._hook_runner, self.config, thread_id,
                               model_switch_data(prev[1] or "", model, model, "resume", []))
        # Thread-scoped plugins: reconcile MCP + refresh the sidebar for the new
        # thread's active set at the next turn-end boundary.
        self.pending_coro = self._resync_plugin_mcp()

    async def resume_pending(self) -> None:
        """Offer and, when requested, continue a turn left by a dead process."""
        from ziro.graph.approvals import make_ask_human
        from ziro.graph.interrupts import MAX_INTERRUPT_ROUNDS, InterruptRequest, resume_value
        from ziro.graph.journal import close_round
        from ziro.runtime.turns import IndexMarker, TurnScope, offer_cut_off

        assert self.graph is not None
        from ziro.subagents.recovery import child_recovery

        children = child_recovery(self.spawn_ctx, self.profile, self.config, self.approval_queue, self.thread_id)
        if await offer_cut_off(self.approval_queue, self.graph, self.config, self.store, self.thread_id,
                               children=children) != "continue":
            return

        async def close(_thread_id: str) -> None:
            assert self.graph is not None
            await close_round(self.graph, self.config, self.store)

        marker = IndexMarker(self.thread_id, getattr(getattr(self, "checkpointer", None), "spawn_records", None), self.user_id)
        async with TurnScope(self.approval_queue, self.thread_id, marker=marker, on_close=close) as scope:
            self.config["configurable"].update({
                "ask_human": make_ask_human(self.approval_queue, scope=scope.scope, depth=0, lineage=()),
                "session_id": self.thread_id, "turn_id": scope.turn_id,
            })
            from langgraph.types import Command

            invoke_input: dict | Command | None = None
            for _ in range(MAX_INTERRUPT_ROUNDS):
                result = await self.graph.ainvoke(invoke_input, config=self.config, durability="sync")
                if not (interrupts := result.get("__interrupt__")):
                    break
                resumes = {}
                for interrupt in interrupts:
                    request = InterruptRequest(**interrupt.value)
                    answer = await asyncio.wrap_future(self.approval_queue.push(request, scope=scope.scope))
                    resumes[interrupt.id] = resume_value(request, answer)
                invoke_input = Command(resume=resumes)

    async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
        """/fork (F44): copy this thread at an agent reply to a new thread and switch to it.
        ``switch_thread`` queues the plugin resync on ``pending_coro``; it is awaited here so
        the caller's own ``pending_coro`` (the one running this) does not drop it. Raises
        ``ForkRefused``."""
        from ziro.state.fork import fork_thread

        new = await fork_thread(self.thread_id, at_message_id=at_message_id, name=name,
                                checkpointer=self.checkpointer)
        self.switch_thread(new)
        resync, self.pending_coro = self.pending_coro, None
        if resync is not None:
            await resync
        return new

    async def fork_points(self) -> "list[ForkPoint]":
        """/fork (F44): this thread's fork points, each marked whether it can still be forked."""
        from ziro.state.fork import fork_points, mark_unavailable

        msgs = await self.get_state_messages()
        return await mark_unavailable(fork_points(msgs), self.thread_id, checkpointer=self.checkpointer, messages=msgs)

    async def side_question(self, question: str, prior: "Sequence[tuple[str, str]]") -> str:
        """/side (F44): a tool-less answer over this thread's latest checkpoint; nothing is
        saved. Raises ``ValueError`` on a thread with no messages."""
        from ziro.runtime.side import side_question

        assert self.llm is not None and self.tool_registry is not None  # built at startup
        return await side_question(
            self.thread_id, question, prior=prior, checkpointer=self.checkpointer, llm=self.llm,
            profile=self.profile, registry=self.tool_registry, config=self.config,
            model=self.active_model, provider=self.active_provider)

    def _resync_plugin_lsp(self) -> None:
        """PR 8: reconcile plugin LSP servers + lsp:* tools for this thread and agent. Headless is
        the session's own answer (the REPL is attended, so False, as ``plugins_headless`` in the
        config says); ``shutdown_lsp`` (the REPL's teardown) and the manager's atexit hook end the
        servers. Never raises."""
        if self.tool_registry is None:
            return
        try:
            from ziro.core.paths import resolve_workspace_root
            from ziro.lsp import sync_session_lsp

            self.lsp_manager = sync_session_lsp(
                self.lsp_manager, self.tool_registry, thread_id=self.thread_id, gate=self.plugin_gate,
                headless=self._plugins_headless(), workspace=resolve_workspace_root(),
                fs_cfg=self.fs_cfg or self.profile.load_fs_config())
            conf = self.config.get("configurable")
            if conf is not None:  # in place: session_start_source / turn_exclude_tools must survive
                if self.lsp_manager is not None:
                    conf["lsp_manager"] = self.lsp_manager
                else:
                    conf.pop("lsp_manager", None)
        except Exception:  # noqa: BLE001 - LSP is optional; never break a switch
            from loguru import logger

            logger.opt(exception=True).debug("LSP resync skipped")

    async def shutdown_lsp(self) -> None:
        """Stop the plugin language servers (bounded: a short grace, then the group kill). The REPL's
        session end calls it first. Never raises; a cancelled teardown still kills the groups."""
        mgr, self.lsp_manager = self.lsp_manager, None
        if mgr is None:
            return
        self.config.get("configurable", {}).pop("lsp_manager", None)
        try:
            await mgr.ashutdown()
        except asyncio.CancelledError:
            mgr.kill_all_now()
            raise
        except Exception:  # noqa: BLE001 - never raise during teardown
            mgr.kill_all_now()

    async def _resync_plugin_mcp(self) -> None:
        """Reconcile the live McpManager to THIS thread's active plugin set (connect
        newly-active plugin servers, disconnect ones the thread deactivated). Cheap
        no-op when there is no manager. Best-effort, never raises into the loop.
        Also reconciles the plugin LSP servers, which need no MCP manager."""
        self._resync_plugin_lsp()
        mgr = getattr(self, "mcp_manager", None)
        prof = getattr(self, "profile", None)
        if mgr is None or prof is None:
            return
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )

        # The REPL is always interactive (only TurnRunner carries a headless
        # mode) → headless=False, matching rebuild_for_agent's own merge.
        headless = False
        active = effective_active_ids(self.thread_id, gate=self.plugin_gate)
        from ziro.tools.mcp_catalog import resolve_agent_mcp

        merged = merge_plugin_mcp_servers(
            resolve_agent_mcp(prof), headless=headless, active_ids=active)
        try:
            await mgr.sync_servers(merged)
        except Exception:  # noqa: BLE001 — MCP reconcile is best-effort
            pass

    def clear_thread(self) -> None:
        """/clear: start a fresh thread on the SAME agent/model (drops in-context
        history for the new turns; old checkpoints remain resumable by id)."""
        self._close_bash_session()
        old_thread = getattr(self, "thread_id", "")
        # D101: the monitors survive a /clear, but the lines the cleared
        # conversation had not read belong to the thread that is gone.
        _drop_monitor_lines(old_thread)
        self.thread_id = _new_thread_id()
        self.pending_macro = None
        self.pending_plugin_trust = None
        self.mode = "normal"  # a brand-new thread has no stored mode yet
        self.config = self._make_config()
        if self.lsp_manager is not None:  # the servers' gate is the NEW thread's active set
            self._resync_plugin_lsp()
        _move_monitors(old_thread, self.thread_id)

    async def end_session(self, reason: str = "other") -> None:
        """SessionEnd for the current thread, off the loop and bounded (never raises)."""
        from ziro.runtime.runner import afire_session_end

        await afire_session_end(self.profile, self.thread_id, reason=reason, runner=self._hook_runner)

    async def clear_conversation(self) -> None:
        """/clear (D96): SessionEnd (reason ``clear``) for the old thread, then a fresh thread whose first
        SessionStart has source ``clear``. Old checkpoints stay resumable by id."""
        old = self.thread_id
        await self.end_session("clear")
        # D101: the monitors survive a /clear, but the lines the cleared
        # conversation had not read belong to the thread that is gone.
        _drop_monitor_lines(old)
        self.clear_thread()
        # The rest of the per-thread state follows the new thread (the lines
        # that arrive from now on belong to it).
        _move_monitors(old, self.thread_id)
        self.config["configurable"]["session_start_source"] = "clear"

    async def compact_now(self, instructions: str = "") -> list[str]:
        """/compact [instructions] (D96): compact this thread now, no model call. Returns the notices."""
        from ziro.compaction.node import run_manual_compaction

        assert self.graph is not None
        return await run_manual_compaction(self.graph, self.config, enabled=self.profile.load_compaction_config().enabled,
                                           instructions=instructions)

    async def delete_thread(self, thread_id: str) -> bool:
        """/threads (Del) · REPL ``/thread delete <n|id>``: permanently delete a
        thread's index entry + checkpointed conversation (never memory), via the
        live checkpointer. If it was the CURRENT thread, follow with the fresh-
        thread path — the session can't keep pointing at a purged thread."""
        from ziro.memory.checkpointer import delete_thread as _del
        from ziro.subagents.orchestrator import close_subagent_bg
        from ziro.tools.shell import close_bash_session

        ok = await _del(thread_id, checkpointer=self.checkpointer, store=self.store)
        # The thread is gone for good; clear_thread() below only covers the
        # CURRENT-thread case.
        close_bash_session(thread_id)
        close_subagent_bg(thread_id)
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
        old_thread = getattr(self, "thread_id", "")
        self.user_id = user_id
        self.thread_id = _new_thread_id()
        self.pending_macro = None
        self.pending_plugin_trust = None
        self.mode = "normal"  # a brand-new thread has no stored mode yet
        self.config = self._make_config()
        if self.lsp_manager is not None:  # the servers' gate is the NEW thread's active set
            self._resync_plugin_lsp()
        # The plugin monitors are session level: their lines follow the thread
        # that is now active.
        _move_monitors(old_thread, self.thread_id)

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
        from ziro.subagents.orchestrator import close_subagent_bg
        from ziro.tools.shell import close_bash_session

        close_bash_session(self.thread_id)
        close_subagent_bg(self.thread_id)  # cancel detached bg subagents too
