import subprocess
import sys
from pathlib import Path

from app.core.paths import DATA_DIR

GGUF_PATH = Path("models/Llama-Guard-3-1B.Q4_K_M.gguf")

# Default Piper voice for local TTS (F11). Downloaded into data/voices/ (gitignored)
# only when the voice-local group is installed.
DEFAULT_VOICE = "en_US-amy-medium"
VOICES_DIR = DATA_DIR / "voices"


def ensure_spacy() -> None:
    try:
        import spacy
        if spacy.util.is_package("en_core_web_lg"):
            return
    except ImportError:
        pass
    print("[startup] Downloading spaCy en_core_web_lg...")
    subprocess.check_call([sys.executable, "-m", "spacy", "download", "en_core_web_lg"])


def ensure_gguf() -> None:
    if GGUF_PATH.exists():
        return
    print("[startup] Downloading Llama-Guard-3-1B GGUF...")
    subprocess.check_call([
        "huggingface-cli", "download",
        "QuantFactory/Llama-Guard-3-1B-GGUF",
        "--include", "Llama-Guard-3-1B.Q4_K_M.gguf",
        "--local-dir", "./models",
    ])


def ensure_embeddings() -> None:
    """Pre-download the embeddings model so the F24 offline pin is always satisfied.

    With the model cached, launches set ``HF_HUB_OFFLINE`` (skipping ~9 s of Hub
    metadata checks); without it, the first run downloads it (and only then can go
    offline). Running this on a provisioned host guarantees the fast path. No-op when
    already cached.
    """
    from app._hf_bootstrap import _embeddings_cached

    if _embeddings_cached():
        return
    print("[startup] Downloading sentence-transformers/all-MiniLM-L6-v2...")
    # Force online for the download even if an env forced offline.
    import os

    for var in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ.pop(var, None)
    from langchain_huggingface import HuggingFaceEmbeddings

    HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")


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
