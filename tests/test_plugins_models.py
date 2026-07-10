def test_grant_and_component():
    from ziro.plugins.models import Grant, PluginComponent

    g = Grant(kind="shell_exec", detail="6 hooks run shell")
    c = PluginComponent(kind="hook", name="audit", path="hooks/hooks.json",
                        payload={"event": "pre_tool"}, grants=[g])
    assert c.kind == "hook"
    assert c.grants[0].kind == "shell_exec"


def test_plugin_defaults():
    from ziro.plugins.models import Plugin, PluginSource

    p = Plugin(id="acme/git-tools", name="Git Tools",
               source=PluginSource(kind="git", locator="https://github.com/acme/git-tools"))
    assert p.enabled is True and p.scope == "user"
    assert p.components == []


def test_component_kind_validation():
    import pytest
    from pydantic import ValidationError
    from ziro.plugins.models import PluginComponent

    with pytest.raises(ValidationError):
        PluginComponent(kind="bogus", name="x", path="y")
