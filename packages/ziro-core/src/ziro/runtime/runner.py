"""Shared run-one-turn core for every Ziro front-end (TUI, ``-p`` headless,
the ``chat_once`` single-shot).

Owns the single copy of: profile resolve → build llm/registry/graph → the
interrupt-aware ``ainvoke``/resume loop. Front-ends inject an interrupt *renderer*
(``render_interactive`` / a TUI modal / ``render_non_interactive``) and optionally
an *event sink* (the TUI uses ``astream`` for incremental paint), and consume a
``TurnResult`` whose ``to_json()`` is the exact ``chat_once`` JSON contract.

This is the F12 de-duplication lever: the interactive REPL, the headless ``-p``
path, and the single-shot ``chat_once`` all funnel their turn through
``TurnRunner.run_turn`` — there is one setup block and one resume loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import uuid
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, AsyncIterator, Awaitable, Callable, Literal, Optional, cast

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ziro.runtime.turns import IndexMarker
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener

    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.store.base import BaseStore

    from ziro.core.agent_profiles import AgentProfile
    from ziro.graph.steer import SteerSource
    from ziro.plugins.invocables import PendingMacro
    from ziro.core.flavour_apply import ApplyFlavourResult
    from ziro.core.flavours import FlavourManifest
    from ziro.hooks.events import EventChannel
    from ziro.hooks.runner import HookRunner
    from ziro.modes.models import ModesConfig
    from ziro.sources import ProfileLike
    from ziro.state.fork import ForkPoint
    from ziro.subagents.orchestrator import SpawnContext
    from ziro.lsp.manager import LspManager
    from ziro.lsp.config import LspServerSpec
    from ziro.tools.registry import ToolRegistry

from ziro.core.trust import one_trust_pass
from ziro.graph.graph import build_graph
from ziro.graph.journal import close_round
from ziro.graph.interrupts import (
    MAX_INTERRUPT_ROUNDS,
    InterruptRequest,
    InterruptResponse,
    render_non_interactive,
    resume_value,
)
from ziro.code.config import CODE_EVENTS
from ziro.graph.state import TURN_OVERRIDES_KEY, collect_code_calls, collect_turn_reply, extract_text
from ziro.hooks.model_switch import ModelSwitchRefused  # noqa: F401 - re-exported: the TUI prints it in red
from ziro.hooks.model_switch import model_switch_data as _model_switch_data
from ziro.io.attachments import build_turn
from ziro.core.agent_profiles import select_profile
from ziro.core.config import get_agent_llm, get_langfuse_handler
from ziro.core.paths import resolve_workspace_root
from ziro.core.resources import scratch_setting
from ziro.core.thread_titles import maybe_title_thread
from ziro.memory.checkpointer import get_checkpointer
from ziro.memory.store import get_store
from ziro.tools.bootstrap import build_local_registry
from ziro.tools.mcp_manager import McpManager
# Task 6: moved to ziro.plugins.discovery so ziro.graph.graph can use it too
# without a circular import (this module imports graph.graph above at module
# level). Re-exported here so existing call sites (``R._resolve_plugin_gate``)
# are unaffected.
from ziro.plugins.discovery import _resolve_plugin_gate  # noqa: F401

# Consolidation §6: fire-and-forget LLM titling tasks, held so they aren't GC'd
# mid-flight (a bare create_task() ref can be collected before it completes).
_TITLE_TASKS: set = set()

# An interrupt renderer maps a request → a response. Sync (render_interactive /
# render_non_interactive) or async (the TUI modal awaits a human button press).
Renderer = Callable[[InterruptRequest], "InterruptResponse"] | Callable[
    [InterruptRequest], "Awaitable[InterruptResponse]"
]
EventSink = Callable[[dict], None]  # TUI-only: incremental stream/state events

# F27: default foreground graph super-step bound (queue=50, subagents=25 already
# set theirs). Env override keeps ops flexible without a code change.
_DEFAULT_FOREGROUND_RECURSION_LIMIT = 80

# Headless exit code for a turn that stopped unfinished at the step limit (the
# reply is still printed; 1 stays "error"). Resume with the same --thread.
EXIT_STEP_LIMIT = 3


def _activate_flavour(flavour: str | None) -> None:
    """flavour-core (Phase B): resolve ``flavour`` to its manifest and make it
    the process-wide active flavour (or clear it, on ``None``). Shared by
    TurnRunner's ``__init__`` and ChatSession's ``__post_init__``."""
    from ziro.core.flavour_runtime import set_active_flavour

    manifest = None
    if flavour:
        from ziro.core.agent_profiles import get_flavour

        manifest = get_flavour(flavour)
    set_active_flavour(manifest)


def _flavour_safe_agent_id(flavour: str | None, agent_id: str) -> str:
    """Defense-in-depth (flavour-core invariant): if a flavour is active and
    ``agent_id`` is NOT one of its member agents, return the flavour's
    ``default_agent`` instead — so an out-of-flavour agent (e.g.
    ``--agent researcher --flavour chat``) can never run under that flavour's
    policy overlay. A no-op when there's no flavour, a member match, or the
    flavour lists no members. Shared by TurnRunner, ChatSession, and the queue
    worker so all three build paths enforce the same invariant."""
    if not flavour:
        return agent_id
    from ziro.core.agent_profiles import flavour_agents, get_flavour

    members = flavour_agents(flavour)
    if members and agent_id not in members:
        return get_flavour(flavour).default_agent
    return agent_id


def _maybe_clear_scratch_on_resume(thread_id: str, workspace, clear: bool) -> None:
    """Wipe a resumed thread's scratch when clear_on_resume is set. No-op
    otherwise (a fresh thread already gets a fresh, empty dir)."""
    if clear:
        from ziro.fs.scratch import clear_thread_scratch

        clear_thread_scratch(thread_id, workspace)


def _rekey_monitors(old_thread_id: str, new_thread_id: str, *, drop_lines: bool = False) -> None:
    """The plugin monitors follow the thread that is now active.

    They are session level (a thread switch does not stop them), so their lines
    are re-keyed to the new thread: the model of that thread reads them and the
    REPL prints them there. ``drop_lines`` drops them instead (``/clear``: the
    conversation was cleared).

    Never raises: a broken monitor state must not break a thread switch."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().switch_thread(
            old_thread_id, new_thread_id, drop_pending=drop_lines
        )
    except Exception:  # noqa: BLE001 - a thread switch must never raise
        pass


