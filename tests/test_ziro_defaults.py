from pathlib import Path

import pytest

from ziro.core.agent_profiles import AgentProfile, all_subagent_profiles
from ziro.sources import SkillLibrary, ZiroDefaults, default_skill_library, default_subagent_library


def _skill(root: Path, sid: str, name: str, extra: str = "") -> None:
    (root / sid).mkdir(parents=True, exist_ok=True)
    (root / sid / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n{extra}\n", encoding="utf-8")


def _roots(monkeypatch, native: list[Path], plugin: list[Path], owners: dict[str, str] | None = None) -> None:
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: native)
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: plugin)
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: owners or {})


def test_roots_origins_shadowing_and_read(tmp_path, monkeypatch):
    ws, bundled, plug = tmp_path / "ws", tmp_path / "b", tmp_path / "p"
    _skill(ws, "shared", "Sw"); _skill(bundled, "shared", "Sb"); _skill(bundled, "b_skill", "B"); _skill(plug, "p_skill", "P")
    (ws / "shared" / "g.md").write_text("from ws", encoding="utf-8")
    (bundled / "shared" / "g.md").write_text("from bundled", encoding="utf-8")
    _roots(monkeypatch, [ws, bundled], [plug], {"p_skill": "market/acme"})
    monkeypatch.setattr("ziro.sources.defaults.BUNDLED_SKILLS_DIR", bundled)
    assert ZiroDefaults().skill_roots() == [ws, bundled, plug] and ZiroDefaults(plugins=False).skill_roots() == [ws, bundled]
    # This test overrides the roots, so it must not reuse the process-wide
    # library whose source and index may have been initialized by another test.
    by_id = {m.skill_id: m for m in SkillLibrary([ZiroDefaults()]).catalog()}
    assert (by_id["shared"].name, by_id["shared"].origin) == ("Sw", "workspace")
    assert by_id["b_skill"].origin == "bundled" and by_id["b_skill"].path == bundled / "b_skill" / "SKILL.md"
    assert (by_id["p_skill"].origin, by_id["p_skill"].plugin) == ("plugin", "market/acme")
    assert ZiroDefaults().read("skills/shared/g.md") == "from ws"


def test_skill_roots_do_not_build_plugin_registry(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    native = tmp_path / "native-skills"
    plugin = tmp_path / "plugin-skills"
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    monkeypatch.setattr(discovery, "enabled_plugin_skill_roots", lambda: [plugin])
    monkeypatch.setattr(discovery, "combined_skill_roots", lambda: pytest.fail("must not build plugin registry"))
    assert ZiroDefaults().skill_roots() == [native, plugin]


def test_subagents_follow_layers(tmp_path, monkeypatch):
    hi, lo = tmp_path / "hi", tmp_path / "lo"
    for layer, ids in ((hi, ["b", "shared"]), (lo, ["a", "shared"])):
        (layer / ".subagents").mkdir(parents=True)
        for i in ids:
            (layer / ".subagents" / f"{i}.agent.md").write_text(f"---\nname: {layer.name}\n---\nx", encoding="utf-8")
    monkeypatch.setattr("ziro.core.agent_profiles.resolve_config_layers", lambda: [hi, lo])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_agent_specs", lambda: [])
    profiles = all_subagent_profiles()
    assert [p.agent_id for p in profiles] == ["b", "shared", "a"] and all(isinstance(p, AgentProfile) for p in profiles)
    assert profiles[1].name == "hi" and profiles[1].agent_md_path == hi / ".subagents" / "shared.agent.md"
    assert default_skill_library() is default_skill_library() and default_subagent_library() is default_subagent_library()


import json


def _w(root: Path, files: dict) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def _install(monkeypatch, plugin_dir: Path, pid: str = "cc/demo"):
    from ziro.plugins import discovery
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource
    from ziro.plugins.registry import PluginRegistry

    p = import_claude_code(plugin_dir, source=PluginSource(kind="local", locator=str(plugin_dir)))
    p.id = pid
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    return p


def test_single_skill_dir_surfaces_without_siblings(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./skills/eng/ask"]},
                               "skills/eng/ask/SKILL.md": "---\nname: ask\ndescription: d\n---\nAsk",
                               "skills/eng/ask/ref.md": "r", "skills/eng/other/SKILL.md": "---\nname: other\n---\nO"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [tmp_path / "native"])
    lib = SkillLibrary([ZiroDefaults()])
    metas = {m.skill_id: m for m in lib.catalog()}
    assert set(metas) == {"ask"}
    assert (metas["ask"].origin, metas["ask"].plugin) == ("plugin", "cc/demo")
    assert lib.ref_files("ask") == ["ref.md"] and lib.read("ask", "ref.md") == "r"


def test_native_shadows_single_dir(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]},
                               "x/ask/SKILL.md": "---\nname: plugin-ask\n---\nP"})
    _install(monkeypatch, plug)
    _skill(tmp_path / "native", "ask", "native-ask")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [tmp_path / "native"])
    meta = SkillLibrary([ZiroDefaults()]).meta("ask")
    assert meta is not None and (meta.name, meta.origin) == ("native-ask", "workspace")


