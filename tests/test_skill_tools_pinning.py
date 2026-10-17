"""The ``load_skill`` tool, core skill-tool binding and per-turn skill pinning
(embeddable sources 4.2/4.3). Skill tools resolve against the turn's pinned
snapshot: a skill removed mid-turn reports so, a skill added mid-turn appears
next turn, and a pinned call never re-checks source versions.
"""
from __future__ import annotations

from langgraph.store.memory import InMemoryStore

from ziro.rag.retriever import SKILL_CORE_TOOLS, make_load_skill_tool, make_skill_tools
from ziro.sources import MappingSource, SkillLibrary

PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"
NEW_MD = "---\nname: new\ndescription: New skill\n---\nNew skill body.\n"
LIB = SkillLibrary([MappingSource({
    "skills/pdf/SKILL.md": PDF_MD,
    "skills/pdf/references/forms.md": "forms",
    "skills/new/SKILL.md": NEW_MD,
})])
cfg = {"configurable": {"skill_library": LIB}}
load_skill = make_load_skill_tool()
search_skills = {t.name: t for t in make_skill_tools()}["search_skills"]
load_skill_ref = {t.name: t for t in make_skill_tools()}["load_skill_ref"]


def pin(*ids):
    return {"context": {"skills": {"version": "v", "text": "t", "ids": list(ids)}}}


def test_load_skill_returns_body_and_refs():
    out = load_skill.invoke({"skill_id": "pdf", "state": {}}, cfg)
    body, footer = out.split("\n\n---\n\n", 1)
    assert "Use reportlab." in body
    assert "forms.md" in footer


def test_unknown_skill_lists_nearest():
    assert load_skill.invoke({"skill_id": "pfd", "state": {}}, cfg) == "Unknown skill 'pfd'. Nearest: pdf."


def test_removed_after_turn_started():
    out = load_skill.invoke({"skill_id": "gone", "state": pin("pdf", "gone")}, cfg)
    assert out == "skill 'gone' was removed after this turn started"


def test_added_mid_turn_is_not_available_yet():
    out = load_skill.invoke({"skill_id": "new", "state": pin("pdf")}, cfg)
    assert out == "skill 'new' is not available yet; it will appear next turn"


def test_no_pin_means_no_pin_checks():
    assert "New skill" in load_skill.invoke({"skill_id": "new", "state": {}}, cfg)


def test_search_skills_drops_unpinned_hits():
    out = search_skills.invoke({"query": "new skill", "state": pin("pdf")}, cfg)
    assert "New skill" not in out


def test_load_skill_ref_honours_pin():
    out = load_skill_ref.invoke({"skill_name": "new", "filename": "x.md", "state": pin("pdf")}, cfg)
    assert out == "skill 'new' is not available yet; it will appear next turn"


def test_non_legacy_profile_binds_three_skill_tools():
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.bootstrap import build_local_registry

    p = SpecProfile(AgentSpec(skill_discovery="catalog", sources=()))
    reg = build_local_registry(InMemoryStore(), profile=p)
    assert set(SKILL_CORE_TOOLS) <= set(reg.expand(p.load_tool_policy().core_tools))
    assert {t.name for t in reg.get(list(SKILL_CORE_TOOLS))} == {
        "search_skills", "load_skill", "load_skill_ref",
    }


def test_pinned_tools_do_not_recheck_versions(monkeypatch):
    calls: list = []
    real = SkillLibrary.refresh

    monkeypatch.setattr(
        SkillLibrary,
        "refresh",
        lambda self, force=False: calls.append(1) or real(self, force),
    )
    LIB.catalog()  # built
    calls.clear()
    load_skill.invoke({"skill_id": "pdf", "state": pin("pdf", "new")}, cfg)
    search_skills.invoke({"query": "pdf", "state": pin("pdf", "new")}, cfg)
    assert calls == []
    load_skill.invoke({"skill_id": "pdf", "state": {}}, cfg)
    assert calls  # legacy (no pin) keeps the per-call check


def test_legacy_profile_registers_no_load_skill():
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.bootstrap import build_local_registry

    reg = build_local_registry(InMemoryStore(), profile=SpecProfile(AgentSpec()))
    assert reg.get(["rag:load_skill"]) == []
