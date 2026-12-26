"""Pluggable STT / TTS backends for F11 Voice I/O.

``STTBackend`` / ``TTSBackend`` are ``@runtime_checkable`` protocols — the swap-by-
config contract, the voice analogue of the guardrails ``make_backend`` factory.
Two implementations each: a local one (``FasterWhisperSTT`` / ``PiperTTS``, behind
the ``voice-local`` dependency group) and a cloud one (``CloudSTT`` / ``CloudTTS``
over ``httpx``).

CRITICAL: every heavy import (faster_whisper, piper, numpy, httpx) is **function-
local**, never at module top. Importing this module is therefore cheap and safe
even when none of those packages are installed; the model weights load on first
use behind ``_MODEL_CACHE`` (the ``_PIPELINE_CACHE`` discipline from
``ziro/guardrails/backends.py``), never at import.
"""

from __future__ import annotations

import io
import wave
from typing import Any, Protocol, runtime_checkable

from loguru import logger
from pydantic import SecretStr

from ziro.secrets import get_secret
from ziro.voice.models import VoiceConfig

# Module-level lazy cache for heavy local models — the _PIPELINE_CACHE discipline
# from guardrails/backends.py. Keyed by (kind, model) so a process loads each
# Whisper / Piper voice at most once, on first use, never at import.
_MODEL_CACHE: dict[str, Any] = {}


# --- protocols (the swap-by-config contract) ---

@runtime_checkable
class STTBackend(Protocol):
    def transcribe(self, audio: bytes) -> str: ...


@runtime_checkable
class TTSBackend(Protocol):
    def synthesize(self, text: str) -> bytes: ...


# --- local STT: faster-whisper (needs the voice-local group) ---

class FasterWhisperSTT:
    """CPU-local speech-to-text via faster-whisper. Lazy model load + cache."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self._cfg = cfg

    def _model(self) -> Any:
        key = f"whisper:{self._cfg.stt_model}"
        if key not in _MODEL_CACHE:
            try:
                from faster_whisper import WhisperModel  # type: ignore[import-not-found, import-untyped]
            except ImportError as e:
                raise RuntimeError(
                    "Install the voice-local group: uv sync --group voice-local"
                ) from e
            _MODEL_CACHE[key] = WhisperModel(
                self._cfg.stt_model, device="cpu", compute_type="int8"
            )
        return _MODEL_CACHE[key]

    def transcribe(self, audio: bytes) -> str:
        # faster-whisper accepts a file-like / ndarray; decode the captured WAV bytes.
        import numpy as np

        with wave.open(io.BytesIO(audio), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        samples = np.frombuffer(frames, dtype=np.int16).astype("float32") / 32768.0
        segments, _ = self._model().transcribe(
            samples, language=self._cfg.stt_language, vad_filter=False
        )
        return " ".join(seg.text for seg in segments).strip()


# --- local TTS: Piper (needs the voice-local group) ---

class PiperTTS:
    """CPU-local text-to-speech via Piper. Returns WAV bytes."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self._cfg = cfg

    def _voice(self) -> Any:
        key = f"piper:{self._cfg.tts_model}"
        if key not in _MODEL_CACHE:
            try:
                from piper import PiperVoice  # type: ignore[import-not-found, import-untyped]
            except ImportError as e:
                raise RuntimeError(
                    "Install the voice-local group: uv sync --group voice-local"
                ) from e
            _MODEL_CACHE[key] = PiperVoice.load(self._cfg.tts_model)
        return _MODEL_CACHE[key]

    def synthesize(self, text: str) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            # piper-tts >= 1.3: synthesize() yields AudioChunks; synthesize_wav()
            # writes to the wave file and sets its format (channels/rate/width).
            self._voice().synthesize_wav(text, wf)
        return buf.getvalue()


# --- cloud STT / TTS: OpenAI-compatible / Deepgram / ElevenLabs over httpx ---

class CloudSTT:
    """OpenAI-/Deepgram-style transcription endpoint. Key from env (never inline)."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self._cfg = cfg

    def transcribe(self, audio: bytes) -> str:
        import httpx

        key = SecretStr(get_secret(self._cfg.stt_api_key_env))  # SecretStr like guardrails
        url = self._cfg.stt_base_url or "https://api.openai.com/v1/audio/transcriptions"
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {key.get_secret_value()}"},
            files={"file": ("speech.wav", audio, "audio/wav")},
            data={"model": self._cfg.stt_model},
            timeout=60.0,
        )
        resp.raise_for_status()
        return resp.json().get("text", "").strip()


class CloudTTS:
    """OpenAI-/ElevenLabs-style synthesis endpoint. Returns audio bytes."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self._cfg = cfg

    def synthesize(self, text: str) -> bytes:
        import httpx

        key = SecretStr(get_secret(self._cfg.tts_api_key_env))
        url = self._cfg.tts_base_url or "https://api.openai.com/v1/audio/speech"
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {key.get_secret_value()}"},
            json={
                "model": self._cfg.tts_model,
                "voice": self._cfg.tts_voice or "alloy",
                "input": text,
            },
            timeout=60.0,
        )
        resp.raise_for_status()
        return resp.content


# --- factories: the single swap point (mirror make_backend) ---

def make_stt_backend(cfg: VoiceConfig) -> STTBackend:
    if cfg.stt_backend == "local":
        return FasterWhisperSTT(cfg)
    return CloudSTT(cfg)          # cloud_openai / cloud_deepgram differ by base_url + model


def make_tts_backend(cfg: VoiceConfig) -> TTSBackend:
    if cfg.tts_backend == "local":
        return PiperTTS(cfg)
    return CloudTTS(cfg)          # cloud_openai / cloud_elevenlabs differ by base_url + voice
