"""Shared gating for end-to-end TUI tests.

Everything under tests/e2e/ drives a real ziro process over a PTY (shell-use) and
asserts against live langfuse traces. These are LOCAL-ONLY: slow, network-bound,
and token-spending. This conftest guarantees they never run in CI regardless of
how CI invokes pytest, and auto-tags the whole directory with the `e2e` marker so
`-m e2e` / `-m "not e2e"` selection works without per-file boilerplate.
"""
import os

import pytest

from harness import ZiroTUI  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest


def pytest_collection_modifyitems(config, items):
    # CI sets CI=true (GitHub Actions and most others). Skip the whole dir there.
    ci_skip = pytest.mark.skip(reason="e2e: local-only, not run in CI") if os.getenv("CI") else None
    for item in items:
        item.add_marker(pytest.mark.e2e)
        if ci_skip is not None:
            item.add_marker(ci_skip)


@pytest.fixture()
def ziro():
    """A fresh live ziro TUI on its own langfuse thread, torn down after the test.
    Only runs for un-skipped tests, so the shell-use/langfuse guards gate it."""
    tui = ZiroTUI()
    tui.start()
    try:
        yield tui
    finally:
        tui.stop()
