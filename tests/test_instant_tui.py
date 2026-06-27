"""F26 — Instant Usable TUI.

Offline: the TUI is driven with a light fake runner (no real graph/model/torch), and
the build-readiness gate is exercised directly. The invariant under test is "fast AND
works": the shell renders + accepts input before the engine is built, and input typed
in the gap is queued, then runs in order once the runner attaches — nothing removed.
"""

from __future__ import annotations

from tests.test_startup_mcp import _make_runner


# --------------------------------------------------------------------------- #
# Task 1 — startup_status.build_ready gate
# --------------------------------------------------------------------------- #
def test_startup_status_build_ready(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)

    from app.core import embeddings as emb

    class _Prov:
        def is_ready(self):
            return True

    monkeypatch.setattr(emb, "get_provider", lambda: _Prov())

    r.graph = None
    s = r.startup_status()
    assert s["build_ready"] is False
    assert s["ready"] is False        # ready requires the build too

    r.graph = object()                # sentinel "compiled graph"
    s = r.startup_status()
    assert s["build_ready"] is True
    assert s["ready"] is True         # build + model + (no MCP task) settled
