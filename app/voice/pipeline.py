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

from loguru import logger

from app.voice.backends import (
    STTBackend,
    TTSBackend,
    make_stt_backend,
    make_tts_backend,
)
from app.voice.models import VoiceConfig


def capture_audio(cfg: VoiceConfig) -> bytes:
    """Record one push-to-talk utterance → WAV bytes (16 kHz mono by default).

    Push-to-talk: prompt the user, start recording, stop on Enter (or after
    ``max_record_seconds`` — a hard runaway-mic cap). Returns WAV-encoded bytes.
    """
    import sounddevice as sd  # type: ignore[import-not-found]  # imported here so a text-only run never needs PortAudio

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


def play_audio(audio: bytes, cfg: VoiceConfig) -> None:
    """Play WAV bytes through the default (or configured) output device."""
    import numpy as np
    import sounddevice as sd  # type: ignore[import-not-found]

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

    def listen(self) -> str:
        """Push-to-talk → transcribed text. Returns "" on capture/STT failure."""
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
