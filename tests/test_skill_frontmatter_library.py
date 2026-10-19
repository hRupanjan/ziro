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


def test_hidden_skill_shadows_lower_priority_same_id():
    hi = MappingSource({"skills/foo/SKILL.md": "---\nname: foo\ndisable-model-invocation: true\n---\nHI\n"})
    lo = MappingSource({"skills/foo/SKILL.md": "---\nname: foo\ndescription: bundled\n---\nLO\n",
                        "skills/bar/SKILL.md": "---\nname: bar\n---\nB\n"})
    lib = SkillLibrary([hi, lo])
    assert [m.skill_id for m in lib.catalog()] == ["bar"]
    assert lib.meta("foo") is None
    assert all(h.skill_id != "foo" for h in lib.search("LO bundled", k=5))


def test_hide_flag_fails_closed():
    from ziro.skills.frontmatter import parse_skill_frontmatter

    for hidden in ("true", "True ", "yes", 1, "1", "maybe", True):
        assert parse_skill_frontmatter({"disable-model-invocation": hidden}).disable_model_invocation, hidden
    for shown in ("false", " FALSE ", "no", "0", "off", 0, False, None, ""):
        assert not parse_skill_frontmatter({"disable-model-invocation": shown}).disable_model_invocation, shown


def test_native_description_edges_unchanged_and_when_to_use_capped():
    lib = SkillLibrary([MappingSource({
        "skills/a/SKILL.md": "---\nname: a\ndescription: true\n---\nB\n",
        "skills/b/SKILL.md": "---\nname: b\ndescription: " + "x" * 3000 + "\nwhen_to_use: " + "y" * 3000 + "\n---\nB\n"})])
    assert lib.meta("a").description == "True"
    desc = lib.meta("b").description
    assert desc.startswith("x" * 3000) and desc.count("y") == 1536


def test_plugin_skill_description_and_when_to_use_share_one_cap():
    class PluginSource(MappingSource):
        def skill_origin(self, skill_id):
            return "plugin", "p"

    text = f"---\nname: big\ndescription: {'d' * 1000}\nwhen_to_use: {'w' * 2000}\n---\nB\n"
    plugin = SkillLibrary([PluginSource({"skills/big/SKILL.md": text})]).meta("big")
    native = SkillLibrary([MappingSource({"skills/big/SKILL.md": text})]).meta("big")
    assert len(plugin.description) == 1536 and len(native.description) == 1000 + 1 + 1536


def test_hidden_skills_have_their_own_larger_cap():
    files = {f"skills/h{i}/SKILL.md": HIDDEN for i in range(10)}
    files["skills/a/SKILL.md"] = SHOWN
    lib = SkillLibrary([MappingSource(files)], max_entries=2)
    assert lib.meta("a") is not None  # hidden skills below their cap are read alongside the visible one
    assert sum("max_entries" in d.message for d in lib._diagnostics) == 2  # 10 hidden, 8 read (4 x max_entries)
