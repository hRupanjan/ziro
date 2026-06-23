# Voice Input & Output Plan

> **Roadmap:** F11 · Track E (Interface & UX) · Wave 2 · Size L. Soft deps:
> F2 Multimodal (audio content blocks), F14 Command System (`/voice` toggle),
> F12 CLI Revamp (TUI mic indicator) — **none hard-block**; voice degrades
> gracefully without them. **Touches `app/main.py` → must serialize with the other
> Track E features** (Commands → Voice/Queue → CLI Revamp).

## Context

DeepAgent is text-only at both entry points. The interactive driver reads a line
of text, builds a `HumanMessage`, invokes the graph, and renders the reply as
Markdown — all in one loop:

```python
# app/main.py:88 (read a line of text)
user_input = console.input("[bold green]You:[/bold green] ").strip()
...
# app/main.py:98-105 (build the human turn — text + F2 attachments)
clean_text, inline_paths = parse_attachments(user_input)
paths = (attach or []) + inline_paths
attach = None
if not clean_text and not paths:
    continue
human = build_human_message(clean_text, paths, active_model, attach_cfg)
...
# app/main.py:129-132 (render the final reply)
last_message = result["messages"][-1]
console.print("\n[bold cyan]Agent:[/bold cyan]")
console.print(Markdown(extract_text(last_message.content)))
```

The single-shot path is headless JSON and **out of scope** for voice — it has no
human at the terminal to speak or listen:

```python
# app/cli/chat_once.py:127-138 (JSON contract — voice never touches this)
last = result["messages"][-1]
return {
    "thread_id": thread_id,
    "reply": extract_text(last.content),
    ...
}
```

Voice is **interactive-only**. `chat_once` stays text-only by design (§ Non-Goals).

### The enabling observation