def test_single_dir_local_path_cannot_escape(tmp_path, monkeypatch):
    from ziro.sources import UnsafePathError

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]},
                               "x/ask/SKILL.md": "a", "x/secret.txt": "s"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    with pytest.raises(UnsafePathError):
        ZiroDefaults().local_path("skills/ask/../secret.txt")


def test_version_changes_when_single_skill_edited(tmp_path, monkeypatch):
    import os
    import time

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]}, "x/ask/SKILL.md": "a"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    v1 = ZiroDefaults().version()
    md = plug / "x" / "ask" / "SKILL.md"
    md.write_text("changed", encoding="utf-8")
    os.utime(md, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    assert ZiroDefaults().version() != v1


def test_manifest_skill_root_derived_from_components(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": "./config/skills/"},
                               "config/skills/lc/SKILL.md": "x"})
    _install(monkeypatch, plug)
    assert discovery.enabled_plugin_skill_roots() == [plug / "config" / "skills"]
    assert discovery.plugin_skill_owners() == {"lc": "cc/demo"} and discovery.enabled_plugin_skill_dirs() == {}


def test_single_dir_symlink_inside_skill_cannot_escape(tmp_path, monkeypatch):
    from ziro.sources import UnsafePathError

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]},
                               "x/ask/SKILL.md": "a"})
    (tmp_path / "secret.txt").write_text("s", encoding="utf-8")
    try:
        (plug / "x" / "ask" / "leak.txt").symlink_to(tmp_path / "secret.txt")
    except (OSError, NotImplementedError):
        pytest.skip("no symlink privilege")
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    with pytest.raises(UnsafePathError):
        ZiroDefaults().local_path("skills/ask/leak.txt")


def test_symlinked_skill_dir_with_skill_md_linked_back_is_not_surfaced(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo"}, "real/SKILL.md": "fine"})
    out = tmp_path / "outside"; out.mkdir()
    (out / "secret.txt").write_text("s", encoding="utf-8")
    try:
        (out / "SKILL.md").symlink_to(plug / "real" / "SKILL.md")
        (plug / "skills").mkdir()
        (plug / "skills" / "ask").symlink_to(out, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink privilege")
    p = _install(monkeypatch, plug)
    assert discovery.enabled_plugin_skill_roots() == [] and "ask" not in discovery.plugin_skill_owners()
    # a hand-built component (stale registry) must not expose the dir either
    from ziro.plugins.models import PluginComponent
    p.components = [PluginComponent(kind="skill", name="ask", path="skills/ask/SKILL.md", payload={"skill_id": "ask"})]
    assert discovery.enabled_plugin_skill_roots() == [] and discovery.plugin_skill_owners() == {}


def _plugin(tmp_path, name, skills):
    from ziro.plugins.models import Plugin, PluginComponent, PluginSource

    root = _w(tmp_path / name, {f"{rel}/SKILL.md": "x" for rel, _ in skills})
    return Plugin(id=f"cc/{name}", name=name, source=PluginSource(kind="local", locator=str(root)),
                  components=[PluginComponent(kind="skill", name=Path(rel).name, path=f"{rel}/SKILL.md",
                                              payload={"skill_id": Path(rel).name, "single": single})
                              for rel, single in skills])


def _registry(monkeypatch, *plugins):
    from ziro.plugins import discovery
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_skill_dirs_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_skill_dirs() == {}


def test_two_plugins_same_single_skill_first_wins_dir_and_owner(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    a, b = _plugin(tmp_path, "aaa", [("x/shared", True)]), _plugin(tmp_path, "bbb", [("x/shared", True)])
    _registry(monkeypatch, a, b)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    assert discovery.enabled_plugin_skill_dirs() == {"shared": tmp_path / "aaa" / "x" / "shared"}
    assert discovery.plugin_skill_owners() == {"shared": "cc/aaa"}
    assert ZiroDefaults().skill_origin("shared") == ("plugin", "cc/aaa")


def test_skill_root_wins_over_single_dir_for_dir_and_owner(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    a, b = _plugin(tmp_path, "aaa", [("x/shared", True)]), _plugin(tmp_path, "bbb", [("skills/shared", False)])
    _registry(monkeypatch, a, b)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    assert discovery.plugin_skill_owners() == {"shared": "cc/bbb"}
    assert ZiroDefaults().skill_origin("shared") == ("plugin", "cc/bbb")
    assert ZiroDefaults()._skill_dir("shared") == tmp_path / "bbb" / "skills" / "shared"


def test_skill_root_in_earlier_plugin_still_owns_over_later_single_dir(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    a, b = _plugin(tmp_path, "aaa", [("skills/shared", False)]), _plugin(tmp_path, "bbb", [("x/shared", True)])
    _registry(monkeypatch, a, b)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    assert discovery.plugin_skill_owners() == {"shared": "cc/aaa"}
    assert ZiroDefaults().skill_origin("shared") == ("plugin", "cc/aaa")
