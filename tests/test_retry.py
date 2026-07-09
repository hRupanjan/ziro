"""Tests for the message-sending failure retry layer (F03).

Covers: exception classification, apply_retry identity/wrap semantics,
transient recovery, terminal fail-fast, attempt exhaustion, RetryConfig
validation, and load_retry_config precedence (meta > env > default).
"""

from __future__ import annotations

import importlib

import httpx
import pytest
import yaml
from langchain_core.runnables import RunnableLambda


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
class Flaky:
    """Callable that raises ``exc`` the first ``fails`` calls, then returns ``result``."""

    def __init__(self, fails: int, exc: BaseException, result="ok"):
        self.calls = 0
        self.fails = fails
        self.exc = exc
        self.result = result

    def __call__(self, _):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.exc
        return self.result


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    """Make tenacity backoff instantaneous so retry tests don't really sleep."""
    import time

    import tenacity.nap

    noop = lambda *_a, **_k: None  # noqa: E731
    monkeypatch.setattr(time, "sleep", noop)
    monkeypatch.setattr(tenacity.nap, "sleep", noop, raising=False)
    # Some tenacity builds reference an inner ``time`` module on nap.
    inner = getattr(tenacity.nap, "time", None)
    if inner is not None and hasattr(inner, "sleep"):
        monkeypatch.setattr(inner, "sleep", noop)


# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------
def test_retryable_exceptions_includes_transient():
    from ziro.core.retry import retryable_exceptions

    types = retryable_exceptions()
    assert httpx.TimeoutException in types
    assert httpx.ConnectError in types

    import openai

    assert openai.RateLimitError in types
    assert openai.APITimeoutError in types
    assert openai.InternalServerError in types


def test_retryable_exceptions_excludes_terminal():
    from ziro.core.retry import retryable_exceptions

    types = retryable_exceptions()

    import openai

    assert openai.BadRequestError not in types
    assert openai.AuthenticationError not in types
    assert openai.NotFoundError not in types


def test_retryable_exceptions_never_empty(monkeypatch):
    """Import-guard floor: if neither lib resolves, fall back to (Exception,)."""
    import ziro.core.retry as retry

    monkeypatch.setattr(retry, "_httpx_types", lambda: [])
    monkeypatch.setattr(retry, "_openai_types", lambda: [])
    assert retry.retryable_exceptions() == (Exception,)


# --------------------------------------------------------------------------
# RetryConfig validation
# --------------------------------------------------------------------------
def test_retryconfig_rejects_zero_attempts():
    from ziro.core.retry import RetryConfig

    with pytest.raises(ValueError):
        RetryConfig(max_attempts=0)


def test_retryconfig_rejects_inverted_delays():
    from ziro.core.retry import RetryConfig

    with pytest.raises(ValueError):
        RetryConfig(base_delay=10.0, max_delay=1.0)


def test_retryconfig_defaults_sane():
    from ziro.core.retry import RetryConfig

    cfg = RetryConfig()
    assert cfg.enabled is True
    assert cfg.max_attempts >= 1


# --------------------------------------------------------------------------
# apply_retry identity / wrap
# --------------------------------------------------------------------------
def test_apply_retry_disabled_is_identity():
    from ziro.core.retry import RetryConfig, apply_retry

    r = RunnableLambda(lambda x: x)
    assert apply_retry(r, RetryConfig(enabled=False)) is r


def test_apply_retry_single_attempt_is_identity():
    from ziro.core.retry import RetryConfig, apply_retry

    r = RunnableLambda(lambda x: x)
    assert apply_retry(r, RetryConfig(max_attempts=1)) is r


def test_apply_retry_enabled_wraps():
    from ziro.core.retry import RetryConfig, apply_retry

    r = RunnableLambda(lambda x: x)
    wrapped = apply_retry(r, RetryConfig(max_attempts=3))
    assert wrapped is not r


# --------------------------------------------------------------------------
# Behavior: recovery / fail-fast / exhaustion
# --------------------------------------------------------------------------
def test_recovers_from_transient_timeout():
    from ziro.core.retry import RetryConfig, apply_retry

    flaky = Flaky(fails=2, exc=httpx.ReadTimeout("stall"), result="answer")
    wrapped = apply_retry(RunnableLambda(flaky), RetryConfig(max_attempts=3))

    assert wrapped.invoke("hi") == "answer"
    assert flaky.calls == 3  # 2 failures + 1 success


def test_recovers_from_rate_limit():
    import openai

    from ziro.core.retry import RetryConfig, apply_retry

    resp = httpx.Response(429, request=httpx.Request("POST", "http://x"))
    exc = openai.RateLimitError("429", response=resp, body=None)
    flaky = Flaky(fails=1, exc=exc, result="answer")
    wrapped = apply_retry(RunnableLambda(flaky), RetryConfig(max_attempts=3))

    assert wrapped.invoke("hi") == "answer"
    assert flaky.calls == 2


def test_terminal_error_fails_fast():
    """A non-retryable exception raises on the first attempt, no backoff loop."""
    from ziro.core.retry import RetryConfig, apply_retry

    flaky = Flaky(fails=99, exc=ValueError("terminal"))
    wrapped = apply_retry(RunnableLambda(flaky), RetryConfig(max_attempts=3))

    with pytest.raises(ValueError):
        wrapped.invoke("hi")
    assert flaky.calls == 1


def test_exhaustion_raises_after_max_attempts():
    from ziro.core.retry import RetryConfig, apply_retry

    flaky = Flaky(fails=99, exc=httpx.ReadTimeout("always"))
    wrapped = apply_retry(RunnableLambda(flaky), RetryConfig(max_attempts=3))

    with pytest.raises(Exception):
        wrapped.invoke("hi")
    assert flaky.calls == 3  # exactly max_attempts underlying calls


# --------------------------------------------------------------------------
# load_retry_config precedence: meta field > env > default
# --------------------------------------------------------------------------
def test_load_retry_config_meta_beats_env(tmp_path, monkeypatch):
    import ziro.core.config as config

    importlib.reload(config)
    monkeypatch.setenv("OPENROUTER_MAX_RETRIES", "7")
    meta = tmp_path / "meta.yaml"
    meta.write_text(yaml.dump({"retry": {"max_attempts": 5}}))

    cfg = config.load_retry_config(meta)
    assert cfg.max_attempts == 5


def test_load_retry_config_env_when_no_meta_field(tmp_path, monkeypatch):
    import ziro.core.config as config

    importlib.reload(config)
    monkeypatch.setenv("OPENROUTER_MAX_RETRIES", "7")
    meta = tmp_path / "meta.yaml"
    meta.write_text(yaml.dump({"retry": {"base_delay": 2.0}}))

    cfg = config.load_retry_config(meta)
    assert cfg.max_attempts == 7
    assert cfg.base_delay == 2.0


def test_load_retry_config_default_when_missing(tmp_path, monkeypatch):
    import ziro.core.config as config

    importlib.reload(config)
    monkeypatch.delenv("OPENROUTER_MAX_RETRIES", raising=False)
    cfg = config.load_retry_config(tmp_path / "nope.yaml")
    assert cfg.max_attempts == 3
