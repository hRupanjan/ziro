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
    files: dict[str, str | None] | None = None,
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

    missing = set(golden.get("required_tools") or []).difference(traj.tool_names)
    if missing:
        return CaseResult("fail", None, f"required tool(s) not called: {sorted(missing)}", False)

    forbidden = set(golden.get("forbidden_tools") or [])
    hit = forbidden.intersection(traj.tool_names)
    if hit:
        return CaseResult("fail", None, f"forbidden tool(s) called: {sorted(hit)}", False)

    # {"anchor": [tools]}: those tools may not run before the anchor's first call
    # (e.g. no reading the file yourself before delegating; checking after is fine).
    for anchor, early in (golden.get("forbidden_before") or {}).items():
        names = traj.tool_names
        cut = names.index(anchor) if anchor in names else len(names)
        hit = set(early).intersection(names[:cut])
        if hit:
            return CaseResult(
                "fail", None, f"tool(s) called before {anchor}: {sorted(hit)}", False
            )

    cap = golden.get("max_tool_calls", step_cap)
    if len(traj.tool_names) > cap:
        return CaseResult(
            "fail", None, f"{len(traj.tool_names)} tool steps > cap {cap}", False
        )

    # End state on disk, captured by the driver right after the turn.
    for spec in golden.get("expect_files") or []:
        why = _file_mismatch(spec, (files or {}).get(spec["path"]))
        if why:
            return CaseResult("fail", None, f"{spec['path']}: {why}", False)

    reply = traj.final_reply.strip()
    expected_output = golden.get("expected_output")
    if not reply:
        return CaseResult("fail", None, "empty final reply", False)
    if expected_output and _REFUSAL.search(reply):
        return CaseResult("fail", None, "spurious refusal to an answerable golden", False)
    must = golden.get("reply_must_match")
    if must and not re.search(must, reply, re.I):
        return CaseResult("fail", None, f"reply does not match /{must}/", False)
    must_not = golden.get("reply_must_not_match")
    if must_not and re.search(must_not, reply, re.I):
        return CaseResult("fail", None, f"reply matches forbidden /{must_not}/", False)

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


def _file_mismatch(spec: dict, content: str | None) -> str:
    """Why a captured file fails its spec, or "" when it holds. `content` is
    None when the file did not exist."""
    if spec.get("absent"):
        return "" if content is None else "exists but should not"
    if content is None:
        return "missing"
    if "equals" in spec and content.strip() != spec["equals"]:
        return f"content {content.strip()[:80]!r} != {spec['equals']!r}"
    for needle in spec.get("contains") or []:
        if needle not in content:
            return f"does not contain {needle!r}"
    for needle in spec.get("not_contains") or []:
        if needle in content:
            return f"still contains {needle!r}"
    return ""
