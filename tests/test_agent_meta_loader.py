"""meta / registry.yaml loaders: same values as the dict readers, never raising."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core import agent_profiles as ap

BUNDLED = sorted(p.parent for p in ap.AGENTS_DIR.glob("*/settings.yaml"))


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _old_fields(agent_id: str, meta: dict) -> tuple:
    """What `_profile_from_meta` produced from a raw meta dict before the model."""
    return (
        meta.get("name", agent_id),
        meta.get("description", ""),
        bool(meta.get("enabled", True)),
        meta.get("model") or None,
        meta.get("provider") or None,
        meta.get("reasoning_effort") or None,
    )


def _fields(p: ap.AgentProfile) -> tuple:
    return (p.name, p.description, p.enabled, p.model, p.provider, p.reasoning_effort)


@pytest.mark.parametrize("agent_dir", BUNDLED, ids=lambda d: d.name)
def test_bundled_meta_characterization(agent_dir: Path) -> None:
    raw = yaml.safe_load((agent_dir / "settings.yaml").read_text(encoding="utf-8"))["meta"]
    assert _fields(ap._load_profile_dir(agent_dir)) == _old_fields(agent_dir.name, raw)


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"name": "A", "description": "d", "enabled": False, "model": "m", "provider": "anthropic"},
        {"enabled": "false"},
        {"enabled": 0, "model": "", "reasoning_effort": False},
        {"reasoning_effort": "low", "unknown": 1},
    ],
)
def test_odd_but_valid_meta_characterization(tmp_path: Path, meta: dict) -> None:
    agent_dir = tmp_path / "odd"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
    assert _fields(ap._load_profile_dir(agent_dir)) == _old_fields("odd", meta)


def test_settings_meta_wins_over_meta_yaml(tmp_path: Path) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: Old\nmodel: m1\n", encoding="utf-8")
    (agent_dir / "settings.yaml").write_text("meta:\n  name: New\n", encoding="utf-8")
    p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.model) == ("New", "m1")


def test_bundled_registry_characterization() -> None:
    raw = yaml.safe_load((ap.AGENTS_DIR / "registry.yaml").read_text(encoding="utf-8"))
    assert raw["default"] == "default"


def _layer(monkeypatch: pytest.MonkeyPatch, layer: Path) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [layer])


def test_text_coercions(tmp_path: Path) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: 2024\ndescription:\n", encoding="utf-8")
    p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.description) == ("2024", "")
    (agent_dir / "meta.yaml").write_text("name:\n", encoding="utf-8")
    assert ap._load_profile_dir(agent_dir).name == "a"


@pytest.mark.parametrize("body", ["- a\n- b\n", "name: [unclosed\n"], ids=["list", "yaml-error"])
def test_malformed_meta_yaml_gives_defaults(
    tmp_path: Path, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(body, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert _fields(p) == ("a", "", True, None, None, None)


def test_invalid_field_falls_back_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "settings.yaml").write_text("meta:\n  name: [x]\n  model: m\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.model) == ("a", "m")
    assert any("settings.yaml[meta].name" in m for m in _messages(caplog))


def test_broken_settings_yaml_still_enumerates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "agents" / "good").mkdir(parents=True)
    (tmp_path / "agents" / "good" / "settings.yaml").write_text("meta:\n  name: Good\n", encoding="utf-8")
    (tmp_path / "agents" / "bad").mkdir()
    (tmp_path / "agents" / "bad" / "settings.yaml").write_text("meta: [unclosed\n", encoding="utf-8")
    _layer(monkeypatch, tmp_path)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        names = {p.agent_id: p.name for p in ap.all_agent_profiles()}
    assert names == {"good": "Good", "bad": "bad"}
    assert len(_messages(caplog)) == 1
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")


def test_layered_meta_higher_layer_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low", tmp_path / "high"
    for layer, body in ((low, "meta:\n  name: Low\n  model: m1\n"), (high, "meta:\n  name: High\n")):
        (layer / "agents" / "a").mkdir(parents=True)
        (layer / "agents" / "a" / "settings.yaml").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [high, low])
    p = ap._build_layered_profile("a")
    assert (p.name, p.model, p.config_dir) == ("High", "m1", high / "agents" / "a")


def test_bad_retry_is_left_to_load_retry_config(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from pydantic import ValidationError

    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "settings.yaml").write_text(
        "meta:\n  name: A\n  retry:\n    max_attempts: 0\n", encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert p.name == "A" and _messages(caplog) == []
    with pytest.raises(ValidationError):
        p.load_retry_config()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("default: coder\n", "coder"),
        ("", "default"),
        ("default:\n", "default"),
        ("default: 7\n", "default"),
        ("- a\n", "default"),
        ("default: [unclosed\n", "default"),
        ("default: coder\nextra: 1\n", "coder"),
    ],
)
def test_registry_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, expected: str
) -> None:
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "registry.yaml").write_text(body, encoding="utf-8")
    _layer(monkeypatch, tmp_path)
    assert ap.default_agent_id() == expected


def test_registry_missing_everywhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(monkeypatch, tmp_path)
    assert ap.default_agent_id() == "default"


def test_folder_profile_meta(tmp_path: Path) -> None:
    from ziro.profiles import _FolderProfile

    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "meta.yaml").write_text("name: 7\nenabled: 0\nmodel: ''\n", encoding="utf-8")
    p = _FolderProfile(folder)
    assert (p.name, p.description, p.enabled, p.model, p.provider) == ("7", "", False, None, None)
    (folder / "meta.yaml").write_text("- a\n", encoding="utf-8")
    assert _FolderProfile(folder).name == "mine"


def test_folder_profile_yaml_error_gives_defaults(tmp_path: Path) -> None:
    from ziro.profiles import _FolderProfile

    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "meta.yaml").write_text("name: [unclosed\n", encoding="utf-8")
    assert _FolderProfile(folder).name == "mine"
