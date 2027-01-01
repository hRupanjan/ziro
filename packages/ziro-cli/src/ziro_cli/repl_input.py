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

A secret is never echoed. The tty's echo is turned off BEFORE the user types
(POSIX: the echo is a device attribute, so it covers the read that is already
blocked on the tty), and a terminal that cannot hide the input refuses the read
instead of printing the value - the same rule the CLI prompt uses, see
``ziro_cli.cli.plugin._ask_hidden``.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import getpass
import os
import sys
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterator

from rich.markup import escape

if TYPE_CHECKING:
    from rich.console import Console
    from ziro.graph.approvals import ApprovalQueue

    # the shape termios.tcgetattr returns (typeshed's union of the three layouts)
    _Attrs = list[int | list[bytes | int]] | list[int | list[bytes]] | list[int | list[int]]

CHAT_PROMPT = "[you]You:[/you] "

_READERS: list[threading.Thread] = []  # the daemon reader threads (see ``aread_chat_line``)


def exit_if_reader_blocked(code: int = 0) -> None:
    """End the process when a chat read is still blocked in ``input()``, after the atexit hooks.

    The blocked read holds the lock of ``sys.stdin``'s buffer, which interpreter finalization needs to
    flush and close the standard streams: a plain return from ``main`` hangs there until Enter. Call it once the session is torn down (and asyncio's
    executor joined, so a released prompt has restored the echo). A no-op when no read is blocked."""
    if not any(t.is_alive() for t in _READERS):
        return
    import atexit

    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    with contextlib.suppress(Exception):
        atexit._run_exitfuncs()
    os._exit(code)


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


def _echo_off() -> "_Attrs | None":
    """Turn the terminal echo off; returns the saved attributes (pass them to
    :func:`_echo_restore`) or ``None`` when the echo could not be turned off.

    POSIX only: the echo is a device attribute, so turning it off covers the read
    that is ALREADY blocked on the tty - the value the user types for a secret is
    never printed. Windows has no termios: the reader falls back to a masked
    ``getpass`` read there."""
    if os.name == "nt":
        return None
    try:
        import termios

        fd = sys.stdin.fileno()
        attrs = termios.tcgetattr(fd)
    except Exception:  # noqa: BLE001 - not a tty, or no termios
        return None
    try:
        quiet = copy.deepcopy(attrs)
        quiet[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, quiet)
    except Exception:  # noqa: BLE001 - the tty refused the change
        return None
    return attrs


def _echo_restore(saved: "_Attrs | None") -> None:
    """Restore the terminal attributes saved by :func:`_echo_off`."""
    if saved is None or os.name == "nt":
        return
    try:
        import termios

        termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, saved)
    except Exception:  # noqa: BLE001 - the tty is gone; nothing to restore
        pass


