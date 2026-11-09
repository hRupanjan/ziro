"""Summarize Harbor job dirs of ziro runs: one row per trial, then one per job.

    uv run python evals/harbor/report.py jobs/<on> jobs/<off>

Per trial: reward, ziro's exit code (3 = step limit), agent wall time, and from
the ziro home that synced back with the trial, the subagent threads spawned and
the tokens the parent and children used (``usage_metadata`` on AI messages).
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver


def thread_tokens(db: Path) -> dict[str, int]:
    """Total tokens per thread id, read from each thread's latest checkpoint."""
    seen: dict[str, int] = {}
    with SqliteSaver.from_conn_string(str(db)) as saver:
        for cp in saver.list(None):  # newest first per thread
            tid = cp.config["configurable"]["thread_id"]
            if tid in seen:
                continue
            msgs = cp.checkpoint.get("channel_values", {}).get("messages", [])
            seen[tid] = sum((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0) for m in msgs)
    return seen


def _seconds(span: dict[str, Any] | None) -> float | None:
    if not span or not span.get("started_at") or not span.get("finished_at"):
        return None
    start, end = (datetime.fromisoformat(span[k]) for k in ("started_at", "finished_at"))
    return (end - start).total_seconds()


def trial_row(trial: Path) -> dict[str, Any]:
    result = json.loads((trial / "result.json").read_text())
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    agent = trial / "agent"
    exit_file = agent / "exit_code"
    tokens: dict[str, int] = {}
    for db in (agent / "ziro-home").rglob("checkpoints.db"):
        tokens.update(thread_tokens(db))
    children = [t for t in tokens if "::sub::" in t]
    return {
        "task": result.get("task_name"),
        "reward": rewards.get("reward"),
        "exit": exit_file.read_text().strip() if exit_file.exists() else None,
        "error": (result.get("exception_info") or {}).get("exception_type"),
        "agent_s": _seconds(result.get("agent_execution")),
        "spawns": len(children),
        "tokens": sum(tokens.values()),
        "child_tokens": sum(tokens[t] for t in children),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_task: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r["reward"] or 0.0)
    n = len(rows)
    return {
        "trials": n,
        "mean_reward": sum(r["reward"] or 0.0 for r in rows) / n if n else 0.0,
        # pass^k: share of tasks where EVERY trial passed (pass@k: at least one).
        "pass^k": sum(all(v == 1.0 for v in vs) for vs in by_task.values()) / len(by_task) if by_task else 0.0,
        "pass@k": sum(any(v == 1.0 for v in vs) for vs in by_task.values()) / len(by_task) if by_task else 0.0,
        "step_limit": sum(r["exit"] == "3" for r in rows),
        "errors": sum(r["error"] is not None for r in rows),
        "mean_tokens": sum(r["tokens"] for r in rows) / n if n else 0.0,
        "mean_spawns": sum(r["spawns"] for r in rows) / n if n else 0.0,
    }


def main(job_dirs: list[str]) -> None:
    for job in map(Path, job_dirs):
        rows = [trial_row(t) for t in sorted(job.iterdir()) if (t / "result.json").exists() and t.is_dir()]
        print(f"== {job.name}")
        for r in rows:
            print("  " + json.dumps(r))
        print("  summary " + json.dumps(summarize(rows)))


if __name__ == "__main__":
    main(sys.argv[1:])
