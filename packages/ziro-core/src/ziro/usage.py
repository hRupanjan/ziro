"""Per-call model usage for SDK hosts."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import Literal

UsageKind = Literal["chat", "subagent", "background"]


@dataclass(frozen=True, slots=True)
class UsageEvent:
    ts: float
    thread_id: str | None
    root_thread: str | None
    kind: UsageKind
    provider: str
    model: str
    input_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None


UsageListener = Callable[[UsageEvent], None]
_default: UsageListener | None = None
_background_thread: ContextVar[str | None] = ContextVar("ziro_usage_thread")


def check_usage_listener(fn: UsageListener | None) -> None:
    if fn is None:
        return
    if not callable(fn):
        raise TypeError("on_usage must be callable")
    if iscoroutinefunction(fn) or iscoroutinefunction(getattr(fn, "__call__", None)):
        raise TypeError("on_usage must be a plain function, not an async one. Queue the work in it instead.")


def default_usage_listener() -> UsageListener | None:
    return _default


def set_default_usage_listener(fn: UsageListener | None) -> None:
    """Set the fallback for agents without their own listener. None clears it."""
    global _default
    check_usage_listener(fn)
    _default = fn


@contextmanager
def background_call(thread_id: str | None) -> Iterator[None]:
    """Attribute auxiliary calls without changing cache routing or tracing."""
    token = _background_thread.set(thread_id)
    try:
        yield
    finally:
        _background_thread.reset(token)
