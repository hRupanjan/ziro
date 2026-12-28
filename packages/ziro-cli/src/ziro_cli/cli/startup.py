import subprocess
import sys

from ziro.core.paths import resolve_models_dir

# Model artifacts are per-user (large, global) — ~/.ziro/models in installed mode,
# ./models in a dev checkout (F19a).
MODELS_DIR = resolve_models_dir()
GGUF_PATH = MODELS_DIR / "Llama-Guard-3-1B.Q4_K_M.gguf"

# Default Piper voice for local TTS (F11). Downloaded into <models>/voices/
# only when the voice-local group is installed.
DEFAULT_VOICE = "en_US-amy-medium"
VOICES_DIR = MODELS_DIR / "voices"


def ensure_spacy() -> None:
    try:
        import spacy
    except ImportError:
        return  # guardrails-local not installed: opt-in, nothing to do
    if spacy.util.is_package("en_core_web_lg"):
        return
    print("[startup] Downloading spaCy en_core_web_lg...")
    subprocess.check_call([sys.executable, "-m", "spacy", "download", "en_core_web_lg"])


def ensure_gguf() -> None:
    if GGUF_PATH.exists():
        return
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    print("[startup] Downloading Llama-Guard-3-1B GGUF...")
    subprocess.check_call([
        sys.executable, "-m", "huggingface_hub.cli.hf", "download",
        "QuantFactory/Llama-Guard-3-1B-GGUF",
        "--include", "Llama-Guard-3-1B.Q4_K_M.gguf",
        "--local-dir", str(MODELS_DIR),
    ])


def ensure_embeddings() -> None:
    """Pre-download the embeddings + reranker ONNX exports so the F24 offline pin is
    always satisfied.

    With both cached, launches set ``HF_HUB_OFFLINE`` (skipping ~9 s of Hub
    metadata checks); without it, the first run downloads it (and only then can go
    offline). Running this on a provisioned host guarantees the fast path. No-op when
    already cached.
    """
    from ziro._hf_bootstrap import _EMB_MODEL, _ONNX_FILE, _RERANK_MODEL, _embeddings_cached

    missing = [m for m in (_EMB_MODEL, _RERANK_MODEL) if not _embeddings_cached(m)]
    if not missing:
        return
    # Force online for the download even if an env forced offline.
    import os

    for var in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ.pop(var, None)
    from huggingface_hub import hf_hub_download

    for model in missing:
        print(f"[startup] Downloading {model} (ONNX)...")
        for name in ("config.json", "tokenizer.json", _ONNX_FILE):
            hf_hub_download(model, name)


def ensure_voice() -> None:
    """Download the default Piper voice for local TTS (F11).

    No-op unless the optional ``voice-local`` group is installed (``uv sync
    --group voice-local``) — voice is opt-in, so a guardrails-only setup is never
    blocked on it. Point an agent's ``voice_policy.yaml`` ``tts_model`` at the
    downloaded ``.onnx`` to use it.
    """
    import importlib.util

    if importlib.util.find_spec("piper") is None:
        return  # voice-local group not installed — voice is opt-in, nothing to do
    onnx = VOICES_DIR / f"{DEFAULT_VOICE}.onnx"
    if onnx.exists():
        return
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[startup] Downloading Piper voice {DEFAULT_VOICE}...")
    subprocess.check_call([
        sys.executable, "-m", "piper.download_voices", DEFAULT_VOICE,
        "--download-dir", str(VOICES_DIR),
    ])


if __name__ == "__main__":
    ensure_embeddings()
    ensure_spacy()
    ensure_gguf()
    ensure_voice()
    print("[startup] Models ready.")
