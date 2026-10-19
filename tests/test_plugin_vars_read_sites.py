import json
from pathlib import Path

from ziro.sources import SkillLibrary, SubagentLibrary, ZiroDefaults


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
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    return p


def test_plugin_skill_body_expanded_everywhere(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {"skills/s/SKILL.md": "---\nname: s\n---\nRun ${CLAUDE_PLUGIN_ROOT}/run.py in ${CLAUDE_PROJECT_DIR} ${UNKNOWN}",
                               "skills/s/ref.md": "${CLAUDE_PLUGIN_ROOT} stays"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    lib = SkillLibrary([ZiroDefaults()])
    body = lib.read("s", "SKILL.md")
    assert f"Run {plug.as_posix()}/run.py in {(tmp_path / 'ws').resolve().as_posix()} ${{UNKNOWN}}" in body
    assert lib.read("s", "ref.md") == "${CLAUDE_PLUGIN_ROOT} stays"
    assert plug.as_posix() in lib.search("run", 1)[0].text  # the BM25 index holds the expanded body


def test_native_skill_not_expanded(tmp_path, monkeypatch):
    native = _w(tmp_path / "native", {"s/SKILL.md": "---\nname: s\n---\n${CLAUDE_PLUGIN_ROOT}"})
    plug = _w(tmp_path / "p", {"skills/s/SKILL.md": "---\nname: s\n---\nplugin copy"})
    _install(monkeypatch, plug)  # owner map holds "s", but the native copy wins
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    assert SkillLibrary([ZiroDefaults()]).read("s", "SKILL.md").endswith("${CLAUDE_PLUGIN_ROOT}")


def test_plugin_agent_persona_expanded(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {"agents/rev.md": "---\nname: rev\ndescription: d\n---\nUse ${CLAUDE_PLUGIN_ROOT}/x"})
    _install(monkeypatch, plug)
    prof = SubagentLibrary([ZiroDefaults()]).profile("demo:rev")
    assert prof.load_agent_config().system_prompt == f"Use {plug.as_posix()}/x"


def test_plugin_command_template_expanded(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    plug = _w(tmp_path / "p", {"commands/go.md": "---\ndescription: d\n---\nbash ${CLAUDE_PLUGIN_ROOT}/go.sh $ARGUMENTS"})
    _install(monkeypatch, plug)
    (spec,) = discovery.enabled_plugin_command_specs()
    assert spec[0] == "demo:go" and spec[1] == f"bash {plug.as_posix()}/go.sh $ARGUMENTS"


def test_skill_frontmatter_stays_literal_body_expands(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {"skills/s/SKILL.md": "---\nname: s\ndescription: at ${CLAUDE_PLUGIN_ROOT}\n---\nbody ${CLAUDE_PLUGIN_ROOT}"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    text = SkillLibrary([ZiroDefaults()]).read("s", "SKILL.md")
    assert "description: at ${CLAUDE_PLUGIN_ROOT}\n---" in text and text.endswith(f"body {plug.as_posix()}")


def test_single_skill_dir_and_root_skill_md_expand(tmp_path, monkeypatch):
    single = _w(tmp_path / "p1", {".claude-plugin/plugin.json": {"name": "p1", "skills": ["./skills/eng/ask"]},
                                  "skills/eng/ask/SKILL.md": "---\nname: ask\n---\n${CLAUDE_PLUGIN_ROOT}"})
    root = _w(tmp_path / "p2", {"SKILL.md": "---\nname: rooty\n---\n${CLAUDE_PLUGIN_ROOT}"})
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    for plug, sid in ((single, "ask"), (root, "rooty")):
        _install(monkeypatch, plug)
        assert SkillLibrary([ZiroDefaults()]).read(sid, "SKILL.md").endswith(plug.as_posix())


def test_native_agent_body_stays_literal(tmp_path, monkeypatch):
    layer = tmp_path / "layer"
    (layer / ".subagents").mkdir(parents=True)
    monkeypatch.setattr("ziro.core.agent_profiles.resolve_config_layers", lambda: [layer])
    (layer / ".subagents" / "mine.agent.md").write_text("---\nname: mine\ndescription: d\n---\nUse ${CLAUDE_PLUGIN_ROOT}/x", encoding="utf-8")
    _install(monkeypatch, _w(tmp_path / "p", {"agents/rev.md": "---\nname: rev\ndescription: d\n---\nx"}))
    assert SubagentLibrary([ZiroDefaults()]).profile("mine").load_agent_config().system_prompt == "Use ${CLAUDE_PLUGIN_ROOT}/x"
