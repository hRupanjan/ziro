"""Lint .dataset_harness.json: every golden drivable, every check well-formed,
every fixture path it reads actually exists. Free; no agent, no judge."""

import json
import re
from pathlib import Path

from goldens import load_goldens

_HERE = Path(__file__).parent
_DS = _HERE / ".dataset_harness.json"
_FIXTURE = _HERE / "fixtures"
_FILE_KEYS = {"path", "equals", "contains", "not_contains", "absent", "matches"}


def _turns():
    for g in load_goldens(str(_DS)):
        yield from g.get("turns") or [g]


def test_all_goldens_drivable_and_unique():
    raw = json.loads(_DS.read_text(encoding="utf-8"))
    assert len(load_goldens(str(_DS))) == len(raw)
    ids = [g["id"] for g in raw]
    assert len(ids) == len(set(ids))


def test_checks_well_formed():
    for t in _turns():
        assert t["input"].strip()
        for step in t.get("hitl") or []:
            assert step["action"] in {"approve", "deny"}
            assert step.get("expect", "ask") in {"ask", "plan"}
        for key in ("reply_must_match", "reply_must_not_match"):
            if key in t:
                re.compile(t[key])
                # A JSON "\b" is a backspace, not a word boundary: the regex
                # compiles fine and silently never matches.
                assert t[key].isprintable(), f"control char in {key}: {t[key]!r}"
        for spec in t.get("expect_files") or []:
            assert set(spec) <= _FILE_KEYS, spec
            assert spec["path"].startswith(("eval_ws/", "tmp://"))
            for rx in spec.get("matches") or []:
                re.compile(rx)
                assert rx.isprintable(), f"control char in matches: {rx!r}"
        assert isinstance(t.get("timeout", 0), int)
        assert isinstance(t.get("recursion_limit", 0), int)
        for key in ("allow_new", "expect_skills", "expect_skills_surfaced", "forbidden_skills"):
            if key in t:
                assert isinstance(t[key], list) and all(isinstance(x, str) for x in t[key]), key
        for skill, rxs in (t.get("expect_skills_followed") or {}).items():
            assert isinstance(skill, str) and rxs, skill
            for rx in rxs:
                re.compile(rx)
                assert rx.isprintable(), f"control char in expect_skills_followed: {rx!r}"


def test_referenced_fixture_files_exist():
    for t in _turns():
        for rel in re.findall(r"eval_ws/[\w./]+\.\w+", t["input"]):
            if "/out/" not in rel:
                assert (_FIXTURE / rel).is_file(), rel


def test_forbidden_before_well_formed():
    for t in _turns():
        for anchor, early in (t.get("forbidden_before") or {}).items():
            assert isinstance(anchor, str) and early and all(isinstance(n, str) for n in early)
