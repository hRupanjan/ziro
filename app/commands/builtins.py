"""The shipped built-in slash-commands and `register_builtins`.

Each handler is a small function over `(session, arg, console)`. Session-control
handlers (`/agent`, `/model`) queue an awaitable on `session.pending_coro` for the
loop to await (rebuilds are async); `/img` queues a built turn on
`session.pending_human`. Utility handlers print or write directly.
"""

from __future__ import annotations

import json
from pathlib import Path

from rich.console import Console

from app.commands.registry import Command, CommandRegistry, CommandResult
from app.commands.session import ChatSession
from app.core.agent_profiles import list_agent_profiles
from app.graph.state import extract_text
from app.io.attachments import build_human_message, parse_attachments


# ----- non-mutating utilities -----

def _help(session: ChatSession, arg: str, console: Console) -> CommandResult:
    console.print("[bold]Commands:[/bold]")
    registry = session.commands
    cmds = registry.all() if registry is not None else []
    for cmd in cmds:
        usage = cmd.usage or f"/{cmd.name}"
        console.print(f"  [cyan]{usage:<20}[/cyan] {cmd.help}")
    return CommandResult()


def _clear(session: ChatSession, arg: str, console: Console) -> CommandResult:
    session.clear_thread()
    console.print(f"[dim]Started a fresh thread: {session.thread_id}[/dim]")
    return CommandResult()


