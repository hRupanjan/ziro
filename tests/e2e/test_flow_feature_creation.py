"""Feature-creation flow e2e: an autonomous coder builds a small feature across turns --
write code, write a test, run it, then iterate -- with the artifacts on disk as the source
of truth. `--flavour engineering --agent coder` (default_action: allow, allow [shell:*,
fs_write:*], ask []), so writes + host shell run with zero HITL in the headless PTY.

Completion keys on the ARTIFACT (poll_file), immune to the prompt-echo trap: the marker
tokens are random and never named in their own prompt, and appear only once the model has
actually written the file. Shell turns get a larger per-turn timeout (multi-tool + run).

Windows hosts need Git Bash or WSL for coder's bash-mode shell (a shipped F27 requirement).

Opt-in, self-skipping, LOCAL-ONLY (see conftest.py). Real model turns: slow, token-spending.
Run deliberately:  uv run pytest tests/e2e/test_flow_feature_creation.py -v
"""
from __future__ import annotations

import uuid

from harness import (  # type: ignore[import-not-found]  # sibling module, on sys.path via pytest
    assert_movement,
    fetch_observations,
    poll_file,
    requires_langfuse,
    requires_tuitest,
)

SHELL_TURN_MS = "240000"   # multi-tool + shell turns run long

# Seeded starting point: calc.py with add() only. The feature turns extend it.
_CALC_SEED = '''\
def add(a, b):
    """Return a + b."""
    return a + b
'''


@requires_tuitest
@requires_langfuse
def test_feature_creation_flow(ziro_iso, ws):
    (ws / "calc.py").write_text(_CALC_SEED, encoding="utf-8")
    tui = ziro_iso(agent="coder", flavour="engineering")
    t1, t2 = uuid.uuid4().hex[:10], uuid.uuid4().hex[:10]

    # Turn 1: extend + test + run (one prompt, multi-tool turn). Constrain the shell command
    # to `python test_calc.py` -- plain asserts, no pytest dependency in the scrubbed env;
    # bash-mode run_shell tokenizes it identically on every OS.
    tui.submit(
        f"Add a subtract function to calc.py; its docstring must contain the marker {t1}. "
        f"Write test_calc.py using plain asserts, then run it with: python test_calc.py")
    poll_file(ws / "calc.py", contains=[t1], timeout_s=240)   # write happened
    poll_file(ws / "test_calc.py", timeout_s=240)             # tests exist
    tui.assert_tool_ran("run_shell", SHELL_TURN_MS)           # tests ran (after the write)
    tui.wait_turn_done(SHELL_TURN_MS)
    tui.assert_clean()

    # Turn 2: iterate (the edit path) -- add more functions, extend the test, rerun.
    tui.submit(
        f"Now add multiply and divide (divide raises ValueError on zero); extend "
        f"test_calc.py and rerun. Add the marker {t2} to the multiply docstring.")
    poll_file(ws / "calc.py", contains=[t2], timeout_s=240)
    tui.wait_turn_done(SHELL_TURN_MS)
    tui.assert_clean()

    # Layer 3: langfuse movement over the two turns (warn-only on generation shortfall).
    tui.settle()
    obs = fetch_observations(tui.thread, want_generations=2)
    assert_movement(obs, tui.thread, turns=2, expect_nodes={"agent"})
