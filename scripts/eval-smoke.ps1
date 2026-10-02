<#
.SYNOPSIS
  Cheap-first DeepEval runner. Three tiers, cost climbs with tier.

  tier0  $0     offline re-score of the LAST run's Correctness (no agent, no judge API).
  tier1  pennies  6-golden slice, cheap agent model, OpenRouter flash judge, hard step cap.
  tier2  ~$2    full 38 single-turn + multi-turn (3 sim turns), OpenRouter flash judge.
  harness       behavioral goldens (.dataset_harness.json) through the real TUI:
                fs/HITL/shell/subagents/security, graded mostly on file state + tool trace.

  Judge defaults to OpenRouter flash here (ZIRO_EVAL_JUDGE=openrouter) so cost is
  visible and bounded. Pass -ClaudeJudge to ride Claude Code auth ($0 API, burns
  Claude quota) instead.

.EXAMPLE
  ./scripts/eval-smoke.ps1 tier1
  ./scripts/eval-smoke.ps1 tier0
  ./scripts/eval-smoke.ps1 tier2 -ClaudeJudge
  ./scripts/eval-smoke.ps1 harness
#>
[CmdletBinding()]
param(
  [ValidateSet('tier0', 'tier1', 'tier2', 'tui', 'harness')]
  [string]$Tier = 'tier1',
  # Agent-under-test model. Default = user's cheap OpenRouter preset.
  [string]$Model = '@preset/ziro-test',
  # Use the Claude Code session judge ($0 API) instead of OpenRouter flash.
  [switch]$ClaudeJudge
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

# --- tier0: offline re-score, zero spend -------------------------------------
if ($Tier -eq 'tier0') {
  Write-Host "[tier0] offline re-score of last run (no agent, no judge API)" -ForegroundColor Cyan
  if ($ClaudeJudge) { $env:ZIRO_EVAL_JUDGE = 'claude' } else { $env:ZIRO_EVAL_JUDGE = 'openrouter' }
  uv run --group evals python -m tests.evals.rescore
  exit $LASTEXITCODE
}

# --- shared env for live tiers -----------------------------------------------
$env:ZIRO_EVALS = '1'
$env:ZIRO_EVAL_MODEL = $Model
if ($ClaudeJudge) { $env:ZIRO_EVAL_JUDGE = 'claude' } else { $env:ZIRO_EVAL_JUDGE = 'openrouter' }
# Cap flailing turns: recursion_limit returns a partial instead of burning
# dozens of tool steps (the $30/day failure mode). Runner honors this env.
if (-not $env:ZIRO_RECURSION_LIMIT) { $env:ZIRO_RECURSION_LIMIT = '18' }

$agent = 'tests/evals/test_ziro_agent.py'
$chat = 'tests/evals/test_ziro_chat.py'
$common = '--ignore-errors', '--skip-on-missing-params'

# --- harness: behavioral goldens over the real TUI -------------------------
# Each golden acts on a fresh copy of tests/evals/fixtures/eval_ws at
# ./.eval_workspace/eval_ws (the agent's whole workspace);
# the driver captures that golden's expect_files after every turn.
if ($Tier -eq 'harness') {
  Write-Host "[harness] behavioral goldens via real TUI, model=$Model" -ForegroundColor Cyan
  $env:ZIRO_EVAL_DATASET = 'tests/evals/.dataset_harness.json'
  # Confine the agent to a scratch workspace so it cannot read the goldens'
  # answer keys in tests/evals (see tui_driver.py _ISOLATE).
  $env:ZIRO_EVAL_ISOLATE = '1'
  uv run --group evals python -m tests.evals.tui_driver
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  uv run --group evals python -m tests.evals.trace_score
  exit $LASTEXITCODE
}

# The single-turn and multi-turn goldens expect search_rag over docs/ and
# README.md, which is only offered when this workspace has a docs index. Build
# it if missing (local embeddings, no API spend).
uv run --group evals python tests/evals/ensure_rag_index.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# --- tui: real TUI path over shell-use, then offline cascade scoring --------
if ($Tier -eq 'tui') {
  Write-Host "[tui] drive real TUI (shell-use) then score offline" -ForegroundColor Cyan
  $env:ZIRO_EVALS = '1'
  $env:ZIRO_EVAL_MODEL = $Model
  if (-not $env:ZIRO_RECURSION_LIMIT) { $env:ZIRO_RECURSION_LIMIT = '18' }
  if ($ClaudeJudge) { $env:ZIRO_EVAL_JUDGE = 'claude' } else { $env:ZIRO_EVAL_JUDGE = 'openrouter' }
  uv run --group evals python -m tests.evals.tui_driver
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  uv run --group evals python -m tests.evals.trace_score
  # A failing golden must not skip the multi-turn pass: remember it, run on.
  $singleTurn = $LASTEXITCODE
  # Multi-turn goldens live in the conversational dataset; drive them through
  # the same real-TUI path (harness_turns -> per-turn submit on one thread),
  # scoring each pass before the next reuses the shared .tui_run.json manifest.
  $env:ZIRO_EVAL_DATASET = 'tests/evals/.dataset_multiturn.json'
  uv run --group evals python -m tests.evals.tui_driver
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  uv run --group evals python -m tests.evals.trace_score
  if ($singleTurn -ne 0) { exit $singleTurn }
  exit $LASTEXITCODE
}

if ($Tier -eq 'tier1') {
  Write-Host "[tier1] 6-golden slice, model=$Model, judge=$env:ZIRO_EVAL_JUDGE, step cap=$env:ZIRO_RECURSION_LIMIT" -ForegroundColor Cyan
  $env:ZIRO_EVAL_LIMIT = '6'
  $env:ZIRO_EVAL_TURN_TIMEOUT = '120'      # kill wedged turns early
  $env:ZIRO_EVAL_SPAN_TEXT_CAP = '800'     # smaller judge prompts
  $env:ZIRO_EVAL_SPAN_LIST_CAP = '6'
  $env:ZIRO_EVAL_JUDGE_REASONING = 'off'   # no reasoning tokens on the judge
  # -c reuses cached metric scores for unchanged cases across reruns.
  uv run --group evals deepeval test run $agent -c @common
  exit $LASTEXITCODE
}

# tier2: full sweep, still on the cheap judge
Write-Host "[tier2] full 38 single-turn + multi-turn (3 sim turns), judge=$env:ZIRO_EVAL_JUDGE" -ForegroundColor Cyan
$env:ZIRO_EVAL_MAX_TURNS = '3'             # multi-turn sim cost is turns * goldens
uv run --group evals deepeval test run $agent @common
uv run --group evals deepeval test run $chat @common
