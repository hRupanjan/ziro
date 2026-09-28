import argparse
import asyncio
import threading
import uuid
from typing import Any, TextIO

from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from rich.console import Console, Group
from rich.markdown import Markdown
from rich.rule import Rule
from rich.text import Text
from rich.theme import Theme as RichTheme

from app.tui.theme import ASH, BONE, NEON, SLATE
# F26: the rest of the app surface (commands/session/graph/memory) pulls in the graph
# stack (torch). It is used only by the REPL ``chat`` and is imported lazily there, so
# ``import app.main`` stays torch-free and the TUI shell (``_launch_tui``) can paint
# before torch loads — the engine builds on the background thread.

# Consolidation §6: fire-and-forget LLM titling tasks, held so they aren't GC'd
# mid-flight (a bare create_task() ref can be collected before it completes).
_TITLE_TASKS: set = set()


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
    effort: str | None = None, name: str | None = None,
) -> Group:
    """The REPL startup banner: amber rule, ZIRO wordmark, dim session lines.

    ``name`` (the meta.yaml display name) is shown as the agent's identity; the
    machine ``agent_id`` is still used for the copy-paste resume command. ``effort``
    (F15) appends the live reasoning effort to the head line when set."""
    head = Text()
    head.append("ZIRO", style="wordmark")
    head.append("    ")
    head.append(f"{name or agent_id} / {model or 'env default'}", style="agent")
    if effort:
        head.append(f"  ·  think: {effort}", style="meta")
    session = Text(f"user {user_id}  ·  thread {thread_id}", style="meta")
    resume = Text(
        f"resume:  python -m app.main --user {user_id} "
        f"--agent {agent_id} --thread {thread_id}",
        style="meta",
    )
    return Group(Rule(style="rule.line"), head, session, resume)


