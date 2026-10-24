import os
import typing
from typing import Annotated

import pytest
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg

import ziro.rag.retriever as r
from ziro.sources import DirectorySource, MappingSource, SkillLibrary, ZiroDefaults


def _lib(skills: dict[str, str]) -> SkillLibrary:
    return SkillLibrary([MappingSource({f"skills/{k}/SKILL.md": v for k, v in skills.items()})])


def _t(name):
    f = {t.name: t for t in r.make_skill_tools()}[name].func  # the skill tools also return a success artifact
    return lambda *a, **k: out[0] if isinstance(out := f(*a, **k), tuple) else out


def _cfg(lib):
    return {"configurable": {"skill_library": lib}}


def _dir(tmp_path, files: dict[str, bytes]) -> SkillLibrary:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return SkillLibrary([DirectorySource(tmp_path, layout="skills")])


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch):
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {})


def test_library_from_config_or_default(monkeypatch):
    a, b = _lib({"alpha": "alpha guide"}), _lib({"beta": "beta guide"})
    assert "alpha guide" in _t("search_skills")("alpha", state={}, config=_cfg(a))
    assert _t("search_skills")("alpha", state={}, config=_cfg(b)) == "No relevant skills found for this query."
    monkeypatch.setattr("ziro.sources.skills.default_skill_library", lambda: a)
    assert "alpha guide" in _t("search_skills")("alpha", state={}, config=None)
    for tool_obj in r.make_skill_tools():
        assert typing.get_type_hints(tool_obj.func, include_extras=True)["config"] == Annotated[RunnableConfig, InjectedToolArg]


def test_review_focus_read_errors(tmp_path):
    lib = _dir(tmp_path, {"nomd/references/guide.md": b"x", "alpha/SKILL.md": b"x",
                          "alpha/references/bin.md": b"\xff\xfe\x00bad"})
    assert _t("load_skill_ref")("nomd", "guide.md", state={}, config=_cfg(lib)) == "File 'guide.md' not found in skill 'nomd'."
    assert _t("load_skill_ref")("alpha", "bin.md", state={}, config=_cfg(lib)).startswith("Error reading file:")
    (tmp_path / "secret.md").write_text("secret", encoding="utf-8")
    try:
        os.symlink(tmp_path / "secret.md", tmp_path / "alpha" / "leak.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert _t("load_skill_ref")("alpha", "leak.md", state={}, config=_cfg(lib)) == "Invalid path."


def test_plugin_filter_spares_native_shadow(tmp_path, monkeypatch):
    native, plug = tmp_path / "n", tmp_path / "p"
    for root, sid, body in ((native, "shared", "shared native guide"), (plug, "shared", "shared plugin guide"),
                            (plug, "plugonly", "shared plugonly guide")):
        (root / sid).mkdir(parents=True)
        (root / sid / "SKILL.md").write_text(body, encoding="utf-8")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: [plug])
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {"shared": "cc/off", "plugonly": "cc/off"})
    monkeypatch.setattr("ziro.plugins.discovery.active_ids_from_configurable", lambda cfg: set())
    out = _t("search_skills")("shared guide", state={}, config=_cfg(SkillLibrary([ZiroDefaults()])))
    assert "shared native guide" in out and "plugonly" not in out


def test_native_skill_shadow_hides_lower_root_references(tmp_path, monkeypatch):
    native, plugin = tmp_path / "native", tmp_path / "plugin"
    for root, body in ((native, "native guide"), (plugin, "plugin guide")):
        (root / "shared").mkdir(parents=True)
        (root / "shared" / "SKILL.md").write_text(body, encoding="utf-8")
    (plugin / "shared" / "leak.md").write_text("plugin secret", encoding="utf-8")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: [plugin])
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {"shared": "cc/off"})
    monkeypatch.setattr("ziro.plugins.discovery.active_ids_from_configurable", lambda cfg: set())
    library = SkillLibrary([ZiroDefaults()])

    result = _t("search_skills")("native guide", state={}, config=_cfg(library))
    assert "leak.md" not in result
    assert _t("load_skill_ref")("shared", "leak.md", state={}, config=_cfg(library)).startswith("File 'leak.md' not found")


def test_ziro_defaults_symlink_escape_is_invalid_path(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("alpha guide", encoding="utf-8")
    secret = tmp_path / "secret.md"
    secret.write_text("secret", encoding="utf-8")
    try:
        os.symlink(secret, root / "alpha" / "leak.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [root])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: [])
    library = SkillLibrary([ZiroDefaults(plugins=False)])

    assert _t("load_skill_ref")("alpha", "leak.md", state={}, config=_cfg(library)) == "Invalid path."


def test_profiles_expose_default_pair():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.sources import default_skill_library, default_subagent_library
    from ziro.spec import AgentSpec

    p, s = get_agent_profile("default"), SpecProfile(AgentSpec())
    assert p.skill_library is default_skill_library() and p.skill_discovery == "legacy"
    assert s.subagent_library is default_subagent_library() and s.skill_discovery == "legacy"
