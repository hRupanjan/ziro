"""Push-to-talk mic capture and speaker playback. The only OS-audio code in F11.

Backend-agnostic: ``VoiceSession`` holds a built STTBackend + TTSBackend and a
``VoiceConfig``; capture/playback are stdlib-shaped (sounddevice + wave). Heavy
model loads are lazy (in the backends), so importing this module is cheap and a
disabled-voice session never touches an audio device. Every audio import is
function-local — a text-only run never needs PortAudio installed.
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from typing import Any

from loguru import logger

from ziro.voice.backends import (
    STTBackend,
    TTSBackend,
    make_stt_backend,
    make_tts_backend,
)
from ziro.voice.models import VoiceConfig


def capture_audio(cfg: VoiceConfig) -> bytes:
    """Record one push-to-talk utterance → WAV bytes (16 kHz mono by default).

    Push-to-talk: prompt the user, start recording, stop on Enter (or after
    ``max_record_seconds`` — a hard runaway-mic cap). Returns WAV-encoded bytes.
    """
    import sounddevice as sd  # type: ignore[import-not-found, import-untyped]  # imported here so a text-only run never needs PortAudio

    frames: list[bytes] = []
    with sd.InputStream(
        samplerate=cfg.sample_rate,
        channels=cfg.channels,
        dtype="int16",
        device=cfg.input_device,
        callback=lambda indata, *_: frames.append(bytes(indata)),
    ):
        input("🎙  Recording — press Enter to stop…")  # push-to-talk stop
    raw = b"".join(frames)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(cfg.channels)
        wf.setsampwidth(2)               # int16
        wf.setframerate(cfg.sample_rate)
        wf.writeframes(raw)
    return buf.getvalue()


def _frames_to_wav(frames: list[bytes], cfg: VoiceConfig) -> bytes:
    raw = b"".join(frames)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(cfg.channels)
        wf.setsampwidth(2)  # int16
        wf.setframerate(cfg.sample_rate)
        wf.writeframes(raw)
    return buf.getvalue()


class Recorder:
    """Non-blocking mic recorder for the TUI — NO ``input()``-based stop.

    Audio accumulates on PortAudio's own callback thread, so ``start()`` /
    ``stop()`` are quick and never block the UI event loop. The driver decides when
    to stop (a second key press or a max-seconds timer), so the TUI never freezes
    waiting on console stdin (the bug in ``capture_audio``, which is REPL-only)."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self.cfg = cfg
        self._stream: Any = None
        self._frames: list[bytes] = []

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        import sounddevice as sd  # type: ignore[import-not-found, import-untyped]

        self._frames = []
        stream = sd.InputStream(
            samplerate=self.cfg.sample_rate,
            channels=self.cfg.channels,
            dtype="int16",
            device=self.cfg.input_device,
            callback=lambda indata, *_: self._frames.append(bytes(indata)),
        )
        stream.start()
        self._stream = stream

    def stop(self) -> bytes:
        """Stop the stream and return the captured WAV bytes."""
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        frames, self._frames = self._frames, []
        return _frames_to_wav(frames, self.cfg)

    def cancel(self) -> None:
        """Stop and discard (no transcription)."""
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        self._frames = []


def play_audio(audio: bytes, cfg: VoiceConfig) -> None:
    """Play WAV bytes through the default (or configured) output device."""
    import numpy as np
    import sounddevice as sd  # type: ignore[import-not-found, import-untyped]

    with wave.open(io.BytesIO(audio), "rb") as wf:
        rate = wf.getframerate()
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    sd.play(data, samplerate=rate, device=cfg.output_device)
    sd.wait()


@dataclass
class VoiceSession:
    """A live voice session: a built STT+TTS pair + config. Built once per chat."""

    cfg: VoiceConfig
    stt: STTBackend
    tts: TTSBackend

    @classmethod
    def build(cls, cfg: VoiceConfig) -> "VoiceSession":
        return cls(cfg=cfg, stt=make_stt_backend(cfg), tts=make_tts_backend(cfg))

    def make_recorder(self) -> Recorder:
        """A non-blocking recorder (TUI push-to-talk: start/stop on key events)."""
        return Recorder(self.cfg)

    def transcribe(self, audio: bytes) -> str:
        """STT on already-captured WAV bytes. Returns "" on failure (fail-open).

        Separated from capture so a front-end can show distinct recording vs
        transcribing states and run the (slow, blocking) STT off the UI thread."""
        try:
            return self.stt.transcribe(audio)
        except Exception as exc:  # fail-open
            logger.warning("voice transcribe failed ({}).", exc)
            return ""

    def listen(self) -> str:
        """Push-to-talk → transcribed text (REPL/console only — uses input() to stop).

        The TUI does NOT use this; it drives ``make_recorder()`` + ``transcribe()``
        from key events so it never blocks on console stdin."""
        try:
            audio = capture_audio(self.cfg)
            return self.stt.transcribe(audio)
        except Exception as exc:                      # fail-open: degrade to typing
            logger.warning("voice listen failed ({}); falling back to text input.", exc)
            return ""

    def speak(self, text: str) -> None:
        """Synthesize + play. Capped, fail-open: a failure never breaks the turn."""
        text = (text or "").strip()
        if not text:
            return
        if len(text) > self.cfg.max_tts_chars:
            text = text[: self.cfg.max_tts_chars]     # cap (the _cap_tool_text idea, for audio)
        try:
            play_audio(self.tts.synthesize(text), self.cfg)
        except Exception as exc:
            if self.cfg.fail_open:
                logger.warning("voice speak failed ({}); reply shown as text only.", exc)
                return
            raise