@dataclass
class _Request:
    """One pending question: the text to show and (for a secret) the echo rule."""

    question: str
    secret: bool
    # the terminal echo is off, so a plain read is already masked
    armed: bool = False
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
        self._available = threading.Condition(self._lock)
        self._request: _Request | None = None
        self._reading = False  # a read is in flight (the reader thread)
        self.on_stop: Callable[[], object] | None = None
        self._private = 0  # open ``private_input`` blocks
        self._active_approval_seq: int | None = None

    def bind_approval_queue(self, queue: "ApprovalQueue") -> Callable[[], None]:
        """Release a terminal ask when its queue item is cancelled or answered elsewhere."""
        def changed() -> None:
            active = self._active_approval_seq
            current = queue.current()
            if active is not None and (current is None or current.seq != active):
                self.cancel_request()

        return queue.subscribe(changed)

    def set_active_approval(self, seq: int | None) -> None:
        """Mark which queue item the current renderer is asking the terminal about."""
        self._active_approval_seq = seq

    # --- reader side (the producer's worker thread) --------------------------

    def read_line(self) -> str | None:
        """Read ONE line from the terminal.

        A waiting prompt takes the line (masked when the prompt asked for a
        secret) and ``None`` is returned - the line is not a chat line. Otherwise
        the chat line is returned."""
        with self._lock:
            # The pending request and the "a read is in flight" flag are taken in ONE
            # lock acquisition: a prompt that arrived between them would find
            # ``_reading`` False (so it would not print its question) while the
            # reader was already blocking on the chat prompt - the user would never
            # see which option is being asked.
            request = self._waiting()
            self._reading = True
        if request is not None:
            try:
                line = self._read(request.question, secret=request.secret, armed=request.armed)
            except (EOFError, KeyboardInterrupt) as exc:
                self._finish()
                if self.on_stop is not None:
                    self.on_stop()
                self._fail(request, exc)
                raise
            except BaseException as exc:  # noqa: BLE001 - the waiter reports it
                self._finish()
                self._fail(request, exc)
                return None
            self._finish()
            if line.strip() == "/stop":
                if self.on_stop is None:
                    self._fail(request, EOFError())
                elif self.on_stop():
                    self.cancel_request()
                return None
            self._deliver(request, line)
            return None
        try:
            line = self._read(CHAT_PROMPT, secret=False, armed=False)
        except BaseException as exc:
            # EOF or Ctrl-C on the chat read: a prompt that registered meanwhile would wait forever
            pending = self._current()
            if pending is not None:
                self._fail(pending, exc)
            raise
        finally:
            self._finish()
        request = self._current()
        if request is not None:
            # A prompt registered while this read was in flight: the line the user
            # typed is its answer.
            if request.secret and not request.armed:
                # The read was NOT masked and the echo was on, so the value was
                # printed. It is never accepted and never reaches the transcript;
                # the next read (the one the prompt still waits for) is masked.
                if line.strip():
                    self._console.print(
                        "[dim]that value was read with echo on and was discarded; "
                        "type it again[/dim]"
                    )
                return None
            self._deliver(request, line)
            return None
        if self._private and line.strip() not in ("", "/stop", "/halt"):
            self._console.print("[dim]that line was not sent: wait for the next question[/dim]")
            return None
        return line

    @contextlib.contextmanager
    def private_input(self) -> Iterator[None]:
        """While a command asks for a secret, a line that answers no question can be that secret, typed
        too early: it is dropped, and never a chat line."""
        self._private += 1
        try:
            yield
        finally:
            self._private -= 1

    def has_request(self) -> bool:
        """True while a prompt is waiting for an answer."""
        return self._current() is not None

    def read_chat_line(self) -> str:
        """One line for the chat ("" when a waiting prompt took it)."""
        return self.read_line() or ""

    async def aread_chat_line(self) -> str:
        """``read_chat_line`` in a DAEMON thread. A read still blocked in ``input()`` when the session ends
        (Ctrl-C at the prompt, ``/quit``) must not hold the exit: an executor thread is joined by
        ``asyncio.run`` and at interpreter exit, so the process lived until Enter (see
        :func:`exit_if_reader_blocked` for the C-level half)."""
        loop = asyncio.get_running_loop()
        done: asyncio.Future[str] = loop.create_future()

        def settle(value: str | None, error: BaseException | None) -> None:
            if done.cancelled():
                return
            if error is not None:
                done.set_exception(error)
            else:
                done.set_result(value or "")

        def run() -> None:
            try:
                value, error = self.read_chat_line(), None
            except BaseException as exc:  # noqa: BLE001 - delivered to the awaiting producer
                value, error = None, exc
            with contextlib.suppress(RuntimeError):  # the loop is closed: the session is over
                loop.call_soon_threadsafe(settle, value, error)

        reader = threading.Thread(target=run, name="repl-input", daemon=True)
        _READERS[:] = [t for t in _READERS if t.is_alive()] + [reader]
        reader.start()
        return await done

    def close(self) -> None:
        """The session is over: a command handler still waiting for an answer is released (it restores the
        terminal echo itself, in its own ``finally``) instead of waiting for a reader that is abandoned."""
        pending = self._current()
        if pending is not None:
            self._fail(pending, EOFError())

    def cancel_request(self) -> None:
        """Release the current prompt without consuming a later chat line."""
        pending = self._current()
        if pending is not None:
            self._fail(pending, EOFError())

    def _read(self, prompt: str, *, secret: bool, armed: bool) -> str:
        if secret and not armed:
            # The echo could not be turned off: read the value masked (getpass) or
            # refuse it when even that cannot hide it.
            if not can_hide_input():
                raise getpass.GetPassWarning("this terminal cannot read a secret without echoing it")
            return self._console.input(prompt, password=True)
        return self._console.input(prompt, password=False)

    # --- prompt side (a command handler's thread) ---------------------------

    def ask(self, question: str, *, secret: bool = False) -> str:
        """Block until the terminal's next line arrives and return it.

        Raises ``EOFError``/``KeyboardInterrupt`` when the terminal closes, and
        ``getpass.GetPassWarning`` when a secret cannot be read without echo."""
        # the question carries plugin text: Rich must show it literally (a stray "[/x]" raised MarkupError)
        request = _Request(question=escape(question), secret=secret)
        # The echo goes off BEFORE the request is published: the user must not see
        # a secret while typing it, and the read that is already blocked on the
        # tty is covered by the device attribute.
        with self._available:
            while self._request is not None:
                self._available.wait()
            saved = _echo_off() if secret else None
            self._request = request
            request.armed = saved is not None
            reading = self._reading
        try:
            if reading:
                # A read is already in flight: it printed the chat prompt, so this
                # question is printed here (on its own line).
                self._console.print("\n" + request.question, end="")
                if secret and not request.armed:
                    # that read shows what is typed: an empty line ends it, and the next one is hidden
                    self._console.print("\nPress Enter first, then type it: ", end="")
            request.event.wait()
        finally:
            if saved is not None:
                _echo_restore(saved)
            with self._lock:
                if self._request is request:
                    self._request = None
                    self._available.notify_all()
        if request.error is not None:
            raise request.error
        return request.value

    # --- internals -----------------------------------------------------------

    def _waiting(self) -> _Request | None:
        """The prompt still without an answer (the lock is held). An answered one stays registered until
        its thread wakes up: the line read meanwhile is not its answer."""
        request = self._request
        return None if request is None or request.event.is_set() else request

    def _current(self) -> _Request | None:
        with self._lock:
            return self._waiting()

    def _finish(self) -> None:
        with self._lock:
            self._reading = False

    def _deliver(self, request: _Request, line: str) -> None:
        request.value = line
        request.event.set()

    def _fail(self, request: _Request, exc: BaseException) -> None:
        request.error = exc
        request.event.set()
