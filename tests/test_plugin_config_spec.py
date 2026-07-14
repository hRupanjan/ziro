"""AgentSpec.plugins + create_agent(plugins=) + SDK default-off (plugin-config Task 3)."""
import pytest

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec, PluginConfig


def _gate(**kw):
    """The gate a create_agent(**kw) would resolve to, without building an Agent."""
    from ziro.agent import _normalize_plugins

    return SpecProfile(AgentSpec(plugins=_normalize_plugins(kw.get("plugins")))).load_plugin_config()


def test_spec_default_has_no_plugin_config():
    assert AgentSpec().plugins is None


def test_sdk_default_is_off():
    # Decision 1: create_agent surfaces zero plugins unless asked.
    assert SpecProfile(AgentSpec()).load_plugin_config().enabled is False


def test_plugins_true_means_all_installed():
    assert _gate(plugins=True).enabled is True
    assert _gate(plugins=True).allow == ()


def test_plugins_false_means_none():
    assert _gate(plugins=False).enabled is False


def test_plugins_sequence_becomes_allowlist():
    cfg = _gate(plugins=["cc/ralph-loop", "cc/caveman"])
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop", "cc/caveman")


def test_plugins_object_passes_through():
    obj = PluginConfig(enabled=True, deny=("bad/one",))
    cfg = _gate(plugins=obj)
    assert cfg is obj


def test_plugins_none_defers_to_surface_default_off():
    assert _gate(plugins=None).enabled is False


def test_spec_profile_honors_explicit_spec_plugins():
    spec = AgentSpec(plugins=PluginConfig(enabled=True, allow=("cc/x",)))
    cfg = SpecProfile(spec).load_plugin_config()
    assert cfg.enabled is True
    assert cfg.allow == ("cc/x",)


def test_spec_profile_never_reads_project_layers(tmp_path, monkeypatch):
    """A plugin_config.yaml on disk must not reach a spec-driven agent."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plugin_config.yaml").write_text("enabled: true\n", encoding="utf-8")
    assert SpecProfile(AgentSpec()).load_plugin_config().enabled is False


def test_create_agent_accepts_plugins_kwarg():
    from ziro.agent import create_agent

    agent = create_agent(plugins=["cc/x"], name="t")
    assert agent._spec.plugins == PluginConfig(enabled=True, allow=("cc/x",))


def test_create_agent_rejects_spec_plus_plugins():
    from ziro.agent import create_agent

    with pytest.raises(ValueError, match="spec="):
        create_agent(spec=AgentSpec(), plugins=True)


def test_plugin_config_exported_from_top_level_ziro():
    import ziro

    assert ziro.PluginConfig is PluginConfig


def test_plugins_empty_list_means_none():
    from ziro.agent import _normalize_plugins

    cfg = _normalize_plugins([])
    assert cfg == PluginConfig(enabled=False)
    assert cfg.enabled is False


def test_plugins_empty_list_differs_from_true():
    from ziro.agent import _normalize_plugins

    assert _normalize_plugins([]) != _normalize_plugins(True)


def test_plugins_bare_string_raises_type_error():
    from ziro.agent import _normalize_plugins

    with pytest.raises(TypeError):
        _normalize_plugins("cc/x")
