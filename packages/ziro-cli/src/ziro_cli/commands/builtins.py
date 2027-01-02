"""The shipped built-in slash-commands and `register_builtins`.

Each handler is a small function over `(session, arg, console)`. Session-control
handlers (`/agent`, `/model`) queue an awaitable on `session.pending_coro` for the
loop to await (rebuilds are async). Utility handlers print or write directly.
"""

from __future__ import annotations

import asyncio
import getpass
import sys
import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar, cast

from rich.console import Console
from rich.markup import escape

from ziro.plugins.text import printable_ascii

from ziro_cli.commands.registry import Command, CommandRegistry, CommandResult
from ziro_cli.commands.session import ChatSession
from ziro.core.agent_profiles import list_agent_profiles
from ziro.graph.state import extract_text, is_steer, is_synthetic_human
from ziro.graph.steer import strip_steer_note

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine
    from concurrent.futures import Future

    from ziro.lsp.manager import LspManager
    from ziro.plugins.installer import InstallResult, StagedInstall
    from ziro.plugins.models import Plugin

    from ziro.memory.provider import MemoryEntry, MemoryIndex, MemoryItem, MemoryProvider, Scope
    from ziro_cli.cli.login import Ask, Say
    from ziro_cli.repl_input import ReplInput

_T = TypeVar("_T")


# ----- non-mutating utilities -----

