#!/usr/bin/env bash
# Cheap-first DeepEval runner for Linux/macOS/WSL. Bash port of eval-smoke.ps1;
# keep the two in step. Three tiers, cost climbs with tier.
#
#   tier0    $0       offline re-score of the LAST run's Correctness (no agent, no judge API).
#   tier1    pennies  6-golden slice, cheap agent model, OpenRouter flash judge, hard step cap.
#   tier2    ~$2      full 38 single-turn + multi-turn (3 sim turns), OpenRouter flash judge.
#   tui               real TUI path over tui-test, then offline cascade scoring.
#   harness           behavioral goldens (.dataset_harness.json) through the real TUI:
#                     fs/HITL/shell/subagents/security, graded mostly on file state + tool trace.
#
# Judge defaults to OpenRouter flash here (ZIRO_EVAL_JUDGE=openrouter) so cost is
# visible and bounded. Pass --claude-judge to ride Claude Code auth ($0 API, burns
# Claude quota) instead.
#
# Usage: ./scripts/eval-smoke.sh [tier0|tier1|tier2|tui|harness] [--model M] [--claude-judge]
#   ./scripts/eval-smoke.sh tier1
#   ./scripts/eval-smoke.sh tier2 --claude-judge
#   ./scripts/eval-smoke.sh harness
set -uo pipefail

tier=tier1
# Agent-under-test model. Default = user's cheap OpenRouter preset.
model='@preset/ziro-test'
judge=openrouter
while [ $# -gt 0 ]; do
  case "$1" in
    tier0|tier1|tier2|tui|harness) tier=$1 ;;
    --model) model=${2:?--model needs a value}; shift ;;
    --model=*) model=${1#--model=} ;;
    --claude-judge) judge=claude ;;
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

cd "$(dirname "$0")/.." || exit 1
say() { printf '\033[36m%s\033[0m\n' "$*"; }
uve() { uv run --group evals "$@"; }

# --- tier0: offline re-score, zero spend -------------------------------------
if [ "$tier" = tier0 ]; then
  say "[tier0] offline re-score of last run (no agent, no judge API)"
  ZIRO_EVAL_JUDGE=$judge uve python -m tests.evals.rescore
  exit
fi

# --- shared env for live tiers -----------------------------------------------
export ZIRO_EVALS=1 ZIRO_EVAL_MODEL=$model ZIRO_EVAL_JUDGE=$judge
# Cap flailing turns: recursion_limit returns a partial instead of burning
# dozens of tool steps (the $30/day failure mode). Runner honors this env.
export ZIRO_RECURSION_LIMIT=${ZIRO_RECURSION_LIMIT:-18}

agent=tests/evals/test_ziro_agent.py
chat=tests/evals/test_ziro_chat.py
common=(--ignore-errors --skip-on-missing-params)

# --- harness: behavioral goldens over the real TUI -------------------------
# Each golden acts on a fresh copy of tests/evals/fixtures/eval_ws at
# ./.eval_workspace/eval_ws (the agent's whole workspace);
# the driver captures that golden's expect_files after every turn.
if [ "$tier" = harness ]; then
  say "[harness] behavioral goldens via real TUI, model=$model"
  export ZIRO_EVAL_DATASET=tests/evals/.dataset_harness.json
  # Confine the agent to a scratch workspace so it cannot read the goldens'
  # answer keys in tests/evals (see tui_driver.py _ISOLATE).
  export ZIRO_EVAL_ISOLATE=1
  uve python -m tests.evals.tui_driver || exit
  uve python -m tests.evals.trace_score
  exit
fi

# The single-turn and multi-turn goldens expect search_rag over docs/ and
# README.md, which is only offered when this workspace has a docs index. Build
# it if missing (local embeddings, no API spend).
uve python tests/evals/ensure_rag_index.py || exit

# --- tui: real TUI path over tui-test, then offline cascade scoring --------
if [ "$tier" = tui ]; then
  say "[tui] drive real TUI (tui-test) then score offline"
  uve python -m tests.evals.tui_driver || exit
  uve python -m tests.evals.trace_score
  # A failing golden must not skip the multi-turn pass: remember it, run on.
  single_turn=$?
  # Multi-turn goldens live in the conversational dataset; drive them through
  # the same real-TUI path (harness_turns -> per-turn submit on one thread),
  # scoring each pass before the next reuses the shared .tui_run.json manifest.
  export ZIRO_EVAL_DATASET=tests/evals/.dataset_multiturn.json
  uve python -m tests.evals.tui_driver || exit
  uve python -m tests.evals.trace_score
  multi_turn=$?
  [ "$single_turn" -ne 0 ] && exit "$single_turn"
  exit "$multi_turn"
fi

if [ "$tier" = tier1 ]; then
  say "[tier1] 6-golden slice, model=$model, judge=$judge, step cap=$ZIRO_RECURSION_LIMIT"
  export ZIRO_EVAL_LIMIT=6
  export ZIRO_EVAL_TURN_TIMEOUT=120       # kill wedged turns early
  export ZIRO_EVAL_SPAN_TEXT_CAP=800      # smaller judge prompts
  export ZIRO_EVAL_SPAN_LIST_CAP=6
  export ZIRO_EVAL_JUDGE_REASONING=off    # no reasoning tokens on the judge
  # -c reuses cached metric scores for unchanged cases across reruns.
  uve deepeval test run "$agent" -c "${common[@]}"
  exit
fi

# tier2: full sweep, still on the cheap judge
say "[tier2] full 38 single-turn + multi-turn (3 sim turns), judge=$judge"
export ZIRO_EVAL_MAX_TURNS=3              # multi-turn sim cost is turns * goldens
uve deepeval test run "$agent" "${common[@]}"
uve deepeval test run "$chat" "${common[@]}"
