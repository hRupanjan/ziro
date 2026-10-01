"""persona loader: same effective values as the dict reader, never raising."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core import agent_profiles as ap

KEYS = ("intro", "system_prompt", "soul_prompt", "fallback_messages")
BUNDLED = sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml"))


def _get(cfg: object, key: str) -> object:
    value = cfg.get(key) if isinstance(cfg, dict) else getattr(cfg, key)
    return value or None  # every consumer treats "", [] and unset alike


@pytest.mark.parametrize("agent_id", BUNDLED)
def test_bundled_persona_characterization(agent_id: str) -> None:
    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("persona") or {}
    cfg = profile.load_agent_config()
    assert {k: _get(cfg, k) for k in KEYS} == {k: raw.get(k) or None for k in KEYS}


def test_subagent_md_persona_characterization() -> None:
    cfg = ap.get_subagent_profile("scout").load_agent_config()
    assert _get(cfg, "system_prompt")
    assert _get(cfg, "intro") is None


from ziro.core.agent_models import PersonaConfig  # noqa: E402


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _profile(agent_dir: Path) -> ap.AgentProfile:
    return ap.AgentProfile(agent_id=agent_dir.name, name="n", description="", config_dir=agent_dir)


def test_returns_model_with_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    assert _profile(tmp_path).load_agent_config() == PersonaConfig()


def test_partial_persona_override_inherits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low" / "agents" / "a", tmp_path / "high" / "agents" / "a"
    low.mkdir(parents=True)
    high.mkdir(parents=True)
    (low / "settings.yaml").write_text(
        "persona:\n  intro: LOW\n  system_prompt: SYS\n  fallback_messages: [fb]\n", encoding="utf-8"
    )
    (high / "settings.yaml").write_text("persona:\n  intro: HIGH\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path / "high", tmp_path / "low"])
    cfg = _profile(high).load_agent_config()
    assert (cfg.intro, cfg.system_prompt, cfg.fallback_messages) == ("HIGH", "SYS", ["fb"])


def test_legacy_agent_config_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "agent_config.yaml").write_text("system_prompt: FROM_SPLIT\nsoul_prompt:\n", encoding="utf-8")
    cfg = _profile(tmp_path).load_agent_config()
    assert (cfg.system_prompt, cfg.soul_prompt) == ("FROM_SPLIT", "")


def test_invalid_field_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "settings.yaml").write_text(
        "persona:\n  intro: {a: 1}\n  system_prompt: KEEP\n", encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = _profile(tmp_path).load_agent_config()
    assert (cfg.intro, cfg.system_prompt) == ("", "KEEP")
    assert any("settings.yaml[persona].intro" in m for m in _messages(caplog))


def test_yaml_error_gives_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "agent_config.yaml").write_text("system_prompt: [unclosed\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert _profile(tmp_path).load_agent_config() == PersonaConfig()
    assert len(_messages(caplog)) == 1


def test_config_loader_path_and_yaml_error(tmp_path: Path) -> None:
    from ziro.core.config import load_agent_config

    good = tmp_path / "agent_config.yaml"
    good.write_text("intro: I\n", encoding="utf-8")
    assert load_agent_config(good).intro == "I"
    assert load_agent_config(tmp_path / "missing.yaml") == PersonaConfig()
    good.write_text("intro: [unclosed\n", encoding="utf-8")
    assert load_agent_config(good) == PersonaConfig()
    good.write_text("- a\n", encoding="utf-8")
    assert load_agent_config(good) == PersonaConfig()


def test_spec_profile_persona() -> None:
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    assert SpecProfile(AgentSpec()).load_agent_config() == PersonaConfig()


@pytest.mark.parametrize(
    "raw",
    [
        {"intro": False},  # unquoted `no` / `off`
        {"system_prompt": 0},
        {"soul_prompt": None},
        {"fallback_messages": "one"},
        {"intro": "I", "unknown": 1},
    ],
)
def test_odd_but_valid_persona_characterization(raw: dict) -> None:
    from ziro.core.config import load_agent_config

    cfg = load_agent_config(data=raw)
    assert {k: _get(cfg, k) for k in KEYS} == {k: raw.get(k) or None for k in KEYS}


@pytest.mark.parametrize("broken", ["settings.yaml", "agent_config.yaml"])
def test_broken_layer_keeps_lower_layer_persona(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    low, high = tmp_path / "low" / "agents" / "a", tmp_path / "high" / "agents" / "a"
    low.mkdir(parents=True)
    high.mkdir(parents=True)
    (low / "settings.yaml").write_text("persona:\n  intro: LOW\n  system_prompt: SYS\n", encoding="utf-8")
    (high / broken).write_text("persona: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path / "high", tmp_path / "low"])
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = _profile(high).load_agent_config()
    assert (cfg.intro, cfg.system_prompt) == ("LOW", "SYS")
    assert len(_messages(caplog)) == 1


def test_broken_layer_still_raises_for_other_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml

    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "settings.yaml").write_text("tools: [unclosed\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        _profile(tmp_path).load_tool_policy()