def _help(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/help: list CORE commands grouped under HELP_CATEGORIES sections, then a
    one-line hint pointing at the `#` plugin sheet. The grouping is the shared
    ``group_commands_by_category`` (also consumed by the TUI HelpModal)."""
    from ziro_cli.commands.registry import group_commands_by_category

    registry = session.commands
    cmds = registry.core_commands() if registry is not None else []
    for cat, cat_cmds in group_commands_by_category(cmds):
        console.print(f"[bold]{cat.capitalize()}[/bold]")
        for cmd in cat_cmds:
            usage = cmd.usage or f"/{cmd.name}"
            alias = f" ({', '.join(cmd.aliases)})" if cmd.aliases else ""
            console.print(f"  [cyan]{usage:<22}[/cyan] {cmd.help}[dim]{alias}[/dim]")
    n_plugin = len(registry.plugin_commands()) if registry is not None else 0
    if n_plugin:
        console.print(
            f"[dim]Plugin commands: press # to browse ({n_plugin} available).[/dim]"
        )
    else:
        console.print(
            "[dim]Plugin commands: none (enable one with /plugins).[/dim]"
        )
    return CommandResult()


def _img_removed(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/img was replaced by inline @path references."""
    console.print("[yellow]/img was removed: reference files inline with @path[/yellow]")
    return CommandResult()


def _save(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/save [path]: dump the current thread's transcript to a local JSON file.

    Reads the checkpointed messages via the graph state. No store schema change;
    an empty/locked thread writes an empty list rather than raising."""
    from ziro.core.paths import resolve_workspace_data_dir

    target = (
        Path(arg.strip())
        if arg.strip()
        else resolve_workspace_data_dir() / "transcripts" / f"{session.thread_id}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    try:
        assert session.graph is not None  # only callable inside an active session
        snapshot = session.graph.get_state(session.config)
        msgs = snapshot.values.get("messages", []) if snapshot else []
        rows = [
            {"type": m.type, "content": f"steer: {strip_steer_note(m)}" if is_steer(m) else extract_text(m.content)}
            for m in msgs if not is_synthetic_human(m)
        ]
    except Exception as exc:  # never let a transcript export crash the session
        console.print(f"[yellow]Could not read thread state: {exc}[/yellow]")
    target.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    console.print(f"[dim]Saved {len(rows)} messages -> {target}[/dim]")
    return CommandResult()


def _quit(session: ChatSession, arg: str, console: Console) -> CommandResult:
    return CommandResult(quit=True)


# Canonical names that mean "abort the in-flight turn". Shared so the REPL producer
# (which must intercept the line BEFORE it is buffered) and the registry agree.
STOP_COMMANDS = frozenset({"stop", "halt"})


def is_stop_command(line: str) -> bool:
    """True if ``line`` is a /stop (or alias) slash-command. Used by the REPL input
    producer to cancel a running turn mid-flight instead of queuing the line."""
    if not line.startswith("/"):
        return False
    name = line[1:].partition(" ")[0].strip().lower()
    return name in STOP_COMMANDS


# Commands safe to run WHILE a turn is in flight: they open a popup (MCP / skills
# inspection, settings, thread/user pickers, voice setup) or only print help, so a
# front-end may dispatch them mid-turn instead of dropping them behind the busy
# guard. Popup commands here MAY still mutate session state once the user commits a
# choice (e.g. picking a thread, changing the API key) — a front-end that bypasses
# the busy guard for these MUST defer that commit to the next clean turn boundary
# rather than applying it immediately (see ZiroTUI._defer_or_run in ziro_cli/tui/app.py).
# Shared so every front-end agrees on the set.
# ``memory`` is deliberately absent: ``/memory forget`` mutates the store at once,
# so a mid-turn ``/memory`` queues until the turn ends.
SAFE_WHILE_BUSY_COMMANDS = frozenset({
    "login", "connect", "logout",
    "mcp", "skills", "help", "h", "settings", "thread", "threads", "resume",
    "user", "voice", "agent", "model", "capability", "cap", "new", "sidebar",
    "mode", "tasks", "usage", "lsp", "fork", "side", "steer", "queue",
})


def is_safe_while_busy(line: str) -> bool:
    """True if ``line`` is a slash-command safe to run during an in-flight turn
    (a popup or a UI-only command). Front-ends route these straight through their
    command handler instead of blocking on the busy guard."""
    if not line.startswith("/"):
        return False
    name = line[1:].partition(" ")[0].strip().lower()
    return name in SAFE_WHILE_BUSY_COMMANDS


def _stop(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/stop: abort the turn currently running on this session.

    Interactive front-ends route a /stop typed mid-turn straight to the cancel path
    (the REPL producer, the TUI key/intercept). Reaching this handler means no turn
    is in flight (commands dispatch between turns), so report that — but still try the
    cancel in case a front-end calls it with a live turn registered."""
    if session.request_stop():
        console.print("[meta]■ stopped[/meta]")
    else:
        console.print("[dim]Nothing is running.[/dim]")
    return CommandResult()


# ----- the session queue (registered for help only) -----

def _steer(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/steer: handled by the interactive front-ends, which own the session queue.

    Registered for ``/help`` and the suggestion list only: this handler is given
    the ``ChatSession``, which holds neither the queue nor the "a turn is
    running" flag, so the TUI and the REPL branch on the command name before
    dispatching it here."""
    console.print("[dim]/steer is handled by the interactive front-end.[/dim]")
    return CommandResult()


def _queue(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/queue: handled by the interactive front-ends (see ``_steer``)."""
    console.print("[dim]/queue is handled by the interactive front-end.[/dim]")
    return CommandResult()


# ----- session control (mutate the live session) -----

def _agent(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        # flavour-core invariant: scope the list to the active flavour's members
        # (an out-of-flavour agent is never surfaced mid-session).
        from ziro.core.flavour_runtime import active_flavour

        man = active_flavour()
        flavour_name = man.name if man is not None else None
        console.print("Available agents:")
        for p in list_agent_profiles(flavour=flavour_name):
            # Show the meta.yaml name; keep the id (what /agent expects) alongside it.
            console.print(f"  [cyan]{p.name}[/cyan] [dim]({p.agent_id})[/dim]: {p.description}")
        cur = session.profile
        cur_name = getattr(cur, "name", None) or cur.agent_id
        console.print(f"[dim]Current: {cur_name} ({cur.agent_id})[/dim]")
        return CommandResult()
    session.pending_coro = session.rebuild_for_agent(arg)
    console.print(f"[green]Switching to agent '{arg}' (fresh thread)…[/green]")
    return CommandResult()


def _capability(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/capability [list|status] | /capability add|remove <id>: manage capabilities (F23).

    Reads/writes through the F21 CapabilityManager bound to the live session. ``add``/
    ``remove`` run synchronously (the manager is sync + serialized by its own lock)."""
    from ziro.capabilities.manager import build_session_manager

    if session.tool_registry is None:
        console.print("[yellow]Session not ready.[/yellow]")
        return CommandResult()
    manager = build_session_manager(session.profile, session.tool_registry, session.store)
    sub, _, rest = arg.partition(" ")
    sub = sub.strip().lower()
    rest = rest.strip()

    if not sub or sub in ("list", "status"):
        from rich.table import Table

        table = Table(title="Capabilities")
        for col in ("capability", "deps", "models", "enabled", "ready"):
            table.add_column(col)
        for cid, st in manager.status().items():
            table.add_row(
                cid,
                "✓" if st.deps_present else "-",
                "✓" if st.models_present else "-",
                "✓" if st.enabled else "-",
                "[green]ready[/green]" if st.ready else "[dim]no[/dim]",
            )
        console.print(table)
        return CommandResult()

    if sub in ("add", "remove") and rest:
        try:
            if sub == "add":
                add = manager.add(rest, mode="auto")
                console.print(f"[green]add {rest}:[/green] " + _fmt_steps(add.steps))
                if add.deps_pending:
                    guided = [s.detail for s in add.steps if s.kind == "guided"]
                    if guided:
                        console.print(f"[yellow]pending - run:[/yellow] {guided[0]}")
            else:
                rem = manager.remove(rest)
                console.print(f"[green]remove {rest}:[/green] " + _fmt_steps(rem.steps))
        except ValueError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
        return CommandResult()

    console.print("[yellow]Usage: /capability [list] | /capability add|remove <id>[/yellow]")
    return CommandResult()


def _fmt_steps(steps) -> str:
    return ", ".join(f"{s.kind}{'' if s.ok else '(!)'}" for s in steps) or "no-op"


def _resolve_thread_row(
    token: str, rows: list[tuple[str, dict]]
) -> tuple[str, dict] | None:
    """Resolve a `<n|id>` token against `rows` (from `threads_for`) — a 1-based
    index or an exact thread id. `None` if neither matches (an id not in the
    index — the resume path treats that as an unindexed raw switch)."""
    if token.isdigit() and 1 <= int(token) <= len(rows):
        return rows[int(token) - 1]
    for t, e in rows:
        if t == token:
            return t, e
    return None


def _thread(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/thread [n|id|new|delete <n|id>] — the one thread command: no arg lists,
    `new` starts fresh (absorbs the old /clear), `delete`/`rm <n|id>` permanently
    deletes (index + checkpoint, confirmed) — the current thread following with
    a fresh one — a digit or indexed id resumes, and an UNindexed id falls back
    to a raw switch (the old /thread behavior)."""
    from ziro.state.threads_index import threads_for

    if arg == "new":
        session.clear_thread()
        console.print(f"[dim]Started a fresh thread: {session.thread_id}[/dim]")
        return CommandResult()

    parts = arg.split(maxsplit=1)
    if parts and parts[0] in ("delete", "rm"):
        rest = parts[1].strip() if len(parts) > 1 else ""
        if not rest:
            console.print("[yellow]Usage: /thread delete <n|id>[/yellow]")
            return CommandResult()
        resolved = _resolve_thread_row(rest, threads_for(session.user_id, session.flavour))
        if resolved is None:
            console.print(f"[yellow]No such thread: {rest}[/yellow]")
            return CommandResult()
        tid, entry = resolved
        title = entry.get("title") or tid
        answer = input(f"Delete '{title}' permanently? [y/N] ").strip().lower()
        if answer != "y":
            console.print("[dim]Cancelled.[/dim]")
            return CommandResult()

        async def _do_delete() -> None:
            await session.delete_thread(tid)

        session.pending_coro = _do_delete()
        console.print(f"[dim]Deleting thread '{title}'...[/dim]")
        return CommandResult()

    rows = threads_for(session.user_id, session.flavour)
    if not arg:
        if not rows:
            console.print("[dim]No indexed threads yet. /new starts one.[/dim]")
            return CommandResult()
        console.print("[bold]Threads:[/bold]")
        for i, (t, e) in enumerate(rows, start=1):
            console.print(f"  {i}. {e.get('title') or t}  ·  {e.get('agent', '?')}")
        console.print(
            "[dim]/thread <n|id> resumes one; /thread new starts fresh; "
            "/thread delete <n|id> removes one.[/dim]"
        )
        return CommandResult()
    resolved = _resolve_thread_row(arg, rows)
    if resolved is None:
        # Unindexed id → raw switch (pre-consolidation /thread <id> behavior).
        # Spec: "Raw fallback replays history the same way" — queue the same
        # history-print step the indexed path (_resume_thread) ends with.
        session.switch_thread(arg)
        console.print(f"[green]Resumed thread '{arg}'.[/green]")
        # switch_thread queued a per-thread MCP reconcile on pending_coro; compose
        # it with the resume-history print rather than clobbering it (else the
        # thread-scoped plugin resync would be silently dropped on this path).
        _resync = session.pending_coro

        async def _resume_then_resync() -> None:
            await _print_resume_history(session, console)
            if _resync is not None:
                await _resync

        session.pending_coro = _resume_then_resync()
        return CommandResult()
    tid, entry = resolved
    agent = entry.get("agent")
    session.pending_coro = _resume_thread(session, tid, agent, console)
    console.print(f"[dim]thread → {tid}[/dim]")
    return CommandResult(handled=True)


def _new(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/new — start a fresh thread on the same agent/model.

    The dedicated spelling of ``/thread new`` (which absorbed the retired
    ``/clear``). Delegates rather than duplicating, so the two can never drift.
    Takes no argument; anything trailing is ignored."""
    return _thread(session, "new", console)


def _clear(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/clear (D96): a fresh conversation. SessionEnd and the next SessionStart see it as ``clear``."""
    session.pending_coro = _clear_coro(session, console)
    return CommandResult()


async def _clear_coro(session: ChatSession, console: Console) -> None:
    await session.clear_conversation()  # SessionEnd hooks run off the loop inside
    console.print(f"[dim]Started a fresh conversation: {session.thread_id}[/dim]")


async def _compact_coro(session: ChatSession, instructions: str, console: Console) -> None:
    from rich.markup import escape

    for notice in await session.compact_now(instructions):
        console.print(f"[dim]{escape(notice)}[/dim]")


def _compact(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/compact [instructions] (D96): compact now with no model call; the instructions focus the summary."""
    session.pending_coro = _compact_coro(session, arg, console)
    return CommandResult()


def _user(session: ChatSession, arg: str, console: Console) -> CommandResult:
    from ziro.state.users import list_users, validate_user_id

    if not arg:
        console.print("[bold]Users:[/bold]")
        for uid in list_users():
            marker = " [dim](current)[/dim]" if uid == session.user_id else ""
            console.print(f"  {uid}{marker}")
        console.print("[dim]/user <id> switches (fresh thread, own memories).[/dim]")
        return CommandResult(handled=True)
    if not validate_user_id(arg):
        console.print("[red]Invalid user id: 1-64 chars of [A-Za-z0-9_-].[/red]")
        return CommandResult(handled=True)
    session.pending_coro = session.rebuild_for_user(arg)
    console.print(f"[dim]user → {arg} (fresh thread)[/dim]")
    return CommandResult(handled=True)


async def _resume_thread(
    session: ChatSession, thread_id: str, agent_id: str | None, console: Console,
) -> None:
    """Resume a thread; if it belongs to a different agent, rebuild first.

    A3: also replay the resumed thread's history — without this a resumed
    thread looked exactly like a brand-new, empty one.

    Final review FIX 1: ``switch_thread`` queues a per-thread MCP reconcile on
    ``session.pending_coro`` — but THIS coroutine is itself what the indexed
    ``/thread <n>`` branch already queued on ``pending_coro`` (the driver loop
    extracted and is about to await it), so leaving the resync sitting on
    ``pending_coro`` here just gets silently dropped (or, worse, warns
    "coroutine never awaited" when it's overwritten by the next queued apply).
    Rescue it immediately after ``switch_thread`` — before anything else can
    touch ``pending_coro`` — and compose it in, mirroring the raw-switch
    ``_resume_then_resync`` pattern above."""
    if agent_id and agent_id != session.profile.agent_id:
        await session.rebuild_for_agent(agent_id)
    session.switch_thread(thread_id)
    resync = session.pending_coro
    session.pending_coro = None
    await _print_resume_history(session, console)
    if resync is not None:
        await resync


def _parse_fork_arg(arg: str) -> tuple[Literal["latest", "pick", "n"], int | None, str | None]:
    """``/fork [pick|<n>] [name]``: ``pick``, a leading all-digit token (reply n), else a name."""
    head, _, rest = arg.strip().partition(" ")
    if head == "pick":
        return ("pick", None, rest.strip() or None)
    if head.isdecimal():  # isdigit() also takes "²", which int() rejects
        return ("n", int(head), rest.strip() or None)
    return ("latest", None, arg.strip() or None)


def _fork(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/fork (F44): branch this conversation into a new thread at an agent reply."""
    kind, n, name = _parse_fork_arg(arg)
    session.pending_coro = _fork_coro(session, kind, n, name, console)
    return CommandResult()


async def _fork_coro(
    session: ChatSession, kind: str, n: int | None, name: str | None, console: Console,
) -> None:
    from ziro.state.fork import ORIGIN_DELETED_NOTE, ForkRefused, fork_notice, resolve_fork_target

    try:
        points = await session.fork_points()
        if kind == "pick":
            resolve_fork_target(points, None)  # refuses an empty thread, or one with nothing left to fork
            for p in points:
                if p.available:
                    console.print(f"  {p.n}. {p.preview}", markup=False)
                else:
                    console.print(f"  {p.n}. {p.preview} (unavailable)", style="dim", markup=False)
            if not all(p.available for p in points):
                console.print(ORIGIN_DELETED_NOTE, style="dim", markup=False)
            console.print(f"Run /fork <n> {name or '[name]'} to fork at one.", style="dim", markup=False)
            return
        mid = resolve_fork_target(points, n)
        src = session.thread_id
        new = await session.fork(at_message_id=mid, name=name)
    except ForkRefused as exc:
        console.print(str(exc), style="yellow", markup=False)
        return
    console.print(fork_notice(src, new), style="dim", markup=False)
    await _print_resume_history(session, console)


def _side(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/side (F44): a tool-less side question over this conversation; nothing is saved."""
    history = session.side_history.setdefault(session.thread_id, [])
    question = arg.strip()
    if not question:
        if history:
            console.print("[side] " + history[-1][1], markup=False)
        else:
            console.print("No side question yet: /side <question>", style="dim", markup=False)
        return CommandResult()
    session.pending_coro = _side_coro(session, question, history, console)
    return CommandResult()


async def _side_coro(
    session: ChatSession, question: str, history: list[tuple[str, str]], console: Console,
) -> None:
    try:
        answer = await session.side_question(question, list(history))
    except Exception as exc:  # noqa: BLE001, a failed side question must never end the REPL
        console.print(f"[side] Side question failed: {exc}", style="yellow", markup=False)
        return
    history.append((question, answer))
    console.print("[side] " + answer, markup=False)


async def _print_resume_history(session: ChatSession, console: Console) -> None:
    """Print the last ~10 non-empty human/agent messages of the CURRENT thread
    as dim ``You:``/``Agent:`` lines — the REPL counterpart of the TUI's
    ``ZiroTUI._replay_history``. A silent no-op on an empty/new thread."""
    from langchain_core.messages import AIMessage, HumanMessage

    from rich.markup import escape

    from ziro_cli.commands.prompt_macros import plugin_command_label
    from ziro.graph.state import is_steer, is_synthetic_human
    from ziro.graph.steer import strip_steer_note
    from ziro.io.media import is_media_block

    msgs = await session.get_state_messages()
    lines: list[tuple[str, str]] = []
    for m in msgs:
        if isinstance(m, HumanMessage):
            if is_synthetic_human(m):
                continue
            if is_steer(m):
                lines.append(("You", f"steer: {strip_steer_note(m)}"))
                continue
            pname = m.additional_kwargs.get("ziro_plugin_command")
            if pname:
                lines.append(("plugin", plugin_command_label(
                    pname, m.additional_kwargs.get("ziro_plugin_args", ""))))
                continue
            role = "You"
        elif isinstance(m, AIMessage):
            role = "Agent"
        else:
            continue  # skip ToolMessage / SystemMessage / etc.
        text = extract_text(m.content)
        if text:
            lines.append((role, text))
            if role == "You":
                names = [r["rel"] for r in m.additional_kwargs.get("ziro_refs") or []]
                if isinstance(m.content, list):
                    names += [str(b["ziro_name"]) for b in m.content if is_media_block(b)]
                if names:
                    lines.append(("plugin", f"attached: {escape(', '.join(names))}"))
    if not lines:
        return
    tail = lines[-10:]
    console.print(
        f"[dim]resumed thread {session.thread_id}: replaying last "
        f"{len(tail)} message(s)[/dim]"
    )
    for role, text in tail:
        if role == "plugin":
            console.print(f"[dim]{text}[/dim]")   # `text` is already the full chip
        else:
            console.print(f"[dim]{role}:[/dim] {text}")


def _voice(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/voice [on|off]: toggle push-to-talk voice I/O for the live session.

    B4: no session yet (``--voice`` wasn't passed, or voice_policy.yaml is
    disabled, or deps/model are missing) → try a lazy build; if THAT still
    fails, offer the guided F21 capability setup right here instead of a
    dead-end notice ("give him an option ... download it ... or leave it",
    per the user report). Bare /voice flips the current state."""
    if session.voice_session is None:
        cfg = session.profile.load_voice_config()
        if cfg.enabled:
            try:
                from ziro.voice.pipeline import VoiceSession

                session.voice_session = VoiceSession.build(cfg)
            except Exception:  # noqa: BLE001 — fall through to the setup offer
                session.voice_session = None
        if session.voice_session is None:
            _offer_voice_setup(session, console)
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


def _offer_voice_setup(session: ChatSession, console: Console) -> None:
    """B4: print what's blocking voice (the F21 capability manager's own probe,
    not a reimplementation of it) and offer to run the guided add right here.
    ``manager.add`` can be slow (pip install / model download), so a 'y' queues
    it on ``pending_coro`` for the driver loop to await rather than blocking
    the y/N prompt itself."""
    if session.tool_registry is None:
        console.print(
            "[yellow]Voice is unavailable. Start with --voice and enable "
            "voice_policy.yaml.[/yellow]"
        )
        return
    from ziro.capabilities.manager import build_session_manager

    manager = build_session_manager(session.profile, session.tool_registry, session.store)
    missing = manager.describe_missing("voice-local") or ["voice needs setup"]
    console.print("[yellow]Voice needs setup:[/yellow]")
    for line in missing:
        console.print(f"  - {line}")
    try:
        answer = input("Download & enable voice now? [y/N] ").strip().lower()
    except EOFError:
        answer = "n"
    if answer != "y":
        console.print(
            "[dim]Skipped. Run `/capability add voice-local` any time to try again.[/dim]"
        )
        return

    async def _do_add() -> None:
        # off the event loop: manager.add() can pip-install + download a model,
        # both blocking, synchronous calls (mirrors the F11 STT/TTS to_thread
        # pattern already used for slow calls elsewhere in the driver loop).
        try:
            add = await asyncio.to_thread(manager.add, "voice-local", mode="auto")
        except Exception as exc:  # noqa: BLE001 — CapabilityInstallError from a
            # failed pip install, but also e.g. OSError from an artifact
            # download. The driver loop only guards pending_coro with a
            # ValueError handler, so an uncaught raise here would break the
            # REPL loop — the exact dead-end this feature exists to prevent.
            console.print(
                f"[red]voice setup failed: {exc}[/red] [dim]- you can retry "
                "with /voice or run `/capability add voice-local`.[/dim]"
            )
            return
        console.print(f"[green]add voice-local:[/green] " + _fmt_steps(add.steps))
        if add.deps_pending:
            guided = [s.detail for s in add.steps if s.kind == "guided"]
            if guided:
                console.print(f"[yellow]pending - run:[/yellow] {guided[0]}")
            return
        # The policy flip just wrote voice_policy.yaml — re-read (load_voice_config
        # re-parses the file every call), never assume enabled from add() alone.
        cfg = session.profile.load_voice_config()
        if not cfg.enabled:
            console.print(
                "[yellow]voice-local installed, but the policy flip needs a "
                "restart to take effect here.[/yellow]"
            )
            return
        try:
            from ziro.voice.pipeline import VoiceSession

            session.voice_session = VoiceSession.build(cfg)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Voice still unavailable: {exc}[/red]")
            return
        session.voice_on = True
        console.print("[green]Voice ON.[/green] [dim]/voice off to stop.[/dim]")

    session.pending_coro = _do_add()


def _model(session: ChatSession, arg: str, console: Console) -> CommandResult:
    if not arg:
        from ziro_cli.onboarding.login import listed_models

        async def _list_models() -> None:
            provider = session.active_provider
            suffix = f" ({provider})" if provider else ""
            console.print(f"Current model: {session.active_model or 'none'}{suffix}", markup=False)
            models = await asyncio.to_thread(listed_models, provider)
            shown = models[:10]
            if shown:
                console.print("Available: " + ", ".join(shown), markup=False)
                if len(models) > len(shown):
                    console.print(f"{len(models) - len(shown)} more models not shown.", style="dim")
            else:
                console.print("No models listed.", style="dim")
            console.print("Switch with /model <name>.", markup=False)

        session.pending_coro = _list_models()
        return CommandResult()
    if arg.strip() == "info":
        from ziro_cli.commands.model_info import model_info_lines

        if not session.active_model:
            console.print("[dim]No active model.[/dim]")
            return CommandResult()
        for line in model_info_lines(
            session.active_model, session.active_provider, session.thread_id
        ):
            console.print(line)
        return CommandResult()
    from ziro.hooks.model_switch import ModelSwitchRefused

    async def _switch() -> None:
        try:
            await session.rebuild_for_model(
                arg, source="command",
                approve=lambda req: asyncio.wrap_future(
                    session.approval_queue.push(req, scope="session")
                ))
        except ModelSwitchRefused as exc:
            console.print(f"[yellow]Model switch refused: {escape(str(exc))}[/yellow]")
            return
        console.print(f"[green]Model -> '{arg}'.[/green]")

    session.pending_coro = _switch()
    return CommandResult()


_EFFORTS = ("high", "medium", "low", "off", "xhigh", "max")


def _think(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/think <high|medium|low|off|xhigh|max>: set the live reasoning effort and rebuild the
    bound LLM + graph (mirrors /model — queues pending_coro for the loop). Bare
    /think prints the current value. Warns (does not block) on a model that cannot
    reason (F15)."""
    if not arg:
        console.print(
            f"[dim]Current reasoning effort: "
            f"{session.reasoning_effort or 'env default'}. "
            f"Use /think <high|medium|low|off|xhigh|max>.[/dim]"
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
    from ziro.core.config import get_default_provider
    from ziro.llm.capabilities import supports_parameter

    provider = session.active_provider or session.profile.provider or get_default_provider()
    model = session.active_model or session.profile.model
    if effort != "off" and supports_parameter(model, "reasoning", provider) is False:
        console.print(
            f"[yellow]Model '{model}' does not support reasoning; "
            f"/think {effort} will have no effect on this model.[/yellow]"
        )
    session.pending_coro = session.rebuild_for_effort(effort)
    console.print(f"[green]Reasoning effort → '{effort}'.[/green]")
    return CommandResult()


def _mode(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/mode [name]: show or switch this agent's execution mode (Spec B).

    Bare /mode prints the current mode + the agent's list (marking the active
    one); an unknown name errors, listing the valid ones. A mode-free agent (no
    modes_policy.yaml, or one that's disabled/empty) gets a one-line hint —
    /mode is a no-op knob for it, same as Shift+Tab. Purely synchronous (no
    pending_coro): unlike /think or /model this never rebuilds anything — the
    live permission gate re-reads the persisted mode on the next tool-eval.
    Duck-types identically against ``ChatSession`` (REPL) and ``TurnRunner``
    (TUI, via the generic CommandRegistry fall-through in ziro_cli/tui/app.py) —
    both expose ``modes_config`` / ``mode`` / ``set_mode``."""
    cfg = session.modes_config
    if cfg is None or not cfg.enabled or not cfg.modes:
        console.print("[dim]This agent has no execution modes.[/dim]")
        return CommandResult()
    if not arg:
        listing = ", ".join(
            f"*{m.name}*" if m.name == session.mode else m.name for m in cfg.modes
        )
        console.print(f"[dim]Current mode: {session.mode}. Available: {listing}.[/dim]")
        return CommandResult()
    name = arg.strip()
    if cfg.by_name(name) is None:
        valid = ", ".join(m.name for m in cfg.modes)
        console.print(f"[yellow]Unknown mode: {name}. Choose one of: {valid}.[/yellow]")
        return CommandResult()
    session.set_mode(name)
    console.print(f"[green]Mode → '{name}'.[/green]")
    return CommandResult()


def _theme(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/theme [name]: list the UI themes or switch to one (D91).

    Bare /theme lists every theme Ziro knows (built-in, bundled, project, home
    and the plugin themes), marking the active one; a name applies the palette
    live and persists it, so the next session starts with it. The names and
    the labels are plugin data, so they are made safe (``_safe``): a theme
    name can never forge markup or carry an escape sequence into the
    transcript. Duck-types over ChatSession (REPL) and TurnRunner (TUI): both
    dispatch the same handler, and the TUI applies the palette to the running
    app itself."""
    from rich.console import Console as RichConsole

    from ziro.core.ui_prefs import set_theme_pref
    from ziro_cli.tui.theme import active, discover_palettes, set_active, theme_choices, to_rich_theme

    name = arg.strip()
    # ONE discovery: the list and the palette come from the SAME snapshot, so
    # a theme that vanishes in between (a plugin uninstalled, a tree edited,
    # a trust record broken) can never raise - it is simply not in the map.
    palettes = discover_palettes()
    if not name:
        current = active().name
        console.print("Themes (-> = active):")
        for theme_name, label in theme_choices(palettes):
            marker = "->" if theme_name == current else "  "
            console.print(f"  {marker} {_safe(theme_name)}  {_safe(label)}")
        return CommandResult()
    palette = palettes.get(name)
    if palette is None:
        console.print(f"[yellow]Unknown theme: {_safe(name)}. Type /theme to list.[/yellow]")
        return CommandResult()
    set_active(palette)
    set_theme_pref(name)
    if isinstance(console, RichConsole):
        # The REPL's live swap (the TUI's console is not a Rich Console: the
        # TUI applies the palette to the running app instead).
        console.push_theme(to_rich_theme(active()))
    console.print(f"[green]Theme set to {_safe(name)}.[/green]")
    return CommandResult()


def _output_style(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/output-style [name]: list or pick this workspace's output style (D54).

    Bare /output-style lists ``default`` (Ziro's normal replies) plus the plugin
    styles that are available to this thread, marking the one selected for this
    workspace; a name picks it (and ``default`` clears the selection). The
    selection is per workspace (a linked worktree is its own workspace) and
    persists through the prefs file, so it applies to the next model call of
    this and every later session in the same workspace (nothing is rebuilt).
    Duck-types over ChatSession (REPL) and TurnRunner (TUI): both expose
    ``config``, and the run config carries the thread's workspace and its
    active plugin set."""
    from ziro.core.paths import resolve_workspace_root
    from ziro.core.ui_prefs import get_output_style_pref, set_output_style_pref
    from ziro.plugins.discovery import active_ids_from_configurable
    from ziro.plugins.output_styles import DEFAULT_STYLE, list_output_styles

    configurable = dict(session.config.get("configurable") or {})
    ws = Path(str(configurable.get("workspace") or resolve_workspace_root()))
    styles = list_output_styles(active_ids_from_configurable(configurable))
    forced = next((s for s in styles if s.force_for_plugin), None)
    if not arg.strip():
        current = get_output_style_pref(ws) or DEFAULT_STYLE
        lines = ["Output styles (* = selected for this workspace):",
                 f"  {'*' if current == DEFAULT_STYLE else ' '} default  Ziro's normal replies"]
        # The id and the description are plugin-controlled: escape them so a
        # plugin can never forge markup in this listing.
        lines += [f"  {'*' if s.id == current else ' '} {_safe(s.id)}  {_safe(s.description)}"
                  for s in styles]
        if forced is not None:
            lines.append(f"In effect: {_safe(forced.id)} (forced by its plugin while it is active)")
        console.print("\n".join(lines))
        return CommandResult()
    name = arg.strip()
    if name != DEFAULT_STYLE and name not in {s.id for s in styles}:
        valid = ", ".join(["default", *(_safe(s.id) for s in styles)])
        console.print(f"[yellow]Unknown output style: {_safe(name)}. Choose one of: {valid}.[/yellow]")
        return CommandResult()
    set_output_style_pref(ws, None if name == DEFAULT_STYLE else name)
    console.print(f"[green]Output style set to {_safe(name)}.[/green]")
    if forced is not None and forced.id != name:
        console.print(f"[yellow]{_safe(forced.id)} stays in effect while its plugin is active.[/yellow]")
    return CommandResult()


def secrets_lines() -> list[str]:
    """``/secrets``: every provider key and stored secret name with set/unset, never a value."""
    from ziro.secrets import default_secret_store, get_secret
    from ziro.state.env_store import provider_key_names

    store = default_secret_store()
    try:
        stored = set(store.names())
    except Exception:  # noqa: BLE001, a store that cannot list still answers per name
        stored = set()
    names = sorted(set(provider_key_names()) | stored)
    return [f"{n}  {'set' if get_secret(n) else 'unset'}" for n in names] + [
        "/secrets set NAME (hidden input) · /secrets delete NAME"]


def store_secret(name: str, value: str) -> str:
    """Write one secret to this home's store; the reply never contains the value."""
    from ziro.secrets import SecretStoreError
    from ziro.llm.registry import note_credentials_changed
    from ziro_cli.cli.secrets import _record_names
    from ziro_cli.secrets_store import default_store, drop_env_copy

    store = default_store()
    try:
        if value:
            store.set(name, value)
        changed = bool(value) or store.delete(name)
    except SecretStoreError as exc:
        return f"secrets: {exc}"
    dropped = drop_env_copy(name)
    if not (changed or dropped):
        return f"{name} is not stored."
    note_credentials_changed()
    _record_names(store)
    return f"{'Stored' if value else 'Deleted'} {name}" + (" (and removed its plaintext copy from .env)." if dropped else ".")


SECRETS_USAGE = "usage: /secrets [set NAME | delete NAME]; a value is never typed on the command line"


def _secrets(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """F57 item 6: list, set (hidden input) or delete this home's secrets."""
    parts = arg.split()
    if parts[:1] == ["delete"] and len(parts) == 2:
        console.print(store_secret(parts[1], ""), markup=False)
    elif parts[:1] == ["set"] and len(parts) == 2:
        # The REPL's input thread is already reading the terminal: a second reader (getpass) would
        # race it and the typed key could be sent to the model as a chat line. Ask on that reader.
        repl_input = getattr(session, "repl_input", None)
        if repl_input is None or not sys.stdin.isatty():
            console.print(f"Run `ziro secrets set {parts[1]}` in a terminal.", markup=False)
            return CommandResult()
        name = parts[1]

        async def _ask_and_store() -> None:
            try:
                with repl_input.private_input():
                    value = (await asyncio.to_thread(repl_input.ask, f"{name} (input hidden): ", secret=True)).strip()
            except (EOFError, KeyboardInterrupt):
                console.print("cancelled", markup=False)
                return
            reply = await asyncio.to_thread(store_secret, name, value) if value else "No value given; nothing stored."
            console.print(reply, markup=False)

        session.pending_coro = _ask_and_store()
    elif parts:
        console.print(SECRETS_USAGE, markup=False)
    else:
        for line in secrets_lines():
            console.print(line, markup=False)
    return CommandResult()


def _terminal(session: ChatSession, console: Console, command: str) -> "ReplInput | None":
    """The REPL's one input reader, or None after telling the user which ``command`` to run instead. A
    second reader (``input``, ``getpass``) would race it, and a typed key could reach the model."""
    repl_input = session.repl_input
    if repl_input is None or not sys.stdin.isatty():
        console.print(f"Run `{command}` in a terminal.", markup=False)
        return None
    return repl_input


async def _sign_in_step(
    session: ChatSession, console: Console, repl_input: "ReplInput", step: "Callable[[Ask, Say], _T]",
) -> "_T | None":
    """Run a step of ``ziro_cli.cli.login`` in a thread, asking on the REPL's reader. None when the user
    left it or it failed, which is said here."""
    from ziro_cli.onboarding.login import SignInError

    left = False

    def ask(question: str, hidden: bool) -> str:
        if left:  # /stop ended the command while the thread was busy: the next line is a chat line
            raise EOFError
        return repl_input.ask(question, secret=hidden)

    def say(text: str) -> None:
        if not left:
            console.print(text, markup=False, emoji=False, highlight=False, soft_wrap=True)

    try:
        with repl_input.private_input():
            return await asyncio.to_thread(step, ask, say)
    except (EOFError, KeyboardInterrupt):
        say("Stopped.")
    except (SignInError, getpass.GetPassWarning) as exc:
        say(str(exc))
    finally:
        left = True
    return None


async def _after_login(session: ChatSession) -> None:
    """The chat goes on with the login it has now, on its own provider and model (D7)."""
    from ziro.llm.custom import provider_ready

    active = (session.active_provider, session.active_model)
    # The defaults can have moved: a chat that never picked a pair would follow them.
    if active[0] and (session._thread_pair()[:2] != active or not await asyncio.to_thread(provider_ready, active[0])):
        session.hold_pair()
    await session.rebind()


async def _login_coro(session: ChatSession, console: Console, repl_input: "ReplInput", provider: str | None) -> None:
    from ziro.hooks.model_switch import ModelSwitchRefused
    from ziro_cli.cli.login import run_login
    from ziro_cli.onboarding.login import SignInError, default_save_error, provider_name, save_default_pair

    active = (session.active_provider, session.active_model or "") if session.active_provider else None
    pair = await _sign_in_step(
        session, console, repl_input, lambda ask, say: run_login(provider, ask=ask, say=say, active=active))
    if pair is None:
        await _after_login(session)
        return
    label, model = pair
    try:
        await session.rebuild_for_model(
            model, label, source="picker",
            approve=lambda req: asyncio.wrap_future(session.approval_queue.push(req, scope="session")))
    except ModelSwitchRefused as exc:
        console.print(f"Model switch refused: {exc}", style="yellow", markup=False)
        await _after_login(session)
        return
    try:
        await asyncio.to_thread(save_default_pair, label, model)
    except SignInError as exc:
        console.print(default_save_error(label, model, exc), style="yellow", markup=False)
        return
    console.print(f"This chat and new chats use {provider_name(label)} with {model}.", style="green", markup=False)


def _login(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/login [provider] (F61): the steps of ``ziro login``, then this chat and the default follow the pick."""
    from ziro_cli.cli.login import NO_KEY_ARGUMENT

    parts = arg.split()
    if len(parts) > 1:
        console.print(f"usage: /login [provider]. {NO_KEY_ARGUMENT}", markup=False)
    elif repl_input := _terminal(session, console, "ziro login"):
        session.pending_coro = _login_coro(session, console, repl_input, parts[0] if parts else None)
    return CommandResult()


def _logout(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/logout [provider] (F61): the chat keeps its provider and model, and waits when they are signed out."""
    from ziro_cli.cli.login import run_logout

    parts = arg.split()
    if len(parts) > 1:
        console.print("usage: /logout [provider]", markup=False)
    elif repl_input := _terminal(session, console, "ziro logout"):
        async def _run() -> None:
            await _sign_in_step(session, console, repl_input, lambda ask, say: run_logout(
                parts[0] if parts else None, ask=ask, say=say, active=session.active_provider))
            await _after_login(session)

        session.pending_coro = _run()
    return CommandResult()


def _settings(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """REPL /settings: numbered sections, asked on the REPL's reader. The provider, its key and the model
    are /login; the others persist via env_store (langfuse → reset handler; DATABASE_URL →
    next-launch notice)."""
    repl_input = _terminal(session, console, "ziro setup")
    if repl_input is not None:
        session.pending_coro = _settings_coro(session, arg, console, repl_input)
    return CommandResult()


async def _settings_coro(session: ChatSession, arg: str, console: Console, repl_input: "ReplInput") -> None:
    from ziro.state.env_store import persist_env

    async def ask(question: str, secret: bool = False) -> str:
        return (await asyncio.to_thread(repl_input.ask, question, secret=secret)).strip()

    console.print("[bold]Settings[/bold]  1. provider, key and model  2. langfuse  3. database url  "
                  "4. show thread id in footer  (Enter = done)")
    try:
        picked = arg or await ask("Section [done]: ")
        if picked == "1":
            await _login_coro(session, console, repl_input, None)
        elif picked == "2":
            with repl_input.private_input():
                pub = await ask("LANGFUSE_PUBLIC_KEY (blank clears): ")
                sec = await ask("LANGFUSE_SECRET_KEY (hidden, blank clears): ", secret=True)
                host = await ask("LANGFUSE_HOST (blank keeps): ")
            updates = {"LANGFUSE_PUBLIC_KEY": pub, "LANGFUSE_SECRET_KEY": sec}
            if host:
                updates["LANGFUSE_HOST"] = host
            persist_env(updates)
            session.reset_langfuse()
            console.print("[dim]langfuse updated, tracer reset[/dim]")
        elif picked == "3":
            persist_env({"DATABASE_URL": await ask("DATABASE_URL (blank clears): ")})
            console.print("[yellow]DATABASE_URL saved, applies on the next launch "
                          "(the persistence backend cannot hot-swap).[/yellow]")
        elif picked == "4":
            from ziro.core.ui_prefs import get_show_thread_in_footer, set_show_thread_in_footer

            current = get_show_thread_in_footer()
            ans = (await ask(f"Show thread id in footer [{'on' if current else 'off'}] "
                             "(on/off, Enter keeps): ")).lower()
            if ans in ("on", "off"):
                set_show_thread_in_footer(ans == "on")
                console.print(f"[dim]show thread id in footer → {ans}[/dim]")
    except (EOFError, KeyboardInterrupt):
        console.print("[dim]Stopped.[/dim]")
    except getpass.GetPassWarning as exc:
        console.print(str(exc), markup=False)


def _sidebar(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/sidebar: TUI-only — toggles the right pane (todos / tools / plugins).

    The REPL has no side pane to toggle (see ZiroTUI.action_toggle_sidebar, wired
    directly in ZiroTUI._handle_command since it needs the live app instance, not
    the session); recognised here only so /help and chat_once's command surface
    know the name and print a redirect instead of "Unknown command"."""
    console.print("[dim]/sidebar is TUI-only (Ctrl+G there toggles it).[/dim]")
    return CommandResult()


def _mcp(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/mcp: print the live MCP server status table.

    REPL surface (the TUI opens a panel instead — see ZiroTUI.action_open_mcp).
    ``status()`` is synchronous and non-raising (F18), so the handler stays sync and
    makes no graph/model call. With an argument, show that one server's tools."""
    manager = getattr(session, "mcp_manager", None)
    if manager is None:
        console.print("[yellow]MCP manager unavailable (no servers configured).[/yellow]")
        return CommandResult()
    statuses = manager.status()
    if not statuses:
        console.print("[dim]No MCP servers configured.[/dim]")
        return CommandResult()

    if arg.strip():                      # /mcp <server> → that server's tools
        st = statuses.get(arg.strip())
        if st is None:
            console.print(f"[yellow]Unknown MCP server: {arg.strip()}[/yellow]")
            return CommandResult()
        console.print(
            f"[bold]{_safe(st.name)}[/bold]  [dim]({st.state}, {st.tool_count} tools)[/dim]"
        )
        if st.tool_specs:                # richer peek: func(args) — description
            for spec in st.tool_specs:
                sig = _safe(f"{spec.name}({spec.args})" if spec.args else f"{spec.name}()")
                console.print(f"  [cyan]{sig}[/cyan]")
                if spec.description:
                    console.print(f"    [dim]{_safe(spec.description)}[/dim]")
        else:
            for t in st.tools:
                console.print(f"  [cyan]{_safe(t)}[/cyan]")
        if st.last_error:
            console.print(f"  [red]error:[/red] {_safe(st.last_error)}")
        return CommandResult()

    from rich.table import Table         # rich is already a dep (main.py)

    table = Table(title="MCP servers")
    for col in ("server", "state", "transport", "auth", "tools"):
        table.add_column(col)
    for st in statuses.values():
        color = {"connected": "green", "error": "red",
                 "connecting": "yellow"}.get(st.state, "dim")
        table.add_row(
            _safe(st.name), f"[{color}]{st.state}[/{color}]", st.transport,
            st.auth_kind + (" 🔒" if st.auth_kind == "oauth" else ""),
            str(st.tool_count),
        )
    console.print(table)
    console.print(
        "[dim]Connect/disconnect/reconnect live from the TUI panel "
        "(Ctrl+O or /mcp in the TUI).[/dim]"
    )
    return CommandResult()


def _lsp_command_text(manager: "LspManager | None", arg: str) -> str:
    """Pure text for ``/lsp`` (unit-testable): the session's plugin LSP servers, or one server's
    detail (plugin, command, files, pid, last error, stderr). It reads the manager's cached
    status only (no spawn, no tree hash, no file system), and every string a server or plugin
    controls goes through ``display_text`` (clean, redacted, clipped). The result is PLAIN text:
    print it as a Rich ``Text``, never as markup."""
    from ziro.lsp.format import display_text as show

    statuses = manager.status() if manager is not None else ()
    if not statuses:
        return "No LSP servers. They come from trusted, active plugins that declare lspServers."
    name = show(arg, 120)
    if not name:
        rows = ["LSP servers:"]
        for s in statuses[:16]:
            rows.append(f"  {show(s.label, 80)}  {show(s.state, 20)}  restarts {s.restarts}/{s.max_restarts}  "
                        f"{show(' '.join(s.extensions[:8]), 120) or '(no files)'}")
        return "\n".join(rows)
    st = next((s for s in statuses if name in (show(s.label, 120), show(s.name, 120))), None)
    if st is None:
        return f"Unknown LSP server: {name}"
    lines = [f"{show(st.label, 80)}  ({show(st.state, 20)}, restarts {st.restarts}/{st.max_restarts})",
             f"  plugin: {show(st.plugin_id, 120)}", f"  command: {show(st.command, 200)}",
             f"  files: {show(' '.join(st.extensions[:8]), 120) or '(none)'}"]
    if st.pid:
        lines.append(f"  pid: {int(st.pid)}")
    if st.last_error:
        lines.append(f"  last error: {show(st.last_error, 300)}")
    if st.stderr_tail:
        lines += ["  stderr (last lines):", *(f"    {show(line, 300)}" for line in st.stderr_tail[-10:])]
    return "\n".join(lines)


def _lsp(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/lsp [server]: list plugin LSP servers (state, restarts, files). Read-only, cached status only."""
    from rich.text import Text

    console.print(Text(_lsp_command_text(getattr(session, "lsp_manager", None), arg)))
    return CommandResult()


def _skills(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/skills: list the skills the agent can reach (name + description).

    REPL surface (the TUI opens a popup instead — see ZiroTUI.action_open_skills).
    Reads the on-disk skills library directly, so it is honest regardless of whether
    the vector index has been built. No graph/model call."""
    from rich.markup import escape

    from ziro.core.skills_catalog import list_skills, skill_source_tag
    from ziro.plugins.text import printable_ascii

    # A scoped subagent persona limits which skills it can see; the top-level agent
    # is unscoped (sees the whole library). profile.skills is empty for top-level.
    scope = set(getattr(session.profile, "skills", []) or []) or None
    skills = list_skills(scope=scope)
    if not skills:
        console.print("[dim]No skills found (skills/<name>/SKILL.md).[/dim]")
        return CommandResult()
    console.print(f"[bold]Skills ({len(skills)}):[/bold]")
    for sk in skills:
        label = sk.name if sk.skill_id == sk.name else f"{sk.name} ({sk.skill_id})"
        console.print(f"  [cyan]{label}[/cyan]  [dim]· {skill_source_tag(sk)}[/dim]")
        if sk.description:
            desc = sk.description if len(sk.description) <= 100 else sk.description[:97] + "…"
            console.print(f"    [dim]{escape(printable_ascii(desc))}[/dim]")
    return CommandResult()


MEMORY_UNAVAILABLE = "memory provider unavailable"
MEMORY_DISABLED = "memory is disabled for this agent"
MEMORY_USAGE = "/memory [search <q>|show <id>|forget <id>|path]"


def _memory_path_text(provider: object, workspace: Path) -> str:
    """``/memory path``: where the default provider keeps its files, or the
    literal ``host provider`` when a host backend serves memory."""
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    if isinstance(provider, ZiroMemoryProvider):
        from ziro.core.paths import memory_layers

        return str(memory_layers(workspace)[0])
    return "host provider"


async def memory_command_text(
    arg: str,
    provider: "MemoryProvider",
    scopes: "list[Scope]",
    workspace: Path,
    *,
    budget_tokens: int,
) -> str:
    """Pure async text for ``/memory`` over a memory provider (C3).

    Bare lists the resolved scopes grouped by kind (each entry with its
    origin), ``search <q>`` searches, ``show <id>`` reads one note, ``forget
    <id>`` deletes one (a bare name means ``project:<name>``), ``path`` shows
    the default provider's directory. No console/session dependency so it is
    directly unit-testable."""
    from ziro.core.aio import call
    from ziro.memory.provider import split_id
    from ziro.memory.tools import PROVIDER_TIMEOUT_S, forget_text, read_text, search_text

    arg = arg.strip()
    if arg.startswith("search "):
        return await search_text(
            provider, scopes, arg[len("search ") :].strip(), scope="all", k=10
        )
    if arg.startswith("show "):
        return await read_text(provider, scopes, arg[len("show ") :].strip())
    if arg.startswith("forget "):
        qid = arg[len("forget ") :].strip()
        if split_id(qid) is None and ":" not in qid:
            qid = f"project:{qid}"  # a bare name is a project fact name
        return await forget_text(provider, scopes, qid)
    if arg == "path":
        return _memory_path_text(provider, workspace)
    if arg:
        return f"Usage: {MEMORY_USAGE}"
    index: "MemoryIndex" = await asyncio.wait_for(
        call(provider.index, scopes, budget_tokens), PROVIDER_TIMEOUT_S
    )

    async def _row(entry: "MemoryEntry") -> "tuple[MemoryEntry, MemoryItem | None]":
        item: "MemoryItem | None" = await asyncio.wait_for(
            call(provider.get, entry.scope, entry.id), PROVIDER_TIMEOUT_S
        )
        return entry, item

    items = await asyncio.gather(*(_row(entry) for entry in index.entries))
    groups: dict[str, list[str]] = {}
    for entry, item in items:
        if item is None:  # removed between the index and the read
            continue
        groups.setdefault(entry.scope.kind, []).append(
            f"- {entry.id}: {entry.title}  ({item.origin})"
        )
    lines: list[str] = []
    for kind in ("agent", "user", "project"):
        rows = groups.get(kind)
        if rows:
            lines.append(f"[{kind}]")
            lines.extend(rows)
    return "\n".join(lines) if lines else "No memory yet."


def _run_memory(
    coro_fn: "Callable[[], Awaitable[str]]",
    *,
    loop: "asyncio.AbstractEventLoop | None" = None,
    timeout: float = 6.0,
) -> str:
    """Run one ``/memory`` subcommand under a hard timeout.

    With a live graph loop (TUI) the coroutine is scheduled onto it and awaited
    with a timeout, cancelling on expiry; without one (REPL off-loop, scripts)
    it runs on its own loop. Any failure or timeout logs and returns
    ``MEMORY_UNAVAILABLE``: ``/memory`` must never crash or block its surface."""
    from loguru import logger

    try:
        if loop is None:
            return asyncio.run(asyncio.wait_for(coro_fn(), timeout))
        future: "Future[str]" = asyncio.run_coroutine_threadsafe(
            cast("Coroutine[object, object, str]", coro_fn()), loop
        )
    except Exception as exc:  # noqa: BLE001 - a memory view never fails the UI
        logger.warning("memory command failed: {}", exc)
        return MEMORY_UNAVAILABLE
    try:
        return future.result(timeout)
    except Exception as exc:  # noqa: BLE001 - includes the timeout itself
        future.cancel()
        logger.warning("memory command failed: {}", exc)
        return MEMORY_UNAVAILABLE


def _memory_inputs(
    session: ChatSession,
) -> "tuple[MemoryProvider, list[Scope], Path, int] | None":
    """(provider, scopes, workspace, index budget) for one ``/memory`` call,
    resolved exactly like the memory tools resolve them; ``None`` when the
    agent has memory disabled. Blocking (config load): call it off the loop."""
    from ziro.core.paths import resolve_workspace_root
    from ziro.memory.scopes import resolve_scopes
    from ziro.memory.ziro_provider import memory_provider_for

    profile = session.profile
    cfg = profile.load_memory_config()
    if not cfg.enabled:
        return None
    provider = memory_provider_for(profile, session.store)
    scopes = resolve_scopes(session.config, profile, cfg)
    configurable = session.config.get("configurable") or {}
    workspace_value = configurable.get("workspace")
    workspace = (
        Path(workspace_value)
        if isinstance(workspace_value, str) and workspace_value
        else resolve_workspace_root()
    )
    return provider, scopes, workspace, cfg.max_index_tokens


async def memory_view(session: ChatSession, arg: str) -> str:
    """The ``/memory`` text for ``session``: inputs are resolved off the loop,
    then the subcommand runs (a disabled memory short-circuits to a notice)."""
    from ziro.core.aio import call

    inputs = await call(_memory_inputs, session)
    if inputs is None:
        return MEMORY_DISABLED
    provider, scopes, workspace, budget = inputs
    return await memory_command_text(arg, provider, scopes, workspace, budget_tokens=budget)


def _memory(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/memory: show, search or forget memory (or show the path).

    Talks to the session's memory provider (the host one or the default),
    never to the graph: no model call. Every subcommand is queued on
    ``session.pending_coro`` when this thread already runs an event loop (the
    REPL dispatch loop awaits it there), and runs under the same 6 s budget as
    the TUI otherwise."""
    from loguru import logger

    arg = arg.strip()

    async def _show() -> None:
        try:
            text = await asyncio.wait_for(memory_view(session, arg), 6.0)
        except Exception as exc:  # noqa: BLE001 - provider down: say so, no crash
            logger.warning("memory command failed: {}", exc)
            text = MEMORY_UNAVAILABLE
        console.print(text)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        console.print(_run_memory(lambda: memory_view(session, arg)))
    else:
        session.pending_coro = _show()
    return CommandResult()


def _scratch_command_text(arg: str, thread_id: str, workspace: Path) -> str:
    """Pure text helper for ``/scratch``: list the current thread's scratch
    files w/ sizes (bare), ``clear`` (wipe it), or ``path`` (its real
    directory). No console/session dependency so it is directly
    unit-testable, mirroring ``memory_command_text``."""
    from ziro.fs.scratch import (
        clear_thread_scratch,
        resolve_scratch_path,  # noqa: F401 (kept for symmetry / future use)
        scratch_size_bytes,
    )
    from ziro.core.paths import resolve_scratch_dir

    arg = arg.strip()
    base = resolve_scratch_dir(thread_id, workspace)
    if arg == "path":
        return str(base)
    if arg == "clear":
        n = clear_thread_scratch(thread_id, workspace)
        return f"Scratch cleared ({n} bytes)."
    if not base.is_dir():
        return "Scratch is empty."
    lines = []
    for f in sorted(base.rglob("*")):
        if f.is_file():
            lines.append(f"  {f.relative_to(base).as_posix()}  ({f.stat().st_size} bytes)")
    total = scratch_size_bytes(thread_id, workspace)
    if not lines:
        return "Scratch is empty."
    return f"Scratch ({total} bytes):\n" + "\n".join(lines)


def _scratch(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/scratch: list the current thread's tmp:// scratch files / clear them /
    show the real path. Reads/mutates the on-disk scratch dir directly (no
    graph/model call), mirroring ``/memory``."""
    from ziro.core.paths import resolve_workspace_root

    ws = resolve_workspace_root()
    console.print(_scratch_command_text(arg, session.thread_id, ws))
    return CommandResult()


def _tasks_command_text(thread_id: str) -> str:
    """Pure text helper for ``/tasks``: the current thread's background shells
    (``run_shell(background=True)``) + background subagents
    (``spawn_subagent(background=True)``), so anyone
    can see what is running. No console/session dependency (unit-testable)."""
    from ziro.subagents.orchestrator import list_background_subagents
    from ziro.tools.shell import list_background_shells

    shells = list_background_shells(thread_id)
    subs = list_background_subagents(thread_id)
    if not shells and not subs:
        return "No background tasks running."
    lines: list[str] = []
    if shells:
        lines.append("Background shells:")
        for s in shells:
            state = "running" if s["running"] else "finished"
            cmd = (s["command"] or "")[:60]
            lines.append(f"  {s['handle']}  [{state}]  pid={s['pid']}  {cmd}")
    if subs:
        lines.append("Background subagents:")
        for s in subs:
            lines.append(f"  {s['handle']}  [{s['status']}]  {s['run_id']}")
    return "\n".join(lines)


async def print_usage(thread_id: str, arg: str, console: Console) -> None:
    from ziro_cli.usage_report import (
        USAGE_LINE, UsageReadError, parse_period, read_usage, render_usage, supports_blocks,
    )

    period = parse_period(arg)
    if period is None:
        console.print(USAGE_LINE, markup=False)
        return
    try:
        report = await asyncio.to_thread(read_usage, period, thread_id=thread_id)
    except UsageReadError as exc:
        console.print(f"Usage cannot be read: {exc}.", markup=False)
        return
    console.print(render_usage(report, width=console.width, blocks=supports_blocks(console.encoding)))


def _usage(session: ChatSession, arg: str, console: Console) -> CommandResult:
    session.pending_coro = print_usage(session.thread_id, arg, console)
    return CommandResult()


def _tasks(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/tasks: list the current thread's running background tasks (bg shells +
    bg subagents). Read-only; no graph/model call."""
    # markup=False: the ``[running]``/``[finished]`` state brackets are literal
    # text, not Rich markup — without this they render as empty.
    console.print(_tasks_command_text(session.thread_id), markup=False)
    return CommandResult()


def _reload_skills(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/reload-skills: rebuild the skills keyword index across the F39 layer roots
    (project → global → bundled) and report the counts. ``search_skills`` already
    picks up an added/edited/removed skill on its next call (the index is keyed by
    the library's fingerprint); this forces the rebuild now.

    Queues the work on ``session.pending_coro`` (drained by both the REPL loop and
    the TUI's ``_run_registry_command``): the build runs off the loop thread via
    ``asyncio.to_thread`` while the summary prints back on the loop thread."""
    async def _do() -> None:
        console.print("[dim]reindexing skills...[/dim]")
        from ziro.skills.loader import reindex_skills

        try:
            res = await asyncio.to_thread(reindex_skills, force=True)
        except Exception as exc:  # noqa: BLE001 — a reindex must never wedge the loop
            console.print(f"[red]skill reindex failed:[/red] {exc}")
            return
        if res.get("status") == "rebuilt":
            console.print(
                f"[green]OK - {res.get('skills', 0)} skills across "
                f"{res.get('roots', 0)} root(s).[/green]"
            )
        else:
            console.print("[dim]skills unchanged - index already current.[/dim]")

    session.pending_coro = _do()
    return CommandResult()


def _plugin_hotload_coro(session: ChatSession, console: Console):
    """The live hot-load queued on ``session.pending_coro`` after a plugins mutation
    (the command already printed its ack synchronously): reindex skills (so plugin
    skills become searchable) and reconcile the live ``McpManager`` (connect
    newly-enabled/trusted plugin MCP servers, disconnect vanished ones). Agents +
    prompt-macros surface via the reloaded registry; a ``/reload-plugins`` refreshes
    the command list if a new macro must appear now."""
    async def _do() -> None:
        try:
            from ziro.skills.loader import reindex_skills

            await asyncio.to_thread(reindex_skills, force=True)
        except Exception:  # noqa: BLE001 — a reindex must never wedge the loop
            pass
        mgr = getattr(session, "mcp_manager", None)
        prof = getattr(session, "profile", None)
        if mgr is not None and prof is not None:
            from ziro.plugins.discovery import (
                effective_active_ids,
                merge_plugin_mcp_servers,
            )

            headless = not getattr(session, "interactive", True)
            # plugin-config: thread the policy gate through — reused via
            # `_session_gate` (reads `session.plugin_gate` for the REPL's
            # ChatSession, else `session.runner.plugin_gate` for the TUI's
            # TurnRunner) so a gate-denied plugin's MCP servers are never
            # re-added by a hot-load reconcile from either surface.
            from ziro_cli.commands.prompt_macros import _session_gate

            active = effective_active_ids(
                getattr(session, "thread_id", None), gate=_session_gate(session))
            from ziro.tools.mcp_catalog import resolve_agent_mcp

            merged = merge_plugin_mcp_servers(
                resolve_agent_mcp(prof), headless=headless, active_ids=active)
            try:
                added, removed = await mgr.sync_servers(merged)
                if added or removed:
                    console.print(
                        f"[dim]MCP: +{len(added)} / -{len(removed)} server(s).[/dim]")
            except Exception as exc:  # noqa: BLE001
                console.print(f"[dim]MCP hot-load skipped: {_safe(exc)}[/dim]")
        # PR 8: a newly trusted/enabled plugin's language servers and lsp:* tools (nothing starts
        # until a file of its extension is used and the trust gate passes); a disabled, untrusted or
        # removed one stops and its tools go.
        resync_lsp = getattr(session, "_resync_plugin_lsp", None)
        if callable(resync_lsp):
            try:
                resync_lsp()
            except Exception:  # noqa: BLE001
                from loguru import logger

                logger.opt(exception=True).debug("LSP resync skipped")
        # F36: re-surface plugins' prompt-macro commands into the live command
        # registry (the REPL holds it on the session; the TUI refreshes its own).
        registry = getattr(session, "commands", None)
        if registry is not None:
            try:
                from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands

                register_plugin_prompt_commands(registry)
            except Exception:  # noqa: BLE001
                pass

    return _do()


def _safe(value: object) -> str:
    """A third-party string (plugin id, manifest text, marketplace field) made safe for
    ``console.print``: control chars dropped, non-ASCII escaped, markup neutralised."""
    return escape(printable_ascii(str(value)))


def _render_plugin_list(console: Console) -> None:
    from ziro.plugins import discovery

    from ziro.plugins import installer

    plugins = discovery.get_registry().plugins()
    if not plugins:
        console.print(
            "[dim]No plugins found (<project>/.ziro/plugins, ~/.ziro/plugins, "
            "or ~/.claude/plugins). /plugins install <git-url|path> to add one.[/dim]"
        )
        return
    n_enabled = sum(1 for p in plugins if p.enabled)
    console.print(f"[bold]Plugins ({len(plugins)}, {n_enabled} enabled):[/bold]")
    ledger = installer.list_installed()
    known = {p.id: p for p in plugins}
    for p in plugins:
        counts: dict[str, int] = {}
        grants: set[str] = set()
        for comp in p.components:
            counts[comp.kind] = counts.get(comp.kind, 0) + 1
            grants.update(g.kind for g in comp.grants)
        comp_str = " ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "-"
        state = "on " if p.enabled else "off"
        ver = f" v{_safe(p.version)}" if p.version else ""
        line = f"  [dim]{state}[/dim] [cyan]{_safe(p.id)}[/cyan]{ver}  [dim]{comp_str}[/dim]"
        if grants:
            line += f"  [yellow]! {', '.join(sorted(grants))}[/yellow]"
        if (ledger.get(p.id) or {}).get("pending_trust"):
            line += "  [yellow]update pending trust[/yellow]"
        if discovery.plugin_needs_consent(p.id):
            # the tree holds content its consent never covered: the plugin needs
            # a new consent (like PR 5's pending trust)
            line += "  [yellow]pending consent[/yellow]"
        console.print(line)
        # a plugin whose dependency is missing stays off: say why, and how to fix it
        for note in discovery.dependency_status_lines(p, known):
            console.print(f"    [yellow]! {_safe(note)}[/yellow]")
    console.print(
        "[dim]/plugins install <src> · info|enable|disable|config|update|retrust|remove <id> · reload[/dim]"
    )


def _unattended(session: ChatSession) -> bool:
    """Whether nobody can answer a prompt: a consent is never recorded there."""
    headless = getattr(session, "_plugins_headless", None)
    return not getattr(session, "interactive", True) or (callable(headless) and bool(headless()))


def _stage_outcome(
    session: ChatSession, staged: "StagedInstall | InstallResult", console: Console, *, arg: str,
    ref: str | None, verb: str,
) -> None:
    """Show what a staging call returned: the consent manifest of a staged install (it
    waits for /plugins confirm), the ask-first prompt of a command source, or why it
    stopped. ``arg`` is the install argument, or ``update <id>`` for an update."""
    from ziro.plugins import fetchers, installer
    from ziro.plugins.consent import render_consent_manifest

    if isinstance(staged, installer.InstallResult):
        for note in staged.notes:
            console.print(f"[dim]note: {_safe(note)}[/dim]")
        if staged.status == "needs_approval":
            if _unattended(session):
                console.print(f"[red]{_safe(fetchers.COMMAND_REFUSED)}[/red]")
                return
            session.pending_plugin_command = (arg, ref, staged.command or "")
            console.print("[yellow]This plugin source runs a command on this machine:[/yellow]")
            console.print(_safe(staged.command or ""))
            console.print("[dim]/plugins confirm to run it · /plugins cancel[/dim]")
        elif staged.status == "unchanged":
            console.print(f"[dim]unchanged: {_safe(staged.plugin_id)} ({_safe(staged.message)})[/dim]")
        elif staged.status == "refused":
            console.print(f"[red]{_safe(staged.message)}[/red]")
        else:
            console.print(f"[red]{verb} failed:[/red] {_safe(staged.message)}")
        return
    for note in staged.notes:
        console.print(f"[dim]note: {_safe(note)}[/dim]")
    console.print(escape(render_consent_manifest(staged.manifest)))
    session.pending_plugin_install = staged
    if staged.manifest.has_dangerous:
        console.print(
            "[yellow]This plugin requests trust-gated grants.[/yellow] "
            "[dim]/plugins confirm to trust & install · confirm safe to install with "
            "those parts inert · /plugins cancel[/dim]"
        )
    else:
        console.print("[dim]/plugins confirm to install · /plugins cancel[/dim]")


def _stage_in_thread(
    session: ChatSession, console: Console, fetch: "Callable[[], StagedInstall | InstallResult]", *,
    arg: str, ref: str | None, verb: str,
) -> None:
    """Run a staging call (a clone, a download or a command: seconds to minutes) in a worker
    thread behind ``session.pending_coro``, so the TUI's UI thread is never blocked, then show
    its outcome from the loop thread."""
    import asyncio

    async def _do() -> None:
        try:
            staged = await asyncio.to_thread(fetch)
        except Exception as exc:  # noqa: BLE001 - a failed fetch is a message, never a crash
            console.print(f"[red]{verb} failed:[/red] {_safe(exc)}")
            return
        _stage_outcome(session, staged, console, arg=arg, ref=ref, verb=verb)

    _queue_coro(session, _do())


def _plugins_install(session: ChatSession, rest: str, console: Console) -> CommandResult:
    """Stage a fetch + show the consent manifest; the actual install waits for
    /plugins confirm|cancel (surface-agnostic — no blocking prompt)."""
    from ziro.plugins import installer

    if not rest:
        console.print("[yellow]Usage: /plugins install <git-url|path|plugin@market> [ref][/yellow]")
        return CommandResult()
    raw_source, _, raw_ref = rest.partition(" ")
    source: str = raw_source.strip()
    ref: str | None = raw_ref.strip() or None
    # F35: a `<marketplace>:<plugin>` spec resolves through a registered marketplace
    # (the policy is checked before any fetch and the ledger links the install to
    # its marketplace); anything else (git url, path) is used as-is.
    from ziro.plugins.fetchers import redact

    console.print(f"[dim]fetching {_safe(redact(source))}...[/dim]")
    session.pending_plugin_command = None
    _discard_pending_install(session, console)
    _stage_in_thread(
        session, console, lambda: installer.stage_from_arg(source, ref=ref, approve_command=None),
        arg=source, ref=ref, verb="install")
    return CommandResult()


def _commit_in_thread(
    session: ChatSession, console: Console, work: "Callable[[], InstallResult]", *, verb: str,
    restore: "Callable[[], None] | None" = None,
) -> None:
    """Run the commit (the tree copy, the Node install) in a worker thread behind
    ``session.pending_coro``, so the TUI's UI thread is never blocked by it.

    The commit is the heavy half of an install: it copies the tree and runs the package
    manager (``npm ci`` can take 60 s). The result is printed back on the loop thread, and
    the follow-up the commit queued (the hot-load, the config prompt) is awaited here
    instead of on the next typed line. ``restore`` puts the staged install back when
    the commit failed, so the user can retry."""
    import asyncio

    async def _do() -> None:
        try:
            res = await asyncio.to_thread(work)
        except Exception as exc:  # noqa: BLE001 - a failed commit is a message, never a crash
            console.print(f"[red]{verb} failed:[/red] {_safe(exc)}")
            if restore is not None:
                try:
                    restore()
                except Exception:  # noqa: BLE001 - the retry is a courtesy, never a crash
                    pass
            return
        _print_install_result(session, res, console)
        await _drain_queued(session, console)
        if res.status in ("installed", "safe_only"):
            await _stage_next_dependency(session, res.plugin_id, console)

    _queue_coro(session, _do())


async def _drain_queued(session: ChatSession, console: Console) -> None:
    """Await the coroutine a step queued (the hot-load, the config prompt).

    The caller is already inside the queued coroutine, so the follow-up would otherwise
    wait for the next typed line (or never run at all in the TUI)."""
    queued = getattr(session, "pending_coro", None)
    if queued is None:
        return
    session.pending_coro = None
    try:
        await queued
    except Exception as exc:  # noqa: BLE001 - a follow-up never fails the install
        console.print(f"[dim]post-install step failed: {_safe(exc)}[/dim]")


def _plugins_confirm(session: ChatSession, rest: str, console: Console) -> CommandResult:
    from ziro.plugins import installer

    decision = "safe_only" if rest.strip().lower() in ("safe", "safe-only", "safeonly") else "install"
    command = getattr(session, "pending_plugin_command", None)
    if command is not None:
        # the human saw this exact text; only it is approved (a changed command is asked again)
        arg, ref, text = command
        session.pending_plugin_command = None
        if decision == "safe_only":
            # a command source has no safe-only form: running it would execute the code the user declined
            console.print("[yellow]A command source has no safe-only form; nothing was run. "
                          "Use /plugins confirm to run it.[/yellow]")
            return CommandResult()
        console.print("[dim]running the approved command...[/dim]")
        approve = lambda t: t == text  # noqa: E731

        def _run() -> "StagedInstall | InstallResult":
            if arg.startswith("update "):
                return installer.stage_update(arg[len("update "):], approve_command=approve)
            return installer.stage_from_arg(arg, ref=ref, approve_command=approve)

        _stage_in_thread(session, console, _run, arg=arg, ref=ref, verb="install")
        return CommandResult()
    staged = getattr(session, "pending_plugin_install", None)
    if staged is None:
        pending = getattr(session, "pending_plugin_retrust", None)
        if pending is not None:
            retrust_id, shown = pending
            session.pending_plugin_retrust = None
            # the re-consent re-runs the Node install: it is a worker-thread job too; it trusts only
            # the tree whose grants were shown (a newer version refuses and asks again)
            _commit_in_thread(
                session, console,
                lambda: installer.retrust(
                    retrust_id, consent=lambda m: decision,  # type: ignore[arg-type,return-value]
                    expected_hash=shown),
                verb="retrust",
                restore=lambda: setattr(session, "pending_plugin_retrust", pending))
            return CommandResult()
        console.print("[dim]Nothing staged. /plugins install <src> first.[/dim]")
        return CommandResult()
    session.pending_plugin_install = None
    _commit_in_thread(
        session, console, lambda: installer.commit(staged, decision),  # type: ignore[arg-type]
        verb="install",
        restore=lambda: setattr(session, "pending_plugin_install", staged))
    return CommandResult()


def _print_install_result(session: ChatSession, res: "InstallResult", console: Console) -> None:
    for note in res.notes:
        console.print(f"[dim]note: {_safe(note)}[/dim]")
    if res.status in ("installed", "safe_only"):
        tail = " (dangerous parts inert)" if res.status == "safe_only" else ""
        console.print(f"[green]installed[/green] {_safe(res.plugin_id)}{tail}.")
        # The REPL prompt is queued BEFORE the hot-load, so the reindex and the MCP
        # reconcile see the values the user just typed.
        _after_enable_config(session, res.plugin_id, console)
        _queue_coro(session, _plugin_hotload_coro(session, console))
    else:
        console.print(f"[red]{res.status}:[/red] {_safe(res.message)}")


async def _stage_next_dependency(session: ChatSession, plugin_id: str, console: Console) -> None:
    """Stage the next dependency of the plugin that was just installed (one consent each).

    The lookup can reach the network (``git ls-remote`` for a version range), so it runs
    in a worker thread; the manifest is printed back on the loop thread."""
    import asyncio

    from ziro.plugins import installer
    from ziro.plugins.consent import render_consent_manifest

    try:
        nxt, notes = await asyncio.to_thread(installer.next_dependency_stage, plugin_id)
    except Exception as exc:  # noqa: BLE001 - a dependency lookup never breaks the install
        console.print(f"[dim]dependencies not checked: {_safe(exc)}[/dim]")
        return
    for note in notes:
        console.print(f"[dim]note: {_safe(note)}[/dim]")
    if nxt is None:
        return
    console.print(escape(render_consent_manifest(nxt.manifest)))
    session.pending_plugin_install = nxt
    console.print(
        f"[dim]Dependency of {_safe(plugin_id)}: /plugins confirm to install · /plugins cancel[/dim]")


def _plugins_cancel(session: ChatSession, console: Console) -> CommandResult:
    from ziro.plugins import installer

    had_command = getattr(session, "pending_plugin_command", None) is not None
    had_retrust = getattr(session, "pending_plugin_retrust", None) is not None
    session.pending_plugin_command = None
    session.pending_plugin_retrust = None
    staged = getattr(session, "pending_plugin_install", None)
    if staged is None:
        console.print("[dim]cancelled.[/dim]" if had_command or had_retrust else "[dim]Nothing staged.[/dim]")
        return CommandResult()
    installer.commit(staged, "cancel")  # type: ignore[arg-type]
    session.pending_plugin_install = None
    console.print("[dim]install cancelled.[/dim]")
    return CommandResult()


def _discard_pending_install(session: ChatSession, console: Console) -> None:
    """A new staging wipes the shared staging dir, so the one waiting for a ``confirm`` is
    cancelled first (its tree removed cleanly) and the user is told it is gone."""
    from ziro.plugins import installer

    staged = getattr(session, "pending_plugin_install", None)
    if staged is None:
        return
    try:
        installer.commit(staged, "cancel")  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - the new staging still goes ahead
        pass
    session.pending_plugin_install = None
    console.print(f"[dim]discarded the staged install of {_safe(staged.plugin_id)}.[/dim]")


def _plugins_update(session: ChatSession, rest: str, console: Console) -> CommandResult:
    """Re-fetch an installed plugin from its recorded source; re-consent on any
    change (stages, then waits for /plugins confirm). The plugin's marketplace is
    refreshed first (policy checked), so the update sees what it lists now.

    Both fetches are network clones, so they run in a worker thread behind
    ``session.pending_coro`` (as the hot-load does), never on the UI thread."""
    from ziro.plugins import installer
    from ziro_cli.cli.plugin import _refresh_marketplace

    pid = installer.normalize_plugin_id(rest)
    if not isinstance(installer.list_installed().get(pid), dict):
        console.print(f"[yellow]Not installed: {_safe(rest)}[/yellow]")
        return CommandResult()
    console.print(f"[dim]re-fetching {_safe(pid)}...[/dim]")
    session.pending_plugin_command = None
    _discard_pending_install(session, console)

    def _fetch() -> "StagedInstall | InstallResult":
        _refresh_marketplace(pid)
        return installer.stage_update(pid, approve_command=None)

    _stage_in_thread(session, console, _fetch, arg=f"update {pid}", ref=None, verb="update")
    return CommandResult()


def _plugins_retrust(session: ChatSession, rest: str, console: Console) -> CommandResult:
    """Answer an ``update pending trust``: show the consent manifest of the INSTALLED tree,
    then /plugins confirm [safe] records it (no refetch)."""
    from ziro.plugins import installer

    from ziro.plugins.consent import render_consent_manifest

    pid = installer.normalize_plugin_id(rest)
    if not rest:
        console.print("[yellow]Usage: /plugins retrust <id>[/yellow]")
        return CommandResult()
    if _unattended(session):
        console.print("[yellow]Trust cannot be recorded in an unattended session.[/yellow]")
        return CommandResult()
    res = installer.retrust(pid, consent=lambda m: "cancel")  # a dry run: shows, records nothing
    if res.manifest is None:
        console.print(f"[red]{res.status}:[/red] {_safe(res.message)}")
        return CommandResult()
    console.print(escape(render_consent_manifest(res.manifest)))
    session.pending_plugin_retrust = (pid, res.content_hash)
    console.print("[dim]/plugins confirm to trust & install · confirm safe to keep the "
                  "dangerous parts inert · /plugins cancel[/dim]")
    return CommandResult()


def _plugins_remove(session: ChatSession, rest: str, console: Console) -> CommandResult:
    from ziro.plugins import installer

    if not rest:
        console.print("[yellow]Usage: /plugins remove <id>[/yellow]")
        return CommandResult()
    rest = installer.normalize_plugin_id(rest)
    if installer.remove(rest):
        console.print(f"[green]removed[/green] {_safe(rest)}.")
        session.pending_coro = _plugin_hotload_coro(session, console)
    else:
        console.print(f"[yellow]Not installed: {_safe(rest)}[/yellow]")
    return CommandResult()


def _plugins_info(session: ChatSession, rest: str, console: Console) -> CommandResult:
    from ziro.core import trust
    from ziro.plugins import discovery
    import dataclasses

    from rich.markup import escape

    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest

    if not rest:
        console.print("[yellow]Usage: /plugins info <id>[/yellow]")
        return CommandResult()
    from ziro.plugins.installer import normalize_plugin_id

    rest = normalize_plugin_id(rest)
    plugin = next((p for p in discovery.get_registry().plugins() if p.id == rest), None)
    if plugin is None:
        console.print(f"[yellow]No such plugin: {_safe(rest)}[/yellow]")
        return CommandResult()
    _note_theme_problems()
    m = build_consent_manifest(plugin)
    m = dataclasses.replace(m, notes=[*m.notes, *discovery.plugin_runtime_notes(plugin)])
    console.print(escape(render_consent_manifest(m)))
    from ziro.plugins.user_config import blocked_components
    from ziro_cli.cli.plugin import describe_options_lines

    options = describe_options_lines(plugin)
    if options:
        console.print("[bold]Config:[/bold]")
        for line in options:
            console.print(f"  {escape(printable_ascii(line))}")
    for line in blocked_components(plugin):
        console.print(f"[dim]{escape(printable_ascii(line))}[/dim]")
    from ziro.plugins.invocables import component_detail_lines

    for line in component_detail_lines(plugin):
        console.print(f"[dim]{_safe(line)}[/dim]")
    base = discovery._plugin_dir(plugin)
    if base is not None and plugin.components:
        trusted = trust.is_plugin_trusted(plugin.id, base, plugin.trust_entry)
        if any(g.kind in {"shell_exec", "process_spawn", "permission_widen"}
               for c in plugin.components for g in c.grants):
            console.print(
                f"[dim]trust: {'trusted' if trusted else 'UNTRUSTED (dangerous parts inert)'}[/dim]")
    from ziro.plugins.extras import extras_lines
    from ziro_cli.commands.prompt_macros import _session_gate

    # the session's own thread, policy gate and headless flag: the block says
    # "active" only for what THIS session would run
    for line in extras_lines(
        plugin, headless=_unattended(session),
        thread_id=getattr(session, "thread_id", None), gate=_session_gate(session),
    ):
        console.print(_safe(line))
    _print_active_persona(session, plugin, console)
    return CommandResult()


def _note_theme_problems() -> None:
    """Run the theme pass so its notes land in ``Plugin.import_errors`` before the
    notes are listed. Never raises: an advisory pass must not break the view."""
    try:
        from ziro_cli.tui.cc_theme import plugin_palettes

        plugin_palettes()
    except Exception:  # noqa: BLE001
        pass


def _print_active_persona(session: ChatSession, plugin: "Plugin", console: Console) -> None:
    """Name the plugin that owns the ACTIVE PERSONA (S1), so the user can see whose
    voice the agent speaks with. Never raises."""
    from ziro.plugins import discovery

    try:
        from ziro_cli.commands.prompt_macros import _session_gate

        active = discovery.active_persona_plugin_id({
            "thread_id": getattr(session, "thread_id", None),
            "plugin_gate": _session_gate(session),
            "plugins_headless": False,
        })
    except Exception:  # noqa: BLE001 - an advisory line must never break the view
        return
    if not active:
        return
    if active == plugin.id:
        console.print(
            f"[dim]persona: active ({_safe(active)} sets the persona while it is on)[/dim]")
    else:
        console.print(f"[dim]active persona: {_safe(active)}[/dim]")


def _config_plugin(rest: str, console: Console):
    """The registry plugin named by ``rest``, or None after saying why (unknown id, no options)."""
    from ziro.plugins import discovery

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == rest), None)
    if plugin is None:
        console.print(f"[yellow]No such plugin: {_safe(rest)}[/yellow]")
    elif not plugin.user_config_schema:
        console.print(f"[dim]{_safe(plugin.id)} declares no options.[/dim]")
    else:
        return plugin
    return None


def _queue_coro(session: ChatSession, coro: "Awaitable[None]") -> None:
    """Queue an awaitable AFTER the one already queued (the REPL awaits them in order).

    A queued coroutine never raises: the REPL's turn loop only catches
    ``ValueError``, so anything else would end the session with a traceback."""
    pending = session.pending_coro
    if pending is None:
        session.pending_coro = coro
        return
    steps = (pending, coro)

    async def _both() -> None:
        try:
            for step in steps:
                try:
                    await step
                except Exception as exc:  # noqa: BLE001 - a queued step must not end the session
                    from loguru import logger

                    logger.debug("queued coroutine failed: {}", exc)
        finally:
            # closing the outer coroutine (a test skips the hot-load) must not leave
            # the inner ones "never awaited"
            for step in steps:
                close = getattr(step, "close", None)
                if callable(close):
                    close()

    session.pending_coro = _both()


def _repl_prompt_config(session: ChatSession, plugin, console: Console) -> "Awaitable[None] | None":
    """Queue the REPL prompt for the plugin's options; return the coroutine that runs it.

    The answers come from the REPL's ONE reader (``session.repl_input``): a second
    reader on the same stdin races the chat reader, so the typed answer is sent to
    the model as a chat message and the option stays unset. The prompt runs in a
    worker thread (the event loop must stay free so the reader can fetch the next
    answer), never on the graph thread. A secret is read with echo off.

    Returns ``None`` when nothing is prompted: no reader (not the REPL) or no TTY
    (headless never prompts) - the hint then says how to configure the plugin."""
    import sys

    repl_input = getattr(session, "repl_input", None)
    if repl_input is None or not sys.stdin.isatty():
        console.print(_safe(
            f'{plugin.id} needs configuration: run "ziro plugin config {plugin.id}" in a terminal.'))
        return None

    async def _prompt() -> None:
        try:
            with repl_input.private_input():
                await asyncio.to_thread(_prompt_on_repl, plugin, console, repl_input)
        except Exception as exc:  # noqa: BLE001 - config is optional; the command succeeded
            console.print(f"[dim]config prompt skipped: {_safe(exc)}[/dim]")

    return _prompt()


def _prompt_on_repl(plugin, console: Console, repl_input) -> None:
    """Ask the plugin's options on the REPL's terminal (the shared CLI helper, so the
    sensitive option goes through the masked read only)."""
    from ziro_cli.cli.plugin import prompt_user_config

    try:
        prompt_user_config(
            plugin,
            ask=lambda prompt: repl_input.ask(prompt),
            ask_secret=lambda prompt: repl_input.ask(prompt, secret=True),
            say=lambda line: console.print(_safe(line)))
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]cancelled[/dim]")


def _plugins_config(session: ChatSession, rest: str, console: Console) -> CommandResult:
    """/plugins config <id> [KEY=VALUE]: prompt (REPL) or defer to the TUI modal; the
    inline form sets one non-sensitive option on either surface."""
    from ziro.plugins import user_config as uc

    plugin_id, _, assign = rest.partition(" ")
    if not plugin_id:
        console.print("[yellow]Usage: /plugins config <id> [KEY=VALUE][/yellow]")
        return CommandResult()
    plugin = _config_plugin(plugin_id, console)
    if plugin is None:
        return CommandResult()
    assign = assign.strip()
    if assign:
        key, eq, value = assign.partition("=")
        opt = plugin.user_config_schema.get(key)
        if not eq:
            console.print("[yellow]Usage: /plugins config <id> KEY=VALUE[/yellow]")  # never echo: may be a secret
            return CommandResult()
        if opt is not None and opt.sensitive:
            console.print(_safe(
                f"sensitive option {key} can only be set from the prompt (run /plugins config {plugin.id})"))
            return CommandResult()
        try:
            uc.set_value(plugin.id, key, value)
        except uc.UserConfigError as exc:
            console.print(_safe(exc))
            return CommandResult()
        console.print(f"[green]set[/green] {_safe(key)}")
    elif isinstance(session, ChatSession):
        prompt = _repl_prompt_config(session, plugin, console)
        if prompt is not None:
            _queue_coro(session, prompt)
    else:
        session.pending_plugin_config = plugin.id  # the TUI opens its modal for this
        return CommandResult()
    _queue_coro(session, _plugin_hotload_coro(session, console))
    return CommandResult()


def _after_enable_config(session: ChatSession, plugin_id: str, console: Console) -> None:
    """After an enable or a confirmed install: ask for the plugin's options when it still
    needs them (REPL prompts; any other session hands off to its modal). Never raises."""
    from ziro.plugins import discovery, user_config as uc

    try:
        plugin = next((p for p in discovery.get_registry().plugins() if p.id == plugin_id), None)
        if plugin is None or not uc.needs_prompt(plugin):
            return
        if isinstance(session, ChatSession):
            prompt = _repl_prompt_config(session, plugin, console)
            if prompt is not None:
                _queue_coro(session, prompt)
        else:
            session.pending_plugin_config = plugin.id
    except Exception as exc:  # noqa: BLE001 - config is optional; enable already succeeded
        console.print(f"[dim]config prompt skipped: {_safe(exc)}[/dim]")


def _plugins_trust(session: ChatSession, rest: str, console: Console, trust_it: bool) -> CommandResult:
    """/plugins trust|untrust <id>: record or revoke trust for a discovered plugin of any
    origin. Trust takes two commands: the first shows every grant and records nothing, the
    repeat (same id, same content) records it. An unattended session never records."""
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == rest), None)
    if plugin is None:
        console.print(f"[yellow]No such plugin: {_safe(rest)}[/yellow]")
        return CommandResult()
    pid = _safe(plugin.id)
    base = discovery._plugin_dir(plugin)
    if base is None:
        console.print(f"[yellow]Plugin {pid} has no directory on disk.[/yellow]")
        return CommandResult()
    if not trust_it:
        trust.revoke_plugin_trust(plugin.id)
        trust.revoke_plugin_persona_consent(plugin.id)  # an untrusted plugin keeps no persona either
        console.print(f"[green]untrusted[/green] {pid}")
    else:
        headless = getattr(session, "_plugins_headless", None)
        if callable(headless) and headless():
            console.print("[yellow]Trust cannot be recorded in an unattended session.[/yellow]")
            return CommandResult()
        cand = discovery.fresh_trust_candidate(plugin.id)  # consent and hash come from one fresh read
        if cand is None:
            session.pending_plugin_trust = None
            console.print(f"[yellow]plugin changed on disk, run trust again: {pid}[/yellow]")
            return CommandResult()
        fresh, base, digest = cand
        staged = getattr(session, "pending_plugin_trust", None)
        if staged != (fresh.id, digest):
            if staged is not None and staged[0] == fresh.id:
                console.print("[yellow]The plugin changed since its grants were shown.[/yellow]")
            console.print(escape(render_consent_manifest(build_consent_manifest(fresh))))
            session.pending_plugin_trust = (fresh.id, digest)
            console.print(f"[dim]Nothing trusted yet. Run /plugins trust {pid} again to trust exactly this.[/dim]")
            return CommandResult()
        session.pending_plugin_trust = None
        unhashed = trust.unhashed_root_content(fresh.id, base)
        if unhashed:
            console.print(escape(f"cannot trust {pid}: {', '.join(unhashed)} at the plugin root holds code "
                                 "the trust hash does not cover"))
            return CommandResult()
        if not trust.record_plugin_trust(fresh.id, base, fresh.trust_entry, expected_hash=digest):
            console.print(f"[yellow]plugin changed on disk, run trust again: {pid}[/yellow]")
            return CommandResult()
        console.print(f"[green]trusted[/green] {pid}")
        if trust._strict_security():
            console.print("[dim]ZIRO_STRICT_SECURITY is set: dangerous parts stay inert.[/dim]")
    if hasattr(session, "pending_coro"):
        session.pending_coro = _plugin_hotload_coro(session, console)
    return CommandResult()


def _plugins_marketplace(session: ChatSession, rest: str, console: Console) -> CommandResult:
    """/plugins marketplace add|list|remove|search — the F35 marketplace registry."""
    from ziro.plugins import marketplace

    op, _, r2 = rest.partition(" ")
    op = op.strip().lower()
    r2 = r2.strip()

    if op == "add":
        name, _, src = r2.partition(" ")
        src, _, ref = src.strip().partition(" ")
        if not name.strip() or not src:
            console.print("[yellow]Usage: /plugins marketplace add <name> <git-url|path> [ref][/yellow]")
            return CommandResult()
        try:
            marketplace.add_marketplace(name.strip(), src, ref.strip() or None)
        except (marketplace.MarketplaceRefused, OSError) as exc:
            console.print(f"[yellow]{_safe(str(exc))}[/yellow]")
            return CommandResult()
        console.print(f"[green]added marketplace[/green] {_safe(name.strip())} -> {_safe(src)}")
        return CommandResult()
    if op == "remove":
        try:
            removed = marketplace.remove_marketplace(r2)
        except OSError as exc:
            console.print(f"[yellow]{_safe(str(exc))}[/yellow]")
            return CommandResult()
        if removed:
            console.print(f"[green]removed marketplace[/green] {_safe(r2)}")
        else:
            console.print(f"[yellow]No such marketplace: {_safe(r2)}[/yellow]")
        return CommandResult()
    if op == "search":
        if not r2:
            console.print("[yellow]Usage: /plugins marketplace search <query>[/yellow]")
            return CommandResult()
        console.print(f"[dim]searching marketplaces for '{_safe(r2)}'...[/dim]")

        async def _search() -> None:
            # the search parses (so fetches) every registered marketplace: off the UI thread
            import asyncio

            try:
                hits = await asyncio.to_thread(marketplace.search, r2)
            except Exception as exc:  # noqa: BLE001 - a failed fetch is a message, never a crash
                console.print(f"[red]search failed:[/red] {_safe(exc)}")
                return
            if not hits:
                console.print("[dim]no matches.[/dim]")
                return
            for h in hits:
                desc = f"  [dim]{_safe(h.description)}[/dim]" if h.description else ""
                console.print(f"  [cyan]{_safe(h.marketplace)}:{_safe(h.name)}[/cyan]{desc}")
            console.print("[dim]/plugins install <marketplace>:<plugin> to install.[/dim]")

        _queue_coro(session, _search())
        return CommandResult()

    if op == "auto-update":
        return _plugins_market_auto_update(r2, console)
    if op in ("accept", "decline"):
        return _plugins_extra_marketplaces(session, console, accept=op == "accept")

    # list (default)
    markets = marketplace.list_marketplaces()
    if not markets:
        console.print(
            "[dim]No marketplaces. /plugins marketplace add <name> <git-url|path>.[/dim]")
        return CommandResult()
    from ziro.plugins.fetchers import redact

    console.print(f"[bold]Marketplaces ({len(markets)}):[/bold]")
    for name, entry in sorted(markets.items()):
        ref = f" @ {_safe(entry.get('ref'))}" if entry.get("ref") else ""
        console.print(f"  [cyan]{_safe(name)}[/cyan]  [dim]{_safe(redact(str(entry.get('source', ''))))}{ref}[/dim]")
    console.print("[dim]/plugins marketplace search <q> · add|remove <name> …[/dim]")
    return CommandResult()


def _plugins_market_auto_update(rest: str, console: Console) -> CommandResult:
    """/plugins marketplace auto-update <name> on|off (the policy is checked)."""
    from ziro.plugins import marketplace

    name, _, state = rest.partition(" ")
    state = state.strip().lower()
    if not name or state not in ("on", "off"):
        console.print("[yellow]Usage: /plugins marketplace auto-update <name> on|off[/yellow]")
        return CommandResult()
    if name not in marketplace.list_marketplaces():
        console.print(f"[yellow]No such marketplace: {_safe(name)}[/yellow]")
        return CommandResult()
    on = state == "on"
    if not marketplace.set_auto_update(name, on):
        console.print(f"[yellow]{_safe(marketplace.check_marketplace(name) or 'auto-update could not be changed')}[/yellow]")
        return CommandResult()
    console.print(f"[green]auto-update {state}[/green] for {_safe(name)}")
    return CommandResult()


def _plugins_extra_marketplaces(session: ChatSession, console: Console, *, accept: bool) -> CommandResult:
    """/plugins marketplace accept|decline: answer the extra-marketplace prompt (D24).
    Typing the command is the consent; an unattended session never records one."""
    from ziro.plugins import cc_settings, marketplace

    project_dir = cc_settings.default_project_dir()
    if not accept:
        pending = marketplace.pending_extra_marketplaces(project_dir)
        for line in marketplace.decline_extra_marketplaces(project_dir):
            console.print(_safe(f"declined {line}" if line in pending else line))
        return CommandResult()
    if _unattended(session):
        console.print("[yellow]Marketplaces cannot be added in an unattended session.[/yellow]")
        return CommandResult()
    # name each marketplace and its source before the consent is recorded (as the CLI does)
    pending = marketplace.pending_extra_marketplaces(project_dir)
    for name, entry in sorted(pending.items()):
        console.print(_safe(f"  {marketplace.pending_label(name, entry)}"))
    for line in marketplace.register_extra_marketplaces(project_dir, consent=True):
        console.print(_safe(line))
    return CommandResult()


def _plugins(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/plugins and /plugin: run the command, then re-resolve the active theme.

    An update, a removal or a reload of the plugin that owns the active theme
    replaces its palette; the TUI re-applies the theme after every plugin
    command, and so does the REPL (not only after ``/reload-plugins``)."""
    result = _plugins_run(session, arg, console)
    _reapply_active_theme(console)
    return result


def _plugins_run(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/plugins — the single plugin command (alias /plugin).

    - ``/plugins`` (or ``list``) — installed plugins: id, version, component counts,
      grants (! shell_exec/process_spawn), enabled glyph.
    - ``/plugins install <git-url|path> [ref]`` — stage a fetch, show the consent
      manifest; ``/plugins confirm [safe]`` or ``/plugins cancel`` completes it.
    - ``/plugins update|retrust|remove|info <id>`` · ``enable|disable <id>`` · ``reload``.
      An id is ``market/plugin``, ``plugin@market`` or ``market:plugin``.

    Mutations hot-load live (skills reindex + MCP connect/disconnect via
    ``session.pending_coro``) — no restart. ``enable``/``disable`` write a
    per-thread override (this thread only); the global default
    (``~/.ziro/plugins_state.json``) is untouched — set it out-of-band via
    ``ziro plugin enable|disable``."""
    from ziro.plugins import discovery

    sub, _, rest = arg.partition(" ")
    sub = sub.strip().lower()
    rest = rest.strip()

    if sub in ("marketplace", "market", "mkt"):
        return _plugins_marketplace(session, rest, console)
    if sub == "install":
        return _plugins_install(session, rest, console)
    if sub == "untrust" and not rest:
        console.print("[yellow]Usage: /plugins untrust <id>[/yellow]")
        return CommandResult()
    if sub == "untrust" or (sub == "trust" and rest.lower() not in ("", "safe", "safe-only", "safeonly")):
        return _plugins_trust(session, rest, console, sub == "trust")
    if sub in ("confirm", "trust", "yes"):
        return _plugins_confirm(session, rest, console)
    if sub == "cancel":
        return _plugins_cancel(session, console)
    if sub == "update":
        return _plugins_update(session, rest, console)
    if sub == "retrust":
        return _plugins_retrust(session, rest, console)
    if sub == "remove":
        return _plugins_remove(session, rest, console)
    if sub == "info":
        return _plugins_info(session, rest, console)
    if sub == "config":
        return _plugins_config(session, rest, console)
    if sub == "reload":
        return _reload_plugins(session, "", console)
    if sub in ("enable", "disable"):
        if not rest:
            console.print("[yellow]Usage: /plugins enable|disable <id>[/yellow]")
            return CommandResult()
        want = sub == "enable"
        from ziro.plugins.installer import normalize_plugin_id

        rest = normalize_plugin_id(rest)
        # Thread-scoped: write an override for THIS thread only; the global default
        # (plugins_state.json) is untouched — set it out-of-band via `ziro plugin …`.
        known = any(p.id == rest for p in discovery.get_registry().plugins())
        if not known:
            console.print(f"[yellow]No such plugin: {_safe(rest)}[/yellow]")
            return CommandResult()
        from ziro_cli.commands.prompt_macros import _session_gate, plugin_gate_denies

        gate = _session_gate(session)
        if want and plugin_gate_denies(rest, gate):
            # Refuse loudly (plugin-config): policy denies it, so writing a thread
            # override would be a lie — the seams would ignore it anyway.
            console.print(
                f"[red]Plugin '{_safe(rest)}' is denied by this project's plugin policy "
                f"(plugin_config.yaml).[/red] [dim]No thread override written.[/dim]"
            )
            return CommandResult()
        from ziro.state.threads_index import set_thread_plugin

        set_thread_plugin(session.thread_id, rest, want)
        console.print(f"[green]{sub}d[/green] {_safe(rest)} [dim]for this thread.[/dim]")
        if want:
            # The REPL prompt is queued BEFORE the hot-load, so the reindex and the
            # MCP reconcile see the values the user just typed.
            _after_enable_config(session, rest, console)
        _queue_coro(session, _plugin_hotload_coro(session, console))
        return CommandResult()

    _render_plugin_list(console)
    return CommandResult()


def _reload_plugins(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/reload-plugins (also /plugins reload): re-scan disk (native ziro dirs +
    imported Claude-Code plugins) into a fresh registry, then hot-load (skills
    reindex + MCP reconcile) so a disk-side change surfaces without a restart."""
    from ziro.plugins import discovery

    try:
        plugins = discovery.reload_registry().plugins()
    except Exception as exc:  # noqa: BLE001 — a bad plugin dir must not wedge the UI
        console.print(f"[red]plugin reload failed:[/red] {_safe(exc)}")
        return CommandResult()
    n_enabled = sum(1 for p in plugins if p.enabled)
    console.print(f"[green]OK - {len(plugins)} plugins ({n_enabled} enabled).[/green]")
    # D91: a plugin theme is replaced by the reload (the registry is rebuilt),
    # so the REPL follows the new palette - exactly like the TUI does.
    _reapply_active_theme(console)
    session.pending_coro = _plugin_hotload_coro(session, console)
    return CommandResult()


def _reapply_active_theme(console: Console) -> None:
    """Re-resolve the active palette after a plugin reload.

    The palette object of a plugin theme is replaced when the registry is
    rebuilt, so the colours that are painted are refreshed. A theme that is
    gone leaves the active palette alone. Never raises: a repaint must not fail
    a plugin command."""
    from rich.console import Console as RichConsole

    from ziro_cli.tui.theme import active, refresh_active, to_rich_theme

    try:
        before = active()
        palette = refresh_active()
        if palette == before:
            return
        if isinstance(console, RichConsole):
            console.push_theme(to_rich_theme(palette))
    except Exception:  # noqa: BLE001 - a broken plugin theme never breaks the UI
        from loguru import logger

        logger.debug("the active theme could not be re-applied", exc_info=True)


def register_builtins(registry: CommandRegistry) -> None:
    registry.register(
        Command("help", "List commands.", _help, usage="/help", aliases=("h",),
                category="control")
    )
    registry.register(
        Command("agent", "Switch agent (rebuilds the session).", _agent,
                usage="/agent [id]", category="session")
    )
    registry.register(
        Command("thread", "Browse / resume / start / delete threads.", _thread,
                usage="/thread [n|id|new|delete <n|id>]", aliases=("threads", "resume"),
                category="session")
    )
    registry.register(
        Command("fork", "Branch this conversation into a new thread (the original is kept).", _fork,
                usage="/fork [pick|<n>] [name]", interactive_only=True, category="session")
    )
    registry.register(
        Command("side", "Ask a side question about this conversation (no tools, not saved).", _side,
                usage="/side [question]", interactive_only=True, category="session")
    )
    registry.register(
        Command("new", "Start a fresh thread (same agent/model).", _new,
                usage="/new", interactive_only=True, category="session")
    )
    registry.register(
        Command("clear", "Start a fresh conversation (hooks see it as clear).", _clear,
                usage="/clear", interactive_only=True, category="session")
    )
    registry.register(
        Command("compact", "Compact the conversation now; optional instructions focus the summary.", _compact,
                usage="/compact [instructions]", category="session")
    )
    registry.register(
        Command("user", "List users / switch user (fresh thread).", _user,
                usage="/user [id]", category="session")
    )
    registry.register(
        Command("model", "Switch the model (rebuilds the llm).", _model,
                usage="/model [id|info]", category="config")
    )
    registry.register(
        Command("login", "Sign in to a provider and pick its model.", _login,
                aliases=("connect",), usage="/login [provider]", interactive_only=True, category="config")
    )
    registry.register(
        Command("logout", "Sign out of a provider: delete its saved key.", _logout,
                usage="/logout [provider]", interactive_only=True, category="config")
    )
    registry.register(
        Command("secrets", "List, set or delete this home's secrets (values never shown).", _secrets,
                usage="/secrets [set NAME | delete NAME]", interactive_only=True, category="config")
    )
    registry.register(
        Command("settings", "Edit provider, key and model / langfuse / database.", _settings,
                usage="/settings", category="config")
    )
    registry.register(
        Command("theme", "List or switch the UI theme (built-in and plugin themes).", _theme,
                usage="/theme [name]", interactive_only=True, category="config")
    )
    registry.register(
        Command("think", "Set reasoning effort (high|medium|low|off|xhigh|max).", _think,
                usage="/think <high|medium|low|off|xhigh|max>", category="config")
    )
    registry.register(
        Command("mode", "Show / switch the agent's execution mode.", _mode,
                usage="/mode [name]", interactive_only=True, category="config")
    )
    registry.register(
        Command("output-style", "Show / pick the output style for this workspace.", _output_style,
                usage="/output-style [name]", interactive_only=True, category="config")
    )
    registry.register(
        Command("voice", "Toggle push-to-talk voice I/O.", _voice,
                usage="/voice [on|off]", interactive_only=True, category="tools")
    )
    registry.register(
        Command("img", "Removed: reference files inline with @path.", _img_removed,
                usage="/img", interactive_only=True, category="tools")
    )
    registry.register(
        Command("mcp", "Show MCP servers (TUI: open the control panel).", _mcp,
                usage="/mcp [server]", interactive_only=True, category="tools")
    )
    registry.register(
        # interactive_only: chat_once (-p) refuses it, so nothing from a plugin's server reaches a headless run
        Command("lsp", "Show plugin LSP servers (state, restarts).", _lsp,
                usage="/lsp [server]", interactive_only=True, category="tools")
    )
    registry.register(
        Command("sidebar", "Toggle the side pane (todos / tools / plugins).",
                _sidebar, usage="/sidebar", interactive_only=True, category="tools")
    )
    registry.register(
        Command("capability", "List / add / remove a capability.", _capability,
                usage="/capability [list|add <id>|remove <id>]", aliases=("cap",),
                category="tools")
    )
    registry.register(
        Command("skills", "Show the skills the agent can use (TUI: popup).", _skills,
                usage="/skills", interactive_only=True, category="tools")
    )
    registry.register(
        Command("reload-skills", "Re-index skills across project + global roots.",
                _reload_skills, usage="/reload-skills", category="tools")
    )
    registry.register(
        Command("memory", "Show, search or forget memory (or show the path).",
                _memory, usage="/memory [search <q>|show <id>|forget <id>|path]",
                interactive_only=True, category="tools")
    )
    registry.register(
        Command("scratch", "List / clear the thread's tmp:// scratch files (or show the path).",
                _scratch, usage="/scratch [clear|path]", interactive_only=True,
                category="tools")
    )
    registry.register(
        Command("usage", "Show token and cost stats.", _usage,
                usage="/usage [today|7d|30d|all]", category="session")
    )
    registry.register(
        Command("tasks", "List running background tasks (bg shells + subagents).",
                _tasks, usage="/tasks", category="tools")
    )
    registry.register(
        Command("plugins", "List plugins; install / enable / disable / marketplace.",
                _plugins, aliases=("plugin",),
                usage="/plugins [install|enable|disable|…]",
                category="tools")
    )
    registry.register(
        Command("reload-plugins", "Re-scan plugins from disk.", _reload_plugins,
                usage="/reload-plugins", category="tools")
    )
    registry.register(
        Command("stop", "Stop the turn that is currently running.", _stop,
                usage="/stop", aliases=("halt",), category="control")
    )
    registry.register(
        # interactive_only: the front-ends own the queue, so a headless run has
        # nothing to steer and nothing to list.
        Command("steer", "Correct the running turn at its next safe point.", _steer,
                usage="/steer <message>", interactive_only=True, category="session")
    )
    registry.register(
        Command("queue", "List, drop, edit or reorder the waiting session queue.", _queue,
                usage="/queue [drop <id|all>|edit <id> <text>|up <id>]",
                interactive_only=True, category="session")
    )
    registry.register(
        Command("save", "Save the transcript to a file.", _save, usage="/save [path]",
                category="transcript")
    )
    registry.register(
        Command("quit", "Exit the session.", _quit, usage="/quit",
                aliases=("exit", "q"), category="control")
    )
