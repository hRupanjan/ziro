"""_rerank reorders search_rag hits by a cross-encoder and keeps the top-k.
Fails OPEN: disabled, empty, or a reranker load/predict error all return the
untouched embedding order (a retrieval must never break a turn)."""

from __future__ import annotations

from types import SimpleNamespace


def _docs(*texts: str) -> list:
    return [SimpleNamespace(page_content=t, metadata={}) for t in texts]


def test_rerank_reorders_by_cross_encoder_score(monkeypatch):
    import ziro.rag.retriever as r

    docs = _docs("a", "b", "c")  # embedding order a,b,c
    # Fake reranker scores c > a > b, so top-2 must be [c, a].
    scores = {"a": 0.5, "b": 0.1, "c": 0.9}
    fake = SimpleNamespace(predict=lambda pairs: [scores[p] for _q, p in pairs])
    monkeypatch.setattr(r, "_get_reranker", lambda: fake)

    out = r._rerank("q", docs, top_k=2)
    assert [d.page_content for d in out] == ["c", "a"]


def test_rerank_disabled_keeps_embedding_order(monkeypatch):
    import ziro.rag.retriever as r

    monkeypatch.setenv("ZIRO_RAG_RERANK", "0")
    out = r._rerank("q", _docs("a", "b", "c"), top_k=2)
    assert [d.page_content for d in out] == ["a", "b"]


def test_rerank_fails_open_on_model_error(monkeypatch):
    import ziro.rag.retriever as r

    monkeypatch.delenv("ZIRO_RAG_RERANK", raising=False)

    def boom() -> object:
        raise RuntimeError("offline / model uncached")

    monkeypatch.setattr(r, "_get_reranker", boom)
    out = r._rerank("q", _docs("a", "b", "c"), top_k=2)
    assert [d.page_content for d in out] == ["a", "b"]


def test_rerank_empty_is_noop():
    import ziro.rag.retriever as r

    assert r._rerank("q", [], top_k=4) == []


def test_schedule_reranker_warm_schedules_on_provider(monkeypatch):
    """When enabled, the reranker load is scheduled on the embeddings warm thread
    (not run inline) so the first search finds it hot."""
    import ziro.core.embeddings as emb
    import ziro.rag.retriever as r

    monkeypatch.delenv("ZIRO_RAG_RERANK", raising=False)
    monkeypatch.setattr(r, "_RERANKER", None)
    monkeypatch.setattr(r, "_RERANK_FAILED", False)
    scheduled: list = []
    fake = SimpleNamespace(
        schedule_index=lambda fn: scheduled.append(fn),
        start_warming=lambda: None,
        is_ready=lambda: False,
    )
    monkeypatch.setattr(emb, "get_provider", lambda: fake)

    r.schedule_reranker_warm()
    assert len(scheduled) == 1 and callable(scheduled[0])


def test_schedule_reranker_warm_noop_when_disabled(monkeypatch):
    import ziro.core.embeddings as emb
    import ziro.rag.retriever as r

    monkeypatch.setenv("ZIRO_RAG_RERANK", "0")
    scheduled: list = []
    fake = SimpleNamespace(
        schedule_index=lambda fn: scheduled.append(fn),
        start_warming=lambda: None,
        is_ready=lambda: False,
    )
    monkeypatch.setattr(emb, "get_provider", lambda: fake)

    r.schedule_reranker_warm()
    assert scheduled == []


def test_schedule_reranker_warm_off_thread_when_ready(monkeypatch):
    """Once embeddings are READY the reranker warm (a torch load) must still run
    off the build thread; the provider's schedule_index guarantees that."""
    import threading

    import ziro.core.embeddings as emb
    import ziro.rag.retriever as r

    monkeypatch.delenv("ZIRO_RAG_RERANK", raising=False)
    monkeypatch.setattr(r, "_RERANKER", None)
    monkeypatch.setattr(r, "_RERANK_FAILED", False)
    provider = emb.EmbeddingsProvider()
    monkeypatch.setattr(provider, "_load", lambda: object())
    provider.start_warming()
    assert provider.wait_ready(timeout=5)
    monkeypatch.setattr(emb, "get_provider", lambda: provider)
    loaded_on: list = []
    done = threading.Event()

    def load() -> None:
        loaded_on.append(threading.current_thread())
        done.set()

    monkeypatch.setattr(r, "_warm_quiet", load)
    r.schedule_reranker_warm()
    assert done.wait(5)
    assert loaded_on[0] is not threading.current_thread()


def test_reranker_load_failure_is_not_retried(monkeypatch):
    import sys

    import ziro.rag.retriever as r

    monkeypatch.setattr(r, "_RERANKER", None)
    monkeypatch.setattr(r, "_RERANK_FAILED", False)
    calls: list = []

    def boom(_name: str) -> object:
        calls.append(1)
        raise OSError("offline")

    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=boom))
    for _ in range(3):
        assert [d.page_content for d in r._rerank("q", _docs("a", "b"), top_k=1)] == ["a"]
    assert calls == [1]
