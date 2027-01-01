"""Summarize Harbor job dirs of ziro runs: one row per trial, then one per job.

    uv run python evals/harbor/report.py jobs/<on> jobs/<off>

Per trial: reward, ziro's exit code (3 = step limit), agent wall time, and from
the ziro home that synced back with the trial: the spawn tool calls made, each
subagent run and how it ended (``spawn_record``), and tokens (``usage_metadata``
on AI messages): the parent's from its checkpointed thread, each child's from the
``tokens`` its spawn record saved before the child thread was dropped.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver


SPAWN_TOOLS = {"spawn_subagent", "dispatch_subagents"}  # ziro/subagents/tool.py


def message_stats(msgs: list[Any]) -> tuple[int, int]:
    """(total tokens, spawn tool calls) over one thread's messages."""
    tokens = sum((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0) for m in msgs)
    spawns = sum(tc.get("name") in SPAWN_TOOLS for m in msgs for tc in (getattr(m, "tool_calls", None) or []))
    return tokens, spawns


def turn_stats(msgs: list[Any]) -> tuple[int, int, int]:
    """(model turns, input tokens read from the provider's cache, ``run_code`` scripts) over one thread's messages."""
    usages = [u for m in msgs if (u := getattr(m, "usage_metadata", None))]
    cached = sum((u.get("input_token_details") or {}).get("cache_read") or 0 for u in usages)
    scripts = sum(tc.get("name") == "run_code" for m in msgs for tc in (getattr(m, "tool_calls", None) or []))
    return len(usages), cached, scripts


def thread_stats(db: Path) -> dict[str, tuple[int, int, int, int, int]]:
    """``message_stats`` and ``turn_stats`` per thread id, read from each thread's latest checkpoint."""
    seen: dict[str, tuple[int, int, int, int, int]] = {}
    with SqliteSaver.from_conn_string(str(db)) as saver:
        for cp in saver.list(None):  # newest first per thread
            tid = cp.config["configurable"]["thread_id"]
            if tid not in seen:
                msgs = cp.checkpoint.get("channel_values", {}).get("messages", [])
                seen[tid] = (*message_stats(msgs), *turn_stats(msgs))
    return seen


def child_runs(db: Path) -> list[tuple[str, int | None]]:
    """(status, tokens) of every subagent run (``spawn_record`` depth >= 1). Child threads
    are dropped when they finish, so this table, not the thread list, says what ran.
    ``tokens`` is None for a ziro build that did not record it."""
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT status, result FROM spawn_record WHERE depth >= 1").fetchall()
    except sqlite3.OperationalError:  # no spawn_record table: nothing was spawned
        return []
    finally:
        con.close()
    out: list[tuple[str, int | None]] = []
    for status, result in rows:
        tokens = json.loads(result).get("tokens") if result else None
        out.append((status, tokens if isinstance(tokens, int) else None))
    return out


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
    stats: dict[str, tuple[int, int, int, int, int]] = {}
    children: list[tuple[str, int | None]] = []
    for db in (agent / "ziro-home").rglob("checkpoints.db"):
        stats.update(thread_stats(db))
        children += child_runs(db)
    parent_tokens = sum(v[0] for v in stats.values())
    known = [t for _, t in children if t is not None]
    return {
        "task": result.get("task_name"),
        "reward": rewards.get("reward"),
        "exit": exit_file.read_text().strip() if exit_file.exists() else None,
        "error": (result.get("exception_info") or {}).get("exception_type"),
        "agent_s": _seconds(result.get("agent_execution")),
        # spawn tool calls made vs child threads that ran: a call can be refused,
        # and one dispatch_subagents call starts several children.
        "spawn_calls": sum(v[1] for v in stats.values()),
        "spawns": len(children),
        "child_status": dict(Counter(status for status, _ in children)),
        "parent_tokens": parent_tokens,
        # the parent's only, as the next two: a child's thread is dropped when it finishes
        "cached_tokens": sum(v[3] for v in stats.values()),  # part of parent_tokens, billed at a lower price
        "model_turns": sum(v[2] for v in stats.values()),
        "scripts": sum(v[4] for v in stats.values()),
        # None when a child ran on a build that did not record its tokens
        "child_tokens": sum(known) if len(known) == len(children) else None,
        "tokens": parent_tokens + sum(known),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_task: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r["reward"] or 0.0)
    n = len(rows)
    times = [r["agent_s"] for r in rows if r.get("agent_s") is not None]
    return {
        "trials": n,
        "mean_reward": sum(r["reward"] or 0.0 for r in rows) / n if n else 0.0,
        # pass^k: share of tasks where EVERY trial passed (pass@k: at least one).
        "pass^k": sum(all(v == 1.0 for v in vs) for vs in by_task.values()) / len(by_task) if by_task else 0.0,
        "pass@k": sum(any(v == 1.0 for v in vs) for vs in by_task.values()) / len(by_task) if by_task else 0.0,
        "step_limit": sum(r["exit"] == "3" for r in rows),
        "errors": sum(r["error"] is not None for r in rows),
        "mean_tokens": sum(r["tokens"] for r in rows) / n if n else 0.0,
        "mean_cached_tokens": sum(r.get("cached_tokens", 0) for r in rows) / n if n else 0.0,
        "mean_model_turns": sum(r.get("model_turns", 0) for r in rows) / n if n else 0.0,
        "mean_agent_s": sum(times) / len(times) if times else None,
        # trials that called tools from code; 0 in a `code=mixed|only` arm means it measured nothing
        "scripted_trials": sum(r.get("scripts", 0) > 0 for r in rows),
        "mean_spawns": sum(r["spawns"] for r in rows) / n if n else 0.0,
        # trials where the parent delegated at all; 0 means the arm never used subagents
        "delegated_trials": sum(r["spawns"] > 0 for r in rows),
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
