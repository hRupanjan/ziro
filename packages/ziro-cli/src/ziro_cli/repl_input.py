"""The REPL's single stdin reader.

The REPL reads the terminal in exactly one place: the producer task in
``ziro_cli/main.py`` (``console.input`` in a worker thread). A slash command that
needs an answer (e.g. ``/plugins config``) must NOT open a second reader on the
same stdin: two readers on one tty race, and the typed answer lands in whichever
reader was blocked first - usually the chat reader, so the answer is sent to the
model as a chat message, the option stays unset and the prompt waits for the next
line.

``ReplInput`` is that one reader:

- ``read_line()`` is called by the producer (in its worker thread) and is the only
  place that touches the terminal. It returns the chat line, or ``None`` when a
  waiting prompt took the line (it is not a chat line then).
- ``ask()`` is called by a command handler (in its own thread): it registers a
  request and waits for the producer's next read to deliver the line.

A secret is read with echo off. A terminal that cannot hide the input refuses the
read instead of echoing the value (the same rule the CLI prompt uses, see
``ziro_cli.cli.plugin._ask_hidden``).
"""

from __future__ import annotations

import getpass
import os
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rich.console import Console

CHAT_PROMPT = "[you]You:[/you] "


def can_hide_input() -> bool:
    """True when the terminal can read a secret without echoing it.

    ``getpass`` opens ``/dev/tty`` when it can and otherwise falls back to an
    ECHOING read of stdin (with a ``GetPassWarning``). On POSIX the ``/dev/tty``
    probe is the same condition getpass uses, so the fallback is never entered.
    Windows uses msvcrt and needs no tty of its own."""
    if os.name == "nt":
        return True
    try:
        fd = os.open("/dev/tty", os.O_RDWR)
    except OSError:
        return False
    os.close(fd)
    return True


@dataclass
class _Request:
    """One pending question: the text to show and (for a secret) the echo rule."""

    question: str
    secret: bool
    shown: bool = False
    value: str = ""
    error: BaseException | None = None
    event: threading.Event = field(default_factory=threading.Event)


class ReplInput:
    """The one reader of the REPL's terminal.

    Thread-safe: the producer reads in its worker thread, a command handler asks
    in its own thread. Exactly one line is consumed per read, and a line that a
    prompt asked for never reaches the chat buffer.
    """

    def __init__(self, console: "Console") -> None:
        self._console = console
        self._lock = threading.Lock()
        self._request: _Request | None = None

    # --- reader side (the producer's worker thread) --------------------------

    def read_line(self) -> str | None:
        """Read ONE line from the terminal.

        A waiting prompt takes the line (masked when the prompt asked for a
        secret) and ``None`` is returned - the line is not a chat line. Otherwise
        the chat line is returned."""
        request = self._current()
        if request is not None:
            with self._lock:
                request.shown = True
            try:
                line = self._read(request.question, secret=request.secret)
            except (EOFError, KeyboardInterrupt) as exc:
                self._fail(request, exc)
                raise
            except BaseException as exc:  # noqa: BLE001 - the waiter reports it
                self._fail(request, exc)
                return None
            self._deliver(request, line)
            return None
        line = self._read(CHAT_PROMPT, secret=False)
        request = self._current()
        if request is not None:
            # A prompt registered while this read was in flight: the line the user
            # typed is its answer.
            if request.secret:
                # The read was NOT masked, so the value was echoed. It is never
                # accepted and never reaches the transcript; the next read (the
                # one the prompt is still waiting for) is masked.
                self._console.print(
                    "[dim]that value was read with echo on and was discarded; "
                    "type it again[/dim]"
                )
                return None
            self._deliver(request, line)
            return None
        return line

    def has_request(self) -> bool:
        """True while a prompt is waiting for an answer."""
        return self._current() is not None

    def read_chat_line(self) -> str:
        """One line for the chat ("" when a waiting prompt took it)."""
        return self.read_line() or ""

    def _read(self, prompt: str, *, secret: bool) -> str:
        if secret and not can_hide_input():
            raise getpass.GetPassWarning("this terminal cannot read a secret without echoing it")
        return self._console.input(prompt, password=secret)

    # --- prompt side (a command handler's thread) ---------------------------

    def ask(self, question: str, *, secret: bool = False) -> str:
        """Block until the terminal's next line arrives and return it.

        Raises ``EOFError``/``KeyboardInterrupt`` when the terminal closes, and
        ``getpass.GetPassWarning`` when a secret cannot be read without echo."""
        request = _Request(question=question, secret=secret)
        with self._lock:
            self._request = request
            shown = request.shown
        if not shown:
            # The reader was already blocked in a chat read, so it did not print
            # the question: print it here (on its own line, the chat prompt is
            # already on the terminal).
            self._console.print("\n" + question, end="")
        request.event.wait()
        with self._lock:
            if self._request is request:
                self._request = None
        if request.error is not None:
            raise request.error
        return request.value

    # --- internals -----------------------------------------------------------

    def _current(self) -> _Request | None:
        with self._lock:
            return self._request

    def _deliver(self, request: _Request, line: str) -> None:
        request.value = line
        request.event.set()

    def _fail(self, request: _Request, exc: BaseException) -> None:
        request.error = exc
        request.event.set()
