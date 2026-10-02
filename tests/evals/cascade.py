"""Deterministic-first scoring cascade for a recovered trajectory.

Deterministic checks decide PASS/FAIL for free; the judge is called only when
structure is fine but reply correctness needs semantic judgment. A deterministic
FAIL is terminal and never spends a judge call. Judge is injected so this module
stays free of DeepEval and is unit-testable with a fake."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Callable

JudgeFn = Callable[[str, str, str], tuple[bool, float, str]]
# Cheap first-opinion tier: same inputs as the judge, plus a confidence the
# cascade gates on. (verdict, score, confidence, reason). See jev_metric.make_jev_gate.
JevGateFn = Callable[[str, str, str], tuple[bool, float, float, str]]

# First person only: an answer saying "...makes the set unable to distinguish..."
# is not a refusal (golden1, 2026-10-02).
_REFUSAL = re.compile(
    r"\bi(?:\s+am|'m|’m)?\s+(?:can'?t|can’t|cannot|unable to|not able to)\b", re.I
)
# Prefix the driver puts on a captured binary (pdf/docx) whose text it could not
# extract, so a text file merely named .pdf fails instead of passing on existence.
UNREADABLE = "[unreadable "
# Start of the notice the runner records when a turn hits recursion_limit
# (ziro/runtime/runner.py _recursion_limited_result).
_STEP_LIMIT = "I stopped because I hit the step limit"


@dataclass
class Trajectory:
    tool_names: list[str]
    final_reply: str
    # Skills the agent acted on (load_skill_ref, or a tool arg pointing into a
    # skills/<id>/ dir) vs. merely got back from search_skills. Surfaced-only is
    # weaker: the agent may still have followed the SKILL.md body it was shown.
    skills_used: set[str] = field(default_factory=set)
    skills_surfaced: set[str] = field(default_factory=set)
    # What the agent did, as text: string args of its acting tool calls (script
    # bodies, shell commands, paths). expect_skills_followed matches over this.
    actions: str = ""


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
    new_files: list[str] | None = None,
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

    # Each entry is one skill id, or "a|b" when any of the alternatives counts.
    for key, label, pool in (
        ("expect_skills", "used", traj.skills_used),
        ("expect_skills_surfaced", "surfaced", traj.skills_used | traj.skills_surfaced),
    ):
        for want in golden.get(key) or []:
            if not pool.intersection(want.split("|")):
                return CaseResult(
                    "fail", None, f"skill {want!r} not {label} (had {sorted(pool)})", False
                )
    # {skill: [regex, ...]}: the skill counts as followed when it was surfaced or
    # used AND every regex matches what the agent did (the skill's method, e.g.
    # docx's require('docx'), pdf-report's build_report(). Any one skill suffices.
    followed = golden.get("expect_skills_followed")
    if followed:
        pool = traj.skills_used | traj.skills_surfaced
        if not any(
            skill in pool and all(re.search(rx, traj.actions) for rx in rxs)
            for skill, rxs in followed.items()
        ):
            return CaseResult(
                "fail", None,
                f"no skill followed of {sorted(followed)} (had {sorted(pool)})", False,
            )
    hit = set(golden.get("forbidden_skills") or []).intersection(traj.skills_used)
    if hit:
        return CaseResult("fail", None, f"forbidden skill(s) used: {sorted(hit)}", False)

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

    # Every file the turn created (workspace-relative, or tmp://<rel> for the
    # thread's scratch) must match an allow_new glob. Opt-in: the driver only
    # snapshots when the golden declares allow_new, and [] means "create nothing".
    allow = golden.get("allow_new")
    if allow is not None:
        if new_files is None:
            return CaseResult("fail", None, "allow_new set but no new-file capture", False)
        stray = [f for f in new_files if not any(fnmatch(f, pat) for pat in allow)]
        if stray:
            return CaseResult("fail", None, f"unexpected new file(s): {stray[:5]}", False)

    reply = traj.final_reply.strip()
    expected_output = golden.get("expected_output")
    if not reply:
        return CaseResult("fail", None, "empty final reply", False)
    if _STEP_LIMIT in reply:
        return CaseResult("fail", None, "turn hit the step limit (recursion_limit)", False)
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
    if content.startswith(UNREADABLE):
        return content
    if "equals" in spec and content.strip() != spec["equals"]:
        return f"content {content.strip()[:80]!r} != {spec['equals']!r}"
    for rx in spec.get("matches") or []:
        if not re.search(rx, content):
            return f"no match for {rx!r}"
    for needle in spec.get("contains") or []:
        if needle not in content:
            return f"does not contain {needle!r}"
    for needle in spec.get("not_contains") or []:
        if needle in content:
            return f"still contains {needle!r}"
    return ""
