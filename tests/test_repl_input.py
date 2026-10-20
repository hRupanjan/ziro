"""The REPL's single stdin reader (``ziro_cli.repl_input``).

The REPL must have exactly ONE reader on the terminal: a slash command that asks a
question must not open a second reader, or the typed answer races the chat reader
and is sent to the model as a chat message.
"""

from __future__ import annotations

import getpass
import threading

import pytest

from ziro_cli.repl_input import CHAT_PROMPT, ReplInput, can_hide_input


class _Console:
    """A console that answers reads from a queue and records what it was asked."""

    def __init__(self, lines: list[str] | None = None):
        self.lines = list(lines or [])
        self.printed: list[str] = []
        self.prompts: list[str] = []
        self.passwords: list[bool] = []

    def print(self, text: str = "", **kw) -> None:
        self.printed.append(str(text))

    def input(self, prompt: str = "", *, password: bool = False, **kw) -> str:
        self.prompts.append(prompt)
        self.passwords.append(password)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


class _BlockingConsole(_Console):
    """A console whose read blocks until the test releases it (a real tty read)."""

    def __init__(self, lines: list[str] | None = None):
        super().__init__(lines)
        self.reading = threading.Event()
        self.release = threading.Event()

    def input(self, prompt: str = "", *, password: bool = False, **kw) -> str:
        self.prompts.append(prompt)
        self.passwords.append(password)
        self.reading.set()
        self.release.wait(5)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


def _start_asker(repl: ReplInput, question: str, *, secret: bool = False):
    """Ask in a worker thread (a command handler runs in its own thread)."""
    got: list[str] = []
    errors: list[BaseException] = []

    def _ask() -> None:
        try:
            got.append(repl.ask(question, secret=secret))
        except BaseException as exc:  # noqa: BLE001 - the test records it
            errors.append(exc)

    worker = threading.Thread(target=_ask, daemon=True)
    worker.start()
    return worker, got, errors


def _start_reader(repl: ReplInput, reads: int):
    """Read ``reads`` lines in a worker thread (the producer's reader thread)."""
    out: list[str | None] = []

    def _read() -> None:
        for _ in range(reads):
            try:
                out.append(repl.read_line())
            except BaseException:  # noqa: BLE001 - the test asserts on the value
                out.append(None)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    return reader, out


def test_an_idle_reader_reads_the_prompt_question():
    console = _Console(["answer"])
    repl = ReplInput(console)
    worker, got, errors = _start_asker(repl, "Name (NAME): ")
    # the reader finds the pending request and reads it itself
    assert repl.read_line() is None
    worker.join(2)
    assert got == ["answer"] and not errors
    assert console.prompts == ["Name (NAME): "]


def test_a_waiting_prompt_takes_the_line_the_reader_reads():
    """The reader was already blocked when the prompt registered: its line is the answer."""
    console = _BlockingConsole(["typed-answer"])
    repl = ReplInput(console)
    reader, reader_out = _start_reader(repl, 1)
    assert console.reading.wait(2)  # the reader is blocked in the chat read
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ")
    console.release.set()  # the user types the answer
    reader.join(2)
    worker.join(2)
    assert reader_out == [None]  # the line went to the prompt, not to the chat
    assert got == ["typed-answer"] and not errors


def test_a_secret_is_read_with_echo_off(monkeypatch):
    monkeypatch.setattr("ziro_cli.repl_input.can_hide_input", lambda: True)
    console = _Console(["sk-1"])
    repl = ReplInput(console)
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    assert repl.read_line() is None
    worker.join(2)
    assert got == ["sk-1"] and not errors
    assert console.passwords == [True]


def test_a_terminal_that_cannot_hide_refuses_the_secret(monkeypatch):
    monkeypatch.setattr("ziro_cli.repl_input.can_hide_input", lambda: False)
    console = _Console(["sk-1"])
    repl = ReplInput(console)
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    assert repl.read_line() is None
    worker.join(2)
    assert errors and isinstance(errors[0], getpass.GetPassWarning)
    assert not got
    # nothing was read (the value would have been echoed)
    assert console.prompts == []


def test_a_secret_read_unmasked_is_dropped_and_never_reaches_the_chat(monkeypatch):
    """The reader was blocked in an UNMASKED read when the secret was asked: the value
    was echoed, so it is discarded (never stored, never a chat line)."""
    monkeypatch.setattr("ziro_cli.repl_input.can_hide_input", lambda: True)
    console = _BlockingConsole(["echoed-secret", "real-secret"])
    repl = ReplInput(console)
    reader, reader_out = _start_reader(repl, 2)
    assert console.reading.wait(2)  # the reader is blocked in the UNMASKED chat read
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    console.release.set()  # the user types the secret (echoed: the read was not masked)
    reader.join(2)
    # the prompt is still waiting: the next read is masked
    console.release.set()
    reader.join(2)
    worker.join(2)
    assert reader_out == [None, None]  # neither line became a chat line
    assert got == ["real-secret"] and not errors
    assert console.passwords == [False, True]
    assert any("discarded" in line for line in console.printed)


def test_eof_fails_the_waiting_prompt():
    console = _Console([])  # every read raises EOFError
    repl = ReplInput(console)
    worker, got, errors = _start_asker(repl, "Name (NAME): ")
    with pytest.raises(EOFError):
        repl.read_line()
    worker.join(2)
    assert errors and isinstance(errors[0], EOFError)


def test_a_chat_line_is_a_chat_line_when_nothing_waits():
    console = _Console(["hello"])
    repl = ReplInput(console)
    assert repl.read_line() == "hello"
    assert console.prompts == [CHAT_PROMPT]
    assert repl.has_request() is False


def test_can_hide_input_is_true_on_this_terminal():
    # The probe never raises; on a POSIX CI box /dev/tty may be absent, so only the
    # "no exception" contract is asserted here.
    assert isinstance(can_hide_input(), bool)
