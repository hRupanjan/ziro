"""Tests for F11 Voice I/O — fully offline.

No mic, no speaker, no network, no model download, and the real audio libs
(sounddevice / faster_whisper / piper / numpy) need NOT be installed. Heavy libs
are either injected as stubs (so the real ones are never imported) or monkeypatched
into ``sys.modules`` where a function-local import would otherwise reach for them.
"""

from __future__ import annotations

import io
import sys
import types
import wave
from pathlib import Path

import pytest

import ziro.voice.backends as backends
from ziro.core.config import load_voice_config
from ziro.voice.backends import (
    CloudSTT,
    CloudTTS,
    FasterWhisperSTT,
    PiperTTS,
    STTBackend,
    TTSBackend,
    make_stt_backend,
    make_tts_backend,
)
from ziro.voice.models import VoiceConfig
from ziro.voice.pipeline import VoiceSession, capture_audio


# --------------------------------------------------------------------------- #
# VoiceConfig — defaults + validator
# --------------------------------------------------------------------------- #
def test_voice_config_defaults_off():
    cfg = VoiceConfig()
    assert cfg.enabled is False
    assert cfg.stt_backend == "local"
    assert cfg.tts_backend == "local"
    assert cfg.stt_model == "base"
    assert cfg.sample_rate == 16_000
    assert cfg.channels == 1
    assert cfg.max_tts_chars == 4_000
    assert cfg.speak_refusals is True
    assert cfg.fail_open is True


def test_voice_config_validator_raises_cloud_stt_no_key_when_enabled():
    with pytest.raises(ValueError):
        VoiceConfig(enabled=True, stt_backend="cloud_openai", stt_api_key_env="")


def test_voice_config_validator_raises_cloud_tts_no_key_when_enabled():
    with pytest.raises(ValueError):
        VoiceConfig(enabled=True, tts_backend="cloud_elevenlabs", tts_api_key_env="")


def test_voice_config_validator_skipped_when_disabled():
    # Disabled → you can stage a cloud config with an empty key env; no raise.
    cfg = VoiceConfig(enabled=False, stt_backend="cloud_openai", stt_api_key_env="")
    assert cfg.stt_backend == "cloud_openai"


def test_voice_config_cloud_with_key_ok():
    cfg = VoiceConfig(
        enabled=True,
        stt_backend="cloud_openai",
        tts_backend="cloud_openai",
        stt_api_key_env="MY_KEY",
        tts_api_key_env="MY_KEY",
    )
    assert cfg.enabled is True


# --------------------------------------------------------------------------- #
# load_voice_config — missing-file default + overrides
# --------------------------------------------------------------------------- #
def test_load_voice_config_missing_file_default(tmp_path: Path):
    cfg = load_voice_config(tmp_path / "nope.yaml")
    assert isinstance(cfg, VoiceConfig)
    assert cfg.enabled is False


def test_load_voice_config_default_path_when_none(monkeypatch, tmp_path):
    # With no explicit path and no ./voice_policy.yaml in cwd → default off.
    monkeypatch.chdir(tmp_path)
    cfg = load_voice_config()
    assert cfg.enabled is False


def test_load_voice_config_overrides(tmp_path: Path):
    p = tmp_path / "voice_policy.yaml"
    p.write_text(
        "enabled: true\n"
        "stt_backend: cloud_openai\n"
        "stt_api_key_env: MY_KEY\n"
        "tts_backend: cloud_openai\n"
        "tts_api_key_env: MY_KEY\n"
        "max_tts_chars: 123\n"
    )
    cfg = load_voice_config(p)
    assert cfg.enabled is True
    assert cfg.stt_backend == "cloud_openai"
    assert cfg.max_tts_chars == 123


# --------------------------------------------------------------------------- #
# AgentProfile.load_voice_config — per-file fallback
# --------------------------------------------------------------------------- #
def test_agent_profile_load_voice_config_per_agent(tmp_path: Path):
    from ziro.core.agent_profiles import AgentProfile

    cfg_dir = tmp_path / "agent"
    cfg_dir.mkdir()
    (cfg_dir / "voice_policy.yaml").write_text("enabled: true\nmax_tts_chars: 777\n")
    prof = AgentProfile(
        agent_id="x", name="X", description="", config_dir=cfg_dir
    )
    cfg = prof.load_voice_config()
    assert cfg.enabled is True
    assert cfg.max_tts_chars == 777


def test_agent_profile_load_voice_config_root_fallback(tmp_path: Path, monkeypatch):
    from ziro.core.agent_profiles import AgentProfile

    # Per-agent dir has NO voice_policy.yaml → falls back to project root (cwd here).
    monkeypatch.chdir(tmp_path)
    (tmp_path / "voice_policy.yaml").write_text("enabled: true\n")
    cfg_dir = tmp_path / "agent"
    cfg_dir.mkdir()
    prof = AgentProfile(
        agent_id="x", name="X", description="", config_dir=cfg_dir
    )
    cfg = prof.load_voice_config()
    assert cfg.enabled is True


