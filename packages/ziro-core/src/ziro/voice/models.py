"""Policy model for F11 Voice I/O.

``VoiceConfig`` is loaded from a per-agent ``voice_policy.yaml`` (mirrors
``ShellConfig`` / ``WebFetchConfig``). A missing file yields ``VoiceConfig()`` —
``enabled=False`` — so voice is never silently active. The validator only enforces
cloud-key presence when ``enabled`` (you can stage a cloud config before flipping
it on).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator

# Provider selectors. "local" needs the voice-local dependency group; the cloud
# variants need an API key (read from an env var named by *_api_key_env).
STTKind = Literal["local", "cloud_openai", "cloud_deepgram"]
TTSKind = Literal["local", "cloud_openai", "cloud_elevenlabs"]


class VoiceConfig(BaseModel):
    # Master switch. Default OFF — the mere presence of voice_policy.yaml does not
    # enable it. No file ⇒ VoiceConfig() ⇒ enabled=False ⇒ no mic, no playback.
    enabled: bool = False

    # --- STT (speech → text) ---
    stt_backend: STTKind = "local"
    stt_model: str = "base"          # faster-whisper size (tiny/base/small/...) or cloud model id
    stt_language: str | None = None  # None → auto-detect; pin (e.g. "en") for speed/accuracy
    stt_api_key_env: str = "OPENAI_API_KEY"  # cloud only; never the key itself
    stt_base_url: str | None = None  # cloud only (OpenAI-compatible / Deepgram endpoint)

    # --- TTS (text → speech) ---
    tts_backend: TTSKind = "local"
    tts_model: str = "en_US-amy-medium"  # Piper voice id, or cloud voice/model id
    tts_voice: str | None = None         # cloud voice name (e.g. OpenAI "alloy", ElevenLabs voice id)
    tts_api_key_env: str = "OPENAI_API_KEY"
    tts_base_url: str | None = None

    # --- capture (push-to-talk) ---
    sample_rate: int = 16_000        # Whisper expects 16 kHz mono
    channels: int = 1
    max_record_seconds: float = 60.0  # hard cap on a single utterance (DoS / runaway mic guard)
    input_device: int | None = None   # None → system default mic; pin an index for portability
    output_device: int | None = None  # None → system default speaker

    # --- safety / hygiene ---
    # Cap synthesized text so a 10k-token reply can't tie up the speaker for minutes
    # (the _cap_tool_text philosophy, applied to audio).
    max_tts_chars: int = 4_000
    # Speak guardrail refusals too (so a blocked turn isn't silently audio-dropped).
    speak_refusals: bool = True
    # Degrade to text-only (with a notice) instead of raising on backend failure.
    fail_open: bool = True

    @model_validator(mode="after")
    def _check(self) -> "VoiceConfig":
        if not self.enabled:
            return self
        if self.stt_backend != "local" and not self.stt_api_key_env:
            raise ValueError("cloud STT requires stt_api_key_env (env var name holding the key).")
        if self.tts_backend != "local" and not self.tts_api_key_env:
            raise ValueError("cloud TTS requires tts_api_key_env (env var name holding the key).")
        return self
