"""Shared gating for end-to-end TUI tests.

Everything under tests/e2e/ drives a real ziro process over a PTY (tui-test) and
asserts against live langfuse traces. These are LOCAL-ONLY: slow, network-bound,
and token-spending. This conftest guarantees they never run in CI regardless of
how CI invokes pytest, and auto-tags the whole directory with the `e2e` marker so
`-m e2e` / `-m "not e2e"` selection works without per-file boilerplate.
"""
import os
from pathlib import Path

import pytest

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    ZiroTUI,
    isolated_env,
)


def pytest_collection_modifyitems(config, items):
    # This hook is SESSION-GLOBAL: pytest passes every collected item in the whole
    # repo, not just those under tests/e2e/. Guard on path or the CI skip below marks
    # the ENTIRE suite skipped (2470 tests) and mis-tags everything `e2e`.
    ci_skip = pytest.mark.skip(reason="e2e: local-only, not run in CI") if os.getenv("CI") else None
    for item in items:
        if "tests/e2e/" not in item.nodeid.replace("\\", "/"):
            continue
        item.add_marker(pytest.mark.e2e)
        # tests/e2e/hermetic needs no key, no Langfuse and no network (a local scripted model), so CI
        # may run it where tui-test exists; it stays out of `-m "not e2e"` because a launch costs ~8 s.
        if ci_skip is not None and "tests/e2e/hermetic/" not in item.nodeid.replace("\\", "/"):
            item.add_marker(ci_skip)


@pytest.fixture()
def ziro(ws, e2e_home):
    """A fresh live ziro TUI on its own langfuse thread, torn down after the test.
    Isolated like ziro_iso (tmp ZIRO_HOME + workspace, user 'e2e', chat flavour), so it
    never stops at the real home's user/flavour picker. Only runs for un-skipped tests,
    so the tui-test/langfuse guards gate it."""
    tui = ZiroTUI(user="e2e", agent="default", flavour="chat", cwd=ws,
                  env=isolated_env(e2e_home, ws))
    tui.start()
    try:
        yield tui
    finally:
        tui.stop()


@pytest.fixture(scope="session")
def e2e_home(tmp_path_factory) -> Path:
    """One tmp ZIRO_HOME shared across the flow tests, so the OpenRouter model-catalog
    refetch (TTL 24h) and users.json are paid once per run, not per test. Workspaces
    stay per-test (the `ws` fixture)."""
    return tmp_path_factory.mktemp("ziro-home")


@pytest.fixture()
def ws(tmp_path) -> Path:
    """A per-test throwaway workspace: cwd for the child, confinement anchor for its
    fs/shell/RAG. Artifacts land here and never touch the repo."""
    return tmp_path


@pytest.fixture()
def ziro_iso(ws, e2e_home):
    """Factory: ziro_iso(agent=..., flavour=...) -> a started ZiroTUI in an isolated tmp
    workspace (user 'e2e' pre-resolves the wizard). Every TUI it hands out is stopped
    after the test."""
    made: list[ZiroTUI] = []

    def _make(*, agent: str, flavour: str) -> ZiroTUI:
        tui = ZiroTUI(user="e2e", agent=agent, flavour=flavour, cwd=ws,
                      env=isolated_env(e2e_home, ws))
        tui.start()
        made.append(tui)
        return tui

    yield _make
    for t in made:
        t.stop()
