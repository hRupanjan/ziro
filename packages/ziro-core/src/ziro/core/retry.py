"""Transport-level retry for provider (OpenRouter) calls.

Wraps the agent's ``ChatOpenAI`` Runnable in bounded exponential-backoff retry so
a transient timeout / 429 / 5xx is recovered transparently before any error turn
is surfaced. Terminal failures (auth, 400, 404, 422) are *absent* from the
retryable set and therefore fail fast.

The wrap lives on the Runnable (``with_retry``), so the agent-node call site is
unchanged and Langfuse emits one span per attempt automatically.
"""

from __future__ import annotations

from pydantic import BaseModel, model_validator


class RetryConfig(BaseModel):
    """Retry policy for a single agent's provider calls.

    Precedence when loaded: explicit ``meta.yaml`` field > ``OPENROUTER_*`` env >
    these library defaults. ``enabled=False`` or ``max_attempts<=1`` disables the
    wrap entirely (exactly pre-feature behaviour).
    """

    enabled: bool = True
    max_attempts: int = 3  # total tries incl. the first (tenacity stop_after_attempt)
    exponential_jitter: bool = True
    base_delay: float = 1.0  # seconds; first backoff ~base_delay
    max_delay: float = 20.0  # per-attempt backoff cap
    max_elapsed: float | None = 60.0  # optional total wall-clock cap (storm guard)

    @model_validator(mode="after")
    def _check(self) -> "RetryConfig":
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay <= 0 or self.max_delay < self.base_delay:
            raise ValueError("require 0 < base_delay <= max_delay")
        return self


def _httpx_types() -> list[type[BaseException]]:
    try:
        import httpx

        return [httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError]
    except Exception:
        return []


def _openai_types() -> list[type[BaseException]]:
    try:
        import openai
    except Exception:
        return []
    out: list[type[BaseException]] = []
    for name in (
        "APITimeoutError",
        "APIConnectionError",
        "RateLimitError",
        "InternalServerError",
    ):
        t = getattr(openai, name, None)
        if isinstance(t, type):
            out.append(t)
    return out


def retryable_exceptions() -> tuple[type[BaseException], ...]:
    """Transient exception types worth retrying.

    Import-guarded: a missing/renamed ``openai`` or ``httpx`` symbol degrades to
    whatever resolves rather than crashing import. Never empty — the ``(Exception,)``
    floor keeps a failure bounded even in the (impossible) total-miss case. Terminal
    types (400/401/403/404/422) are deliberately absent so they fail fast.
    """
    types = _httpx_types() + _openai_types()
    return tuple(types) or (Exception,)


def apply_retry(runnable, cfg: RetryConfig):
    """Wrap a Runnable in bounded exponential-backoff retry.

    Returns the runnable unchanged when retry is disabled or a single attempt is
    configured (identity), so callers and tests can rely on object identity to
    detect the no-op path.
    """
    if not cfg.enabled or cfg.max_attempts <= 1:
        return runnable
    return runnable.with_retry(
        retry_if_exception_type=retryable_exceptions(),
        stop_after_attempt=cfg.max_attempts,
        wait_exponential_jitter=cfg.exponential_jitter,
    )
