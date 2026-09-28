"""F24 — Fast Startup & Background Model Warmup.

All offline: the real embedding model is never loaded (the provider's ``_load`` is
stubbed), and the HF-offline bootstrap is driven against a temporary cache dir. The
governing invariant under test is **"defer, don't degrade"** — a consumer that
arrives during warmup waits for the real model, it is never handed a degraded
substitute.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from ziro import _hf_bootstrap as boot
from ziro.core.embeddings import EmbState, EmbeddingsProvider


# --------------------------------------------------------------------------- #
# HF offline bootstrap (app/_hf_bootstrap.py)
# --------------------------------------------------------------------------- #
@pytest.fixture
def _clean_env(monkeypatch):
    """Start every bootstrap test from a known-empty env."""
    for var in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE",
                "ZIRO_EMBEDDINGS_OFFLINE", "HUGGINGFACE_HUB_CACHE", "HF_HOME",
                "ZIRO_RAG_RERANK"):
        monkeypatch.delenv(var, raising=False)


def _make_cache(root, *, with_config: bool = True, model: str = boot._EMB_MODEL) -> None:
    """Lay down a fake HF hub cache for ``model`` (default: embeddings) under ``root``."""
    snap = os.path.join(
        root, "hub",
        "models--" + model.replace("/", "--"),
        "snapshots", "deadbeef",
    )
    os.makedirs(snap, exist_ok=True)
    if with_config:
        path = os.path.join(snap, boot._ONNX_FILE)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{}")


def test_embeddings_cached_true_when_snapshot_has_config(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path), with_config=True)
    assert boot._embeddings_cached() is True


def test_embeddings_cached_false_when_absent(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))  # no cache laid down
    assert boot._embeddings_cached() is False


def test_embeddings_cached_false_when_snapshot_missing_config(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path), with_config=False)  # snapshot dir but no config.json
    assert boot._embeddings_cached() is False


def test_embeddings_cached_false_with_only_torch_weights(tmp_path, monkeypatch, _clean_env):
    """A pre-ONNX cache (config.json, no onnx/model.onnx) must not count as cached,
    else launches go offline and the ONNX export can never be fetched."""
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    snap = os.path.join(tmp_path, "hub", "models--" + boot._EMB_MODEL.replace("/", "--"),
                        "snapshots", "deadbeef")
    os.makedirs(snap)
    with open(os.path.join(snap, "config.json"), "w", encoding="utf-8") as fh:
        fh.write("{}")
    assert boot._embeddings_cached() is False


# Reference outputs recorded from sentence-transformers 5.5.1 (torch) before it was
# dropped as a dependency: the ONNX path must keep reproducing them, so indexes
# built on torch stay valid and search_rag keeps the same order.
_EMB_TEXTS = ["read a pdf and summarise it", "x " * 600, "emoji 🚀 ümlaut"]
_EMB_REF_HEAD = [  # first 6 dims of each normalized vector
    [0.03524, 0.02597, -0.12404, 0.03336, -0.01825, -0.00576],
    [-0.00206, -0.03747, -0.03149, -0.04256, -0.10017, -0.08265],
    [-0.03805, 0.03096, 0.08136, 0.0092, 0.00456, -0.06467],
]
_CE_PAIRS = [("read a pdf", d) for d in ("Use pypdf to extract text.", "Git commits.", "pdf " * 600)]
_CE_REF = [-10.5343, -11.0115, -3.564]  # CrossEncoder.predict raw logits


def test_onnx_embeddings_match_sentence_transformers():
    """Includes a >256-token input (truncation) and non-ASCII text. Skips unless
    the ONNX export is cached (no network in unit tests)."""
    if not boot._embeddings_cached():
        pytest.skip("embeddings model not cached")
    import numpy as np

    from ziro.core.embeddings import OnnxMiniLMEmbeddings

    got = np.array(OnnxMiniLMEmbeddings().embed_documents(_EMB_TEXTS))
    assert got.shape == (3, 384)
    assert np.allclose(np.linalg.norm(got, axis=1), 1.0, atol=1e-5)
    assert np.abs(got[:, :6] - np.array(_EMB_REF_HEAD)).max() < 1e-4
    assert OnnxMiniLMEmbeddings().embed_documents([]) == []


def test_onnx_cross_encoder_matches_sentence_transformers():
    if not boot._embeddings_cached(boot._RERANK_MODEL):
        pytest.skip("reranker model not cached")
    from ziro.core.embeddings import OnnxCrossEncoder

    got = OnnxCrossEncoder(boot._RERANK_MODEL).predict(_CE_PAIRS)
    assert max(abs(g - r) for g, r in zip(got, _CE_REF)) < 1e-3
    assert OnnxCrossEncoder(boot._RERANK_MODEL).predict([]) == []


def test_configure_offline_sets_env_when_cached(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path))
    _make_cache(str(tmp_path), model=boot._RERANK_MODEL)
    assert boot.configure_hf_offline() is True
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["TRANSFORMERS_OFFLINE"] == "1"


def test_configure_offline_stays_online_until_reranker_cached(tmp_path, monkeypatch, _clean_env):
    """Offline with only embeddings cached would block the cross-encoder download
    forever, so search_rag could never rerank."""
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path))
    assert boot.configure_hf_offline() is False
    monkeypatch.setenv("ZIRO_RAG_RERANK", "0")  # reranker off: embeddings suffice
    assert boot.configure_hf_offline() is True


def test_configure_offline_stays_online_when_uncached(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))  # not cached
    assert boot.configure_hf_offline() is False
    assert "HF_HUB_OFFLINE" not in os.environ


def test_configure_offline_respects_explicit_user_off(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path))  # cached, but user explicitly disabled offline
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    assert boot.configure_hf_offline() is False
    assert os.environ["HF_HUB_OFFLINE"] == "0"  # untouched


def test_configure_offline_forced_even_when_uncached(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))  # not cached
    monkeypatch.setenv("ZIRO_EMBEDDINGS_OFFLINE", "1")
    assert boot.configure_hf_offline() is True
    assert os.environ["HF_HUB_OFFLINE"] == "1"


# --------------------------------------------------------------------------- #
# EmbeddingsProvider — the readiness gate (defer, don't degrade)
# --------------------------------------------------------------------------- #
class _Sentinel:
    """Stands in for the loaded embedding model."""


def test_provider_starts_cold():
    p = EmbeddingsProvider()
    assert p.state is EmbState.COLD
    assert p.is_ready() is False


def test_warm_reaches_ready_and_get_returns_model(monkeypatch):
    p = EmbeddingsProvider()
    model = _Sentinel()
    monkeypatch.setattr(p, "_load", lambda: model)
    p.start_warming()
    assert p.wait_ready(timeout=5) is True
    assert p.state is EmbState.READY
    assert p.is_ready() is True
    assert p.get() is model


def test_warm_failure_marks_failed_and_get_returns_none(monkeypatch):
    p = EmbeddingsProvider()

    def _boom():
        raise RuntimeError("no model")

    monkeypatch.setattr(p, "_load", _boom)
    p.start_warming()
    assert p.wait_ready(timeout=5) is False
    assert p.state is EmbState.FAILED
    assert p.get() is None


def test_start_warming_is_idempotent(monkeypatch):
    p = EmbeddingsProvider()
    calls = {"n": 0}

    def _load():
        calls["n"] += 1
        return _Sentinel()

    monkeypatch.setattr(p, "_load", _load)
    p.start_warming()
    p.start_warming()  # second call must be a no-op (already warming/ready)
    p.wait_ready(timeout=5)
    assert calls["n"] == 1


def test_get_on_cold_loads_inline(monkeypatch):
    """A caller with no background warm (tests / indexer CLI / chat_once) still gets
    a loaded model: get() on COLD triggers the load and blocks until ready."""
    p = EmbeddingsProvider()
    model = _Sentinel()
    monkeypatch.setattr(p, "_load", lambda: model)
    assert p.get(timeout=5) is model
    assert p.state is EmbState.READY


def test_schedule_index_runs_during_warm_with_model_loaded(monkeypatch):
    """The tool-description index is built on the warm thread after the model loads
    but BEFORE the provider flips READY — so a search_tools consumer that waits on
    readiness finds a real index, never a keyword-only fallback. The model is already
    available (re-entrantly) when the index runs."""
    p = EmbeddingsProvider()
    model = _Sentinel()
    ran = {"flag": False, "model_seen": None, "state_at_run": None}
    monkeypatch.setattr(p, "_load", lambda: model)

    def _index():
        ran["flag"] = True
        ran["model_seen"] = p.get(timeout=5)  # re-entrant — model already loaded
        ran["state_at_run"] = p.state          # still WARMING until the index finishes

    p.schedule_index(_index)
    p.start_warming()
    assert p.wait_ready(timeout=5) is True
    assert ran["flag"] is True
    assert ran["model_seen"] is model
    # READY is exposed to waiters only AFTER the index is built (no degrade window).
    assert ran["state_at_run"] is EmbState.WARMING
    assert p.state is EmbState.READY


def test_schedule_index_when_ready_runs_off_caller_thread(monkeypatch):
    """Once READY (the ONNX model loads in ~1 s, before build_graph schedules), a
    task must still run off the caller's thread: the caller is the graph build, and
    a skills reindex inline there blocked the UI for minutes. Waiters see WARMING
    until it finishes, so they never read a half-built index."""
    import threading

    p = EmbeddingsProvider()
    monkeypatch.setattr(p, "_load", lambda: _Sentinel())
    p.start_warming()
    assert p.wait_ready(timeout=5) is True
    release = threading.Event()
    ran = {"thread": None}

    def _task():
        ran["thread"] = threading.current_thread()
        release.wait(5)

    p.schedule_index(_task)
    assert p.state is EmbState.WARMING  # returned without running the task
    release.set()
    assert p.wait_ready(timeout=5) is True
    assert ran["thread"] is not threading.current_thread()
    assert p.get(timeout=1) is not None


def test_index_task_may_call_get_without_deadlock(monkeypatch):
    """The index task itself calls get_embeddings() (via index_descriptions). The
    re-entrant guard must return the model rather than wait on a not-yet-set event."""
    p = EmbeddingsProvider()
    model = _Sentinel()
    monkeypatch.setattr(p, "_load", lambda: model)
    seen = {}

    def _index():
        seen["model"] = p.get(timeout=5)  # re-entrant call from the warm thread

    p.schedule_index(_index)
    p.start_warming()
    assert p.wait_ready(timeout=5) is True
    assert seen["model"] is model


# --------------------------------------------------------------------------- #
# get_embeddings() delegation
# --------------------------------------------------------------------------- #
def test_get_embeddings_delegates_to_provider(monkeypatch):
    from ziro.core import config as config_mod
    from ziro.core import embeddings as emb_mod

    model = _Sentinel()

    class _FakeProvider:
        def get(self):
            return model

    monkeypatch.setattr(emb_mod, "get_provider", lambda: _FakeProvider())
    assert config_mod.get_embeddings() is model


# =========================================================================== #
# Phase 2 — "defer, don't degrade" on every embedding consumer
# =========================================================================== #
class _FakeProvider:
    """Controllable provider for consumer tests. ``wait_ready`` records the call and
    (optionally) transitions the state to simulate the warm completing."""

    def __init__(self, state: EmbState, *, becomes: EmbState | None = None):
        self.state = state
        self._becomes = becomes
        self.waited = False
        self.warmed = False
        self.scheduled: list = []

    def wait_ready(self, timeout=None):
        self.waited = True
        if self._becomes is not None:
            self.state = self._becomes
        return self.state is EmbState.READY

    def start_warming(self):
        self.warmed = True

    def schedule_index(self, fn):
        self.scheduled.append(fn)

    def get(self):
        return None if self.state is EmbState.FAILED else _Sentinel()


def _patch_provider(monkeypatch, provider):
    from ziro.core import embeddings as emb_mod

    monkeypatch.setattr(emb_mod, "get_provider", lambda: provider)


# ---- graph._schedule_tool_index: index is scheduled, not run inline ---------
def test_schedule_tool_index_defers_not_inline(monkeypatch):
    from ziro.graph import graph as graph_mod

    provider = _FakeProvider(EmbState.COLD)
    _patch_provider(monkeypatch, provider)

    ran = {"indexed": False}

    class _Reg:
        def index_descriptions(self):
            ran["indexed"] = True

    reg = _Reg()
    graph_mod._schedule_tool_index(reg)
    # The index callable is handed to the provider's warm, NOT executed inline.
    assert ran["indexed"] is False
    assert provider.scheduled == [reg.index_descriptions]
    assert provider.warmed is True


# ---- registry.search: wait during warm, keyword only on FAILED --------------
def _registry_with_one_tool():
    from langchain_core.tools import tool
    from ziro.tools.registry import ToolRegistry

    @tool
    def weather_api(query: str) -> str:
        """Get current weather for a location."""
        return ""

    reg = ToolRegistry()
    reg.register(weather_api, "web")
    return reg


def _mock_vs_returning_weather():
    from unittest.mock import MagicMock
    from langchain_core.documents import Document

    doc = Document(
        page_content="weather_api: Get current weather for a location.",
        metadata={"qualified_name": "web:weather_api", "name": "weather_api",
                  "namespace": "web", "args_summary": "query: string"},
    )
    vs = MagicMock()
    vs.similarity_search.return_value = [doc]
    return vs


def test_search_waits_during_warm_then_semantic(monkeypatch):
    """WARMING ⇒ search BLOCKS until ready, then returns the semantic hit — it must
    NOT take the keyword fallback during warmup (the cardinal sin)."""
    reg = _registry_with_one_tool()
    provider = _FakeProvider(EmbState.WARMING, becomes=EmbState.READY)
    _patch_provider(monkeypatch, provider)

    with patch("ziro.rag.retriever._load_vectorstore",
               return_value=_mock_vs_returning_weather()) as load:
        hits = reg.search("forecast", k=3)

    assert provider.waited is True            # deferred
    load.assert_called_once()                 # semantic path used
    assert [h.qualified_name for h in hits] == ["web:weather_api"]


def test_search_keyword_fallback_only_on_failed(monkeypatch):
    """FAILED (permanent) ⇒ keyword fallback, even though a vectorstore would load."""
    reg = _registry_with_one_tool()
    provider = _FakeProvider(EmbState.FAILED)
    _patch_provider(monkeypatch, provider)

    with patch("ziro.rag.retriever._load_vectorstore",
               return_value=_mock_vs_returning_weather()) as load:
        hits = reg.search("weather", k=3)

    load.assert_not_called()                  # FAILED ⇒ never touch the vectorstore
    assert any(h.name == "weather_api" for h in hits)  # keyword match still works


def test_search_ready_uses_semantic_without_waiting(monkeypatch):
    reg = _registry_with_one_tool()
    provider = _FakeProvider(EmbState.READY)
    _patch_provider(monkeypatch, provider)

    with patch("ziro.rag.retriever._load_vectorstore",
               return_value=_mock_vs_returning_weather()) as load:
        hits = reg.search("forecast", k=3)

    assert provider.waited is False           # already ready ⇒ no wait
    load.assert_called_once()
    assert [h.qualified_name for h in hits] == ["web:weather_api"]


# ---- memory store: lazy index proxy, substring only on FAILED ---------------
def test_build_index_is_lazy_and_does_not_load_at_build(monkeypatch):
    from ziro.memory import store as store_mod

    _patch_provider(monkeypatch, _FakeProvider(EmbState.COLD))
    called = {"n": 0}
    monkeypatch.setattr(store_mod, "get_embeddings",
                        lambda: called.__setitem__("n", called["n"] + 1), raising=False)

    idx = store_mod._build_index()
    assert idx is not None
    assert idx["dims"] == 384
    assert isinstance(idx["embed"], store_mod._LazyEmbeddings)
    assert called["n"] == 0   # NOT loaded at build time — store-open never blocks


def test_build_index_none_when_failed(monkeypatch):
    from ziro.memory import store as store_mod

    _patch_provider(monkeypatch, _FakeProvider(EmbState.FAILED))
    assert store_mod._build_index() is None   # permanent failure ⇒ substring dedup


def test_lazy_embeddings_resolves_through_get_embeddings(monkeypatch):
    from ziro.memory import store as store_mod

    class _Model:
        def embed_query(self, text):
            return [0.1, 0.2]

        def embed_documents(self, texts):
            return [[0.1, 0.2] for _ in texts]

    monkeypatch.setattr("ziro.core.config.get_embeddings", lambda: _Model())
    le = store_mod._LazyEmbeddings()
    assert le.embed_query("hi") == [0.1, 0.2]
    assert le.embed_documents(["a", "b"]) == [[0.1, 0.2], [0.1, 0.2]]


# =========================================================================== #
# Phase 3 — disk-cached model catalog (off the critical path)
# =========================================================================== #
def _spec(mid="m"):
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    return ModelSpec(mid, 128000, 8192, frozenset({"max_tokens", "reasoning"}),
                     frozenset({"text", "image"}))


def test_spec_dict_roundtrip():
    from ziro.llm.providers.openrouter import catalog as ms

    s = _spec()
    s2 = ms._spec_from_dict(ms._spec_to_dict(s))
    assert s2 == s  # frozen dataclass equality across all fields


def test_read_disk_catalog_missing(tmp_path, monkeypatch):
    from ziro.llm.providers.openrouter import catalog as ms

    monkeypatch.setattr(ms, "_CATALOG_PATH", tmp_path / "nope.json")
    assert ms._read_disk_catalog() is None


def test_read_disk_catalog_stale_is_ignored(tmp_path, monkeypatch):
    import os
    import time
    from ziro.llm.providers.openrouter import catalog as ms

    path = tmp_path / "model_catalog.json"
    monkeypatch.setattr(ms, "_CATALOG_PATH", path)
    ms._write_disk_catalog({"m": _spec()})
    old = time.time() - (ms._CATALOG_TTL_S + 100)
    os.utime(path, (old, old))            # age the file past the TTL
    assert ms._read_disk_catalog() is None


def test_read_disk_catalog_fresh_roundtrips(tmp_path, monkeypatch):
    from ziro.llm.providers.openrouter import catalog as ms

    monkeypatch.setattr(ms, "_CATALOG_PATH", tmp_path / "model_catalog.json")
    ms._write_disk_catalog({"m": _spec()})
    got = ms._read_disk_catalog()
    assert got is not None
    assert got["m"] == _spec()


def test_catalog_uses_disk_without_fetching(tmp_path, monkeypatch):
    from ziro.llm.providers.openrouter import catalog as ms

    monkeypatch.setattr(ms, "_CATALOG", None)
    monkeypatch.setattr(ms, "_read_disk_catalog", lambda: {"m": _spec()})

    def _boom():
        raise AssertionError("network fetch must not run when disk cache is fresh")

    monkeypatch.setattr(ms, "_fetch_catalog", _boom)
    assert ms._catalog()["m"] == _spec()


def test_catalog_fetches_and_writes_when_cold(tmp_path, monkeypatch):
    from ziro.llm.providers.openrouter import catalog as ms

    monkeypatch.setattr(ms, "_CATALOG", None)
    monkeypatch.setattr(ms, "_read_disk_catalog", lambda: None)
    monkeypatch.setattr(ms, "_fetch_catalog", lambda: {"m": _spec()})
    written = {}
    monkeypatch.setattr(ms, "_write_disk_catalog",
                        lambda cat: written.update(cat))
    assert ms._catalog()["m"] == _spec()
    assert "m" in written  # cold fetch persisted to disk


def test_catalog_miss_stays_conservative(monkeypatch):
    """An empty catalog (offline, no disk cache) must yield permissive gating, never
    a wrong/fabricated value."""
    from ziro.llm.providers.openrouter import catalog as ms

    monkeypatch.setattr(ms, "_CATALOG", None)
    monkeypatch.setattr(ms, "_read_disk_catalog", lambda: None)
    monkeypatch.setattr(ms, "_fetch_catalog", lambda: {})
    assert ms.supports_parameter("ghost", "reasoning") is None  # permissive, not False
    assert ms.get_max_completion_tokens("ghost") is None


def test_fetch_catalog_uses_short_timeout(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as ms

    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "m", "context_length": 1000}]}

    def _fake_get(url, timeout=None):
        captured["timeout"] = timeout
        return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "get", _fake_get)
    cat = ms._fetch_catalog()
    assert captured["timeout"] == 5.0     # reduced from 10.0 so a cold fetch can't stall
    assert "m" in cat
