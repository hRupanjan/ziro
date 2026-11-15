#!/bin/bash
# Disk guard for long Harbor eval runs. Run it beside the eval, e.g.
#   systemd-run --user --unit=ziro-<job>-guard --collect scripts/eval-resource-guard.sh jobs/<job>.status
# When free disk drops below MIN_FREE_GB (default 10) it prunes stopped containers and
# eval images only. Never the build cache, never images that are not the eval's own.
# It exits once the status file contains DONE (the run script appends that last).
set -u
STATUS=${1:?usage: eval-resource-guard.sh <status-file>}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
LOG=${LOG:-$ROOT/jobs/resource-guard.log}
MIN=${MIN_FREE_GB:-10}
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
free_gb() { df -BG --output=avail / | tail -1 | tr -dc 0-9; }
log "guard started for $STATUS: disk_free=$(free_gb)G"
while true; do
  d=$(free_gb)
  if [ "$d" -lt "$MIN" ]; then
    log "disk_low ${d}G: pruning stopped containers and dangling images"
    docker container prune -f >> "$LOG" 2>&1
    docker image prune -f >> "$LOG" 2>&1
    d=$(free_gb)
    if [ "$d" -lt "$MIN" ]; then
      # eval images only: Harbor task builds (<task>__<id>__env-main, older hb__*) and SWE-bench bases; `docker rmi` refuses one in use
      ids=$(docker images --format '{{.Repository}} {{.ID}}' | awk '$1 ~ /^(hb__|swebench\/)/ || $1 ~ /__env-main$/ {print $2}' | sort -u)
      [ -n "$ids" ] && { log "still ${d}G: removing unused eval images"; docker rmi $ids >> "$LOG" 2>&1; }
    fi
    log "after prune: disk_free=$(free_gb)G"
  fi
  grep -q DONE "$STATUS" 2>/dev/null && { log "eval run DONE: guard exiting"; exit 0; }
  sleep 60
done
