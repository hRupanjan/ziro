<#
.SYNOPSIS
  Cheap-first DeepEval runner. The tiers live in tests/evals/smoke.py (shared with
  eval-smoke.sh); run `./scripts/eval-smoke.ps1 -Help` for the full description.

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
  # Call tools from code (F60); tiers tui and harness only.
  [ValidateSet('off', 'mixed', 'only')]
  [string]$Code = 'off',
  # Use the Claude Code session judge ($0 API) instead of OpenRouter flash.
  [switch]$ClaudeJudge,
  [switch]$Help
)

Set-Location (Split-Path -Parent $PSScriptRoot)
$smokeArgs = if ($Help) { @('--help') } else { @($Tier, '--model', $Model, '--code', $Code) }
if ($ClaudeJudge) { $smokeArgs += '--claude-judge' }
uv run --group evals python -m tests.evals.smoke @smokeArgs
exit $LASTEXITCODE