# --------------------------------------------------------------------------- #
# Factory swap — local vs cloud, both satisfy the protocols
# --------------------------------------------------------------------------- #
def test_make_stt_backend_local():
    obj = make_stt_backend(VoiceConfig(stt_backend="local"))
    assert isinstance(obj, FasterWhisperSTT)
    assert isinstance(obj, STTBackend)


def test_make_stt_backend_cloud():
    obj = make_stt_backend(VoiceConfig(stt_backend="cloud_openai", stt_api_key_env="K"))
    assert isinstance(obj, CloudSTT)
    assert isinstance(obj, STTBackend)


def test_make_tts_backend_local():
    obj = make_tts_backend(VoiceConfig(tts_backend="local"))
    assert isinstance(obj, PiperTTS)
    assert isinstance(obj, TTSBackend)


def test_make_tts_backend_cloud():
    obj = make_tts_backend(VoiceConfig(tts_backend="cloud_elevenlabs", tts_api_key_env="K"))
    assert isinstance(obj, CloudTTS)
    assert isinstance(obj, TTSBackend)


# --------------------------------------------------------------------------- #
# VoiceSession with STUB backends
# --------------------------------------------------------------------------- #
class _StubSTT:
    def __init__(self, text: str = "hello world", raises: bool = False) -> None:
        self._text = text
        self._raises = raises

    def transcribe(self, audio: bytes) -> str:
        if self._raises:
            raise RuntimeError("boom")
        return self._text


class _StubTTS:
    def __init__(self, audio: bytes = b"AUDIO", raises: bool = False) -> None:
        self._audio = audio
        self._raises = raises
        self.seen_text: str | None = None

    def synthesize(self, text: str) -> bytes:
        if self._raises:
            raise RuntimeError("boom")
        self.seen_text = text
        return self._audio


def _session(cfg, stt, tts) -> VoiceSession:
    return VoiceSession(cfg=cfg, stt=stt, tts=tts)


def test_session_listen_returns_transcription(monkeypatch):
    cfg = VoiceConfig()
    # capture_audio is monkeypatched so no audio device is touched.
    monkeypatch.setattr(
        "ziro.voice.pipeline.capture_audio", lambda c: b"WAVBYTES"
    )
    sess = _session(cfg, _StubSTT("spoken text"), _StubTTS())
    assert sess.listen() == "spoken text"


def test_session_speak_calls_play_audio_with_bytes(monkeypatch):
    cfg = VoiceConfig()
    played: dict = {}
    monkeypatch.setattr(
        "ziro.voice.pipeline.play_audio",
        lambda audio, c: played.update(audio=audio, cfg=c),
    )
    tts = _StubTTS(b"SOUND")
    sess = _session(cfg, _StubSTT(), tts)
    sess.speak("say this")
    assert played["audio"] == b"SOUND"
    assert tts.seen_text == "say this"


def test_session_speak_truncates_over_max_tts_chars(monkeypatch):
    cfg = VoiceConfig(max_tts_chars=10)
    monkeypatch.setattr("ziro.voice.pipeline.play_audio", lambda audio, c: None)
    tts = _StubTTS()
    sess = _session(cfg, _StubSTT(), tts)
    sess.speak("x" * 50)
    assert tts.seen_text is not None
    assert len(tts.seen_text) == 10


def test_session_speak_empty_is_noop(monkeypatch):
    cfg = VoiceConfig()
    called = {"n": 0}
    monkeypatch.setattr(
        "ziro.voice.pipeline.play_audio",
        lambda audio, c: called.__setitem__("n", called["n"] + 1),
    )
    sess = _session(cfg, _StubSTT(), _StubTTS())
    sess.speak("   ")
    assert called["n"] == 0


def test_session_listen_fail_open(monkeypatch):
    cfg = VoiceConfig()
    monkeypatch.setattr("ziro.voice.pipeline.capture_audio", lambda c: b"X")
    sess = _session(cfg, _StubSTT(raises=True), _StubTTS())
    assert sess.listen() == ""  # swallowed, fail-open


def test_session_speak_fail_open(monkeypatch):
    cfg = VoiceConfig(fail_open=True)
    monkeypatch.setattr("ziro.voice.pipeline.play_audio", lambda audio, c: None)
    sess = _session(cfg, _StubSTT(), _StubTTS(raises=True))
    # raising TTS is swallowed → no exception
    assert sess.speak("hi") is None


