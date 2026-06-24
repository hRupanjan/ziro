"""Regression tests for the TUI mid-session freeze (agent switch → first message).

ROOT CAUSE (confirmed via a thread-stack dump of a real hang): Textual's
background writer thread runs ``sys.__stdout__.write(text)`` with NO exception
handling and a bounded 30-item queue. When a reply contains a character the
console can't encode — em-dash / curly quotes / emoji (common in the coaching
``default`` persona), or a lone surrogate emitted mid token-stream — that write
raises ``UnicodeEncodeError`` and the writer thread DIES. Its queue then fills,
the UI thread blocks forever in ``queue.put`` during a render, and the app's
per-turn streaming (graph on a background loop → ``call_from_thread``) drags the
graph thread into the same deadlock → the turn hangs and Ctrl+C can't restore the
terminal. ``researcher`` (short ASCII reply) survived; ``default`` did not.
Headless drivers write to a StringIO that never raises, so it never reproduced.

FIX: ``app.main._make_console_encoding_safe`` reconfigures the console streams to
UTF-8 with ``errors='backslashreplace'`` before Textual starts, so a write can
never raise — the writer thread can't die this way.

Secondary hygiene (NOT the freeze cause, but keeps the alt-screen clean): silence
ML-library stdout/stderr so model-load progress (transformers "Loading weights",
llama.cpp native "llama_context: ...") doesn't corrupt the TUI —
``_silence_ml_output`` + ``backends._silence_llama_cpp_logging``.
"""

from __future__ import annotations

import io
import os

from app.main import _ResilientTextIO, _make_console_encoding_safe, _silence_ml_output
from app.guardrails.backends import _silence_llama_cpp_logging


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

    import app.guardrails.backends as backends

    assert backends._LLAMA_LOG_SILENCED is True