def _drop_monitor_lines(thread_id: str) -> None:
    """Drop the plugin monitor lines a cleared conversation had not read.

    Never raises: a broken monitor state must not break a clear."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().drop_thread_lines(thread_id)
    except Exception:  # noqa: BLE001 - a clear must never raise
        pass


def _foreground_recursion_limit(profile: "AgentProfile | None" = None) -> int:
    """Super-step bound for one foreground turn: ``ZIRO_RECURSION_LIMIT``, else
    the agent's ``tools.recursion_limit``, else the default. A coding agent
    needs far more than the default (a 20-module fix took ~60 steps)."""
    import os

    raw = os.environ.get("ZIRO_RECURSION_LIMIT")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    if profile is not None:
        try:
            limit = profile.load_tool_policy().recursion_limit
        except Exception:  # noqa: BLE001 — a test double or broken config: use the default
            limit = None
        if limit:
            return limit
    return _DEFAULT_FOREGROUND_RECURSION_LIMIT


@dataclass
class TurnResult:
    """Everything any front-end needs from one turn — superset of the chat_once
    JSON contract plus the message tail the TUI paints."""

    thread_id: str
    agent_id: str
    reply: str
    guardrail_blocked: bool = False
    guardrail_reason: Optional[str] = None
    guardrail_category: Optional[str] = None
    interrupted: bool = False
    interrupts: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)  # final graph result (TUI reads todos/tools)
    # The turn hit its step limit and stopped unfinished (resumable by "continue").
    recursion_limited: bool = False
    notices: list[str] = field(default_factory=list)  # @ref / media notices for the turn
    # F58: steers the SDK's own queue still held at turn end (it has no consumer
    # for a late steer), so the embedder can send them as normal messages. Only
    # ``Agent`` fills this; the CLI front-ends settle their queue and deliver the
    # leftovers themselves. Not part of the ``to_json`` contract.
    undelivered_steers: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        """The chat_once contract. Keys are append-only so consumers keep working. ``code_calls`` is there only
        when a script called tools (F60)."""
        code_calls = collect_code_calls(self.raw.get("messages") or [])
        return {
            "thread_id": self.thread_id,
            "agent_id": self.agent_id,
            "reply": self.reply,
            "guardrail_blocked": self.guardrail_blocked,
            "guardrail_reason": self.guardrail_reason,
            "guardrail_category": self.guardrail_category,
            "interrupted": self.interrupted,
            "interrupts": self.interrupts,
            "recursion_limited": self.recursion_limited,
            "notices": self.notices,
            **({"code_calls": code_calls} if code_calls else {}),
        }


SESSION_END_TIMEOUT_S = 10.0  # teardown and /clear wait this long for SessionEnd hooks, then kill them


async def afire_session_end(profile: "ProfileLike", thread_id: str | None, *, reason: str,
                            runner: "HookRunner | None" = None, channel: object | None = None) -> None:
    """Fire ``session_end`` for ``thread_id`` (``reason``: ``clear`` for ``/clear``, else ``other``). ``runner``
    falls back to a hooks.yaml-only runner. The hooks run off the loop and are killed after
    ``SESSION_END_TIMEOUT_S``, so a hung one cannot hold teardown. For ``clear`` it then drops what hooks hold
    for that thread (skill hooks, queued context); the thread stays resumable. Never raises."""
    try:
        from ziro.hooks import HookRegistry, HookRunner
        from ziro.hooks.cc import stop_async_hooks
        from ziro.hooks.models import HookContext, HookEvent

        if reason != "clear":
            stop_async_hooks()  # teardown: background `async` handlers die before SessionEnd runs
        hook_runner = runner or HookRunner(HookRegistry.from_config(profile.load_hooks_config()))
        await asyncio.wait_for(hook_runner.arun(
            HookEvent.session_end,
            HookContext(
                event=HookEvent.session_end,
                state={},
                config={
                    "agent_id": getattr(profile, "agent_id", None),
                    # Final review FIX 3: without thread_id, the hook gate's
                    # active_ids_from_configurable(ctx.config) falls back to the
                    # global default plugin set instead of this thread's scoped
                    # overrides: a thread-disabled plugin's session_end hook
                    # would still fire (and a thread-enabled one's might not).
                    "thread_id": thread_id,
                },
                event_data={"reason": reason},
                channel=channel,  # so agent.events observers see SessionEnd
            ),
        ), SESSION_END_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - a teardown/clear hook must never break the caller (timeout included)
        logger.debug("SessionEnd not completed: {}", type(exc).__name__)
    if reason == "clear" and thread_id:
        from ziro.hooks.registry import forget_thread

        forget_thread(thread_id)


class TurnRunner:
    """Async context manager: heavy setup once, many turns. The TUI holds it open
    for a whole session; ``-p`` / ``chat_once`` open it for exactly one turn."""

    secret_store: "SecretStore | None" = None  # F57; set per instance in __init__ (the class value serves bare test objects)
    on_usage: "UsageListener | None" = None

    def __init__(
        self,
        user_id: str,
        *,
        agent: str | None,
        thread_id: str | None,
        interactive: bool,
        model: str | None = None,
        provider: str | None = None,
        reasoning_effort: str | None = None,
        mode: str | None = None,
        flavour: str | None = None,
        profile=None,
        llm: "BaseChatModel | None" = None,
        store: "BaseStore | None" = None,
        checkpointer: "BaseCheckpointSaver | None" = None,
        callbacks: "list[BaseCallbackHandler] | None" = None,
        tui_parity: bool = False,
        output_style: str | None = None,
        monitors: bool = False,
        events: "EventChannel | None" = None,
        secret_store: "SecretStore | None" = None,
        on_usage: "UsageListener | None" = None,
    ):
        self.user_id = user_id
        # F57: where this agent's API keys come from (the host's store); None is the process default.
        # It lives here, not on the profile, because /agent replaces the profile.
        self.secret_store = secret_store
        self.on_usage = on_usage
        self.interactive = interactive
        self.events = events  # the Agent's lifecycle channel; None for the TUI, REPL, -p and queue jobs
        # A headless run (-p / chat_once) that must behave like the TUI: trusted
        # plugins stay active, background subagents/shells detach and escalate
        # exactly as in the TUI (this process's loop lives until the run ends,
        # and print_once drains finished subagents the TUI way). Only who
        # answers an `ask` differs: there is no human, so it is denied.
        self.tui_parity = tui_parity
        # D54: this run's explicit output style (``-p --output-style``). It rides
        # the run config (``configurable["output_style"]``) and wins over the
        # workspace selection; ``default`` means "no style".
        self.output_style = output_style
        # D56: plugin monitors. Only an INTERACTIVE session sets this (the TUI
        # launcher passes it; `-p`, a queue job and the SDK never do), and it
        # rides the run config (``configurable["monitors"]``), so the
        # ``monitors`` context provider is the single start seam. A child
        # (``subagent_depth``) never starts a monitor.
        self.monitors = monitors
        # Observability seam: extra LangChain callback handlers folded into every
        # RunnableConfig this runner builds (eval harnesses — e.g. DeepEval's
        # CallbackHandler — inject tracing here; langfuse rides the same slot).
        self._extra_callbacks: "list[BaseCallbackHandler]" = list(callbacks or [])
        # flavour-core (Phase B): the flavour selected at launch. Resolved +
        # activated ONCE here, before the profile/policy loaders below run, so
        # every load_*_config() call this build makes sees the right overlay.
        # Authoritative either way: a None flavour clears any leftover active
        # flavour rather than silently inheriting one from elsewhere.
        self.flavour = flavour
        _activate_flavour(flavour)
        # Monorepo phase 3 (create_agent): an injected profile (SpecProfile or any
        # duck-type) bypasses select_profile AND the flavour-safety correction —
        # spec-driven agents live outside the YAML registry and outside flavours.
        if profile is not None:
            if agent is not None:
                raise ValueError("pass either agent= (YAML registry) or profile= (injected), not both")
            self.profile = profile
        else:
            self.profile = select_profile(agent, interactive=interactive)
            # Defense-in-depth: a flavour scopes WHICH agents are valid. An explicit
            # --agent outside the flavour (or a stale resolved id) must not run under
            # the flavour's policy overlay — correct it to the flavour's default.
            safe_id = _flavour_safe_agent_id(flavour, self.profile.agent_id)
            if safe_id != self.profile.agent_id:
                from ziro.core.agent_profiles import get_agent_profile

                self.profile = get_agent_profile(safe_id)
        # Injected engine objects (create_agent). None ⇒ today's defaults.
        self._injected_llm = llm
        self._injected_store = store
        self._injected_checkpointer = checkpointer
        # Scratchpad (Task 15): a caller-supplied ``thread_id`` means an EXISTING
        # thread is being resumed (``--thread``/the launch thread picker); a fresh
        # thread (``None`` here — the launch flow's "+ New thread" row, or no
        # ``--thread`` at all) already gets an empty scratch dir, so there is
        # nothing to clear. Captured before the fallback below overwrites it.
        resuming_thread = thread_id is not None
        self.thread_id = thread_id or uuid.uuid4().hex
        from ziro.graph.approvals import ApprovalQueue

        self.queue = ApprovalQueue()
        # fs_policy.yaml: loaded once here (mirrors attach_cfg/plugin_gate below) so
        # both the clear-on-resume check right below and the launch GC sweep in
        # session() can read it without a second profile round-trip.
        self.fs_cfg = self.profile.load_fs_config()
        if resuming_thread:
            _maybe_clear_scratch_on_resume(
                self.thread_id, resolve_workspace_root(),
                clear=scratch_setting(self.fs_cfg, "clear_on_resume"),
            )
        # F: provider↔model coupling. Precedence for a thread's pair: an explicit
        # --model/--provider flag, else a resumed thread's stored choice, else the
        # agent/global defaults (resolved live in _resolve_provider_model). A
        # /model or provider switch made in the thread overrides the agent pin and
        # sticks (persisted to threads.json).
        from ziro.state.threads_index import thread_llm

        stored_provider, stored_model = thread_llm(self.thread_id)
        self.model_override = model or stored_model
        self.provider_override = provider or stored_provider
        # F15: live reasoning effort (None ⇒ env / meta.yaml default). /think + Ctrl+T
        # mutate it; /model and /agent preserve it (effort is orthogonal to model/agent).
        self.reasoning_effort = reasoning_effort
        # Modes (Spec B): per-agent execution modes. ``mode`` (headless only — the
        # interactive TUI never passes it, so Shift+Tab's live thread_mode() read in
        # ``_build_config`` stays authoritative) pins this ONE run's mode explicitly,
        # bypassing the thread's stored value. self.mode still reflects it so the
        # badge/cycle machinery (unused headless, but exercised in tests) is coherent.
        self._mode_override = mode
        with one_trust_pass():  # each section asks whether the project is trusted
            self.modes_config = self._load_modes_config()
            from ziro.state.threads_index import thread_mode

            self.mode = mode or thread_mode(self.thread_id, self.modes_config.start_name())
            self.active_provider, self.active_model = self._resolve_provider_model()
            if self.model_override:
                self.provider_override, self.model_override = self.active_provider, self.active_model
            self.attach_cfg = self.profile.load_attachment_config()
            # plugin-config: the plugin policy ceiling for this agent, resolved ONCE
            # here and threaded into every RunnableConfig (configurable["plugin_gate"])
            # so each surfacing seam filters the thread's active set through it.
            self.plugin_gate = _resolve_plugin_gate(self.profile)
        # plugin-config: register any preapproved marketplaces as fetch origins.
        # Discovery-only — consent + trust are untouched. Best-effort.
        try:
            from ziro.plugins.marketplace import register_preapproved

            register_preapproved(self.plugin_gate)
        except Exception:  # noqa: BLE001 — never break a build on a marketplace
            pass
        self.left_cut_off = False  # set by resume_pending when it found a cut-off turn and left it
        # F58: the turn's steer handle. A front-end sets it to a fresh
        # ``SessionQueue.begin_turn()`` handle before each turn it starts with a
        # human watching; headless runs, worker jobs and ``/side`` leave it
        # ``None``, so the key never rides their config. ``last_delivered_tokens``
        # is read from the thread's state once the graph task has unwound (see
        # ``read_delivered_tokens``), never by the front-end.
        self.steer_source: "SteerSource | None" = None
        self.last_delivered_tokens: set[str] = set()
        self.graph: "CompiledStateGraph | None" = None
        self._store: "BaseStore | None" = None
        self._checkpointer: "BaseCheckpointSaver | None" = None
        # The live tool registry (local + MCP + F09 subagents). Kept so a /model or
        # /think switch can rebind the graph WITHOUT tearing down + reconnecting MCP.
        self._registry: "ToolRegistry | None" = None
        self.spawn_ctx: "SpawnContext | None" = None
        # F18: the live MCP connection manager (owns sessions; F17 panel drives it).
        self.mcp_manager: "McpManager | None" = None
        # PR 8: the plugin LSP servers of this session (ziro/lsp/); None until a trusted, active
        # plugin declares one. ONE manager per session: a rebuild reconciles it, session() ends it.
        self.lsp_manager: "LspManager | None" = None
        # F25: the in-flight background MCP connect task (interactive paint-before-MCP).
        self._mcp_task: "asyncio.Task | None" = None
        # F22/F23: flavour state + a queued async apply, mirroring ChatSession so the
        # shared /flavour + /capability handlers drive this runner unchanged (the TUI
        # delegates its command fall-through to the same CommandRegistry the REPL uses).
        self.pending_coro: "Awaitable[None] | None" = None
        # F33.3: a prompt-macro command queues its expanded turn here (mirrors
        # ChatSession.pending_human); the TUI drives it after the command runs.
        self.pending_human: "HumanMessage | None" = None
        self.pending_macro: "PendingMacro | None" = None
        # F34.3: a staged plugin install awaiting /plugins confirm|cancel.
        self.pending_plugin_install: object | None = None
        self.pending_plugin_command: tuple[str, str | None, str] | None = None
        self.pending_plugin_retrust: tuple[str, str] | None = None
        # `/plugins config <id>` (or enable/install needing options): the TUI opens its modal.
        self.pending_plugin_config: str | None = None
        self.pending_plugin_trust: tuple[str, str] | None = None
        self._last_flavour: "ApplyFlavourResult | None" = None
        # Phase 2: a front-end (the TUI) sets this to be notified when a background
        # subagent finishes. None ⇒ poll-only (headless / REPL). Late-settable: the
        # stable _emit_subagent_done method is what SpawnContext captures at build.
        self._subagent_done_sink: "Callable[[str, str, str], None] | None" = None
        self._config = self._build_config()

    def _emit_subagent_done(self, run_id: str, agent_id: str, status: str) -> None:
        """Fired by a detached bg subagent's done-callback (see orchestrator).
        Forwards to the front-end sink if one is set; a no-op otherwise. Never
        raises — a completion push must never crash the callback."""
        sink = self._subagent_done_sink
        if sink is None:
            return
        try:
            sink(run_id, agent_id, status)
        except Exception:  # noqa: BLE001 — a UI post failure must not kill the cb
            pass

    def _build_config(self) -> RunnableConfig:
        cfg: RunnableConfig = {
            # F27: hard bound on graph super-steps for the FOREGROUND run (the queue
            # worker and subagents already set their own). Without this a runaway
            # tool loop runs until a human kills it (Langfuse session test-92).
            # Override with ZIRO_RECURSION_LIMIT.
            "recursion_limit": _foreground_recursion_limit(getattr(self, "profile", None)),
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
                # Background subagents only truly detach on a persistent event loop
                # (the TUI); a headless one-shot's loop dies at turn end, so the bg
                # spawn tool reads this to fall back to blocking there. getattr keeps
                # config-only stubs (object.__new__ in tests) working, like the
                # `mode` gate below.
                "interactive": getattr(self, "interactive", True) or getattr(self, "tui_parity", False),
                # Subagents inherit the session's live provider (they never pin one).
                "provider": self.active_provider,
                # plugin-config: the policy ceiling every surfacing seam filters
                # the thread's active plugin set through (active_ids_from_configurable).
                # None ⇒ no gating (today's behavior).
                "plugin_gate": self.plugin_gate,
                # D66: True keeps plugin agents toolless in spawned children (queue jobs).
                "plugins_headless": self._plugins_headless(),
            },
        }
        # D54: this run's explicit output style (``-p --output-style``). It rides
        # the run config, so the prompt path reads it like any other selection.
        if getattr(self, "output_style", None) is not None:
            cfg["configurable"]["output_style"] = self.output_style
        # PR 8: the LSP manager rides the run config (the graph seam and the child config read it).
        lsp = getattr(self, "lsp_manager", None)
        if lsp is not None:
            cfg["configurable"]["lsp_manager"] = lsp
        # D56: plugin monitors. The key is set only for an interactive session
        # (the TUI launcher); it is absent everywhere else, and the provider
        # treats a missing key as "no monitors" (fail-closed).
        if getattr(self, "monitors", False):
            cfg["configurable"]["monitors"] = True
        # Modes (Spec B): the interactive path OMITS "mode" so the live gate
        # (``resolve_mode``) re-reads ``thread_mode()`` on every tool-eval — a
        # mid-turn Shift+Tab takes effect on the next call. A headless run has no
        # mid-turn switch, but an explicit ``--mode``/``mode=`` pin should be
        # deterministic for that one-shot call regardless of the thread's stored
        # value, so it's the only case that puts an explicit value in the config.
        if not getattr(self, "interactive", True) and getattr(self, "_mode_override", None):
            cfg["configurable"]["mode"] = self._mode_override
        # getattr: config-only stubs (object.__new__ in tests) lack these
        if (events := getattr(self, "events", None)) is not None:
            cfg["configurable"]["event_channel"] = events
        if effort := getattr(self, "reasoning_effort", None):
            cfg["configurable"]["reasoning_effort"] = effort
        callbacks = list(self._extra_callbacks)
        handler = get_langfuse_handler()
        if handler:
            callbacks.append(handler)
            cfg["metadata"] = {
                "langfuse_user_id": self.user_id,
                "langfuse_session_id": self.thread_id,
            }
        if callbacks:
            cfg["callbacks"] = callbacks
        # Embeddable sources: the profile's skill library rides the run config, so
        # skill tools resolve against THIS agent's set (a test double without the
        # property keeps the tools' default-library fallback).
        from ziro.sources.skills import SkillLibrary

        library = getattr(self.profile, "skill_library", None)
        if isinstance(library, SkillLibrary):
            cfg["configurable"]["skill_library"] = library
        return cfg

    def _load_modes_config(self) -> "ModesConfig":
        """Load ``self.profile``'s modes config, defensively — a test double or a
        legacy duck-typed profile may not implement ``load_modes_config`` at all
        (unlike the real ``AgentProfile``/``SpecProfile``, both of which always
        do), so a missing method degrades to the same opt-in-off default the
        loader itself returns for a missing file."""
        from ziro.modes.models import ModesConfig

        loader = getattr(self.profile, "load_modes_config", None)
        return loader() if loader is not None else ModesConfig(enabled=False)

    def _refresh_mode(self) -> None:
        """Reload ``modes_config`` from the (possibly new) profile and re-resolve
        the thread's stored mode against it. Used on an agent/thread switch —
        NOT on init, where there is nothing to reconcile yet. A stored mode name
        the new config doesn't define resets to its default and persists the
        correction; a disabled/mode-less config is left alone (no spurious write
        — modes stay a pure no-op end to end when an agent has none)."""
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
        """Persist a live mode switch (Shift+Tab / ``/mode``) and update the
        in-memory badge/cycle state to match."""
        from ziro.state.threads_index import set_thread_mode

        set_thread_mode(self.thread_id, name)
        self.mode = name
        # D56: the mode is part of the chain a plugin monitor is vetted with,
        # so a monitor that runs under the new mode is vetted again (and one
        # the new mode refuses is stopped).
        self._revalidate_monitors()

    def _monitor_config(self) -> dict[str, object]:
        """The run config the plugin monitors are vetted with.

        The agent, the thread and the workspace: what the shell chain of a
        monitor is resolved from (the same keys the graph's run config
        carries).
        """
        try:
            from ziro.core.paths import resolve_workspace_root

            return {
                "agent_id": getattr(self.profile, "agent_id", None),
                "thread_id": getattr(self, "thread_id", None),
                "workspace": str(resolve_workspace_root()),
            }
        except Exception:  # noqa: BLE001 - a broken config holds nothing back
            return {}

    def _revalidate_monitors(self) -> None:
        """Re-vet the running plugin monitors (an agent or a mode switch)."""
        try:
            from ziro.plugins.monitors import revalidate_monitors

            revalidate_monitors(self._monitor_config())
        except Exception:  # noqa: BLE001 - a broken chain holds nothing back
            logger.debug("the plugin monitors could not be re-evaluated", exc_info=True)

    def sync_mode_from_thread(self) -> bool:
        """Re-read the thread's stored mode into ``self.mode`` and report whether
        it changed. Needed because ``exit_plan_mode`` transitions the mode by
        writing ``set_thread_mode`` directly (its ``exec_mode``), bypassing
        ``set_mode`` — so ``self.mode`` (the badge source) would otherwise stay
        stale on ``plan`` after a plan is approved mid-turn. The live permission
        gate already re-reads ``thread_mode()`` per tool-eval, so only the
        in-memory badge state lags; this closes that gap. Cheap
        (one ``threads.json`` read); the caller repaints the badge on ``True``."""
        from ziro.state.threads_index import thread_mode

        new = thread_mode(self.thread_id, self.modes_config.start_name())
        if new and new != self.mode:
            self.mode = new
            return True
        return False

    def cycle_mode(self) -> str:
        """Advance to the next mode in the agent's list (wrapping) and persist
        it. A no-op — returns the current mode unchanged — when the agent has
        modes disabled or declares none."""
        if not self.modes_config.enabled or not self.modes_config.modes:
            return self.mode
        self.set_mode(self.modes_config.next_name(self.mode))
        return self.mode

    def _resolve_provider_model(self) -> tuple[str, str]:
        """The coupled (provider, model) for this thread. Explicit MODEL choice
        wins and carries its provider (thread choice overrides the agent pin);
        else provider-first — provider decides, model follows (agent pin when
        compatible, else the provider default). Mirrors config.get_agent_llm."""
        from ziro.core.config import compatible_model, get_default_provider
        from ziro.llm.capabilities import model_owner
        from ziro.llm.model_tiers import resolve_model_token

        provider = self.provider_override or self.profile.provider or get_default_provider(self.secret_store)
        if self.model_override:
            provider = self.provider_override or model_owner(self.model_override, provider)
            return provider, resolve_model_token(self.model_override, provider) or self.model_override
        return provider, compatible_model(self.profile.model, provider, self.profile.provider)

    def _persist_thread_llm(self) -> None:
        """Recompute + expose the active pair; persist it to the thread ONLY when
        it's an explicit user choice (a default-following thread stores nothing so
        it keeps tracking the defaults)."""
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        if self.provider_override or self.model_override:
            from ziro.state.threads_index import set_thread_llm

            set_thread_llm(self.thread_id, provider, model)

    def _build_llm(self) -> "BaseChatModel":
        """Injected adapter (create_agent), or the coupled (provider, model) llm.

        No runner-level override → the agent's own resolution (profile effort +
        the config-layer compatibility backstop). WITH an override, build the
        resolved pair explicitly, threading the provider — the missing link that
        sent /model + provider-switch models to the wrong API."""
        if self._injected_llm is not None:
            from ziro.llm.usage_handler import reporting_copy

            return reporting_copy(self._injected_llm, self.on_usage)
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        if not self.model_override and not self.provider_override:
            return get_agent_llm(self.profile, reasoning_effort=self.reasoning_effort,
                                 secret_store=self.secret_store, on_usage=self.on_usage)
        from ziro.compaction.window import resolve_output_budget
        from ziro.core.config import get_llm

        max_out = resolve_output_budget(
            model, self.profile.load_compaction_config(), provider,
        )
        return get_llm(
            model, max_tokens=max_out, reasoning_effort=self.reasoning_effort,
            provider=provider, retry_cfg=self.profile.load_retry_config(),
            secret_store=self.secret_store,
            on_usage=self.on_usage,
        )

    async def _rebuild(self) -> None:
        """Full (re)build: llm → registry (+MCP +F09 subagents) → graph for the
        CURRENT profile, using the already-open store + checkpointer. Used by the
        initial session build and the /agent switch (a new profile means a new tool
        policy + new MCP servers, so the registry + connections must be rebuilt).

        /model and /think do NOT change the tool surface or the MCP servers, so they
        use the lighter ``_rebuild_graph`` instead — reconnecting MCP on an effort
        flip needlessly re-runs OAuth flows and can hang the switch (F15/F18)."""
        assert self._store is not None  # session() opens the store before any _rebuild
        # No embeddings warm here: tools and skills search by keyword. The model
        # loads only for search_rag (warmed by build_graph when documents are
        # indexed) or on the first semantic memory write.
        with one_trust_pass():
            llm = self._build_llm()
            registry = build_local_registry(self._store, profile=self.profile)
            # PR 8: plugin LSP servers + the read-only lsp:* tools. One manager per session, reconciled
            # on every rebuild (an unchanged server keeps running) and given this agent's file policy.
            self._sync_lsp(registry)
        # F18: a live McpManager owns per-server sessions and (re)ingests tools
        # idempotently. connect_all() is non-fatal — a down/unauthenticated server
        # degrades to state="error" and never breaks the rest.
        await self._cancel_mcp_task()  # F25: stop a prior in-flight connect first
        # F33.4: fold enabled plugins' MCP servers into the config (http/sse always;
        # stdio/subprocess only when the plugin is trusted). Headless (-p) runs never
        # spawn a plugin subprocess (fail-closed).
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )
        from ziro.tools.mcp_catalog import resolve_agent_mcp

        with one_trust_pass():
            mcp_cfg = merge_plugin_mcp_servers(
                resolve_agent_mcp(self.profile), headless=self._plugins_headless(),
                active_ids=effective_active_ids(self.thread_id, gate=self.plugin_gate))
        if self.mcp_manager is None:
            self.mcp_manager = McpManager(registry, mcp_cfg)
        else:
            await self.mcp_manager.rebind(registry, mcp_cfg)  # a server both agents use stays connected
        self._registry = registry
        # F25: wire the graph with LOCAL tools FIRST so the UI can paint, THEN connect
        # MCP — backgrounded in interactive mode (tools appear live as servers come
        # online), awaited headless (the single turn needs the full surface).
        self._wire_graph(llm)
        await self._connect_mcp()

    async def _connect_mcp(self) -> None:
        """F25: connect MCP servers. Interactive → BACKGROUND task (the UI paints
        before servers settle; each server's tools are ingested into the live registry
        as it connects). Headless → AWAIT (the single ``-p``/``chat_once`` turn must
        see the full tool surface)."""
        assert self.mcp_manager is not None
        if not self.interactive:
            await self.mcp_manager.connect_all()
            return
        self._mcp_task = asyncio.create_task(self.mcp_manager.connect_all())

    async def _cancel_mcp_task(self) -> None:
        """Cancel + await an in-flight background connect (teardown / re-_rebuild)."""
        task, self._mcp_task = self._mcp_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 — best-effort
                pass

    def _plugins_headless(self) -> bool:
        """Whether trusted plugins' dangerous parts stay inert. Unattended runs
        (queue jobs) keep them inert; a TUI-parity run honors the trust a human
        already recorded, like the TUI (ZIRO_STRICT_SECURITY still forces inert)."""
        return not (getattr(self, "interactive", True) or getattr(self, "tui_parity", False))

    async def _await_mcp(self) -> None:
        """Defer, don't degrade: a turn waits for the in-flight MCP connect, so
        the TUI's first turn sees the same tool surface a -p run does (which
        awaits the connect before its only turn)."""
        task = getattr(self, "_mcp_task", None)
        if task is not None and not task.done():
            try:
                await asyncio.shield(task)
            except Exception:  # noqa: BLE001 — a failed connect is reported by the panel
                pass

    def startup_status(self) -> dict:
        """F25: snapshot of background-warm progress for the UI indicator. Reads are
        atomic (enum, ``task.done()``) and ``status()`` returns a dict copy over
        init-fixed keys, so this is safe to call from the TUI (UI) thread while the
        build runs on the graph loop. ``ready`` ⇒ no model warm in flight AND MCP
        connect settled."""
        from ziro.core.embeddings import EmbState, get_provider

        # Only a warm in flight counts as "not ready": a model nobody needs this
        # session stays COLD, and must not hold the indicator up forever.
        model_ready = get_provider().state is not EmbState.WARMING
        task = self._mcp_task
        mcp_done = task is None or task.done()
        connecting = connected = errored = total = 0
        if self.mcp_manager is not None:
            st = self.mcp_manager.status()
            total = len(st)
            for s in st.values():
                if s.state == "connecting":
                    connecting += 1
                elif s.state == "connected":
                    connected += 1
                elif s.state == "error":
                    errored += 1
        # F26: the graph is compiled (turns can run) iff self.graph is set. This is
        # the gate the TUI uses to drain queued input; ``ready`` (which clears the
        # startup indicator) additionally requires the model warm + MCP settled.
        build_ready = self.graph is not None
        return {
            "build_ready": build_ready,
            "model_ready": model_ready,
            "mcp_connecting": connecting,
            "mcp_connected": connected,
            "mcp_error": errored,
            "mcp_total": total,
            "mcp_done": mcp_done,
            "ready": build_ready and model_ready and mcp_done,
        }

    @one_trust_pass()
    def _rebuild_graph(self) -> None:
        """Light rebuild: a new llm + the graph that binds it, reusing the LIVE
        registry and MCP manager. For /model and /think — neither changes the tool
        surface or the MCP servers, so the (possibly OAuth-gated, possibly slow) MCP
        teardown + reconnect a full ``_rebuild`` does would be wrong here."""
        if self._registry is None:  # no prior full build (degraded path) → do one
            raise RuntimeError("graph rebuild requested before the registry was built")
        self._wire_graph(self._build_llm())

    @one_trust_pass()
    def _wire_graph(self, llm: "BaseChatModel") -> None:
        """Bind ``llm`` into the F09 subagent spawn context and (re)build the graph
        over the live ``self._registry``. Re-registering subagent tools is idempotent
        (the registry keys by qualified name), so this is safe to call repeatedly."""
        from ziro.graph.graph import build_hook_runner
        from ziro.memory.write_scopes import profile_write_kinds
        from ziro.subagents.ceiling import build_spawn_ceiling
        from ziro.subagents.orchestrator import SpawnContext
        from ziro.tools.bootstrap import register_subagent_tools

        # session() opens store + checkpointer and _rebuild() builds the registry
        # before any wiring, so these are always set by the time we get here.
        assert self._store is not None
        assert self._checkpointer is not None
        assert self._registry is not None
        # One runner per session: the graph, the spawn context (subagent_start/stop) and session_end share it,
        # so no hook runs twice and plugin and code hooks reach every event.
        hook_runner = build_hook_runner(self.profile, headless=self._plugins_headless(), top_level=True)
        hook_runner.adopt_session(getattr(self, "_hook_runner", None))  # a rebuild is not a new session
        self._hook_runner = hook_runner
        spawn_ctx = SpawnContext(
            llm=llm, store=self._store, checkpointer=self._checkpointer,
            registry=self._registry,
            parent_core=list(self.profile.load_tool_policy().core_tools),
            runner=hook_runner,
            # Phase 2 completion push. A STABLE bound method is captured here (this
            # build runs on the bg thread, before attach_runner can set the actual
            # sink), so a TUI setting self._subagent_done_sink later still fires.
            on_subagent_done=self._emit_subagent_done,
            subagents=getattr(self.profile, "subagent_library", None),
            skills=getattr(self.profile, "skill_library", None),
            memory_write_kinds=profile_write_kinds(self.profile),
            ceiling=build_spawn_ceiling(self.profile),
            secret_store=self.secret_store,
            on_usage=self.on_usage,
        )
        self.spawn_ctx = spawn_ctx
        register_subagent_tools(self._registry, spawn_ctx, self.profile)
        self.graph = build_graph(
            llm, self._store, self._checkpointer,
            registry=self._registry, profile=self.profile,
            model=self.active_model, provider=self.active_provider,
            headless=self._plugins_headless(),  # F33.5: unattended runs keep plugin hooks inert
            hook_runner=hook_runner, secret_store=self.secret_store, on_usage=self.on_usage,
        )
        self._config = self._build_config()

    def _start_scratch_gc(self) -> None:
        """Task 15: launch-time GC of stale thread-scratch dirs, on a daemon
        thread so it never touches the paint path (mirrors the F24 embedding
        warm thread). Called once per ``session()`` — NOT from ``_rebuild()``,
        which also runs on every ``/agent`` switch — so a live session never
        spawns more than one sweep. Tolerant: a GC failure must never break a
        launch."""
        import threading

        def _gc() -> None:
            from ziro.fs.scratch import gc_sweep

            try:
                gc_sweep(scratch_setting(self.fs_cfg, "ttl_days"))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_gc, daemon=True).start()

    @asynccontextmanager
    async def session(self) -> AsyncIterator["TurnRunner"]:
        """Open checkpointer + store, build registry + graph. The single copy of the
        main.py / chat_once.py setup block (local tools + MCP + F09 subagents).
        Injected objects (create_agent) are used as-is — the consumer owns their
        lifecycle — instead of opened/closed here."""
        from contextlib import AsyncExitStack

        async with AsyncExitStack() as stack:
            if self._injected_checkpointer is not None:
                checkpointer = self._injected_checkpointer
            else:
                checkpointer = await stack.enter_async_context(get_checkpointer())
            if self._injected_store is not None:
                store = self._injected_store
            else:
                store = stack.enter_context(get_store())
            self._store = store
            self._checkpointer = checkpointer
            self._start_scratch_gc()  # Task 15: launch-time GC sweep, off the paint path
            await self._rebuild()
            self._recover_bg_shells()  # durable bg shells: adopt any still running from a prior process
            try:
                yield self
            finally:
                from ziro.runtime.turns import release_own_turn

                release_own_turn(self.thread_id, getattr(getattr(self, "_checkpointer", None), "spawn_records", None))
                self.queue.close()
                # D56: the plugin monitors stop FIRST, before any long await: a
                # slow teardown (an extraction drain, a session_end hook) must
                # never leave a monitor process alive, and a monitor leads its
                # own session, so an orphan would outlive Ziro itself.
                self._stop_monitors()
                # PR 8: then the language servers, first of the awaits (bounded: grace, then the group kill)
                await self._shutdown_lsp()
                await self._await_monitors_gone()
                # C4: finish or cancel background memory extractions while the loop is
                # alive, so none is left pending at loop close ("Task was destroyed").
                from ziro.memory.extract import drain_extractions

                await drain_extractions()
                await self._fire_session_end()  # F30: teardown hook, before MCP cleanup
                # Kill persistent bash sessions while the loop is still alive, else
                # their asyncio subprocess transports get GC'd after loop close and
                # Windows' proactor __del__ spews "I/O operation on closed pipe".
                try:
                    from ziro.subagents.orchestrator import close_all_subagent_bg
                    from ziro.tools.shell import close_all_bash_sessions

                    close_all_bash_sessions()
                    close_all_subagent_bg()
                except Exception:  # noqa: BLE001 — never raise during teardown
                    pass
                try:
                    from ziro.code.runtime import close_pool

                    await close_pool()  # F60: after the subagents, whose scripts it holds
                except Exception:  # noqa: BLE001 — never raise during teardown
                    pass
                await self._cancel_mcp_task()  # F25: stop a bg connect first
                if self.mcp_manager is not None:
                    await self.mcp_manager.aclose()

    async def _fire_session_end(self, reason: str = "other") -> None:
        """F30: fire the ``session_end`` hook event once during ``session()``
        teardown (and for ``/clear``, reason ``clear``). Extracted from the
        ``finally`` block so it can be unit-tested without a full graph build.
        Must never raise: a broken/misconfigured hook must not break cleanup."""
        await afire_session_end(self.profile, getattr(self, "thread_id", None), reason=reason,
                                runner=getattr(self, "_hook_runner", None), channel=getattr(self, "events", None))

    async def open_session(self, render: Renderer) -> asyncio.Task[None]:
        """Start the queue consumer for headless and SDK style session hosts."""
        from ziro.graph.approvals import consume

        task = asyncio.create_task(consume(self.queue, render))
        while self.queue.consumers == 0:
            await asyncio.sleep(0)
        return task

    def _stop_monitors(self) -> None:
        """D56: plugin monitors stop at session end. Never raises.

        Every monitor process is killed as a tree, so no child outlives the
        session (the TUI quit, the REPL exit, a crash)."""
        try:
            from ziro.plugins.monitors import get_monitor_manager

            get_monitor_manager().stop_all()
        except Exception:  # noqa: BLE001 - teardown must never raise
            pass

    async def _await_monitors_gone(self, timeout_s: float = 5.0) -> None:
        """Wait (bounded) until the stopped monitor processes are really gone.

        The kill is a SIGKILL and returns at once; the OS may need a moment to
        reap the child. The wait is bounded, so a stuck process never hangs the
        teardown. Never raises."""
        try:
            from ziro.plugins.monitors import get_monitor_manager

            await get_monitor_manager().wait_gone(timeout_s)
        except Exception:  # noqa: BLE001 - teardown must never raise
            pass

    # ---- live session control (TUI /agent · /model · /thread) ----

    async def switch_agent(self, agent_id: str) -> None:
        """/agent <id>: switch agent → new profile, rebuilt graph. KEEPS the
        current thread + its history (N2's sticky-thread behavior) — memory is
        keyed by flavour (flavour-core, Phase C), so every agent in the SAME
        flavour already shares one memory and a switch never cross-contaminates
        anything. Mirrors ChatSession.rebuild_for_agent (incl. the flavour
        guard)."""
        from ziro.core.agent_profiles import get_agent_profile

        with one_trust_pass():
            profile = get_agent_profile(agent_id)  # raises ValueError if unknown
            if not profile.enabled:
                raise ValueError(f"Agent '{agent_id}' is disabled.")
            # Defense-in-depth (flavour-core invariant): the live /agent switch (and the
            # /thread-resume-onto-a-different-agent path that also calls this) must not
            # run an out-of-flavour agent under the active flavour's policy overlay —
            # correct it to the flavour default. Mirrors ChatSession.rebuild_for_agent.
            safe_id = _flavour_safe_agent_id(self.flavour, profile.agent_id)
            if safe_id != profile.agent_id:
                profile = get_agent_profile(safe_id)
            self.profile = profile
            # Thread choice overrides the agent pin: keep any live /model or /provider
            # choice across an in-thread agent switch (recomputes active_* for the new
            # profile). The pin is only the default for a fresh thread.
            self._persist_thread_llm()
            self.attach_cfg = profile.load_attachment_config()
            self.fs_cfg = profile.load_fs_config()  # new agent's fs policy (@ refs, picker)
            self.plugin_gate = _resolve_plugin_gate(self.profile)
            # Modes (Spec B): a different agent has a different modes_policy.yaml (or
            # none) — reload it and reset the thread's stored mode if the new agent
            # doesn't define it (mirrors the plugin_gate re-resolve right above).
            self._refresh_mode()
        await self._rebuild()
        # D56: the new agent has its own shell policy, so the plugin monitors
        # that are running are vetted again (and one the new agent refuses is
        # stopped).
        self._revalidate_monitors()

    async def display_reply(self, res: TurnResult) -> str:
        """MessageDisplay (D78): the text front-ends print for ``res.reply``. The hook runs in a worker thread;
        the stored message and the model keep the original."""
        import uuid

        from ziro.hooks.display import display_text

        msgs = res.raw.get("messages") or []
        message_id = next((str(m.id or "") for m in reversed(msgs) if getattr(m, "type", "") == "ai"), "")
        return await asyncio.to_thread(
            display_text, getattr(self, "_hook_runner", None), self._config, res.reply,
            message_id=message_id, turn_id=uuid.uuid4().hex)

    async def switch_model(
        self, model: str, provider: str | None = None, *, source: Literal["command", "picker"] | None = None,
        approve: Callable[[InterruptRequest], Awaitable[InterruptResponse]] | None = None,
    ) -> None:
        """/model <id>: override the model and rebind the graph to it. The model
        carries its provider (keeps the pair consistent even for a cross-provider
        custom id); the choice persists to the thread. Tool surface + MCP are
        profile-scoped (unchanged), so this reuses the live registry/connections.

        ``source`` marks a switch the user asked for (D78): PreModelSwitch may refuse it
        (``ModelSwitchRefused``) or ask the human via ``approve``, PostModelSwitch follows it.
        ``None`` is an internal rebind (key change, provider default, flavour) and fires nothing."""
        from ziro.llm.capabilities import model_owner
        from ziro.llm.model_tiers import resolve_model_token

        prev, data = self.active_model, None
        if source is not None:
            from ziro.hooks.model_switch import gate_model_switch

            data = _model_switch_data(prev, model, model, source, await self.get_state_messages())
            await gate_model_switch(self._hook_runner, self._config, data, approve)
        self.provider_override = provider or model_owner(model, self.active_provider)
        self.model_override = resolve_model_token(model, self.provider_override) or model
        self._persist_thread_llm()
        self._rebuild_graph()
        if data is not None:
            await self._post_model_switch(data, model)

    def hold_pair(self) -> None:
        """Store the pair this thread runs on with it, so it stays when the defaults move."""
        self.provider_override, self.model_override = self.active_provider, self.active_model or None
        self._persist_thread_llm()

    def keep_pair(self) -> None:
        """Hold the pair of a chat that had a provider, when the defaults moved (a login or a sign-out,
        maybe in another ziro process) or its provider is signed out: its history must not go to
        another provider in silence. A chat that never had one follows the defaults."""
        if self._injected_llm is not None or self.spawn_ctx is None:
            return
        from ziro.llm.custom import connection_problem
        from ziro.llm.not_connected import NotConnectedAdapter

        if isinstance(self.spawn_ctx.llm, NotConnectedAdapter):
            return
        pair = (self.active_provider, self.active_model)
        if self._resolve_provider_model() != pair or connection_problem(*pair, self.secret_store):
            self.hold_pair()

    async def rebind(self) -> None:
        """Build the adapter and the graph again after a login changed. Stores nothing."""
        self._rebuild_graph()

    async def waits_for(self) -> str | None:
        """Why this chat cannot send now (a text for the user), or None. Front-ends ask before a
        turn; ``run_turn`` does not. A login saved since the last turn is picked up here."""
        if self._injected_llm is not None or self.spawn_ctx is None:
            return None
        from ziro.llm.custom import connection_problem, sync_custom_provider
        from ziro.llm.registry import login_changed

        self.keep_pair()
        provider, model = self._resolve_provider_model()
        problem = connection_problem(provider, model, self.secret_store)
        if problem is None and login_changed(self.spawn_ctx.llm, provider, self.secret_store):
            sync_custom_provider(provider)
            await self.rebind()
        return problem

    async def _post_model_switch(self, pre_data: dict[str, object], requested: str) -> None:
        from ziro.hooks.model_switch import post_model_switch

        data = {**pre_data, "to_model": self.active_model, "requested_model": requested}
        await post_model_switch(self._hook_runner, self._config, self.thread_id, data)

    async def switch_provider(self, provider: str, model: str | None = None) -> None:
        """/settings provider row: switch the active provider GLOBALLY and land on
        a valid model for it (``model`` if given, else the provider's compatible
        default). Unlike /model (which pins the current thread), a provider change
        writes the user env (ZIRO_LLM_PROVIDER + that provider's default model), so
        EVERY thread that hasn't pinned its own provider follows it and the choice
        survives a restart. No per-thread pin, so switching away and back keeps the
        global provider. Graph-only rebind (no tool/MCP change), like /model."""
        from ziro.state.env_store import persist_env, provider_env

        self.provider_override = provider
        self.model_override = model
        provider, resolved_model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, resolved_model
        persist_env({
            "ZIRO_LLM_PROVIDER": provider,
            provider_env(provider)["model"]: resolved_model,
        })
        self._rebuild_graph()

    async def switch_effort(self, effort: str) -> None:
        """/think <effort> (or Ctrl+T): change reasoning effort and rebind the graph.
        _build_llm already honours self.reasoning_effort. Effort touches only LLM
        kwargs — not the tool surface or MCP — so this takes the light graph-only
        path; a full _rebuild would reconnect MCP and can re-trigger OAuth and hang
        the switch (F15/F18)."""
        self.keep_pair()
        self.reasoning_effort = effort
        self._rebuild_graph()

    @asynccontextmanager
    async def _turn_overrides(self, overrides: "Mapping[str, object] | None") -> AsyncIterator[None]:
        """D87: apply a ``#`` run's model, effort and disallowed-tools to the turn
        it starts, then restore. Light rebuild only (no MCP reconnect) and nothing
        persisted to the thread. The model pins to the ACTIVE provider (one pair);
        ``exclude_tools`` only ever removes tools, it never adds any."""
        if not overrides:
            yield
            return
        from ziro.llm.model_tiers import resolve_model_token

        saved = (self.model_override, self.provider_override, self.reasoning_effort)
        model, effort, exclude = (overrides.get(k) for k in ("model", "effort", "exclude_tools"))
        rebuilt = bool(model or effort)
        try:
            if model:
                self.provider_override = self.active_provider
                self.model_override = resolve_model_token(str(model), self.active_provider) or self.model_override
            if effort:
                self.reasoning_effort = str(effort)
            if rebuilt:
                self._rebuild_graph()
            if exclude:
                self._config["configurable"]["turn_exclude_tools"] = list(cast("list[str]", exclude))
            yield
        finally:
            try:
                self.model_override, self.provider_override, self.reasoning_effort = saved
                if rebuilt:
                    self._rebuild_graph()
            finally:
                self._config["configurable"].pop("turn_exclude_tools", None)

    def switch_thread(self, thread_id: str) -> None:
        """/thread <id>: swap the thread id and restore that thread's stored
        (provider, model) choice (the checkpointer resumes content by id). Same
        agent + tool surface, so a light graph rebind — only when the pair
        actually changed — never an MCP reconnect."""
        from ziro.state.threads_index import thread_llm

        prev = (self.active_provider, self.active_model)
        self._close_bash_session()  # must precede the reassign — it reads thread_id
        old_thread = getattr(self, "thread_id", "")
        from ziro.runtime.turns import release_own_turn

        release_own_turn(old_thread, getattr(getattr(self, "_checkpointer", None), "spawn_records", None))
        self.thread_id = thread_id
        self.pending_macro = None  # a queued macro belongs to the thread it was typed in
        self.pending_plugin_trust = None
        # The plugin monitors are session level: their lines follow the thread
        # that is now active (the model of that thread reads them).
        self._move_monitors(old_thread, thread_id)
        # Scratchpad (Task 15): an in-chat /thread <id> is always resuming an
        # EXISTING thread (the "start fresh" case is /thread new → new_thread(),
        # a separate method that never calls this).
        _maybe_clear_scratch_on_resume(
            self.thread_id, resolve_workspace_root(), clear=self.fs_cfg.clear_on_resume
        )
        self.provider_override, self.model_override = thread_llm(thread_id)
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        # Modes (Spec B): same agent, but a DIFFERENT thread has its own stored
        # mode — reload + reconcile it against this (unchanged) agent's config.
        self._refresh_mode()
        self._config = self._build_config()
        if getattr(self, "lsp_manager", None) is not None:  # the servers' gate is the NEW thread's active set
            self._resync_plugin_lsp()
        if (provider, model) != prev and self._registry is not None:
            self._rebuild_graph()
        if (provider, model) != prev and (runner := getattr(self, "_hook_runner", None)) is not None:
            from ziro.hooks.model_switch import fire_resume_switch

            fire_resume_switch(
                runner, self._config, thread_id, _model_switch_data(prev[1], model, model, "resume", []))

    async def fork(self, *, at_message_id: str | None = None, name: str | None = None) -> str:
        """/fork (F44): copy this thread at an agent reply to a new thread and switch to it.
        The fork's index entry carries the source's (provider, model) pair, so
        ``switch_thread`` restores it. Raises ``ForkRefused``."""
        from ziro.state.fork import fork_thread

        if self._checkpointer is None:
            raise RuntimeError("TurnRunner.fork needs the checkpointer (call setup() first)")
        new = await fork_thread(self.thread_id, at_message_id=at_message_id, name=name,
                                checkpointer=self._checkpointer)
        self.switch_thread(new)
        return new

    async def fork_points(self) -> "list[ForkPoint]":
        """/fork pick (F44): this thread's fork points, each marked whether it can still be forked."""
        from ziro.state.fork import fork_points, mark_unavailable

        msgs = await self.get_state_messages()
        points = fork_points(msgs)
        if self._checkpointer is None:
            return points
        return await mark_unavailable(points, self.thread_id, checkpointer=self._checkpointer, messages=msgs)

    async def side_question(
        self, question: str, prior: "Sequence[tuple[str, str]]", thread_id: str | None = None,
    ) -> str:
        """/side (F44): a tool-less answer over this thread's latest checkpoint; nothing is
        saved. A caller passes the ``thread_id`` it read ``prior`` on: a switch queued ahead of
        the call refuses it, since the provider, model and mode are the new thread's. Raises
        ``ValueError`` on a thread with no messages or one the runner moved off."""
        from ziro.runtime.side import THREAD_MOVED, side_question

        if self._checkpointer is None or self.spawn_ctx is None or self._registry is None:
            raise RuntimeError("TurnRunner.side_question needs a built session (call setup() first)")
        if thread_id is not None and thread_id != self.thread_id:
            raise ValueError(THREAD_MOVED)
        # /side is not a turn: the steer handle an interactive turn stamped on the shared
        # config must not ride along (only agent_node may take steers).
        conf = {k: v for k, v in self._config.get("configurable", {}).items() if k != "steer_source"}
        return await side_question(
            self.thread_id, question, prior=prior, checkpointer=self._checkpointer,
            llm=cast("BaseChatModel", self.spawn_ctx.llm), profile=self.profile, registry=self._registry,
            config={**self._config, "configurable": conf}, model=self.active_model, provider=self.active_provider)

    def _sync_lsp(self, registry: "ToolRegistry", specs: "list[LspServerSpec] | None" = None) -> None:
        """Reconcile the plugin LSP servers and the ``lsp:*`` tools in ``registry`` to this thread's
        active plugin set and the CURRENT agent's file policy. A session with no usable LSP plugin
        builds nothing. The manager rides the run config, so subagents get it too."""
        from ziro.lsp import sync_session_lsp

        self.lsp_manager = sync_session_lsp(
            getattr(self, "lsp_manager", None), registry, thread_id=self.thread_id,
            gate=getattr(self, "plugin_gate", None), headless=self._plugins_headless(),
            workspace=resolve_workspace_root(), fs_cfg=self.fs_cfg, specs=specs)
        conf = getattr(self, "_config", {}).get("configurable")
        if conf is not None:  # in place: a pending key such as turn_exclude_tools must survive
            if self.lsp_manager is not None:
                conf["lsp_manager"] = self.lsp_manager
            else:
                conf.pop("lsp_manager", None)

    def _lsp_specs(self) -> "list[LspServerSpec]":
        from ziro.lsp.config import plugin_lsp_servers
        from ziro.plugins.discovery import effective_active_ids

        return plugin_lsp_servers(
            headless=self._plugins_headless(),
            active_ids=effective_active_ids(self.thread_id, gate=getattr(self, "plugin_gate", None)),
            workspace=resolve_workspace_root())

    def _resync_plugin_lsp(self, specs: "list[LspServerSpec] | None" = None) -> None:
        """Reconcile LSP servers to THIS thread's active plugin set (thread switch, plugin toggle,
        hot-load). Best-effort, defensive for config-only stubs."""
        registry = getattr(self, "_registry", None)
        if registry is None:
            return
        try:
            self._sync_lsp(registry, specs)
        except Exception:  # noqa: BLE001 - LSP is optional; never break a switch
            logger.opt(exception=True).debug("LSP resync skipped")

    async def _shutdown_lsp(self) -> None:
        """Stop the plugin language servers (bounded: the group kill follows the grace). Never raises;
        a cancelled teardown still kills the process groups."""
        mgr, self.lsp_manager = getattr(self, "lsp_manager", None), None
        if mgr is None:
            return
        getattr(self, "_config", {}).get("configurable", {}).pop("lsp_manager", None)
        try:
            await mgr.ashutdown()
        except asyncio.CancelledError:
            mgr.kill_all_now()
            raise
        except Exception:  # noqa: BLE001 - never raise during teardown
            mgr.kill_all_now()

    async def _resync_plugin_mcp(self) -> None:
        """Reconcile the live McpManager to THIS thread's active plugin set. Cheap
        no-op when there is no manager. Best-effort — never raises. The TUI (task
        D3) owns calling this after a thread switch; ``switch_thread``/``new_thread``
        stay sync and do not schedule it themselves. Also reconciles the plugin LSP
        servers (PR 8), which need no MCP manager."""
        specs = None
        if getattr(self, "_registry", None) is not None:
            try:  # discovery walks and hashes plugin trees: not on the loop that streams tokens
                specs = await asyncio.to_thread(self._lsp_specs)
            except Exception:  # noqa: BLE001 - the sync below computes them itself
                logger.opt(exception=True).debug("LSP spec discovery skipped")
        self._resync_plugin_lsp(specs)
        mgr = getattr(self, "mcp_manager", None)
        prof = getattr(self, "profile", None)
        if mgr is None or prof is None:
            return
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )
        from ziro.tools.mcp_catalog import resolve_agent_mcp

        headless = self._plugins_headless()
        active = effective_active_ids(self.thread_id, gate=getattr(self, "plugin_gate", None))
        merged = merge_plugin_mcp_servers(
            resolve_agent_mcp(prof), headless=headless, active_ids=active)
        try:
            await mgr.sync_servers(merged)
        except Exception:  # noqa: BLE001 — MCP reconcile is best-effort
            pass

    def reset_langfuse(self) -> None:
        """After a stopped turn, hand the next turn a clean langfuse handler. A run
        cancelled mid-flight skips langchain's error callbacks, so the langfuse handler
        is left with unended spans + leaked state. ``_build_config`` always pulls a
        FRESH handler, so flushing the old client + rebuilding the config is enough to
        recover the tracer (no-op when langfuse is unconfigured)."""
        from ziro.core.config import reset_langfuse_handler

        reset_langfuse_handler()  # flush completed spans; the fresh handler is built below
        self._config = self._build_config()

    def _recover_bg_shells(self) -> None:
        """Durable bg shells: on session start, adopt any background shells still
        running (or freshly finished) from a PRIOR ziro process for this thread, so
        ``read_shell``/``kill_shell`` work after a restart. Gated on
        ``persist_background``; non-fatal."""
        try:
            scfg = self.profile.load_shell_config()
            from ziro.core.resources import bg_shell_persist, bg_shell_ttl_hours

            if not bg_shell_persist(scfg):
                return
            from ziro.core.paths import resolve_workspace_root
            from ziro.tools.shell import recover_bg_shells

            n = recover_bg_shells(
                self.thread_id, resolve_workspace_root(),
                ttl_hours=bg_shell_ttl_hours(scfg),
            )
            if n:
                from loguru import logger

                logger.info("recovered {} background shell(s) for thread {}", n, self.thread_id)
        except Exception:  # noqa: BLE001 — recovery must never break session start
            pass

    def _close_bash_session(self) -> None:
        """F27: tear down any persistent bash session bound to the CURRENT thread
        before we leave it. Mirrors ``ChatSession._close_bash_session`` — without
        it the TUI/headless path leaks one ``bash -li`` per abandoned thread for
        the life of the process, and resuming a thread reuses its stale session
        while the REPL hands back a fresh one. No-op unless shell ran in
        ``session: persistent`` mode."""
        from ziro.subagents.orchestrator import close_subagent_bg
        from ziro.tools.shell import close_bash_session

        close_bash_session(self.thread_id)
        close_subagent_bg(self.thread_id)  # cancel detached bg subagents too

    async def clear_conversation(self) -> None:
        """/clear (D96): SessionEnd (reason ``clear``) for the old thread, then a fresh thread whose first
        SessionStart has source ``clear``. The hooks run off the loop; the thread switch stays on it."""
        old = self.thread_id
        await self._fire_session_end("clear")
        # D101: the monitors survive a /clear, but the lines the cleared
        # conversation had not read belong to the thread that is gone: they are
        # dropped BEFORE the new thread exists.
        self._drop_monitor_lines(old)
        self.new_thread()
        # The rest of the per-thread state follows the new thread (the lines
        # that arrive from now on belong to it).
        self._move_monitors(old, self.thread_id)
        self._config["configurable"]["session_start_source"] = "clear"

    def _drop_monitor_lines(self, thread_id: str) -> None:
        """Drop the monitor lines a cleared conversation had not read.

        Never raises: a broken monitor state must not break the clear."""
        _drop_monitor_lines(thread_id)

    def _move_monitors(
        self, old_thread_id: str, new_thread_id: str, *, drop_lines: bool = False
    ) -> None:
        """The plugin monitors follow the thread that is now active.

        Never raises: a broken monitor state must not break the switch."""
        _rekey_monitors(old_thread_id, new_thread_id, drop_lines=drop_lines)

    async def compact_now(self, instructions: str = "") -> list[str]:
        """/compact [instructions] (D96): compact this thread now, no model call. Returns the notices."""
        from ziro.compaction.node import run_manual_compaction

        assert self.graph is not None
        return await run_manual_compaction(self.graph, self._config, enabled=self.profile.load_compaction_config().enabled,
                                           instructions=instructions)

    def new_thread(self) -> None:
        """New thread on the same agent/model (``/new``; ``/clear`` goes through ``clear_conversation``)."""
        self._close_bash_session()  # must precede the reassign — it reads thread_id
        old_thread = getattr(self, "thread_id", "")
        self.thread_id = uuid.uuid4().hex
        self.pending_macro = None
        self.pending_plugin_trust = None
        self.mode = "normal"  # a brand-new thread has no stored mode yet
        self._config = self._build_config()
        if getattr(self, "lsp_manager", None) is not None:  # the servers' gate is the NEW thread's active set
            self._resync_plugin_lsp()
        # The plugin monitors are session level: their lines follow the thread
        # that is now active (``/clear`` drops them before the switch).
        _rekey_monitors(old_thread, self.thread_id)

    async def delete_thread(self, thread_id: str) -> bool:
        """TUI /threads (Del key) · the launch picker's live equivalent:
        permanently delete a thread's index entry + checkpointed conversation
        (never memory), via the live checkpointer. If it was the CURRENT
        thread, mint a fresh one — the session can't keep pointing at a purged
        thread."""
        from ziro.memory.checkpointer import delete_thread as _del
        from ziro.subagents.orchestrator import close_subagent_bg
        from ziro.tools.shell import close_bash_session

        ok = await _del(thread_id, checkpointer=self._checkpointer, store=self._store)
        # The thread is gone for good, so nothing will ever reclaim its bash
        # session or detached subagents. new_thread() below only covers the
        # CURRENT-thread case.
        close_bash_session(thread_id)
        close_subagent_bg(thread_id)
        if thread_id == self.thread_id:
            self.new_thread()
        return ok

    def switch_user(self, user_id: str) -> None:
        """/user <id>: swap the memory scope — fresh thread, remade config."""
        from ziro.state.users import touch_user

        touch_user(user_id)
        self.user_id = user_id
        self.new_thread()

    async def get_state_messages(self) -> list:
        """/save: read the live thread's checkpointed messages (empty on miss).

        Uses the ASYNC state API — the TUI runs on the event loop with an
        AsyncSqliteSaver, where a sync ``get_state`` raises (cross-thread access)."""
        try:
            assert self.graph is not None
            snapshot = await self.graph.aget_state(self._config)
            return list(snapshot.values.get("messages", [])) if snapshot else []
        except Exception:  # noqa: BLE001 — never let a transcript export crash the UI
            return []

    @property
    def capabilities(self):
        """F23: a CapabilityManager bound to this session (live registry + profile).
        The TUI capability panel and the SDK CapabilitiesHandle drive it."""
        from ziro.capabilities.manager import build_session_manager

        return build_session_manager(self.profile, self._registry, self._store)

    # ---- ChatSession-shaped surface for the shared /flavour + /capability handlers
    # (F22/F23). The handlers were written against ChatSession; expose the same names
    # here so the TUI can delegate its command fall-through to the one CommandRegistry
    # instead of maintaining a parallel hardcoded chain that drifts out of sync. ----

    @property
    def tool_registry(self) -> "ToolRegistry | None":
        """Alias the live registry under the name the shared handlers expect."""
        return self._registry

    @property
    def store(self) -> "BaseStore | None":
        return self._store

    @property
    def config(self) -> "RunnableConfig":
        """The live run config (the ChatSession-shaped surface the shared
        command handlers read)."""
        return self._config

    @property
    def active_flavour(self) -> str | None:
        """Name of the last-applied flavour (F22), or None."""
        return self._last_flavour.flavour.name if self._last_flavour else None

    async def use_flavour(self, manifest: "FlavourManifest") -> "ApplyFlavourResult":
        """/flavour use <name>: apply a flavour to this live session. Mirrors
        ChatSession.use_flavour so the shared _flavour handler runs unchanged."""
        from ziro.capabilities.manager import build_session_manager
        from ziro.core.flavour_apply import apply_flavour

        assert self._registry is not None  # session() builds it before any turn/command
        manager = build_session_manager(self.profile, self._registry, self._store)
        self._last_flavour = await apply_flavour(manifest, self, manager, mode="auto")
        return self._last_flavour

    # apply_flavour drives the session through the rebuild_for_* names; the runner
    # spells the same operations switch_*. Alias so the shared orchestration needs no
    # per-front-end branching.
    async def rebuild_for_agent(self, agent_id: str) -> None:
        await self.switch_agent(agent_id)

    async def rebuild_for_model(self, model: str, provider: str | None = None) -> None:
        await self.switch_model(model, provider)

    async def rebuild_for_effort(self, effort: str) -> None:
        await self.switch_effort(effort)

    async def rebuild_for_user(self, user_id: str) -> None:
        """ChatSession-duck-typed delegate (shared /user handler)."""
        self.switch_user(user_id)

    def make_human(
        self,
        raw_text: str,
        attach: list[str] | None,
        *,
        outside_media: bool = False,
        parse_refs: bool = True,
        synthetic_tag: str | None = None,
    ):
        """The turn's HumanMessage: ``@path`` refs plus ``--attach`` paths.
        ``outside_media`` only where the local user typed ``raw_text``.

        ``parse_refs=False``: the text is NOT the user's (a plugin-controlled
        message, e.g. the monitor wake), so no ``@path`` is read out of it and
        it can never become a file attachment. ``synthetic_tag``: the tag
        that marks the message as one the graph injected, so every "latest
        REAL user message" scan skips it."""
        assert self.attach_cfg is not None  # set by rebuild_for_agent
        human, paths = build_turn(raw_text, attach, self.attach_cfg, self.fs_cfg, self.thread_id,
                                  outside_media=outside_media, parse_refs=parse_refs)
        if synthetic_tag:
            human = human.model_copy(update={
                "additional_kwargs": {**(human.additional_kwargs or {}), synthetic_tag: True},
            })
        return human, paths

    def _stamp_steer_source(self) -> None:
        """Put this turn's steer handle on the run config, or keep the key out of it.

        ``agent_node`` takes steers only through ``cfg.get("steer_source")``. The
        key is ABSENT when the runner holds no handle (headless ``-p``, worker
        jobs, ``/side``), so those requests stay byte-identical to before F58."""
        conf = self._config["configurable"]
        source = getattr(self, "steer_source", None)  # config-only stubs (object.__new__) lack it
        if source is None:
            conf.pop("steer_source", None)
        else:
            conf["steer_source"] = source

    async def run_turn(
        self,
        human: "HumanMessage",
        *,
        renderer: Renderer,
        on_event: EventSink | None = None,
    ) -> TurnResult:
        """THE single copy of the interrupt-aware resume loop. Bounded for safety
        (it was unbounded in main.py — the TUI inherits the chat_once bound)."""
        from ziro.graph.approvals import consume, make_ask_human
        from ziro.runtime.turns import TurnScope

        async with TurnScope(
            self.queue, self.thread_id, marker=self._marker(), on_close=self._close_round,
        ) as scope:
            self._config["configurable"].update({
                "ask_human": make_ask_human(self.queue, scope=scope.scope, depth=0, lineage=()),
                "session_id": self.thread_id,
                "turn_id": scope.turn_id,
            })
            self._stamp_steer_source()
            consumer: asyncio.Task[None] | None = None
            if self.queue.consumers == 0:
                consumer = asyncio.create_task(consume(self.queue, renderer))
                while self.queue.consumers == 0:
                    await asyncio.sleep(0)
            try:
                result = await self._run_turn(human, renderer=renderer, on_event=on_event)
                result.interrupts = [
                    {"kind": req.kind.value, "reason": req.reason, "action": resp.action,
                     "source": resp.source}
                    for req, resp in self.queue.turn_log(scope.turn_id)
                ]
                result.interrupted = bool(result.interrupts)
                return result
            finally:
                if consumer is not None:
                    consumer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await consumer
                self.queue.drop_turn_log(scope.turn_id)
                # F58: read the delivered steer tokens here, on the graph loop, after
                # the graph task has fully unwound: a checkpoint committed while a
                # stopped turn unwinds is never missed (a missed token restores a
                # delivered steer and runs it twice).
                self.last_delivered_tokens = await self.read_delivered_tokens()

    async def read_delivered_tokens(self) -> set[str]:
        """The steer tokens the thread's state says this turn delivered.

        The one public reader: the front-end settles the session queue with it
        (``queue.settle(handle, tokens)``), and the TUI's timeout path calls it
        too. Never raises: an unreadable state means no token is known to have
        been delivered, so an undelivered steer goes back to the queue (the
        accepted residual, one duplicate at worst) instead of being lost."""
        try:
            graph = getattr(self, "graph", None)  # config-only stubs (object.__new__) lack it
            if graph is None:
                return set()
            snapshot = await graph.aget_state(self._config)
            values = cast("dict", (snapshot.values if snapshot is not None else None) or {})
            return set(values.get("steers_delivered") or [])
        except Exception as exc:  # noqa: BLE001 - a token read must never break a turn
            logger.opt(exception=exc).warning("could not read the delivered steer tokens")
            return set()

    async def _run_turn(
        self, human: "HumanMessage | None", *, renderer: Renderer, on_event: EventSink | None = None
    ) -> TurnResult:
        """Drive a turn inside the queue scope established by ``run_turn``."""
        invoke_input: "dict | Command | None" = (
            None if human is None
            else {"messages": [human], "turn_notices": [], "steers_delivered": []}
        )
        interrupt_log: list[dict] = []
        result: dict = {}
        await self._await_mcp()
        async with self._turn_overrides(getattr(human, "additional_kwargs", {}).get(TURN_OVERRIDES_KEY)):
            for _ in range(MAX_INTERRUPT_ROUNDS):
                try:
                    result = await self._invoke(cast("dict | Command", invoke_input), on_event)
                except GraphRecursionError:
                    # F27: the graph hit the super-step bound (a stuck loop). Surface the
                    # partial work + a readable notice instead of an opaque crash.
                    await self._close_round(self.thread_id)
                    result = await self._recursion_limited_result()
                    break
                interrupts = result.get("__interrupt__")
                if not interrupts:
                    break
                resume_map = {}
                for intr in interrupts:
                    req = InterruptRequest(**intr.value)
                    responder = self._config.get("configurable", {}).get("ask_human")
                    if responder is None:
                        resp = renderer(req)
                        if not isinstance(resp, InterruptResponse):
                            resp = await cast(Awaitable[InterruptResponse], resp)
                    else:
                        from ziro.graph.approvals import AskHuman

                        resp = await asyncio.wrap_future(cast(AskHuman, responder).push(req))
                    interrupt_log.append(
                        {
                            "kind": req.kind.value,
                            "reason": req.reason,
                            "action": resp.action,
                            "source": resp.source,
                        }
                    )
                    resume_map[intr.id] = resume_value(req, resp)
                invoke_input = Command(resume=resume_map)

        messages = result["messages"]
        blocked = result.get("guardrail_blocked", False)
        # On a guardrail block the graph routes to END with a single refusal as the
        # last message — surface it verbatim. Otherwise assemble the full turn so
        # answer text the model bundled with tool calls is not dropped (the
        # "content was missing" bug). See collect_turn_reply.
        reply = extract_text(messages[-1].content) if blocked else collect_turn_reply(messages)
        # F28: index this thread for the launch/threads pickers (never namespaced ids).
        try:
            from ziro.state.threads_index import record_turn

            if human is not None:
                record_turn(
                    self.thread_id, self.user_id, self.profile.agent_id, human,
                    flavour=self.flavour,
                )
        except Exception:  # noqa: BLE001 — metadata write must never break a turn
            pass
        # Plugin auto-update (D25): interactive sessions only, once per process, on its own
        # thread (it never writes stdout/stderr; its notices wait in a queue for the front-end).
        if self.interactive:
            try:
                from ziro.plugins.autoupdate import schedule_auto_update

                schedule_auto_update(interactive=True)
            except Exception:  # noqa: BLE001 — an update check must never break a turn
                pass
        # Consolidation §6: upgrade the fallback title to an LLM name in the
        # background — never blocks the turn, never raises (see thread_titles).
        if self.interactive:
            try:
                from ziro.state.threads_index import title_from_content

                task = asyncio.get_running_loop().create_task(maybe_title_thread(
                    self.thread_id, self.profile, title_from_content(human) if human is not None else "Recovered turn", reply,
                    provider=self.active_provider, model=self.active_model,
                    secret_store=self.secret_store,
                    on_usage=self.on_usage,
                ))
                _TITLE_TASKS.add(task)
                task.add_done_callback(_TITLE_TASKS.discard)
            except Exception:  # noqa: BLE001 — titling must never break a turn
                pass
        return TurnResult(
            thread_id=self.thread_id,
            agent_id=self.profile.agent_id,
            reply=reply,
            guardrail_blocked=blocked,
            guardrail_reason=result.get("guardrail_reason") or None,
            guardrail_category=result.get("guardrail_category") or None,
            interrupted=bool(interrupt_log),
            interrupts=interrupt_log,
            raw=result,
            recursion_limited=bool(result.get("recursion_limited")),
            notices=list(result.get("turn_notices") or []),
        )

    def _marker(self) -> "IndexMarker":
        """The turn-open marker; with spawn records it also holds this thread's lease (F45 6.2)."""
        from ziro.runtime.turns import IndexMarker

        return IndexMarker(self.thread_id, getattr(getattr(self, "_checkpointer", None), "spawn_records", None), self.user_id)

    async def _close_round(self, _thread_id: str) -> None:
        if self.graph is not None:
            await close_round(self.graph, self._config, self._store)

    async def resume_pending(
        self,
        renderer: Renderer | None = None,
        on_event: EventSink | None = None,
        on_continue: Callable[[], Awaitable[None]] | None = None,
    ) -> TurnResult | None:
        """Offer a dead owner's unfinished turn and continue only after consent.

        ``on_event`` streams the continued turn like ``run_turn``'s; ``on_continue`` is awaited once the
        user has chosen to continue, so a front-end can show the turn as running only then.

        ``left_cut_off`` tells the caller a cut-off turn was found and left (``print_once`` says so
        itself: this runs on the queue's thread and must not print)."""
        from ziro.graph.approvals import consume, make_ask_human
        from ziro.runtime.turns import TurnScope, offer_cut_off
        from ziro.subagents.recovery import child_recovery

        assert self.graph is not None
        self.left_cut_off = False
        consumer = None
        if self.queue.consumers == 0:
            consumer = asyncio.create_task(consume(self.queue, renderer or render_non_interactive))
            while self.queue.consumers == 0:
                await asyncio.sleep(0)
        try:
            outcome = await offer_cut_off(
                self.queue, self.graph, self._config, self._store, self.thread_id,
                children=child_recovery(self.spawn_ctx, self.profile, self._config, self.queue, self.thread_id))
            self.left_cut_off = outcome == "left"
            if outcome != "continue":
                return None
            if on_continue is not None:
                await on_continue()
            async with TurnScope(
                self.queue, self.thread_id, marker=self._marker(),
                on_close=self._close_round,
            ) as scope:
                self._config["configurable"].update({
                    "ask_human": make_ask_human(self.queue, scope=scope.scope, depth=0, lineage=()),
                    "session_id": self.thread_id, "turn_id": scope.turn_id,
                })
                self._stamp_steer_source()
                return await self._run_turn(None, renderer=renderer or render_non_interactive, on_event=on_event)
        finally:
            if consumer is not None:
                consumer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await consumer
            # F58: same rule as run_turn's finally (the continued turn is its own graph task).
            self.last_delivered_tokens = await self.read_delivered_tokens()

    async def _recursion_limited_result(self) -> dict:
        """F27: build a graceful turn result after a GraphRecursionError — the last
        checkpointed messages plus an AIMessage explaining the stop, so callers that
        read ``result['messages']`` still work and the user sees the partial work."""
        from langchain_core.messages import AIMessage

        from loguru import logger

        logger.warning(
            "Graph hit recursion_limit for thread '{}', returning partial result.",
            self.thread_id,
        )
        messages: list = []
        try:
            snap = await self.graph.aget_state(self._config)  # type: ignore[union-attr]
            messages = list((snap.values or {}).get("messages", []))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("could not read partial state after recursion limit: {}", exc)
        # Count this turn's tool rounds (AI messages with tool calls since the last
        # human message). The old notice blamed a repeated approach, which was
        # false for steady long work (a 20-module fix was cut at module 12).
        from ziro.graph.nodes import tool_round_count

        rounds = tool_round_count(messages)
        import uuid

        from ziro.graph.nodes import STEP_LIMIT_NOTICE_PREFIX

        notice = AIMessage(
            content=(
                f"I stopped at the step limit for one turn after {rounds} tool rounds, "
                "before finishing. The work above is saved in this thread. Say "
                "\"continue\" and I'll pick up from here."
            ),
            # The prefix keeps it out of the model's input on later turns.
            id=f"{STEP_LIMIT_NOTICE_PREFIX}{uuid.uuid4().hex}",
        )
        # Record the notice in the thread, as the agent's message. Returned only,
        # it showed on screen but the next turn's model never saw it and the
        # checkpoint's last message stayed a tool result (an eval scored the
        # turn as an empty reply).
        try:
            await self.graph.aupdate_state(  # type: ignore[union-attr]
                self._config, {"messages": [notice]}, as_node="agent"
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("could not persist the recursion-limit notice: {}", exc)
        return {"messages": [*messages, notice], "recursion_limited": True}

    async def _invoke(
        self, invoke_input: "dict | Command", on_event: EventSink | None
    ) -> dict:
        """ainvoke when no sink; astream (incremental) when the TUI wants events."""
        assert self.graph is not None  # only invoked inside an open session()
        if on_event is None:
            return await self.graph.ainvoke(invoke_input, config=self._config, durability="sync")
        final: dict = {}
        async for mode, chunk in self.graph.astream(
            invoke_input, config=self._config, stream_mode=["messages", "values", "custom"], durability="sync"
        ):
            if mode == "values":
                # values-mode chunk is the full state dict (astream's union return
                # also admits the messages-mode tuple, which this branch excludes).
                final = cast(dict, chunk)  # latest full state (todos, active_tools, messages)
                on_event({"type": "state", "values": chunk})
            elif mode == "custom":
                # A script's calls (F60). Anything else here is a host tool's own, which was never passed on.
                if isinstance(chunk, dict) and chunk.get("type") in CODE_EVENTS:
                    on_event({"type": "custom", "data": chunk})
            else:  # ("messages", (msg, metadata)) token stream
                on_event({"type": "token", "chunk": chunk})
        return final


# ---- the -p / chat_once front-end (one turn, plain or JSON) ----

def _resolve_headless_mode(agent: str | None, requested: str | None) -> str | None:
    """Validate an explicit ``--mode``/``mode=`` against the RESOLVED agent's
    modes before it reaches ``TurnRunner`` — empty/None -> None (no override;
    the thread's stored mode / agent default applies exactly as before modes
    existed). An unknown name never silently sticks: it is corrected to the
    agent's own default name + a stderr warning. (The engine gate would
    degrade an unknown name to passthrough anyway, but a CLI typo should be
    visible, not swallowed.) Mirrors the malformed-``modes_policy.yaml``
    warning style in ``ziro.core.config.load_modes_config``."""
    if not requested:
        return None
    profile = select_profile(agent, interactive=False)
    mcfg = profile.load_modes_config()
    if mcfg.by_name(requested) is not None:
        return requested
    print(
        f"[ziro] mode '{requested}' is not defined for agent "
        f"'{profile.agent_id}', using the default.",
        file=sys.stderr,
    )
    return mcfg.default_name() if mcfg.enabled else None


class OutputStyleUnavailable(Exception):
    """D54: the requested output style cannot be applied by this run.

    Raised by :func:`print_once` before the turn runs, so the front-end can
    exit with a non-zero code instead of running with no style at all."""


def _requested_output_style(name: str | None) -> str | None:
    """The style this run asks for.

    An EMPTY value is an explicit "no style" (``default``), not a "no request":
    it clears the workspace selection instead of silently falling back to it.
    ``None`` stays "no request" (the workspace selection applies)."""
    if name == "":
        from ziro.plugins.output_styles import DEFAULT_STYLE

        return DEFAULT_STYLE
    return name


def _resolve_headless_output_style(
    name: str | None, configurable: Mapping[str, object]
) -> str | None:
    """D54 ``-p --output-style``: keep a style id this run can actually apply.

    "Available" means the RUNTIME would apply it: its plugin is installed,
    active for this run, holds the user's consent and an unbroken trust record
    (a style is prompt text, so it is a consent-gated grant), and it is the
    style the run selects. The check reads the SAME resolution the prompt path
    reads (:func:`ziro.plugins.output_styles.resolve_output_style`), so the CLI
    can never say yes to a style the run would drop. An unavailable name is
    reported on stderr (main thread, before the engine runs) and the caller
    refuses to start the run."""
    if not name:
        return None
    from ziro.plugins.output_styles import DEFAULT_STYLE, output_style_available, resolve_output_style
    from ziro.plugins.text import printable_ascii

    if name == DEFAULT_STYLE:
        return name
    if output_style_available(name, configurable):
        return name
    # A style another plugin FORCES wins over ``--output-style``: say so, so a
    # real, trusted style is not reported as unavailable without a reason.
    winner = resolve_output_style(configurable)
    why = (
        f" (the plugin style '{printable_ascii(winner.id)}' is forced and wins)"
        if winner is not None and winner.force_for_plugin and winner.id != name
        else ""
    )
    print(
        f"[ziro] output style '{printable_ascii(name)}' is not available{why}; "
        "the run was not started.",
        file=sys.stderr,
    )
    return None


async def print_once(
    *,
    user_id: str,
    message: str | None,
    thread_id: str | None,
    agent: str | None,
    attach: list[str] | None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    mode: str | None = None,
    flavour: str | None = None,
    output_style: str | None = None,
) -> dict:
    """Headless single turn → the chat_once JSON dict. ``message=None`` reads stdin
    (the bare ``-p`` + pipe path). ``reasoning_effort`` pins the F15 effort for this
    one turn (used by the optional ``--think`` flag / ``/think`` recognition).
    ``mode`` (Spec B) pins this one turn's execution mode (``--mode``); validated
    against the resolved agent's modes here (see ``_resolve_headless_mode``) before
    it reaches ``TurnRunner``. ``flavour`` (flavour-core) is resolved by the caller
    (main.py / chat_once.py) — ``--flavour`` > the user's last_flavour > the sole
    configured flavour. ``output_style`` (D54) is this run's explicit output style
    (``-p --output-style``): a name this run cannot apply warns on stderr and
    raises :class:`OutputStyleUnavailable`, so the front-end exits with a
    non-zero code instead of running with no style."""
    # Outside-project @ media only for a message typed on the command line;
    # piped stdin can carry text from anywhere (curl ... | ziro -p).
    typed = message is not None
    if message is None:
        message = sys.stdin.read().strip()
    resolved_mode = _resolve_headless_mode(agent, mode)
    requested_style = _requested_output_style(output_style)
    runner = TurnRunner(
        user_id, agent=agent, thread_id=thread_id, interactive=False, model=model,
        reasoning_effort=reasoning_effort, mode=resolved_mode, flavour=flavour,
        tui_parity=True, output_style=requested_style,
    )
    # D54: ONE availability answer, shared with the runtime resolution: the
    # style must be one this run can actually apply (its plugin installed,
    # active for the run, trusted and consented). The check runs against the
    # run's OWN config, so the CLI can never say yes to a style the run drops.
    configurable = dict((getattr(runner, "_config", None) or {}).get("configurable") or {})
    resolved_style = _resolve_headless_output_style(requested_style, configurable)
    if requested_style and resolved_style is None:
        raise OutputStyleUnavailable(requested_style)
    async with runner.session():
        done: list[tuple[str, str, str]] = []
        runner._subagent_done_sink = lambda rid, aid, st: done.append((rid, aid, st))
        human, _ = runner.make_human(message, attach, outside_media=typed)
        open_session = getattr(runner, "open_session", None)
        approval_consumer = (
            await open_session(render_non_interactive) if open_session is not None else None
        )
        try:
            if hasattr(runner, "resume_pending"):
                await runner.resume_pending(render_non_interactive)
                if getattr(runner, "left_cut_off", False):
                    print("[ziro] The last turn on this thread was cut off and was not continued", file=sys.stderr)
            res = await runner.run_turn(human, renderer=render_non_interactive)
        finally:
            if approval_consumer is not None:
                approval_consumer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await approval_consumer
        turns = [res, *await _drain_background(runner, done)]
        shown = [await runner.display_reply(t) for t in turns]
    # One -p call may run follow-up turns; the JSON describes all of them, so a
    # cut-off or a denied ask in the first turn is not hidden by a later one.
    for t in turns:
        for n in t.notices:
            print(f"[ziro] {n}", file=sys.stderr)
    results = [t.to_json() for t in turns]
    out = results[-1]
    out["reply"] = "\n\n".join(t.reply for t in turns if t.reply)
    out["display_reply"] = "\n\n".join(s for s in shown if s)
    out["notices"] = [n for t in turns for n in t.notices]
    out["recursion_limited"] = any(t.recursion_limited for t in turns)
    out["interrupted"] = any(t.interrupted for t in turns)
    out["interrupts"] = [i for t in turns for i in t.interrupts]
    if code_calls := [c for r in results for c in r.get("code_calls", [])]:
        out["code_calls"] = code_calls
    return out


def subagent_done_notice(run_id: str, agent_id: str, status: str) -> str:
    """The notice a finished background subagent produces, shown in the TUI
    transcript and fed back as the event-driven turn (TUI and -p share it)."""
    return (
        f"Background subagent '{agent_id}' finished ({status}), run_id {run_id}. "
        f"Read its result with read_subagent or get_subagent_transcript."
    )


async def _drain_background(
    runner: "TurnRunner", done: list[tuple[str, str, str]]
) -> list["TurnResult"]:
    """After a -p turn, do what the TUI does when a background subagent finishes:
    with ``notify_on_completion`` and ``auto_reinvoke`` on, wait for the thread's
    detached children and run the same event-driven turn the TUI injects for each.
    Without auto_reinvoke the TUI only shows a notice and the model reads the
    handle on the user's next turn, so a one-shot run has nothing to wait for.
    Waits at most the policy's ``timeout_s`` per round; leftovers are reaped by
    session teardown, as when the TUI quits."""
    from ziro.subagents.orchestrator import _SUB_BG

    try:
        policy = runner.profile.load_subagent_policy()
    except Exception:  # noqa: BLE001 — no policy: nothing was spawned in the background
        return []
    if not (getattr(policy, "notify_on_completion", True) and getattr(policy, "auto_reinvoke", False)):
        return []
    follow_ups: list[TurnResult] = []
    for _ in range(MAX_INTERRUPT_ROUNDS):
        if not done:
            pending = [
                asyncio.ensure_future(bg.wait())
                for bg in _SUB_BG.get(runner.thread_id, {}).values()
                if bg.detached and bg.status in ("running", "queued")
            ]
            if not pending:
                break
            await asyncio.wait(pending, timeout=policy.timeout_s,
                               return_when=asyncio.FIRST_COMPLETED)
            for fut in pending:
                fut.cancel()
            await asyncio.sleep(0)  # let the done-callbacks post to the sink
            if not done:
                break  # timed out: leave the rest to teardown
        rid, aid, status = done.pop(0)
        human, _ = runner.make_human(subagent_done_notice(rid, aid, status), None)
        follow_ups.append(await runner.run_turn(human, renderer=render_non_interactive))
    return follow_ups
