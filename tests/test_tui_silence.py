"""Regression tests for the TUI mid-session freeze (agent switch → first message).

Root cause (from a thread-stack dump of a live hang): Textual's writer thread runs
``sys.__stdout__.write``/``flush`` with no exception handling and a bounded queue.
A reply with a char the console can't encode (em-dash/emoji from the coaching
``default`` persona, or a streamed surrogate) raises, kills the writer thread, fills
the queue, and deadlocks the UI. Fix: ``_make_console_encoding_safe`` /
``_ResilientTextIO`` make console writes incapable of raising.

Also covers the secondary alt-screen hygiene (ML-library output silencing) that
keeps model-load progress off the rendered TUI.
"""

from __future__ import annotations

import io
import os

from app.main import _ResilientTextIO, _make_console_encoding_safe, _silence_ml_output
from ziro.guardrails.backends import _silence_llama_cpp_logging


class _ExplodingStream:
    """A console stream whose write/flush raise — like a legacy console on a bad char."""

    encoding = "cp1252"

    def __init__(self) -> None:
        self.captured: list[str] = []

    def write(self, s: str) -> int:
        raise UnicodeEncodeError("charmap", s, 0, 1, "boom")

    def flush(self) -> None:
        raise OSError("console flush failed")


# ── root-cause fix: console encoding ────────────────────────────────────────


def test_legacy_console_encoding_raises_on_persona_chars():
    # Documents the bug: a cp1252 (legacy Windows console) strict stream raises on
    # the kind of characters the default persona emits → kills Textual's writer.
    reply = "A thought — be kind. \U0001f331"  # em-dash + emoji
    f = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")  # strict by default
    raised = False
    try:
        f.write(reply)
    except UnicodeEncodeError:
        raised = True
    assert raised, "expected the legacy console encoding to raise (the bug)"


def test_backslashreplace_never_raises():
    # The invariant the fix relies on: UTF-8 + backslashreplace encodes everything,
    # including a lone surrogate that even UTF-8 'strict' would reject.
    f = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="backslashreplace")
    f.write("A thought — be kind. \U0001f331")
    f.write("partial-token\udca0end")  # lone surrogate — strict utf-8 would raise
    # no exception == pass


def test_resilient_textio_write_never_raises():
    # THE core invariant: wrapping a stream whose write() raises must NOT propagate —
    # this is what stops Textual's no-except writer thread from dying.
    proxy = _ResilientTextIO(_ExplodingStream())
    proxy.write("A thought — be kind. \U0001f331")  # would raise on the raw stream
    proxy.write("partial\udca0token")               # lone surrogate
    proxy.flush()                                    # raises on the raw stream too
    # no exception == pass


def test_resilient_textio_delegates_and_passes_through_good_writes():
    real = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="backslashreplace")
    proxy = _ResilientTextIO(real)
    proxy.write("ok")
    assert proxy.isatty() is False        # delegated attribute
    assert proxy.encoding == "utf-8"      # delegated attribute


def test_textual_style_writer_loop_survives_bad_writes_when_wrapped():
    # Faithful model of Textual's writer thread (bounded queue; get → write → flush;
    # NO exception handling). With the raw exploding stream it dies on item 1, the
    # queue fills past maxsize, and producers block forever (the freeze). Wrapped in
    # _ResilientTextIO it can't die, so it drains > maxsize items and joins cleanly.
    import queue
    import threading

    q: "queue.Queue[str | None]" = queue.Queue(30)  # Textual's MAX_QUEUED_WRITES
    stream = _ResilientTextIO(_ExplodingStream())
    drained: list[str] = []

    def run() -> None:
        while True:
            text = q.get()
            if text is None:
                break
            stream.write(text)
            stream.flush()
            drained.append(text)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    for i in range(50):  # > maxsize: would block if the writer had died
        q.put(f"line {i} — \U0001f331\n")
    q.put(None)
    th.join(timeout=5)

    assert not th.is_alive(), "writer thread wedged/died — the freeze would occur"
    assert len(drained) == 50


def test_make_console_encoding_safe_is_failsafe():
    # Must never raise, regardless of how stdout is wrapped (pytest capture, pipe…).
    _make_console_encoding_safe()


# ── secondary hygiene: ML output silencing ──────────────────────────────────


def test_silence_ml_output_sets_quiet_env():
    for var in (
        "HF_HUB_DISABLE_PROGRESS_BARS",
        "TRANSFORMERS_VERBOSITY",
        "TOKENIZERS_PARALLELISM",
    ):
        os.environ.pop(var, None)

    _silence_ml_output()

    assert os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] == "1"
    assert os.environ["TRANSFORMERS_VERBOSITY"] == "error"
    assert os.environ["TOKENIZERS_PARALLELISM"] == "false"


def test_silence_llama_cpp_logging_is_safe_and_idempotent():
    _silence_llama_cpp_logging()
    _silence_llama_cpp_logging()

    import ziro.guardrails.backends as backends

    assert backends._LLAMA_LOG_SILENCED is True
