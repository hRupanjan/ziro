"""Tier routing of tests/evals/smoke.py (the eval-smoke.ps1/.sh body), with every
subprocess faked: no agent, no judge, no spend."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import smoke


@pytest.fixture()
def calls(monkeypatch):
    seen: list[tuple[str, ...]] = []
    rcs: dict[str, int] = {}

    def fake(*args: str) -> int:
        seen.append(args)
        return rcs.get(" ".join(args), 0)

    monkeypatch.setattr(smoke.os, "environ", {})
    monkeypatch.setattr(smoke, "_py", fake)
    monkeypatch.setattr(smoke, "_deepeval", lambda *a: fake("deepeval", *a))
    return SimpleNamespace(seen=seen, rcs=rcs)


def test_tier0_only_rescores(calls):
    assert smoke.main(["tier0", "--claude-judge"]) == 0
    assert calls.seen == [("-m", "tests.evals.rescore")]
    assert smoke.os.environ["ZIRO_EVAL_JUDGE"] == "claude"
    assert "ZIRO_EVALS" not in smoke.os.environ  # tier0 stays offline


def test_harness_isolates_and_skips_rag_index(calls):
    assert smoke.main(["harness"]) == 0
    assert calls.seen == [("-m", "tests.evals.tui_driver"), ("-m", "tests.evals.trace_score")]
    env = smoke.os.environ
    assert env["ZIRO_EVAL_ISOLATE"] == "1"
    assert env["ZIRO_EVAL_DATASET"] == "tests/evals/.dataset_harness.json"
    assert env["ZIRO_RECURSION_LIMIT"] == "18"


def test_tui_failing_single_turn_still_runs_multi_turn(calls):
    calls.rcs["-m tests.evals.trace_score"] = 1
    assert smoke.main(["tui"]) == 1
    assert calls.seen == [
        ("tests/evals/ensure_rag_index.py",),
        ("-m", "tests.evals.tui_driver"), ("-m", "tests.evals.trace_score"),
        ("-m", "tests.evals.tui_driver"), ("-m", "tests.evals.trace_score"),
    ]
    assert smoke.os.environ["ZIRO_EVAL_DATASET"] == "tests/evals/.dataset_multiturn.json"


def test_tier2_reports_an_agent_suite_failure(calls):
    calls.rcs[f"deepeval {smoke._AGENT} {' '.join(smoke._COMMON)}"] = 1
    assert smoke.main(["tier2"]) == 1
    assert [c[1] for c in calls.seen[1:]] == ["tests/evals/test_ziro_agent.py",
                                              "tests/evals/test_ziro_chat.py"]


def test_the_code_arm_reaches_the_tui_driver_and_nothing_else(calls):
    assert smoke.main(["harness", "--code", "only"]) == 0
    assert smoke.os.environ["ZIRO_EVAL_CODE"] == "only"
    with pytest.raises(SystemExit):  # tier1 runs on the person's own settings, so the arm would measure nothing
        smoke.main(["tier1", "--code", "only"])
