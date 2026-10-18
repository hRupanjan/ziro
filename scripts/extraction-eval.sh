#!/usr/bin/env bash
# Memory-extraction cost eval (spec 5.2 / 6 Q1): drive the extraction conversations through
# the real TUI once per (arm, run), recording each run's time window and score for
# tests/evals/extraction_report.py. Arm A = extraction off, arm B = on (every K turns).
# Run on feat/memory-extraction. Paid (cheap-model) calls.
#   ./scripts/extraction-eval.sh [outdir] [runs] [extract_every_k]
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-.nightly/extraction}"; runs="${2:-2}"; k="${3:-3}"
mkdir -p "$out"
cfg=.eval_workspace/.ziro/agents/default/settings.yaml
trap 'rm -f "$cfg"' EXIT
export ZIRO_EVALS=1 ZIRO_EVAL_JUDGE=openrouter ZIRO_EVAL_MODEL="${ZIRO_EVAL_MODEL:-@preset/ziro-test}" \
  ZIRO_RECURSION_LIMIT=18 ZIRO_EVAL_ISOLATE=1 ZIRO_EVAL_DATASET=tests/evals/.dataset_extraction.json
for run in $(seq 1 "$runs"); do
  for arm in A B; do
    rm -f "$cfg"; mkdir -p "$(dirname "$cfg")"
    [ "$arm" = B ] && printf 'memory:\n  extract: true\n  extract_every_k: %s\n' "$k" > "$cfg"
    start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    uv run --group evals python -m tests.evals.tui_driver
    uv run --group evals python -m tests.evals.trace_score || true  # a failing golden is data, not an error
    end=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    cp tests/evals/.tui_score_dataset_extraction.json "$out/$arm$run.score.json"
    printf '{"arm":"%s","run":%s,"start":"%s","end":"%s","score":"%s"}\n' \
      "$arm" "$run" "$start" "$end" "$out/$arm$run.score.json" > "$out/$arm$run.json"
  done
done
