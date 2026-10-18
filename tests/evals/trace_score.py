"""Layer 2: score each recovered trajectory with the deterministic->judge
cascade. Reads the Layer 1 manifest, recovers each thread's trajectory from the
checkpointer, and reuses the existing GEval Correctness judge only on the
residual the cheap checks cannot settle. Results land in a per-dataset JSON
report and, when deepeval is logged in to Confident AI, in a test run there."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from deepeval.metrics import BaseMetric
from deepeval.test_case import LLMTestCase

if TYPE_CHECKING:
    from deepeval.prompt import Prompt

# Ruling 1: under `python -m tests.evals.trace_score`, sys.path[0] is the repo
# root, NOT tests/evals/; the bare sibling imports below need this inserted first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tui_driver import _AGENT, _FLAVOUR, _ISOLATE, _TIMEOUT_MS, _WS_ROOT  # noqa: E402

# An isolated drive kept its checkpoints under the scratch workspace; point ziro
# there before trace_recover imports its checkpointer.
if _ISOLATE:
    os.environ["ZIRO_WORKSPACE"] = str(_WS_ROOT)
# Silent Confident AI upload: no browser tab per run (explicit env value wins).
os.environ.setdefault("CONFIDENT_OPEN_BROWSER", "false")

from cascade import JudgeFn, Trajectory, score_case  # noqa: E402
from goldens import load_goldens  # noqa: E402
from trace_recover import recover_turns  # noqa: E402

_MANIFEST = Path(__file__).with_name(".tui_run.json")


def _report_path() -> Path:
    """One report per dataset: the `tui` tier scores two datasets back to back,
    so a single shared file would keep only the last pass."""
    dataset = Path(os.getenv("ZIRO_EVAL_DATASET") or ".dataset.json")
    return _MANIFEST.with_name(f".tui_score_{dataset.stem.lstrip('.')}.json")


def make_reply_judge() -> JudgeFn:
    from deepeval.test_case import LLMTestCase
    from metrics import SINGLE_TURN_TRACE_METRICS  # reuse; index the Correctness GEval

    correctness = next(
        m for m in SINGLE_TURN_TRACE_METRICS if getattr(m, "name", "") == "Correctness"
    )

    def judge(inp: str, actual: str, expected: str) -> tuple[bool, float, str]:
        tc = LLMTestCase(input=inp, actual_output=actual, expected_output=expected)
        correctness.measure(tc)
        return (bool(correctness.success), float(correctness.score or 0.0), correctness.reason or "")

    return judge


class CascadeVerdict(BaseMetric):
    """Pass-through metric: reports the verdict the cascade already reached (kept
    in the test case's metadata), so uploading to Confident AI costs no judge
    calls."""

    def __init__(self) -> None:
        self.threshold = 0.5
        self.async_mode = False
        self.model = None
        self.evaluation_cost = 0.0

    def measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        meta = test_case.metadata or {}
        passed = meta["verdict"] == "pass"
        self.success = passed
        self.score = meta["score"] if meta["score"] is not None else float(passed)
        self.reason = f"{meta['verdict']}{' (judged)' if meta['judged'] else ''}: {meta['reason']}"
        return self.score

    async def a_measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        return self.measure(test_case, *args, **kwargs)

    def is_successful(self) -> bool:
        return bool(self.success)

    @property
    def __name__(self) -> str:
        return "Harness Cascade"


def _hyperparameters(dataset: str) -> dict[str, str | int | float | Prompt]:
    """What produced this run, for Confident AI's hyperparameter columns. The
    agent pair is resolved the way the TUI resolves it (core/config.py): provider
    first, then the model made compatible with it. Read at scoring time, which
    matches the drive as long as config is not edited between the two steps."""
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.core.config import compatible_model, get_default_provider

    profile = get_agent_profile(_AGENT)
    provider = profile.provider or get_default_provider()
    judge = os.getenv("ZIRO_EVAL_JUDGE", "claude").lower()
    if judge == "openrouter":
        from judge import JUDGE_MODEL, JUDGE_REASONING

        judge_model, judge_reasoning = JUDGE_MODEL, JUDGE_REASONING
    else:
        judge_model = os.getenv("ZIRO_EVAL_CLAUDE_MODEL", "sonnet")
        judge_reasoning = "n/a"
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    return {
        "dataset": Path(dataset).name,
        "agent": _AGENT,
        "flavour": _FLAVOUR,
        "agent_provider": provider,
        "agent_model": compatible_model(profile.model, provider),
        "judge": judge,
        "judge_model": judge_model,
        "judge_reasoning": judge_reasoning,
        "recursion_limit": os.getenv("ZIRO_RECURSION_LIMIT") or "default",
        "turn_timeout_s": int(_TIMEOUT_MS) // 1000,
        "git_sha": f"{sha}{'-dirty' if dirty else ''}" or "unknown",
    }


def _upload(dataset: str, results: list[dict]) -> None:
    """Mirror the scored turns into a Confident AI test run. Skipped when not
    logged in; an upload failure never fails the scoring run."""
    from deepeval.evaluate import evaluate
    from deepeval.confident.api import is_confident
    from deepeval.evaluate.configs import AsyncConfig, CacheConfig, DisplayConfig
    from deepeval.test_case import ToolCall

    if not results:
        return
    if not is_confident():
        print("Confident AI: not logged in (deepeval login / CONFIDENT_API_KEY); upload skipped")
        return
    metrics: list[BaseMetric] = [CascadeVerdict()]
    cases = [
        LLMTestCase(
            name=r["golden"] if r["turn"] is None else f"{r['golden']} turn{r['turn']}",
            input=r["input"] or "(no input)",
            actual_output=r["reply"],
            tools_called=[ToolCall(name=t, input_parameters={}) for t in r["tools"]],
            metadata={k: r[k] for k in ("verdict", "reason", "score", "judged")},
        )
        for r in results
    ]
    # evaluate() also rewrites deepeval's local "latest run" files, which tier0's
    # rescore.py reads back. Keep the last deepeval-tier run there, not this one.
    local = [Path(".deepeval") / n for n in (".latest_test_run.json", ".latest_run_full.json")]
    saved = {f: f.read_bytes() for f in local if f.is_file()}
    try:
        evaluate(
            test_cases=cases,
            metrics=metrics,
            identifier=f"tui:{Path(dataset).stem.lstrip('.')}",
            hyperparameters=_hyperparameters(dataset),
            async_config=AsyncConfig(run_async=False),
            display_config=DisplayConfig(print_results=False, show_indicator=False),
            cache_config=CacheConfig(write_cache=False),
        )
    except Exception as exc:  # noqa: BLE001 -- the local report already holds the results
        print(f"Confident AI: upload failed ({exc}); local report is complete")
    finally:
        for f in local:
            if f in saved:
                f.write_bytes(saved[f])
            else:
                f.unlink(missing_ok=True)


async def _score() -> int:
    rows = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    goldens = load_goldens()
    judge = make_reply_judge()
    results: list[dict] = []

    def emit(name: str, turn: int | None, verdict: str, reason: str,
             score: float | None = None, judged: bool = False, *,
             inp: str = "", reply: str = "", tools: list[str] | None = None,
             skills: list[str] | None = None, new_files: list[str] | None = None) -> None:
        results.append({"golden": name, "turn": turn, "verdict": verdict,
                        "reason": reason, "score": score, "judged": judged,
                        "input": inp, "reply": reply, "tools": tools or [],
                        "skills": skills or [], "new_files": new_files})
        where = f"{name} turn{turn}" if turn is not None else name
        num = f" {score:.2f}" if score is not None else ""
        tag = f"[{verdict.upper()}]".ljust(8)
        sk = f" [skills: {', '.join(skills)}]" if skills else ""
        print(f"{tag}{where}{num}{' (judged)' if judged else ''} - {reason}{sk}")

    failures = 0
    for row in rows:
        gid = row["golden_id"]
        g = goldens[gid]
        name = g.get("id") or f"golden{gid}"
        first_input = (g.get("turns") or [g])[0].get("input", "")
        if row["status"] != "ok":
            emit(name, None, "error", f"driver status {row['status']}", inp=first_input)
            failures += 1
            continue
        trajs: list[Trajectory] | None = []
        for tid in _threads_of(row):
            part = await recover_turns(tid)
            if part is None:
                trajs = None
                emit(name, None, "error", f"thread {tid} not in checkpointer", inp=first_input)
                break
            trajs = [*(trajs or []), *part]
        if trajs is None:
            failures += 1
            continue
        g_turns: list[dict] = g.get("turns") or [g]
        if len(trajs) != len(g_turns):
            emit(name, None, "error", f"{len(trajs)} recovered turns != {len(g_turns)} golden turns", inp=first_input)
            failures += 1
            continue
        conv_ok = True
        for j, (gt, traj) in enumerate(zip(g_turns, trajs)):
            mturn: dict = next((t for t in row["turns"] if t.get("index") == j), {})
            # Skills land in the report for every turn, asserted on or not;
            # "(surfaced)" marks one search_skills returned but nothing acted on.
            skills = sorted(traj.skills_used) + [
                f"{s} (surfaced)" for s in sorted(traj.skills_surfaced - traj.skills_used)
            ]
            seen = {"inp": gt.get("input", ""), "reply": traj.final_reply,
                    "tools": traj.tool_names, "skills": skills,
                    "new_files": mturn.get("new_files")}
            if mturn.get("unexpected_prompt"):
                emit(name, j, "fail", "agent raised an approval prompt the golden did not script (denied)", **seen)
                conv_ok = False
                continue
            if not mturn.get("hitl_ok", True):
                emit(name, j, "fail", "expected HITL gate did not fire", **seen)
                conv_ok = False
                continue
            if mturn.get("snapshot_ok") is False:
                emit(name, j, "fail", "snapshot mismatch", **seen)
                conv_ok = False
                continue
            try:
                res = score_case(gt, traj, judge, files=mturn.get("files"),
                                 new_files=mturn.get("new_files"))
            except Exception as exc:  # noqa: BLE001 -- one bad golden must not sink the run
                emit(name, j, "error", f"scoring raised {exc}", **seen)
                conv_ok = False
                continue
            emit(name, j, res.verdict, res.reason, res.score, res.judged, **seen)
            conv_ok = conv_ok and res.verdict == "pass"
        failures += not conv_ok
    total = len(rows)
    print(f"\nTUI eval: {total - failures}/{total} passed")
    report = _report_path()
    dataset = os.getenv("ZIRO_EVAL_DATASET") or ".dataset.json"
    report.write_text(json.dumps({
        "dataset": dataset,
        "scored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "passed": total - failures,
        "total": total,
        "results": results,
    }, indent=2), encoding="utf-8")
    print(f"report -> {report}")
    _upload(dataset, results)
    return 1 if failures else 0


def _threads_of(row: dict) -> list[str]:
    """The row's thread ids in turn order: a `new_thread` turn starts another."""
    tids = [t["thread_id"] for t in row["turns"] if t.get("thread_id")]
    return list(dict.fromkeys(tids)) or [row["thread_id"]]


def main() -> None:
    # deepeval prints non-ASCII (the warning glyph) during the upload; a cp1252
    # Windows console would raise on it. Same fix as conftest.py.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(_score()))


if __name__ == "__main__":
    main()
