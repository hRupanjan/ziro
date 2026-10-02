"""plugins gate: strict model, whole-gate fail-closed, warnings on ziro.config."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core.config import load_plugin_config
from ziro.spec import PluginConfig, PluginsSection


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_section_model_is_strict() -> None:
    PluginsSection.model_validate({"enabled": True, "allow": ["a"], "deny": [], "preapproved_marketplaces": []})
    for bad in ({"enabled": "yes"}, {"allow": "a"}, {"allow": [1]}, {"bogus": 1}):
        with pytest.raises(Exception):
            PluginsSection.model_validate(bad)


@pytest.mark.parametrize(
    "body",
    ["enabled: true\nallow: [1]\n", "enabled: 'yes'\n", "enabled: true\nbogus: 1\n", "- a\n", "enabled: [x\n"],
)
def test_invalid_field_fails_closed_whole(tmp_path: Path, body: str, caplog: pytest.LogCaptureFixture) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text(body, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert load_plugin_config(p) == PluginConfig(enabled=False)
    assert len(_messages(caplog)) == 1


def test_warning_is_logged_not_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str], recwarn: pytest.WarningsRecorder) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text("allow: cc/x\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is False
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")
    assert len(recwarn) == 0


def test_valid_file_unchanged(tmp_path: Path) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nallow: [a, 'cc/*']\ndeny: [b]\n", encoding="utf-8")
    assert load_plugin_config(p) == PluginConfig(enabled=True, allow=("a", "cc/*"), deny=("b",))


def test_data_and_overrides(tmp_path: Path) -> None:
    assert load_plugin_config(data={"enabled": True}, overrides={"deny": ["x"]}) == PluginConfig(
        enabled=True, deny=("x",)
    )