def _img(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/img <path> [text]: build the multimodal turn and hand it to the loop.

    Reuses the F2 builder. Queues the turn on `session.pending_human`; the loop
    invokes the graph with it (this is the one built-in that costs a model call —
    it IS the turn)."""
    clean_text, paths = parse_attachments(f"/img {arg}")
    if not paths:
        console.print("[yellow]Usage: /img <path> [your question][/yellow]")
        return CommandResult()
    human = build_human_message(
        clean_text, paths, session.active_model, session.attach_cfg
    )
    session.pending_human = human
    return CommandResult()


def _save(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/save [path]: dump the current thread's transcript to a local JSON file.

    Reads the checkpointed messages via the graph state. No store schema change;
    an empty/locked thread writes an empty list rather than raising."""
    target = (
        Path(arg.strip())
        if arg.strip()
        else Path(f"./data/transcripts/{session.thread_id}.json")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    try:
        snapshot = session.graph.get_state(session.config)
        msgs = snapshot.values.get("messages", []) if snapshot else []
        rows = [{"type": m.type, "content": extract_text(m.content)} for m in msgs]
    except Exception as exc:  # never let a transcript export crash the session
        console.print(f"[yellow]Could not read thread state: {exc}[/yellow]")
    target.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    console.print(f"[dim]Saved {len(rows)} messages -> {target}[/dim]")
    return CommandResult()


def _quit(session: ChatSession, arg: str, console: Console) -> CommandResult:
    return CommandResult(quit=True)


# ----- session control (mutate the live session) -----

def _agent(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print("Available agents:")
        for p in list_agent_profiles():
            console.print(f"  [cyan]{p.agent_id}[/cyan] — {p.description}")
        console.print(f"[dim]Current: {session.profile.agent_id}[/dim]")
        return CommandResult()
    session.pending_coro = session.rebuild_for_agent(arg)
    console.print(f"[green]Switching to agent '{arg}' (fresh thread)…[/green]")
    return CommandResult()


def _thread(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print(f"[dim]Current thread: {session.thread_id}[/dim]")
        return CommandResult()
    session.switch_thread(arg)
    console.print(f"[green]Resumed thread '{arg}'.[/green]")
    return CommandResult()


def _voice(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/voice [on|off]: toggle push-to-talk voice I/O for the live session.

    No-op (with a notice) when no VoiceSession was built — i.e. --voice was not
    passed or voice_policy.yaml is disabled. Bare /voice flips the current state."""
    if session.voice_session is None:
        console.print(
            "[yellow]Voice is unavailable. Start with --voice and enable "
            "voice_policy.yaml.[/yellow]"
        )
        return CommandResult()
    want = arg.strip().lower()
    if want == "on":
        session.voice_on = True
    elif want == "off":
        session.voice_on = False
    else:
        session.voice_on = not session.voice_on
    console.print(f"[dim]voice {'on' if session.voice_on else 'off'}[/dim]")
    return CommandResult()


def _model(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        console.print(f"[dim]Current model: {session.active_model}[/dim]")
        return CommandResult()
    session.pending_coro = session.rebuild_for_model(arg)
    console.print(f"[green]Model -> '{arg}'.[/green]")
    return CommandResult()


_EFFORTS = ("high", "medium", "low", "off")


def _think(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/think <high|medium|low|off>: set the live reasoning effort and rebuild the
    bound LLM + graph (mirrors /model — queues pending_coro for the loop). Bare
    /think prints the current value. Warns (does not block) on a model that cannot
    reason (F15)."""
    if not arg:
        console.print(
            f"[dim]Current reasoning effort: "
            f"{session.reasoning_effort or 'env default'}. "
            f"Use /think <high|medium|low|off>.[/dim]"
        )
        return CommandResult()
    effort = arg.strip().lower()
    if effort not in _EFFORTS:
        console.print(
            f"[yellow]Unknown effort: {effort}. "
            f"Choose one of: {', '.join(_EFFORTS)}.[/yellow]"
        )
        return CommandResult()
    # Graceful degrade: warn (don't block) when the live model can't reason.
    from app.core.model_specs import supports_parameter

    model = session.active_model or session.profile.model
    if effort != "off" and supports_parameter(model, "reasoning") is False:
        console.print(
            f"[yellow]Model '{model}' does not support reasoning; "
            f"/think {effort} will have no effect on this model.[/yellow]"
        )
    session.pending_coro = session.rebuild_for_effort(effort)
    console.print(f"[green]Reasoning effort → '{effort}'.[/green]")
    return CommandResult()


def _theme(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/theme [name]: switch the UI theme live (and persist the choice).

    Bare lists the discovered themes; an unknown name lists without switching.
    The live swap uses Rich's stackable push_theme so the next prompt + reply
    render in the new palette."""
    from app.core.ui_prefs import set_theme_pref
    from app.tui.theme import active, discover_palettes, set_active, to_rich_theme

    palettes = discover_palettes()
    if not arg:
        console.print("[bold]Themes:[/bold]")
        current = active().name
        for n, p in sorted(palettes.items()):
            mark = "→" if n == current else " "
            console.print(f"  {mark} [cyan]{n}[/cyan] — {p.label}")
        return CommandResult()
    name = arg.strip()
    if name not in palettes:
        console.print(f"[yellow]Unknown theme: {name}. Type /theme to list.[/yellow]")
        return CommandResult()
    set_active(name)
    console.push_theme(to_rich_theme(active()))
    set_theme_pref(name)
    console.print(f"[green]theme → {name}[/green]")
    return CommandResult()


def register_builtins(registry: CommandRegistry) -> None:
    registry.register(
        Command("help", "List commands.", _help, usage="/help", aliases=("h",))
    )
    registry.register(
        Command("agent", "Switch agent (rebuilds the session).", _agent,
                usage="/agent [id]")
    )
    registry.register(
        Command("thread", "Switch / resume a thread.", _thread, usage="/thread [id]")
    )
    registry.register(
        Command("model", "Switch the model (rebuilds the llm).", _model,
                usage="/model [id]")
    )
    registry.register(
        Command("theme", "Switch the UI theme (live + persisted).", _theme,
                usage="/theme [name]")
    )
    registry.register(
        Command("think", "Set reasoning effort (high|medium|low|off).", _think,
                usage="/think <high|medium|low|off>")
    )
    registry.register(
        Command("clear", "Start a fresh thread (same agent).", _clear, usage="/clear")
    )
    registry.register(
        Command("voice", "Toggle push-to-talk voice I/O.", _voice,
                usage="/voice [on|off]", interactive_only=True)
    )
    registry.register(
        Command("img", "Attach an image to this turn.", _img,
                usage="/img <path> [text]", interactive_only=True)
    )
    registry.register(
        Command("save", "Save the transcript to a file.", _save, usage="/save [path]")
    )
    registry.register(
        Command("quit", "Exit the session.", _quit, usage="/quit",
                aliases=("exit", "q"))
    )
