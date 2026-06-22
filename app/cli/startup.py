import subprocess
import sys
from pathlib import Path

GGUF_PATH = Path("models/Llama-Guard-3-1B.Q4_K_M.gguf")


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


if __name__ == "__main__":
    ensure_spacy()
    ensure_gguf()
    print("[startup] Models ready.")
