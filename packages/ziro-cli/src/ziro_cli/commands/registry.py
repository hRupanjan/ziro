"""The `Command` protocol + dispatch table — pure stdlib, no LangChain/graph import.

Importable from both `ziro_cli/main.py` and `ziro_cli/cli/chat_once.py` without dragging in
heavy deps, so the two entry points share one source of truth for command names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Iterable

    from rich.console import Console

    from ziro_cli.commands.session import ChatSession


@dataclass
class CommandResult:
    """What the driver loop should do after a command runs.

    The loop NEVER invokes the graph for a recognised command — these flags only
    steer the loop itself.
    """

    handled: bool = True       # was this a recognised command? (False => treat as text)
    quit: bool = False         # should the loop exit?
    message: str | None = None  # optional line to print (handlers may print directly too)


@runtime_checkable
class CommandHandler(Protocol):
    def __call__(
        self, session: "ChatSession", arg: str, console: "Console"
    ) -> CommandResult: ...


@dataclass
class Command:
    name: str                       # canonical name WITHOUT the leading slash, e.g. "agent"
    help: str                       # one-line help shown by /help
    handler: CommandHandler
    usage: str = ""                 # e.g. "/agent <id>"
    aliases: tuple[str, ...] = ()   # e.g. ("quit",) -> /q, /exit
    interactive_only: bool = False  # excluded from chat_once's recognised set
    category: str = "general"       # /help grouping (see HELP_CATEGORIES)
    # Literal (not plain str) so a typo like source="pluging" is a type error, not a
    # command silently dispatchable under BOTH / and # with no redirect.
    source: Literal["builtin", "plugin"] = "builtin"  # core (via /) | plugin (via #)
    argument_hint: str = ""         # plugin skill/command `argument-hint`, shown in the # palette


# /help renders sections in this order; unknown categories sort last.
HELP_CATEGORIES: tuple[str, ...] = ("session", "config", "tools", "transcript", "control")


def group_commands_by_category(
    commands: "Iterable[Command]",
) -> list[tuple[str, list[Command]]]:
    """Group commands for /help rendering: sections ordered per
    ``HELP_CATEGORIES`` (unknown categories last, in first-seen order),
    commands keeping their registration order within a section.

    The ONE grouping both /help surfaces consume — the REPL's transcript
    renderer (``builtins._help``) and the TUI's ``HelpModal`` — so the two can
    never drift."""
    order = {c: i for i, c in enumerate(HELP_CATEGORIES)}
    by_cat: dict[str, list[Command]] = {}
    for cmd in commands:
        by_cat.setdefault(cmd.category, []).append(cmd)
    return [
        (cat, by_cat[cat])
        for cat in sorted(by_cat, key=lambda c: order.get(c, len(order)))
    ]


def group_plugin_commands(
    commands: "Iterable[Command]",
) -> list[tuple[str, list[Command]]]:
    """Group plugin commands under their owning plugin id — the segment before
    the first ':' in the command name (``ralph-loop`` from
    ``ralph-loop:cancel-ralph``). Plugin ids are sorted; commands keep their
    given order within a plugin. The ONE grouping the `#` plugin sheet renders
    (mirrors ``group_commands_by_category``)."""
    by_plugin: dict[str, list[Command]] = {}
    for cmd in commands:
        pid = cmd.name.split(":", 1)[0]
        by_plugin.setdefault(pid, []).append(cmd)
    return [(pid, by_plugin[pid]) for pid in sorted(by_plugin)]

# Names retired by the 2026-07 consolidation: consumed with a one-line redirect
# hint instead of falling through as plain text. Removable in a later release.
# NOTE: "flavour" was a real command in flavour-core (Phase C) but was removed —
# a flavour is chosen once at launch and cannot be switched mid-chat.
RETIRED_COMMANDS: dict[str, str] = {
    "clear": "merged into /thread new",
    "theme": "moved into /settings",
    "flavour": "removed: a flavour is chosen once at launch",
}


class CommandRegistry:
    """Declarative dispatch table. The single surface F11/F12/F13 register into."""

    def __init__(self) -> None:
        self._by_name: dict[str, Command] = {}

    def register(self, command: Command) -> None:
        """Register a command (and its aliases). Last registration wins, so a
        feature can override a built-in if it must."""
        self._by_name[command.name] = command
        for alias in command.aliases:
            self._by_name[alias] = command

    def get(self, name: str) -> Command | None:
        """Exact-match lookup. Returns None for an unregistered token so the loop
        can fall through and treat the line as plain text."""
        return self._by_name.get(name)

    def all(self) -> list[Command]:
        """De-duplicated command list (aliases collapse to their canonical entry),
        sorted by name — the order /help prints."""
        seen: dict[str, Command] = {}
        for cmd in self._by_name.values():
            seen[cmd.name] = cmd
        return sorted(seen.values(), key=lambda c: c.name)

    def core_commands(self) -> list[Command]:
        """De-duped builtin commands (source == "builtin"), sorted by name —
        the set the `/` palette and `/help` render."""
        return [c for c in self.all() if c.source == "builtin"]

    def plugin_commands(self) -> list[Command]:
        """De-duped plugin commands (source == "plugin"), sorted by name —
        the set the `#` palette renders."""
        return [c for c in self.all() if c.source == "plugin"]

    def dispatch(
        self, line: str, session: "ChatSession", console: "Console"
    ) -> CommandResult:
        """Parse ``/name args`` (core) or ``#name args`` (plugin) and run it.

        - A line not starting with '/' or '#' => handled=False (plain text).
        - '/' runs only builtin commands; '#' runs only plugin commands. The
          cross case (e.g. ``/mp:greet`` or ``#help``) prints a one-line
          redirect hint instead of running — handled=True, no fall-through.
        - An unknown token under either trigger => handled=False (exact-match-
          or-text: a message that merely starts with '#' or '/' is preserved).
        """
        if not line or line[0] not in ("/", "#"):
            return CommandResult(handled=False)
        trigger = line[0]
        name, _, arg = line[1:].partition(" ")
        key = name.strip().lower()
        cmd = self.get(key)
        if cmd is None:
            if trigger == "/":
                hint = RETIRED_COMMANDS.get(key)
                if hint is not None:
                    console.print(f"[dim]/{key} was {hint}.[/dim]")
                    return CommandResult(handled=True)
            return CommandResult(handled=False)
        if trigger == "/" and cmd.source == "plugin":
            console.print(f"[dim]/{key} is a plugin command: use #{key}.[/dim]")
            return CommandResult(handled=True)
        if trigger == "#" and cmd.source == "builtin":
            console.print(f"[dim]#{key} is a core command: use /{key}.[/dim]")
            return CommandResult(handled=True)
        return cmd.handler(session, arg.strip(), console)
