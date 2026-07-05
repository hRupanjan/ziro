"""F24 — process-wide embedding-model lifecycle with an explicit readiness gate.

The embedding-model load is ~20 s cold (sentence-transformers import + weight load).
This provider lets that load run on a daemon thread started at launch while the UI
paints, and guarantees every consumer receives the SAME fully-loaded model: a caller
that arrives during warmup **blocks until ready** (defer), it is never handed a
degraded substitute (don't degrade). The keyword/substring fallbacks elsewhere are
reached only on permanent failure (``FAILED``), never during warmup.
"""

from __future__ import annotations

import threading
from enum import Enum
from typing import Any, Callable, List, Optional

from loguru import logger


class EmbState(str, Enum):
    COLD = "cold"        # nothing started
    WARMING = "warming"  # background load (and tool-index build) in flight
    READY = "ready"      # model loaded + scheduled indexes built — usable
    FAILED = "failed"    # load failed (e.g. forced-offline + uncached) — permanent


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
        from langchain_huggingface import HuggingFaceEmbeddings

        return HuggingFaceEmbeddings(
            model_name="sentence-transformers/all-MiniLM-L6-v2"
        )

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
            # Drain scheduled index tasks, then flip READY only when none remain —
            # under the lock, so a task scheduled at the boundary is never lost.
            while True:
                with self._lock:
                    tasks = list(self._index_tasks)
                    self._index_tasks.clear()
                    if not tasks:
                        self._state = EmbState.READY
                        break
                self._run_tasks(tasks)
        except Exception as exc:  # noqa: BLE001 — degrade permanently, never crash
            logger.warning("embeddings warm failed; offline fallbacks active: {}", exc)
            with self._lock:
                self._state = EmbState.FAILED
        finally:
            self._ready.set()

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
        """Register a callable (e.g. ``registry.index_descriptions``) to run once the
        model is loaded. Runs immediately if already READY; otherwise the warm thread
        runs it right after the model loads (before flipping READY), so a consumer
        that waits for readiness finds the tool index already built."""
        with self._lock:
            if self._state is EmbState.READY:
                run_now = True
            else:
                self._index_tasks.append(fn)
                run_now = False
        if run_now:
            self._run_tasks([fn])


_PROVIDER = EmbeddingsProvider()


def get_provider() -> EmbeddingsProvider:
    """The process-wide embeddings provider singleton."""
    return _PROVIDER
