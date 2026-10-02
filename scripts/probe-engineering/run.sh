#!/usr/bin/env bash
# Run one engineering-flavour coding probe against a fixture repo, headless.
#   REPO=<fixture> OUT=<dir> ./run.sh <name> "<prompt>"
# Resets the fixture first, then records the reply (<name>.json), stderr, exit
# code + wall time (<name>.meta), git status/diff, and a unittest run.
# ZIRO defaults to the installed release; ZIRO_AGENT defaults to coder.
set -u
P=${REPO:?set REPO to a fixture repo}
OUT=${OUT:-$PWD}
ZIRO=${ZIRO:-$HOME/.ziro/versions/$(cat "$HOME/.ziro/current")/Scripts/ziro.exe}
cd "$P"
git checkout -q -- . && git clean -qfd -e .ziro
export ZIRO_WORKSPACE="$(cygpath -w "$P" 2>/dev/null || echo "$P")"
start=$(date +%s)
"$ZIRO" --flavour engineering --agent "${ZIRO_AGENT:-coder}" --thread "probe-$1" -p "$2" --json > "$OUT/$1.json" 2> "$OUT/$1.err"
echo "exit=$? secs=$(( $(date +%s) - start ))" > "$OUT/$1.meta"
git status --porcelain > "$OUT/$1.status"; git diff > "$OUT/$1.diff"
python -m unittest 2> "$OUT/$1.tests" >/dev/null; echo "tests_exit=$?" >> "$OUT/$1.meta"
# Tool-call trace from the fixture's checkpointer (run with ziro's own python):
#   DB=<fixture>/.ziro/data/checkpoints.db <ziro-python> trace.py probe-<name>
