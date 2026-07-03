"""In-memory caching service for tool and function results (F-cache).

A small, reusable, TTL+LRU cache that any subsystem can drop in front of an
expensive call. Two surfaces:

- ``CacheService`` — a class with ``get``/``set``/``delete``/``clear``/``stats``.
  Per-instance, configurable, and thread-safe (single ``threading.Lock`` covers
  the read-modify-write of both the entry and the hit/miss counters).
- ``@cached`` — a decorator that wraps a sync or ``async def`` function. Async
  functions are detected via ``asyncio.iscoroutinefunction`` and the underlying
  coroutine is ``await``ed before the result is stored. Errors propagate without
  being cached (negative caching is intentionally NOT the default — it is
  trivial for a caller to add a one-line ``try/except`` if they want it).

The backend is :class:`cachetools.TTLCache` (LRU eviction + per-entry expiry).
``cachetools`` is process-local, so the cache is shared across coroutines and
threads in one Python process and reset on restart — that is the intended scope
for F-cache. A future Redis/SQLite backend is a swap of the storage class
behind ``CacheService``; the public API does not change.

Disabling the cache (``enabled=False``) returns the wrapped function unchanged,
so call sites and tests can rely on object identity to detect the no-op path
(same convention as ``app.core.retry.apply_retry``).
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from typing import Any, ParamSpec, TypeVar

from cachetools import TTLCache
from pydantic import BaseModel, model_validator

P = ParamSpec("P")
R = TypeVar("R")


class CacheConfig(BaseModel):
    """Policy for a single :class:`CacheService`.

    Defaults: 256 entries, 5-minute TTL, ``enabled=True``. A non-positive
    ``max_size`` or ``default_ttl_seconds`` is rejected so a config typo cannot
    silently turn the cache into a no-op.
    """

    enabled: bool = True
    max_size: int = 256
    default_ttl_seconds: float = 300.0
    # Optional namespace prefix prepended to every key — useful when several
    # subsystems share a single CacheService instance and want to avoid
    # collisions across tool boundaries.
    key_prefix: str = ""

    @model_validator(mode="after")
    def _check(self) -> "CacheConfig":
        if self.max_size < 1:
            raise ValueError("max_size must be >= 1")
        if self.default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be > 0")
        return self


class CacheStats(BaseModel):
    """Snapshot of hit/miss counters for a :class:`CacheService`."""

    hits: int = 0
    misses: int = 0
    size: int = 0
    evictions: int = 0  # LRU/TTL evictions since construction (approximate)

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0


class CacheService:
    """Thread-safe TTL+LRU cache keyed by ``str``.

    Counter updates and entry mutations are protected by a single
    :class:`threading.Lock`; ``TTLCache`` itself is thread-safe for atomic
    ``__getitem__``/``__setitem__`` but the read-modify-write of stats and the
    "is the key still alive?" check need an outer lock to stay consistent.
    """

    def __init__(self, cfg: CacheConfig | None = None) -> None:
        self._cfg = cfg or CacheConfig()
        # cachetools.TTLCache(maxsize, ttl) — ttl is the *default* lifetime; we
        # also support per-entry TTL via ``set(..., ttl=...)`` by storing a
        # custom deadline alongside the value (see ``_entry_expired``).
        self._store: TTLCache[str, tuple[float, Any]] = TTLCache(
            maxsize=self._cfg.max_size, ttl=self._cfg.default_ttl_seconds
        )
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        # ``TTLCache`` does not expose an eviction counter; we track the delta
        # by observing ``len(self._store)`` between get/set calls. This is an
        # approximation, but it's enough for "is anything actually getting
        # evicted?" — not a precise accounting.
        self._evictions = 0
        self._last_size = 0

    # ------------------------------------------------------------------ #
    # Config helpers
    # ------------------------------------------------------------------ #
    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def _full_key(self, key: str) -> str:
        return f"{self._cfg.key_prefix}{key}" if self._cfg.key_prefix else key

    # ------------------------------------------------------------------ #
    # Core ops
    # ------------------------------------------------------------------ #
    def get(self, key: str) -> Any | None:
        """Return the cached value for ``key`` or ``None`` if missing/expired.

        When the cache is disabled this is a constant-time no-op. Expired
        entries are evicted lazily on access (cachetools default) and counted
        as a miss plus zero-or-more evictions.
        """
        if not self._cfg.enabled:
            return None
        full = self._full_key(key)
        with self._lock:
            try:
                deadline, value = self._store[full]
            except KeyError:
                self._misses += 1
                self._update_evictions_locked()
                return None
            # Defensive deadline check — ``TTLCache``'s built-in ttl covers
            # the common case, but a per-entry override (set with a shorter
            # ttl than the default) needs an explicit comparison.
            if time.monotonic() >= deadline:
                del self._store[full]
                self._misses += 1
                self._update_evictions_locked()
                return None
            self._hits += 1
            return value

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        """Store ``value`` for ``key``. ``ttl`` overrides the default lifetime.

        No-op when the cache is disabled. ``ttl`` <= 0 is rejected (a value
        that expires immediately would never be observable).
        """
        if not self._cfg.enabled:
            return
        if ttl is not None and ttl <= 0:
            raise ValueError("ttl must be > 0 when provided")
        lifetime = ttl if ttl is not None else self._cfg.default_ttl_seconds
        full = self._full_key(key)
        deadline = time.monotonic() + lifetime
        with self._lock:
            self._store[full] = (deadline, value)
            self._update_evictions_locked()

    def delete(self, key: str) -> bool:
        """Remove ``key`` if present. Returns ``True`` if a key was removed."""
        if not self._cfg.enabled:
            return False
        full = self._full_key(key)
        with self._lock:
            return self._store.pop(full, None) is not None

    def clear(self) -> None:
        """Drop every entry. Counters are preserved (intentional — clearing
        does not reset observability, so a long-running process still gets a
        meaningful lifetime hit/miss ratio)."""
        with self._lock:
            self._store.clear()
            self._last_size = 0

    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(
                hits=self._hits,
                misses=self._misses,
                size=len(self._store),
                evictions=self._evictions,
            )

    # ------------------------------------------------------------------ #
    # Internal
    # ------------------------------------------------------------------ #
    def _update_evictions_locked(self) -> None:
        """Bump the eviction counter when the store shrinks unexpectedly.

        Must be called WHILE holding ``self._lock``. A new ``TTLCache`` entry
        that pushes out an old one shows up as ``len(store)`` not changing
        (eviction + insertion at the same length); this counter therefore
        reports the LOWER bound of evictions, which is acceptable for ops
        telemetry.
        """
        current = len(self._store)
        if current < self._last_size:
            self._evictions += self._last_size - current
        self._last_size = current


# --------------------------------------------------------------------------- #
# Decorator
# --------------------------------------------------------------------------- #
def _default_key(fn, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    """Build a deterministic cache key for a function call.

    Uses the qualified name + repr of args/kwargs. Repr is not perfect for
    arbitrary objects, but it is good enough for the call sites the cache
    service targets (httpx URLs, pydantic model instances, primitive args).
    A caller that needs a custom key should pass ``key_fn=`` — see below.
    """
    parts = [fn.__qualname__]
    if args:
        parts.extend(repr(a) for a in args)
    for k in sorted(kwargs):
        parts.append(f"{k}={kwargs[k]!r}")
    return "|".join(parts)


def cached(
    service: CacheService,
    *,
    key_fn=None,
    ttl: float | None = None,
):
    """Wrap ``fn`` so its return value is memoized in ``service``.

    Works for both ``def`` and ``async def`` functions — the coroutine
    case is awaited before the result is stored. Errors propagate without
    being cached. When ``service.enabled`` is ``False`` the wrapper is
    a transparent pass-through (object identity preserved).

    Args:
        service: The :class:`CacheService` to use.
        key_fn: Optional ``(args, kwargs) -> str`` override. Defaults to
            ``_default_key`` (qualified name + repr of args/kwargs).
        ttl: Optional per-call TTL override (seconds). ``None`` uses the
            service default.
    """

    def decorator(fn):
        # Bind the key builder now that ``fn`` is in scope.
        if key_fn is not None:
            builder = key_fn
        else:
            def builder(a, k):
                return _default_key(fn, a, k)

        if not service.enabled:
            return fn

        if asyncio.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                key = builder(args, kwargs)
                hit = service.get(key)
                if hit is not None:
                    return hit
                value = await fn(*args, **kwargs)
                service.set(key, value, ttl=ttl)
                return value

            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs):
            key = builder(args, kwargs)
            hit = service.get(key)
            if hit is not None:
                return hit
            value = fn(*args, **kwargs)
            service.set(key, value, ttl=ttl)
            return value

        return sync_wrapper

    return decorator


__all__ = [
    "CacheConfig",
    "CacheService",
    "CacheStats",
    "cached",
]
