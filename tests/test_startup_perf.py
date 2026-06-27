"""F24 — Fast Startup & Background Model Warmup.

All offline: the real embedding model is never loaded (the provider's ``_load`` is
stubbed), and the HF-offline bootstrap is driven against a temporary cache dir. The
governing invariant under test is **"defer, don't degrade"** — a consumer that
arrives during warmup waits for the real model, it is never handed a degraded
substitute.
"""

from __future__ import annotations

import os

import pytest

from app import _hf_bootstrap as boot
from app.core.embeddings import EmbState, EmbeddingsProvider


# --------------------------------------------------------------------------- #
# HF offline bootstrap (app/_hf_bootstrap.py)
# --------------------------------------------------------------------------- #
@pytest.fixture
def _clean_env(monkeypatch):
    """Start every bootstrap test from a known-empty env."""
    for var in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE",
                "DEEPAGENT_EMBEDDINGS_OFFLINE", "HUGGINGFACE_HUB_CACHE", "HF_HOME"):
        monkeypatch.delenv(var, raising=False)


def _make_cache(root, *, with_config: bool = True) -> None:
    """Lay down a fake HF hub cache for the embeddings model under ``root``."""
    snap = os.path.join(
        root, "hub",
        "models--sentence-transformers--all-MiniLM-L6-v2",
        "snapshots", "deadbeef",
    )
    os.makedirs(snap, exist_ok=True)
    if with_config:
        with open(os.path.join(snap, "config.json"), "w", encoding="utf-8") as fh:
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


def test_configure_offline_sets_env_when_cached(tmp_path, monkeypatch, _clean_env):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    _make_cache(str(tmp_path))
    assert boot.configure_hf_offline() is True
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["TRANSFORMERS_OFFLINE"] == "1"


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
    monkeypatch.setenv("DEEPAGENT_EMBEDDINGS_OFFLINE", "1")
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


def test_schedule_index_runs_immediately_when_already_ready(monkeypatch):
    p = EmbeddingsProvider()
    monkeypatch.setattr(p, "_load", lambda: _Sentinel())
    p.start_warming()
    p.wait_ready(timeout=5)
    ran = {"flag": False}
    p.schedule_index(lambda: ran.__setitem__("flag", True))
    assert ran["flag"] is True  # ready ⇒ run now, no wait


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
    from app.core import config as config_mod
    from app.core import embeddings as emb_mod

    model = _Sentinel()

    class _FakeProvider:
        def get(self):
            return model

    monkeypatch.setattr(emb_mod, "get_provider", lambda: _FakeProvider())
    assert config_mod.get_embeddings() is model
