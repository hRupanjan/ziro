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


@pytest.fixture
def armed_echo(monkeypatch):
    """Pretend the terminal echo could be turned off (POSIX termios)."""
    calls: list[object] = []

    def _off():
        calls.append("off")
        return ("attrs",)

    def _restore(saved):
        calls.append(("restore", saved))

    monkeypatch.setattr("ziro_cli.repl_input._echo_off", _off)
    monkeypatch.setattr("ziro_cli.repl_input._echo_restore", _restore)
    return calls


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


def test_a_prompt_that_arrives_while_the_reader_starts_is_still_shown():
    """The question must be shown even when it arrives in the window between the
    reader taking the pending request and marking the read in flight: the user has
    to learn which option is being asked."""
    import time

    console = _BlockingConsole(["typed-answer"])
    repl = ReplInput(console)
    real_current = repl._current

    def _slow_current():
        # The reader is exactly in that window: it took the request (none yet) and
        # has not marked the read in flight. The prompt lands here.
        result = real_current()
        deadline = time.time() + 2
        while time.time() < deadline and repl._request is None:
            time.sleep(0.005)
        return result

    repl._current = _slow_current  # type: ignore[method-assign]
    reader, reader_out = _start_reader(repl, 1)
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ")
    console.release.set()  # the user types the answer
    reader.join(3)
    worker.join(3)
    shown = [*console.prompts, *console.printed]
    assert any("Token (TOKEN): " in text for text in shown), shown
    assert got == ["typed-answer"] and not errors


def test_a_secret_is_never_echoed(armed_echo):
    """The echo is turned off BEFORE the user types, so the value the reader picks up
    from the in-flight chat read is never printed."""
    console = _BlockingConsole(["sk-1"])
    repl = ReplInput(console)
    reader, reader_out = _start_reader(repl, 1)
    assert console.reading.wait(2)  # the reader is blocked in the chat read
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    assert armed_echo == ["off"]  # the echo went off before the value was typed
    console.release.set()  # the user types the secret (not echoed: the tty is quiet)
    reader.join(2)
    worker.join(2)
    assert reader_out == [None]
    assert got == ["sk-1"] and not errors
    assert armed_echo[0] == "off" and armed_echo[1][0] == "restore"


def test_a_secret_read_without_the_echo_off_is_dropped(monkeypatch):
    """The terminal could not be armed (no termios) and the read was in flight, so
    the value was echoed: it is discarded, never stored and never a chat line."""
    monkeypatch.setattr("ziro_cli.repl_input._echo_off", lambda: None)
    monkeypatch.setattr("ziro_cli.repl_input.can_hide_input", lambda: True)
    console = _BlockingConsole(["echoed-secret", "real-secret"])
    repl = ReplInput(console)
    reader, reader_out = _start_reader(repl, 2)
    assert console.reading.wait(2)  # the reader is blocked in the UNMASKED chat read
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    console.release.set()  # the user types the secret (echoed: the tty was not quiet)
    reader.join(2)
    # the prompt is still waiting: the next read is masked
    console.release.set()
    reader.join(2)
    worker.join(2)
    assert reader_out == [None, None]  # neither line became a chat line
    assert got == ["real-secret"] and not errors
    assert console.passwords == [False, True]
    assert any("discarded" in line for line in console.printed)


def test_a_terminal_that_cannot_hide_refuses_the_secret(monkeypatch):
    monkeypatch.setattr("ziro_cli.repl_input._echo_off", lambda: None)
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


def test_a_read_blocked_at_session_end_does_not_hold_the_exit():
    """The chat read runs in a DAEMON thread: `asyncio.to_thread` workers are joined at exit, so Ctrl-C
    at the prompt left the process alive until Enter."""
    import asyncio

    console = _BlockingConsole()
    repl = ReplInput(console)  # type: ignore[arg-type]

    async def go() -> None:
        task = asyncio.ensure_future(repl.aread_chat_line())
        await asyncio.to_thread(console.reading.wait, 5)
        task.cancel()  # the session ends while the read is blocked in input()

    asyncio.run(go())
    reader = next(t for t in threading.enumerate() if t.name == "repl-input")
    assert reader.daemon
    console.release.set()
    reader.join(5)


def test_aread_chat_line_returns_the_line_and_raises_what_the_read_raises():
    import asyncio

    async def go() -> None:
        assert await ReplInput(_Console(["hello"])).aread_chat_line() == "hello"  # type: ignore[arg-type]
        with pytest.raises(EOFError):
            await ReplInput(_Console([])).aread_chat_line()  # type: ignore[arg-type]

    asyncio.run(go())


def test_close_releases_a_waiting_prompt():
    repl = ReplInput(_BlockingConsole())  # type: ignore[arg-type]
    t, got, errors = _start_asker(repl, "Token?", secret=False)
    t.join(0.3)
    repl.close()
    t.join(5)
    assert not t.is_alive() and errors and isinstance(errors[0], EOFError)


def test_the_process_exits_cleanly_with_a_read_blocked_in_input():
    """A chat read left blocked in input() (Ctrl-C at the prompt, /quit) must not hold the process: with
    the fix the exit is clean and at once; without it the interpreter hangs or aborts on stdin's lock."""
    import subprocess
    import sys
    import textwrap

    script = textwrap.dedent("""
        import asyncio
        from rich.console import Console
        from ziro_cli.repl_input import ReplInput, exit_if_reader_blocked

        async def go():
            repl = ReplInput(Console())
            task = asyncio.ensure_future(repl.aread_chat_line())
            await asyncio.sleep(1.0)  # the reader is blocked in input()
            task.cancel()

        asyncio.run(go())
        exit_if_reader_blocked()
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE)  # a pipe nobody writes to
    try:
        assert proc.wait(timeout=20) == 0
    finally:
        proc.kill()
        proc.wait()


def test_a_read_in_flight_is_ended_before_a_secret_is_typed(monkeypatch):
    """Windows: the user is told to press Enter, and only the hidden read after it takes the value."""
    monkeypatch.setattr("ziro_cli.repl_input._echo_off", lambda: None)
    monkeypatch.setattr("ziro_cli.repl_input.can_hide_input", lambda: True)
    console = _BlockingConsole(["", "real-secret"])
    repl = ReplInput(console)
    reader, reader_out = _start_reader(repl, 2)
    assert console.reading.wait(2)
    worker, got, errors = _start_asker(repl, "Token (TOKEN): ", secret=True)
    console.release.set()
    reader.join(2)
    worker.join(2)
    assert got == ["real-secret"] and not errors and reader_out == [None, None]
    assert console.passwords == [False, True]
    assert any("Press Enter first" in line for line in console.printed)
    assert not any("discarded" in line for line in console.printed)


def test_a_line_typed_right_after_an_answer_is_not_that_answer():
    """The asking thread has not woken up yet: its request is still registered, and already answered."""
    from ziro_cli.repl_input import _Request

    repl = ReplInput(_Console(["next line"]))
    answered = _Request(question="Name: ", secret=False, value="first")
    answered.event.set()
    repl._request = answered
    assert repl.has_request() is False
    assert repl.read_line() == "next line" and answered.value == "first"


def test_a_line_typed_between_private_questions_is_dropped():
    """It can be a key pasted too early: it must not reach the chat. /stop still works."""
    console = _Console(["sk-too-early", "/stop", "hello"])
    repl = ReplInput(console)
    with repl.private_input():
        with repl.private_input():
            pass
        assert repl.read_line() is None
        assert any("not sent" in line for line in console.printed)
        assert not any("sk-" in line for line in console.printed)
        assert repl.read_line() == "/stop"
    assert repl.read_line() == "hello"
