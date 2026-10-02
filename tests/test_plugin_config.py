"""PluginConfig type + plugin_config.yaml loader (plugin-config Task 1)."""
import logging

import pytest

from ziro.core.config import load_plugin_config
from ziro.spec import PluginConfig


def test_defaults_are_all_unset():
    cfg = PluginConfig()
    assert cfg.enabled is None  # unset != False — the layer chain needs this
    assert cfg.allow == ()
    assert cfg.deny == ()
    assert cfg.preapproved_marketplaces == ()


def test_is_frozen():
    import dataclasses

    cfg = PluginConfig()
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.enabled = True  # type: ignore[misc]


def test_missing_file_yields_all_unset(tmp_path):
    cfg = load_plugin_config(tmp_path / "nope.yaml")
    assert cfg.enabled is None
    assert cfg.allow == ()


def test_parses_full_file(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text(
        "enabled: true\n"
        "allow:\n  - cc/ralph-loop\n  - cc/caveman\n"
        "deny:\n  - some/untrusted-plugin\n"
        "preapproved_marketplaces:\n  - https://github.com/acme/ziro-marketplace\n",
        encoding="utf-8",
    )
    cfg = load_plugin_config(p)
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop", "cc/caveman")
    assert cfg.deny == ("some/untrusted-plugin",)
    assert cfg.preapproved_marketplaces == ("https://github.com/acme/ziro-marketplace",)


def test_explicit_false_is_preserved(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: false\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is False


def test_empty_file_is_unset_not_disabled(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("# just a comment\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is None


def test_malformed_yaml_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: [unclosed\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False  # fail closed — the file existing means intent


def test_wrong_schema_fails_closed(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("- a\n- b\n", encoding="utf-8")  # list at top level
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert load_plugin_config(p).enabled is False
    assert caplog.records


def test_unknown_key_fails_closed(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nbogus_key: 1\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert load_plugin_config(p).enabled is False
    assert caplog.records


def test_overrides_merge_shallow_override_wins(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nallow:\n  - a\n", encoding="utf-8")
    cfg = load_plugin_config(p, overrides={"allow": ["b"]})
    assert cfg.allow == ("b",)
    assert cfg.enabled is True


def test_scalar_allow_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("allow: cc/ralph-loop\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_scalar_deny_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("deny: some/untrusted-plugin\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_non_bool_enabled_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text('enabled: "yes"\n', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_bad_override_value_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p, overrides={"allow": "not-a-list"})
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_unknown_key_via_overrides_no_file_fails_closed(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(
            tmp_path / "nope.yaml", overrides={"bogus_typo_key": True}
        )
    assert any("nope.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_unknown_key_via_overrides_on_valid_file_fails_closed(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p, overrides={"bogus_typo_key": True})
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False


def test_non_string_item_in_allow_fails_closed_and_warns(tmp_path, caplog):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("allow:\n  - foo\n  - [nested, list]\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
    assert cfg.enabled is False