The voice feature **never enters the graph**. STT is the *producer* of the text
that already feeds `build_human_message` ([`app/main.py:105`](../../app/main.py)),
and TTS is the *consumer* of the text that already comes out of
`extract_text(last_message.content)` ([`app/main.py:131`](../../app/main.py)) —
which is exactly the text the **output guard** already emitted post-evaluation
([`app/guardrails/nodes.py:51-69`](../../app/guardrails/nodes.py)). This is the
voice analogue of the multimodal insight ("list-content messages are already a
tolerated shape — we just construct them"): here, **the turn boundary already
hands us a clean text string on both ends** — STT writes the string the loop
feeds in, TTS reads the string the loop renders out. We bracket the existing turn;
we never re-plumb it. No graph topology change, no `AgentState` field.

This is the same posture F2 Multimodal took (no `app/graph/` edit) and the same
config-gated, default-off, pluggable-backend posture F10 Shell took.

### Design decisions (locked with the user)

| # | Decision | Choice |
|---|---|---|
| 1 | Backend abstraction | **Pluggable protocols** — `STTBackend.transcribe(audio) -> str`, `TTSBackend.synthesize(text) -> audio`. Mirrors the guardrails `make_backend` swap-by-config factory ([`app/guardrails/backends.py:511-538`](../../app/guardrails/backends.py)). No provider hard-wired. |
| 2 | Shipped backends | **Two each.** STT: `faster-whisper` (local) + cloud (OpenAI / Deepgram). TTS: `piper` (local) + cloud (OpenAI / ElevenLabs). Provider chosen per-agent via `voice_policy.yaml`. |
| 3 | Capture mode | **Push-to-talk** — explicit start/stop (Enter-to-start, Enter-to-stop, or a `/voice` command toggle). **NOT** always-on VAD. VAD is a documented future opt-in, not in scope. |
| 4 | Default state | **OFF.** Missing/disabled `voice_policy.yaml` → `VoiceConfig(enabled=False)` → the voice surface is invisible (no mic capture, no playback). Mirrors F10 shell posture exactly. |
| 5 | Surface | **Interactive `main.py` only**, gated by a `--voice` flag and/or a `/voice` toggle (F14). `chat_once` is headless and stays text-only. |
| 6 | Local deps | Optional **`voice-local`** dependency group (like the documented `guardrails-local` group) so a text-only install carries no audio-model weight. |

### How it relates to existing work

- **F2 Multimodal** (soft) — F2 already builds an `image_url` content block from a
  disk file. The same `build_human_message` seam can, in a later phase, carry an
  `input_audio` block so a vision/audio model transcribes server-side; for now STT
  is **client-side** and feeds plain text into the existing `text` path. No
  dependency — voice ships without F2.
- **F14 Command System** (soft) — `/voice on|off` is the natural toggle. Until F14
  lands, the `--voice` CLI flag is the toggle and a minimal inline `/voice` check
  in the loop is enough. No dependency.
- **F12 CLI Revamp** (soft) — a Rich TUI can render a live "🎙 listening…"
  indicator. Until then a one-line Rich status print suffices. No dependency.
- **Guardrails** — TTS reads the **post-`output_guard`** text
  ([`app/guardrails/nodes.py:51-69`](../../app/guardrails/nodes.py)): a refusal is
  spoken just like any other reply, so a blocked turn is never *silently* dropped
  from the audio channel. STT output is plain text and flows through `input_guard`
  unchanged (the spoken words are guarded exactly as typed words would be).

## Goals / Non-Goals

**Goals**
- Capture microphone audio in **push-to-talk** mode, transcribe it to text via a
  configured `STTBackend`, and feed that text into the **existing**
  `build_human_message` → `graph.ainvoke` path.
- Synthesize the final assistant reply (the post-output-guard text) to audio via a
  configured `TTSBackend` and play it back through the default output device.
- **Pluggable backends** — `STTBackend` / `TTSBackend` protocols with **two
  implementations each** (local + cloud), selected per-agent by config, swappable
  with **no code change**. Mirror the guardrails `make_backend` factory.
- **Default OFF** — no `voice_policy.yaml` (or `enabled: false`) ⇒ zero voice
  behaviour, zero overhead, the `--voice` flag a no-op with a clear notice.
- **Lazy, cold-start-safe local models** — load the Whisper / Piper model on first
  use behind a module cache (the `_PIPELINE_CACHE` discipline from
  [`app/guardrails/backends.py:36-49`](../../app/guardrails/backends.py) and the
  spaCy/Llama-Guard download in [`app/cli/startup.py`](../../app/cli/startup.py)),
  never at import.
- **Secret hygiene for cloud keys** — read the API key from an env var named in
  config (`api_key_env`), never inline it; reuse the `SecretStr` /
  `os.getenv(cfg.api_key_env, ...)` pattern from the guardrails cloud backend
  ([`app/guardrails/backends.py:526`](../../app/guardrails/backends.py)).

**Non-Goals (this iteration)**
- **No always-on VAD / wake word.** Push-to-talk only. Continuous voice-activity
  detection is a documented future opt-in (§ Risks), not built now.
- **No headless voice.** `chat_once` stays text-only JSON
  ([`app/cli/chat_once.py:127-138`](../../app/cli/chat_once.py)); there is no
  terminal human to speak/listen, and the JSON contract must not change.
- **No graph-topology change.** `app/graph/graph.py`, `app/graph/nodes.py`, and
  `AgentState` are untouched (Track-E guarantee; mirrors F2).
- **No server-side STT via the model** (`input_audio` content block) this
  iteration — that is a Phase 4 hook on the F2 content path.
- **No diarization, no speaker ID, no audio file transcription tool.** Mic in /
  speaker out for the live interactive loop only.
- **No streaming TTS** in Phase 1 (batch synth of the whole reply). Streaming
  chunked synth alongside the token stream is Phase 3.

## Key Abstraction: `STTBackend` / `TTSBackend` protocols + `VoiceConfig`

Two `Protocol`s and a config dataclass — the voice analogue of the guardrails
backend protocol. The pipeline body is dumb: it captures audio, hands it to the
configured STT backend, and (after the turn) hands the reply text to the configured
TTS backend for playback. **Every provider decision lives behind the protocol**;
**a `make_stt_backend` / `make_tts_backend` factory is the swap point** (exactly
`make_backend` at [`app/guardrails/backends.py:511`](../../app/guardrails/backends.py)).

```
voice_policy.yaml
   └─► VoiceConfig (Pydantic, default OFF)
         ├─► make_stt_backend(cfg) -> STTBackend   ── local: FasterWhisperSTT
         │                                          └─ cloud: CloudSTT (OpenAI/Deepgram)
         └─► make_tts_backend(cfg) -> TTSBackend   ── local: PiperTTS
                                                    └─ cloud: CloudTTS (OpenAI/ElevenLabs)

STTBackend.transcribe(audio: bytes) -> str          # audio (PCM/WAV bytes) → text
TTSBackend.synthesize(text: str)    -> bytes         # text → audio (WAV/PCM bytes)
```

```python
# app/voice/backends.py — the swap-by-config surface (mirrors make_backend)
from typing import Protocol, runtime_checkable

@runtime_checkable
class STTBackend(Protocol):
    def transcribe(self, audio: bytes) -> str: ...

@runtime_checkable
class TTSBackend(Protocol):
    def synthesize(self, text: str) -> bytes: ...
```

The protocols are the contract; the pipeline (`app/voice/pipeline.py`) owns mic
capture and speaker playback and **never imports a concrete provider** — it asks
the factory for `STTBackend` / `TTSBackend` and calls the two methods. Swapping
`stt_backend: local` → `stt_backend: cloud_openai` in YAML changes the
implementation with no code edit, exactly as a guardrail backend swaps.

## Architecture

No graph edges change. Voice brackets the **existing** turn entirely upstream of
`graph.ainvoke` (STT) and downstream of the rendered reply (TTS):

```
        ┌──────────────────────── voice layer (NEW, interactive-only) ───────────────────────┐
        │                                                                                     │
 push-  │  capture_audio()  ──►  STTBackend.transcribe(audio) ──► text                        │
 to-    │  (sounddevice mic,        (faster-whisper | cloud)         │                        │
 talk   │   start/stop)                                              ▼                        │
        │                                          parse_attachments + build_human_message    │  HumanMessage
        └───────────────────────────────────────────────────────────────────────────────────┘──────┐
                                                                                                       ▼
 START → [input_guard]? → [compaction]? → agent → … → [output_guard]? → END        (UNCHANGED graph)
                                                            │
                                                            ▼ extract_text(last.content)  (the spoken-back string)
        ┌───────────────────────────────────────────────────────────────────────────────────┐
        │  reply text ──► TTSBackend.synthesize(text) ──► audio ──► play_audio() (speaker)     │
        │                  (piper | cloud)                                                     │
        └───────────────────────────────────────────────────────────────────────────────────┘
```

- **Input side.** When voice is enabled and active, the loop calls
  `capture_audio()` (push-to-talk: prompt, record until the user stops) instead of
  `console.input(...)` at [`app/main.py:88`](../../app/main.py). The captured bytes
  go to `STTBackend.transcribe` → a text string that **replaces `user_input`** and
  flows into the *unchanged* `parse_attachments` / `build_human_message` path at
  [`app/main.py:98-105`](../../app/main.py). A spoken `"img screenshot dot png ..."`
  is just text; `/img` directives still work if spoken/typed. The empty-input guard
  ([`app/main.py:102`](../../app/main.py)) treats an empty transcription as a
  no-op continue (same as an empty typed line).
- **Output side.** After the reply is rendered
  ([`app/main.py:129-132`](../../app/main.py)), if voice is enabled the loop hands
  `extract_text(last_message.content)` — the **post-output-guard** text — to
  `TTSBackend.synthesize` → audio → `play_audio()`. A refusal is read back like any
  reply. Synthesis/playback failures degrade to text-only with a one-line notice;
  they never crash the turn.
- **Toggle.** `--voice` sets the initial state; a `/voice` command (typed, or
  via F14) flips it mid-session. With voice off the loop behaves byte-for-byte as
  today (capture via `console.input`, no playback).

## State changes

**None.** `AgentState` is untouched — voice never crosses the graph boundary, so
there is no message, channel, or reducer to add. Audio bytes live only inside the
`main.py` loop and `app/voice/pipeline.py`; the only thing that enters the graph is
the **same plain-text `HumanMessage`** the typed path already builds, and the only
thing voice consumes is the **same reply string** the loop already renders. This is
deliberate and is what keeps F11 off the shared `app/graph/state.py` contention
point (the same guarantee F2 made). Mic/playback enable state is a local Python
variable in the loop (or an F14 command flag), not graph state.

## New / changed files

```
app/voice/
  __init__.py        # package marker (mirrors app/io/__init__.py one-liner)
  models.py          # VoiceConfig (Pydantic, default OFF) + STTKind/TTSKind literals
  backends.py        # STTBackend/TTSBackend Protocols; local + cloud impls;
                     #   make_stt_backend / make_tts_backend factories (mirror make_backend)
  pipeline.py        # capture_audio() (push-to-talk mic) + play_audio() (speaker);
                     #   VoiceSession wrapping a built STT+TTS pair, lazy-loaded
app/core/config.py             # CHANGED — load_voice_config() (mirror load_shell_config)
app/core/agent_profiles.py     # CHANGED — AgentProfile.load_voice_config() (per-file fallback)
app/main.py                    # CHANGED — --voice flag; capture→STT in, reply→TTS out; /voice toggle
app/agents/<agent_id>/voice_policy.yaml   # NEW per-agent — enabled + backends + model ids (default enabled:false)
pyproject.toml                 # CHANGED — optional [dependency-groups] voice-local + base sounddevice/httpx
tests/test_voice.py            # NEW
```

### `app/voice/__init__.py`

```python
"""Voice I/O: push-to-talk speech-in / speech-out around the interactive turn.

Pure I/O — no graph, no LLM call. STT produces the text that feeds the existing
build_human_message path; TTS consumes the post-output-guard reply text. Backends
are pluggable (STTBackend / TTSBackend protocols), selected by voice_policy.yaml,
and default OFF — a missing/disabled config makes the whole surface invisible.
"""
```

### `app/voice/models.py` — `VoiceConfig` (default OFF, mirrors `ShellConfig`)

```python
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
```

Like `ShellConfig`, an absent file resolves to `VoiceConfig()` (`enabled=False`).
**No file ⇒ no voice.** Identical degrade-to-default pattern as
`load_shell_config` / `load_webfetch_config`
([`app/core/config.py:172-186`](../../app/core/config.py)).

### `app/voice/backends.py` — protocols + impls + factory (mirrors `make_backend`)

```python
from __future__ import annotations

import io
import os
import wave
from typing import Any, Protocol, runtime_checkable

from loguru import logger
from pydantic import SecretStr

from app.voice.models import VoiceConfig

# Module-level lazy cache for heavy local models — the _PIPELINE_CACHE discipline
# from guardrails/backends.py:36-49. Keyed by (kind, model) so a process loads each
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

    def _model(self):
        key = f"whisper:{self._cfg.stt_model}"
        if key not in _MODEL_CACHE:
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise RuntimeError(
                    "Install the voice-local group: uv sync --group voice-local"
                ) from e
            _MODEL_CACHE[key] = WhisperModel(self._cfg.stt_model, device="cpu", compute_type="int8")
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

    def _voice(self):
        key = f"piper:{self._cfg.tts_model}"
        if key not in _MODEL_CACHE:
            try:
                from piper import PiperVoice
            except ImportError as e:
                raise RuntimeError(
                    "Install the voice-local group: uv sync --group voice-local"
                ) from e
            _MODEL_CACHE[key] = PiperVoice.load(self._cfg.tts_model)
        return _MODEL_CACHE[key]

    def synthesize(self, text: str) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self._voice().synthesize(text, wf)
        return buf.getvalue()


# --- cloud STT / TTS: OpenAI-compatible / Deepgram / ElevenLabs over httpx ---

class CloudSTT:
    """OpenAI-/Deepgram-style transcription endpoint. Key from env (never inline)."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self._cfg = cfg

    def transcribe(self, audio: bytes) -> str:
        import httpx
        key = SecretStr(os.getenv(self._cfg.stt_api_key_env, ""))  # SecretStr like guardrails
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
        key = SecretStr(os.getenv(self._cfg.tts_api_key_env, ""))
        url = self._cfg.tts_base_url or "https://api.openai.com/v1/audio/speech"
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {key.get_secret_value()}"},
            json={"model": self._cfg.tts_model, "voice": self._cfg.tts_voice or "alloy", "input": text},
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
```

`make_stt_backend` / `make_tts_backend` are the F11 analogue of
`make_backend` ([`app/guardrails/backends.py:511-538`](../../app/guardrails/backends.py)):
config in, a protocol-conforming object out. Adding a third provider is a new class
+ one factory branch — no caller changes.

### `app/voice/pipeline.py` — capture / playback (push-to-talk)

```python
"""Push-to-talk mic capture and speaker playback. The only OS-audio code in F11.

Backend-agnostic: VoiceSession holds a built STTBackend + TTSBackend and a
VoiceConfig; capture/playback are stdlib-shaped (sounddevice + wave). Heavy model
loads are lazy (in the backends), so importing this module is cheap and a
disabled-voice session never touches an audio device.
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass

from loguru import logger

from app.voice.backends import STTBackend, TTSBackend, make_stt_backend, make_tts_backend
from app.voice.models import VoiceConfig


def capture_audio(cfg: VoiceConfig) -> bytes:
    """Record one push-to-talk utterance → WAV bytes (16 kHz mono by default).

    Push-to-talk: prompt the user, start recording, stop on Enter (or after
    max_record_seconds — a hard runaway-mic cap). Returns WAV-encoded bytes.
    """
    import sounddevice as sd  # imported here so a text-only run never needs PortAudio

    frames: list = []
    with sd.InputStream(
        samplerate=cfg.sample_rate, channels=cfg.channels,
        dtype="int16", device=cfg.input_device,
        callback=lambda indata, *_: frames.append(bytes(indata)),
    ):
        input("🎙  Recording — press Enter to stop…")   # push-to-talk stop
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
    import sounddevice as sd
    import numpy as np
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
```

`VoiceSession.build` is called **once** in `main.py` after the profile resolves
(so backend objects — and their lazy model handles — are created once, not per
turn). `listen()` and `speak()` are the two seams the loop calls; both are
fail-open so a missing mic or a flaky cloud endpoint degrades to text rather than
crashing the session.

### `app/core/config.py` — loader (mirror `load_shell_config`)

```python
def load_voice_config(path: str | Path | None = None):
    """Load ``voice_policy.yaml`` → ``VoiceConfig`` (F11 Voice I/O).

    Mirrors ``load_shell_config()`` / ``load_webfetch_config()``: a missing file
    yields ``VoiceConfig()`` — ``enabled=False``. **No file ⇒ no voice.** Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_voice_config``.
    """
    from app.voice.models import VoiceConfig

    path = Path(path) if path is not None else Path("voice_policy.yaml")
    if not path.exists():
        return VoiceConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return VoiceConfig(**data)
```

Drops in beside `load_shell_config` ([`app/core/config.py:172-186`](../../app/core/config.py)) —
the five-loader symmetry (attachment / handoff / webfetch / shell / voice) holds.

### `app/core/agent_profiles.py` — `AgentProfile.load_voice_config()`

One method beside `load_shell_config` ([`app/core/agent_profiles.py:180-183`](../../app/core/agent_profiles.py)),
using the same `_resolve` per-file fallback ([`app/core/agent_profiles.py:86-92`](../../app/core/agent_profiles.py)):

```python
def load_voice_config(self) -> "VoiceConfig":
    from app.core.config import load_voice_config

    return load_voice_config(self._resolve("voice_policy.yaml"))
```

Plus the `TYPE_CHECKING` import beside the others
([`app/core/agent_profiles.py:39-50`](../../app/core/agent_profiles.py)):

```python
if TYPE_CHECKING:
    ...
    from app.voice.models import VoiceConfig
```

### `app/agents/<agent_id>/voice_policy.yaml`

```yaml
# DEFAULT for every agent: voice OFF. Presence of this file does not enable it;
# the operator must set enabled:true AND install the chosen backend(s).
enabled: false

# --- STT (speech → text) ---
stt_backend: local              # local | cloud_openai | cloud_deepgram
stt_model: base                 # faster-whisper size (tiny/base/small/medium) or cloud model id
stt_language: en                # null → auto-detect; pin for speed/accuracy
stt_api_key_env: OPENAI_API_KEY # cloud only — env var NAME, never the key itself
stt_base_url: null              # cloud only (OpenAI-compatible / Deepgram endpoint)

# --- TTS (text → speech) ---
tts_backend: local              # local | cloud_openai | cloud_elevenlabs
tts_model: en_US-amy-medium     # Piper voice id, or cloud model id
tts_voice: null                 # cloud voice name (OpenAI "alloy", ElevenLabs voice id)
tts_api_key_env: OPENAI_API_KEY
tts_base_url: null

# --- capture (push-to-talk) ---
sample_rate: 16000
channels: 1
max_record_seconds: 60          # hard cap on one utterance (runaway-mic guard)
input_device: null              # null → default mic; pin an index for portability
output_device: null             # null → default speaker

# --- safety / hygiene ---
max_tts_chars: 4000             # cap synthesized text (the _cap_tool_text idea, for audio)
speak_refusals: true            # read guardrail refusals back too (no silent audio drop)
fail_open: true                 # backend failure → text-only with a notice, never a crash
```

A missing file → `VoiceConfig()` (`enabled: false`). Per-file fallback to the
project root works identically to the other policies.

## Integration points (exact file:line refs)

### `app/main.py` (interactive loop — the only wiring site)

1. **Imports** (beside the F2 import at [`app/main.py:13`](../../app/main.py)):
   ```python
   from app.voice.pipeline import VoiceSession
   ```
2. **`--voice` flag** in `main()` argparse, next to `--attach`
   ([`app/main.py:144-149`](../../app/main.py)):
   ```python
   parser.add_argument(
       "--voice", action="store_true", default=False,
       help="Enable push-to-talk voice I/O (requires voice_policy.yaml enabled).",
   )
   ```
   Thread it through `chat(..., voice=args.voice)` ([`app/main.py:152-159`](../../app/main.py)),
   and add `voice: bool = False` to the `chat(...)` signature
   ([`app/main.py:22-27`](../../app/main.py)).
3. **Resolve + build the session once** beside `attach_cfg`
   ([`app/main.py:48-49`](../../app/main.py)):
   ```python
   voice_cfg = profile.load_voice_config()
   voice_on = voice and voice_cfg.enabled
   voice_session = VoiceSession.build(voice_cfg) if voice_on else None
   if voice and not voice_cfg.enabled:
       print("[voice] --voice given but voice_policy.yaml is disabled; staying text-only.")
   ```
   (Announce mode beside the `attach_cfg.enabled` banner at
   [`app/main.py:78-83`](../../app/main.py).)
4. **Input capture** at [`app/main.py:88`](../../app/main.py) — replace the single
   `console.input(...)` with a voice-or-text read:
   ```python
   if voice_on:
       user_input = voice_session.listen().strip()       # push-to-talk → STT
       if user_input:
           console.print(f"[dim]You (voice):[/dim] {user_input}")
       else:
           user_input = console.input("[bold green]You:[/bold green] ").strip()  # fallback
   else:
       user_input = console.input("[bold green]You:[/bold green] ").strip()
   ```
   The `/voice` toggle (interim, pre-F14) is a one-line check right after the read:
   ```python
   if user_input.lower() in ("/voice", "/voice on", "/voice off"):
       voice_on = voice_session is not None and not (user_input.endswith("off"))
       console.print(f"[dim]voice {'on' if voice_on else 'off'}[/dim]")
       continue
   ```
   The downstream `parse_attachments` / `build_human_message` / empty-input guard
   ([`app/main.py:98-105`](../../app/main.py)) are **unchanged** — `user_input` is
   plain text whether spoken or typed.
5. **Output playback** after the reply render at [`app/main.py:129-132`](../../app/main.py):
   ```python
   reply_text = extract_text(last_message.content)
   console.print("\n[bold cyan]Agent:[/bold cyan]")
   console.print(Markdown(reply_text))
   console.print()
   if voice_on:
       if result.get("guardrail_blocked") and not voice_cfg.speak_refusals:
           pass
       else:
           voice_session.speak(reply_text)               # post-output-guard text → TTS
   ```

### `app/cli/chat_once.py` (single-shot) — **no change**

Voice is interactive-only. The headless JSON path
([`app/cli/chat_once.py:127-138`](../../app/cli/chat_once.py)) has no terminal
human to speak/listen and its contract must stay stable. Document the exclusion in
a one-line comment near the message build
([`app/cli/chat_once.py:91-97`](../../app/cli/chat_once.py)); no `--voice` flag.

### Graph — **no changes**

- `app/graph/state.py` — no field, no reducer; voice never enters the graph.
- `app/graph/nodes.py` — untouched; TTS consumes the reply *after* `extract_text`
  in the loop, not inside a node.
- `app/graph/graph.py` — untouched (Track-E guarantee, mirrors F2).
- `app/guardrails/nodes.py` — untouched; TTS reads the post-`output_guard` string
  ([`:51-69`](../../app/guardrails/nodes.py)), so refusals are spoken, not dropped.

## Dependencies

| Dep | Type | Why |
|---|---|---|
| `sounddevice` | **Base** (new) | Cross-platform mic capture + speaker playback (PortAudio). Windows-first per the repo; wheels ship PortAudio. (Alt: `pyaudio` — heavier Windows build.) |
| `numpy` | Base | Already transitively present (faiss/torch); used to shape PCM frames. |
| `httpx` | Base | **Already a direct dep** ([`pyproject.toml:39`](../../pyproject.toml)) for `web_fetch`. Cloud STT/TTS reuse it — no new dep for cloud mode. |
| `faster-whisper` | **`voice-local` group** | Local STT. CPU int8; CTranslate2 backend. Heavy weights — opt-in only. |
| `piper-tts` | **`voice-local` group** | Local TTS. CPU; downloads a small voice model on first use. |
| Cloud STT/TTS (OpenAI / Deepgram / ElevenLabs) | **Operator-provided key** | Only when a `cloud_*` backend is selected. No Python SDK — plain `httpx` calls; key from `*_api_key_env`. |

```toml
# pyproject.toml — base deps (always installed): add sounddevice next to httpx (:39)
"sounddevice>=0.4",            # mic capture + speaker playback (voice I/O, F11)

# pyproject.toml — optional local-model group, mirrors the documented guardrails-local
[dependency-groups]
# ... existing dev = [...] (:53-58) ...
voice-local = [
    "faster-whisper>=1.0",     # local STT (CPU int8)
    "piper-tts>=1.2",          # local TTS (CPU)
]
```

`uv sync --group voice-local` installs the local backends (matching
`uv sync --group guardrails-local`). A text-only or cloud-only deployment carries
**no** Whisper/Piper weight. Cloud mode needs only the base install + an env key.

## Risks & mitigations

| Risk | Mitigation |
|------|-----------|
| **Local model size / cold-start latency** (Whisper/Piper load is slow + memory-heavy). | **Lazy load + module cache** (`_MODEL_CACHE`, the `_PIPELINE_CACHE` discipline at [`app/guardrails/backends.py:36-49`](../../app/guardrails/backends.py)); never load at import. First spoken turn pays the load once; later turns are warm. An optional `app/cli/startup.py` warm-download step mirrors the spaCy/Llama-Guard prefetch ([`app/cli/startup.py:8-32`](../../app/cli/startup.py)). |
| **Mic / audio-device portability** (PortAudio index differences, no default device, headless CI). | **Windows-first** per the repo; `sounddevice` ships PortAudio wheels. `input_device` / `output_device` are pin-able indices in config. Capture/playback are **fail-open** (`VoiceSession.listen/speak`): no device ⇒ fall back to typed input / text-only output with a notice. CI never touches a device (backends mocked). |
| **Latency budget** (record → STT → turn → TTS → play is serial). | Phase 1 is batch (simplest, correct). Push-to-talk hides STT latency behind the user's own stop action. **Phase 3** streams TTS chunks alongside the token stream where the backend supports it (`stt_language` pin + a small Whisper size also cut STT time). |
| **Cloud secret handling** (an API key leaking into logs/transcripts). | Key is **read from an env var named in config** (`*_api_key_env`), never inlined; wrapped in `SecretStr` (the guardrails cloud pattern at [`app/guardrails/backends.py:526`](../../app/guardrails/backends.py)). The same env-scrub discipline F10 applies to shell child env applies here — the key never appears in `voice_policy.yaml` or the message stream. |
| **Runaway mic / huge utterance** (a stuck stream records forever). | `max_record_seconds` hard-caps a single capture; push-to-talk requires an explicit stop. `max_tts_chars` caps synthesized text so a long reply can't tie up the speaker (the `_cap_tool_text` idea for audio). |
| **Mis-transcription steering the agent** (STT error → wrong/unsafe instruction). | The transcribed text flows through the **unchanged `input_guard`** — spoken words are guarded exactly as typed words. The echoed `You (voice): …` line lets the user catch a bad transcription before the turn proceeds. |
| **Silent refusal in the audio channel** (a blocked turn says nothing aloud). | `speak_refusals: true` reads the guardrail refusal back; the post-`output_guard` text is what TTS receives, so a refusal is spoken like any reply. |
| **Backend swap breaks the loop** (a new provider with a different shape). | The `STTBackend` / `TTSBackend` **protocols** are the contract; the pipeline only calls `transcribe` / `synthesize`. A new provider is a class + one factory branch (mirrors `make_backend`); the loop never changes. |
| **Default-on regression** (voice accidentally active). | **Default OFF** — `VoiceConfig().enabled == False`; `--voice` without an enabled policy is an announced no-op. With voice off the loop is byte-for-byte today's behaviour (zero device access, zero import of audio libs). |

## Acceptance criteria

1. **Default off.** With no `voice_policy.yaml` (or `enabled:false`), `--voice` is
   an announced no-op, no audio device is opened, no `sounddevice` / Whisper / Piper
   import occurs, and the loop behaves exactly as today.
2. **Spoken round-trip.** With voice enabled (local backends),
   `python -m app.main --user u --voice` lets the user push-to-talk a question; it
   is transcribed (echoed as `You (voice): …`), answered by the agent, and the reply
   is **read back aloud**.
3. **Backend swap, no code change.** Flipping `stt_backend`/`tts_backend` from
   `local` to a `cloud_*` value in `voice_policy.yaml` (with the key env set) routes
   transcription/synthesis through the cloud backend with **zero** Python edits.
4. **Headless untouched.** `chat_once` has no `--voice` flag; its JSON contract
   ([`app/cli/chat_once.py:127-138`](../../app/cli/chat_once.py)) is byte-identical.
5. **No graph change.** `git diff` touches no file under `app/graph/`; `mypy .` is
   clean; existing guardrail/compaction/multimodal tests pass unchanged.
6. **Refusal is spoken.** A guardrail-blocked turn is read back (when
   `speak_refusals:true`), never silently dropped from the audio channel.
7. **Fail-open.** With no microphone (or a cloud endpoint down), `listen()` falls
   back to typed input and `speak()` degrades to text-only — each with a one-line
   notice, no crash.
8. **Capped.** A reply over `max_tts_chars` is truncated before synthesis; a capture
   over `max_record_seconds` stops at the cap.
9. **Secret hygiene.** The cloud key is read from `*_api_key_env` (wrapped in
   `SecretStr`) and never appears in config, logs, or the message stream.
10. **Lazy load.** The Whisper/Piper model loads on the **first** spoken turn (and
    is cached), not at import; a disabled-voice process never imports them.

## Testing

`tests/test_voice.py` — all offline (no mic, no speaker, no network, no model
download). Real OS-audio and model paths are exercised only in a manual smoke.

- **`VoiceConfig`** — defaults (`enabled=False`, `stt_backend="local"`); the
  validator raises when a `cloud_*` backend has an empty `*_api_key_env` **and**
  `enabled`; a disabled config skips the validator. `load_voice_config()` returns
  `VoiceConfig()` on a missing file and honours overrides;
  `AgentProfile.load_voice_config()` resolves per-agent then root (the `_resolve`
  fallback at [`app/core/agent_profiles.py:86-92`](../../app/core/agent_profiles.py)).
- **Factory swap** — `make_stt_backend`/`make_tts_backend` return the local class
  for `local` and the cloud class for `cloud_*`; both returned objects satisfy
  `isinstance(obj, STTBackend)` / `TTSBackend` (`@runtime_checkable`).
- **`VoiceSession` with mock backends** — inject a stub `STTBackend` returning a
  fixed string and a stub `TTSBackend` returning fixed bytes; assert `listen()`
  yields the string and `speak()` calls `play_audio` (monkeypatched) with those
  bytes. `speak()` truncates text over `max_tts_chars`. `listen()`/`speak()` swallow
  a raising backend (fail-open) and log, returning `""` / `None`.
- **Cloud backends (mocked httpx)** — `CloudSTT.transcribe` posts to the configured
  `stt_base_url` with the key from `*_api_key_env` and parses `{"text": ...}`;
  `CloudTTS.synthesize` returns `resp.content`. Assert the key is read from the env
  var (set a sentinel) and **never** logged.
- **Capture WAV shaping** — monkeypatch `sounddevice` and `input`; assert
  `capture_audio` produces valid WAV bytes at `sample_rate`/`channels` and that the
  recorded frames round-trip through `wave`.
- **`main.py` wiring (no real audio)** — monkeypatch `VoiceSession.build` to a stub;
  assert (a) `--voice` with a disabled policy prints the no-op notice and uses
  `console.input`; (b) `--voice` with an enabled policy calls `listen()` for input
  and `speak()` after the reply; (c) an empty transcription falls back to typed
  input; (d) the `/voice off` toggle disables playback mid-loop.
- **Lazy load** — assert importing `app.voice.backends` does **not** import
  `faster_whisper` / `piper` (no model construction until `_model()`/`_voice()` is
  called); `_MODEL_CACHE` holds at most one entry per `(kind, model)`.
- **No-regression** — run the existing graph / multimodal suites green; confirm
  `git diff` touches no `app/graph/` file.
- **Verification gate** — `mypy .` + the suite, plus one **manual smoke** on
  Windows: a spoken question answered and read back with the local backends, then a
  repeat with a `cloud_openai` backend (key in env) — no code change between runs.

## Phased task checklist

**Phase 1 — Core voice path (the shippable slice; local backends, batch).**
- [ ] `app/voice/__init__.py` + `app/voice/models.py` (`VoiceConfig`, default OFF,
      validator) + `app/voice/backends.py` (`STTBackend`/`TTSBackend` protocols,
      `FasterWhisperSTT`, `PiperTTS`, `make_stt_backend`/`make_tts_backend`).
- [ ] `app/voice/pipeline.py` — `capture_audio` (push-to-talk), `play_audio`,
      `VoiceSession` (lazy, fail-open).
- [ ] `load_voice_config()` in `app/core/config.py` +
      `AgentProfile.load_voice_config()` in `app/core/agent_profiles.py` (+ the
      `TYPE_CHECKING` import).
- [ ] `app/agents/<id>/voice_policy.yaml` template (`enabled:false`) for the shipped
      agents; an opt-in example (`default` or `researcher`) documented but off.
- [ ] Wire `app/main.py`: `--voice` flag, build `VoiceSession` once, capture→STT in,
      reply→TTS out, interim `/voice` toggle, disabled-flag notice.
- [ ] `pyproject.toml`: add base `sounddevice`; add the `voice-local`
      dependency group (`faster-whisper`, `piper-tts`).
- [ ] `tests/test_voice.py` (config / factory / session / capture / wiring, all
      mocked). `mypy .` clean.

**Phase 2 — Cloud backends + secret hygiene.**
- [ ] `CloudSTT` / `CloudTTS` over `httpx` (OpenAI-compatible + Deepgram +
      ElevenLabs via `*_base_url` / `*_model` / `*_voice`); key from `*_api_key_env`
      in `SecretStr`.
- [ ] Cloud-backend tests with mocked `httpx`; assert the key is env-sourced and
      never logged.
- [ ] Optional `app/cli/startup.py` warm-download for the local Whisper/Piper model
      (mirrors the spaCy/Llama-Guard prefetch).
- [ ] Manual smoke: local↔cloud swap by config only.

**Phase 3 — Latency & ergonomics.**
- [ ] Streaming TTS: synthesize + play reply chunks alongside the token stream where
      the backend supports it (gate vs batch by a `stream` config flag).
- [ ] F14 integration: replace the interim inline `/voice` check with a real
      `/voice on|off` command once the Command System lands.
- [ ] F12 integration: a Rich-TUI mic indicator ("🎙 listening…") once the CLI
      Revamp lands; until then a one-line status print.

**Phase 4 — Beyond client-side STT (hooks, not built now).**
- [ ] Server-side audio: an `input_audio` content block via the F2
      `build_human_message` seam so a multimodal model transcribes in-model
      (`supports_modality(model, "audio")` gate, the F2 generalization).
- [ ] VAD / continuous-listen opt-in (a `capture_mode: vad` config branch) —
      explicitly out of scope here, documented as the future of capture.
- [ ] Per-turn Langfuse span: STT/TTS backend, audio duration, transcription
      length, latency — the handler is already wired ([`app/main.py:40-45`](../../app/main.py)).
```
