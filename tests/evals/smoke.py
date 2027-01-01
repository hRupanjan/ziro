"""Cheap-first DeepEval runner. Three tiers, cost climbs with tier.

  tier0    $0       offline re-score of the LAST run's Correctness (no agent, no judge API).
  tier1    pennies  6-golden slice, cheap agent model, OpenRouter flash judge, hard step cap.
  tier2    ~$2      full 38 single-turn + multi-turn (3 sim turns), OpenRouter flash judge.
  tui               real TUI path over tui-test, then offline cascade scoring.
  harness           behavioral goldens (.dataset_harness.json) through the real TUI:
                    fs/HITL/shell/subagents/security, graded mostly on file state + tool trace.

Judge defaults to OpenRouter flash (ZIRO_EVAL_JUDGE=openrouter) so cost is visible and
bounded. --claude-judge rides Claude Code auth ($0 API, burns Claude quota) instead.

The single source of truth for scripts/eval-smoke.ps1 and scripts/eval-smoke.sh, which
only forward their arguments here:
    uv run --group evals python -m tests.evals.smoke [tier] [--model M] [--code off|mixed|only] [--claude-judge]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_AGENT = "tests/evals/test_ziro_agent.py"
_CHAT = "tests/evals/test_ziro_chat.py"
_COMMON = ["--ignore-errors", "--skip-on-missing-params"]


def _say(msg: str) -> None:
    print(f"\033[36m{msg}\033[0m", flush=True)


def _py(*args: str) -> int:
    return subprocess.call([sys.executable, *args], cwd=_REPO)


def _deepeval(*args: str) -> int:
    # The deepeval console script lives next to this interpreter in the evals venv.
    exe = Path(sys.executable).with_name("deepeval")
    return subprocess.call([str(exe), "test", "run", *args], cwd=_REPO)


def _drive_and_score() -> int:
    """Drive the real TUI over the current ZIRO_EVAL_DATASET, then score offline."""
    rc = _py("-m", "tests.evals.tui_driver")
    return rc if rc else _py("-m", "tests.evals.trace_score")


def run(tier: str, model: str, judge: str, code: str = "off") -> int:
    env = os.environ
    env["ZIRO_EVAL_JUDGE"] = judge

    # --- tier0: offline re-score, zero spend ---------------------------------
    if tier == "tier0":
        _say("[tier0] offline re-score of last run (no agent, no judge API)")
        return _py("-m", "tests.evals.rescore")

    # --- shared env for live tiers -------------------------------------------
    env["ZIRO_EVALS"] = "1"
    env["ZIRO_EVAL_MODEL"] = model
    env["ZIRO_EVAL_CODE"] = code  # tui_driver writes it to each golden's settings
    # Cap flailing turns: recursion_limit returns a partial instead of burning
    # dozens of tool steps (the $30/day failure mode). Runner honors this env.
    env.setdefault("ZIRO_RECURSION_LIMIT", "18")

    # --- harness: behavioral goldens over the real TUI -----------------------
    # Each golden acts on a fresh copy of tests/evals/fixtures/eval_ws at
    # ./.eval_workspace/eval_ws (the agent's whole workspace);
    # the driver captures that golden's expect_files after every turn.
    if tier == "harness":
        _say(f"[harness] behavioral goldens via real TUI, model={model}")
        env["ZIRO_EVAL_DATASET"] = "tests/evals/.dataset_harness.json"
        # Confine the agent to a scratch workspace so it cannot read the goldens'
        # answer keys in tests/evals (see tui_driver.py _ISOLATE).
        env["ZIRO_EVAL_ISOLATE"] = "1"
        return _drive_and_score()

    # The single-turn and multi-turn goldens expect search_rag over docs/ and
    # README.md, which is only offered when this workspace has a docs index. Build
    # it if missing (local embeddings, no API spend).
    rc = _py("tests/evals/ensure_rag_index.py")
    if rc:
        return rc

    # --- tui: real TUI path over tui-test, then offline cascade scoring ------
    if tier == "tui":
        _say("[tui] drive real TUI (tui-test) then score offline")
        rc = _py("-m", "tests.evals.tui_driver")
        if rc:
            return rc
        # A failing golden must not skip the multi-turn pass: remember it, run on.
        single_turn = _py("-m", "tests.evals.trace_score")
        # Multi-turn goldens live in the conversational dataset; drive them through
        # the same real-TUI path (harness_turns -> per-turn submit on one thread),
        # scoring each pass before the next reuses the shared .tui_run.json manifest.
        env["ZIRO_EVAL_DATASET"] = "tests/evals/.dataset_multiturn.json"
        multi_turn = _drive_and_score()
        return single_turn or multi_turn

    if tier == "tier1":
        _say(f"[tier1] 6-golden slice, model={model}, judge={judge}, "
             f"step cap={env['ZIRO_RECURSION_LIMIT']}")
        env["ZIRO_EVAL_LIMIT"] = "6"
        env["ZIRO_EVAL_TURN_TIMEOUT"] = "120"     # kill wedged turns early
        env["ZIRO_EVAL_SPAN_TEXT_CAP"] = "800"    # smaller judge prompts
        env["ZIRO_EVAL_SPAN_LIST_CAP"] = "6"
        env["ZIRO_EVAL_JUDGE_REASONING"] = "off"  # no reasoning tokens on the judge
        # -c reuses cached metric scores for unchanged cases across reruns.
        return _deepeval(_AGENT, "-c", *_COMMON)

    # tier2: full sweep, still on the cheap judge
    _say(f"[tier2] full 38 single-turn + multi-turn (3 sim turns), judge={judge}")
    env["ZIRO_EVAL_MAX_TURNS"] = "3"              # multi-turn sim cost is turns * goldens
    agent = _deepeval(_AGENT, *_COMMON)
    return _deepeval(_CHAT, *_COMMON) or agent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="eval-smoke", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tier", nargs="?", default="tier1",
                    choices=["tier0", "tier1", "tier2", "tui", "harness"])
    # Agent-under-test model. Default = user's cheap OpenRouter preset.
    ap.add_argument("--model", default="@preset/ziro-test")
    ap.add_argument("--claude-judge", action="store_true",
                    help="use the Claude Code session judge ($0 API) instead of OpenRouter flash")
    ap.add_argument("--code", choices=["off", "mixed", "only"], default="off",
                    help="call tools from code (F60); tiers tui and harness only, needs the `code` extra")
    a = ap.parse_args(argv)
    if a.code != "off" and a.tier not in ("tui", "harness"):
        ap.error("--code works with the tiers tui and harness: the others run on your own agent settings")
    return run(a.tier, a.model, "claude" if a.claude_judge else "openrouter", a.code)


if __name__ == "__main__":
    sys.exit(main())
