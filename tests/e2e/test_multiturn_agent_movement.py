"""End-to-end TUI test: shell-use drives real ziro over a PTY across two turns;
langfuse verifies agent movement. The reusable harness (env isolation, prompt-echo
trap, langfuse polling, movement asserts) lives in tests/e2e/harness.py -- read its
docstring for the gotchas. Cross-platform (shell-use is a Rust binary; validated live
on Windows).

Opt-in and self-skipping: needs the `shell-use` CLI on PATH and resolvable langfuse
creds. CI without either skips cleanly (see tests/e2e/conftest.py). Real model turns,
so ~60s and token cost. Run it deliberately:
    uv run pytest tests/e2e            # or: -m e2e
"""
from __future__ import annotations

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    assert_movement,
    fetch_observations,
    requires_langfuse,
    requires_shelluse,
)


@requires_shelluse
@requires_langfuse
def test_multiturn_agent_movement(ziro):
    ziro.turn("What is 4919 plus 1000? Reply with only the number.", "5919")
    ziro.assert_clean()
    # turn 2 depends on turn 1: seeing "5920" proves conversational memory carried
    ziro.turn("Add 1 to that number. Reply with only the number.", "5920")
    ziro.assert_clean()

    ziro.settle()                                  # let turn 2 flush before /quit
    obs = fetch_observations(ziro.thread, want_generations=2)
    assert_movement(obs, ziro.thread, turns=2)