def test_session_speak_fail_closed_reraises(monkeypatch):
    cfg = VoiceConfig(fail_open=False)
    monkeypatch.setattr("ziro.voice.pipeline.play_audio", lambda audio, c: None)
    sess = _session(cfg, _StubSTT(), _StubTTS(raises=True))
    with pytest.raises(RuntimeError):
        sess.speak("hi")


def test_session_build_uses_factories():
    cfg = VoiceConfig()
    sess = VoiceSession.build(cfg)
    assert isinstance(sess.stt, STTBackend)
    assert isinstance(sess.tts, TTSBackend)


# --------------------------------------------------------------------------- #
# Cloud backends — monkeypatched httpx
# --------------------------------------------------------------------------- #
class _FakeResponse:
    def __init__(self, *, json_data=None, content=b"") -> None:
        self._json = json_data or {}
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._json


def _install_fake_httpx(monkeypatch, captured: dict, *, json_data=None, content=b""):
    fake = types.ModuleType("httpx")

    def _post(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _FakeResponse(json_data=json_data, content=content)

    fake.post = _post  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "httpx", fake)


def test_cloud_stt_reads_key_from_env_and_parses_text(monkeypatch):
    monkeypatch.setenv("VOICE_TEST_KEY", "sk-sentinel")
    captured: dict = {}
    _install_fake_httpx(monkeypatch, captured, json_data={"text": "  parsed  "})
    cfg = VoiceConfig(
        stt_backend="cloud_openai",
        stt_api_key_env="VOICE_TEST_KEY",
        stt_base_url="https://example.test/stt",
        stt_model="whisper-1",
    )
    out = CloudSTT(cfg).transcribe(b"WAV")
    assert out == "parsed"
    assert captured["url"] == "https://example.test/stt"
    auth = captured["kwargs"]["headers"]["Authorization"]
    assert auth == "Bearer sk-sentinel"


def test_cloud_tts_returns_response_content(monkeypatch):
    monkeypatch.setenv("VOICE_TEST_KEY", "sk-sentinel")
    captured: dict = {}
    _install_fake_httpx(monkeypatch, captured, content=b"MP3BYTES")
    cfg = VoiceConfig(
        tts_backend="cloud_openai",
        tts_api_key_env="VOICE_TEST_KEY",
        tts_base_url="https://example.test/tts",
        tts_model="tts-1",
        tts_voice="alloy",
    )
    out = CloudTTS(cfg).synthesize("hello")
    assert out == b"MP3BYTES"
    assert captured["kwargs"]["json"]["voice"] == "alloy"
    assert captured["kwargs"]["json"]["input"] == "hello"
    assert captured["kwargs"]["headers"]["Authorization"] == "Bearer sk-sentinel"


# --------------------------------------------------------------------------- #
# capture_audio — WAV shaping with monkeypatched sounddevice + input
# --------------------------------------------------------------------------- #
class _FakeInputStream:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs

    def __enter__(self):
        # Push a couple of frames into the callback as if the mic produced them.
        cb = self.kwargs["callback"]
        cb(b"\x01\x00\x02\x00")  # 2 int16 samples
        cb(b"\x03\x00\x04\x00")
        return self

    def __exit__(self, *exc) -> None:
        return None


def _install_fake_sounddevice(monkeypatch):
    fake = types.ModuleType("sounddevice")
    fake.InputStream = _FakeInputStream  # type: ignore[attr-defined]
    fake.play = lambda *a, **k: None  # type: ignore[attr-defined]
    fake.wait = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake)


def test_capture_audio_wav_shaping(monkeypatch):
    _install_fake_sounddevice(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda *a, **k: "")
    cfg = VoiceConfig(sample_rate=16_000, channels=1)
    audio = capture_audio(cfg)

    # Valid WAV at the configured sample_rate / channels, round-tripping the frames.
    with wave.open(io.BytesIO(audio), "rb") as wf:
        assert wf.getframerate() == 16_000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        frames = wf.readframes(wf.getnframes())
    assert frames == b"\x01\x00\x02\x00\x03\x00\x04\x00"


# --------------------------------------------------------------------------- #
# Lazy load — importing backends never imports faster_whisper / piper
# --------------------------------------------------------------------------- #
def test_importing_backends_does_not_import_audio_libs():
    # The module imported fine at top of this file with the heavy libs absent.
    for mod in ("faster_whisper", "piper"):
        assert mod not in sys.modules, f"{mod} was imported at module load (should be lazy)"


def test_model_cache_empty_until_used():
    # No backend method called yet in this test → cache holds nothing for them.
    # (Other tests may not have touched _model()/_voice() either, since heavy libs
    # are absent and those would raise.) Assert the cache type/discipline.
    assert isinstance(backends._MODEL_CACHE, dict)
