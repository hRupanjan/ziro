import argparse
import asyncio
import contextlib
import inspect
import threading
import uuid
from collections.abc import Callable, MutableMapping
from typing import TYPE_CHECKING, Any, TextIO

from rich.console import Console, Group
from rich.rule import Rule
from rich.text import Text
from rich.theme import Theme as RichTheme

from ziro_cli.tui.theme import ASH, BONE, NEON, SLATE, ThemedMarkdown
if TYPE_CHECKING:
    from pathlib import Path

    from langchain_core.messages import HumanMessage

    from ziro.queue.session import QueueItem, SessionQueue, TurnSteers
    from ziro_cli.commands.session import ChatSession

# F26: the rest of the app surface (commands/session/graph/memory) pulls in the graph
# stack (torch). It is used only by the REPL ``chat`` and is imported lazily there, so
# ``import ziro_cli.main`` stays torch-free and the TUI shell (``_launch_tui``) can paint
# before torch loads — the engine builds on the background thread.

# Consolidation §6: fire-and-forget LLM titling tasks, held so they aren't GC'd
# mid-flight (a bare create_task() ref can be collected before it completes).
_TITLE_TASKS: set = set()

#: F58 ``deliver_when: all_idle``: how often the REPL's consumer re-checks the
#: hold while every queued line waits for a background subagent. The REPL has no
#: subagent-done push, so a held line is released by this poll (tests shrink it).
REPL_HOLD_POLL_S = 1.0


# Centralized REPL palette — mirrors the ziro TUI theme so the two faces match.
REPL_THEME = RichTheme(
    {
        # The human's turn carries the accent; the agent's label stays quiet, so
        # the two speakers are told apart by contrast instead of two similar greens.
        "you": f"bold {NEON}",
        "agent": f"bold {ASH}",
        "meta": SLATE,
        "wordmark": f"bold {BONE}",
        "rule.line": NEON,
    }
)


def render_banner(
    agent_id: str, model: str, user_id: str, thread_id: str,
    effort: str | None = None, name: str | None = None, provider: str | None = None,
) -> Group:
    """The REPL startup banner: amber rule, ZIRO wordmark, dim session lines.

    ``name`` (the meta.yaml display name) is shown as the agent's identity; the
    machine ``agent_id`` is still used for the copy-paste resume command. ``effort``
    (F15) appends the live reasoning effort to the head line when set."""
    head = Text()
    head.append("ZIRO", style="wordmark")
    head.append("    ")
    head.append(f"{name or agent_id} / {model or 'env default'}", style="agent")
    if provider:
        head.append(f" ({provider})", style="agent")
    if effort:
        head.append(f"  ·  think: {effort}", style="meta")
    session = Text(f"user {user_id}  ·  thread {thread_id}", style="meta")
    resume = Text(
        f"resume:  ziro{_home_flag()} --user {user_id} "
        f"--agent {agent_id} --thread {thread_id}",
        style="meta",
    )
    return Group(Rule(style="rule.line"), head, session, resume)


def _resolve_initial_theme(flag: str | None) -> str:
    """Startup theme precedence: --theme flag > saved pref > 'ziro'."""
    from ziro.core.ui_prefs import get_theme_pref

    return flag or get_theme_pref() or "ziro"


def _initial_theme_state(flag: str | None) -> tuple[str, bool]:
    """The startup theme and whether it still has to be applied later.

    A PLUGIN theme (``<plugin>:<slug>``) cannot resolve before the plugin
    registry exists, and the registry is only built by the engine build - so
    the palette is applied after that build (like the TUI's ``attach_runner``).
    The second value is True when the theme is still pending."""
    from ziro_cli.tui.theme import set_active

    theme_name = _resolve_initial_theme(flag)
    try:
        set_active(theme_name)
    except Exception:  # noqa: BLE001 — unknown saved/flagged theme → ziro
        set_active("ziro")
        return theme_name, True
    return theme_name, False


def _apply_startup_theme(console: Console, theme_name: str) -> bool:
    """Apply the startup theme NOW that the plugin registry exists (D91).

    A PLUGIN theme (``<plugin>:<slug>``) cannot resolve before the engine
    build created the registry, so the REPL applies it here - exactly like the
    TUI's ``attach_runner`` does. Returns True when the theme was applied; a
    theme that is really gone (its plugin was removed, or the name is a typo)
    falls back to the default and the user is told why."""
    from rich.markup import escape

    from ziro_cli.tui.theme import active, set_active, to_rich_theme

    try:
        set_active(theme_name)
    except Exception:  # noqa: BLE001 — an unknown theme is not fatal
        console.print(
            f'[yellow]Theme "{escape(theme_name)}" is not available; using "ziro".[/yellow]'
        )
        return False
    # The console was built with the default palette: the new one is pushed on
    # top of it, so the themed styles (you, agent, meta, wordmark, rule.line)
    # follow the plugin palette.
    console.push_theme(to_rich_theme(active()))
    return True


def _resolve_headless_flavour(flag: str | None, user_id: str) -> str | None:
    """Headless (-p / chat_once) flavour resolution — never prompts: --flavour
    flag > the user's remembered last_flavour > the sole configured flavour
    (if exactly one exists). ``None`` otherwise (no flavour scoping, exactly
    today's pre-flavour behavior)."""
    if flag:
        return flag
    from ziro.state.users import last_flavour

    resolved = last_flavour(user_id)
    if resolved:
        return resolved
    try:
        from ziro.core.agent_profiles import list_flavour_names

        names = list_flavour_names()
    except Exception:  # noqa: BLE001 — a broken flavour layer must not kill headless
        return None
    return names[0] if len(names) == 1 else None


async def _take_pending_turn(session: "ChatSession", console: Console) -> "HumanMessage | None":
    """The turn a handled command queued: a macro (it wins over ``pending_human``) finished
    first, else the plain human message. ``None`` when nothing was queued or the macro aborted."""
    import rich.markup

    from ziro_cli.commands.macro_runner import finish_pending_macro

    async def _inline(c):  # type: ignore[no-untyped-def]
        return await c

    macro, session.pending_macro = session.pending_macro, None
    human, session.pending_human = session.pending_human, None
    if macro is None:
        return human
    return await finish_pending_macro(
        session, macro,
        approve=lambda req: asyncio.wrap_future(
            session.approval_queue.push(req, scope="session")
        ),
        submit=_inline,
        notify=lambda s: console.print(f"[yellow]{rich.markup.escape(s)}[/yellow]"),
    )


def _queue_line(
    queue: "SessionQueue", console: Console, line: str, *, hold_exempt: bool = False,
) -> bool:
    """Queue one typed line. A full queue REFUSES it and says so: the producer
    reads the terminal on the REPL's loop, so it must never block on a full queue
    (one rule for both front-ends). ``False`` means the line was not queued.

    ``hold_exempt`` marks a line typed while no turn was running, so
    ``deliver_when: all_idle`` never holds it (user decision 2026-11-17)."""
    if queue.put("message", line, hold_exempt=hold_exempt) is not None:
        return True
    console.print(f"[yellow]queue full ({queue.max_messages}), line not queued[/yellow]")
    return False


def _route_typed_line(
    session: "ChatSession", queue: "SessionQueue", console: Console, line: str, *,
    turn_running: bool, all_idle: bool = False,
) -> None:
    """Route one line the REPL producer read (F58 Task 7).

    Only the queue's own commands run at once: ``/stop`` (the consumer is
    mid-turn, so queuing it would be too late), ``/steer`` (it corrects the turn
    in flight) and ``/queue`` (it inspects and edits the queue). Every other
    line, every other slash command included, becomes a ``message`` item, so a
    command typed mid-turn can never swap ``session.graph`` or the thread under
    the in-flight turn (spec 4.2).

    ``/steer`` is queued as a ``steer`` item even when no turn is running: the
    consumer pops it at once and runs it as a PLAIN message, so text starting
    with ``/`` (or ``#``) reaches the model instead of the command parser. It is
    announced only mid-turn; idle, the text simply becomes the next turn.

    A ``message`` is marked ``hold_exempt`` when the producer read it while no
    turn was running: ``deliver_when: all_idle`` holds lines typed DURING a turn,
    and a line typed while idle is sent at once (user decision 2026-11-17),
    unless a held line is already waiting: then it queues behind that line, so
    the user's lines keep the order they were typed in.
    """
    from ziro_cli.commands.builtins import is_stop_command
    from ziro_cli.commands.queue_cmds import (
        SUBAGENT_STEER_REFUSED,
        STEER_USAGE,
        apply_queue,
        parse_steer,
        steer_queued,
    )

    if is_stop_command(line):
        if session.request_stop():
            console.print("[meta]■ stopping…[/meta]")
        else:
            console.print("[dim]Nothing is running.[/dim]")
        return
    name = line[1:].partition(" ")[0].strip().lower() if line.startswith("/") else ""
    arg = line[1:].partition(" ")[2]
    if name == "steer":
        address, text = parse_steer(arg)
        if address is not None:
            console.print(SUBAGENT_STEER_REFUSED, style="yellow", markup=False)
            return
        if not text:
            console.print(STEER_USAGE, style="dim", markup=False)
            return
        queue.put("steer", text)
        if turn_running:
            console.print(steer_queued(text), style="dim", markup=False)
        return
    if name == "queue":
        for row in apply_queue(queue, arg):
            console.print(row, style="dim", markup=False)
        return
    # An idle chat line is exempt only when no held line waits: otherwise it
    # would overtake that line, so it queues behind it and is held with it.
    # An idle slash command stays exempt: holding `/tasks` behind a child would
    # make the REPL look hung and hide the child that holds it.
    behind_held = (
        not turn_running and not line.startswith("/") and queue.has_held_messages()
    )
    if _queue_line(queue, console, line, hold_exempt=not turn_running and not behind_held):
        # The notice names a hold, so only ``all_idle`` (the one mode that holds)
        # shows it; under ``turn_end`` the line simply runs next.
        if behind_held and all_idle:
            console.print(f"queued (behind waiting lines): {line}", style="dim", markup=False)


