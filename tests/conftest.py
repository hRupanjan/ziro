"""Test harness helpers.

The repo has no ``pytest-asyncio`` dependency; existing async tests wrap their
coroutine in an explicit ``asyncio.run`` helper. This hook lets a plain
``async def test_*`` (used by ``tests/test_subagents.py``) run without that
boilerplate: when pytest hits a coroutine test function, execute it via
``asyncio.run``. Sync tests are untouched (the hook returns ``None`` and pytest
falls back to its normal call path).
"""

from __future__ import annotations

import asyncio
import inspect

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    func = pyfuncitem.obj
    if inspect.iscoroutinefunction(func):
        sig = inspect.signature(func)
        kwargs = {n: pyfuncitem.funcargs[n] for n in sig.parameters if n in pyfuncitem.funcargs}
        asyncio.run(func(**kwargs))
        return True
    return None


@pytest.fixture(autouse=True)
def _neutralize_default_provider(monkeypatch):
    """Isolate every test from a machine-level ``ZIRO_LLM_PROVIDER`` (e.g. a
    developer's ``~/.ziro/.env`` pinning a non-openrouter default). Most tests
    assume the OpenRouter default provider/model; a polluted env would flip
    ``get_default_provider()`` and build an ``AnthropicAdapter`` where OpenRouter
    is expected. A test that needs a specific default sets it via
    ``monkeypatch.setenv``, which overrides this."""
    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)


@pytest.fixture(autouse=True)
def _reset_active_flavour():
    """flavour-core: a leaked process-global active flavour would corrupt later
    tests in this session (policy overlays, agent filtering, ...). Reset it
    after every test, regardless of how it was set (set_active_flavour directly,
    apply_flavour_choice, an engine build, ...)."""
    yield
    from ziro.core.flavour_runtime import set_active_flavour

    set_active_flavour(None)
