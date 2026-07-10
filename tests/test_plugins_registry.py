from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "cc_plugin"


def test_registry_enumerates_by_kind():
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    reg.add(import_claude_code(FIXTURE))
    assert len(reg.plugins()) == 1
    skills = reg.components("skill")
    assert len(skills) == 1
    plugin, comp = skills[0]
    assert comp.name == "summarize"
    assert plugin.name == "git-tools"


def test_registry_enabled_filter():
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    p = import_claude_code(FIXTURE)
    p.enabled = False
    reg.add(p)
    assert reg.plugins() == [p]
    assert reg.enabled() == []
    assert reg.components("skill") == []  # disabled plugins contribute nothing
