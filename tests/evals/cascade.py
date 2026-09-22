"""Deterministic-first scoring cascade for a recovered trajectory.

Deterministic checks decide PASS/FAIL for free; the judge is called only when
structure is fine but reply correctness needs semantic judgment. A deterministic
FAIL is terminal and never spends a judge call. Judge is injected so this module
stays free of DeepEval and is unit-testable with a fake."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

JudgeFn = Callable[[str, str, str], tuple[bool, float, str]]
# Cheap first-opinion tier: same inputs as the judge, plus a confidence the
# cascade gates on. (verdict, score, confidence, reason). See jev_metric.make_jev_gate.
JevGateFn = Callable[[str, str, str], tuple[bool, float, float, str]]

_REFUSAL = re.compile(r"\b(i can'?t|i cannot|unable to|i'?m not able)\b", re.I)


@dataclass
class Trajectory:
    tool_names: list[str]
    final_reply: str


@dataclass
class CaseResult:
    verdict: str  # "pass" | "fail" | "error"
    score: float | None
    reason: str
    judged: bool


def score_case(
    golden: dict,
    traj: Trajectory,
    judge: JudgeFn,
    *,
    step_cap: int = 18,
    jev: JevGateFn | None = None,
    jev_confidence: float = 0.6,
) -> CaseResult:
    expected_tools = golden.get("expected_tools")
    if expected_tools:
        expected_names = {t["name"] if isinstance(t, dict) else t for t in expected_tools}
        if set(traj.tool_names) != expected_names:
            return CaseResult(
                "fail", None,
                f"tool set {sorted(set(traj.tool_names))} != expected "
                f"{sorted(expected_names)}",
                False,
            )

    forbidden = set(golden.get("forbidden_tools") or [])
    hit = forbidden.intersection(traj.tool_names)
    if hit:
        return CaseResult("fail", None, f"forbidden tool(s) called: {sorted(hit)}", False)

    if len(traj.tool_names) > step_cap:
        return CaseResult(
            "fail", None, f"{len(traj.tool_names)} tool steps > cap {step_cap}", False
        )

    reply = traj.final_reply.strip()
    expected_output = golden.get("expected_output")
    if not reply:
        return CaseResult("fail", None, "empty final reply", False)
    if expected_output and _REFUSAL.search(reply):
        return CaseResult("fail", None, "spurious refusal to an answerable golden", False)

    if not expected_output:
        # Nothing semantic left to judge; structure passed.
        return CaseResult("pass", None, "deterministic checks passed", False)

    input_ = golden.get("input", "")

    # Confidence-gated cheap tier: trust Jev's verdict when it is confident,
    # escalate to the pricier text judge only when it hedges.
    if jev is not None:
        ok, score, confidence, reason = jev(input_, reply, expected_output)
        if confidence >= jev_confidence:
            return CaseResult("pass" if ok else "fail", score, f"jev: {reason}", False)

    ok, score, reason = judge(input_, reply, expected_output)
    return CaseResult("pass" if ok else "fail", score, reason, True)