def _clear_switched_queue(
    queue: "SessionQueue", console: Console, session: "ChatSession", *,
    thread_before: str | None, agent_before: str | None,
) -> None:
    """Drop the queued work that belonged to the thread or agent left behind (F58).

    The REPL's equivalent of the TUI's clear in ``_switch_worker``: ``/thread``,
    ``/new``, ``/user``, ``/agent`` and ``/fork`` all run inside the consumer,
    so the switch is seen here, at the end of the item that performed it. Typed
    messages keep their place; only steers, re-invokes and wakes are the old
    thread's. Called AFTER the turn's settle, so an undelivered steer that went
    back to waiting is counted and dropped too (spec revision 9).
    """
    from ziro_cli.commands.queue_cmds import dropped_steers_notice

    thread_after = getattr(session, "thread_id", None)
    agent_after = getattr(getattr(session, "profile", None), "agent_id", None)
    if thread_after == thread_before and agent_after == agent_before:
        return
    dropped = queue.clear({"steer", "reinvoke", "wake"})
    if dropped:
        console.print(f"[dim]{dropped_steers_notice(dropped)}[/dim]")


def _repl_holds_messages(queue_cfg: object, session: "ChatSession") -> bool:
    """F58 ``deliver_when: all_idle``: whether a typed line waits for the children.

    ``running`` counts only children still ``running`` or ``queued``: the
    registry lists a finished run until something reads it, and a finished,
    unread child must never hold the queue (spec revision 10). A read that fails
    releases the lines: holding them forever on a broken registry is worse than
    delivering them."""
    if str(getattr(queue_cfg, "deliver_when", "turn_end")) != "all_idle":
        return False
    try:
        from ziro.subagents.orchestrator import list_background_subagents

        runs = list_background_subagents(str(getattr(session, "thread_id", "") or ""))
    except Exception as exc:  # noqa: BLE001 - a fleet read never holds the queue
        from loguru import logger

        logger.opt(exception=exc).warning("the background subagents could not be listed")
        return False
    return any(str(run.get("status") or "") in ("running", "queued") for run in runs)


