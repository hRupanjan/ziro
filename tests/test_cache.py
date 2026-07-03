"""Tests for F-cache — ``app.core.cache`` (CacheConfig, CacheService, @cached).

Covers config validation, get/set, TTL expiry, the ``@cached`` decorator for
both sync and async functions, hit/miss counters, key namespacing, error
handling, and a thread-safety smoke test. Mirrors the style of
``tests/test_retry.py``.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from app.core.cache import CacheConfig, CacheService, cached


# --------------------------------------------------------------------------- #
# CacheConfig
# --------------------------------------------------------------------------- #
def test_cache_config_defaults():
    cfg = CacheConfig()
    assert cfg.enabled is True
    assert cfg.max_size == 256
    assert cfg.default_ttl_seconds == 300.0
    assert cfg.key_prefix == ""


def test_cache_config_override():
    cfg = CacheConfig(enabled=False, max_size=10, default_ttl_seconds=1.5, key_prefix="x:")
    assert cfg.enabled is False
    assert cfg.max_size == 10
    assert cfg.default_ttl_seconds == 1.5
    assert cfg.key_prefix == "x:"


@pytest.mark.parametrize("bad_max", [0, -1])
def test_cache_config_rejects_bad_max_size(bad_max):
    with pytest.raises(ValueError, match="max_size"):
        CacheConfig(max_size=bad_max)


@pytest.mark.parametrize("bad_ttl", [0, -1.0, -0.1])
def test_cache_config_rejects_non_positive_ttl(bad_ttl):
    with pytest.raises(ValueError, match="default_ttl_seconds"):
        CacheConfig(default_ttl_seconds=bad_ttl)


# --------------------------------------------------------------------------- #
# CacheService — basic get/set
# --------------------------------------------------------------------------- #
def test_get_missing_returns_none_and_counts_miss():
    s = CacheService()
    assert s.get("nope") is None
    assert s.stats().misses == 1
    assert s.stats().hits == 0


def test_set_then_get_returns_value_and_counts_hit():
    s = CacheService()
    s.set("k", "v")
    assert s.get("k") == "v"
    assert s.stats().hits == 1
    assert s.stats().misses == 0


def test_set_overwrites_existing_key():
    s = CacheService()
    s.set("k", "v1")
    s.set("k", "v2")
    assert s.get("k") == "v2"
    # The second set is not a "get", so it doesn't count as a hit or miss.
    assert s.stats().hits == 1
    assert s.stats().misses == 0


# --------------------------------------------------------------------------- #
# CacheService — TTL
# --------------------------------------------------------------------------- #
def test_default_ttl_expires_entry():
    s = CacheService(CacheConfig(default_ttl_seconds=0.1))
    s.set("k", "v")
    assert s.get("k") == "v"
    time.sleep(0.15)
    assert s.get("k") is None


def test_per_call_ttl_overrides_default():
    s = CacheService(CacheConfig(default_ttl_seconds=10.0))
    s.set("k", "v", ttl=0.1)
    assert s.get("k") == "v"
    time.sleep(0.15)
    assert s.get("k") is None


def test_set_rejects_non_positive_ttl():
    s = CacheService()
    with pytest.raises(ValueError, match="ttl"):
        s.set("k", "v", ttl=0)
    with pytest.raises(ValueError, match="ttl"):
        s.set("k", "v", ttl=-1.0)


# --------------------------------------------------------------------------- #
# CacheService — disabled is a no-op
# --------------------------------------------------------------------------- #
def test_disabled_get_returns_none():
    s = CacheService(CacheConfig(enabled=False))
    assert s.get("k") is None


def test_disabled_set_does_not_store():
    s = CacheService(CacheConfig(enabled=False))
    s.set("k", "v")
    # Confirm by switching to a fresh enabled service — it should not see it.
    s2 = CacheService()
    assert s2.get("k") is None


def test_disabled_delete_returns_false():
    s = CacheService(CacheConfig(enabled=False))
    assert s.delete("k") is False


# --------------------------------------------------------------------------- #
# CacheService — delete / clear
# --------------------------------------------------------------------------- #
def test_delete_removes_existing_and_missing():
    s = CacheService()
    s.set("k", "v")
    assert s.delete("k") is True
    assert s.delete("k") is False


def test_clear_empties_store_but_preserves_counters():
    s = CacheService()
    s.set("a", 1)
    s.set("b", 2)
    s.get("a")  # hit
    s.get("missing")  # miss
    pre = s.stats()
    s.clear()
    # The post-clear get is a NEW miss — counters are preserved across clear,
    # not reset. So we expect exactly one more miss than before clear().
    assert s.get("a") is None
    stats = s.stats()
    assert stats.hits == pre.hits  # 1, untouched
    assert stats.misses == pre.misses + 1  # +1 for the post-clear get
    assert stats.size == 0


# --------------------------------------------------------------------------- #
# CacheService — key prefix
# --------------------------------------------------------------------------- #
def test_key_prefix_namespaces_keys():
    s1 = CacheService(CacheConfig(key_prefix="ns1:"))
    s2 = CacheService(CacheConfig(key_prefix="ns2:"))
    s1.set("k", "v1")
    s2.set("k", "v2")
    assert s1.get("k") == "v1"
    assert s2.get("k") == "v2"
    # And an unprefixed service doesn't see either:
    s3 = CacheService()
    assert s3.get("k") is None


# --------------------------------------------------------------------------- #
# CacheService — stats
# --------------------------------------------------------------------------- #
def test_stats_hit_rate():
    s = CacheService()
    s.set("k", "v")
    s.get("k")  # hit
    s.get("k")  # hit
    s.get("nope")  # miss
    stats = s.stats()
    assert stats.hits == 2
    assert stats.misses == 1
    assert stats.hit_rate == pytest.approx(2 / 3)


def test_stats_hit_rate_zero_when_no_lookups():
    s = CacheService()
    assert s.stats().hit_rate == 0.0


# --------------------------------------------------------------------------- #
# @cached — sync
# --------------------------------------------------------------------------- #
def test_cached_sync_memoizes_call():
    s = CacheService()
    calls: list[int] = []

    @cached(s)
    def add(a: int, b: int) -> int:
        calls.append(a + b)
        return a + b

    assert add(1, 2) == 3
    assert add(1, 2) == 3
    assert add(1, 2) == 3
    assert calls == [3]  # function ran exactly once


def test_cached_sync_different_args_different_keys():
    s = CacheService()
    calls: list[int] = []

    @cached(s)
    def add(a: int, b: int) -> int:
        calls.append(1)
        return a + b

    assert add(1, 2) == 3
    assert add(1, 3) == 4
    assert add(2, 2) == 4
    assert len(calls) == 3


def test_cached_sync_preserves_metadata():
    s = CacheService()

    @cached(s)
    def my_func(x):
        """My docstring."""
        return x

    assert my_func.__name__ == "my_func"
    assert my_func.__doc__ == "My docstring."


# --------------------------------------------------------------------------- #
# @cached — async
# --------------------------------------------------------------------------- #
def test_cached_async_memoizes_call():
    s = CacheService()
    calls: list[int] = []

    @cached(s)
    async def add(a: int, b: int) -> int:
        calls.append(a + b)
        return a + b

    async def run():
        assert await add(1, 2) == 3
        assert await add(1, 2) == 3
        assert await add(1, 2) == 3

    asyncio.run(run())
    assert calls == [3]


def test_cached_async_preserves_metadata():
    s = CacheService()

    @cached(s)
    async def my_func(x):
        """My docstring."""
        return x

    assert my_func.__name__ == "my_func"
    assert my_func.__doc__ == "My docstring."


# --------------------------------------------------------------------------- #
# @cached — disabled passthrough (object identity preserved)
# --------------------------------------------------------------------------- #
def test_cached_disabled_returns_original_function():
    s = CacheService(CacheConfig(enabled=False))

    def fn(x):
        return x

    wrapped = cached(s)(fn)
    assert wrapped is fn  # no wrapper applied


def test_cached_disabled_invokes_function_each_time():
    s = CacheService(CacheConfig(enabled=False))
    calls: list[int] = []

    @cached(s)
    def f(x):
        calls.append(x)
        return x

    f(1)
    f(1)
    f(1)
    assert calls == [1, 1, 1]


# --------------------------------------------------------------------------- #
# @cached — errors propagate and are not cached
# --------------------------------------------------------------------------- #
def test_cached_sync_errors_propagate_and_are_not_cached():
    s = CacheService()
    calls: list[int] = []

    @cached(s)
    def fails():
        calls.append(1)
        raise RuntimeError("boom")

    for _ in range(2):
        with pytest.raises(RuntimeError, match="boom"):
            fails()
    assert len(calls) == 2  # ran twice — not cached


def test_cached_async_errors_propagate_and_are_not_cached():
    s = CacheService()
    calls: list[int] = []

    @cached(s)
    async def fails():
        calls.append(1)
        raise RuntimeError("boom")

    async def run():
        for _ in range(2):
            with pytest.raises(RuntimeError, match="boom"):
                await fails()

    asyncio.run(run())
    assert len(calls) == 2


# --------------------------------------------------------------------------- #
# @cached — custom key_fn
# --------------------------------------------------------------------------- #
def test_cached_custom_key_fn_collapses_distinct_args():
    s = CacheService()
    calls: list[int] = []

    @cached(s, key_fn=lambda args, kwargs: "shared")
    def f(x):
        calls.append(x)
        return x

    f(1)
    f(2)
    f(3)
    assert calls == [1]  # only the first call ran


# --------------------------------------------------------------------------- #
# CacheService — thread-safety smoke
# --------------------------------------------------------------------------- #
def test_cache_service_is_thread_safe_under_contention():
    s = CacheService(CacheConfig(max_size=64, default_ttl_seconds=60.0))
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            for j in range(200):
                s.set(f"k{i}-{j % 32}", j)  # overlapping keys
                s.get(f"k{i}-{j % 32}")
        except BaseException as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    stats = s.stats()
    assert stats.size <= 64  # bounded by max_size
    # 8 threads × 200 iterations × 1 get each = 1600 gets, plus any misses.
    assert stats.hits + stats.misses == 1600
