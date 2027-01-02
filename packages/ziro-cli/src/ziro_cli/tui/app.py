"""Ziro terminal UI (Textual) — F12.

A thin front-end over :class:`ziro.runtime.runner.TurnRunner`: read input →
``run_turn`` with an async approval-modal renderer + an event sink → paint the
transcript, side pane (todos + active tools), and status footer.

The turn runs in an exclusive Textual worker so the UI stays responsive; the
approval modal uses ``push_screen_wait`` (yields to the event loop, never freezes
the UI), and stream events refresh the widgets incrementally.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import threading
import time
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, Protocol, TypeVar, cast

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll

# F26: TurnRunner / register_builtins / CommandRegistry all pull in the graph stack
# (torch). Keep them OUT of module import so the TUI shell can paint torch-free; they
# load on the background build thread (TurnRunner) and in _register_commands
# (builtins/registry, lazy). Only type-checking references remain here.
if TYPE_CHECKING:
    from collections.abc import Coroutine

    from langchain_core.messages import HumanMessage
    from textual.timer import Timer
    from textual.worker import Worker

    from ziro.graph.approvals import ApprovalQueue
    from ziro.plugins.invocables import PendingMacro
    from ziro.runtime.runner import TurnResult, TurnRunner
    from ziro_cli.commands.registry import Command, CommandRegistry
    from ziro_cli.tui.path_index import PathIndex
    from ziro_cli.tui.screens.info_modals import SideAnswerModal
    from ziro_cli.onboarding.flow import FlowState
    from ziro_cli.onboarding.login import SignOutPlan
    from ziro.voice.pipeline import Recorder, VoiceSession

T = TypeVar("T")


class _TurnResultFuture(Protocol):
    """What /stop needs of a turn's result future (``_run_stoppable``): it is
    generic in the turn's return type, and only checked and cancelled here."""

    def done(self) -> bool: ...

    def cancel(self) -> bool: ...


# NB: NOT textual.markup.escape / rich.markup.escape — both leave a lone/unclosed '['
# (e.g. a plugin fallback title "[Context: …") UNescaped, yet Textual's visualize parser
# still crashes on it (MarkupError). escape_markup escapes EVERY "[" (Textual widgets); log_escape is the same for
# the Rich TranscriptLog, where a backslash before "[" must be doubled too.
from ziro_cli.tui.widgets import log_escape as markup_escape

from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.queue.session import QueueItem, SessionQueue, TurnSteers
from ziro_cli.commands.queue_cmds import (
    STEER_USAGE,
    SUBAGENT_STEER_REFUSED,
    apply_queue,
    dropped_steers_notice,
    parse_steer,
    queue_steer,
)
from ziro_cli.tui.messages import (
    BusyChanged,
    ModeChanged,
    MonitorOutput,
    LspChanged,
    PluginsChanged,
    SessionSwitched,
    StartupTicked,
    StateChanged,
    SubagentDone,
    ThemeChanged,
    UsageChanged,
)
from ziro_cli.tui.modals import ApprovalModal, PlanApprovalModal, QuestionModal, QueueModal, ResumeTurnModal
from ziro_cli.tui.queue_panel import QueuePanel
from ziro_cli.tui.store import UIStore
from ziro_cli.tui.theme import apply_theme
from ziro.code.config import CODE_CALLS, RUN_CODE, load_code_config
from ziro.io.turn_stream import StreamEvent, TurnStream  # torch/config-free
from ziro_cli.tui.widgets import (
    ChatInput,
    CommandSuggestions,
    ContextBadge,
    HeaderBar,
    HeaderBrand,
    HeaderWorkspace,
    LiveTurn,
    SidePane,
    StatusFooter,
    TranscriptLog,
    WorkingIndicator,
    at_token,
    read_total_tokens,
)


class _LogConsole:
    """A minimal Rich-``Console`` stand-in that redirects ``print`` into the TUI
    transcript. The shared CommandRegistry handlers print to a Rich Console in the
    REPL; passing one of these lets the TUI reuse them verbatim — markup strings and
    Rich renderables (e.g. the /capability table) both render through ``RichLog``."""

    def __init__(self, log: "TranscriptLog") -> None:
        self._log = log

    def print(self, *renderables: Any, **_: Any) -> None:
        # A queued command coroutine (e.g. `/plugins update`) prints from the graph loop's
        # thread: the write is posted to the UI thread, the only one that may touch widgets.
        try:
            app = self._log.app
        except Exception:  # noqa: BLE001 - an unmounted log has no app: write directly
            app = None
        if isinstance(app, App) and app._loop is not None and app._thread_id != threading.get_ident():
            app.call_from_thread(self._write, renderables)
        else:
            self._write(renderables)

    def _write(self, renderables: tuple[object, ...]) -> None:
        if not renderables:
            self._log.write("")
            return
        for renderable in renderables:
            self._log.write(renderable)


_QUIT_DOUBLE_TAP_SECONDS = 1.0  # Ctrl+C must be pressed twice within this window to quit

# F58: how long a turn end waits for the graph task to really finish once `/stop` has
# released the UI, and the bound on the extra delivered-token read after that wait
# timed out. Module level so a test can shrink them (no test sleeps for 5 s).
STOP_WAIT_S = 5.0
TOKEN_READ_S = 2.0

# The registry commands that queue work on the SAME session: they are utility ops, never a
# session switch, so the transcript is not cleared and no "Switching ..." line is written.
_UTILITY_COMMANDS = ("plugins", "reload-plugins", "reload-skills", "capability")

# Task 8: a ModeSpec.badge_color names an abstract color, not a hex — map it to the
# Palette SLOT (ziro_cli/tui/theme.py) so the badge follows a live theme switch.
_MODE_BADGE_COLOR_SLOTS = {
    "steel": "secondary", "amber": "primary", "red": "error", "muted": "muted",
}


# Claude Code subagent colours -> Rich names (decision 14); anything else shows no dot.
_SUBAGENT_RICH_COLOR = {
    "red": "red", "blue": "blue", "green": "green", "yellow": "yellow",
    "purple": "purple", "orange": "orange1", "pink": "pink1", "cyan": "cyan",
}


def subagent_badge(color: str | None) -> str:
    rich = _SUBAGENT_RICH_COLOR.get(color or "")
    return f"[{rich}]●[/{rich}] " if rich else ""


