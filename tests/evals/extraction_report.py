"""Report for the memory-extraction cost eval: reads the run windows written by
scripts/extraction-eval.sh, pulls the traces from Langfuse and prints, per arm,
the extraction cost as a share of the turn cost, recall, and what was extracted.

    uv run python -m tests.evals.extraction_report .nightly/extraction
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

EXTRACTION = "memory_extraction"


def summarize(turns: Sequence[dict[str, Any]], extractions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Cost figures for one run. ``turns``: {cost}; ``extractions``: {cost, input, output, drafts[str]}."""
    turn_cost = sum(t["cost"] for t in turns)
    ext_cost = sum(e["cost"] for e in extractions)
    return {
        "turn_cost": turn_cost,
        "extraction_cost": ext_cost,
        "extra_pct": 100 * ext_cost / turn_cost if turn_cost else 0.0,
        "extractions": len(extractions),
        "extraction_tokens": sum(e["input"] + e["output"] for e in extractions),
        "drafts": [d for e in extractions for d in e["drafts"]],
    }


def parse_drafts(output: object) -> list[str]:
    """Titles and bodies of the drafts in an extractor generation's output (``[]`` if unparsable)."""
    text = output.get("content") if isinstance(output, dict) else output
    if not isinstance(text, str):
        return []
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        items = json.loads(text)
    except json.JSONDecodeError:
        return []
    return [f"{d.get('title', '')} | {d.get('body', '')}" for d in items if isinstance(d, dict)] if isinstance(items, list) else []


def collect(start: str, end: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from langfuse import Langfuse

    lf = Langfuse(timeout=120)
    lo = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
    # Runs are back to back, so the window must not extend past `end` into the next run.
    hi = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
    traces, page = [], 1
    while True:
        r = lf.api.trace.list(from_timestamp=lo, to_timestamp=hi, page=page, limit=100)
        traces += [t for t in r.data if (t.user_id or "").startswith("deepeval-")]
        if page >= r.meta.total_pages:
            break
        page += 1
    turns = [{"cost": t.total_cost or 0.0} for t in traces if t.name != EXTRACTION]
    extractions = []
    for t in traces:
        if t.name != EXTRACTION:
            continue
        full = lf.api.trace.get(t.id)
        gens = [o for o in full.observations if o.type == "GENERATION"]
        usage = [o.usage_details or {} for o in gens]
        extractions.append({
            "cost": t.total_cost or 0.0,
            "input": sum(u.get("input", 0) + u.get("input_cache_read", 0) for u in usage),
            "output": sum(u.get("output", 0) + u.get("output_reasoning", 0) for u in usage),
            "drafts": [d for o in gens for d in parse_drafts(o.output)],
        })
    return turns, extractions


def recall(score_file: str) -> tuple[int, int]:
    """(passed, total) over the final new-session recall turn of each conversation."""
    results = json.loads(Path(score_file).read_text(encoding="utf-8"))["results"]
    final: dict[str, str] = {}
    for r in results:
        final[r["golden"]] = r["verdict"]  # results are in turn order: the last wins
    return sum(v == "pass" for v in final.values()), len(final)


def main(argv: list[str]) -> int:
    from ziro.memory.secrets import looks_like_secret
    from ziro.state.env_store import load_env_layers

    load_env_layers()
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(argv[0]).glob("[AB][0-9].json"))]
    print(f"{'run':<4}{'recall':>8}{'turn $':>10}{'extract $':>11}{'extra %':>9}{'calls':>7}{'drafts':>8}{'secrets':>9}")
    for run in runs:
        s = summarize(*collect(run["start"], run["end"]))
        ok, total = recall(run["score"])
        leaks = sum(looks_like_secret(d) for d in s["drafts"])
        print(f"{run['arm']}{run['run']:<3}{ok}/{total:<6}{s['turn_cost']:>10.4f}{s['extraction_cost']:>11.4f}"
              f"{s['extra_pct']:>8.1f}%{s['extractions']:>7}{len(s['drafts']):>8}{leaks:>9}")
        for d in s["drafts"]:
            print(f"      {d[:110]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or [".nightly/extraction"]))
