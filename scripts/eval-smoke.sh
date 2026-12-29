#!/usr/bin/env bash
# Cheap-first DeepEval runner for Linux/macOS/WSL. The tiers live in
# tests/evals/smoke.py (shared with eval-smoke.ps1); see --help.
#   ./scripts/eval-smoke.sh [tier0|tier1|tier2|tui|harness] [--model M] [--code off|mixed|only] [--claude-judge]
cd "$(dirname "$0")/.." && exec uv run --group evals python -m tests.evals.smoke "$@"