class ZiroTUI(App):
    """The Ziro Textual application."""

    CSS_PATH = "styles.tcss"
    _last_ctrl_c: float = 0.0  # monotonic time of the last Ctrl+C (double-tap quit)
    BINDINGS = [
        # Non-priority app bindings are excluded while a modal or setup screen is open.
        Binding("ctrl+c", "request_quit", "Quit", priority=True),
        ("ctrl+l", "clear", "Clear"),
        # Stop the in-flight turn at any time (also via the /stop command). Priority so
        # it reaches the App even while a modal is the active screen — a non-priority
        # binding is excluded from the modal's binding chain, so Ctrl+S would be dead
        # exactly when a turn is stuck on an approval modal (the case you most need it).
        Binding("ctrl+s", "stop_turn", "Stop", show=False, priority=True),
        # Priority so these reach the suggestion list before Input's own handling
        # (Tab focus traversal / arrow cursor moves) when the popup is open.
        Binding("tab", "complete_command", "Complete", show=False, priority=True),
        Binding("down", "suggest_move(1)", show=False, priority=True),
        Binding("up", "suggest_move(-1)", show=False, priority=True),
        # F45: with approval requests queued, Ctrl+R opens the modal (the typing
        # badge's key); otherwise it falls back to the F11 push-to-talk record.
        Binding("ctrl+r", "open_approvals", "Approvals", show=False),
        Binding("escape", "cancel_record", show=False),
        # F15: cycle reasoning effort off → low → medium → high → off.
        Binding("ctrl+t", "cycle_think", "Reasoning effort", show=False),
        Binding("ctrl+o", "open_mcp", "MCP panel", show=False),
        # Modes: cycle the agent's mode list (a no-op for a mode-free agent).
        # Priority so it reaches the App before ChatInput's own key handling /
        # Tab focus traversal; "backtab" is the alternate spelling some terminals
        # send for Shift+Tab.
        Binding("shift+tab", "cycle_mode", "Mode", show=False, priority=True),
        Binding("backtab", "cycle_mode", show=False, priority=True),
        # Fresh thread (also via /new, the picker's "+ New thread" row, and
        # /thread new). Deliberately NOT priority: ctrl+n is unbound on
        # TextArea/Input/OptionList (verified), so nothing swallows it, and a
        # non-priority app binding is excluded from a pushed ModalScreen's
        # binding chain — which is what we want here (Ctrl+N must not mint a
        # thread out from under an open approval modal). Contrast ctrl+s/ctrl+c
        # above, which are priority precisely BECAUSE they must reach the App
        # from a modal.
        Binding("ctrl+n", "new_thread", "New thread", show=False),
        Binding("f2", "show_code", "Code", show=False),  # F60: what run_code ran; nothing happens without a script
        # Session-only: hidden by default every launch, no persistence (Task 6).
        Binding("ctrl+g", "toggle_sidebar", "Sidebar", show=False),
        # Scroll the transcript from anywhere — the input always holds focus, so the
        # RichLog's own scroll keys never fire. Priority so they reach the transcript
        # even while typing / while a turn is busy; disabled (fall through) when a
        # modal is on top so paging scrolls the modal instead (see check_action).
        Binding("pageup", "scroll_transcript('pageup')", "Scroll up", show=False, priority=True),
        Binding("pagedown", "scroll_transcript('pagedown')", "Scroll down", show=False, priority=True),
        Binding("ctrl+home", "scroll_transcript('home')", show=False, priority=True),
        Binding("ctrl+end", "scroll_transcript('end')", show=False, priority=True),
    ]

    # F15: the Ctrl+T cycle order (also used to advance from the current value).
    _THINK_CYCLE = ("off", "low", "medium", "high")

    def __init__(self, runner: "TurnRunner | None" = None,
                 graph_loop: "asyncio.AbstractEventLoop | None" = None,
                 initial_theme: str | None = None,
                 flow_state: "FlowState | None" = None,
                 on_flow_complete: "Callable[[str, str | None, str, str | None], None] | None" = None) -> None:
        super().__init__()
        # F28: pending launch-flow (wizard/pickers). None ⇒ nothing to run.
        self._flow_state = flow_state
        self._on_flow_complete = on_flow_complete
        # B2: one snapshot per step actually ANSWERED (pushed right before folding
        # the answer in, so popping restores exactly the state that led to showing
        # that step again) — see _advance_flow / _flow_back.
        self._flow_history: "list[FlowState]" = []
        self.store = UIStore(id="store")
        self.runner = runner
        self._initial_theme = initial_theme
        self._busy = False
        # /side (F44): side Q&As per thread, in memory only (gone on exit).
        self._side_history: dict[str, list[tuple[str, str]]] = {}
        # Live streaming (per turn): the TurnStream translator, the monotonic start
        # of the current reasoning span (None when none open), and whether any answer
        # text was committed this turn (drives the res.reply reconciliation fallback).
        self._stream: "TurnStream | None" = None
        self._reasoning_t0: "float | None" = None
        self._answer_committed: bool = False
        # Stop support: a model turn is in flight (_turn_active). A graph-loop turn
        # also has a per-turn done signal (`_turn_done`/`_turn_result`, see
        # _run_stoppable) so Ctrl+S / /stop can release the UI at once and the turn
        # end can still wait for the graph task to really finish (F58).
        self._turn_active = False
        self._turn_done: "asyncio.Event | None" = None
        self._turn_result: "_TurnResultFuture | None" = None
        # True while a turn's shared finally waits for the real end and settles the
        # queue: a /stop then must not cancel the worker (it would drop the settle).
        self._settling = False
        self._turn_cancel: "Callable[[], None] | None" = None
        # F58: /stop already cancelled this turn and the turn end is waiting for the
        # graph task to unwind. A second /stop only reports it, never cancels the
        # worker mid-finally (that would drop the settle and the deferred drain).
        self._stopping = False
        # The approval modal currently awaiting the human (None when none is open).
        # push_screen_wait shields the modal from the turn's cancellation, so a
        # stopped/errored turn would otherwise leave it orphaned on the screen stack —
        # and an orphaned ModalScreen disables EVERY nav/scroll binding (check_action).
        # _drive's finally pops whatever is tracked here on any turn end.
        self._approval_modal: "QueueModal | None" = None
        self._resume_ready = asyncio.Event()
        self._resume_ready.set()
        # F45: the TUI is the session queue's one consumer. The worker below is the only
        # place a modal opens; `_opening` keeps a second notification from starting another.
        self._opening = False
        self._direct: set[int] = set()  # id() of requests raised in direct reply to a key press
        self._modal_clock: Callable[[], float] = time.monotonic
        self._queue_off: list[Callable[[], None]] = []
        self._queue_attached: "ApprovalQueue | None" = None
        # F26: a provided runner ⇒ already built (tests / back-compat). None ⇒ BOOT
        # mode — the shell paints and accepts input while the engine builds on a
        # background thread; the built runner arrives via attach_runner(). Input typed
        # before then is queued and replayed, in order, once the engine is ready.
        # F58: one session queue holds everything a turn boundary can run — the lines
        # the user typed, the prepared monitor wakes (D101), the prepared subagent
        # auto-re-invokes and steers. Built here with the default cap: boot mode has no
        # runner or profile yet, and attach_runner() then reads the agent's cap.
        self._queue = SessionQueue()
        # F58 Task 8: the agent's ``queue_policy.yaml deliver_when``, read with the
        # cap below. ``turn_end`` (the default) is today's behaviour; ``all_idle``
        # holds a line typed DURING a turn until the background subagents finish.
        self._deliver_when: str = "turn_end"
        # F58 Task 7: the panel above the input follows the queue. Every
        # ``on_change`` caller runs on the UI thread (``take``/``drop`` fire
        # none), so the refresh is direct; it hides itself when the queue empties.
        self._queue_panel_off = self._queue.on_change(self._refresh_queue_panel)
        # @ path picker: lazy index + single-flight background rebuild.
        self._path_index: "PathIndex | None" = None
        self._path_rebuild_running = False
        # Phase 2 (background subagents): completion events that arrived mid-turn,
        # drained at the turn boundary (a display event, not a queued turn input).
        self._pending_subagent_events: list = []
        # D56 (plugin monitors): the lines that arrived while a turn runs, written
        # to the transcript at the turn boundary (a display event, not a queued turn
        # input). The buffer is bounded, and the lines that did not fit are counted.
        self._pending_monitor_lines: list[str] = []
        self._monitor_lines_dropped: int = 0
        # D101 (the opt-in monitor wake): the labels whose monitor output
        # arrived and may start a turn, the last wake per label (the rate
        # limit) and the timer that waits for the limit to pass.
        self._monitor_wake_due: set[str] = set()
        self._monitor_wake_last: dict[str, float] = {}
        self._monitor_wake_timers: dict[str, Timer] = {}
        # The wake turns of the current window (the cap that stops a wake loop:
        # a monitor whose output the model's own turn keeps re-triggering must
        # not wake the session forever).
        self._monitor_wake_turns: list[float] = []
        # A turn is SCHEDULED or running. The turn worker is exclusive, so a
        # second one would cancel the first: every turn start goes through
        # this flag, and the wake waits behind it (a typed line always wins).
        self._scheduled_worker: "Worker | None" = None
        self._turn_scheduled_flag = False
        self._resume_later = False  # a cut-off turn that waits for its provider's login
        self._build_ready: bool = runner is not None
        # Fires the one-time MCP settle summary on the mcp_done False→True edge.
        # Init True so the boot-phase tick (which posts mcp_done: True) isn't an edge.
        self._prev_mcp_done: bool = True
        # P2 (instant popups): a mutating popup action committed WHILE a turn is
        # running (thread/user switch, settings rebind, voice install-and-enable)
        # is deferred here instead of touching the runner immediately — a running
        # turn may be iterating tool/graph state the mutation would otherwise race.
        # (done-notice, coroutine FACTORY) — the factory is created only when the
        # action actually runs (see _defer_or_run / _drain_deferred_actions).
        self._deferred_actions: "list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]]" = []
        # The graph (turns, agent/model switches) runs on a DEDICATED background
        # event loop so its blocking work — guardrail/embedding model inference, MCP
        # respawn — never freezes the UI loop. None ⇒ run inline on the UI loop
        # (tests / degraded mode). Set by the launcher in ziro_cli/main.py.
        self._graph_loop = graph_loop
        self._ui_loop: "asyncio.AbstractEventLoop | None" = None  # captured on_mount (the Textual event loop)
        # The same command surface the REPL ships, used for /-suggestions + /help.
        # Registering pulls the (torch-loading) builtins import, so in boot mode it is
        # deferred to attach_runner(); a provided runner registers now.
        self.commands: "CommandRegistry | None" = None
        if runner is not None:
            self._register_commands()
            # F58: a runner handed to the constructor (the production ``run_tui``
            # path) never goes through attach_runner, so the agent's own message cap
            # is read here instead (boot mode reads it on the attach).
            self._apply_queue_cap(runner)
        # F11 voice (push-to-talk via Ctrl+R) — built lazily on /voice on.
        self._voice_session: "VoiceSession | None" = None
        self._voice_on = False
        self._recorder: "Recorder | None" = None       # non-blocking mic recorder (built lazily)
        self._record_timer: "Timer | None" = None   # max-seconds auto-stop safety
        self._startup_timer: "Timer | None" = None  # F25: background-warm indicator poll

    @staticmethod
    def _agent_arg_choices() -> list[tuple[str, str]]:
        """(display name, id) per selectable agent for the ``/agent`` type-ahead.

        Scoped to the ACTIVE FLAVOUR's members so the suggestions match the
        AgentPickerScreen (an out-of-flavour agent is never suggested). Read
        DYNAMICALLY (not cached at construction) so it reflects the flavour the
        session actually built under — and follows a live ``/flavour`` switch.
        The dropdown shows the meta.yaml name but inserts the stable id (which
        ``/agent`` + ``--agent`` also accept by name)."""
        from ziro.core.agent_profiles import list_agent_profiles
        from ziro.core.flavour_runtime import active_flavour

        man = active_flavour()
        name = man.name if man is not None else None
        try:
            return [(p.name, p.agent_id) for p in list_agent_profiles(flavour=name)]
        except Exception:  # noqa: BLE001
            return []

    def _register_commands(self) -> None:
        """Build the slash-command registry. Imported lazily because builtins pulls in
        the graph stack (torch); see attach_runner / the boot-mode deferral."""
        from ziro_cli.commands.builtins import register_builtins
        from ziro_cli.commands.registry import CommandRegistry

        self.commands = CommandRegistry()
        register_builtins(self.commands)
        # F33.3: enabled plugins' commands/*.md → prompt-macro slash-commands.
        from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

        register_plugin_prompt_commands(self.commands)

    def _apply_queue_cap(self, runner: "TurnRunner") -> None:
        """F58: the agent's own message cap, read the way the REPL's buffer reads it.

        Boot mode has no runner or profile, so the queue starts on the default; the
        attach (or the constructor, when the runner arrives there) is the one place a
        built engine arrives. The same read takes ``deliver_when`` (Task 8). A failed
        read (a fake or degraded runner with no queue config) keeps the defaults
        rather than blocking the attach, and says so in the file log so a surprising
        cap has a trace."""
        from loguru import logger

        try:
            from ziro.core.resources import job_setting

            config = runner.profile.load_queue_config()
            self._queue.max_messages = int(job_setting(config, "inflight_max_depth"))
            self._deliver_when = str(getattr(config, "deliver_when", "turn_end"))
        except Exception as exc:  # noqa: BLE001 - a config read never blocks the attach
            self._queue.max_messages = 16
            self._deliver_when = "turn_end"
            logger.warning("the agent's queue cap could not be read (using 16): {}", exc)

    def _refresh_queue_panel(self) -> None:
        """F58 Task 7: repaint the queue panel from the session queue.

        Runs on the UI thread (every ``SessionQueue.on_change`` caller does), so
        it touches the widget directly. Before the panel is mounted (boot mode)
        and after the shell is gone there is nothing to paint, and the panel reads
        the queue itself when it mounts. Task 8: the panel also gets the hold
        state, so it can say why a typed line is waiting."""
        try:
            panel = self.query_one(QueuePanel)
            panel.set_hold(self._hold_messages(), self._running_subagents())
            panel.refresh_queue()
        except Exception:  # noqa: BLE001 - no DOM yet, or a shutting-down shell
            pass

    def attach_runner(self, runner: "TurnRunner") -> None:
        """F26: hand the built engine to the booted shell (called via
        ``call_from_thread`` from the background build). Registers commands, marks the
        build ready, fills in the footer, refreshes the suggestion list, and replays
        any input queued while booting — in order.

        A3: also replay the (possibly resumed — launch-flow resume or --thread)
        thread's checkpointed history into the transcript, in a separate worker
        group so it never blocks the attach itself. An empty/new thread's replay
        is a no-op (nothing is written)."""
        self.runner = runner
        self._attach_queue()
        self._apply_queue_cap(runner)
        if hasattr(runner, "resume_pending") and self._resume_ready.is_set():
            self._resume_ready.clear()
            self.run_worker(self._resume_pending(runner), group="startup", exclusive=False)
        self._path_index = None  # @ picker: rebuild under this runner's fs policy
        # Phase 2: receive background-subagent completions. The detached run's
        # done-callback runs on THIS event loop, so a direct post_message is
        # correct (and thread-safe); no call_from_thread needed.
        def _subagent_done(rid: str, aid: str, st: str) -> None:
            self.post_message(SubagentDone(run_id=rid, agent_id=aid, status=st))

        runner._subagent_done_sink = _subagent_done
        # D56: the plugin monitors' lines come to the UI through the manager's
        # display sink, which only POSTS a message (thread-safe): the reader
        # task runs on the graph loop and never touches a widget.
        self._wire_monitor_sink()
        if self.commands is None:
            self._register_commands()
        assert self.commands is not None  # _register_commands set it
        self._build_ready = True
        try:
            self._refresh_footer()
            self.query_one(CommandSuggestions).set_commands(self.commands.all())
        except Exception:  # noqa: BLE001 — widgets may not be mounted yet
            pass
        self._drain_pending()
        self.run_worker(self._replay_history(), group="history-replay")
        self._refresh_plugin_sidebar()
        # D55/D91: a launch theme that could not resolve before the plugin
        # registry existed (a <plugin>:<slug> theme) is applied now that the
        # engine build has built the registry. A theme that is gone for good
        # (its plugin was removed or its theme was refused) falls back to the
        # default with a note, so the user is never left wondering.
        name = self._initial_theme
        if name:
            from ziro_cli.tui.theme import active

            if active().name != name:
                if apply_theme(self, name):
                    self.post_message(ThemeChanged(theme=name))
                else:
                    self.notify(
                        f'Theme "{name}" is not available; using "{active().name}".',
                        timeout=15,
                        markup=False,
                    )
        # Best-effort "newer version on PyPI" check — only on a real engine attach
        # (never bare-mount tests, snapshots, or the demo's constructor runner), off
        # the paint path, fail-silent.
        self.run_worker(self._check_for_update(), group="update-check")
        self.run_worker(self._plugin_startup_notices(), group="plugin-startup")
        self.run_worker(self._plaintext_key_notice(), group="secret-notice")
        self.run_worker(self._key_notices(), group="key-notice")

    def _reapply_theme(self) -> None:
        """Re-apply the active palette after a plugin reload (D91).

        A plugin theme's palette object is replaced when the registry is
        rebuilt, so the colours that are painted are refreshed (the Textual
        theme cache is keyed by the palette's CONTENT, so the new colours
        really land). A theme that is gone leaves the active palette alone."""
        from ziro_cli.tui.theme import active, apply_theme, refresh_active

        before = active()
        palette = refresh_active()
        if palette == before:
            return
        if apply_theme(self, palette):
            self.post_message(ThemeChanged(theme=palette.name))

    async def _plaintext_key_notice(self) -> None:
        """F57: provider keys still in plaintext in the home's .env, with the command that encrypts
        them. Off the UI loop (the keyring probe can be slow). Fail-silent."""
        from ziro_cli.secrets_store import plaintext_key_notice

        try:
            notice = await asyncio.to_thread(plaintext_key_notice)
        except Exception:  # noqa: BLE001 — a notice never breaks the session
            return
        if notice:
            self.notify(notice, severity="warning", timeout=20, markup=False)

    async def _key_notices(self) -> None:
        """F61: once per home and provider, a stored login that is used in place of an exported key."""
        from ziro.core.ui_prefs import mark_key_notices_shown
        from ziro_cli.secrets_store import key_override_notice

        try:
            found = await asyncio.to_thread(key_override_notice)
        except Exception:  # noqa: BLE001 — a notice never breaks the session
            return
        if found:
            self.notify(found[0], severity="warning", timeout=30, markup=False)
            await asyncio.to_thread(mark_key_notices_shown, found[1])
        self._show_fallback_notices()

    def _show_fallback_notices(self) -> None:
        """F61: stored logins that could not be read, so another key is used (kept in memory by the key reads)."""
        from ziro_cli.secrets_store import take_fallback_notices

        for text in take_fallback_notices():
            self.notify(text, severity="warning", timeout=30, markup=False)

    async def _plugin_startup_notices(self) -> None:
        """The marketplace notices of a session start (the extra-marketplace prompt, a plugin
        the policy keeps off), built off the UI loop and shown as toasts. Fail-silent."""
        from ziro.plugins import cc_settings, marketplace

        try:
            lines = await asyncio.to_thread(
                marketplace.session_start_notices, cc_settings.default_project_dir(), interactive=True)
        except Exception:  # noqa: BLE001 — a notice never breaks the session
            return
        for line in lines:
            self.notify(line, timeout=15, markup=False)

    def _advance_flow(self) -> None:
        """F28: present the next launch-flow step as a full-screen Screen; when no
        steps remain, hand the resolved (user, flavour, agent, thread) quartet to
        the launcher (which starts the bg engine build). Each screen's dismiss-callback either
        folds the answer into the FlowState and recurses, or — on the B2 BACK
        sentinel — hands off to ``_flow_back`` instead.

        B2 back-navigation: right before folding a REAL answer in (never on a
        BACK dismissal), the CURRENT (pre-fold) state is snapshotted onto
        ``_flow_history``. That snapshot is exactly the state that led to
        showing the step just answered, so popping it and recomputing
        ``compute_steps`` reproduces that same step — i.e. "go back one step"."""
        from ziro_cli.onboarding.flow import (
            BACK, NEW, Step, apply_flavour_choice, apply_thread_choice, apply_user,
            compute_steps, finalize,
        )

        state = self._flow_state
        if state is None:
            return
        steps = compute_steps(state)
        if not steps:
            self._flow_state = None
            self._flow_history = []  # a completed flow never needs to be re-entered
            user, flavour, agent, thread = finalize(state)
            if self._on_flow_complete is not None:
                self._on_flow_complete(user, flavour, agent, thread)
            return
        step = steps[0]
        if step is Step.WIZARD:
            from ziro_cli.tui.screens.login import ProviderListScreen
            from ziro_cli.tui.screens.wizard import WizardScreen

            def _wizard_done(result: bool | str | None) -> None:
                if result == BACK:
                    self._advance_flow()
                    return
                self._flow_history.append(dataclasses.replace(state))
                state.key_present = True
                state.setup_forced = False
                self._advance_flow()

            def _provider_done(pair: tuple[str, str] | None) -> None:
                if pair:
                    self.push_screen(WizardScreen(pair=pair), _wizard_done)
                else:
                    self.exit()

            self.push_screen(ProviderListScreen(mode="setup"), _provider_done)
            return

        elif step is Step.USER:
            from ziro_cli.tui.screens.pickers import UserPickerScreen

            def _user_done(uid: str | None) -> None:
                if uid == BACK:
                    self._flow_back()
                    return
                self._flow_history.append(dataclasses.replace(state))
                if uid:
                    apply_user(state, uid)
                self._advance_flow()

            self.push_screen(UserPickerScreen(), _user_done)
        elif step is Step.FLAVOUR:
            from ziro_cli.tui.screens.pickers import FlavourPickerScreen

            def _flavour_done(name: str | None) -> None:
                if name == BACK:
                    self._flow_back()
                    return
                self._flow_history.append(dataclasses.replace(state))
                state.flavour_forced = False  # `ziro flavour` satisfied — don't re-ask
                if name:
                    apply_flavour_choice(state, name)
                self._advance_flow()

            self.push_screen(FlavourPickerScreen(), _flavour_done)
        elif step is Step.THREAD:
            from ziro.state.threads_index import threads_for
            from ziro_cli.tui.screens.pickers import ThreadPickerScreen

            def _thread_done(tid: str | None) -> None:
                if tid == BACK:
                    self._flow_back()
                    return
                self._flow_history.append(dataclasses.replace(state))
                # The picker now spells "+ New thread" (and Esc, since this
                # screen keeps esc_starts_new=True) as NEW; apply_thread_choice's
                # contract is None-means-new. Translate at the boundary rather
                # than widening its signature — the launch flow is the only
                # consumer that conflates cancel with new.
                apply_thread_choice(state, None if tid == NEW else tid)
                self._advance_flow()

            async def _launch_delete(tid: str) -> bool:
                # No live engine yet (brief-open purge): open a checkpointer and
                # the store just for this delete, then drop the index entry.
                from ziro.memory.checkpointer import delete_thread
                from ziro.memory.store import get_store

                with contextlib.ExitStack() as stack:
                    try:
                        store = stack.enter_context(get_store())
                    except Exception:  # noqa: BLE001 - no store: still delete, transcripts stay
                        store = None
                    return await delete_thread(tid, store=store)

            self.push_screen(
                ThreadPickerScreen(
                    threads_for(state.user_id or "", state.flavour), on_delete=_launch_delete,
                ),
                _thread_done,
            )
        else:  # Step.AGENT
            from ziro_cli.tui.screens.pickers import AgentPickerScreen

            def _agent_done(aid: str | None) -> None:
                if aid == BACK:
                    self._flow_back()
                    return
                self._flow_history.append(dataclasses.replace(state))
                if aid:
                    state.agent_id = aid
                self._advance_flow()

            self.push_screen(AgentPickerScreen(), _agent_done)

    def _flow_back(self) -> None:
        """B2 Ctrl+B from any launch-flow screen: pop the last snapshot and
        re-present it (steps back one step). Empty history — Ctrl+B on the very
        first presented step — is a silent no-op: nothing to pop, so the SAME
        state (and therefore the same step) is simply re-presented."""
        if self._flow_history:
            self._flow_state = self._flow_history.pop()
        self._advance_flow()

    def boot_failed(self, message: str) -> None:
        """F26: surface a background-build failure in the transcript instead of a blank
        screen or a raw traceback; the shell stays usable (e.g. /quit)."""
        try:
            self.query_one(TranscriptLog).write(
                f"[bold red]startup failed:[/bold red] {message}"
            )
            if self._startup_timer is not None:
                self._startup_timer.stop()
                self._startup_timer = None
        except Exception:  # noqa: BLE001
            pass

    def _model_ids(self) -> list[str]:
        from ziro.llm.capabilities import list_models

        if self.runner is None:
            return []
        return list_models(self.runner.active_provider)

    def compose(self) -> ComposeResult:
        # Argument providers power the context-aware suggestion list (/agent <id>,
        # /model <id>): agents from the codebase, models from the OpenRouter catalog.
        arg_providers = {
            "agent": self._agent_arg_choices,
            "model": self._model_ids,
        }
        yield self.store
        with Horizontal():
            with Vertical(id="main"):
                # Two-stage header. Upper row: ZIRO+version (left) · flavour › agent
                # (right). Lower row: workspace (left) · context badge (right).
                with Vertical(id="header"):
                    with Horizontal(id="header-top"):
                        yield HeaderBrand(id="header-brand")
                        yield HeaderBar(id="header-identity")
                    with Horizontal(id="header-meta"):
                        yield HeaderWorkspace(id="header-ws")
                        yield ContextBadge(id="header-context")
                yield TranscriptLog(id="transcript")
                yield LiveTurn(id="live")          # streaming tail
                # Above the chatbox: suggestions (when typing '/') and the loader.
                yield CommandSuggestions(
                    self.commands.all() if self.commands else [],
                    arg_providers, paths_provider=self._project_paths, id="suggestions",
                )
                yield WorkingIndicator(id="working")
                # F58 Task 7: the waiting queue, hidden while it is empty.
                yield QueuePanel(self._queue, id="queue-panel")
                yield ChatInput(
                    placeholder="Message. Enter to send, Shift+Enter for newline "
                                "(/ for commands, ↑↓ to pick, Tab to complete, "
                                "PgUp/PgDn to scroll)…",
                    id="prompt",
                )
            with Vertical(id="side"):
                with VerticalScroll(id="side-scroll"):
                    yield SidePane(id="side-content")
        yield StatusFooter(id="footer")

    def on_mount(self) -> None:
        self._ui_loop = asyncio.get_event_loop()
        self._attach_queue()
        if self.runner is not None and hasattr(self.runner, "resume_pending") and self._resume_ready.is_set():
            self._resume_ready.clear()
            self.run_worker(self._resume_pending(self.runner), group="startup", exclusive=False)
        # named ⇒ that palette; None ⇒ current active (ziro default). Safe on failure.
        apply_theme(self, self._initial_theme)
        self._refresh_footer()
        # Initial side-pane paint. NOT a dead poke: the store watchers are init=False
        # and nothing posts StateChanged at startup, so this is the one render that
        # gives the idle pane its "(none)" baseline. A StateChanged([], []) here would
        # no-op (values already equal the store defaults → reactive doesn't fire),
        # leaving the pane blank. The store path takes over once a turn streams state.
        self.query_one(SidePane).update_state([], [], [])
        # Task 6: hidden by default every launch — session-only, no persistence.
        self.query_one("#side").display = False
        self.query_one(ChatInput).focus()
        # F25: poll background-warm progress (embedding model + MCP connect) and show
        # an honest indicator in the footer until both settle, then stop polling.
        self._startup_timer = self.set_interval(0.4, self._tick_startup)
        # Wire reactive store → widget subscriptions.
        for w in (
            self.query_one(SidePane),
            self.query_one(StatusFooter),
            self.query_one(HeaderBar),
            self.query_one(HeaderWorkspace),
            self.query_one(ContextBadge),
            self.query_one(WorkingIndicator),
        ):
            w._bind_store(self.store)
        from ziro.core.paths import resolve_workspace_root
        self.query_one(HeaderWorkspace).set_path(str(resolve_workspace_root()))
        # F28: run the launch flow (wizard/pickers) before the engine build starts.
        if self._flow_state is not None:
            self._advance_flow()

    def on_unmount(self) -> None:
        """The shell is gone: the monitor manager must not keep posting to it.

        The lines of a monitor that outlives the UI fall back into the
        engine's display buffer (they are dropped with the session)."""
        try:
            from ziro.plugins.monitors import get_monitor_manager

            get_monitor_manager().set_display_sink(None)
        except Exception:  # noqa: BLE001 - a teardown never raises
            pass
        # D101: the wake timers must not fire into a dead shell.
        for timer in self._monitor_wake_timers.values():
            try:
                timer.stop()
            except Exception:  # noqa: BLE001 - a teardown never raises
                pass
        self._monitor_wake_timers.clear()
        self._queue_attached = None  # later queue notifications are inert
        for off in self._queue_off:
            off()
        self._queue_off.clear()
        self._queue_panel_off()

    # ---- reactive store message handlers ----

    def on_session_switched(self, msg: SessionSwitched) -> None:
        self.store.agent_name = msg.agent_name
        self.store.agent_id = msg.agent_id
        self.store.flavour = msg.flavour
        self.store.model = msg.model
        self.store.provider = msg.provider
        # Task 8: a switch/resume may load a different agent's modes (or land on a
        # thread whose stored mode differs) — re-resolve the badge on every
        # SessionSwitched (posted by _refresh_footer), same as every other field
        # here reads fresh off the runner rather than off the message.
        self.store.mode = getattr(self.runner, "mode", "normal")
        self.store.mode_badge, self.store.mode_color = self._mode_badge_color()
        self.store.thread = msg.thread
        self.store.effort = msg.effort

    def on_busy_changed(self, msg: BusyChanged) -> None:
        self.store.busy = msg.busy
        self.store.turn_active = msg.turn_active

    def on_startup_ticked(self, msg: StartupTicked) -> None:
        self.store.startup = msg.status
        self.store.build_ready = bool(msg.status.get("build_ready"))
        done = bool(msg.status.get("mcp_done"))
        if done and not self._prev_mcp_done and msg.status.get("mcp_total"):
            self._maybe_post_mcp_summary()
        self._prev_mcp_done = done

    def _maybe_post_mcp_summary(self) -> None:
        """Failure-only: when the initial MCP connect settles, write one dim summary
        line IFF ≥1 server errored (naming up to 3 with their reason). A clean
        all-connected run stays silent — the indicator just clears."""
        if self.runner is None:
            return
        mgr = getattr(self.runner, "mcp_manager", None)
        if mgr is None:
            return
        try:
            st = mgr.status()
        except Exception:  # noqa: BLE001 — a summary must never wedge the UI
            return
        failed = [s for s in st.values() if s.state == "error"]
        if not failed:
            return
        total = len(st)
        connected = sum(1 for s in st.values() if s.state == "connected")
        named = ", ".join(f"{s.name}: {s.last_error}" for s in failed[:3])
        more = f" (+{len(failed) - 3} more)" if len(failed) > 3 else ""
        try:
            self.query_one(TranscriptLog).write(
                f"[dim]MCP: {connected}/{total} connected · {len(failed)} failed: "
                f"{named}{more}. Ctrl+O for details.[/dim]"
            )
        except Exception:  # noqa: BLE001
            pass

    def on_state_changed(self, msg: StateChanged) -> None:
        self.store.todos = msg.todos
        self.store.active_tools = msg.active_tools
        # Guard: a mid-turn state tick without usage must not blank the meter;
        # explicit UsageChanged may clear it (used_tokens=None hides the meter).
        if msg.used_tokens is not None:
            self.store.used_tokens = msg.used_tokens

    def on_usage_changed(self, msg: UsageChanged) -> None:
        self.store.used_tokens = msg.used_tokens

    def on_mode_changed(self, msg: ModeChanged) -> None:
        self.store.mode = msg.mode
        self.store.mode_badge, self.store.mode_color = self._mode_badge_color()

    def on_theme_changed(self, msg: ThemeChanged) -> None:
        self.store.theme = msg.theme

    def on_plugins_changed(self, msg: PluginsChanged) -> None:
        self.store.active_plugins = msg.active_plugins

    def on_lsp_changed(self, msg: LspChanged) -> None:
        self.store.lsp_servers = msg.servers

    def on_subagent_done(self, msg: SubagentDone) -> None:
        """A background subagent finished (Phase 2). Delivered immediately when
        idle; queued to the turn boundary when a turn is running so it never
        barges into the exclusive turn worker (mirrors the session queue)."""
        if self._busy:
            self._pending_subagent_events.append(msg)
            return
        self._handle_subagent_done(msg)

    def _handle_subagent_done(self, msg: "SubagentDone") -> None:
        """Surface a finished background subagent, gated by subagent_policy:
        notify_on_completion off ⇒ silent (poll-only); on ⇒ write a transcript
        notice; auto_reinvoke ⇒ also inject an event-driven turn so the model
        acts on it now (Claude-Code parity) instead of on the user's next turn.

        F58 Task 8: the drain runs FIRST, before the notice and before the
        ``notify_on_completion`` early return. A child finishing is what releases
        the lines ``deliver_when: all_idle`` holds, so that must not depend on a
        setting about notices. It is guarded on the session queue so a host that
        only renders the notice (a lean test double, or an embedder with no
        queue) is untouched."""
        if getattr(self, "_queue", None) is not None:
            self._drain_pending()
            self._refresh_queue_panel()
        if self.runner is None:
            return
        try:
            policy = self.runner.profile.load_subagent_policy()
        except Exception:  # noqa: BLE001 — never let a policy read crash the UI
            return
        if not getattr(policy, "notify_on_completion", True):
            return  # poll-only: the model already holds the handle in its history
        from ziro.runtime.runner import subagent_done_notice

        notice = subagent_done_notice(msg.run_id, msg.agent_id, msg.status)
        from ziro.plugins.text import printable_ascii

        shown = markup_escape(printable_ascii(notice))  # the agent id is plugin-controlled
        try:
            color = getattr(self.runner.profile.subagent_library.profile(msg.agent_id), "color", None)
        except Exception:  # noqa: BLE001 a colour lookup never blocks the notice
            color = None
        badge = subagent_badge(color)
        line = f"[dim]⤷ [/dim]{badge}[dim]{shown}[/dim]" if badge else f"[dim]⤷ {shown}[/dim]"
        try:
            self.query_one(TranscriptLog).write(line)
        except Exception:  # noqa: BLE001 — transcript not mounted
            pass
        # ponytail: notice-only parks nothing into model context — the spawn
        # handle already lives in the thread history, so the model can poll on
        # its own next turn. auto_reinvoke is the "make it act NOW" upgrade.
        if getattr(policy, "auto_reinvoke", False):
            human, _ = self.runner.make_human(notice, attach=None)
            self._queue_reinvoke(human)

    def _queue_reinvoke(self, human: "HumanMessage") -> None:
        """Queue the subagent auto-re-invoke behind the lines the user typed.

        The turn worker is EXCLUSIVE: a re-invoke that started a worker of its
        own would cancel the drain worker (and with it the lines the user
        typed). So the re-invoke is prepared into the queue and runs in the
        SAME drain worker, behind the typed lines.
        """
        if self._turn_scheduled or self._queue.has_ready():
            self._queue.put("reinvoke", human)
            self.call_after_refresh(self._drain_pending)
            return
        self._start_turn(human)

    # ---- D56: the plugin monitors' lines ----------------------------------

    def _wire_monitor_sink(self) -> None:
        """D56: route plugin monitor lines here. post_message is thread-safe, so
        the graph-loop reader never touches widgets or stdio."""
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().set_display_sink(self._post_monitor_line)

    def _post_monitor_line(self, line: str) -> None:
        """Post one monitor line to the UI thread (the sink the manager calls).

        The manager's reader runs on the graph loop; posting a message is
        thread-safe, so the line is handled by the UI thread like every other
        message."""
        self.post_message(MonitorOutput(line=line))

    def on_monitor_output(self, msg: MonitorOutput) -> None:
        """Queued while a turn runs (like SubagentDone); written at once when idle.

        The line is third-party text (a plugin's monitor output), so it is
        escaped before it reaches the transcript: it can never inject markup.
        The buffer is bounded, exactly like the engine's display buffer."""
        from ziro.plugins.monitors import MAX_DISPLAY_LINES, line_label

        if len(self._pending_monitor_lines) >= MAX_DISPLAY_LINES:
            # A monitor that floods must not grow the UI's memory: the line is
            # dropped and counted (the count is shown with the next flush).
            self._monitor_lines_dropped += 1
            return
        self._pending_monitor_lines.append(msg.line)
        if not self._busy:
            self._flush_monitor_lines()
        # D101: the opt-in wake. Only a line the engine DELIVERED reaches this
        # handler, so a disabled (or untrusted, or pending-consent) plugin's
        # lines never wake anything.
        if self._monitor_wake_enabled():
            label = line_label(msg.line)
            if label:
                self._monitor_wake_due.add(label)
                self._drain_monitor_wake()

    def _drop_monitor_ui_state(self) -> None:
        """Forget the monitor lines and wakes of the thread that was left.

        The manager drops the unread lines of a cleared or replaced conversation;
        the UI's own copies (the buffered lines, the due wakes, the queued wake
        turns and their timers) would otherwise be written into the NEW thread's
        transcript or wake it."""
        self._pending_monitor_lines.clear()
        self._monitor_lines_dropped = 0
        self._monitor_wake_due.clear()
        self._queue.clear({"wake"})
        for timer in self._monitor_wake_timers.values():
            try:
                timer.stop()
            except Exception:  # noqa: BLE001 - a teardown never raises
                pass
        self._monitor_wake_timers.clear()

    def _flush_monitor_lines(self) -> None:
        """Write the queued monitor lines to the transcript (at most 50 at a time).

        Called at the turn boundary (and at once when the session is idle). The
        lines are escaped and dimmed; the ones that did not fit are counted in
        one trailing note."""
        if self._busy or not self._pending_monitor_lines:
            return
        lines, self._pending_monitor_lines = self._pending_monitor_lines, []
        dropped, self._monitor_lines_dropped = self._monitor_lines_dropped, 0
        try:
            log = self.query_one(TranscriptLog)
            for line in lines[:50]:
                log.write(f"[dim]{markup_escape(line)}[/dim]")
            rest = len(lines) - 50
            if rest > 0 or dropped:
                log.write(f"[dim]({rest + dropped} more monitor lines)[/dim]")
        except Exception:  # noqa: BLE001 - transcript not mounted
            pass

    # ---- D101: the opt-in monitor wake -------------------------------------

    def _monitor_wake_enabled(self) -> bool:
        """Whether a monitor line may start a turn (D101).

        The opt-in is the plugin policy's ``monitor_wake`` (``plugin_config.yaml``),
        so it is OFF unless the session's plugin gate says so. Only the TUI has
        a wake path at all: the REPL never starts a turn by itself."""
        return getattr(getattr(self.runner, "plugin_gate", None), "monitor_wake", False) is True

    def _monitor_wake_content(self) -> bool:
        """Whether the CURRENT thread still holds monitor output the model has not read.

        The wake notice names the "Plugin monitors" section, so it may only
        fire when that section really holds something: after a ``/clear`` the
        lines are dropped, and a line another turn already read is no reason
        to spend a turn on."""
        from ziro.plugins.monitors import get_monitor_manager

        thread_id = getattr(self.runner, "thread_id", None)
        if not thread_id:
            return False
        try:
            return get_monitor_manager().has_pending(str(thread_id))
        except Exception:  # noqa: BLE001 - a broken manager holds the wake back
            return False

    def _monitor_wake_allowed(self, label: str) -> bool:
        """Whether the plugin behind this label may still wake the session.

        Re-checked when the wake fires (not only when the line arrived): the
        plugin may have been disabled, uninstalled or held back for a new
        consent in between."""
        from ziro.plugins.monitors import get_monitor_manager

        thread_id = str(getattr(self.runner, "thread_id", "") or "")
        try:
            return get_monitor_manager().wake_allowed(thread_id, label)
        except Exception:  # noqa: BLE001 - a broken manager holds the wake back
            return False

    def _monitor_wake_window_left(self, now: float, max_turns: int, window_s: float) -> float:
        """How long the window cap still holds the wake back (0 = it may wake).

        At most ``max_turns`` wake turns per ``window_s``: the cap that stops a
        wake loop (a monitor whose output the model's own turn keeps
        re-triggering)."""
        turns = [t for t in self._monitor_wake_turns if now - t < window_s]
        self._monitor_wake_turns = turns
        if len(turns) < max_turns:
            return 0.0
        return max(0.0, window_s - (now - min(turns)))

    def _monitor_wake_delay(self, label: str, now: float) -> float:
        """How long until this label may wake (0 = it may wake now).

        Two limits: the label's own interval (at most one wake per monitor per
        ``WAKE_INTERVAL_S``) and the session's window cap."""
        from ziro.plugins.monitors import WAKE_INTERVAL_S, WAKE_MAX_TURNS, WAKE_WINDOW_S

        wait = 0.0
        last = self._monitor_wake_last.get(label)
        if last is not None:
            wait = max(0.0, WAKE_INTERVAL_S - (now - last))
        cap = self._monitor_wake_window_left(now, WAKE_MAX_TURNS, WAKE_WINDOW_S)
        return max(wait, cap)

    def _arm_monitor_wake_timer(self, label: str, delay: float) -> None:
        """Wait for the limit to pass, then try again (one timer per label)."""
        if label in self._monitor_wake_timers:
            return
        timer = self.set_timer(
            max(0.05, delay), lambda label=label: self._monitor_wake_timer_fired(label)
        )
        self._monitor_wake_timers[label] = timer

    def _monitor_wake_timer_fired(self, label: str) -> None:
        """The limit passed: try to wake again."""
        self._monitor_wake_timers.pop(label, None)
        self._drain_monitor_wake()

    def _drain_monitor_wake(self) -> None:
        """Start ONE turn for the monitors whose output arrived (D101).

        Mirrors ``_drain_subagent_events``: it returns while a turn runs (the
        wake waits for the turn boundary) and it never wakes twice for the same
        label inside the rate limit. Every ready label shares ONE turn, whose
        message NAMES the monitors only: the lines themselves reach the model
        through the ``monitors`` context channel (the fenced plugin data),
        never as the user's message.

        A wake NEVER cancels a user turn: the turn worker is exclusive, so a
        wake that started its own worker would cancel the turn the session had
        already scheduled (and with it the line the user typed). The wake
        therefore waits: it is queued BEHIND the lines the user typed and runs
        in the same drain worker, and it is skipped while a turn is scheduled
        or running."""
        from ziro.graph.state import MONITOR_WAKE
        from ziro.plugins.monitors import wake_notice

        if self.runner is None or not self._monitor_wake_due:
            return
        if not self._monitor_wake_enabled():
            # The opt-in was turned off after the line arrived: the due labels
            # are dropped (the wake reads the opt-in when it would fire).
            self._monitor_wake_due.clear()
            return
        if self._busy:
            return  # a turn runs: the wake waits for the turn boundary
        now = time.monotonic()
        ready: list[str] = []
        for label in sorted(self._monitor_wake_due):
            delay = self._monitor_wake_delay(label, now)
            if delay <= 0:
                ready.append(label)
            else:
                self._arm_monitor_wake_timer(label, delay)
        if not ready:
            return
        # The plugin behind a label must still be allowed to wake the session
        # (trusted, active, no pending consent): the rate limit can hold a
        # wake back for 30 s, and the plugin may have changed since.
        allowed = [label for label in ready if self._monitor_wake_allowed(label)]
        for label in ready:
            if label not in allowed:
                self._monitor_wake_due.discard(label)
        if not allowed:
            return
        try:
            human, _paths = self.runner.make_human(
                wake_notice(allowed), attach=None, parse_refs=False, synthetic_tag=MONITOR_WAKE,
            )
        except Exception:  # noqa: BLE001 - a broken wake must never crash the UI
            from loguru import logger

            logger.warning("the plugin monitor wake could not be built", exc_info=True)
            return
        for label in allowed:
            self._monitor_wake_last[label] = now
            self._monitor_wake_due.discard(label)
        if self._turn_scheduled or self._queue.has_ready():
            # A turn is scheduled or the user has a line queued: the wake waits
            # BEHIND them (a typed line always wins). It runs in the same drain
            # worker, after the queued lines.
            self._queue.put("wake", human)
            self.call_after_refresh(self._drain_pending)
            return
        self._start_wake_turn(human)

    def _start_wake_turn(self, human: "HumanMessage") -> None:
        """Start the prepared wake turn (it may still have been overtaken)."""
        if not self._wake_may_fire():
            return
        self._monitor_wake_turns.append(time.monotonic())  # counts against the window only now
        self._write_wake_notice(human)
        self._start_turn(human)

    async def _run_wake_turn(self, human: "HumanMessage") -> None:
        """Run the prepared wake turn inside the drain worker (behind the lines
        the user typed)."""
        if not self._wake_may_fire():
            return
        self._monitor_wake_turns.append(time.monotonic())  # counts against the window only now
        self._write_wake_notice(human)
        await self._drive(human)

    def _wake_may_fire(self) -> bool:
        """Whether a prepared wake may still start.

        Re-checked at the moment the turn would start: the opt-in may have
        been turned off, and the monitor content the notice names may have
        been read (or dropped) by another turn in the meantime."""
        if self.runner is None:
            return False
        if not self._monitor_wake_enabled():
            return False
        return self._monitor_wake_content()

    def _write_wake_notice(self, human: "HumanMessage") -> None:
        """Show the woken turn in the transcript as a MONITOR-triggered turn.

        The typed path writes the user's line; the wake has no user line, so
        the notice is written dim (like the subagent notice) - otherwise the
        transcript shows an agent reply with no visible trigger."""
        from ziro.graph.state import extract_text

        try:
            log = self.query_one(TranscriptLog)
            log.write(f"[dim]⤷ {markup_escape(extract_text(human.content))}[/dim]")
        except Exception:  # noqa: BLE001 - transcript not mounted
            pass

    def _tick_startup(self) -> None:
        if self.runner is None:
            # F26: boot mode — the engine is still importing/building on the bg thread;
            # show a plain "starting…" until attach_runner() hands us the runner.
            self.post_message(StartupTicked(
                status={"build_ready": False, "mcp_done": True, "mcp_total": 0, "ready": False}
            ))
            return
        try:
            status = self.runner.startup_status()  # cross-thread reads only
        except Exception:  # noqa: BLE001 — never let the indicator crash the UI
            return
        # F26: the moment the graph is compiled, mark ready + replay queued input.
        if status.get("build_ready") and not self._build_ready:
            self._build_ready = True
            self._drain_pending()
        self.post_message(StartupTicked(status=status))
        if status.get("ready") and self._startup_timer is not None:
            self._startup_timer.stop()
            self._startup_timer = None

    async def _check_for_update(self) -> None:
        """Off-loop PyPI update check; on a hit, append ``↑ vX.Y.Z`` to the brand.
        Fail-silent — offline/opt-out/source-checkout all no-op (returns None)."""
        from ziro.core.update_check import check_for_update

        info = await asyncio.to_thread(check_for_update)
        if info is None:
            return
        try:
            self.query_one(HeaderBrand).set_update(info.short_latest)
        except Exception:  # noqa: BLE001 — header unmounted / torn down mid-check
            pass

    # ---- cross-loop plumbing: run graph work on the background loop ----

    async def _submit(self, coro: "Coroutine[Any, Any, T]") -> T:
        """Await a coroutine on the graph loop (or inline if there is none)."""
        if self._graph_loop is None:
            return await coro
        fut = asyncio.run_coroutine_threadsafe(coro, self._graph_loop)
        return await asyncio.wrap_future(fut)

    async def _submit_turn(self, human: "HumanMessage") -> "TurnResult":
        """Run one turn on the graph loop, with renderers/sinks marshalled to the UI."""
        assert self.runner is not None  # only reached via _dispatch_line when build_ready
        if self._graph_loop is None:
            return await self.runner.run_turn(
                human, renderer=self._approve, on_event=self._on_event
            )
        return await self._run_stoppable(
            self.runner.run_turn(human, renderer=self._approve_cross, on_event=self._on_event_cross)
        )

    async def _run_stoppable(self, coro: "Coroutine[Any, Any, T]") -> T:
        """Run a turn coroutine on the graph loop, with a done signal the UI can see.

        F58: the returned value (or its exception) reaches the UI through ``result``,
        and ``done`` fires when the graph task has REALLY finished. ``/stop`` cancels
        ``result``, which releases the caller at once (so ``stopped`` shows without
        waiting for the graph to unwind) and cancels the task through ``_turn_cancel``
        (scheduled on the graph loop, so it always runs after ``_start``). The turn end
        then awaits ``done`` (bounded) before it settles the queue: cancelling
        ``result`` alone says nothing about what the stopped task committed.

        The signal is never resolved from a wrapper coroutine's ``finally``: that does
        not run when ``/stop`` lands before the task's first step. Only the task's own
        done callback resolves it, so a task that never started still fires it.
        """
        assert self._graph_loop is not None
        graph_loop = self._graph_loop
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        result: "asyncio.Future[T]" = loop.create_future()
        holder: dict[str, "asyncio.Task[T] | None"] = {"task": None}
        requested = False

        def _cancel() -> None:
            # Runs on the graph loop, after _start (callbacks are FIFO): a /stop that
            # landed before the task existed still cancels it before its first step.
            task = holder["task"]
            if task is not None:
                task.cancel()

        def _request_cancel() -> None:
            nonlocal requested
            if requested:  # /stop asked already (or the caller was cancelled): ask once
                return
            requested = True
            try:
                graph_loop.call_soon_threadsafe(_cancel)
            except RuntimeError:  # the loop is closed at exit: nothing left to cancel
                pass

        def _start() -> None:
            task = graph_loop.create_task(coro)
            holder["task"] = task
            task.add_done_callback(_finished_elsewhere)

        def _finished_elsewhere(task: "asyncio.Task[T]") -> None:
            try:
                loop.call_soon_threadsafe(_finish, task)  # the UI loop may be closed at exit
            except RuntimeError:
                pass

        def _finish(task: "asyncio.Task[T]") -> None:
            if not result.done():
                if task.cancelled():
                    result.cancel()
                elif (exc := task.exception()) is not None:
                    result.set_exception(exc)
                else:
                    result.set_result(task.result())
            done.set()

        self._turn_done = done
        self._turn_result = result
        self._turn_cancel = _request_cancel
        try:
            try:
                graph_loop.call_soon_threadsafe(_start)
            except RuntimeError:  # the graph loop is closed: no task, no wait
                coro.close()
                done.set()
                raise
            return await result
        finally:
            if result.cancelled():
                # The caller itself was cancelled (a worker teardown, a replaced turn):
                # nothing else would stop the graph task. A /stop already asked.
                _request_cancel()

    # ---- F58: one steer handle per turn, settled at every turn end ----

    def _begin_steer_turn(self) -> TurnSteers:
        """A fresh steer handle for the turn about to start, on the UI thread.

        The runner stamps it into the run config, so the graph's ``agent_node`` takes
        this turn's steers through it and no other turn's. A turn that ends for any
        reason settles the same handle (``_end_steer_turn``)."""
        handle = self._queue.begin_turn()
        if self.runner is not None:
            self.runner.steer_source = handle
        self._stopping = False
        self._turn_done = None
        self._turn_result = None
        self._turn_cancel = None
        return handle

    async def _end_steer_turn(self, handle: TurnSteers) -> None:
        """Settle a turn's handle: wait for the real end, then keep what was delivered.

        The wait is bounded so a tool that swallows cancellation cannot stall the
        drain or a deferred switch. The handle is CLOSED before any token is read, so
        a node that outlives ``/stop`` cannot take a steer after this point. The settle
        is unconditional (a nested ``finally``), so a failed read never leaves the
        handle open with its steers stuck in flight, and a cancelled wait still closes
        the handle before it goes."""
        tokens: set[str] = set()
        self._settling = True
        try:
            try:
                resolved = await self._await_turn_signal()
            finally:
                self._queue.close_turn(handle)  # no steer is taken after this point, even on a cancel
            tokens = await self._delivered_tokens(resolved)
        finally:
            self._settling = False
            self._queue.settle(handle, tokens)

    async def _await_turn_signal(self) -> bool:
        """Whether the turn's graph task finished inside the bound.

        With no signal the turn ran inline on this loop (or never started one), so by
        the time the caller settles it has already returned."""
        done = self._turn_done
        if done is None:
            return True
        try:
            await asyncio.wait_for(done.wait(), STOP_WAIT_S)
        except asyncio.TimeoutError:
            return False
        return True

    async def _delivered_tokens(self, resolved: bool) -> set[str]:
        """The steer tokens the turn's state says were delivered.

        ``last_delivered_tokens`` is the runner's own read, taken after its graph task
        unwound, so it is the answer whenever the task ended. After a timed-out wait
        the task may still be running, so the state is read once more (bounded); only
        a step that commits after that read can duplicate one steer, which is accepted
        and logged. A failed read means nothing is known to be delivered: the steer
        goes back to the queue (one duplicate at worst) instead of being lost."""
        runner = self.runner
        if runner is None:
            return set()
        if resolved:
            # The runner's own read, taken after its graph task unwound. A degraded
            # or config-only runner may not carry it: no token is then known.
            return set(getattr(runner, "last_delivered_tokens", ()) or ())
        try:
            read = self._submit(runner.read_delivered_tokens())
            tokens = set(await asyncio.wait_for(read, TOKEN_READ_S))
        except Exception as exc:  # noqa: BLE001 - a token read must never break a turn end
            from loguru import logger

            logger.warning(
                "the delivered steer tokens could not be read after a stop; "
                "an undelivered steer may run twice: {}", exc
            )
            return set()
        from loguru import logger

        logger.info(
            "stop wait timed out after {}s; settling with {} delivered steer token(s) read "
            "late; a step that commits after this read may send one steer twice",
            STOP_WAIT_S, len(tokens),
        )
        return tokens

    def _clear_turn_signal(self) -> None:
        """The turn is over: drop its signal and its stopping flag (never a callback).

        A done callback of an older turn must not clear a newer turn's flag, so only
        this turn-end path touches it."""
        self._stopping = False
        self._turn_done = None
        self._turn_result = None
        self._turn_cancel = None

    async def _begin_turn_cross(self) -> None:
        """``on_continue`` of a resumed turn, awaited on the graph loop: start the UI's turn state."""
        assert self._ui_loop is not None
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._begin_turn(), self._ui_loop))

    async def _resume_pending(self, runner: "TurnRunner") -> None:
        """Resume prompt is queued only after the UI subscribed to the approval queue.

        A continued turn renders like a typed one: busy from the moment the user chooses to
        continue, streamed events, the final reply, and Ctrl+S / /stop."""
        if problem := await self._waits():  # offered once the provider is connected, not before
            self._say_waiting(problem)
            self._resume_later = True
            self._resume_ready.set()
            return
        handle = self._begin_steer_turn()
        coro = runner.resume_pending(
            self._approve_cross, on_event=self._on_event_cross, on_continue=self._begin_turn_cross
        )
        try:
            res = await (coro if self._graph_loop is None else self._run_stoppable(coro))
            if res is not None:
                self._finalize_turn(res, shown=await runner.display_reply(res))
        except asyncio.CancelledError:
            if self._turn_active:
                self._report_stopped()
                runner.reset_langfuse()
        except Exception as exc:  # surface, never wedge the UI
            self._report_turn_error(exc)
        finally:
            try:
                await self._end_steer_turn(handle)
            finally:
                self._clear_turn_signal()
                if self._turn_active:
                    self._end_turn()
                    # Lines typed while the continued turn ran, replayed as after a typed turn.
                    if self._build_ready and self._queue.has_ready():
                        self.call_after_refresh(self._drain_pending)
                self._resume_ready.set()

    def _on_event_cross(self, ev: dict) -> None:
        """Stream sink fired on the graph thread → marshal onto the UI loop
        WITHOUT blocking the graph thread.

        ``call_from_thread`` blocks the caller until the UI thread has processed
        the event. Under output backpressure — Textual's writer thread has a
        bounded queue that fills during heavy streaming (LaTeX/plan bodies, rapid
        tokens), stalling the UI thread in ``queue.put`` — the blocked graph
        thread then deadlocks with the stalled UI thread → total TUI freeze, and
        any queued ``ModeChanged`` (the mode badge) never renders. Streaming
        updates are fire-and-forget (``on_event`` returns nothing), so schedule
        them non-blocking and order-preserving instead. A late event after the
        turn ends is dropped by ``_on_event`` itself (``self._stream is None``)."""
        loop = self._ui_loop
        if loop is None:  # pre-mount / shutting down — nothing to marshal onto
            return
        try:
            loop.call_soon_threadsafe(self._on_event, ev)
        except RuntimeError:  # loop closed during shutdown — drop the late event
            pass

    async def _approve_cross(self, req: InterruptRequest) -> InterruptResponse:
        """Interrupt renderer invoked on the graph loop → run the modal on the UI loop."""
        assert self._ui_loop is not None  # captured in on_mount before any turn runs
        fut = asyncio.run_coroutine_threadsafe(self._approve(req), self._ui_loop)
        return await asyncio.wrap_future(fut)

    def _thread_display(self, thread_id: str) -> str:
        """F28 N1: the generated thread title if one exists, else an id suffix.

        Config-free (function-local ``load_index``) and never raises — a
        missing/corrupt index just falls back to the id suffix."""
        try:
            from ziro.state.threads_index import load_index

            title = load_index().get(thread_id, {}).get("title")
            if title:
                return title
        except Exception:  # noqa: BLE001 — never let footer display wedge the UI
            pass
        return f"…{thread_id[-8:]}"

    def _set_terminal_title(self) -> None:
        """Set the app title and the OS terminal tab/window title.

        Textual does NOT write the terminal title itself (``App.title`` only feeds
        the ``Header`` widget), so we emit OSC 0 through the driver ourselves.
        Shows ``ziro`` before a thread title exists, else ``ziro: <thread title>``."""
        self.sub_title = "ziro"
        title = "ziro"
        runner = getattr(self, "runner", None)
        if runner is not None:
            try:
                from ziro.state.threads_index import load_index
                meta = load_index().get(runner.thread_id, {})
                title = (meta.get("title") or "").strip() or "ziro"
            except Exception:  # noqa: BLE001 — never let title lookup wedge the UI
                title = "ziro"
        self.title = title
        term_title = "ziro" if title == "ziro" else f"ziro: {title}"
        driver = getattr(self, "_driver", None)
        if driver is not None:
            try:  # OSC 0 sets both the icon name and window/tab title
                driver.write(f"\x1b]0;{term_title}\x07")
                driver.flush()
            except Exception:  # noqa: BLE001 — never let a title write wedge the UI
                pass

    def _mode_badge_color(self) -> tuple[str, str | None]:
        """Resolve the footer badge text + theme-slot color from the runner's
        ACTIVE mode spec (``runner.modes_config.by_name(runner.mode)``).

        Empty text / ``None`` color ⇒ ``StatusFooter`` hides the badge entirely —
        that is the case for a mode-free agent (no ``modes_config``/no runner), an
        unresolved mode name, or a spec with ``badge_color: None`` (a plain
        passthrough mode should look exactly like an agent with no modes at all)."""
        if self.runner is None:
            return "", None
        modes_config = getattr(self.runner, "modes_config", None)
        if modes_config is None:
            return "", None
        spec = modes_config.by_name(getattr(self.runner, "mode", ""))
        if spec is None or spec.badge_color is None:
            return "", None
        return spec.badge(), _MODE_BADGE_COLOR_SLOTS.get(spec.badge_color)

    def _refresh_footer(self) -> None:
        if self.runner is None:  # F26: boot mode — no session yet, show placeholders
            self.post_message(SessionSwitched(
                agent_name="-", agent_id="-", model="starting…",
                thread="-", effort="default", flavour="", provider=""))
            self._set_terminal_title()  # plain "ziro" from the first paint
            return
        # Display the meta.yaml name (the source of truth); fall back to the id for
        # degraded/fake profiles that carry no name.
        agent = getattr(self.runner.profile, "name", None) or self.runner.profile.agent_id
        self.post_message(SessionSwitched(
            agent_name=agent, agent_id=self.runner.profile.agent_id,
            model=self.runner.active_model or "env default",
            thread=self._thread_display(self.runner.thread_id),
            effort=self.runner.reasoning_effort or "default",
            flavour=getattr(self.runner, "flavour", None) or "",
            provider=self.runner.active_provider or ""))
        # F16: re-bind the meter's denominator to the (possibly new) model + config so
        # the budget tracks the live session. Defensive: a minimal/fake profile may
        # omit load_compaction_config — skip configuring rather than crash the UI.
        cfg_loader = getattr(self.runner.profile, "load_compaction_config", None)
        if cfg_loader is not None:
            try:
                self.query_one(ContextBadge).configure(
                    model=self.runner.active_model, cfg=cfg_loader(),
                    provider=self.runner.active_provider)
            except Exception:  # noqa: BLE001 — never let meter setup wedge the UI
                pass
        self._set_terminal_title()

    async def _refresh_usage(self) -> None:
        """Repaint footer tokens + context meter from the CURRENT thread's state.

        Stream events only fire during a turn, so a /thread, /agent, or /model switch
        would otherwise leave both showing the previous thread's count. We read the
        new thread's checkpointed messages and re-derive the numerator (same
        ``read_total_tokens`` path the live stream uses). Fail-open: any error just
        leaves the gauge hidden rather than wedging the switch."""
        if self.runner is None:  # F26: boot mode — no session/usage yet
            return
        try:
            msgs = await self._submit(self.runner.get_state_messages())
        except Exception:  # noqa: BLE001 — a fresh/unknown thread has no state yet
            msgs = []
        self.post_message(UsageChanged(used_tokens=read_total_tokens({"messages": msgs})))

    async def _replay_history(self) -> None:
        """A3: replay a resumed thread's checkpointed messages into the transcript.

        Nothing painted the history of a thread you resumed (launch-flow resume,
        --thread, or the in-chat /thread and /threads pickers) — a resumed thread
        looked exactly like a brand-new, empty one. Reuses the SAME rendering
        ``add_user``/``add_agent`` already give a live turn (see ``TranscriptLog``
        in ``ziro_cli/tui/widgets.py`` and ``_drive`` above) — no new rendering path.
        Skips system messages, empty (tool-call-only) AIMessages and tool results
        other than a script's (F60: its calls are nowhere else). Caps at
        the most recent 100 messages. A no-op on an empty/new thread (writes
        nothing) and fail-open on any read error (never wedges the caller)."""
        if self.runner is None:  # F26: boot mode — no session yet
            return
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        from ziro.graph.state import extract_text, is_steer, is_synthetic_human
        from ziro.graph.steer import strip_steer_note
        from ziro.io.media import is_media_block

        try:
            msgs = await self._submit(self.runner.get_state_messages())
        except Exception:  # noqa: BLE001 — a fresh/unknown thread has no state yet
            return
        if not msgs:
            return
        total = len(msgs)
        capped = msgs[-100:]
        log = self.query_one(TranscriptLog)
        if len(capped) < total:
            log.write(
                f"[dim]resumed thread {self.runner.thread_id}: replaying "
                f"last {len(capped)} of {total} earlier messages[/dim]"
            )
        else:
            log.write(
                f"[dim]resumed thread {self.runner.thread_id}: replaying "
                f"{len(capped)} earlier messages[/dim]"
            )
        from ziro_cli.commands.prompt_macros import plugin_command_label

        code: dict[str, str] = {}  # by call id
        for m in capped:
            if isinstance(m, HumanMessage):
                if is_synthetic_human(m):
                    continue
                if is_steer(m):
                    log.add_user(f"steer: {strip_steer_note(m)}")
                    continue
                pname = m.additional_kwargs.get("ziro_plugin_command")
                if pname:
                    log.write(
                        f"[dim]{markup_escape(plugin_command_label(pname, m.additional_kwargs.get('ziro_plugin_args', '')))}[/dim]"
                    )
                else:
                    log.add_user(extract_text(m.content))
                    names = [r["rel"] for r in m.additional_kwargs.get("ziro_refs") or []]
                    if isinstance(m.content, list):
                        names += [str(b["ziro_name"]) for b in m.content if isinstance(b, dict) and is_media_block(b)]
                    if names:
                        log.write(f"[dim]attached: {markup_escape(', '.join(names))}[/dim]")
            elif isinstance(m, AIMessage):
                text = extract_text(m.content)
                if text:  # skip tool-call-only AIMessages (no text)
                    log.add_agent(text)
                code.update({str(tc["id"]): str(tc["args"].get("code", "")) for tc in m.tool_calls if tc["name"] == RUN_CODE})
            elif isinstance(m, ToolMessage) and CODE_CALLS in m.additional_kwargs:  # a script and its calls (F60)
                from ziro.graph.tool_call import shown_code
                from ziro.redact import Redactor

                log.commit_tool_start(RUN_CODE, "")
                if script := code.get(m.tool_call_id):  # its call may be older than the messages shown
                    log.commit_code(await asyncio.to_thread(
                        shown_code, script, Redactor(getattr(self.runner, "secret_store", None))))
                for se in TurnStream().on_state({"messages": [m]}):  # its calls, then its result
                    self._dispatch_stream_event(se)
            # Any other ToolMessage / SystemMessage / anything else: skipped.

    def action_show_code(self, index: int | None = None) -> None:
        """F2, or a click on a script's line: the code of the scripts in the transcript, this one (the latest) open."""
        scripts = self.query_one(TranscriptLog).scripts
        if scripts:
            from ziro_cli.tui.screens.info_modals import CodeModal

            self.push_screen(CodeModal(scripts, len(scripts) - 1 if index is None else index))

    def action_clear(self) -> None:
        self.query_one(TranscriptLog).clear()

    def action_request_quit(self) -> None:
        """Ctrl+C: require a quick double-tap to quit. A single press only warns,
        so an accidental Ctrl+C doesn't kill the session — the second press within
        the window runs the normal graceful quit (which unwinds runner.session()'s
        teardown: persistent bash + MCP cleanup)."""
        import time

        now = time.monotonic()
        if now - self._last_ctrl_c < _QUIT_DOUBLE_TAP_SECONDS:
            self.exit()
            return
        self._last_ctrl_c = now
        self.notify(
            "Press Ctrl+C again to quit", severity="warning",
            timeout=_QUIT_DOUBLE_TAP_SECONDS,
        )

    def action_stop_turn(self) -> None:
        """Ctrl+S / /stop: abort the model turn currently in flight.

        F58: a graph-loop turn has a done signal. Cancelling it releases the UI at once
        (the ``■ stopped`` line shows without waiting for the graph to unwind) and the
        turn's task is cancelled through the signal's holder. The turn end then waits
        (bounded) for the task to really finish before it settles the queue, so a steer
        the stopped step committed is not sent twice. A second /stop while that wait
        runs only reports that the turn is stopping: it must not cancel the worker
        mid-finally, which would drop the settle and the deferred switch.

        With no signal (a macro run, or the inline/degraded path the tests use) it
        cancels the worker carrying the turn, as before. Acknowledges (rather than
        silently no-op'ing) when nothing is running, so a user pressing /stop or Ctrl+S
        always gets a visible signal that the command reached the app."""
        if not self._turn_active:
            # Not a no-op: confirm the command/key was received. A silent return here
            # is indistinguishable from "stop is broken / the key never arrived".
            self._write_stop_line("■ nothing running to stop")
            return
        if self._stopping:
            self._write_stop_line("■ stopping")
            return
        result = self._turn_result
        if result is not None and not result.done():
            self._stopping = True
            result.cancel()
            cancel = self._turn_cancel
            if cancel is not None:
                cancel()
            return
        if self._settling:
            # The turn itself is over and its shared finally is settling the queue;
            # cancelling it would drop the settle. Report, never silent.
            self._write_stop_line("■ stopping")
            return
        # A macro run has no done signal, and a signalled turn whose graph task already
        # returned may still be finishing in the worker (the display hook, voice
        # read-back): cancel the worker as before. Only the default group: the modal
        # worker, voice setup, memory and side-question workers have their own groups.
        self.workers.cancel_group(self, "default")

    def _write_stop_line(self, text: str) -> None:
        """Write one dim stop notice to the transcript (best effort: never raises)."""
        try:
            self.query_one(TranscriptLog).write(f"[dim]{text}[/dim]")
        except Exception:  # noqa: BLE001 — transcript not mounted yet
            pass

    def action_cycle_think(self) -> None:
        """Ctrl+T: cycle reasoning effort off → low → medium → high → off and rebuild
        at a clean boundary via the same _switch worker /model uses (F15)."""
        if self.runner is None:  # F26: ignore engine-bound keys while booting
            return
        cur = self.runner.reasoning_effort or "off"
        if cur in self._THINK_CYCLE:
            nxt = self._THINK_CYCLE[
                (self._THINK_CYCLE.index(cur) + 1) % len(self._THINK_CYCLE)
            ]
        else:
            nxt = "low"
        self._switch(self.runner.switch_effort(nxt), f"reasoning → {nxt}", clear=False)

    def action_cycle_mode(self) -> None:
        """Shift+Tab (or backtab): cycle the agent's execution mode list, live —
        no graph rebuild, no turn interruption (unlike /model or /think). A no-op
        for a mode-free agent — ``runner.cycle_mode()`` already returns the current
        mode unchanged when ``modes_config`` is disabled/empty."""
        if self.runner is None:  # F26: ignore engine-bound keys while booting
            return
        self.runner.cycle_mode()
        self.post_message(ModeChanged(mode=self.runner.mode))

    def action_new_thread(self) -> None:
        """Start a fresh thread on the same agent/model — the shared entry point
        for every user gesture that asks for one: the in-chat picker's
        "+ New thread" row, ``Ctrl+N``, and ``/new``.

        Defers to the next clean turn boundary when a turn is in flight — minting
        a thread mid-turn would swap the runner's live session state out from
        under it (same reason /thread new defers)."""
        if self.runner is None:  # F26: ignore engine-bound gestures while booting
            return
        if self._defer_or_run(
            "[dim]new thread queued, starts when this turn finishes[/dim]",
            "new thread",
            lambda: self._switch_worker(self._start_new_thread(),
                                        "Started a fresh thread", clear=False),
        ):
            return
        # clear=False: _start_new_thread() clears the transcript itself.
        self._switch(self._start_new_thread(), "Started a fresh thread", clear=False)

    def action_clear_conversation(self) -> None:
        """/clear (D96): like ``action_new_thread``, but SessionEnd and the next SessionStart see ``clear``."""
        if self.runner is None:  # F26: ignore engine-bound gestures while booting
            return
        if self._defer_or_run(
            "[dim]clear queued, starts when this turn finishes[/dim]",
            "clear",
            lambda: self._switch_worker(self._start_new_thread(clear=True),
                                        "Started a fresh conversation", clear=False),
        ):
            return
        self._switch(self._start_new_thread(clear=True), "Started a fresh conversation", clear=False)

    async def _compact_now(self, instructions: str) -> None:
        """/compact [instructions] (D96): compact now on the graph loop; the notices go to the transcript."""
        from rich.markup import escape
        from ziro.plugins.text import printable_ascii

        assert self.runner is not None
        log = self.query_one(TranscriptLog)
        try:  # the caller set `_busy` and the indicator: typed lines queue, a turn cannot start mid-compaction
            for notice in await self._submit(self.runner.compact_now(instructions)):
                log.write(f"[dim]{escape(notice)}[/dim]")
            await self._refresh_usage()
        except Exception as exc:  # noqa: BLE001 - never wedge the UI
            log.write(f"[bold red]compact failed:[/bold red] {markup_escape(printable_ascii(str(exc)))}")
        finally:
            self._busy = False
            self.query_one(WorkingIndicator).stop()
            if self._deferred_actions:
                await self._drain_deferred_actions()
            if self._build_ready and self._queue.has_ready():
                self.call_after_refresh(self._drain_pending)

    def action_toggle_sidebar(self) -> None:
        """Ctrl+G / /sidebar: show or hide the right pane (todos / tools / plugins).
        Session-only — default off every launch."""
        side = self.query_one("#side")
        side.display = not side.display

    def action_open_mcp(self) -> None:
        """Ctrl+O (or /mcp): open the MCP control panel over the live manager.

        The manager (F18) lives on the runner; if a stateless/degraded path left
        it unset, surface a notice instead of crashing. The panel awaits manager
        coroutines through ``self._submit`` (graph-loop marshalling)."""
        manager = getattr(self.runner, "mcp_manager", None)
        if manager is None:
            self.query_one(TranscriptLog).write(
                "[yellow]MCP manager unavailable (no servers configured).[/yellow]"
            )
            return
        from ziro_cli.tui.mcp_panel import McpPanel

        self._hide_suggestions()
        self.push_screen(McpPanel(manager, submit=self._submit))

    def action_open_plugins(self) -> None:
        """`/plugins` (no subcommand): open the scrollable Plugin panel — list plugins
        and enable/disable one inline, scoped to the current thread (thread override +
        live hot-load; the global default is untouched)."""
        if self.runner is None:
            self.query_one(TranscriptLog).write("[dim]engine still starting…[/dim]")
            return
        from ziro_cli.tui.plugin_panel import PluginPanel

        self._hide_suggestions()
        self.push_screen(PluginPanel(
            apply=self._apply_plugin_toggle, submit=self._submit,
            is_active=lambda pid: pid in self._thread_active_ids(),
            on_configured=self._plugin_config_saved))

    def _thread_active_ids(self) -> set[str]:
        from ziro.plugins.discovery import effective_active_ids

        tid = getattr(self.runner, "thread_id", None)
        # plugin-config: mirror _refresh_plugin_sidebar just below — without the
        # gate, PluginPanel's is_active callback would show a gate-denied plugin
        # as ON. self.runner may be None (engine still starting).
        gate = getattr(self.runner, "plugin_gate", None)
        return effective_active_ids(tid, gate=gate)

    def _refresh_plugin_sidebar(self) -> None:
        """Post the current thread's active-plugin labels to the store (SidePane).
        Best-effort — a plugin-layer hiccup must never break the UI."""
        labels: list = []
        try:
            if self.runner is not None:
                from ziro.plugins.discovery import active_plugin_labels

                labels = active_plugin_labels(
                    getattr(self.runner, "thread_id", None),
                    gate=getattr(self.runner, "plugin_gate", None),
                )
        except Exception:  # noqa: BLE001
            labels = []
        self.post_message(PluginsChanged(active_plugins=labels))
        self._refresh_lsp_badge()

    def _refresh_lsp_badge(self) -> None:
        """Post the plugin LSP servers' states to the store (SidePane badge). Runs on the UI thread at the
        refresh points only (never from the LSP loop thread) and reads the manager's cached snapshot: no
        spawn, no tree hash. Best-effort, never breaks the UI."""
        servers: list[tuple[str, str]] = []
        try:
            mgr = getattr(self.runner, "lsp_manager", None)
            if mgr is not None:
                from ziro.lsp.format import display_text

                servers = [(display_text(s.label, 80), display_text(s.state, 20)) for s in mgr.status()[:16]]
        except Exception:  # noqa: BLE001
            servers = []
        self.post_message(LspChanged(servers=servers))

    async def _apply_plugin_toggle(self, plugin_id: str, enable: bool) -> None:
        """Toggle a plugin FOR THE CURRENT THREAD: write a thread override, reconcile
        MCP to the new active set, re-register macros, and refresh the sidebar. Each
        step is best-effort so a toggle never wedges the panel."""
        from ziro.state.threads_index import set_thread_plugin

        tid = getattr(self.runner, "thread_id", None)
        if tid is None:
            return
        if enable:
            from ziro.plugins.text import printable_ascii

            from ziro_cli.commands.prompt_macros import plugin_gate_denies

            gate = getattr(self.runner, "plugin_gate", None)
            if plugin_gate_denies(plugin_id, gate):
                self.notify(
                    f"'{markup_escape(printable_ascii(plugin_id))}' is denied by this project's plugin policy "
                    f"(plugin_config.yaml).",
                    severity="error",
                )
                return
        set_thread_plugin(tid, plugin_id, enable)
        if self.runner is not None:
            try:
                await self.runner._resync_plugin_mcp()
            except Exception:  # noqa: BLE001
                pass
        if self.commands is not None:
            try:
                from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

                register_plugin_prompt_commands(self.commands)
                self.query_one(CommandSuggestions).set_commands(self.commands.all())
            except Exception:  # noqa: BLE001
                pass
        self._refresh_plugin_sidebar()

    def _plugin_config_saved(self) -> None:
        """A plugin's options were saved: re-surface what the values change (the
        MCP servers, the prompt macros) and refresh the sidebar. Every step is
        best-effort, so a config change never wedges the UI."""
        if self.runner is not None:
            try:
                self.run_worker(self._submit(self.runner._resync_plugin_mcp()), exclusive=False)
            except Exception:  # noqa: BLE001
                pass
        if self.commands is not None:
            try:
                from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

                register_plugin_prompt_commands(self.commands)
                self.query_one(CommandSuggestions).set_commands(self.commands.all())
            except Exception:  # noqa: BLE001
                pass
        self._refresh_plugin_sidebar()

    def _open_pending_plugin_config(self) -> None:
        """Open the config modal for a plugin the command layer deferred (a
        ``/plugins config <id>``, or an enable that still needs its options)."""
        runner = self.runner
        if runner is None:
            return
        plugin_id = getattr(runner, "pending_plugin_config", None)
        if not plugin_id:
            return
        runner.pending_plugin_config = None
        from ziro.plugins import discovery
        from ziro_cli.tui.plugin_panel import PluginConfigModal

        try:
            plugin = next(
                (p for p in discovery.get_registry().plugins() if p.id == plugin_id), None)
        except Exception:  # noqa: BLE001 — a broken registry must not wedge the UI
            return
        if plugin is None:
            return
        self.push_screen(
            PluginConfigModal(plugin),
            callback=lambda ok: self._plugin_config_saved() if ok else None,
        )

    def action_open_skills(self) -> None:
        """/skills: open a read-only popup listing the skills the agent can reach.

        Reads the on-disk skills library (torch-free, no graph/model call), so it is
        safe to open even while a turn is in flight (issue: popup commands mid-turn).
        The modal reads it on a worker thread: a large plugin library froze the UI.
        A scoped persona narrows the list; the top-level agent sees the whole library."""
        from ziro_cli.tui.skills_panel import SkillsModal

        scope = None
        profile = getattr(self.runner, "profile", None)
        if profile is not None:
            scope = set(getattr(profile, "skills", []) or []) or None
        self._hide_suggestions()
        self.push_screen(SkillsModal(scope=scope))

    def _has_pushed_screen(self) -> bool:
        """True whenever ANY screen sits above the base chat screen — a modal
        (McpPanel, ApprovalModal, …) OR a plain full ``Screen`` (the F28 wizard/
        picker/settings screens under ``ziro_cli/tui/screens/``).

        The base chat screen (index 0 of ``self.screen_stack``) stays mounted
        underneath a pushed screen for the lifetime of the push, so its widgets
        (``CommandSuggestions``, ``ChatInput``, ``TranscriptLog``) remain
        resolvable via ``query_one`` even while a F28 screen is on top — that is
        exactly the trap this guard used to fall into (see A1 below)."""
        return self.screen is not self.screen_stack[0]

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Disable the input-bound priority bindings (Tab/Up/Down) while ANY
        screen — modal or not — is pushed above the base chat screen, so those
        keys fall through to the pushed screen's focused widget instead.

        Originally this only checked ``isinstance(self.screen, ModalScreen)``.
        That is correct for the approval/MCP/skills modals, but the F28 launch-flow
        screens (``WizardScreen``, ``UserPickerScreen``, ``ThreadPickerScreen``,
        ``AgentPickerScreen``, ``SettingsScreen``) are plain full ``Screen``s, not
        ``ModalScreen``s — so with one of them pushed, the old check returned False
        for "is a modal" and fell into the "no modal" branch below, which resolves
        the STILL-MOUNTED base screen's ``CommandSuggestions``/``ChatInput``
        (they remain in the DOM underneath the pushed screen) and decided Up/Down
        should scroll the (hidden) transcript — so the priority app-level binding
        swallowed Up/Down before the picker's ``OptionList`` ever saw the key
        (defect A1: arrow keys dead on the onboarding/settings screens). Broadening
        the gate to "any screen is pushed" fixes the picker/wizard/settings case
        while a modal push still satisfies this same check — no regression there."""
        if action == "request_quit":
            # Textual's base Screen binds ctrl+c (NON-priority) to
            # screen.copy_text, and our quit binding is priority=True (it must
            # reach the App from ANY pushed screen — see BINDINGS above).
            # Unconditional, priority-quit would also beat copy: selecting text
            # anywhere and pressing Ctrl+C to COPY would instantly quit the
            # app. With an active selection, step aside — returning False skips
            # this binding and lets the key fall through the chain (the same
            # mechanism the suggest_move gate below relies on) to the active
            # screen's own copy binding. No selection ⇒ quit fires as before.
            try:
                if self.screen.get_selected_text() is not None:
                    return False
            except Exception:  # noqa: BLE001 — no screen yet: quit must stay live
                pass
            return True
        if action == "scroll_transcript":
            # Any screen pushed on top → let PageUp/PageDown/Home/End scroll ITS
            # own content instead of the transcript hidden behind it.
            return not self._has_pushed_screen()

        if action in ("suggest_move", "complete_command"):
            # Any screen pushed on top → let Up/Down/Tab reach its focused widget.
            if self._has_pushed_screen():
                return False
            try:
                popup_shown = self.query_one(CommandSuggestions).display
            except Exception:  # noqa: BLE001 — popup not mounted yet
                return False
            if popup_shown:
                return True  # navigate the suggestion list
            # Popup hidden. Tab → let the input traverse focus. Up/Down → scroll the
            # transcript whenever the input has no newline (empty or single line), so
            # the arrows browse history the way users expect; only a MULTI-line input
            # keeps Up/Down for moving the editing cursor between its lines.
            if action == "complete_command":
                return False
            return self._arrows_scroll_transcript()
        return True

    def _arrows_scroll_transcript(self) -> bool:
        """True when Up/Down should scroll the transcript rather than move the input
        cursor — i.e. the input has no newline (single line or empty), so the arrows
        have no line-to-line cursor job."""
        try:
            return "\n" not in self.query_one(ChatInput).text
        except Exception:  # noqa: BLE001 — input not mounted yet
            return False

    def _hide_suggestions(self) -> None:
        """Hide the slash-command popup. Called when a modal opens so it doesn't sit
        open behind the modal and then capture Up/Down after the modal closes."""
        try:
            self.query_one(CommandSuggestions).update_for("")
        except Exception:  # noqa: BLE001 — popup not mounted yet
            pass

    def action_scroll_transcript(self, where: str) -> None:
        """PageUp/PageDown/Ctrl+Home/Ctrl+End: scroll the transcript from anywhere.

        The transcript is focusable but the input always holds focus, so its own
        scroll keys never fire — this gives the user reliable scroll control even
        while typing or while a turn is running."""
        try:
            log = self.query_one(TranscriptLog)
        except Exception:  # noqa: BLE001 — transcript not mounted yet
            return
        if where == "pageup":
            log.scroll_page_up()
        elif where == "pagedown":
            log.scroll_page_down()
        elif where == "home":
            log.scroll_home()
        elif where == "end":
            log.scroll_end()

    def action_suggest_move(self, delta: int) -> None:
        """Up/Down: move the highlighted suggestion when the popup is open; otherwise
        (reached only with an empty input, per check_action) scroll the transcript so
        the arrow keys browse history the way users expect."""
        sug = self.query_one(CommandSuggestions)
        if sug.display:
            sug.move(delta)
            return
        try:
            log = self.query_one(TranscriptLog)
        except Exception:  # noqa: BLE001 — transcript not mounted yet
            return
        # A few lines per press (1 is too slow to browse), un-animated so it responds
        # immediately and clearly leaves the bottom.
        log.scroll_to(y=log.scroll_offset.y + delta * 3, animate=False)

    def action_complete_command(self) -> None:
        """Tab: complete the input to the highlighted suggestion."""
        suggestions = self.query_one(CommandSuggestions)
        insert = suggestions.selected_insert
        if insert is None:
            return
        if suggestions.mode == "at":
            self._apply_suggestion(insert)
            return
        prompt = self.query_one(ChatInput)
        prompt.value = insert  # the value setter moves the cursor to the end
        suggestions.update_for(insert)  # may switch to arg-mode (e.g. "/agent ")

    def _text_before_cursor(self) -> str:
        ta = self.query_one(ChatInput)
        return ta.get_text_range((0, 0), ta.cursor_location)

    def _project_paths(self) -> list[str]:
        """Paths for the @ picker. Returns the current (possibly stale) list and
        kicks a background rebuild when it is old; the popup refreshes itself
        when the rebuild lands."""
        idx = self._path_index
        if idx is None:
            from ziro_cli.tui.path_index import PathIndex
            from ziro.core.config import load_fs_config
            from ziro.core.paths import WORKSPACE_ROOT

            fs_cfg = getattr(self.runner, "fs_cfg", None) or load_fs_config()
            idx = self._path_index = PathIndex(WORKSPACE_ROOT.resolve(), fs_cfg)
        if idx.stale() and not self._path_rebuild_running:
            self._path_rebuild_running = True
            self.run_worker(
                self._rebuild_paths, thread=True, exclusive=False, group="paths",
                exit_on_error=False,
            )
        return idx.paths

    def _rebuild_paths(self) -> None:
        # Worker thread: no stdout/stderr here (subprocess output is captured).
        idx = self._path_index  # may have been reset (agent switch) since queueing
        try:
            if idx is not None:
                idx.rebuild()
        except Exception as exc:  # noqa: BLE001 - never crash the TUI from a worker
            from loguru import logger

            logger.debug("path index rebuild failed: {}", exc)
        finally:
            try:
                self.call_from_thread(self._paths_ready)
            except RuntimeError:
                pass  # app already exited

    def _paths_ready(self) -> None:
        self._path_rebuild_running = False
        try:
            self.query_one(CommandSuggestions).update_for(self._text_before_cursor())
        except Exception:  # noqa: BLE001 - popup not mounted
            pass

    def _memory_worker(self, arg: str) -> None:
        """Thread worker for ``/memory``: run the provider command under its
        budget off the UI thread, then post the text into the transcript. The
        UI thread never blocks on a memory provider (``_run_memory`` owns the
        timeout and turns any failure into ``memory provider unavailable``)."""
        from ziro_cli.commands.builtins import _run_memory, memory_view

        assert self.runner is not None
        runner = self.runner
        text = _run_memory(lambda: memory_view(runner, arg), loop=self._graph_loop)  # type: ignore[arg-type]
        self.call_from_thread(self.query_one(TranscriptLog).write, text)

    def _model_info_worker(self, model: str, provider: str | None, thread: str | None) -> None:
        """Thread worker for ``/model info``: build the lines off the UI thread."""
        from ziro.plugins.text import printable_ascii
        from ziro_cli.commands import model_info

        try:
            text = "\n".join(model_info.model_info_lines(model, provider, thread))
        except Exception as exc:  # noqa: BLE001 - a failed worker would end the app
            text = f"[bold red]model info failed:[/bold red] {markup_escape(printable_ascii(str(exc)))}"
        self.call_from_thread(self.query_one(TranscriptLog).write, text)

    def _apply_suggestion(self, insert: str) -> None:
        """Replace only the @token before the cursor (keeps text before and after)."""
        prompt = self.query_one(ChatInput)
        sug = self.query_one(CommandSuggestions)
        before = self._text_before_cursor()
        after = prompt.text[len(before):]
        new_before = before[: len(before) - sug.at_token_len] + insert
        prompt.value = new_before + after
        row = new_before.count("\n")
        prompt.cursor_location = (row, len(new_before) - (new_before.rfind("\n") + 1))
        sug.update_for(new_before)

    def on_text_area_changed(self, event: ChatInput.Changed) -> None:
        """Live-update the suggestion list as the user types."""
        self.query_one(CommandSuggestions).update_for(self._text_before_cursor())

    def on_text_area_selection_changed(self, event: ChatInput.SelectionChanged) -> None:
        """Keep the @ popup following the caret."""
        sug = self.query_one(CommandSuggestions)
        before = self._text_before_cursor()
        if sug.mode == "at" or at_token(before) is not None:
            sug.update_for(before)

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        sug = self.query_one(CommandSuggestions)
        raw = event.value

        # /stop must abort the in-flight turn on the FIRST Enter — handle it before
        # the suggestion-completion block (which would otherwise complete "/stop " and
        # swallow the keypress) and before the _busy guard (which blocks submission
        # while a turn runs).
        from ziro_cli.commands.builtins import is_safe_while_busy, is_stop_command

        if is_stop_command(raw.strip()):
            event.input.value = ""
            sug.update_for("")
            self.action_stop_turn()
            return

        # If a suggestion is highlighted, Enter selects it — UNLESS the highlighted
        # completion already equals what's typed (name fully typed), in which case
        # fall through and submit on this first Enter (fixes the two-Enter quirk).
        if sug.display and sug.selected_insert is not None:
            insert = sug.selected_insert
            if sug.mode == "at":
                self._apply_suggestion(insert)
                return  # Enter picks a path; it never submits
            if insert.rstrip() != raw.strip():
                event.input.value = insert  # setter moves the cursor to the end
                if insert.endswith(" "):
                    # A command NAME was chosen — keep editing for its args.
                    sug.update_for(insert)
                    return
                # An argument VALUE was chosen (e.g. "/model <id>") → execute now.
                raw = insert

        text = raw.strip()
        if not text:
            return

        # Popup / UI-only commands (/mcp, /skills, /help, /theme) never touch the
        # in-flight turn, so let them run even while a turn is busy — like /stop.
        # Without this the _busy guard below would silently drop them, leaving the
        # user unable to inspect MCP/skills or read help while the agent works.
        if self._build_ready and is_safe_while_busy(text):
            event.input.value = ""
            sug.update_for("")
            await self._handle_command(text)
            return

        event.input.value = ""
        sug.update_for("")  # hide

        # /quit (and aliases) work even while booting / busy so the user can always bail.
        if self._try_local_command(text):
            return
        # Engine not built yet, OR a turn is already running → QUEUE the line (never
        # drop it) and replay it, in order, once the engine is ready / the turn ends.
        # This is what makes the chat typable mid-turn: typing + Enter is captured,
        # not silently discarded behind the busy guard.
        # A SCHEDULED turn (its worker has not had its first slice yet) queues the
        # line too: the turn worker is exclusive, so a new one would cancel it.
        # F58 ``all_idle``: an idle line queues too when a held line is waiting,
        # so it cannot overtake that line (the user's lines keep their order).
        # Keyed on a waiting held line, not on a child running right now: a child
        # that just finished leaves its held lines until SubagentDone drains them.
        # Slash commands keep their own path (a held `/tasks` would hide the child).
        behind_held = (
            self._deliver_when == "all_idle"
            and not text.startswith("/")
            and self._queue.has_held_messages()
        )
        if not self._build_ready or self._busy or self._turn_scheduled or behind_held:
            if self._queue.put("message", text) is None:
                # F58: the queue is capped. The line is refused, never silently
                # dropped: the notice names the cap and the text stays in the box,
                # so the user can resend it once the queue drains.
                event.input.value = text
                self.query_one(TranscriptLog).write(
                    f"[yellow]queue full ({self._queue.max_messages}), line not queued[/yellow]"
                )
                return
            if not self._build_ready:
                why = "starting…"
            elif self._busy or self._turn_scheduled:
                why = "after current turn"
            else:
                why = "behind waiting lines"
            self.query_one(TranscriptLog).write(f"[dim]queued ({why}): {text}[/dim]")
            if behind_held and self._build_ready and not (self._busy or self._turn_scheduled):
                # Idle: no turn end will drain it, so drain now (a held line
                # makes this a no-op until the children finish).
                self._drain_pending()
            return
        await self._dispatch_line(text, await_turn=False)

    def _try_local_command(self, text: str) -> bool:
        """Handle commands that need no engine, so they work while booting. Currently
        /quit + aliases — the one a user needs if startup is slow. Returns True if
        handled."""
        if not text.startswith("/"):
            return False
        name = text[1:].partition(" ")[0].strip().lower()
        if name in ("quit", "exit", "q"):
            self.exit()
            return True
        return False

    async def _dispatch_line(self, text: str, *, await_turn: bool) -> None:
        """Run one input line: a slash-command, or a model turn. ``await_turn=False``
        schedules the turn in the exclusive worker (live input, non-blocking);
        ``await_turn=True`` awaits it to completion (so a queued drain runs in order)."""
        await self._resume_ready.wait()
        if text[:1] in ("/", "#") and await self._handle_command(text, await_turn=await_turn):
            return  # command consumed it; no model turn
        await self._run_plain_line(text, await_turn=await_turn)

    async def _run_plain_line(self, text: str, *, await_turn: bool) -> None:
        """Run one line as a model turn, never as a command.

        The steer path enters here directly: the text of a steer the user is
        already delivering is a correction, so a leading ``/`` or ``#`` is part
        of it and parsing it as a command would lose the steer. It takes the same
        gate as a dispatched line, so nothing new starts while a cut-off turn is
        being resumed (that turn owns the thread)."""
        if self.runner is None:  # safety — only reached when build_ready (runner set)
            return
        await self._resume_ready.wait()
        if problem := await self._waits():
            self._say_waiting(problem)
            box = self.query_one(ChatInput)
            box.value = f"{box.value}\n{text}" if box.value else text  # nothing typed is lost
            return
        if self._resume_later:
            self._resume_later = False

            async def _resume_first() -> None:
                assert self.runner is not None
                await self._resume_pending(self.runner)
                await self._run_plain_line(text, await_turn=await_turn)

            if await_turn:
                await _resume_first()
            else:  # the offer asks in a modal, which needs this message handler to return
                self.run_worker(_resume_first(), group="startup", exclusive=False)
            return
        human, _paths = self.runner.make_human(text, attach=None, outside_media=True)
        self.query_one(TranscriptLog).add_user(text)
        if await_turn:
            await self._drive(human)
        else:
            self._start_turn(human)

    def _running_subagents(self) -> int:
        """F58 ``all_idle``: how many of this thread's children are still working.

        Only ``running`` and ``queued`` count: ``list_background_subagents``
        also lists a finished run until something reads it, and a finished,
        unread child must never hold the user's line (spec revision 10). A read
        that fails counts as none, so a broken registry releases the lines
        instead of holding them forever."""
        if self.runner is None:
            return 0
        try:
            from ziro.subagents.orchestrator import list_background_subagents

            runs = list_background_subagents(self.runner.thread_id)
        except Exception as exc:  # noqa: BLE001 - a fleet read never blocks a drain
            from loguru import logger

            logger.opt(exception=exc).warning("the background subagents could not be listed")
            return 0
        return sum(1 for run in runs if run.get("status") in ("running", "queued"))

    def _hold_messages(self) -> bool:
        """F58 ``deliver_when: all_idle``: whether a typed line waits for the children.

        Recomputed before every pop and again at the drain end: a child can
        finish during a re-invoke turn inside the same drain, and the held lines
        are released as soon as none is left running."""
        return self._deliver_when == "all_idle" and self._running_subagents() > 0

    def _drain_pending(self) -> None:
        """F26: replay the queued work, in order, at the turn boundary.

        The queue holds the lines the user typed, the prepared monitor wakes
        (D101), the prepared subagent auto-re-invokes and the steers. A typed
        line runs behind a steer and ahead of a wake.

        The snapshot (``begin_drain``) is taken HERE, on the UI thread, exactly
        like the lists it replaced: anything queued after this point (a line
        typed between two drained items) belongs to the NEXT drain, so it can
        never jump the re-invokes and wakes this one already holds.

        The worker is exclusive, so it may only start when no turn is scheduled
        or running: it would cancel that turn (and with it the line the user
        typed).

        F58 Task 8: under ``deliver_when: all_idle`` the ready check is made with
        the hold, so a queue of only held lines schedules nothing."""
        if self._turn_scheduled:
            # A turn is scheduled or running: the queue waits for its boundary
            # (the next turn end drains it again).
            return
        upto = self._queue.begin_drain()
        if not self._queue.has_ready(hold_messages=self._hold_messages()):
            return
        self._schedule_worker(self._drain_seq(upto))

    def _drain_subagent_events(self) -> None:
        """Phase 2: deliver background-subagent completions queued during a turn,
        at the turn boundary. Skipped while busy (a re-invoke from one would start
        a turn) — re-queued and retried at the next boundary."""
        if self._busy:
            return
        events, self._pending_subagent_events = self._pending_subagent_events, []
        for msg in events:
            self._handle_subagent_done(msg)

    async def _drain_seq(self, upto: int) -> None:
        """Run the queued work in order until ``upto``: a steer, then the lines
        the user typed, then the subagent re-invokes, then the monitor wakes.

        The items run in ``pop_next``'s order (class, then arrival), and each
        one leaves the queue only when it is about to run.

        A queued item that raises never loses the items behind it: the failure
        is reported and the drain returns, so the rest are STILL QUEUED and the
        next drain runs them (spec 4.2).

        The failure is CAUGHT here, inside the worker: a worker that raises
        ends the Textual application (``exit_on_error`` is the default), so the
        queued items would be dropped with it. The error is reported to the
        user and the drain returns normally, so the app lives and the next
        drain runs what is left.

        F58 Task 8: the hold is recomputed before EVERY pop (a child can finish
        during a re-invoke turn inside this same drain) and once more in the
        ``finally``, which reschedules only when an item can actually run: a
        queue holding nothing but held lines must not spin the drain.
        """
        try:
            while (
                item := self._queue.pop_next(upto, hold_messages=self._hold_messages())
            ) is not None:
                try:
                    await self._run_queue_item(item)
                except Exception as exc:  # noqa: BLE001 - the drain never dies
                    self._report_drain_failure(self._item_text(item), exc)
                    return
        finally:
            self._turn_scheduled = False
            # Something was queued while this drain ran (a typed line, a wake,
            # a re-invoke): it is drained now, in the same worker. A held line
            # is not "ready": the child finishing re-enters the drain instead.
            if self._queue.has_ready(hold_messages=self._hold_messages()):
                self.call_after_refresh(self._drain_pending)

    @staticmethod
    def _item_text(item: QueueItem) -> str:
        """The text to show for a failed item (a prepared wake/re-invoke has none)."""
        payload = item.payload
        return payload if isinstance(payload, str) else ""

    async def _run_queue_item(self, item: QueueItem) -> None:
        """Run one popped queue item by kind."""
        if item.kind in ("message", "steer"):
            text = item.payload if isinstance(item.payload, str) else str(item.payload)
            if item.kind == "steer":
                # A steer is the user's correction, never a command (a leading
                # '/' or '#' is part of the text, so parsing it would lose it).
                await self._run_plain_line(text, await_turn=True)
            else:
                await self._dispatch_line(text, await_turn=True)
            return
        human = cast("HumanMessage", item.payload)
        if item.kind == "reinvoke":
            await self._run_reinvoke_turn(human)
        else:  # wake
            await self._run_wake_turn(human)

    def _report_drain_failure(self, text: str, exc: BaseException) -> None:
        """Tell the user that a queued item failed (the drain keeps going)."""
        from loguru import logger

        from ziro.plugins.text import printable_ascii

        logger.warning("a queued item failed: {}", exc)
        try:
            log = self.query_one(TranscriptLog)
            shown = f": {markup_escape(text)}" if text else ""
            log.write(
                f"[bold red]queued item failed{shown}:[/bold red] "
                f"{markup_escape(printable_ascii(str(exc)))}"
            )
        except Exception:  # noqa: BLE001 - a report never breaks the drain
            logger.debug("the drain failure could not be reported", exc_info=True)

    async def _run_reinvoke_turn(self, human: "HumanMessage") -> None:
        """Run the prepared subagent re-invoke inside the drain worker.

        The notice is already in the transcript (the subagent event wrote it),
        so the turn itself only runs the model.
        """
        await self._drive(human)

    async def _handle_command(self, text: str, *, await_turn: bool = False) -> bool:
        """Execute a slash/hash command in the TUI. Returns True if handled (no
        model turn). Returns False to fall through to a normal turn (e.g. an unknown '#…' line that is really a message)."""
        trigger = text[0]
        name, _, arg = text[1:].partition(" ")
        name = name.strip().lower()
        arg = arg.strip()
        log = self.query_one(TranscriptLog)

        if trigger == "#":
            return await self._handle_plugin_command(name, arg, log, await_turn=await_turn)

        if name in ("quit", "exit", "q"):
            self.exit()
            return True
        if name in ("stop", "halt"):
            self.action_stop_turn()
            return True
        if name in ("help", "h"):
            self._show_help()
            return True
        if name in ("login", "connect", "logout"):
            from ziro_cli.tui.screens.login import ProviderListScreen

            assert self.runner is not None
            active = (self.runner.active_provider or "", self.runner.active_model or "")
            providers = ProviderListScreen(active=active, start=arg or None,
                                           mode="logout" if name == "logout" else "login")

            def _picked_provider(pair: tuple[str, str] | None) -> None:
                if pair or providers.changed or providers.sign_out:
                    self._apply_login(pair, providers.sign_out)

            self.push_screen(providers, _picked_provider)
            return True

        # Past here every command touches the engine; _handle_command is only reached
        # via _dispatch_line when build_ready, so the runner is set.
        assert self.runner is not None
        # F58 Task 7: the two session-queue commands are front-end branches (the
        # queue and "a turn is running" live here, not on the registry's session).
        if name == "steer":
            await self._steer_command(arg, log, await_turn=await_turn)
            return True
        if name == "queue":
            for row in apply_queue(self._queue, arg):
                log.write(f"[dim]{markup_escape(row)}[/dim]")
            return True
        # Track J: `/plugins` (or `/plugin`) with no subcommand — or `list` — opens the
        # scrollable plugin panel instead of printing into the transcript. Every other
        # subcommand (install/confirm/enable/marketplace/…) falls through to the shared
        # registry command below.
        if name in ("plugins", "plugin") and arg.split(" ", 1)[0].lower() in ("", "list"):
            self.action_open_plugins()
            return True
        if name == "new":
            self.action_new_thread()
            return True
        if name == "clear":
            self.action_clear_conversation()
            return True
        if name == "compact":
            if self._busy:  # a turn or switch is running: compacting under it would race its checkpoint
                log.write("[yellow]Wait for the current turn to finish, then run /compact.[/yellow]")
                return True
            self._busy = True
            self.query_one(WorkingIndicator).start("Compacting…")
            if await_turn:  # replayed from the queue inside the drain worker: run inline, do not cancel it
                await self._compact_now(arg)
            else:
                self.run_worker(self._compact_now(arg), exclusive=True)
            return True
        if name == "fork":
            await self._fork_command(arg, log)
            return True
        if name == "side":
            self._side_command(arg, log)
            return True
        if name in ("thread", "threads", "resume"):
            from ziro.state.threads_index import threads_for

            if arg == "new":
                # Absorbs the retired /clear. Routes through the SAME shared entry
                # point as /new, Ctrl+N, and the picker's "+ New thread" row, so all
                # four spellings of one action produce identical output.
                self.action_new_thread()
                return True
            if not arg:
                from ziro_cli.onboarding.flow import BACK, NEW
                from ziro_cli.tui.screens.pickers import ThreadPickerScreen

                rows = threads_for(self.runner.user_id, self.runner.flavour)
                if not rows:
                    # Not a dead end, and not a one-row picker either: a menu whose
                    # only entry is "+ New thread" is a menu with one item.
                    log.write("[dim]No indexed threads yet: /new starts one.[/dim]")
                    return True

                async def _delete_thread_live(tid: str) -> bool:
                    # Live checkpointer already open on this session (unlike the
                    # launch picker's brief-open purge). Deleting the CURRENT
                    # thread leaves the runner pointed at a fresh one (see
                    # TurnRunner.delete_thread) — clear the transcript + footer
                    # to match, so the UI never shows a purged thread's stale state.
                    assert self.runner is not None
                    was_current = tid == self.runner.thread_id
                    ok = await self.runner.delete_thread(tid)
                    if ok and was_current:
                        await self.runner._resync_plugin_mcp()
                        self._refresh_plugin_sidebar()
                        log.clear()
                        self._refresh_footer()
                        await self._refresh_usage()
                        log.write(
                            f"[dim]Deleted the current thread, started a fresh "
                            f"one: {self.runner.thread_id}[/dim]"
                        )
                    return ok

                def _picked_thread(tid: str | None) -> None:
                    # None = Esc/cancel; BACK = Ctrl+B — only the LAUNCH flow's
                    # controller can "go back a step"; in-chat it just closes.
                    # Without the BACK guard the raw-switch fallback below would
                    # resume a thread literally named "__back__".
                    if tid is None or tid == BACK:
                        return
                    if tid == NEW:
                        self.action_new_thread()
                        return
                    entry = dict(rows).get(tid, {})
                    agent = entry.get("agent")
                    notice = f"thread → {tid}"

                    async def _go() -> None:
                        assert self.runner is not None
                        if agent and agent != self.runner.profile.agent_id:
                            await self.runner.switch_agent(agent)
                        self.runner.switch_thread(tid)
                        await self.runner._resync_plugin_mcp()
                        self._refresh_plugin_sidebar()
                        if hasattr(self.runner, "resume_pending"):
                            self._resume_ready.clear()
                            await self._resume_pending(self.runner)

                    if self._defer_or_run(
                        f"[dim]{notice} queued, applies when this turn finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(_go(), notice, clear=True,
                                                     replay_history=True),
                    ):
                        return
                    self._switch(_go(), notice, clear=True, replay_history=True)

                self.push_screen(
                    ThreadPickerScreen(rows, allow_new=True, esc_starts_new=False,
                                       on_delete=_delete_thread_live),
                    _picked_thread,
                )
                return True
            # <n|id> — resolve like the REPL: an indexed n/id resumes (rebuilding the
            # agent first if it differs); an unindexed id falls back to a raw switch
            # (the pre-consolidation /thread <id> behavior).
            rows = threads_for(self.runner.user_id, self.runner.flavour)
            tid: str | None = None
            agent: str | None = None
            if arg.isdigit() and 1 <= int(arg) <= len(rows):
                tid, entry = rows[int(arg) - 1]
                agent = entry.get("agent")
            else:
                for t, e in rows:
                    if t == arg:
                        tid, agent = t, e.get("agent")
                        break
            if tid is None:
                tid = arg  # unindexed → raw switch
            resolved_tid, resolved_agent = tid, agent

            async def _apply_thread_arg() -> None:
                assert self.runner is not None
                thread_before = self.runner.thread_id
                agent_before = self.runner.profile.agent_id
                if resolved_agent and resolved_agent != self.runner.profile.agent_id:
                    await self.runner.switch_agent(resolved_agent)
                self.runner.switch_thread(resolved_tid)
                dropped_steers = 0
                if (self.runner.thread_id, self.runner.profile.agent_id) != (thread_before, agent_before):
                    # F58: this path does not go through _switch_worker; the old
                    # thread's steers, re-invokes and wakes must not run in this one.
                    dropped_steers = self._queue.clear({"steer", "reinvoke", "wake"})
                await self.runner._resync_plugin_mcp()
                self._refresh_plugin_sidebar()
                log.clear()
                self._refresh_footer()
                await self._refresh_usage()  # resumed thread → show its current usage
                log.write(f"[dim]Resumed thread: {resolved_tid}[/dim]")
                if dropped_steers:
                    log.write(f"[dim]{dropped_steers_notice(dropped_steers)}[/dim]")
                await self._replay_history()  # A3: show its prior chat history

            if self._defer_or_run(
                f"[dim]thread → {resolved_tid} queued, applies when this turn "
                f"finishes[/dim]",
                f"Resumed thread: {resolved_tid}",
                lambda: _apply_thread_arg(),
            ):
                return True
            await _apply_thread_arg()
            return True
        if name == "save":
            await self._save_transcript(arg)
            return True
        if name == "agent":
            if not arg:
                from ziro_cli.onboarding.flow import BACK
                from ziro_cli.tui.screens.pickers import AgentPickerScreen

                def _picked_agent(aid: str | None) -> None:
                    assert self.runner is not None
                    # None = Esc/cancel; BACK = Ctrl+B (a launch-flow sentinel —
                    # in-chat there is no "previous step", so it just closes;
                    # unguarded it would attempt switch_agent("__back__")).
                    if not aid or aid == BACK or aid == self.runner.profile.agent_id:
                        return
                    notice = f"agent → {aid}"

                    async def _apply_agent_pick() -> None:
                        assert self.runner is not None
                        # A new agent may have a different voice policy — drop the
                        # old session. Done here (not before the defer check) so a
                        # DEFERRED pick doesn't kill voice before the switch itself
                        # actually applies.
                        self._reset_voice()
                        await self.runner.switch_agent(aid)

                    if self._defer_or_run(
                        f"[dim]{notice} queued, applies when this turn "
                        f"finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(
                            _apply_agent_pick(), notice, clear=True,
                        ),
                    ):
                        return
                    self._switch(_apply_agent_pick(), notice, clear=True)

                self._hide_suggestions()
                self.push_screen(AgentPickerScreen(), _picked_agent)
                return True
            # A new agent may have a different voice policy — drop the old session.
            self._reset_voice()
            self._switch(self.runner.switch_agent(arg), f"agent → {arg}", clear=True)
            return True
        if name == "model":
            if arg.strip() == "info":
                if not self.runner.active_model:
                    log.write("[dim]No active model.[/dim]")
                    return True
                # Thread worker: the capability lookup may fetch a catalog (up to 5 s).
                self.run_worker(
                    partial(self._model_info_worker, self.runner.active_model,
                            self.runner.active_provider, self.runner.thread_id),
                    thread=True, group="model-info",
                )
                return True
            if not arg:
                from ziro_cli.tui.screens.info_modals import ModelPickerModal

                def _picked_model(model: str | None) -> None:
                    assert self.runner is not None
                    if not model or model == self.runner.active_model:
                        return
                    notice = f"model → {model}"

                    async def _apply_model_pick() -> None:
                        assert self.runner is not None
                        await self.runner.switch_model(
                            model, source="picker", approve=self._approve_cross)

                    if self._defer_or_run(
                        f"[dim]{notice} queued, applies when this turn "
                        f"finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(
                            _apply_model_pick(), notice, clear=False,
                        ),
                    ):
                        return
                    self._switch(_apply_model_pick(), notice, clear=False)

                self._hide_suggestions()
                self.push_screen(
                    ModelPickerModal(self.runner.active_model, self.runner.active_provider),
                    _picked_model,
                )
                return True
            self._switch(
                self.runner.switch_model(arg, source="command", approve=self._approve_cross),
                f"model → {arg}", clear=False)
            return True
        if name in ("capability", "cap"):
            if not arg:
                from ziro_cli.tui.screens.info_modals import CapabilityListModal

                self._hide_suggestions()
                self.push_screen(CapabilityListModal(self.runner.capabilities))
                return True
            # add/remove <id> — unchanged: falls through to the shared registry
            # handler (_capability in ziro_cli/commands/builtins.py) below.
        if name == "think":
            efforts = ("high", "medium", "low", "off", "xhigh", "max")
            if not arg:
                log.write(
                    f"[dim]Current reasoning effort: "
                    f"{self.runner.reasoning_effort or 'default'}. "
                    f"Type /think <high|medium|low|off|xhigh|max> (or Ctrl+T to cycle).[/dim]"
                )
                return True
            effort = arg.strip().lower()
            if effort not in efforts:
                log.write(
                    f"[yellow]Unknown effort: {effort}. "
                    f"Choose one of: {', '.join(efforts)}.[/yellow]"
                )
                return True
            self._switch(
                self.runner.switch_effort(effort), f"reasoning → {effort}", clear=False
            )
            return True
        if name == "voice":
            self._toggle_voice(arg)
            return True
        if name == "usage":
            from ziro_cli.tui.screens.info_modals import UsageModal
            from ziro_cli.usage_report import USAGE_LINE, parse_period

            self._hide_suggestions()
            period = parse_period(arg)
            if period is None:
                log.write(markup_escape(USAGE_LINE))
            else:
                self.push_screen(UsageModal(self.runner.thread_id, period))
            return True
        if name == "tasks":
            from ziro_cli.tui.screens.info_modals import TasksModal

            self._hide_suggestions()
            self.push_screen(TasksModal(self.runner.thread_id))
            return True
        if name == "memory":
            # Thread worker (never the UI thread): the provider call runs under
            # its own budget, so a slow or wedged memory backend cannot block
            # painting (see _memory_worker).
            self.run_worker(partial(self._memory_worker, arg), thread=True, group="memory")
            return True
        if name == "mcp":
            self.action_open_mcp()
            return True
        if name == "skills":
            self.action_open_skills()
            return True
        if name == "sidebar":
            self.action_toggle_sidebar()
            return True
        if name == "user":
            if arg:
                notice = f"user → {arg}"

                async def _apply_user_arg() -> None:
                    assert self.runner is not None
                    await self.runner.rebuild_for_user(arg)

                if self._defer_or_run(
                    f"[dim]{notice} queued, applies when this turn finishes[/dim]",
                    notice,
                    lambda: self._switch_worker(_apply_user_arg(), notice, clear=True),
                ):
                    return True
                self._switch(_apply_user_arg(), notice, clear=True)
                return True
            from ziro_cli.onboarding.flow import BACK
            from ziro_cli.tui.screens.pickers import UserPickerScreen

            def _picked_user(uid: str | None) -> None:
                assert self.runner is not None
                # None = Esc/cancel; BACK = Ctrl+B (launch-flow sentinel — in-chat
                # it just closes; unguarded it would rebuild for user "__back__").
                if uid and uid != BACK and uid != self.runner.user_id:
                    notice = f"user → {uid}"

                    async def _apply_user_pick() -> None:
                        assert self.runner is not None
                        await self.runner.rebuild_for_user(uid)

                    if self._defer_or_run(
                        f"[dim]{notice} queued, applies when this turn finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(
                            _apply_user_pick(), notice, clear=True,
                        ),
                    ):
                        return
                    self._switch(_apply_user_pick(), notice, clear=True)

            self.push_screen(UserPickerScreen(), _picked_user)
            return True
        if name == "secrets" and arg.split()[:1] == ["set"] and len(arg.split()) != 2:
            from ziro_cli.commands.builtins import SECRETS_USAGE

            self.notify(SECRETS_USAGE, severity="warning", markup=False)
            return True
        if name == "secrets" and arg.split()[:1] == ["set"] and len(arg.split()) == 2:
            # F57: the REPL's getpass cannot run here; a masked modal takes the value instead
            from ziro_cli.commands.builtins import store_secret
            from ziro_cli.tui.screens.secret_input import SecretInputScreen

            secret_name = arg.split()[1]

            def _secret_done(value: str | None) -> None:
                if value:
                    async def _store() -> None:
                        reply = await asyncio.to_thread(store_secret, secret_name, value)
                        self.notify(reply, timeout=10, markup=False)

                    self.run_worker(_store(), group="secret-store")

            self.push_screen(SecretInputScreen(secret_name), _secret_done)
            return True
        if name == "settings":
            from ziro_cli.tui.screens.wizard import SettingsResult, SettingsScreen

            def _settings_done(result: "SettingsResult | None") -> None:
                assert self.runner is not None
                if result is None:
                    return  # visited but not edited → no rebind
                section = result.section
                provider = result.provider  # the provider the sub-wizard operated on
                if section == "provider":
                    self._apply_login((provider, result.model) if result.model else None, result.sign_out)
                elif section == "model":
                    from ziro.core.config import get_default_model

                    new_default = get_default_model(provider)  # SELECTED provider's model
                    if new_default and (provider, new_default) != (
                        self.runner.active_provider, self.runner.active_model,
                    ):
                        notice = f"model → {new_default}"

                        async def _apply_model(m: str = new_default) -> None:
                            assert self.runner is not None
                            await self.runner.switch_model(m, provider)

                        if self._defer_or_run(
                            f"[dim]{notice}: queued, applies when this turn "
                            f"finishes[/dim]",
                            notice,
                            lambda: self._switch_worker(
                                _apply_model(), notice, clear=False,
                            ),
                        ):
                            return
                        self._switch(_apply_model(), notice, clear=False)
                elif section == "theme":
                    # The wizard theme section already applied the palette live
                    # (apply_theme) and persisted it (set_theme_pref) — but the
                    # store-bound widgets (HeaderBar/SidePane) re-bake their
                    # literal hex colors off store.theme, and /theme is the
                    # other ThemeChanged poster. Post it here so a settings
                    # theme change repaints them too. Pure UI repaint (no
                    # runner/graph mutation) — safe to apply immediately even busy.
                    from ziro_cli.tui.theme import active

                    self.post_message(ThemeChanged(theme=active().name))
                elif section == "footer_thread_id":
                    # Pure UI repaint (footer reads the pref on every set_session) —
                    # cheap, safe even mid-turn, no runner/graph mutation needed.
                    self._refresh_footer()
                elif section == "advanced":
                    notice = (
                        "langfuse reset. DATABASE_URL (if changed) applies "
                        "next launch"
                    )

                    async def _apply_advanced() -> None:
                        assert self.runner is not None
                        self.runner.reset_langfuse()
                        self.query_one(TranscriptLog).write(f"[dim]{notice}[/dim]")

                    if self._defer_or_run(
                        "[dim]langfuse reset queued, applies when this turn "
                        "finishes[/dim]",
                        notice,
                        lambda: _apply_advanced(),
                    ):
                        return
                    self.runner.reset_langfuse()
                    self.query_one(TranscriptLog).write(f"[dim]{notice}[/dim]")
                # tier sections (planning_model/execution_model/fast_execution_model):
                # env write is the effect (read fresh at build); no live rebind here.

            self.push_screen(
                SettingsScreen(
                    active_provider=self.runner.active_provider,
                    active_model=self.runner.active_model,
                ),
                _settings_done,
            )
            return True
        # F22/F23: any command without a bespoke TUI branch above (e.g. /capability)
        # is delegated to the shared CommandRegistry — the same source /help already
        # renders from. This kills the drift where a REPL command silently 404s in
        # the TUI because nobody added it to this hardcoded chain.
        cmd = self.commands.get(name) if self.commands else None
        if cmd is not None:
            if cmd.source == "plugin":
                log.write(f"[dim]/{name} is a plugin command: use #{name}.[/dim]")
                return True
            self._run_registry_command(cmd, arg, log)
            return True
        from ziro_cli.commands.registry import RETIRED_COMMANDS

        hint = RETIRED_COMMANDS.get(name)
        if hint is not None:
            log.write(f"[dim]/{name} was {hint}.[/dim]")
            return True
        # Genuinely unknown.
        log.write(f"[yellow]Unknown command: /{name}. Type /help.[/yellow]")
        return True

    async def _handle_plugin_command(
        self, name: str, arg: str, log: TranscriptLog, *, await_turn: bool = False
    ) -> bool:
        """Run a '#' plugin command. A name that isn't a plugin command falls
        through (return False) so a message that merely starts with '#' reaches
        the agent as text; a core command typed under '#' gets a redirect hint."""
        cmd = self.commands.get(name) if self.commands else None
        if cmd is None:
            return False  # '#…' that isn't a command → normal turn (agent text)
        if cmd.source != "plugin":
            log.write(f"[dim]#{name} is a core command: use /{name}.[/dim]")
            return True
        job = self._run_registry_command(cmd, arg, log)
        if job is not None:
            if await_turn:  # the queue drain runs lines in order, so it waits for the macro
                await job
            else:
                self.run_worker(job, exclusive=True)
        return True

    def _refresh_plugin_commands(self) -> None:
        """Re-surface the plugins' `#` commands into the live registry and the palette. Best effort."""
        if self.commands is None:
            return
        try:
            from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

            register_plugin_prompt_commands(self.commands)
            self.query_one(CommandSuggestions).set_commands(self.commands.all())
        except Exception:  # noqa: BLE001 — never wedge the UI on a refresh
            pass

    def _run_registry_command(
        self, cmd: "Command", arg: str, log: TranscriptLog
    ) -> "Coroutine[Any, Any, None] | None":
        """Run a shared CommandRegistry command (e.g. /capability add) against the
        live runner (which duck-types as the ChatSession the handlers expect),
        rendering its output into the transcript. A handler that queues an async
        apply on ``runner.pending_coro`` is run through the standard _switch
        loader path."""
        assert self.runner is not None  # only reached when build_ready
        console = _LogConsole(log)
        try:
            cmd.handler(self.runner, arg, console)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 — a bad command must not wedge the UI
            log.write(f"[bold red]/{cmd.name} failed:[/bold red] {exc}")
            return None
        # Modes (Spec B): /mode's handler calls runner.set_mode() synchronously (no
        # pending_coro — same reason Shift+Tab's action_cycle_mode doesn't rebuild
        # anything) but that means nothing else here would repaint the footer badge.
        # Post the same message action_cycle_mode posts so /mode and Shift+Tab agree.
        if cmd.name == "mode":
            self.post_message(ModeChanged(mode=self.runner.mode))
        if cmd.name == "theme" and apply_theme(self):
            # D91: /theme applies the palette live. The handler already made it
            # the active palette, so apply_theme() (no name) registers it on the
            # running app; an unknown name leaves the active palette alone, so
            # the repaint is a no-op. ThemeChanged repaints the store-bound
            # widgets (they re-bake their literal hex off store.theme).
            from ziro_cli.tui.theme import active

            self.post_message(ThemeChanged(theme=active().name))
        coro = self.runner.pending_coro
        if coro is not None:
            self.runner.pending_coro = None
            # A queued apply is always a real coroutine (an ``async def``); _switch
            # marshals it onto the graph loop via run_coroutine_threadsafe.
            # Registry fall-through commands (/capability, /reload-skills, /plugins,
            # …) are utility ops on the SAME session, never a session switch — so
            # they must NOT clear the transcript (unlike /agent /model /thread, which
            # have bespoke branches above and clear via their own _switch calls).
            if cmd.name in _UTILITY_COMMANDS:
                # A plugin install is NOT a session switch: it must not be announced
                # as one ("Switching /plugins install ..."), and the transcript stays.
                self._run_utility(
                    cast("Coroutine[Any, Any, None]", coro),
                    f"/{cmd.name} {arg}".strip(),
                )
            else:
                self._switch(
                    cast("Coroutine[Any, Any, None]", coro),
                    f"/{cmd.name} {arg}".strip(),
                    clear=False,
                )
        # F36: a plugins mutation may add/remove prompt-macro commands — commit runs
        # synchronously in the handler, so re-surface them into the live registry now.
        if cmd.name in ("plugins", "plugin", "reload-plugins"):
            self._refresh_plugin_commands()
        # Final review FIX 2: a typed "/plugins enable|disable|install|remove|reload"
        # runs through this fall-through path (not the PluginPanel), so the "Active
        # plugins" sidebar — otherwise only refreshed by the panel's own toggle/close
        # and by turn boundaries — goes stale until something unrelated happens to
        # touch it. Refresh it here unconditionally so a text command keeps parity
        # with the panel.
        if cmd.name in ("plugins", "plugin", "reload-plugins"):
            self._refresh_plugin_sidebar()
            # A "/plugins config <id>" (or an enable that still needs its options)
            # defers to the config modal: open it now that the command returned.
            self._open_pending_plugin_config()
            # D91: a plugin theme is replaced by the reload (the registry is
            # rebuilt), so the TUI follows the new palette - the same re-apply
            # the REPL does.
            self._reapply_theme()
        # A prompt-macro command queues its expanded turn on pending_human — show a
        # clean plugin label (not the raw expanded blob), then drive it as a turn.
        human = self.runner.pending_human
        if human is not None:
            self.runner.pending_human = None
            if cmd.source == "plugin":
                from ziro_cli.commands.prompt_macros import plugin_command_label

                log.write(f"[dim]{markup_escape(plugin_command_label(cmd.name, arg))}[/dim]")
            else:
                log.add_user(f"/{cmd.name} {arg}".strip())
            self._start_turn(human)
            return None
        # A macro with trusted shell blocks or `context: fork` is finished off the
        # input path (approvals, the fork run), then drives its turn if it makes one.
        macro = getattr(self.runner, "pending_macro", None)
        if macro is not None:
            from ziro_cli.commands.prompt_macros import plugin_command_label

            self.runner.pending_macro = None
            log.write(f"[dim]{markup_escape(plugin_command_label(cmd.name, arg))}[/dim]")
            return self._run_macro(macro, log)
        return None

    async def _run_macro(self, macro: "PendingMacro", log: TranscriptLog) -> None:
        from ziro_cli.commands.macro_runner import finish_pending_macro

        assert self.runner is not None

        def notify(s: str) -> None:
            log.write(f"[yellow]{markup_escape(s)}[/yellow]")

        # The macro phase (shell steps, a blocking fork) counts as a running turn so /stop
        # can cancel it and a line typed meanwhile is queued, not cancelling it.
        self._busy = True
        self._turn_active = True
        self.query_one(WorkingIndicator).start("Running plugin command…  ·  Ctrl+S to stop")
        self.post_message(BusyChanged(busy=True, turn_active=True))
        human = None
        try:
            human = await finish_pending_macro(
                self.runner, macro, approve=self._approve, submit=self._submit, notify=notify,
            )
        except asyncio.CancelledError:
            log.write("[dim]■ stopped[/dim]")
        finally:
            self._busy = False
            self._turn_active = False
            self.post_message(BusyChanged(busy=False, turn_active=False))
        if human is not None:
            await self._drive(human)
        else:  # no turn follows, so replay what arrived meanwhile here
            # D101: the wake is prepared BEFORE the queue drain, so it can be
            # queued BEHIND the lines the user typed (a typed line wins).
            if self._monitor_wake_due:
                self.call_after_refresh(self._drain_monitor_wake)
            if self._build_ready and self._queue.has_ready():
                self.call_after_refresh(self._drain_pending)
            if self._pending_subagent_events:
                self.call_after_refresh(self._drain_subagent_events)
            # D56: the plugin monitor lines that arrived during the turn are
            # written to the transcript now that it is over.
            if self._pending_monitor_lines:
                self.call_after_refresh(self._flush_monitor_lines)

    _VOICE_ON_MSG = (
        "[green]Voice ON.[/green] [dim]Ctrl+R to start/stop recording "
        "(Esc cancels); the reply is read aloud. /voice off to stop.[/dim]"
    )

    def _toggle_voice(self, arg: str) -> None:
        """/voice [on|off]: push-to-talk voice for the TUI. Requires the agent's
        voice_policy.yaml enabled + the voice-local deps + the Piper voice model.

        B4: either failure — policy disabled, or a live build error (deps/model
        missing) — now offers a guided VoiceSetupScreen instead of a dead-end
        message ("give him an option ... download it ... or leave it", per the
        user report), driving the SAME F21 capability-add machinery the
        /capability command uses."""
        assert self.runner is not None  # command handler — only reached when build_ready
        log = self.query_one(TranscriptLog)
        cfg = self.runner.profile.load_voice_config()
        if not cfg.enabled:
            self._offer_voice_setup(arg, log)
            return
        if self._voice_session is None:
            try:
                from ziro.voice.pipeline import VoiceSession

                self._voice_session = VoiceSession.build(cfg)
            except Exception as exc:  # noqa: BLE001
                self._offer_voice_setup(arg, log, extra=[str(exc)])
                return
        self._apply_voice_toggle(arg)

    def _apply_voice_toggle(self, arg: str) -> None:
        """The on/off/bare-toggle switch, shared by a normal /voice call and a
        successful post-setup retry (B4)."""
        log = self.query_one(TranscriptLog)
        want = arg.strip().lower()
        if want == "on":
            self._voice_on = True
        elif want == "off":
            self._voice_on = False
        else:
            self._voice_on = not self._voice_on
        if self._voice_on:
            log.write(self._VOICE_ON_MSG)
        else:
            self._cancel_active_recording()
            log.write("[dim]Voice off.[/dim]")

    def _offer_voice_setup(
        self, arg: str, log: TranscriptLog, extra: "list[str] | None" = None,
    ) -> None:
        """B4: push a VoiceSetupScreen listing what's blocking voice — reusing
        the F21 CapabilityManager's own probe (``describe_missing``) rather than
        reimplementing the policy/deps/model checks. ``extra`` folds in a live
        build exception's text when that's what triggered this (e.g. a
        misconfigured cloud backend that slipped past the capability probe)."""
        from ziro_cli.tui.screens.voice_setup import VoiceSetupScreen

        assert self.runner is not None
        manager = self.runner.capabilities
        missing = manager.describe_missing("voice-local")
        if extra:
            missing = missing + extra
        if not missing:
            missing = ["voice needs setup"]

        def _done(want_setup: bool | None) -> None:
            if want_setup:
                # P2: defer the ENTIRE install-and-enable when busy — manager.add
                # re-registers tools into the shared registry a running turn may
                # still be iterating, so this can't safely run concurrently with
                # a turn even though the popup itself was allowed to open mid-turn.
                if self._defer_or_run(
                    "[dim]voice setup queued, starts when this turn finishes[/dim]",
                    "voice setup",
                    lambda: self._voice_setup_worker(arg),
                ):
                    return
                self.run_worker(
                    self._voice_setup_worker(arg), exclusive=True, group="voice-setup",
                )
            else:
                log.write("[dim]voice setup skipped[/dim]")

        self.push_screen(VoiceSetupScreen(missing), _done)

    async def _voice_setup_worker(self, arg: str) -> None:
        """B4: runs the F21 capability add off the UI thread (pip install / model
        download can be slow), then retries the voice build on success."""
        assert self.runner is not None
        log = self.query_one(TranscriptLog)
        log.write("[dim]installing voice-local…[/dim]")
        manager = self.runner.capabilities
        try:
            res = await asyncio.to_thread(manager.add, "voice-local", mode="auto")
        except Exception as exc:  # noqa: BLE001 — CapabilityInstallError from a
            # failed pip install (network drop, resolver failure), but also e.g.
            # OSError from a disk-full artifact download. An uncaught raise here
            # would crash the whole app (Textual worker, default
            # exit_on_error=True) — the exact dead-end this feature exists to
            # prevent. Report + leave voice off instead.
            log.write(
                f"[red]voice setup failed: {markup_escape(str(exc))}[/red] "
                "[dim]You can retry with /voice or run the guided install "
                "manually (/capability add voice-local)[/dim]"
            )
            return
        if res.deps_pending:
            # escape: a guided command like "pip install ziro[voice-local]" has a
            # literal '[...]' that Rich markup would otherwise try to parse as a
            # style tag (TranscriptLog renders with markup=True).
            guided = [s.detail for s in res.steps if s.kind == "guided"]
            for g in guided:
                log.write(f"[yellow]run: {markup_escape(g)}[/yellow]")
            log.write(
                "[yellow]voice-local isn't fully installed yet. Rerun /voice "
                "once the step above completes.[/yellow]"
            )
            return
        # The policy flip just wrote voice_policy.yaml — re-read (load_voice_config
        # re-parses the file every call), never assume enabled from the add() alone.
        cfg = self.runner.profile.load_voice_config()
        if not cfg.enabled:
            log.write(
                "[yellow]voice-local installed, but the policy flip needs a "
                "restart to take effect here. Restart ziro to turn voice on.[/yellow]"
            )
            return
        try:
            from ziro.voice.pipeline import VoiceSession

            self._voice_session = VoiceSession.build(cfg)
        except Exception as exc:  # noqa: BLE001
            log.write(f"[red]Voice still unavailable: {markup_escape(str(exc))}[/red]")
            return
        self._voice_on = True
        log.write(self._VOICE_ON_MSG)

    def _cancel_active_recording(self) -> None:
        self._clear_record_timer()
        if self._recorder is not None and self._recorder.recording:
            self._recorder.cancel()
            self.query_one(WorkingIndicator).stop()

    def _reset_voice(self) -> None:
        """Drop the voice session + recorder (e.g. on an agent switch)."""
        self._cancel_active_recording()
        self._voice_session = None
        self._voice_on = False
        self._recorder = None

    def action_record(self) -> None:
        """Ctrl+R: toggle push-to-talk. Press once to start the (non-blocking) mic
        stream, press again to stop → transcribe → run the turn. A max-seconds timer
        auto-stops. Recording itself never sets `_busy`, so the stop key always
        works and the UI never freezes."""
        if not self._voice_on or self._voice_session is None:
            return
        if self._recorder is None:
            self._recorder = self._voice_session.make_recorder()
        if self._recorder.recording:
            self._stop_and_transcribe()
        else:
            self._start_recording()

    def action_cancel_record(self) -> None:
        """Esc: discard an in-progress recording (no transcription)."""
        if self._recorder is not None and self._recorder.recording:
            self._clear_record_timer()
            self._recorder.cancel()
            self.query_one(WorkingIndicator).stop()
            self.query_one(TranscriptLog).write("[dim]recording cancelled[/dim]")

    def _start_recording(self) -> None:
        if self._busy:
            return
        # action_record builds the recorder + guarantees a live session before this.
        assert self._recorder is not None
        assert self._voice_session is not None
        try:
            self._recorder.start()
        except Exception as exc:  # noqa: BLE001 — no mic / no PortAudio
            self.query_one(TranscriptLog).write(f"[red]mic unavailable: {exc}[/red]")
            return
        self.query_one(WorkingIndicator).start("🎙 recording: Ctrl+R to stop, Esc to cancel")
        secs = float(getattr(self._voice_session.cfg, "max_record_seconds", 60.0) or 60.0)
        self._record_timer = self.set_timer(secs, self._auto_stop_record)

    def _auto_stop_record(self) -> None:
        if self._recorder is not None and self._recorder.recording:
            self._stop_and_transcribe()

    def _clear_record_timer(self) -> None:
        if self._record_timer is not None:
            self._record_timer.stop()
            self._record_timer = None

    def _stop_and_transcribe(self) -> None:
        # Reached only via action_record / _auto_stop_record while recording is live,
        # so the recorder + session are always present here.
        assert self._recorder is not None
        assert self._voice_session is not None
        self._clear_record_timer()
        audio = self._recorder.stop()
        self.query_one(WorkingIndicator).start("transcribing…")
        self._busy = True  # now busy: transcription + the turn
        session = self._voice_session  # bind non-None for the closure below

        async def run() -> None:
            # ONE worker: transcribe → drive the turn inline (no nested exclusive
            # worker, which would cancel this one). `_busy` stays true throughout;
            # `_drive` clears it + stops the indicator in its finally.
            log = self.query_one(TranscriptLog)
            text = ""
            try:
                # STT is blocking (whisper, lazy cold-start) → off the UI thread.
                text = (await asyncio.to_thread(session.transcribe, audio)).strip()
            except Exception as exc:  # noqa: BLE001 — fail-open
                log.write(f"[red]transcription failed:[/red] {exc}")
            if not text:
                self.query_one(WorkingIndicator).stop()
                self._busy = False
                log.write("[dim](no speech captured: install voice-local for STT)[/dim]")
                return
            log.write(f"[dim]You (voice):[/dim] {text}")
            log.add_user(text)
            assert self.runner is not None  # voice only enabled post-build (build_ready)
            human, _paths = self.runner.make_human(text, attach=None, outside_media=True)
            self.query_one(WorkingIndicator).start()  # switch to "Agent working…"
            await self._drive(human)

        self.run_worker(run(), exclusive=True)

    def _run_utility(self, coro: "Coroutine[Any, Any, None]", notice: str) -> None:
        """Run a queued command coroutine that is a UTILITY op on the same session.

        A plugin install (or a skills reindex) is not a session switch: the transcript
        stays, and nothing is announced as a switch (the old path showed "Switching
        /plugins install ..." and wrote the command into the transcript as one)."""
        assert self.runner is not None  # only invoked from command handlers (build_ready)
        if self._busy:
            return
        self._busy = True
        self.query_one(WorkingIndicator).start(f"{notice}…")
        self.run_worker(self._utility_worker(coro), exclusive=True)

    async def _utility_worker(self, coro: "Coroutine[Any, Any, None]") -> None:
        """The worker body ``_run_utility`` schedules: run the coroutine, refresh the
        footer and the plugin sidebar, and open a config modal the command deferred."""
        from ziro.plugins.text import printable_ascii

        log = self.query_one(TranscriptLog)
        try:
            await self._submit(coro)
            self._path_index = None
            self._refresh_footer()
            self._refresh_plugin_sidebar()
            self._refresh_plugin_commands()  # the hot-load ran in `coro`: a confirmed plugin's `#` commands are new
            await self._refresh_usage()
        except ValueError as exc:  # ModelSwitchRefused carries a plugin hook's reason
            log.write(f"[red]{markup_escape(printable_ascii(str(exc)))}[/red]")
        except Exception as exc:  # noqa: BLE001 — never wedge the UI
            log.write(f"[bold red]command failed:[/bold red] {markup_escape(printable_ascii(str(exc)))}")
        finally:
            self._busy = False
            self.query_one(WorkingIndicator).stop()
            # a command that queued work (a plugin install) may have deferred a config
            # prompt: the modal opens now that the work is done.
            self._open_pending_plugin_config()
            if self._deferred_actions:
                await self._drain_deferred_actions()
            if self._build_ready and self._queue.has_ready():
                self.call_after_refresh(self._drain_pending)  # lines typed meanwhile were queued: they run now, in order

    async def _steer_command(self, arg: str, log: "TranscriptLog", *, await_turn: bool) -> None:
        """``/steer <text>`` (F58): queue a correction for the running turn.

        Idle there is no turn to correct, so the text is sent straight to a turn
        as a NORMAL message: it never goes through command parsing, so a steer
        whose text starts with ``/`` or ``#`` reaches the model instead of the
        command table. With a leading ``@handle`` the command only refuses
        (F47 replaces that branch with child steering).
        """
        address, text = parse_steer(arg)
        if address is not None:
            log.write(f"[yellow]{SUBAGENT_STEER_REFUSED}[/yellow]")
            return
        if not text:
            log.write(f"[dim]{STEER_USAGE}[/dim]")
            return
        if self._turn_running:
            log.write(f"[dim]{markup_escape(queue_steer(self._queue, text))}[/dim]")
            return
        await self._run_plain_line(text, await_turn=await_turn)

    def _side_command(self, arg: str, log: "TranscriptLog") -> None:
        """/side [question] (F44): answer over the settled checkpoint in an overlay. Runs
        beside a turn (``side`` is safe-while-busy): never touches ``_busy``, never queues."""
        from ziro_cli.tui.screens.info_modals import SideAnswerModal

        assert self.runner is not None
        tid = self.runner.thread_id
        history = self._side_history.setdefault(tid, [])
        if not arg:
            if history:
                self.push_screen(SideAnswerModal(history[:-1][-5:], *history[-1]))
            else:
                log.write("[dim]No side question yet: /side <question>[/dim]")
            return
        modal = SideAnswerModal(history[-5:], arg, None)
        self.push_screen(modal)
        self.run_worker(self._side_worker(tid, arg, modal), group="side", exclusive=False)

    async def _side_worker(self, thread_id: str, question: str, modal: "SideAnswerModal") -> None:
        from ziro.plugins.text import printable_ascii

        assert self.runner is not None
        prior = list(self._side_history[thread_id])
        try:
            answer = await self._submit(self.runner.side_question(question, prior, thread_id=thread_id))
        except Exception as exc:  # noqa: BLE001, a failed side question is shown, never raised
            modal.set_error(f"Side question failed: {printable_ascii(str(exc))}")
            return
        # The captured id: kept even if the thread switched or the overlay closed meanwhile.
        self._side_history[thread_id].append((question, answer))
        modal.set_answer(answer)

    async def _fork_command(self, arg: str, log: "TranscriptLog") -> None:
        """/fork [pick|<n>] [name] (F44): fork from settled state only, so refuse mid-turn
        (``fork`` is safe-while-busy precisely so it is refused here, not queued)."""
        from ziro.state.fork import RUNNING, ForkRefused, resolve_fork_target
        from ziro_cli.commands.builtins import _parse_fork_arg
        from ziro_cli.tui.screens.info_modals import ForkPickerModal

        assert self.runner is not None
        if self._busy or self._turn_scheduled:
            log.write(f"[yellow]{RUNNING}[/yellow]")
            return
        kind, n, name = _parse_fork_arg(arg)
        points = await self._submit(self.runner.fork_points())

        def _go(mid: str) -> None:
            assert self.runner is not None
            if self._busy or self._turn_scheduled:  # a turn (e.g. a monitor wake) began while picking
                log.write(f"[yellow]{RUNNING}[/yellow]")
                return
            src = self.runner.thread_id
            self._switch(self._fork_and_resync(mid, name),
                         markup_escape(f"Forked from {src}. Return to the original with /thread {src}."),
                         clear=True, replay_history=True)

        try:
            if kind == "pick":
                resolve_fork_target(points, None)  # refuses an empty thread, or one with nothing left to fork
                self.push_screen(ForkPickerModal(points), lambda mid: _go(mid) if mid else None)
                return
            _go(resolve_fork_target(points, n))
        except ForkRefused as exc:
            log.write(f"[yellow]{markup_escape(str(exc))}[/yellow]")

    async def _fork_and_resync(self, mid: str, name: str | None) -> None:
        """Graph-loop coroutine for ``_switch``: no widget calls (``_switch_worker`` refreshes)."""
        assert self.runner is not None
        await self.runner.fork(at_message_id=mid, name=name)
        await self.runner._resync_plugin_mcp()

    def _apply_login(self, pair: tuple[str, str] | None, plan: SignOutPlan | None) -> None:
        from ziro.hooks.model_switch import ModelSwitchRefused
        from ziro_cli.onboarding import login

        runner = self.runner
        assert runner is not None
        console = _LogConsole(self.query_one(TranscriptLog))
        notice = ("sign out" if plan else f"model → {markup_escape(pair[1])}" if pair else "login updated")

        async def apply() -> None:
            try:
                if plan:
                    if runner.active_provider in plan.labels:
                        runner.hold_pair()
                    message = await asyncio.to_thread(login.sign_out, plan, active=runner.active_provider)
                    console.print(markup_escape(message))
                if pair:
                    provider, model = pair
                    try:
                        await runner.switch_model(model, provider, source="picker", approve=self._approve_cross)
                    except ModelSwitchRefused:
                        runner.keep_pair()
                        await runner.rebind()
                        raise
                    try:
                        await asyncio.to_thread(login.save_default_pair, provider, model)
                    except login.SignInError as exc:
                        console.print(f"[yellow]{markup_escape(login.default_save_error(provider, model, exc))}[/yellow]")
                else:
                    if not plan or runner.active_provider not in plan.labels:
                        runner.keep_pair()
                    await runner.rebind()
            except login.SignInError as exc:
                raise ValueError(str(exc)) from None

        if not self._defer_or_run(
            f"[dim]{notice} queued, applies when this turn finishes[/dim]", notice,
            lambda: self._switch_worker(apply(), notice, clear=False),
        ):
            self._switch(apply(), notice, clear=False)

    def _switch(
        self, coro: "Coroutine[Any, Any, None]", notice: str, *,
        clear: bool, replay_history: bool = False,
    ) -> None:
        """Run an async session switch (/agent, /model, /threads resume) in a
        worker, with the loader, then refresh the footer and (optionally) clear
        the transcript.

        ``replay_history=True`` (the /threads picker's resume) replays the
        NEW thread's history AFTER the clear/notice — /model and /think reuse
        this same helper on the SAME thread with ``clear=False``, so they must
        never replay (it would duplicate messages already on screen)."""
        assert self.runner is not None  # only invoked from command handlers (build_ready)
        if self._busy:
            return
        self._busy = True
        self.query_one(WorkingIndicator).start(f"Switching {notice}…")
        self.run_worker(
            self._switch_worker(coro, notice, clear=clear, replay_history=replay_history),
            exclusive=True,
        )

    async def _switch_worker(
        self, coro: "Coroutine[Any, Any, None]", notice: str, *,
        clear: bool, replay_history: bool = False,
    ) -> None:
        """The worker body ``_switch`` schedules — extracted (P2) so a deferred
        thread/user/settings switch can replay this IDENTICAL clear/refresh/
        replay/notice/error-handling sequence at turn end (``_defer_or_run`` /
        ``_drain_deferred_actions``) instead of a parallel re-implementation
        that could drift from what ``_switch`` does when run immediately."""
        from ziro.plugins.text import printable_ascii

        log = self.query_one(TranscriptLog)
        thread_before = getattr(self.runner, "thread_id", None)
        # F58 Task 7: `/agent` keeps the thread id (and the flavour guard can
        # redirect the requested agent), so the switch is detected on the id
        # RESOLVED after the coro, not on what the command asked for.
        agent_before = getattr(getattr(self.runner, "profile", None), "agent_id", None)
        dropped_steers = 0
        try:
            await self._submit(coro)
            thread_after = getattr(self.runner, "thread_id", None)
            agent_after = getattr(getattr(self.runner, "profile", None), "agent_id", None)
            if thread_after != thread_before:
                self._drop_monitor_ui_state()  # the old thread's lines are not this one's
            if thread_after != thread_before or agent_after != agent_before:
                # The steers, re-invokes and wakes belong to the thread/agent that
                # was left; typed lines keep their place. One clear covers /thread,
                # /new, /user, /agent and /fork (every switch funnels through here).
                dropped_steers = self._queue.clear({"steer", "reinvoke", "wake"})
            self._path_index = None  # agent may have changed: re-read fs policy
            if clear:
                log.clear()
            self._refresh_footer()
            # plugin-config: an /agent switch resolves a DIFFERENT plugin_gate (each
            # agent has its own plugin_config.yaml, and an agent without one surfaces
            # none), and a /user or thread resume changes the thread whose overrides
            # decide the active set. Refresh here — the sidebar is otherwise only
            # touched by the plugin panel/commands, so it kept showing the previous
            # agent's plugins.
            self._refresh_plugin_sidebar()
            await self._refresh_usage()  # agent/model switch → re-derive % vs the
            #                              new model's budget (denominator changed)
            assert self.runner is not None  # _switch is command-only (build_ready)
            log.write(f"[green]{notice}[/green]  [dim]({self.runner.thread_id})[/dim]")
            if dropped_steers:
                log.write(f"[dim]{dropped_steers_notice(dropped_steers)}[/dim]")
            if replay_history:
                await self._replay_history()  # A3: show the resumed thread's history
            if thread_after != thread_before and (problem := await self._waits()):
                self._say_waiting(problem)
        except ValueError as exc:  # ModelSwitchRefused carries a plugin hook's reason
            log.write(f"[red]{markup_escape(printable_ascii(str(exc)))}[/red]")
        except Exception as exc:  # noqa: BLE001 — never wedge the UI
            log.write(f"[bold red]switch failed:[/bold red] {markup_escape(printable_ascii(str(exc)))}")
        finally:
            self._busy = False
            self.query_one(WorkingIndicator).stop()
            # P2 review follow-up: ``_busy`` is also True during /agent-/model-/
            # think-style switches, so a popup mutation committed MID-SWITCH
            # defers too — drain at the switch-end boundary as well, or the
            # action would linger until the NEXT typed message's turn ended
            # (running on the old thread/user first: an ordering violation, with
            # a misleading "applies when this turn finishes" notice when no turn
            # is even running). Same discipline as ``_drive``'s finally: after
            # the ``_busy`` reset, awaited inline (we're already inside the
            # exclusive worker carrying this switch). A DRAINED action itself
            # runs through ``_switch_worker``; its own finally sees the
            # snapshot-cleared (empty) queue here and no-ops, so this cannot
            # recurse.
            if self._deferred_actions:
                await self._drain_deferred_actions()

    async def _start_new_thread(self, *, clear: bool = False) -> None:
        """Start a fresh thread on the same agent/model — the ONE implementation
        behind every entry point: ``/new``, ``Ctrl+N``, the in-chat picker's
        "+ New thread" row, and ``/thread new`` (which absorbed the retired
        ``/clear``).

        Order matters: mint the thread first so ``_resync_plugin_mcp`` and the
        sidebar reconcile against the NEW thread's active plugin set, then clear
        the transcript and reset the footer/meter so no stale state survives.

        Does NOT write its own completion notice — every caller reaches this
        through ``_switch``/``_switch_worker`` (``action_new_thread``, which
        ``/new``, ``Ctrl+N``, and ``/thread new`` all delegate to), which is the
        sole announcer. That keeps every spelling of "start a fresh thread"
        producing byte-identical transcript output."""
        assert self.runner is not None
        if clear:  # SessionEnd hooks run off the loop inside
            await self.runner.clear_conversation()
        else:
            self.runner.new_thread()
        await self.runner._resync_plugin_mcp()
        self._refresh_plugin_sidebar()
        log = self.query_one(TranscriptLog)
        log.clear()
        self._refresh_footer()
        await self._refresh_usage()  # fresh thread → reset tokens + hide meter

    def _defer_or_run(
        self,
        notice_queued: str,
        notice_done: str,
        factory: "Callable[[], Coroutine[Any, Any, None]]",
    ) -> bool:
        """P2 (instant popups): gate ONE mutating popup action behind the busy
        flag, so ``/settings``, ``/thread``, ``/user``, and voice's
        install-and-enable can each open their popup INSTANTLY mid-turn (see
        ``SAFE_WHILE_BUSY_COMMANDS``) while the mutation itself waits for the
        clean turn boundary a running turn needs — e.g. voice install's
        ``manager.add`` re-registers tools into the SHARED registry a running
        turn may be iterating; a thread/user/settings switch rebuilds the
        runner's live session state out from under it.

        Busy → append ``(notice_done, factory)`` to the turn-end drain queue
        (``_drain_deferred_actions``) and log ``notice_queued``; returns True
        so the caller skips its own immediate-path statement. The factory is
        NOT invoked here — creating a coroutine that might never be awaited
        (e.g. a queued pick later superseded) is a RuntimeWarning the test
        suite treats as a finding.

        Idle → does nothing and returns False: the caller runs its OWN
        existing immediate-path statement, unchanged. This is deliberately
        NOT run from here, because producers use two different existing
        mechanisms for "run it now" — a fire-and-forget worker for a picker's
        dismiss-callback (``_switch``), a direct ``await`` for the already-
        ``async def`` ``/thread <id>`` arg path — and forcing a single
        mechanism here would itself be an idle-path behavior change."""
        if not self._busy:
            return False
        self._deferred_actions.append((notice_done, factory))
        try:
            self.query_one(TranscriptLog).write(notice_queued)
        except Exception:  # noqa: BLE001 — transcript not mounted yet
            pass
        return True

    async def _drain_deferred_actions(self) -> None:
        """Busy-end boundary: called from ``_drive``'s ``finally`` (turn end,
        BEFORE the queue drain — a queued input line may target the
        thread/user this drain is about to switch to) and from
        ``_switch_worker``'s ``finally`` (switch end — a mutation can be
        committed mid-/model too). Snapshot-and-clear FIRST: a drained action
        performs its own switch/turn and must never re-trigger (or be
        re-entered by) this same drain. ``self._busy`` is re-asserted at the
        top of every iteration — this coroutine ``await``s inside each factory
        (yielding to the event loop), so without this a keypress landing in
        that gap would race the mutation instead of being queued behind it."""
        actions, self._deferred_actions = self._deferred_actions, []
        if not actions:
            return
        try:
            log: TranscriptLog | None = self.query_one(TranscriptLog)
        except Exception:  # noqa: BLE001 — teardown: /quit with actions queued
            log = None
        for notice_done, factory in actions:
            self._busy = True
            try:
                self.query_one(WorkingIndicator).start(f"Switching {notice_done}…")
            except Exception:  # noqa: BLE001
                pass
            try:
                await factory()
            except Exception as exc:  # noqa: BLE001 — never let a queued action crash
                if log is not None:
                    log.write(f"[bold red]{notice_done} failed:[/bold red] {exc}")
        self._busy = False
        try:
            self.query_one(WorkingIndicator).stop()
        except Exception:  # noqa: BLE001
            pass

    async def _save_transcript(self, arg: str) -> None:
        import json
        from pathlib import Path

        from ziro.graph.state import extract_text, is_steer, is_synthetic_human
        from ziro.graph.steer import strip_steer_note
        from ziro.core.paths import resolve_workspace_data_dir

        assert self.runner is not None  # /save command handler — reached when build_ready
        log = self.query_one(TranscriptLog)
        target = (
            Path(arg) if arg
            else resolve_workspace_data_dir() / "transcripts" / f"{self.runner.thread_id}.json"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        msgs = await self._submit(self.runner.get_state_messages())
        rows = [
            {"type": m.type, "content": f"steer: {strip_steer_note(m)}" if is_steer(m) else extract_text(m.content)}
            for m in msgs if not is_synthetic_human(m)
        ]
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        log.write(f"[dim]Saved {len(rows)} messages → {target}[/dim]")

    @property
    def _turn_running(self) -> bool:
        """F58: a turn is running (or its worker is scheduled) in this front-end.

        The one definition ``/steer`` keys on: ``_busy`` covers a turn (and a
        switch, which has no turn to correct, as the spec's definition says),
        ``_turn_scheduled`` a turn whose worker has not had its first slice yet.
        """
        return self._busy or self._turn_scheduled

    @property
    def _turn_scheduled(self) -> bool:
        """Whether a turn is scheduled in the exclusive worker (or its drain).

        The flag follows the WORKER: a worker that was replaced or cancelled
        before its coroutine took a first step never runs the coroutine's
        ``finally`` (and Textual posts no state change for it either), so a
        flag that only the coroutine clears would stay set forever and the TUI
        would queue every later line. A cancelled or finished worker is
        therefore not a scheduled turn."""
        if not self._turn_scheduled_flag:
            return False
        worker = self._scheduled_worker
        if worker is not None and (worker.is_cancelled or worker.is_finished):
            self._turn_scheduled_flag = False
            self._scheduled_worker = None
        return self._turn_scheduled_flag

    @_turn_scheduled.setter
    def _turn_scheduled(self, value: bool) -> None:
        self._turn_scheduled_flag = value
        self._scheduled_worker = None  # the caller that schedules assigns the new worker

    def _schedule_worker(self, coro: "Coroutine[Any, Any, None]") -> None:
        """Run ``coro`` in the exclusive worker and mark a turn as SCHEDULED.

        A worker that cannot even be created clears the mark again (and closes
        the coroutine it will never await), so the TUI cannot stay stuck on
        "queued (after current turn)"."""
        self._turn_scheduled = True
        try:
            self._scheduled_worker = self.run_worker(coro, exclusive=True)
        except BaseException:
            self._turn_scheduled = False
            coro.close()
            raise

    def on_worker_state_changed(self, event: "Worker.StateChanged") -> None:
        """The scheduled turn's worker ended: whatever was queued behind it runs."""
        from textual.worker import WorkerState

        if event.worker is not self._scheduled_worker:
            return  # an older worker's end: a newer turn was scheduled since
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._turn_scheduled = False
            if self._queue.has_ready(hold_messages=self._hold_messages()):
                self.call_after_refresh(self._drain_pending)

    def _start_turn(self, human: "HumanMessage") -> None:
        """Live-input path: schedule the turn in the exclusive worker (non-blocking,
        so typing stays responsive). The queue-drain path awaits ``_drive`` directly.

        The flag marks the turn as SCHEDULED: the worker is exclusive, so a
        second turn worker would cancel this one. Every other turn start (the
        wake, the queue drain) checks it and waits instead."""
        self._schedule_worker(self._drive_turn(human))

    async def _drive_turn(self, human: "HumanMessage") -> None:
        """Run one scheduled turn and clear the scheduled flag when it ends."""
        try:
            await self._drive(human)
        finally:
            self._turn_scheduled = False

    def _show_help(self) -> None:
        """/help: a scrollable popup listing commands grouped under
        HELP_CATEGORIES sections (the REPL keeps its grouped transcript-text
        renderer — this TUI-only surface pushes a popup instead)."""
        from ziro_cli.tui.screens.info_modals import HelpModal

        self._hide_suggestions()
        self.push_screen(
            HelpModal(
                self.commands.core_commands() if self.commands else [],
                n_plugin=len(self.commands.plugin_commands()) if self.commands else 0,
            )
        )

    async def _begin_turn(self) -> None:
        # F26: busy/indicator set HERE (not in _start_turn) so the awaited drain path
        # manages them too.
        self._busy = True
        self._turn_active = True
        # Seed the stream with the thread's messages so far, so the values snapshots
        # (which carry the whole persisted thread) surface only THIS turn's new
        # tool/answer events — never replay prior turns. get_state_messages is
        # fail-safe ([] on miss), so a fresh thread just starts with an empty baseline.
        prior = await self.runner.get_state_messages() if self.runner is not None else []
        code_mode = self.runner is not None and load_code_config(self.runner.profile).mode != "off"
        self._stream = TurnStream(baseline=prior, code_mode=code_mode)
        self._reasoning_t0 = None
        self._answer_committed = False
        self.query_one(WorkingIndicator).start("Agent working…  ·  Ctrl+S to stop")
        self.post_message(BusyChanged(busy=True, turn_active=True))

    def _end_turn(self) -> None:
        self._busy = False
        self._turn_active = False
        self.post_message(BusyChanged(busy=False, turn_active=False))
        try:
            self.query_one(LiveTurn).clear()   # never leave a stale tail
        except Exception:  # noqa: BLE001
            pass
        self._stream = None
        self._show_fallback_notices()

    def _report_stopped(self) -> None:
        """/stop or Ctrl+S cancelled the turn — keep any partial streamed work, then report.
        A shutdown-time cancellation arrives after the widgets are gone, so this is best-effort."""
        try:
            live = self.query_one(LiveTurn)
            log = self.query_one(TranscriptLog)
            if live.has_answer:
                log.add_agent(live.take_answer())
            else:
                self._commit_reasoning_if_open(log, live)
            live.clear()
            log.write("[dim]■ stopped[/dim]")
        except Exception:  # noqa: BLE001 — app tearing down; nothing to report to
            pass

    async def _waits(self) -> str | None:
        """Why the open chat cannot send now (its provider is signed out), or None."""
        check = getattr(self.runner, "waits_for", None)
        if check is None:
            return None
        try:
            return await self._submit(check())
        except Exception as exc:  # noqa: BLE001 - a chat that cannot be built again waits too
            return str(exc)

    def _say_waiting(self, problem: str) -> None:
        self.query_one(TranscriptLog).write(f"[yellow]{markup_escape(problem)}[/yellow]")

    def _report_turn_error(self, exc: Exception) -> None:
        from ziro_cli.onboarding.login import login_refused

        refused = login_refused(exc, getattr(self.runner, "active_provider", None) or "")
        if refused:
            self._say_waiting(refused)
        else:
            from ziro_cli.turn_errors import turn_error_text

            self.query_one(TranscriptLog).write(f"[bold red]error:[/bold red] {markup_escape(turn_error_text(exc))}")

    async def _drive(self, human: "HumanMessage") -> None:
        if problem := await self._waits():  # a wake, a re-invoke or a command's turn
            self._say_waiting(problem)
            return
        handle = self._begin_steer_turn()
        await self._begin_turn()
        from ziro.runtime.turns import TurnBusy  # local: the turn runtime is already loaded by now

        try:
            res = await self._submit_turn(human)
            shown = await self.runner.display_reply(res) if self.runner is not None else None
            self._finalize_turn(res, shown=shown)
            # F11: read the reply back aloud when voice is on (fail-open).
            if self._voice_on and self._voice_session is not None:
                await asyncio.to_thread(self._voice_session.speak, res.reply)
        except asyncio.CancelledError:
            self._report_stopped()
            # The cancelled run left the langfuse tracer mid-span; swap in a fresh
            # handler so later turns trace cleanly (see TurnRunner.reset_langfuse).
            if self.runner is not None:
                self.runner.reset_langfuse()
        except TurnBusy as exc:  # another process runs this thread: say so, keep the input usable
            self.query_one(TranscriptLog).write(f"[yellow]{markup_escape(str(exc))}[/yellow]")
        except Exception as exc:  # surface, never wedge the UI
            self._report_turn_error(exc)
        finally:
            try:
                # F58: settle the turn's steers BEFORE any deferred switch: a switch
                # drops what still waits, so a steer restored afterwards would be lost.
                await self._end_steer_turn(handle)
            finally:
                self._clear_turn_signal()
                self._end_turn()
            # Spinner visibility is now owned by the busy watcher (BusyChanged above
            # flips store.busy → WorkingIndicator.stop()), so no direct stop() here.
            # A modal (e.g. an approval prompt) may have taken focus during the turn —
            # return it to the input so the user can type immediately afterwards.
            try:
                self.query_one(ChatInput).focus()
            except Exception:  # noqa: BLE001 — input not mounted / shutting down
                pass
            # P2: apply any popup mutations queued while this turn was running —
            # BEFORE replaying queued input lines (a queued line may target the
            # thread/user this drain is about to switch to). `await`ed directly
            # (not scheduled via run_worker): we're already inside the exclusive
            # worker that ran this turn, and starting another exclusive worker
            # from here would cancel this one mid-finally.
            if self._deferred_actions:
                await self._drain_deferred_actions()
            # D101: a monitor line that arrived during the turn may start the
            # next one (the wake waits for the turn boundary). It is scheduled
            # BEFORE the queue drain: the wake is queued BEHIND the lines the
            # user typed (a typed line always wins), so the drain must see it.
            if self._monitor_wake_due:
                self.call_after_refresh(self._drain_monitor_wake)
            # Replay anything typed while the turn ran, in order, once it's done.
            # The drain also carries the prepared monitor wake, so it is
            # scheduled whenever the queue holds anything that can run: F58
            # Task 8's hold leaves a waiting typed line to the child-finish
            # drain, so it never schedules a drain that would only return.
            if self._build_ready and self._queue.has_ready(
                hold_messages=self._hold_messages()
            ):
                self.call_after_refresh(self._drain_pending)
            # Phase 2: deliver background-subagent completions that arrived during
            # the turn, now that it's over (after input replay — a re-invoke turn
            # should not jump an actually-typed line).
            if self._pending_subagent_events:
                self.call_after_refresh(self._drain_subagent_events)
            # D56: the plugin monitor lines that arrived during the turn are
            # written to the transcript now that it is over.
            if self._pending_monitor_lines:
                self.call_after_refresh(self._flush_monitor_lines)
            # F28 N1: the AI thread title lands fire-and-forget ~1-2s after the
            # first turn (ziro.core.thread_titles, via run_turn) — refresh the
            # footer once more so the generated name appears without waiting for
            # the next turn. Idempotent (a no-op if the title is still the
            # fallback). Guarded: no runner yet (boot mode) → nothing to refresh.
            if self.runner is not None:
                self.set_timer(2.5, self._refresh_footer)

    def _on_event(self, ev: dict) -> None:
        """Stream sink → incremental paint.

        The turn runs in an async worker on the app's event loop, so widget
        mutation is already on the UI thread — call the widgets directly. Raw
        token/state events are translated by the per-turn TurnStream into
        high-level display events (reasoning/answer/tool_start/tool_end).
        """
        stream = self._stream
        kind = ev.get("type")
        if kind == "token":
            if stream is None:
                return
            for se in stream.on_token(ev.get("chunk")):
                self._dispatch_stream_event(se)
        elif kind == "state":
            values = ev.get("values") or {}
            self.post_message(StateChanged(
                todos=values.get("todos", []),
                active_tools=values.get("active_tools", []),
                used_tokens=read_total_tokens(values),
            ))
            if stream is None:
                return
            for se in stream.on_state(values):
                self._dispatch_stream_event(se)
        elif kind == "custom" and stream is not None:
            for se in stream.on_custom(ev.get("data")):
                self._dispatch_stream_event(se)

    def _dispatch_stream_event(self, se: "StreamEvent") -> None:
        """Apply one high-level display event, honouring commit boundaries so
        scrollback order matches the true reasoning ↔ tool ↔ answer interleave."""
        live = self.query_one(LiveTurn)
        log = self.query_one(TranscriptLog)
        if se.kind == "notice":
            log.write(f"[dim]{markup_escape(se.text)}[/dim]")
            return
        if se.kind == "reasoning":
            if self._reasoning_t0 is None:
                self._reasoning_t0 = time.monotonic()
            live.push_reasoning(se.text)
            self._set_phase("Thinking…")
        elif se.kind == "answer":
            self._commit_reasoning_if_open(log, live)
            live.push_answer(se.text)
            self._set_phase("Responding…")
        elif se.kind == "tool_start":
            if live.has_answer:               # close an open answer span first
                log.add_agent(live.take_answer())
                self._answer_committed = True
            self._commit_reasoning_if_open(log, live)
            log.commit_tool_start(se.name, se.args)
            self._set_phase(f"Using {se.name}…")
        elif se.kind == "tool_end":
            log.commit_tool_end(se.status, se.preview)
            self._sync_mode_badge(se)
        elif se.kind == "code_start":
            log.commit_code(se.text)
        elif se.kind == "code_call_start":
            self._set_phase(f"Using {se.name} from code…")
        elif se.kind == "code_call_end":
            log.commit_code_call(se.name, se.args, se.status, se.text)

    def _sync_mode_badge(self, se: "StreamEvent") -> None:
        """Repaint the mode badge when a tool transitioned the thread's mode
        mid-turn. ``exit_plan_mode`` (plan → its ``exec_mode``) writes
        threads.json DIRECTLY, bypassing ``runner.mode`` and posting no
        ``ModeChanged`` — so without a re-sync the badge stays stale on ``[PLAN]``
        through the whole execution phase.

        Re-sync on EVERY tool_end, NOT gated on the ``exit_plan_mode`` tool name:
        the interrupt-resumed ``exit_plan_mode`` ToolMessage comes back with
        ``name=None`` (verified in live traces + tui.log — TurnStream then falls
        back to the literal ``"tool"``), so the old ``se.name == "exit_plan_mode"``
        gate never matched and the badge never repainted in a real run. Syncing on
        any tool_end makes the badge self-heal on the next tool activity regardless
        of which tool changed the mode. ``sync_mode_from_thread`` self-gates — it
        only returns True (and we only post ``ModeChanged``) when the persisted
        mode actually differs from ``runner.mode`` — so a no-drift tool_end is a
        single cheap threads.json read and nothing else."""
        runner = self.runner
        sync = getattr(runner, "sync_mode_from_thread", None)
        if runner is None or sync is None:
            return
        try:
            changed = sync()
        except Exception as exc:  # noqa: BLE001 — a badge sync must never break the turn
            from loguru import logger

            logger.warning("mode badge sync failed on tool_end {!r}: {}", se.name, exc)
            return
        if changed:
            self.post_message(ModeChanged(mode=runner.mode))

    def _commit_reasoning_if_open(self, log: "TranscriptLog", live: "LiveTurn") -> None:
        if live.has_reasoning:
            elapsed = 0.0
            if self._reasoning_t0 is not None:
                elapsed = time.monotonic() - self._reasoning_t0
            live.take_reasoning()
            log.commit_reasoning(elapsed)
            self._reasoning_t0 = None

    def _finalize_turn(self, res: "TurnResult", *, shown: str | None = None) -> None:
        """Commit the streamed turn to scrollback + reconcile with res.reply. ``shown`` (MessageDisplay)
        replaces only what is printed: state, the checkpoint and voice keep res.reply."""
        log = self.query_one(TranscriptLog)
        live = self.query_one(LiveTurn)
        self._commit_reasoning_if_open(log, live)
        if shown and shown != res.reply:
            if live.has_answer:
                live.take_answer()
            log.add_agent(shown)
            self._answer_committed = True
        elif live.has_answer:
            log.add_agent(live.take_answer())
            self._answer_committed = True
        live.clear()
        # If nothing ever streamed as answer text (guardrail block, non-streaming
        # model, empty-reply fallback), commit the authoritative assembled reply so
        # the turn is never blank. When answer text DID stream, its committed spans
        # already equal res.reply — do not double-commit.
        if not self._answer_committed and res.reply:
            log.add_agent(res.reply)
        # Plugin auto-update results, queued by its own thread: shown from here (the UI thread).
        from ziro.plugins import autoupdate

        for n in autoupdate.drain_notices():
            self.notify(n, timeout=15, markup=False)
        self._refresh_lsp_badge()

    def _set_phase(self, label: str) -> None:
        try:
            self.query_one(WorkingIndicator).set_phase(f"{label}  ·  Ctrl+S to stop")
        except Exception:  # noqa: BLE001 — indicator not mounted / shutting down
            pass

    async def _approve(self, req: InterruptRequest) -> InterruptResponse:
        """Approval raised in direct reply to a key the user pressed (model switch, macro): a
        ``session`` item in the queue, so it waits behind a request already shown."""
        assert self.runner is not None
        self._direct.add(id(req))
        try:
            return await asyncio.wrap_future(self.runner.queue.push(req, scope="session"))
        finally:
            self._direct.discard(id(req))

    def _attach_queue(self) -> None:
        """Become the session queue's consumer for the life of the app (idempotent per queue)."""
        loop, queue = self._ui_loop, getattr(self.runner, "queue", None)
        if loop is None or queue is None or queue is self._queue_attached:
            return
        for off in self._queue_off:
            off()
        self._queue_attached = queue
        # call_soon_threadsafe, never call_from_thread: that blocks the graph thread on the UI loop.
        self._queue_off = [
            queue.attach_consumer(),
            queue.subscribe(lambda: loop.call_soon_threadsafe(self._on_queue_change)),
        ]
        self._on_queue_change()

    def _on_queue_change(self) -> None:
        """UI loop: keep the one modal in step with the queue; the worker opens the next."""
        if self.runner is None or self._queue_attached is None:
            return
        queue = self._queue_attached
        modal = self._approval_modal
        if modal is not None:
            shown = queue.current()
            if shown is None or shown.seq != modal.pending.seq:
                self._close_approval_modal()  # cancelled: no key press needed
            else:
                modal.set_count(len(queue))
            return
        n = len(queue)
        if not n:
            self._set_request_badge("")
            return
        if self._opening:  # a worker is about to show the modal
            return
        if self._input_busy() and not self._next_is_direct(queue):
            # The user is mid-sentence and the request is unsolicited: badge the
            # count instead of stealing focus. A request the user just triggered
            # (a model switch / macro approval) still opens the modal at once.
            self._set_request_badge(f"{n} requests (ctrl+r)")
            return
        self._opening = True
        self._set_request_badge("")
        self.run_worker(self._show_approvals(queue), group="approvals", exclusive=False)

    def _input_busy(self) -> bool:
        """The ChatInput has focus AND holds text (the user is typing, not idling)."""
        try:
            inp = self.query_one(ChatInput)
        except Exception:  # noqa: BLE001 - input not mounted yet
            return False
        return bool(inp.value) and inp.has_focus

    def _next_is_direct(self, queue: "ApprovalQueue") -> bool:
        """The next item to show was raised in direct reply to a key the user pressed."""
        items = queue.items()
        return bool(items) and id(items[0].req) in self._direct

    def _set_request_badge(self, text: str) -> None:
        """Show or clear the footer's ``N requests (ctrl+r)`` badge. Never raises."""
        try:
            self.query_one(StatusFooter).set_request_badge(text)
        except Exception:  # noqa: BLE001 - footer not mounted / shutting down
            pass

    def action_open_approvals(self) -> None:
        """Ctrl+R: open the queued approvals modal; with none queued, fall back to voice record."""
        queue = getattr(self.runner, "queue", None) if self.runner is not None else None
        if (queue is not None and len(queue) and self._approval_modal is None
                and not self._opening):
            self._opening = True
            self._set_request_badge("")
            self.run_worker(self._show_approvals(queue), group="approvals", exclusive=False)
        else:
            self.action_record()

    async def _show_approvals(self, queue: "ApprovalQueue") -> None:
        """Show ``queue.next()`` in a modal, then the next one; the modal answers its own item."""
        try:
            while (pending := queue.next()) is not None:
                # Don't leave the slash-command popup open behind the modal: it would capture
                # Up/Down after the modal closes.
                self._hide_suggestions()
                req = pending.req
                modal_cls: type[QueueModal]
                if req.kind == InterruptKind.ASK_USER_QUESTION:
                    modal_cls = QuestionModal
                elif req.kind == InterruptKind.PLAN_APPROVAL:
                    modal_cls = PlanApprovalModal
                elif req.kind == InterruptKind.RESUME_TURN:
                    modal_cls = ResumeTurnModal
                else:
                    modal_cls = ApprovalModal
                try:
                    modal = modal_cls(
                        pending, queue, unsolicited=id(req) not in self._direct, clock=self._modal_clock
                    )
                    self._approval_modal = modal
                    await self.push_screen_wait(modal)
                    self._approval_modal = None
                except Exception as exc:  # noqa: BLE001 - a modal that cannot render must not hang the turn
                    self._close_approval_modal()
                    queue.fail(pending.seq, exc)
        finally:
            # A cancelled worker leaves its modal shielded on the stack: pop it (the item stays
            # queued and is shown again), then let the queue start a fresh worker if needed.
            self._close_approval_modal()
            try:
                self.query_one(ChatInput).focus()
            except Exception:  # noqa: BLE001 - input not mounted / shutting down
                pass
            self._opening = False
            self._on_queue_change()

    def _close_approval_modal(self) -> None:
        """Pop the tracked modal without answering its item. Idempotent and never raises."""
        modal, self._approval_modal = self._approval_modal, None
        if modal is None:
            return
        try:
            if modal in self.screen_stack:
                modal.close_unanswered()
        except Exception:  # noqa: BLE001 - already popped / stack mid-mutation
            pass


def run_tui(runner: TurnRunner) -> None:
    """Synchronous launcher (assumes ``runner.session()`` already entered)."""
    ZiroTUI(runner).run()
