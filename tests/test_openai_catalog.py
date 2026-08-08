"""OpenAI capability source — fallback accessors, model-id resolution (process
cache / disk / live fetch / offline fallback), and the CapabilitySource facade.
Mirrors tests/test_openrouter_catalog.py conventions; never touches the network
(each test seeds the process cache or fakes the fetch)."""

from __future__ import annotations

import pytest

from ziro.llm.providers.openai import catalog as cat

# Captured at import, before the autouse fixture stubs them out — the round-trip
# test needs the real disk helpers.
_ORIG_READ_DISK = cat._read_disk
_ORIG_WRITE_DISK = cat._write_disk
_ORIG_FETCH_MODELS = cat._fetch_models


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    # Isolate every test from the process cache and any real disk cache file.
    monkeypatch.setattr(cat, "_MODELS", None)
    monkeypatch.setattr(cat, "_read_disk", lambda: None)
    monkeypatch.setattr(cat, "_write_disk", lambda models: None)
    monkeypatch.setattr(cat, "_fetch_models", lambda: [])


# --------------------------------------------------------------------------- #
# fallback accessors
# --------------------------------------------------------------------------- #
def test_context_length_known_and_default():
    assert cat.get_context_length("gpt-4o") == 128_000
    assert cat.get_context_length("o3") == 200_000
    assert cat.get_context_length("unknown-model") == cat._DEFAULT_CTX


def test_max_completion_tokens_known_and_default():
    assert cat.get_max_completion_tokens("gpt-4.1") == 32_768
    # Unknown model → the documented default, never 0.
    assert cat.get_max_completion_tokens("unknown-model") == cat._DEFAULT_MAX_OUT


def test_supports_parameter():
    assert cat.supports_parameter("gpt-4o", "temperature") is True
    assert cat.supports_parameter("gpt-4o", "max_completion_tokens") is True
    assert cat.supports_parameter("gpt-4o", "reasoning") is True
    assert cat.supports_parameter("gpt-4o", "top_p") is False


def test_supports_multimodal():
    for m in ("gpt-4o", "gpt-4o-mini", "gpt-4.1", "o3", "o4-mini"):
        assert cat.supports_multimodal(m) is True
    assert cat.supports_multimodal("o3-mini") is True  # startswith("o3")
    assert cat.supports_multimodal("babbage-002") is False


# --------------------------------------------------------------------------- #
# list_model_ids resolution paths
# --------------------------------------------------------------------------- #
def test_list_model_ids_falls_back_to_sorted_fallback_keys_when_offline():
    # No disk, empty fetch → the documented _FALLBACK keys, sorted.
    assert cat.list_model_ids() == sorted(cat._FALLBACK)


def test_list_model_ids_uses_disk_cache_when_fresh(monkeypatch):
    monkeypatch.setattr(cat, "_read_disk", lambda: ["z-model", "a-model"])
    assert cat.list_model_ids() == ["a-model", "z-model"]


def test_list_model_ids_live_fetch_on_disk_miss_and_writes_back(monkeypatch):
    written: dict[str, list[str]] = {}
    monkeypatch.setattr(cat, "_fetch_models", lambda: ["gpt-x", "gpt-a"])
    monkeypatch.setattr(cat, "_write_disk", lambda models: written.setdefault("m", models))
    assert cat.list_model_ids() == ["gpt-a", "gpt-x"]
    assert written["m"] == ["gpt-x", "gpt-a"]  # written pre-sort, in fetch order


def test_list_model_ids_is_process_cached(monkeypatch):
    calls = {"n": 0}

    def _fetch():
        calls["n"] += 1
        return ["only-model"]

    monkeypatch.setattr(cat, "_fetch_models", _fetch)
    cat.list_model_ids()
    cat.list_model_ids()
    assert calls["n"] == 1  # second call served from _MODELS


def test_reset_cache_forces_reresolve(monkeypatch):
    calls = {"n": 0}

    def _fetch():
        calls["n"] += 1
        return ["m"]

    monkeypatch.setattr(cat, "_fetch_models", _fetch)
    cat.list_model_ids()
    cat.reset_cache()
    cat.list_model_ids()
    assert calls["n"] == 2


# --------------------------------------------------------------------------- #
# _fetch_models network guard
# --------------------------------------------------------------------------- #
def test_fetch_models_returns_empty_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert _ORIG_FETCH_MODELS() == []


def test_fetch_models_parses_live_response(monkeypatch):
    import httpx

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "gpt-4o"}, {"id": "o3"}, {"bad": "no-id"}, "junk"]}

    monkeypatch.setenv("OPENAI_API_KEY", "sk-live")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    assert _ORIG_FETCH_MODELS() == ["gpt-4o", "o3"]  # non-dict / id-less entries dropped


def test_fetch_models_swallows_network_error(monkeypatch):
    import httpx

    def _boom(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setenv("OPENAI_API_KEY", "sk-live")
    monkeypatch.setattr(httpx, "get", _boom)
    assert _ORIG_FETCH_MODELS() == []  # a catalog read never raises into a turn


# --------------------------------------------------------------------------- #
# disk cache round-trip (real _read_disk / _write_disk)
# --------------------------------------------------------------------------- #
def test_disk_cache_round_trip(tmp_path, monkeypatch):
    # Exercise the REAL disk helpers (captured before the autouse stub) against a
    # tmp cache file — the functions read the module global _CACHE_PATH.
    monkeypatch.setattr(cat, "_CACHE_PATH", tmp_path / "openai_model_catalog.json")
    _ORIG_WRITE_DISK(["gpt-4o", "o3"])
    assert sorted(_ORIG_READ_DISK()) == ["gpt-4o", "o3"]


def test_read_disk_returns_none_when_stale(tmp_path, monkeypatch):
    import os

    path = tmp_path / "openai_model_catalog.json"
    path.write_text('["gpt-4o"]', encoding="utf-8")
    # Backdate mtime past the TTL → treated as a miss.
    old = os.path.getmtime(path) - cat._CACHE_TTL_S - 10
    os.utime(path, (old, old))
    monkeypatch.setattr(cat, "_CACHE_PATH", path)
    assert _ORIG_READ_DISK() is None


def test_read_disk_returns_none_when_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(cat, "_CACHE_PATH", tmp_path / "missing.json")
    assert _ORIG_READ_DISK() is None


# --------------------------------------------------------------------------- #
# CapabilitySource facade
# --------------------------------------------------------------------------- #
def test_capabilities_facade_delegates():
    caps = cat.CAPABILITIES
    assert caps.context_length("gpt-4o") == 128_000
    assert caps.max_completion_tokens("gpt-4o") == 16_384
    assert caps.supports_parameter("gpt-4o", "temperature") is True
    assert caps.supports_multimodal("gpt-4o") is True
    assert caps.list_models() == sorted(cat._FALLBACK)
