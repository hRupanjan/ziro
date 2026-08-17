"""Research-to-document flow e2e: turn gathered material into a document on disk.
`--flavour research --agent writer` (web tools in core, fs_write allow, shell hard-denied).

Two variants:
  * DETERMINISTIC (default) -- seed sources/{a,b,c}.md, each with a unique random token;
    brief.md must quote all three. The tokens on disk are the proof the reads happened, and
    they can't false-pass the echo trap (never named in the prompt).
  * LIVE (ZIRO_E2E_LIVE=1) -- a real DuckDuckGo web_search -> research.md. Keyless DDG can
    rate-limit; a backend error on screen -> pytest.skip (an outage is not a product bug).

Opt-in, self-skipping, LOCAL-ONLY (see conftest.py). Real model turns: slow, token-spending.
Run deliberately:  uv run pytest tests/e2e/test_flow_research_doc.py -v
                   ZIRO_E2E_LIVE=1 uv run pytest tests/e2e/test_flow_research_doc.py -v
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    assert_movement,
    fetch_observations,
    poll_file,
    requires_langfuse,
    requires_shelluse,
)


def seed_sources(ws: Path) -> list[str]:
    """Write sources/{a,b,c}.md, each carrying one unique random token; return the tokens.
    Each token exists ONLY inside its file, so the agent cannot quote it without reading."""
    src = ws / "sources"
    src.mkdir(parents=True, exist_ok=True)
    tokens: list[str] = []
    for name in ("a", "b", "c"):
        tok = uuid.uuid4().hex[:10]
        tokens.append(tok)
        (src / f"{name}.md").write_text(
            f"# Source {name}\n\nThe finding for source {name} is marker {tok}.\n",
            encoding="utf-8")
    return tokens


@requires_shelluse
@requires_langfuse
def test_local_sources_to_brief(ziro_iso, ws):
    """Deterministic: brief.md must quote all three seeded tokens verbatim."""
    toks = seed_sources(ws)
    tui = ziro_iso(agent="writer", flavour="research")
    tui.submit(
        "Read every file under sources/, then write brief.md summarizing them; quote each "
        "source's marker token verbatim.")
    poll_file(ws / "brief.md", contains=toks, timeout_s=240)
    tui.assert_tool_ran("read_file")
    tui.wait_turn_done()
    tui.assert_clean()

    tui.settle()
    assert_movement(fetch_observations(tui.thread, 1), tui.thread, turns=1,
                    expect_nodes={"agent"})  # research flavour runs no input_guard


@pytest.mark.skipif(not os.getenv("ZIRO_E2E_LIVE"),
                    reason="live web research opt-in (ZIRO_E2E_LIVE=1)")
@requires_shelluse
@requires_langfuse
def test_web_research_to_doc(ziro_iso, ws):
    """Live DuckDuckGo search -> research.md with Summary + Sources sections. If the search
    backend errors on screen (rate limit / outage), skip -- that is not a product bug."""
    tui = ziro_iso(agent="writer", flavour="research")
    tui.submit(
        "Search the web for a brief overview of the Rust programming language, then write "
        "research.md with a '## Summary' section and a '## Sources' section listing the URLs.")

    # A backend error surfaces on screen; treat it as an environmental skip, not a red suite.
    for _ in range(120):
        low = tui.screen().lower()
        if (ws / "research.md").exists():
            break
        if "rate limit" in low or "search error" in low or "no results" in low:
            pytest.skip("live web search backend unavailable (rate limit / outage)")
        import time
        time.sleep(1)

    poll_file(ws / "research.md", contains=["## Summary", "## Sources"], timeout_s=60)
    tui.assert_tool_ran("web_search")
    tui.wait_turn_done()
    tui.assert_clean()

    tui.settle()
    assert_movement(fetch_observations(tui.thread, 1), tui.thread, turns=1,
                    expect_nodes={"agent"})  # research flavour runs no input_guard
