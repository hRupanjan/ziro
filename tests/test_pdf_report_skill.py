"""F27 Phase 4 — the first-party `pdf-report` skill.

Offline: assert the skill files exist with first-party (non-proprietary) framing,
the vendored `pdf` skill is untouched, and the reportlab template actually renders
a PDF (skipped if reportlab is absent).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_SKILLS = _ROOT / "packages" / "ziro-core" / "src" / "ziro" / "skills"
_SKILL = _SKILLS / "pdf-report"
_TEMPLATE = _SKILL / "scripts" / "report_template.py"


def test_pdf_report_skill_files_exist():
    assert (_SKILL / "SKILL.md").is_file()
    assert _TEMPLATE.is_file()


def test_pdf_report_skill_is_first_party():
    text = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "name: pdf-report" in text
    assert "First-party" in text
    assert "Proprietary" not in text


@pytest.mark.parametrize("name", ["docx", "pdf", "pptx", "xlsx", "brand-guidelines"])
def test_vendored_skill_ships_its_licence(name: str) -> None:
    """Copied from anthropics/skills under Apache 2.0, which requires shipping the licence."""
    assert "license: Complete terms in LICENSE.txt" in (_SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    assert "Apache License" in (_SKILLS / name / "LICENSE.txt").read_text(encoding="utf-8")


def test_skill_body_steers_to_write_file():
    text = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "write_file" in text
    # Explicitly warns off the anti-pattern from the incident.
    assert "python -c" in text


def _load_template():
    spec = importlib.util.spec_from_file_location("report_template", _TEMPLATE)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_template_renders_pdf(tmp_path):
    pytest.importorskip("reportlab")
    mod = _load_template()
    out = tmp_path / "r.pdf"
    report = {
        "title": "T",
        "subtitle": "S",
        "sections": [
            {"heading": "H1", "body": ["p1", "p2"]},
            {"heading": "H2", "bullets": ["b1", "b2"]},
            {"heading": "H3", "table": {"header": ["A", "B"], "rows": [["1", "2"]]}},
        ],
    }
    res = mod.build_report(report, str(out))
    assert res == str(out)
    assert out.is_file()
    assert out.read_bytes().startswith(b"%PDF")
