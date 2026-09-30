"""F24 — process-wide embedding-model lifecycle with an explicit readiness gate.

The embedding-model load is ~2 s (onnxruntime session + tokenizer; was ~20 s on torch).
This provider lets that load run on a daemon thread started at launch while the UI
paints, and guarantees every consumer receives the SAME fully-loaded model: a caller
that arrives during warmup **blocks until ready** (defer), it is never handed a
degraded substitute (don't degrade). The keyword/substring fallbacks elsewhere are
reached only on permanent failure (``FAILED``), never during warmup.
"""

from __future__ import annotations

import os
import threading
from enum import Enum
from typing import Any, Callable, List, Optional

from langchain_core.embeddings import Embeddings
from loguru import logger


class EmbState(str, Enum):
    COLD = "cold"        # nothing started
    WARMING = "warming"  # background load (and tool-index build) in flight
    READY = "ready"      # model loaded + scheduled indexes built — usable
    FAILED = "failed"    # load failed (e.g. forced-offline + uncached) — permanent


def load_onnx_model(
    repo: str, max_tokens: int, device: str = "cpu"
) -> tuple[Any, Any, set[str]]:
    """(tokenizer, onnxruntime session, input names) for a HF repo's own
    ``onnx/model.onnx`` export. Tokenizer truncates at ``max_tokens`` and pads
    each batch to its longest row. Shared by the embeddings, the reranker and the
    injection classifier. ``device="cuda..."`` asks for the CUDA provider, which
    onnxruntime falls back from to CPU unless onnxruntime-gpu is installed."""
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer

    from ziro._hf_bootstrap import _ONNX_FILE

    tok = Tokenizer.from_file(hf_hub_download(repo, "tokenizer.json"))
    tok.enable_truncation(max_tokens)
    tok.enable_padding()
    providers = ["CPUExecutionProvider"]
    if device.startswith("cuda"):
        providers.insert(0, "CUDAExecutionProvider")
    opts = ort.SessionOptions()
    # onnxruntime defaults to one thread per core. These models warm on a
    # background thread DURING the engine build, and on a many-core box the full
    # pool starves it (build_ready median 2.69 s uncapped vs 2.48 s at 8 on 32
    # cores, with 3.9 s outliers only uncapped). 8 keeps bulk embedding (skills
    # reindex) within ~30% of uncapped; a cap of 4 halves it. 0 = onnxruntime default.
    # ponytail: fixed cap, tune per host via ZIRO_ONNX_THREADS if it matters.
    threads = int(os.environ.get("ZIRO_ONNX_THREADS", "8" if (os.cpu_count() or 0) > 8 else "0"))
    if threads:
        opts.intra_op_num_threads = threads
    session = ort.InferenceSession(
        hf_hub_download(repo, _ONNX_FILE), sess_options=opts, providers=providers
    )
    return tok, session, {i.name for i in session.get_inputs()}


def onnx_feed(enc: list[Any], inputs: set[str]) -> dict[str, Any]:
    """Model inputs for a batch of tokenizer encodings, limited to what the
    graph declares (some exports drop token_type_ids)."""
    import numpy as np

    feed = {
        "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
        "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
    }
    return {k: v for k, v in feed.items() if k in inputs}


class OnnxMiniLMEmbeddings(Embeddings):
    """all-MiniLM-L6-v2 on onnxruntime: the repo's own ``onnx/model.onnx`` export plus
    the sentence-transformers pipeline (mean pooling + L2 normalize), so vectors match
    the torch model and existing FAISS/store indexes stay valid. Loads in ~2 s with no
    torch import (the torch path took ~9-12 s)."""

    _MAX_TOKENS = 256  # sentence-transformers max_seq_length for this model
    _BATCH = 32  # sentence-transformers encode() default batch_size

    def __init__(self) -> None:
        from ziro._hf_bootstrap import _EMB_MODEL

        self._tok, self._session, self._inputs = load_onnx_model(_EMB_MODEL, self._MAX_TOKENS)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        # Batched like sentence-transformers (32): one padded batch over a whole
        # skills reindex (thousands of chunks) is slow and allocates GBs.
        out: list[list[float]] = []
        for i in range(0, len(texts), self._BATCH):
            out.extend(self._embed_batch(texts[i:i + self._BATCH]))
        return out

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        enc = self._tok.encode_batch(texts)
        feed = onnx_feed(enc, self._inputs)
        tokens = self._session.run(None, feed)[0]
        mask = feed["attention_mask"][..., None].astype(tokens.dtype)
        pooled = (tokens * mask).sum(1) / np.clip(mask.sum(1), 1e-9, None)
        pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
        return pooled.tolist()

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class OnnxCrossEncoder:
    """ms-marco-MiniLM-L-6-v2 on onnxruntime, a drop-in for the one call ziro makes
    on sentence-transformers' ``CrossEncoder``: ``predict(pairs)``. Returns the raw
    relevance logit per (query, passage), as ``CrossEncoder.predict`` does for this
    model (no sigmoid; the parity test pins its recorded logits). Unbounded, so
    sort by it rather than thresholding it as a probability."""

    _MAX_TOKENS = 512  # the model's max_position_embeddings
    _BATCH = 32  # CrossEncoder.predict default batch_size

    def __init__(self, repo: str) -> None:
        self._tok, self._session, self._inputs = load_onnx_model(repo, self._MAX_TOKENS)

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        out: list[float] = []
        for i in range(0, len(pairs), self._BATCH):
            enc = self._tok.encode_batch(pairs[i:i + self._BATCH])
            logits = self._session.run(None, onnx_feed(enc, self._inputs))[0]
            out.extend(float(x) for x in logits[:, 0])
        return out