def _resolve_initial_theme(flag: str | None) -> str:
    """Startup theme precedence: --theme flag > saved pref > 'ziro'."""
    from ziro.core.ui_prefs import get_theme_pref

    return flag or get_theme_pref() or "ziro"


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
    from app.tui.theme import active, set_active, to_rich_theme
    # F26: lazy (pull the graph stack / torch) — keeps `import app.main` torch-free.
    from app.commands.builtins import _print_resume_history, is_stop_command, register_builtins
    from app.commands.registry import CommandRegistry
    from app.commands.session import ChatSession
    from ziro.core.agent_profiles import select_profile
    from ziro.core.config import get_langfuse_handler
    from ziro.graph.interrupts import InterruptRequest, render_interactive
    from ziro.graph.state import collect_turn_reply, extract_text
    from ziro.io.attachments import build_human_message, parse_attachments
    from ziro.memory.checkpointer import get_checkpointer
    from ziro.memory.store import get_store
    from ziro.queue.inflight import InflightBuffer

    profile = select_profile(agent, interactive=True)
    # A3: an explicit thread_id means the launch flow resolved a thread to RESUME
    # (vs. minting a fresh one below) — used after the banner to replay its history.
    resumed = thread_id is not None
    thread_id = thread_id or uuid.uuid4().hex
    langfuse_handler = get_langfuse_handler()
    # Resolve the startup theme (flag > saved pref > ziro) before building the console.
    try:
        set_active(_resolve_initial_theme(theme))
    except Exception:  # noqa: BLE001 — unknown saved/flagged theme → ziro
        set_active("ziro")
    # Make console writes UTF-8/encoding-safe before the themed banner emits box-drawing
    # (the accent rule) — a legacy Windows cp1252 console would otherwise crash on it.
    _make_console_encoding_safe()
    console = Console(theme=to_rich_theme(active()))

    commands = CommandRegistry()
    register_builtins(commands)  # F11/F13/F12 also register here
    # F33.3: surface enabled plugins' commands/*.md as prompt-macro slash-commands
    # (control/native commands already registered above win any name clash).
    from app.commands.prompt_macros import register_plugin_prompt_commands

    register_plugin_prompt_commands(commands)

    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            session = ChatSession(
                user_id=user_id, profile=profile, thread_id=thread_id,
                store=store, checkpointer=checkpointer,
                langfuse_handler=langfuse_handler, commands=commands,
                flavour=flavour,
            )
            # Build llm / tool-registry / graph / config for the chosen agent.
            # rebuild_for_agent starts a fresh thread; honour an explicit --thread
            # by swapping it back in afterwards.
            # F15: seed the reasoning effort before the first build so the agent LLM
            # carries it from turn one (--think > the agent's meta.yaml default > env).
            if think:
                session.reasoning_effort = think
            await session.rebuild_for_agent(profile.agent_id)
            session.switch_thread(thread_id)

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
                session.profile.model or "env default",
                user_id,
                session.thread_id,
                effort=session.reasoning_effort,
                name=session.profile.name,
            ))
            if session.attach_cfg and session.attach_cfg.enabled:
                console.print(
                    "[meta]Images: /img <path> <question>  "
                    "(e.g. /img C:\\screenshot.png what's this?)[/meta]"
                )
            console.print("[meta]Type /help for commands, /quit to exit.[/meta]\n")
            # A3: the launch flow resolved a thread to RESUME (not a fresh one) —
            # show its prior chat history so resuming isn't indistinguishable from
            # starting over. A no-op on an empty/unknown thread.
            if resumed:
                await _print_resume_history(session, console)

            # ---- F13 level (a): inflight buffer ----
            # A producer task reads the console WITHOUT blocking the event loop and
            # parks each line in a FIFO buffer; the consumer drains ONE line per turn
            # at the turn boundary. Input typed DURING a turn is captured, processed
            # in order, and never jumps an open approval (the consumer only drains
            # again after the whole turn — incl. the F02 interrupt sub-loop — returns).
            qcfg = session.profile.load_queue_config()
            from ziro.core.resources import job_setting

            buffer = InflightBuffer(max_depth=job_setting(qcfg, "inflight_max_depth"))
            stop = asyncio.Event()
            _KEY = "interactive"  # one input stream per session, regardless of thread

            async def _producer() -> None:
                while not stop.is_set():
                    try:
                        if session.voice_on and session.voice_session is not None:
                            # F11: push-to-talk capture → STT. Off-loop in a thread so
                            # mic record + transcription never block the event loop.
                            line = (await asyncio.to_thread(session.voice_session.listen)).strip()
                            if line:
                                console.print(f"[dim]You (voice):[/dim] {line}")
                            else:
                                # empty transcription (no speech / STT fail) → typed fallback
                                line = (
                                    await asyncio.to_thread(
                                        console.input, "[you]You:[/you] "
                                    )
                                ).strip()
                        else:
                            line = (
                                await asyncio.to_thread(
                                    console.input, "[you]You:[/you] "
                                )
                            ).strip()
                    except (EOFError, KeyboardInterrupt):
                        stop.set()
                        break
                    if line:
                        # /stop must take effect mid-turn, so intercept it here (the
                        # consumer only drains between turns — too late to interrupt).
                        if is_stop_command(line):
                            if session.request_stop():
                                console.print("[meta]■ stopping…[/meta]")
                            else:
                                console.print("[dim]Nothing is running.[/dim]")
                        else:
                            await buffer.put(_KEY, line)

            async def _process(user_input: str) -> bool:
                """Handle one input line. Returns True to quit the session."""
                nonlocal attach

                # ---- F14: command dispatch BEFORE the graph ----
                res = commands.dispatch(user_input, session, console)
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
                        return False
                    # /img queued a turn to send; fall through to invoke it.
                    if session.pending_human is None:
                        return False
                    human = session.pending_human
                    session.pending_human = None
                else:
                    if user_input.startswith("/"):
                        name = user_input[1:].split(" ", 1)[0]
                        console.print(
                            f"[yellow]Unknown command: /{name}. Type /help.[/yellow]"
                        )
                        return False
                    # F04: build the (possibly multimodal) human turn from text + attach.
                    clean_text, inline_paths = parse_attachments(user_input)
                    paths = (attach or []) + inline_paths
                    attach = None  # one-shot --attach applies to the first turn only
                    if not clean_text and not paths:
                        return False
                    assert session.attach_cfg is not None  # set by rebuild_for_agent
                    human = build_human_message(
                        clean_text, paths, session.active_model, session.attach_cfg
                    )

                # Show which images were actually attached for user confirmation.
                if isinstance(human.content, list):
                    img_count = sum(
                        1 for b in human.content
                        if isinstance(b, dict) and b.get("type") == "image_url"
                    )
                    if img_count:
                        console.print(f"[dim]  ↳ {img_count} image(s) attached[/dim]")

                # F02: interrupt-aware resume loop — a node may call interrupt() and
                # pause the graph (HITL — plan 06/07). Catch __interrupt__ BEFORE
                # rendering the tail, render each request, and resume the SAME thread.
                invoke_input: "dict | Command" = {"messages": [human]}
                assert session.graph is not None  # built by rebuild_for_agent at startup
                while True:
                    try:
                        result = await session.graph.ainvoke(invoke_input, config=session.config)
                    except GraphRecursionError:
                        # F27: stuck loop hit the super-step bound — surface partial
                        # work + a readable notice instead of an opaque traceback.
                        from langchain_core.messages import AIMessage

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
                        resp = render_interactive(req, console)
                        resume_map[intr.id] = resp.model_dump()
                    invoke_input = Command(resume=resume_map)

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
                # function-local so `import app.main` stays config-free/torch-free.
                try:
                    from ziro.core.thread_titles import maybe_title_thread
                    from ziro.state.threads_index import title_from_content

                    task = asyncio.get_running_loop().create_task(maybe_title_thread(
                        session.thread_id, session.profile,
                        title_from_content(human.content), reply_text,
                    ))
                    _TITLE_TASKS.add(task)
                    task.add_done_callback(_TITLE_TASKS.discard)
                except Exception:  # noqa: BLE001 — titling must never break a turn
                    pass

                console.print("\n[agent]Agent:[/agent]")
                console.print(Markdown(reply_text))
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
                    # Block here between turns — drains the next buffered line, or
                    # wakes when the producer signals stop (EOF / Ctrl-C).
                    get_msg = asyncio.create_task(buffer.get(_KEY))
                    stop_wait = asyncio.create_task(stop.wait())
                    done, _pending = await asyncio.wait(
                        {get_msg, stop_wait}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if get_msg in done:
                        stop_wait.cancel()
                        user_input = get_msg.result()
                    else:
                        get_msg.cancel()
                        break
                    # Run the turn as a task parked on the session so a /stop line
                    # read by the producer can cancel it mid-flight (request_stop).
                    turn = asyncio.ensure_future(_process(user_input))
                    session.current_turn = turn
                    try:
                        should_quit = await turn
                    except asyncio.CancelledError:
                        console.print("[meta]■ stopped[/meta]\n")
                        should_quit = False
                        # A cancelled turn left the langfuse tracer mid-span; swap in a
                        # fresh handler so later turns trace cleanly (see reset_langfuse).
                        session.reset_langfuse()
                    finally:
                        session.current_turn = None
                    if should_quit:
                        break
            finally:
                stop.set()
                producer.cancel()
                print("\nGoodbye.")


def _silence_ml_output() -> None:
    """Quiet ML-library progress/log output (transformers "Loading weights", tqdm)
    so a model load can't scribble on the TUI's alt-screen. Env vars must be set
    before transformers/huggingface_hub import, so this runs at launch. (llama.cpp's
    native logs are silenced in ziro.guardrails.backends._silence_llama_cpp_logging.)"""
    import os

    import sys

    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    # F26: configure transformers logging ONLY if it's already imported — importing it
    # here costs seconds (the package init) and would block the TUI shell from painting.
    # The env vars above already silence the bg thread's later transformers import; this
    # is just belt-and-suspenders for a process that loaded transformers earlier.
    if "transformers" in sys.modules:
        try:
            from transformers.utils import logging as _hf_logging

            _hf_logging.set_verbosity_error()
            _hf_logging.disable_progress_bar()
        except Exception:  # noqa: BLE001 — transformers optional / not installed
            pass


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
    logger.add(log_file, level="INFO", enqueue=True)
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


import contextlib


@contextlib.contextmanager
def _defer_transformers():
    """F26: skip langchain_core's eager GPT-2-tokenizer import during the graph build.

    ``langchain_core.language_models.base`` does ``try: from transformers import
    GPT2TokenizerFast`` at import — pulling **torch (~5.7s)** even though this app counts
    tokens with tiktoken and never uses that fallback. We temporarily make ``import
    transformers`` raise ImportError (only if it isn't already loaded), so langchain_core
    sets ``_HAS_TRANSFORMERS=False`` and the graph builds torch-free. transformers is
    restored on exit, so embeddings + the DeBERTa guardrail still import it lazily later
    (on the background warm thread / first guarded turn) — nothing is removed.
    """
    import sys

    inserted = "transformers" not in sys.modules
    if inserted:
        sys.modules["transformers"] = None  # → ImportError on `import transformers`
    try:
        yield
    finally:
        if inserted:
            sys.modules.pop("transformers", None)  # restore: real import works again


def _start_import_prewarm() -> threading.Thread:
    """Import the engine's heavy modules on a daemon thread while the launch-flow
    pickers are on screen, so the engine build that follows finds them cached:
    the graph stack (~0.4 s), langchain_openai + openai's lazily imported chat
    resources (~1.3 s of _build_llm) and langfuse (TurnRunner.__init__). Imports
    only, no clients. Torch-free under the same deferral as _bg.
    The build thread joins this before its own _defer_transformers(), so the two
    never hold the sys.modules shim at once."""
    def _run() -> None:
        try:
            with _defer_transformers():
                import langchain_openai  # noqa: F401
                import langfuse.langchain  # noqa: F401  (TurnRunner.__init__, ~1.7 s)
                import openai.resources.chat  # noqa: F401

                import ziro.runtime.runner  # noqa: F401
        except Exception:  # noqa: BLE001 — best-effort; the build imports for real
            pass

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
        from app.tui.app import ZiroTUI  # F26: torch-free import → shell paints fast
    except ImportError:
        return False
    import threading

    from app.onboarding.flow import build_initial_state, compute_steps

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

    graph_loop = asyncio.new_event_loop()
    stop = threading.Event()

    def _bg(user_id: str, flavour_id: str | None, agent_id: str, thread_id: str | None) -> None:
        asyncio.set_event_loop(graph_loop)

        async def _hold() -> None:
            # F26: import the graph stack with the eager GPT-2/torch import deferred, so
            # the engine builds torch-free and fast; torch loads lazily on the warm
            # thread (embeddings) / first guarded turn.
            if prewarm is not None:
                prewarm.join()  # its imports are ours; never share the shim
            with _defer_transformers():
                from ziro.runtime.runner import TurnRunner  # heavy import — off the UI thread

            try:
                runner = TurnRunner(
                    user_id, agent=agent_id, thread_id=thread_id, interactive=True,
                    reasoning_effort=getattr(args, "think", None), flavour=flavour_id,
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
        graph_loop.call_soon_threadsafe(lambda: None)  # wake the hold loop
        if threads:
            threads[0].join(timeout=5)
        else:
            graph_loop.close()  # flow never completed → nobody else closes it
    if resume_id:
        # Main thread, post-teardown (alt-screen released) — never from the graph bg thread.
        print(f"\nResume:  ziro --resume {resume_id}")
    return True


def _maybe_prompt_trust() -> None:
    """First interactive run in a new project directory → prompt to trust it
    (F19b). Headless / non-TTY runs default to untrusted and never prompt. A dev
    checkout auto-trusts its own repo, so this is a no-op there."""
    import sys

    try:
        from ziro.core.paths import find_project_root
        from ziro.core import trust
    except Exception:  # noqa: BLE001
        return
    proj = find_project_root()
    if proj is None or trust.is_trusted(proj):
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return  # non-interactive → stay untrusted (fail-closed)
    stale = trust.is_recorded(proj)
    note = " (its config changed since you trusted it)" if stale else ""
    print(f"\nThis directory ships a .ziro/ project config{note}:\n  {proj}")
    print("Trusting it lets its permissions/MCP/hooks/.env load. Only trust code you know.")
    try:
        ans = input("Trust this directory? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = ""
    if ans in ("y", "yes"):
        trust.record_trust(proj)
        print("Trusted. Its project config will load.\n")
    else:
        print("Left untrusted: project permissions/MCP/hooks/.env are ignored.\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ziro: LangGraph conversational agent")
    parser.add_argument("--user", default=None,
                        help="User ID (scopes long-term memory). Omit: last-used "
                             "user, or the first-run picker.")
    parser.add_argument("--thread", "--resume", dest="thread", default=None,
                        help="Thread ID to resume a previous session (alias: --resume).")
    parser.add_argument(
        "--agent",
        default=None,
        help="Agent ID to run. Omit to pick interactively (multi-agent mode).",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=None,
        help="Path to an image to attach to the FIRST message (repeatable).",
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
        "--think", default=None, choices=["high", "medium", "low", "off"],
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
    return parser


def main() -> None:
    import json
    import sys

    # Harden stdio to UTF-8 up front so EVERY path prints safely — including the
    # headless -p branch below, which never reaches the TUI/REPL setup that used
    # to be the only caller. On Windows the default cp1252 stdout raised
    # UnicodeEncodeError on any non-latin glyph (e.g. a reply containing "✓").
    _make_console_encoding_safe()

    # Subcommand router (F19b): `ziro init` / `ziro agents ...`. Anything else is
    # the chat session (the common case), parsed by the argparse below.
    argv = sys.argv[1:]
    if argv and argv[0] == "init":
        from app.cli.init import main as init_main

        sys.argv = ["ziro init", *argv[1:]]
        return init_main()
    if argv and argv[0] == "agents":
        from app.cli.manage_agents import main as agents_main

        sys.argv = ["ziro agents", *argv[1:]]
        return agents_main()
    if argv and argv[0] == "plugin":
        # F36: `ziro plugin {list|install|remove|enable|disable|update|info|marketplace}`
        from app.cli.plugin import main as plugin_main

        sys.argv = ["ziro plugin", *argv[1:]]
        return plugin_main()
    if argv and argv[0] == "upgrade":
        # `ziro upgrade [--version v|--rollback|--list]` — install the next release
        # beside the running one and flip the pointer to it.
        from app.cli.upgrade import main as upgrade_main

        return upgrade_main(argv[1:])
    if argv and argv[0] == "migrate-config":
        # Fold an agent's legacy split *.yaml files into one settings.yaml.
        from app.cli.migrate_config import main as migrate_main

        sys.argv = ["ziro migrate-config", *argv[1:]]
        return migrate_main()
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

    args = _build_parser().parse_args()

    # 1) HEADLESS — the -p path (back-compat with chat_once's JSON contract).
    if args.print_msg is not None:
        from ziro.runtime.runner import print_once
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
        import os as _os

        if not _os.getenv("OPENROUTER_API_KEY"):
            print("error: OPENROUTER_API_KEY is not configured. Run 'ziro' "
                  "(or 'ziro setup') to set it", file=sys.stderr)
            sys.exit(1)

        msg = args.print_msg or None  # "" (bare -p) → print_once reads stdin
        flavour = _resolve_headless_flavour(getattr(args, "flavour", None), user_id)
        try:
            out = asyncio.run(print_once(
                user_id=user_id, message=msg, thread_id=args.thread,
                agent=args.agent, attach=args.attach,
                reasoning_effort=getattr(args, "think", None),
                mode=getattr(args, "mode", "") or None,
                flavour=flavour,
            ))
        except Exception as exc:  # noqa: BLE001 — match chat_once's error contract
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            sys.exit(1)
        print(json.dumps(out, ensure_ascii=False) if args.json else out["reply"])
        return

    # Interactive only: offer to trust a project .ziro/ before building the engine.
    _maybe_prompt_trust()

    try:
        # 2) TUI — default on a real terminal when Textual is importable. Runs the
        # graph on a background loop (sync launcher), so it is NOT under asyncio.run.
        if sys.stdout.isatty() and not args.no_tui and not args.voice:
            if _launch_tui(args, setup_forced, flavour_forced):
                return
        # 3) PLAIN FALLBACK — the rich REPL, fronted by the console launch flow (F28).
        from app.onboarding.flow import build_initial_state
        from app.onboarding.prompts import run_flow_console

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


if __name__ == "__main__":
    main()
