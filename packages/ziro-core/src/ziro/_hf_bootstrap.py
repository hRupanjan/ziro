"""F24 — HuggingFace offline bootstrap (runs before any transformers/hub import).

``huggingface_hub`` reads ``HF_HUB_OFFLINE`` into a module constant **once, at
import time**, and it is imported very early (via
``langchain_core.language_models.base`` → ``transformers``). Setting the env var any
later has no effect (verified during implementation). The only chokepoint that runs
before that import is ``app/__init__.py``, which calls :func:`configure_hf_offline`
here.

Going offline removes ~9 s of HuggingFace Hub revision/etag checks per launch (a
cached-model construct drops from ~9.2 s to ~0.3 s) **and** pins the embedding space
to the cached revision the FAISS index was built against. To stay correct on a fresh
machine, we only go offline when the model is **already cached** (a pure filesystem
check, no import) — otherwise the one-time download still runs. This module imports
nothing but :mod:`os` so it can run before the heavy import web.
"""

from __future__ import annotations

import os

_EMB_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
# The embeddings run on onnxruntime (ziro.core.embeddings.OnnxMiniLMEmbeddings), so
# the file that must be cached is the repo's ONNX export, not the torch weights.
_EMB_FILE = "onnx/model.onnx"
# search_rag's cross-encoder (ziro.rag.retriever._RERANK_MODEL). Offline mode also
# waits on it, else an install that cached only embeddings could never download it.
_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


def _hub_cache_dir() -> str:
    """The HuggingFace hub cache directory, honouring the standard env overrides."""
    cache = os.environ.get("HUGGINGFACE_HUB_CACHE")
    if cache:
        return cache
    home = os.environ.get("HF_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache", "huggingface"
    )
    return os.path.join(home, "hub")


def _embeddings_cached(model: str = _EMB_MODEL) -> bool:
    """True iff a usable snapshot of ``model`` is already in the hub cache.

    A usable snapshot carries the file ziro loads: ``onnx/model.onnx`` for the
    embeddings model, ``config.json`` otherwise. Checking for it (rather than just the
    snapshots dir) guards against a half-populated cache, and against a cache that
    holds only the old torch weights (going offline then could never fetch the ONNX).
    """
    folder = "models--" + model.replace("/", "--")
    snapshots = os.path.join(_hub_cache_dir(), folder, "snapshots")
    required = _EMB_FILE if model == _EMB_MODEL else "config.json"
    if not os.path.isdir(snapshots):
        return False
    try:
        for snap in os.listdir(snapshots):
            if os.path.exists(os.path.join(snapshots, snap, required)):
                return True
    except OSError:
        return False
    return False


def configure_hf_offline() -> bool:
    """Set ``HF_HUB_OFFLINE``/``TRANSFORMERS_OFFLINE`` when safe. Returns True iff
    offline is in effect. MUST run before any ``huggingface_hub`` import.

    Precedence: ``ZIRO_NO_ENV_MUTATION=1`` disables all host-env mutation (for
    embedders — ``import ziro`` must not silently touch the host process env);
    an explicit operator ``HF_HUB_OFFLINE`` is never overridden;
    ``ZIRO_EMBEDDINGS_OFFLINE=1`` forces offline regardless of cache; otherwise
    we go offline only when the embeddings model is already cached.
    """
    if os.environ.get("ZIRO_NO_ENV_MUTATION") == "1":
        # Never write to the host env. Report the current offline state, but leave
        # it to the operator to set HF_HUB_OFFLINE explicitly when embedding Ziro.
        explicit_ro = os.environ.get("HF_HUB_OFFLINE")
        return explicit_ro not in (None, "0", "", "false", "False")
    explicit = os.environ.get("HF_HUB_OFFLINE")
    if explicit is not None:  # respect an operator's explicit choice, either way
        return explicit not in ("0", "", "false", "False")
    forced = os.environ.get("ZIRO_EMBEDDINGS_OFFLINE", "") in ("1", "true", "True")
    rerank_ready = (
        os.environ.get("ZIRO_RAG_RERANK", "1") == "0" or _embeddings_cached(_RERANK_MODEL)
    )
    if forced or (_embeddings_cached() and rerank_ready):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        return True
    return False