class EmbeddingsProvider:
    """Owns the single embedding-model instance and its readiness lifecycle."""

    def __init__(self) -> None:
        self._state: EmbState = EmbState.COLD
        self._model: Any = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._index_tasks: List[Callable[[], None]] = []
        self._warm_thread: Optional[threading.Thread] = None

    # ---- introspection -----------------------------------------------------
    @property
    def state(self) -> EmbState:
        return self._state

    def is_ready(self) -> bool:
        return self._state is EmbState.READY

    # ---- model construction (overridden in tests) --------------------------
    def _load(self) -> Any:
        """Construct the model. The ~9 s HF Hub stall is already avoided by the early
        ``ziro._hf_bootstrap.configure_hf_offline()`` (which set ``HF_HUB_OFFLINE``
        before huggingface_hub imported, when the model is cached); here we build."""
        return OnnxMiniLMEmbeddings()

    # ---- warmup ------------------------------------------------------------
    def start_warming(self) -> None:
        """Kick the load on a daemon thread (idempotent — no-op unless COLD)."""
        with self._lock:
            if self._state is not EmbState.COLD:
                return
            self._state = EmbState.WARMING
        self._warm_thread = threading.Thread(
            target=self._warm_run, name="embeddings-warmup", daemon=True
        )
        self._warm_thread.start()

    def _warm_run(self) -> None:
        try:
            model = self._load()
            self._model = model  # visible to re-entrant get() before READY is set
            self._drain_tasks()
        except Exception as exc:  # noqa: BLE001 — degrade permanently, never crash
            logger.warning("embeddings warm failed; offline fallbacks active: {}", exc)
            with self._lock:
                self._state = EmbState.FAILED
                self._ready.set()

    def _drain_tasks(self) -> None:
        # Drain scheduled index tasks, then flip READY only when none remain —
        # under the lock, so a task scheduled at the boundary is never lost.
        while True:
            with self._lock:
                tasks = list(self._index_tasks)
                self._index_tasks.clear()
                if not tasks:
                    self._state = EmbState.READY
                    self._ready.set()  # with READY, so a racing schedule_index's clear() wins
                    return
            self._run_tasks(tasks)

    @staticmethod
    def _run_tasks(tasks: List[Callable[[], None]]) -> None:
        for fn in tasks:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 — an index failure is non-fatal
                logger.warning("embeddings index task failed: {}", exc)

    # ---- consumption -------------------------------------------------------
    def get(self, timeout: Optional[float] = None) -> Any:
        """Return the loaded model, BLOCKING until ready. Loads inline if nobody
        warmed it (back-compat: tests / indexer CLI / chat_once). Returns None only
        on permanent failure, so callers can take the documented offline fallback.

        A re-entrant call from the warm thread itself (an index task calling
        ``get_embeddings()``) returns the already-loaded model instead of waiting on
        the not-yet-set event — avoiding self-deadlock.
        """
        if self._model is not None and threading.current_thread() is self._warm_thread:
            return self._model
        if self._state is EmbState.READY:
            return self._model
        if self._state is EmbState.COLD:
            self.start_warming()
        self._ready.wait(timeout)
        return self._model  # None iff FAILED

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        """Block until the warm settles; True iff the model is usable (READY)."""
        self._ready.wait(timeout)
        return self._state is EmbState.READY

    def schedule_index(self, fn: Callable[[], None]) -> None:
        """Register a callable (e.g. the reranker warm) to run once the
        model is loaded, always on the warm thread, never the caller's: callers are
        the graph-build path, which must not block on the model load. If already
        READY, drop back to WARMING and start a fresh drain thread, so a consumer
        that waits for readiness still finds the index built."""
        with self._lock:
            self._index_tasks.append(fn)
            if self._state is not EmbState.READY:
                return  # COLD: start_warming drains it; WARMING: the live loop does
            self._state = EmbState.WARMING
            self._ready.clear()
            self._warm_thread = threading.Thread(
                target=self._drain_run, name="embeddings-index", daemon=True
            )
        self._warm_thread.start()

    def _drain_run(self) -> None:
        """Index-only warm: the model is already loaded, just drain the queue."""
        self._drain_tasks()


_PROVIDER = EmbeddingsProvider()


def get_provider() -> EmbeddingsProvider:
    """The process-wide embeddings provider singleton."""
    return _PROVIDER
