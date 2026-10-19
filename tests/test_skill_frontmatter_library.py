from ziro.sources import MappingSource
from ziro.sources.skills import SkillLibrary

HIDDEN = "---\nname: hidden\ndescription: secret\ndisable-model-invocation: true\n---\nHIDDEN BODY\n"
SHOWN = "---\nname: shown\ndescription: Does A.\nwhen_to_use: Use for B.\n---\nSHOWN BODY\n"


def _lib():
    return SkillLibrary([MappingSource({"skills/hidden/SKILL.md": HIDDEN, "skills/shown/SKILL.md": SHOWN,
                                        "skills/hidden/ref.md": "REF"})])


def test_disabled_skill_absent_from_every_model_path():
    lib = _lib()
    assert [m.skill_id for m in lib.catalog()] == ["shown"]
    assert all(h.skill_id != "hidden" for h in lib.search("HIDDEN BODY secret", k=5))
    assert lib.meta("hidden") is None
    import pytest
    with pytest.raises(KeyError):
        lib.read("hidden", "ref.md")


def test_when_to_use_joins_catalog_description():
    assert _lib().meta("shown").description == "Does A. Use for B."


def test_bundled_skills_keep_name_and_description():
    """D86: native skills keep today's catalog name and description through the one parser."""
    from pathlib import Path

    import ziro.skills
    from ziro.skills.frontmatter import split_frontmatter
    from ziro.sources import DirectorySource

    root = Path(ziro.skills.__file__).parent
    metas = {m.skill_id: m for m in SkillLibrary([DirectorySource(root, layout="skills")]).catalog()}
    assert {"pdf", "docx", "xlsx"} <= set(metas)
    for sid, meta in metas.items():
        fm, _ = split_frontmatter((root / sid / "SKILL.md").read_text(encoding="utf-8"))
        assert meta.name == str(fm.get("name") or sid)
        assert meta.description == str(fm.get("description") or "").strip()


def test_native_skill_gains_new_fields():
    lib = SkillLibrary([MappingSource({
        "skills/n/SKILL.md": "---\nname: n\ndescription: N.\nwhen_to_use: Use for M.\nuser-invocable: false\nlicense: MIT\n---\nB\n",
        "skills/h/SKILL.md": "---\nname: h\ndisable-model-invocation: true\n---\nH\n"})])
    assert lib.meta("n").description == "N. Use for M." and lib.meta("h") is None
    assert [m.skill_id for m in lib.catalog()] == ["n"]  # user-invocable: false hides only from #, not from the model


def test_load_skill_ref_refuses_disabled_skill():
    from ziro.rag.retriever import make_skill_tools

    load_skill_ref = make_skill_tools()[1]
    out = load_skill_ref.invoke({"skill_name": "hidden", "filename": "ref.md", "state": {}},
                                {"configurable": {"skill_library": _lib()}})
    assert "REF" not in out


def test_plugin_skill_dir_expanded_on_read(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    from ziro.sources import ZiroDefaults

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "skills" / "x").mkdir(parents=True)
    (d / "skills" / "x" / "SKILL.md").write_text("---\nname: x\ndescription: at ${CLAUDE_SKILL_DIR}\n---\nrun ${CLAUDE_SKILL_DIR}/s.py\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    text = SkillLibrary([ZiroDefaults()]).read("x", "SKILL.md")
    assert (d / "skills" / "x").resolve().as_posix() + "/s.py" in text
    assert "description: at ${CLAUDE_SKILL_DIR}" in text  # the frontmatter stays literal
