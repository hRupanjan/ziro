import pytest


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


def test_plugin_new_fields_default():
    from ziro.plugins.models import Plugin

    p = Plugin(id="m/x", name="x")
    assert (p.display_name, p.author_email, p.author_url, p.license, p.repository) == ("", "", "", "", "")
    assert p.keywords == [] and p.settings == {} and p.import_errors == []
    assert p.default_enabled is True and p.has_bin is False and p.origin == "marketplace"


@pytest.mark.parametrize("kind", ["lsp_server", "output_style", "monitor", "theme", "workflow"])
def test_new_component_kinds(kind):
    from ziro.plugins.models import PluginComponent

    assert PluginComponent(kind=kind, name="n", path="p").kind == kind


def test_origin_is_validated():
    from pydantic import ValidationError
    from ziro.plugins.models import Plugin

    assert Plugin(id="skills-dir/x", name="x", origin="skills-dir").origin == "skills-dir"
    with pytest.raises(ValidationError):
        Plugin(id="m/x", name="x", origin="elsewhere")