async def _next_queue_item(
    queue: "SessionQueue", changed: asyncio.Event, stop: asyncio.Event,
    *, hold: "Callable[[], bool] | None" = None,
) -> "QueueItem | None":
    """The next item to run, waiting for one without blocking the REPL's loop.

    ``changed`` is set by ``queue.on_change``, which always runs on the thread
    that changed the queue. The producer puts on this (the REPL's) loop and a
    handle's ``take``/``drop`` fire no callback, so nothing here is ever set from
    the graph thread. ``None`` means the producer asked the session to stop.

    ``hold`` is ``deliver_when``'s hold (recomputed before every pop, so a child
    that finished meanwhile releases the line at once). The REPL has no
    subagent-done push, so while the only queued lines are held the wait is
    bounded by ``REPL_HOLD_POLL_S`` and re-checks (spec revision 7)."""
    while not stop.is_set():
        if not queue.has_ready(hold_messages=bool(hold is not None and hold())):
            changed.clear()  # clear BEFORE the re-check, so a put in between is not lost
            if not queue.has_ready(hold_messages=bool(hold is not None and hold())):
                waits = {
                    asyncio.create_task(changed.wait()),
                    asyncio.create_task(stop.wait()),
                }
                try:
                    await asyncio.wait(
                        waits, timeout=REPL_HOLD_POLL_S,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for wait in waits:
                        wait.cancel()
        item = queue.pop_next(
            queue.begin_drain(), hold_messages=bool(hold is not None and hold())
        )
        if item is not None:
            return item
    return None


async def _settle_repl_turn(
    queue: "SessionQueue", handle: "TurnSteers", session: "ChatSession",
) -> None:
    """Close a turn's steer handle and settle it by what the turn's state recorded.

    The REPL has no stream, so turn end is the only confirmation point: the tokens
    in ``steers_delivered`` were committed by a step, so those steers are done and
    every other one this handle took goes back to the front of the queue - a turn
    that failed to deliver loses nothing. The settle is unconditional (a nested
    ``finally``): a failed read means nothing is known to be delivered, never that
    the handle stays open with its steers stuck in flight. A cancellation during
    the read still settles, then propagates: swallowing it would hide the abort."""
    from loguru import logger

    queue.close_turn(handle)  # no steer is taken after this point
    tokens: set[str] = set()
    pending: BaseException | None = None
    try:
        try:
            assert session.graph is not None  # built by rebuild_for_agent at startup
            snapshot = await session.graph.aget_state(session.config)
            values = (snapshot.values if snapshot is not None else None) or {}
            tokens = set(values.get("steers_delivered") or [])
        except Exception as exc:  # a token read must never break a turn end
            logger.opt(exception=exc).warning(
                "the delivered steer tokens could not be read at turn end; "
                "an undelivered steer may run twice"
            )
        except BaseException as exc:  # CancelledError / KeyboardInterrupt: settle, then re-raise
            pending = exc
    finally:
        queue.settle(handle, tokens)
    if pending is not None:
        raise pending


async def chat(
    user_id: str,
    thread_id: str | None = None,
    agent: str | None = None,
    attach: list[str] | None = None,
    voice: bool = False,
    theme: str | None = None,
    think: str | None = None,
    flavour: str | None = None,
    mode: str | None = None,
) -> None:
    from ziro_cli.tui.theme import active, to_rich_theme
    # F26: lazy (pull the graph stack / torch) — keeps `import ziro_cli.main` torch-free.
    from ziro_cli.commands.builtins import _print_resume_history, register_builtins
    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.commands.session import ChatSession
    from ziro_cli.onboarding.login import login_refused
    from ziro_cli.repl_input import ReplInput
    from ziro.core.agent_profiles import select_profile
    from ziro.core.config import get_langfuse_handler
    from ziro.graph.interrupts import InterruptRequest, resume_value
    from ziro.graph.state import collect_turn_reply, extract_text
    from ziro.hooks.display import display_text
    from ziro.io.attachments import build_turn
    from ziro.memory.checkpointer import get_checkpointer
    from ziro.memory.store import get_store
    from ziro.queue.session import SessionQueue, TurnSteers
    from langgraph.errors import GraphRecursionError
    from langgraph.types import Command

    _install_lsp_process_hooks()  # main thread (asyncio.run): the manager is built on a worker later
    profile = select_profile(agent, interactive=True)
    # A3: an explicit thread_id means the launch flow resolved a thread to RESUME
    # (vs. minting a fresh one below) — used after the banner to replay its history.
    resumed = thread_id is not None
    thread_id = thread_id or uuid.uuid4().hex
    langfuse_handler = get_langfuse_handler()
    # Resolve the startup theme (flag > saved pref > ziro) before building the console.
    # A PLUGIN theme cannot resolve yet: the plugin registry is only built by
    # the engine build below. The palette is applied after that build (like the
    # TUI's attach_runner), so the "not available" note is only printed when
    # the theme really is unavailable.
    theme_name, theme_pending = _initial_theme_state(theme)
    # Make console writes UTF-8/encoding-safe before the themed banner emits box-drawing
    # (the accent rule) — a legacy Windows cp1252 console would otherwise crash on it.
    _make_console_encoding_safe()
    _route_autoupdate_logging()
    console = Console(theme=to_rich_theme(active()))
    # The REPL's ONE reader of the terminal (the producer task below). A slash
    # command that needs an answer (e.g. `/plugins config`) asks THIS reader, so
    # exactly one reader consumes each line - a second reader on the same stdin
    # races the chat reader and the typed answer is sent to the model.
    repl_input = ReplInput(console)

    commands = CommandRegistry()
    register_builtins(commands)  # F11/F13/F12 also register here
    # F33.3: surface enabled plugins' commands/*.md as prompt-macro slash-commands
    # (control/native commands already registered above win any name clash).
    from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

    register_plugin_prompt_commands(commands)

    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            session = ChatSession(
                user_id=user_id, profile=profile, thread_id=thread_id,
                store=store, checkpointer=checkpointer,
                langfuse_handler=langfuse_handler, commands=commands,
                flavour=flavour,
            )
            # The REPL's one terminal reader, shared with the slash commands that
            # need an answer (the producer below is its only reader).
            session.repl_input = repl_input
            repl_input.on_stop = session.request_stop
            from ziro.graph.approvals import ApprovalQueue, consume
            from ziro.graph.interrupts import render_interactive
            from ziro.runtime.turns import IndexMarker, TurnBusy, TurnScope

            if not hasattr(session, "approval_queue"):
                session.approval_queue = ApprovalQueue()

            bind_approval_queue = getattr(repl_input, "bind_approval_queue", None)
            unsubscribe_approval = (
                bind_approval_queue(session.approval_queue)
                if bind_approval_queue is not None else lambda: None
            )
            set_active_approval = getattr(repl_input, "set_active_approval", lambda _seq: None)

            def render_approval(req):
                pending = session.approval_queue.current()
                set_active_approval(pending.seq if pending is not None else None)
                try:
                    return render_interactive(req, read_line=repl_input.ask)
                except (EOFError, KeyboardInterrupt):
                    if pending is not None and pending.scope.startswith("turn:"):
                        session.approval_queue.cancel_scope(pending.scope)
                    raise
                finally:
                    set_active_approval(None)

            approval_consumer = asyncio.create_task(consume(
                session.approval_queue,
                render_approval,
            ))
            # Build llm / tool-registry / graph / config for the chosen agent.
            # rebuild_for_agent starts a fresh thread; honour an explicit --thread
            # by swapping it back in afterwards.
            # F15: seed the reasoning effort before the first build so the agent LLM
            # carries it from turn one (--think > the agent's meta.yaml default > env).
            if think:
                session.reasoning_effort = think
            await session.rebuild_for_agent(profile.agent_id)
            session.switch_thread(thread_id)
            # switch_thread queued the thread's plugin MCP reconcile: run it now, so the
            # first turn sees the thread's servers and no coroutine is left un-awaited (#173).
            if session.pending_coro is not None:
                coro, session.pending_coro = session.pending_coro, None
                try:
                    await coro
                except Exception:  # noqa: BLE001 - the reconcile is best-effort
                    pass
            # D91: the plugin registry exists now (the engine build created
            # it), so a saved PLUGIN theme resolves. The palette is applied
            # here - like the TUI's attach_runner - and the "not available"
            # note is only printed when the theme really is unavailable.
            if theme_pending:
                _apply_startup_theme(console, theme_name)

            # Modes (Spec B): --mode seeds this thread's mode AFTER the build (so
            # modes_config is loaded) via set_mode — same persisted-state path as
            # /mode / Shift+Tab, not a one-shot override like headless `mode=`.
            # Unknown/disabled -> a stderr warning, agent default left in place.
            if mode:
                mcfg = session.modes_config
                if mcfg is not None and mcfg.enabled and mcfg.by_name(mode):
                    session.set_mode(mode)
                else:
                    import sys as _sys

                    print(
                        f"[ziro] mode '{mode}' is not defined for agent "
                        f"'{profile.agent_id}'. Staying on '{session.mode}'.",
                        file=_sys.stderr,
                    )

            # ---- F11 Voice I/O: build the session once, default OFF ----
            voice_cfg = profile.load_voice_config()
            if voice and voice_cfg.enabled:
                from ziro.voice.pipeline import VoiceSession
                session.voice_session = VoiceSession.build(voice_cfg)
                session.voice_on = True
                print("Voice: push-to-talk ON. Type /voice off to disable.")
            elif voice and not voice_cfg.enabled:
                print("[voice] --voice given but voice_policy.yaml is disabled; staying text-only.")

            console.print(render_banner(
                session.profile.agent_id,
                session.active_model or "env default",
                user_id,
                session.thread_id,
                effort=session.reasoning_effort,
                name=session.profile.name,
                provider=session.active_provider,
            ))
            console.print("[meta]Type /help for commands, /quit to exit.[/meta]\n")
            # Marketplace notices (extra-marketplace prompt, policy-blocked plugins): the REPL
            # is interactive, so it may ask; markup off, the text comes from settings files.
            from ziro.plugins import cc_settings, marketplace

            # (a plugin discovery scan: off the loop, so the prompt is not held up by it)
            for line in await asyncio.to_thread(
                    marketplace.session_start_notices, cc_settings.default_project_dir(), interactive=True):
                console.print(line, style="dim", markup=False)
            from ziro_cli.secrets_store import plaintext_key_notice

            secret_notice = await asyncio.to_thread(plaintext_key_notice)
            if secret_notice:  # F57: keys still in plaintext, and the command that encrypts them
                console.print(secret_notice, style="yellow", markup=False)
                from ziro_cli.cli.secrets import aoffer_migration

                for line in await aoffer_migration():
                    console.print(line, style="dim", markup=False)
            await _print_key_notices(console)
            # A3: the launch flow resolved a thread to RESUME (not a fresh one) —
            # show its prior chat history so resuming isn't indistinguishable from
            # starting over. A no-op on an empty/unknown thread.
            if resumed:
                await _print_resume_history(session, console)
            # A cut-off turn is offered once its provider is connected, not before.
            resume_later = False
            if problem := await session.waits_for():
                _say_waiting(console, problem)
                resume_later = True
            elif hasattr(session, "resume_pending"):
                try:
                    await session.resume_pending()
                except Exception as exc:  # noqa: BLE001 - only a refused login is handled here
                    if (refused := login_refused(exc, session.active_provider or "")) is None:
                        raise
                    _say_waiting(console, refused)

            # ---- F58: the one session queue ----
            # A producer task reads the console WITHOUT blocking the event loop and
            # puts each line in the session queue; the consumer runs ONE item per turn
            # boundary. Input typed DURING a turn is captured, processed in order, and
            # never jumps an open approval (the consumer only drains again after the
            # whole turn — incl. the F02 interrupt sub-loop — returns). A full queue
            # refuses the line and says so: the producer never blocks (see _queue_line).
            qcfg = session.profile.load_queue_config()
            from ziro.core.resources import job_setting

            queue = SessionQueue(max_messages=job_setting(qcfg, "inflight_max_depth"))
            changed = asyncio.Event()
            unsubscribe_queue = queue.on_change(changed.set)
            stop = asyncio.Event()
            turn_running = False  # around the ainvoke loop: /steer (F58, next task) reads it
            turn_handle: TurnSteers | None = None  # this turn's steer handle, stamped in _process

            async def _producer() -> None:
                while not stop.is_set():
                    try:
                        if session.voice_on and session.voice_session is not None and not repl_input.has_request():
                            # F11: push-to-talk capture → STT. Off-loop in a thread so
                            # mic record + transcription never block the event loop.
                            line = (await asyncio.to_thread(session.voice_session.listen)).strip()
                            if line:
                                console.print(f"[dim]You (voice):[/dim] {line}")
                            else:
                                # empty transcription (no speech / STT fail) → typed fallback
                                line = await repl_input.aread_chat_line()
                        else:
                            # The ONE reader of the terminal: a waiting prompt (e.g.
                            # `/plugins config`) takes the line instead of the chat.
                            line = await repl_input.aread_chat_line()
                        line = line.strip()
                    except (EOFError, KeyboardInterrupt):
                        stop.set()
                        break
                    except Exception as exc:  # noqa: BLE001 - a dead producer would leave the consumer waiting forever
                        from rich.markup import escape

                        console.print(f"[bold red]input failed, ending the session:[/bold red] {escape(str(exc))}")
                        stop.set()
                        break
                    if line:
                        command, _, argument = line.partition(" ")
                        if turn_running and command.lower() == "/usage":
                            from ziro_cli.commands.builtins import print_usage

                            await print_usage(session.thread_id, argument.strip(), console)
                            continue
                        # /stop must take effect mid-turn, so intercept it here (the
                        # consumer only drains between turns — too late to interrupt).
                        # F58: /steer and /queue are the session queue's own commands,
                        # so they run here too; every other line is a message item
                        # (a command typed mid-turn must not swap the graph).
                        _route_typed_line(
                            session, queue, console, line, turn_running=turn_running,
                            all_idle=str(getattr(qcfg, "deliver_when", "turn_end")) == "all_idle",
                        )

            async def _process(user_input: str, *, plain: bool = False) -> bool:
                """Handle one input line. Returns True to quit the session.

                ``plain`` runs the text as a message, never as a command: a popped
                ``steer`` is the user's correction, so a leading ``/`` or ``#`` is
                part of it and dispatching it would lose the steer."""
                nonlocal attach, turn_running, resume_later
                waiting_attach = attach

                def _build_human() -> "HumanMessage | None":
                    """The turn's human message, or ``None`` when the line carries nothing."""
                    nonlocal attach
                    if not user_input.strip() and not attach:
                        return None
                    assert session.attach_cfg is not None  # set by rebuild_for_agent
                    human, _refs = build_turn(
                        user_input, attach, session.attach_cfg,
                        session.profile.load_fs_config(), session.thread_id,
                        outside_media=True,
                    )
                    attach = None  # one-shot --attach applies to the first turn only
                    return human

                human: "HumanMessage | None"
                if plain:
                    human = _build_human()
                else:
                    # ---- F14: command dispatch BEFORE the graph ----
                    try:
                        res = commands.dispatch(user_input, session, console)
                    except Exception as exc:  # noqa: BLE001 - a bad command must not end the session
                        from rich.markup import escape

                        name = user_input[1:].split(" ", 1)[0]
                        console.print(f"[bold red]/{escape(name)} failed:[/bold red] {escape(str(exc))}")
                        return False
                    if res.handled:
                        if res.quit:
                            return True
                        # a rebuild handler may have queued an awaitable; run it now.
                        if session.pending_coro is not None:
                            coro, session.pending_coro = session.pending_coro, None
                            try:
                                await coro
                            except ValueError as exc:
                                console.print(f"[red]{exc}[/red]")
                            except Exception as exc:  # noqa: BLE001 - a failed command keeps the session
                                from rich.markup import escape

                                console.print(f"[bold red]command failed:[/bold red] {escape(str(exc))}")
                            return False
                        # a prompt macro queued a turn to send; fall through to invoke it.
                        human = await _take_pending_turn(session, console)
                    else:
                        if user_input.startswith("/"):
                            name = user_input[1:].split(" ", 1)[0]
                            console.print(
                                f"[yellow]Unknown command: /{name}. Type /help.[/yellow]"
                            )
                            return False
                        human = _build_human()
                if human is None:
                    return False

                # A chat whose provider is signed out waits: nothing is sent, commands still run.
                if problem := await session.waits_for():
                    attach = waiting_attach
                    _say_waiting(console, problem)
                    return False
                if resume_later:
                    resume_later = False
                    await session.resume_pending()

                # F02: interrupt-aware resume loop — a node may call interrupt() and
                # pause the graph (HITL — plan 06/07). Catch __interrupt__ BEFORE
                # rendering the tail, render each request, and resume the SAME thread.
                invoke_input: "dict | Command" = {"messages": [human], "turn_notices": [], "steers_delivered": []}
                assert session.graph is not None  # built by rebuild_for_agent at startup
                from ziro.graph.state import TURN_OVERRIDES_KEY
                from ziro.graph.journal import close_round

                async def _close_repl_round(_thread_id: str) -> None:
                    assert session.graph is not None
                    await close_round(session.graph, session.config, session.store)

                async with TurnScope(
                    session.approval_queue, session.thread_id,
                    marker=IndexMarker(session.thread_id, getattr(getattr(session, "checkpointer", None), "spawn_records", None), session.user_id),
                    on_close=_close_repl_round,
                ) as turn_scope:
                    from ziro.graph.approvals import make_ask_human

                    assert turn_handle is not None  # the consumer created it for this turn
                    session.config["configurable"].update({
                        "ask_human": make_ask_human(
                            session.approval_queue, scope=turn_scope.scope, depth=0, lineage=()
                        ),
                        "session_id": session.thread_id,
                        "turn_id": turn_scope.turn_id,
                        # F58: the one turn this handle's steers belong to. The consumer
                        # created it before this turn started and settles it at turn end.
                        "steer_source": turn_handle,
                    })
                    async with session.turn_overrides(
                        getattr(human, "additional_kwargs", {}).get(TURN_OVERRIDES_KEY)
                        ):
                        turn_running = True
                        try:
                            while True:
                                try:
                                    result = await session.graph.ainvoke(
                                        invoke_input, config=session.config, durability="sync"
                                    )
                                except GraphRecursionError:
                                    # F27: stuck loop hit the super-step bound — surface partial
                                    # work + a readable notice instead of an opaque traceback.
                                    from langchain_core.messages import AIMessage
                                    from ziro.graph.journal import close_round

                                    await close_round(session.graph, session.config, session.store)
                                    snap = await session.graph.aget_state(session.config)
                                    partial = list((snap.values or {}).get("messages", []))
                                    result = {
                                        "messages": [
                                            *partial,
                                            AIMessage(
                                                content=(
                                                    "I stopped because I hit the step limit for "
                                                    "this turn without finishing: likely repeating "
                                                    "an approach that wasn't working. Let me know if "
                                                    "you'd like me to continue differently."
                                                )
                                            ),
                                        ]
                                    }
                                    break
                                interrupts = result.get("__interrupt__")
                                if not interrupts:
                                    break
                                resume_map = {}
                                for intr in interrupts:
                                    req = InterruptRequest(**intr.value)
                                    resp = await asyncio.wrap_future(
                                        session.approval_queue.push(req, scope=turn_scope.scope)
                                    )
                                    resume_map[intr.id] = resume_value(req, resp)
                                invoke_input = Command(resume=resume_map)
                        finally:
                            turn_running = False

                # On a guardrail block the last message is the sole refusal; surface
                # it verbatim. Otherwise assemble the whole turn so answer text the
                # model bundled with a tool call is not dropped (see collect_turn_reply).
                if result.get("guardrail_blocked"):
                    reply_text = extract_text(result["messages"][-1].content)
                else:
                    reply_text = collect_turn_reply(result["messages"])

                # F28: index this thread for the pickers (best-effort metadata).
                try:
                    from ziro.state.threads_index import record_turn

                    record_turn(session.thread_id, session.user_id,
                                session.profile.agent_id, human,
                                flavour=session.flavour)
                except Exception:  # noqa: BLE001
                    pass

                # Consolidation §6: upgrade the fallback title to an LLM name in the
                # background — the REPL is always interactive. Import stays
                # function-local so `import ziro_cli.main` stays config-free/torch-free.
                try:
                    from ziro.core.thread_titles import maybe_title_thread
                    from ziro.state.threads_index import title_from_content

                    task = asyncio.get_running_loop().create_task(maybe_title_thread(
                        session.thread_id, session.profile,
                        title_from_content(human.content), reply_text,
                        provider=session.active_provider, model=session.active_model,
                    ))
                    _TITLE_TASKS.add(task)
                    task.add_done_callback(_TITLE_TASKS.discard)
                except Exception:  # noqa: BLE001 — titling must never break a turn
                    pass

                # D56: the plugin monitors' lines, printed dim before the reply.
                # The REPL has no sink: the lines wait in the manager's display
                # buffer, and this is the ONE place that drains it - on the main
                # loop, between the prompts (never from a background thread).
                _print_monitor_lines(console, session.thread_id)

                console.print("\n[agent]Agent:[/agent]")
                for n in result.get("turn_notices") or []:
                    console.print(n, style="dim", markup=False)
                from ziro.plugins import autoupdate

                for n in autoupdate.drain_notices():
                    console.print(n, style="dim", markup=False)
                autoupdate.schedule_auto_update(interactive=True)
                display = await asyncio.to_thread(
                    display_text, session._hook_runner, session.config, reply_text,
                    message_id=str(getattr(result["messages"][-1], "id", "") or ""), turn_id=uuid.uuid4().hex)
                console.print(ThemedMarkdown(display))
                console.print()

                # F11: read the post-output-guard reply back aloud (fail-open). Skip a
                # refusal only when speak_refusals is off.
                if session.voice_on and session.voice_session is not None:
                    blocked = result.get("guardrail_blocked")
                    if not (blocked and not session.voice_session.cfg.speak_refusals):
                        await asyncio.to_thread(session.voice_session.speak, reply_text)
                return False

            producer = asyncio.create_task(_producer())
            try:
                while not stop.is_set():
                    # Wait here between turns: an item queued (a typed line, and in
                    # later tasks a steer, a re-invoke or a wake), or the producer
                    # signalling stop (EOF / Ctrl-C). The event is set by on_change,
                    # on this loop.
                    item = await _next_queue_item(
                        queue, changed, stop,
                        # F58 deliver_when: recomputed before every pop, so a child
                        # that finished during the previous turn releases the line.
                        hold=lambda: _repl_holds_messages(qcfg, session),
                    )
                    if item is None:
                        break
                    payload = item.payload
                    user_input = payload if isinstance(payload, str) else str(payload)
                    # F58: the turn's steer handle is created HERE, on the consumer,
                    # so this turn's settle runs after ``await turn`` - never inside
                    # _process, whose early returns (a command, a refused line) are
                    # not turns. The thread/agent are captured beside it: the item
                    # may BE a switch (/thread, /new, /user, /agent, /fork), and the
                    # end of that item is the REPL's switch point (see below).
                    thread_before, agent_before = session.thread_id, session.profile.agent_id
                    handle = queue.begin_turn()
                    turn_handle = handle
                    # Run the turn as a task parked on the session so a /stop line
                    # read by the producer can cancel it mid-flight (request_stop).
                    # A popped steer runs as a plain message: never command parsing.
                    turn = asyncio.ensure_future(_process(user_input, plain=item.kind == "steer"))
                    session.current_turn = turn
                    try:
                        should_quit = await turn
                    except TurnBusy as exc:  # another process runs this thread: one line, the prompt returns
                        console.print(str(exc), style="yellow", markup=False, soft_wrap=True)
                        should_quit = False
                    except asyncio.CancelledError:
                        console.print("[meta]■ stopped[/meta]\n")
                        should_quit = False
                        # A cancelled turn left the langfuse tracer mid-span; swap in a
                        # fresh handler so later turns trace cleanly (see reset_langfuse).
                        session.reset_langfuse()
                    except Exception as exc:  # noqa: BLE001 - report the failure and keep the chat open
                        from ziro.llm.not_connected import NotConnected

                        problem = str(exc) if isinstance(exc, NotConnected) else login_refused(
                            exc, session.active_provider or "")
                        if problem is not None:
                            _say_waiting(console, problem)
                        else:
                            from ziro_cli.turn_errors import turn_error_text

                            console.print(f"error: {turn_error_text(exc)}", style="bold red", markup=False, soft_wrap=True)
                            session.reset_langfuse()
                        should_quit = False
                    finally:
                        session.current_turn = None
                        _print_fallback_notices(console)
                        # F58: settle the turn's steers at every end (normal, failed,
                        # stopped): delivered ones are dropped, the rest wait again.
                        await _settle_repl_turn(queue, handle, session)
                        turn_handle = None
                        # F58: a thread or agent switch drops the steers, re-invokes
                        # and wakes that belonged to the old one (the TUI does the
                        # same in _switch_worker). After the settle, so an
                        # undelivered steer is counted and dropped too.
                        _clear_switched_queue(
                            queue, console, session,
                            thread_before=thread_before, agent_before=agent_before,
                        )
                    if should_quit:
                        break
                    if session.thread_id != thread_before and (problem := await session.waits_for()):
                        _say_waiting(console, problem)
            finally:
                stop.set()
                producer.cancel()
                unsubscribe_queue()
                repl_input.close()
                if session.current_turn is not None and not session.current_turn.done():
                    session.current_turn.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await session.current_turn
                from ziro.runtime.turns import release_own_turn

                release_own_turn(session.thread_id, getattr(getattr(session, "checkpointer", None), "spawn_records", None))
                session.approval_queue.close()
                unsubscribe_approval()
                approval_consumer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await approval_consumer
                # a queued command awaitable the loop never ran (a Ctrl-C, /quit): closed, never
                # left for the GC to warn about
                pending, session.pending_coro = session.pending_coro, None
                if inspect.iscoroutine(pending):
                    pending.close()
                from ziro.plugins.autoupdate import stop_auto_update

                stop_auto_update()  # first: its npm/git child must not outlive the awaits below
                # D56: the plugin monitors stop FIRST, before any long await: a
                # slow teardown (an extraction drain, the session-end hook) must
                # never leave a monitor process alive.
                _stop_monitors()
                # PR 8: then the language servers, first of the awaits (bounded: a short grace per
                # server, then the group kill). A Ctrl-C, an exception and /quit all end here.
                await session.shutdown_lsp()
                await _await_monitors_gone()
                from ziro.memory.extract import drain_extractions

                await drain_extractions()  # C4: no extraction task outlives the loop
                await session.end_session()  # D104: teardown SessionEnd (reason other), bounded
                from ziro.code.runtime import close_pool

                with contextlib.suppress(Exception):
                    await close_pool()  # F60: no script's process outlives the loop
                _cancel_children()
                print("\nGoodbye.")


def _cancel_children() -> None:
    """The session is over: every plugin child still running (an install's npm or git, a hook, the headers
    helper) is killed with its process tree and no new one starts. They run in their own session, so the
    exit of this process would not reach them, and a worker thread that waits for one would hold the
    interpreter's exit (the executor is joined before any atexit hook). Never raises."""
    try:
        from ziro.core.proctree import cancel_session

        cancel_session()
    except Exception:  # noqa: BLE001 - teardown must never raise
        pass


def _stop_monitors() -> None:
    """D56: the REPL's session end stops every plugin monitor.

    Every monitor process is killed as a tree, so no child outlives the REPL
    (a normal exit, a Ctrl-C or a crash). Never raises."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        get_monitor_manager().stop_all()
    except Exception:  # noqa: BLE001 - teardown must never raise
        pass


async def _await_monitors_gone(timeout_s: float = 5.0) -> None:
    """Wait (bounded) until the stopped monitor processes are really gone.

    The kill is a SIGKILL and returns at once; the OS may need a moment to
    reap the child. The wait is bounded, so a stuck process never hangs the
    teardown. Never raises."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        await get_monitor_manager().wait_gone(timeout_s)
    except Exception:  # noqa: BLE001 - teardown must never raise
        pass


async def _print_key_notices(console: Console) -> None:
    """F61: a stored login used in place of an exported key (once per home and provider), and a stored
    login that could not be read, so another key is used."""
    from ziro.core.ui_prefs import mark_key_notices_shown
    from ziro_cli.secrets_store import key_override_notice

    if found := await asyncio.to_thread(key_override_notice):
        console.print(found[0], style="yellow", markup=False)
        await asyncio.to_thread(mark_key_notices_shown, found[1])
    _print_fallback_notices(console)


def _say_waiting(console: Console, problem: str) -> None:
    console.print(problem, style="yellow", markup=False, soft_wrap=True)


def _print_fallback_notices(console: Console) -> None:
    from ziro_cli.secrets_store import take_fallback_notices

    for text in take_fallback_notices():
        console.print(text, style="yellow", markup=False)


def _print_monitor_lines(console: Console, thread_id: str) -> None:
    """D56: the REPL's ONE place that shows the plugin monitors' lines.

    The REPL has no sink (the TUI has one), so the lines wait in the engine's
    display buffer and are printed here: on the main loop, between the prompts
    (never from a background thread - a background stdout write froze the TUI
    once). The lines are printed with the markup OFF (a monitor line is
    third-party text) and dimmed like every other notice. The buffer is drained
    PER THREAD, so one thread's plugin output is never shown under another.

    Never raises: a monitor line must never break a reply."""
    try:
        from ziro.plugins.monitors import get_monitor_manager

        for line in get_monitor_manager().drain_display(thread_id):
            console.print(line, style="dim", markup=False)
    except Exception:  # noqa: BLE001 - a monitor line must never break a turn
        pass


def _silence_ml_output() -> None:
    """Quiet ML-library progress/log output (HF Hub download bars, tokenizers
    fork warnings) so a model load can't scribble on the TUI's alt-screen. Env vars
    must be set before huggingface_hub imports, so this runs at launch. (llama.cpp's
    native logs are silenced in ziro.guardrails.backends._silence_llama_cpp_logging.)"""
    import os

    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


class _ResilientTextIO:
    """Transparent console-stream proxy whose ``write``/``flush`` never raise.

    Textual's output writer thread does ``sys.__stdout__.write``/``flush`` with no
    exception handling; one raising write (an un-encodable char in a reply, or a
    surrogate from token streaming) kills that thread, fills its bounded queue, and
    deadlocks the UI. Swallowing write/flush errors removes that death path."""

    def __init__(self, real: TextIO) -> None:
        object.__setattr__(self, "_real", real)

    def write(self, s: str) -> int:
        real = object.__getattribute__(self, "_real")
        try:
            return real.write(s)
        except Exception:  # noqa: BLE001 — fall back to an encode-safe write
            try:
                enc = getattr(real, "encoding", None) or "utf-8"
                return real.write(s.encode(enc, "backslashreplace").decode(enc, "backslashreplace"))
            except Exception:  # noqa: BLE001 — OS error etc.: drop, report success
                return len(s)

    def flush(self) -> None:
        try:
            object.__getattribute__(self, "_real").flush()
        except Exception:  # noqa: BLE001
            pass

    def __getattr__(self, name: str) -> Any:  # delegate fileno/isatty/encoding/…
        return getattr(object.__getattribute__(self, "_real"), name)


def _make_console_encoding_safe() -> None:
    """Make console output encoding-/error-proof before Textual captures the streams.

    UTF-8 + ``backslashreplace`` for correct glyphs and no strict-encoding errors,
    then wrap in :class:`_ResilientTextIO` so no write can crash Textual's writer
    thread (the cause of the post-switch UI freeze)."""
    import sys

    try:  # render non-ASCII correctly on Windows (UTF-8 code page)
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — non-Windows / no console
        pass

    for name in ("stdout", "stderr", "__stdout__", "__stderr__"):
        stream = getattr(sys, name, None)
        if stream is None or isinstance(stream, _ResilientTextIO):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except Exception:  # noqa: BLE001 — non-reconfigurable stream
            pass
        setattr(sys, name, _ResilientTextIO(stream))


def _install_lsp_process_hooks() -> None:
    """Every front end calls this once at startup, on the MAIN thread: only there can the SIGTERM/SIGHUP handler
    that kills the language servers' process groups be installed, and the manager is built later on a worker
    (the TUI's graph thread, a ``to_thread`` prewarm). Idempotent; chains an existing handler."""
    from ziro.lsp.process import install_process_hooks

    install_process_hooks()


def _route_usage_logging(log_dir: "Path") -> int:
    from loguru import logger

    # A full disk can break the log too. Let record() handle it instead of Loguru printing to stderr.
    return logger.add(log_dir / "usage.log", level="TRACE", filter="ziro_cli.usage_store",
                      format="{message}", delay=True, catch=False, diagnose=False)


def _route_autoupdate_logging() -> None:
    """Send turn tracebacks and background logs to files, off the REPL and headless console.

    Other records still reach stderr. A no-op once the sinks have been redirected (as in the TUI).
    """
    import sys

    from loguru import logger

    from ziro.core.paths import resolve_workspace_data_dir
    from ziro.lsp import LSP_THREAD_NAME
    from ziro.plugins.autoupdate import THREAD_NAME
    from ziro.subagents.leases import LEASE_THREAD_NAME

    try:
        logger.remove(0)  # loguru's default stderr sink
    except ValueError:
        return

    def _lsp(r) -> bool:  # by module, not thread: the manager also logs from its to_thread workers
        return str(r["name"]).startswith("ziro.lsp") or r["thread"].name == LSP_THREAD_NAME

    # diagnose=False: a traceback must not print the values of local variables (a plugin secret, a key)
    def _lease(r) -> bool:
        return r["thread"].name == LEASE_THREAD_NAME

    def _turn_error(r) -> bool:
        return r["name"] == "ziro_cli.turn_errors"

    logger.add(sys.stderr, diagnose=False,
               filter=lambda r: r["thread"].name != THREAD_NAME and not _lsp(r) and not _lease(r)
               and not _turn_error(r))
    log_dir = resolve_workspace_data_dir() / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        _route_usage_logging(log_dir)
        logger.add(str(log_dir / "plugin-autoupdate.log"), level="INFO", diagnose=False,
                   filter=lambda r: r["thread"].name == THREAD_NAME)
        logger.add(str(log_dir / "lsp.log"), level="INFO", diagnose=False, filter=_lsp)
        logger.add(str(log_dir / "repl.log"), diagnose=False, filter=_turn_error)
        logger.add(str(log_dir / "leases.log"), level="INFO", diagnose=False, filter=_lease)
    except OSError:
        pass  # no log file: the threads' lines are dropped, never printed


def _silence_console_logging() -> None:
    """Redirect loguru + stdlib logging off the console to a file.

    The Textual TUI owns the terminal (alt-screen); any stray log line corrupts the
    rendered UI. Route everything to the per-project logs dir, silence ML-library
    output (:func:`_silence_ml_output`), and log uncaught thread exceptions (a silent
    thread death otherwise wedges the UI with no trace). Runs before the runner is
    built."""
    import logging

    from loguru import logger

    from ziro.core.paths import resolve_workspace_data_dir

    _silence_ml_output()

    log_dir = resolve_workspace_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = str(log_dir / "tui.log")
    logger.remove()  # drop loguru's default stderr sink
    logger.add(log_file, level="INFO", enqueue=True, diagnose=False)
    _route_usage_logging(log_dir)
    # stdlib logging (httpx, langchain, mcp, …) → same file, off the console.
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(logging.FileHandler(log_file, encoding="utf-8"))
    root.setLevel(logging.WARNING)

    import threading

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        logger.opt(exception=(args.exc_type, args.exc_value, args.exc_traceback)).error(
            "Uncaught exception in thread {}", getattr(args.thread, "name", "?")
        )

    threading.excepthook = _thread_excepthook


def _start_import_prewarm() -> threading.Thread:
    """Import the engine's heavy modules on a daemon thread while the launch-flow
    pickers are on screen, so the engine build that follows finds them cached:
    the graph stack (~0.4 s), langchain_openai + openai's lazily imported chat
    resources (~1.3 s of _build_llm) and langfuse (TurnRunner.__init__). Imports
    only, no clients or network; plugin discovery warms beside it. The build thread joins this (which joins the
    discovery) before it imports, so a slow prewarm never races it into a half-initialised module."""
    def _run() -> None:
        try:
            import langchain_openai  # noqa: F401
            import langfuse.langchain  # noqa: F401  (TurnRunner.__init__, ~1.7 s)
            import openai.resources.chat  # noqa: F401

            import ziro.runtime.runner  # noqa: F401
        except Exception:  # noqa: BLE001 — best-effort; the build imports for real
            pass
        # the build needs the registry anyway (it would wait on its lock); joining here keeps both threads' imports
        # done before the build's
        plugins.join()

    def _plugins() -> None:
        # Plugin discovery (~1.6 s with 58 plugins on Windows, mostly path syscalls) depends on the
        # workspace and home only, never on the pick; the engine build then finds the cached registry.
        # Its own thread: syscalls release the GIL, so it overlaps the imports instead of queueing after them.
        try:
            from ziro.plugins.discovery import get_registry

            get_registry()
        except Exception:  # noqa: BLE001 — best-effort; the build discovers for real
            pass

    plugins = threading.Thread(target=_plugins, name="ziro-prewarm-plugins", daemon=True)
    plugins.start()
    t = threading.Thread(target=_run, name="ziro-prewarm", daemon=True)
    t.start()
    return t


def _launch_tui(args, setup_forced: bool = False, flavour_forced: bool = False) -> bool:
    """Launch the Textual TUI. Returns False (caller degrades) if Textual is absent.

    F28: the launch flow (wizard/pickers) runs INSIDE the app as full-screen
    Screens; the graph engine build starts only when the flow hands back the
    resolved (user, flavour, agent, thread) quartet. F26 semantics unchanged
    after that: the engine builds on the dedicated background loop and attaches
    via attach_runner; input typed meanwhile queues."""
    try:
        from ziro_cli.tui.app import ZiroTUI  # F26: torch-free import → shell paints fast
    except ImportError:
        return False
    import threading

    from ziro_cli.onboarding.flow import build_initial_state, compute_steps

    state = build_initial_state(
        user_flag=args.user, agent_flag=args.agent, thread_flag=args.thread,
        setup_forced=setup_forced, flavour_flag=getattr(args, "flavour", None),
        flavour_forced=flavour_forced,
    )

    # The TUI takes the alt-screen — keep logging off the console, and make console
    # writes encoding-safe BEFORE Textual captures sys.__stdout__.
    _silence_console_logging()
    _make_console_encoding_safe()
    # Pickers will be on screen → overlap the engine's heavy imports with them.
    # Started after the console is made safe: import-time warnings from this
    # thread must not reach the raw writer (see tui-bg-thread-stdout-freeze).
    prewarm = _start_import_prewarm() if compute_steps(state) else None

    # The LSP manager is built on the graph thread, where a signal handler cannot be installed: a
    # SIGTERM/SIGHUP (closed tab, kill) would end the TUI and leave the servers' process groups.
    _install_lsp_process_hooks()
    graph_loop = asyncio.new_event_loop()
    stop = threading.Event()

    def _bg(user_id: str, flavour_id: str | None, agent_id: str, thread_id: str | None) -> None:
        asyncio.set_event_loop(graph_loop)

        async def _hold() -> None:
            if prewarm is not None:
                prewarm.join()  # its imports are ours; don't race a half-imported module
            from ziro.runtime.runner import TurnRunner  # heavy import — off the UI thread

            try:
                runner = TurnRunner(
                    user_id, agent=agent_id, thread_id=thread_id, interactive=True,
                    reasoning_effort=getattr(args, "think", None), flavour=flavour_id,
                    monitors=True,  # D56: the TUI is an interactive session: plugin monitors run here
                )
                async with runner.session():  # build graph; keep store/cp open
                    # Modes (Spec B): --mode seeds THIS thread's mode after the
                    # build (modes_config is loaded) via set_mode — same
                    # persisted-state path as /mode / Shift+Tab. A stderr print
                    # here is safe (never crashes the writer thread) — main.py's
                    # _make_console_encoding_safe() already wrapped stdout/stderr
                    # before this background thread started (see
                    # tui-bg-thread-stdout-freeze).
                    cli_mode = getattr(args, "mode", "") or ""
                    if cli_mode:
                        if runner.modes_config.enabled and runner.modes_config.by_name(cli_mode):
                            runner.set_mode(cli_mode)
                        else:
                            import sys as _sys

                            print(
                                f"[ziro] mode '{cli_mode}' is not defined for "
                                f"agent '{runner.profile.agent_id}'. Staying "
                                f"on '{runner.mode}'.",
                                file=_sys.stderr,
                            )
                    app.call_from_thread(app.attach_runner, runner)
                    while not stop.is_set():
                        await asyncio.sleep(0.1)
            except BaseException as exc:  # surface a build failure IN the shell, not blank
                try:
                    app.call_from_thread(app.boot_failed, repr(exc))
                except Exception:  # noqa: BLE001 — app not running yet / shutting down
                    pass

        try:
            graph_loop.run_until_complete(_hold())
        finally:
            graph_loop.close()

    # F28: the engine build starts only once the launch flow (wizard/pickers, if
    # any) hands back the resolved quartet — so the flow's screens paint on the
    # SAME shell as everything else, before the background thread is even created.
    threads: list[threading.Thread] = []

    def _on_flow_complete(
        user_id: str, flavour_id: str | None, agent_id: str, thread_id: str | None
    ) -> None:
        t = threading.Thread(target=_bg, args=(user_id, flavour_id, agent_id, thread_id),
                             name="ziro-graph", daemon=True)
        threads.append(t)
        t.start()

    # F26: the app boots WITHOUT a runner — it paints a usable shell immediately and
    # accepts (queues) input; the background build hands it the engine via attach_runner.
    app = ZiroTUI(
        graph_loop=graph_loop,
        initial_theme=_resolve_initial_theme(getattr(args, "theme", None)),
        flow_state=state,
        on_flow_complete=_on_flow_complete,
    )
    resume_id: str | None = None
    try:
        app.run()  # paints the shell immediately; the engine attaches when built
        r = getattr(app, "runner", None)
        resume_id = getattr(r, "thread_id", None) if r else None
    finally:
        stop.set()
        from ziro.plugins.autoupdate import stop_auto_update

        stop_auto_update()
        graph_loop.call_soon_threadsafe(lambda: None)  # wake the hold loop
        if threads:
            threads[0].join(timeout=5)
        else:
            graph_loop.close()  # flow never completed → nobody else closes it
        _cancel_children()
    if resume_id:
        # Main thread, post-teardown (alt-screen released) — never from the graph bg thread.
        print(f"\nResume:  ziro{_home_flag()} --resume {resume_id}")
    return True


def _maybe_prompt_trust() -> None:
    """First interactive run in a new project directory → prompt to trust it
    (F19b). Headless / non-TTY runs default to untrusted and never prompt. A dev
    checkout auto-trusts its own repo, so this is a no-op there."""
    import sys

    try:
        from ziro.core.paths import find_project_root, forget_data_location
        from ziro.core import trust
    except Exception:  # noqa: BLE001
        return
    proj = find_project_root()
    if proj is None or trust.is_user_root(proj) or trust.is_trusted(proj):
        return  # the user root (ZIRO_WORKSPACE names the home folder) cannot be trusted as a project
    # what trust would load; ZIRO_WORKSPACE can name a folder with none of it (an empty one claimed a .ziro/)
    found = [name for name in (".ziro/", ".env", ".claude/settings.json", ".claude/settings.local.json")
             if (proj / name).exists()]
    if not found:
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return  # non-interactive → stay untrusted (fail-closed)
    stale = trust.is_recorded(proj)
    note = " (its config changed since you trusted it)" if stale else ""
    print(f"\nThis directory ships project config ({', '.join(found)}){note}:\n  {proj}")
    print("Trusting it lets its permissions, MCP, hooks, plugins, .env and safety settings load. Only trust code you know.")
    try:
        ans = input("Trust this directory? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = ""
    if ans in ("y", "yes"):
        trust.record_trust(proj)
        forget_data_location()
        print("Trusted. Its project config will load.\n")
    else:
        print("Left untrusted: those project settings are ignored and its plugins stay off.\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ziro: LangGraph conversational agent")
    parser.add_argument("--user", default=None,
                        help="User ID (scopes long-term memory). Omit: last-used "
                             "user, or the first-run picker.")
    parser.add_argument("--thread", "--resume", dest="thread", default=None,
                        help="Thread ID to resume a previous session (alias: --resume).")
    parser.add_argument(
        "--fork-session", action="store_true",
        help="With --resume <id>: open a copy of that thread, forked at its latest reply. "
             "The original is kept.",
    )
    parser.add_argument(
        "--agent",
        default=None,
        help="Agent ID to run. Omit to pick interactively (multi-agent mode).",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=None,
        help="Path to a media file to attach (repeatable; may be outside the project).",
    )
    parser.add_argument(
        "--voice",
        action="store_true",
        default=False,
        help="Enable push-to-talk voice I/O (requires voice_policy.yaml enabled).",
    )
    # F12: the claude -p flip. `-p "msg"` (arg) OR bare `-p` (read stdin) → one
    # headless turn, print, exit. Bare invocation → Textual TUI (TTY) or the rich REPL.
    parser.add_argument(
        "-p", "--print", dest="print_msg", nargs="?", const="", default=None,
        help="Headless: run one turn and print the reply, then exit.",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="With -p: emit the chat_once JSON line instead of plain text.",
    )
    parser.add_argument(
        "--no-tui", action="store_true",
        help="Force the plain rich REPL instead of the Textual TUI.",
    )
    parser.add_argument(
        "--theme", default=None,
        help="UI theme name (overrides the saved preference for this launch).",
    )
    parser.add_argument(
        "--think", default=None, choices=["high", "medium", "low", "off", "xhigh", "max"],
        help="Seed the reasoning effort for this session (F15; /think to change live).",
    )
    parser.add_argument(
        "--flavour", default=None,
        help="Flavour to launch (scopes agents/threads/memory). Omit to pick "
             "interactively when multiple are configured, or resume the last one.",
    )
    parser.add_argument(
        "--mode", default="",
        help="Execution mode to run in (agent-defined; Spec B). Empty = the "
             "agent's default / the thread's stored mode. /mode to change live.",
    )
    parser.add_argument(
        "--output-style", dest="output_style", default=None,
        help="With -p: the output style for this run (a plugin style id, or "
             "'default' for none).",
    )
    parser.add_argument(
        "--plugin-dir", dest="plugin_dir", action="append", default=None, metavar="PATH",
        help="Load a plugin folder or .zip for this session only (repeatable; also ZIRO_PLUGIN_DIRS).",
    )
    return parser


def _is_plugin_target(target: "Path") -> bool:
    """A directory with a manifest or a standard component dir, or a ``.zip`` that holds one.

    The zip check reads only the central directory (no extraction): a root-level or one-folder-deep
    ``.claude-plugin/plugin.json`` or component marker."""
    import zipfile

    from ziro.plugins.discovery import _COMPONENT_MARKERS, _looks_like_plugin

    if target.is_dir():
        return _looks_like_plugin(target)
    if target.suffix.lower() != ".zip":
        return False
    try:
        with zipfile.ZipFile(target) as zf:
            for name in zf.namelist()[:100_000]:
                parts = name.strip("/").split("/")
                for head in (parts, parts[1:]):  # at the root, or inside the one folder
                    if head[:2] == [".claude-plugin", "plugin.json"] or (head and head[0] in _COMPONENT_MARKERS):
                        return True
    except (OSError, zipfile.BadZipFile, ValueError):
        return False
    return False


def _fork_session_or_exit(thread_id: str) -> str:
    """``--fork-session`` (F44): fork ``thread_id`` at its latest reply and return the new id.
    A refusal prints ``error: <reason>`` and exits 1; success notes the fork on stderr."""
    import sys

    from ziro.state.env_store import load_env_layers
    from ziro.state.fork import ForkRefused, fork_notice, fork_session

    load_env_layers()
    try:
        new = asyncio.run(fork_session(thread_id))
    except ForkRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(fork_notice(thread_id, new), file=sys.stderr)
    return new


def _apply_plugin_dirs(
    paths: list[str] | None, environ: MutableMapping[str, str] | None = None
) -> str | None:
    """Fold ``--plugin-dir`` values into ``ZIRO_PLUGIN_DIRS`` (flag first, then the
    existing env entries) so every front-end and ``/reload-plugins`` read one list.

    The flag may name a relative path (the user typed it); the value written is
    always absolute, so a later chdir or a child process cannot re-read it against
    another directory. Naming a path grants no trust: that is ``/plugins trust``."""
    import os
    from pathlib import Path

    env = os.environ if environ is None else environ
    if not paths:
        return None
    resolved: list[str] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.exists():
            return f"error: --plugin-dir {raw} does not exist"
        target = p.resolve()
        if os.pathsep in str(target):  # ZIRO_PLUGIN_DIRS is os.pathsep separated: it would split into other paths
            return f"error: --plugin-dir {raw} contains {os.pathsep!r} and cannot be passed through ZIRO_PLUGIN_DIRS"
        if not _is_plugin_target(target):
            return f"error: --plugin-dir {raw} is not a plugin folder or a .zip that holds one"
        resolved.append(str(target))
    existing = [s for s in env.get("ZIRO_PLUGIN_DIRS", "").split(os.pathsep) if s.strip()]
    env["ZIRO_PLUGIN_DIRS"] = os.pathsep.join(dict.fromkeys([*resolved, *existing]))
    return None


def _home_flag() -> str:
    """`` --home PATH`` when this run is not on the default home, so a pasted resume line finds the thread."""
    import shlex
    import sys
    from pathlib import Path

    from ziro.core.paths import CONFIG_DIRNAME, resolve_user_root

    home = resolve_user_root()
    # cmd.exe keeps single quotes as part of the path; PowerShell takes double quotes too.
    quoted = f'"{home}"' if sys.platform == "win32" else shlex.quote(str(home))
    return "" if home == Path.home() / CONFIG_DIRNAME else f" --home {quoted}"


def main() -> None:
    import json
    import os
    import sys

    from ziro_cli.homes import apply_home

    # Windows looks in the current folder first, so a cloned repo's git.exe would run instead of git.
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
    sys.argv = [sys.argv[0], *apply_home(sys.argv[1:])]  # idempotent; covers `python -m ziro_cli.main`

    # Harden stdio to UTF-8 up front so EVERY path prints safely — including the
    # headless -p branch below, which never reaches the TUI/REPL setup that used
    # to be the only caller. On Windows the default cp1252 stdout raised
    # UnicodeEncodeError on any non-latin glyph (e.g. a reply containing "✓").
    encoding = getattr(sys.stdout, "encoding", None)
    _make_console_encoding_safe()
    # F57: the CLI is a host like any SDK embedder. It decides where secret values come from (env,
    # ZIRO_SECRET_STORES sources, the encrypted home store) before anything reads a key.
    from ziro_cli.secrets_store import install as install_secret_store
    from ziro_cli.usage_store import install as install_usage_store

    install_secret_store()
    install_usage_store()

    # Subcommand router (F19b): `ziro init` / `ziro agents ...`. Anything else is
    # the chat session (the common case), parsed by the argparse below.
    argv = sys.argv[1:]
    if argv and argv[0] == "init":
        from ziro_cli.cli.init import main as init_main

        sys.argv = ["ziro init", *argv[1:]]
        return init_main()
    if argv and argv[0] == "agents":
        from ziro_cli.cli.manage_agents import main as agents_main

        sys.argv = ["ziro agents", *argv[1:]]
        return agents_main()
    if argv and argv[0] == "plugin":
        # F36: `ziro plugin {list|install|remove|enable|disable|update|info|marketplace}`
        from ziro_cli.cli.plugin import main as plugin_main

        sys.argv = ["ziro plugin", *argv[1:]]
        return plugin_main()
    if argv and argv[0] == "upgrade":
        # `ziro upgrade [--version v|--rollback|--list]` — install the next release
        # beside the running one and flip the pointer to it.
        from ziro_cli.cli.upgrade import main as upgrade_main

        return upgrade_main(argv[1:])
    if argv and argv[0] == "migrate-config":
        # Fold an agent's legacy split *.yaml files into one settings.yaml.
        from ziro_cli.cli.migrate_config import main as migrate_main

        sys.argv = ["ziro migrate-config", *argv[1:]]
        return migrate_main()
    if argv and argv[0] == "schema":
        # Write or check the published config JSON Schemas.
        from ziro_cli.cli.schema import main as schema_main

        raise SystemExit(schema_main(argv[1:]))
    if argv and argv[0] == "config":
        # `ziro config doctor`: every problem in every config file Ziro reads.
        from ziro_cli.cli.config import main as config_main

        raise SystemExit(config_main(argv[1:]))
    if argv and argv[0] == "usage":
        from ziro_cli.cli.usage import main as usage_main

        raise SystemExit(usage_main(argv[1:], encoding=encoding))
    if argv and argv[0] == "homes":
        # F57: the homes this user has, with their secret names (never values).
        from ziro_cli.homes import homes_main

        raise SystemExit(homes_main())
    if argv and argv[0] == "secrets":
        # F57: `ziro secrets {list|set|delete|migrate|keygen}` for the current home's encrypted store.
        from ziro_cli.cli.secrets import main as secrets_main

        raise SystemExit(secrets_main(argv[1:]))
    if argv and argv[0] in ("login", "logout"):
        # F61: sign in to a provider, or out of it.
        from ziro.state.env_store import load_env_layers

        load_env_layers()
        from ziro_cli.cli.login import login_main, logout_main

        raise SystemExit((login_main if argv[0] == "login" else logout_main)(argv[1:]))
    # F28: `ziro setup` forces the wizard open (re-key, switch model/theme, …) even
    # when a key is already configured. Strip the subcommand and keep parsing flags
    # normally (e.g. `ziro setup --theme nord`).
    setup_forced = False
    if argv and argv[0] == "setup":
        setup_forced = True
        sys.argv = [sys.argv[0], *argv[1:]]
    # `ziro flavour` forces the flavour picker open at launch — even for a returning
    # user with a remembered flavour — so they can re-scope the session. Strip the
    # subcommand and keep parsing flags normally (mirrors `ziro setup`).
    flavour_forced = False
    if argv and argv[0] == "flavour":
        flavour_forced = True
        sys.argv = [sys.argv[0], *argv[1:]]

    parser = _build_parser()
    if setup_forced or flavour_forced:  # `ziro setup --help` printed the generic help with no word on setup
        parser.prog = "ziro setup" if setup_forced else "ziro flavour"
        parser.description = (
            "Open the setup wizard (provider, API key, model, theme), even when a key is already set, then start ziro."
            if setup_forced else "Open the flavour picker at launch to re-scope the session, then start ziro.")
    args = parser.parse_args()
    if args.fork_session and not args.thread:
        parser.error("--fork-session requires --resume <id>")

    err = _apply_plugin_dirs(args.plugin_dir)
    if err:
        print(err, file=sys.stderr)
        sys.exit(2)
    if args.fork_session:  # before every front-end, so -p, the TUI and the REPL all open the fork
        args.thread = _fork_session_or_exit(args.thread)

    # 1) HEADLESS — the -p path (back-compat with chat_once's JSON contract).
    if args.print_msg is not None:
        from ziro.runtime.runner import (
            EXIT_STEP_LIMIT,
            OutputStyleUnavailable,
            print_once,
        )
        from ziro.runtime.turns import TurnBusy
        from ziro.state.env_store import load_env_layers
        from ziro.state.users import last_user

        # Resolve the user + key BEFORE any engine work — a fresh install with no
        # --user and no prior session must fail fast and cheap, not half-build the
        # graph first. (Task 11 adds the console onboarding flow for this path.)
        load_env_layers()
        user_id = args.user or last_user()
        if not user_id:
            print("error: no user configured. Run 'ziro' once interactively "
                  "or pass --user", file=sys.stderr)
            sys.exit(1)
        from ziro.core.config import headless_problem

        if problem := headless_problem(args.agent, args.thread):
            print(f"error: {problem}", file=sys.stderr)
            sys.exit(1)

        # a language server controls how many log lines it causes: its records go to lsp.log, never to the
        # stderr a script keeps for its own error contract
        _route_autoupdate_logging()
        _install_lsp_process_hooks()
        msg = args.print_msg or None  # "" (bare -p) → print_once reads stdin
        flavour = _resolve_headless_flavour(getattr(args, "flavour", None), user_id)
        # D54: the run's explicit output style. The availability is decided ONCE,
        # inside print_once, against the run's own config (the same answer the
        # runtime resolution gives): a style this run cannot apply is refused
        # with a non-zero exit, so the run never silently continues without the
        # style the caller asked for.
        style_arg = getattr(args, "output_style", None)
        try:
            out = asyncio.run(print_once(
                user_id=user_id, message=msg, thread_id=args.thread,
                agent=args.agent, attach=args.attach,
                reasoning_effort=getattr(args, "think", None),
                mode=getattr(args, "mode", "") or None,
                flavour=flavour,
                output_style=style_arg,
            ))
        except OutputStyleUnavailable:
            # The stderr warning was already printed by the engine.
            sys.exit(1)
        except TurnBusy as exc:  # plain text on stderr: stdout stays empty (and clean JSON with --json)
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        except Exception as exc:  # noqa: BLE001 — match chat_once's error contract
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            sys.exit(1)
        print(json.dumps(out, ensure_ascii=False) if args.json else out.get("display_reply", out["reply"]))
        if out.get("recursion_limited"):
            # Stopped unfinished at the step limit: scripts and CI must be able to
            # tell that from a finished turn (resume with the same --thread).
            sys.exit(EXIT_STEP_LIMIT)
        return

    # Interactive only: offer to trust a project .ziro/ before building the engine, then (trusted
    # folders only) to copy the chats it saved in the folder before they moved home.
    _maybe_prompt_trust()
    if sys.stdin.isatty() and sys.stdout.isatty():
        from ziro_cli.cli.config import ask_copy

        ask_copy()

    try:
        # 2) TUI — default on a real terminal when Textual is importable. Runs the
        # graph on a background loop (sync launcher), so it is NOT under asyncio.run.
        if sys.stdout.isatty() and not args.no_tui and not args.voice:
            if _launch_tui(args, setup_forced, flavour_forced):
                return
        # 3) PLAIN FALLBACK — the rich REPL, fronted by the console launch flow (F28).
        from ziro_cli.onboarding.flow import build_initial_state
        from ziro_cli.onboarding.prompts import run_flow_console

        state = build_initial_state(
            user_flag=args.user, agent_flag=args.agent, thread_flag=args.thread,
            setup_forced=setup_forced, flavour_flag=getattr(args, "flavour", None),
            flavour_forced=flavour_forced,
        )
        user_id, flavour_id, agent_id, thread_id = run_flow_console(state)
        asyncio.run(
            chat(
                user_id=user_id,
                thread_id=thread_id,
                agent=agent_id,
                attach=args.attach,
                voice=args.voice,
                theme=args.theme,
                think=args.think,
                flavour=flavour_id,
                mode=getattr(args, "mode", "") or None,
            )
        )
    except KeyboardInterrupt:
        pass
    from ziro_cli.repl_input import exit_if_reader_blocked

    exit_if_reader_blocked()  # Ctrl-C at the prompt or /quit left a read blocked in input(): see its docstring


if __name__ == "__main__":
    main()
