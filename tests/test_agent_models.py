"""MetaConfig / PersonaConfig / RegistrySpec: coercions equal to the old dict reads."""
from __future__ import annotations

import logging

import pytest

from ziro.core.agent_models import MetaConfig, PersonaConfig, RegistrySpec, parse_meta
from ziro.schemas.lenient import validate_lenient


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _old_meta(meta: dict) -> dict:
    """The dict reads `_profile_from_meta` did before the model (minus `name`,
    whose folder-name default is applied by the caller)."""
    return {
        "enabled": bool(meta.get("enabled", True)),
        "model": meta.get("model") or None,
        "provider": meta.get("provider") or None,
        "reasoning_effort": meta.get("reasoning_effort") or None,
    }


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"enabled": False},
        {"enabled": "false"},  # a quoted string was always truthy
        {"enabled": 0},
        {"enabled": None},
        {"model": "", "provider": None},
        {"model": "${PLANNING_MODEL}", "provider": "openrouter"},
        {"reasoning_effort": False},  # unquoted `off` in YAML
        {"reasoning_effort": "high"},
        {"unknown_key": 1},
    ],
)
def test_meta_coercions_match_dict_reads(meta: dict, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        got = parse_meta(meta, source="settings.yaml[meta]")
    assert got.model_dump(include=set(_old_meta(meta))) == _old_meta(meta)
    assert _messages(caplog) == []


def test_meta_defaults() -> None:
    m = MetaConfig()
    assert (m.name, m.description, m.enabled, m.retry) == (None, "", True, None)


def test_meta_text_coercions() -> None:
    m = parse_meta({"name": 2024, "description": None}, source="s")
    assert (m.name, m.description) == ("2024", "")
    assert parse_meta({"name": None}, source="s").name is None


def test_meta_invalid_field_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = parse_meta({"name": ["a"], "model": "m"}, source="settings.yaml[meta]")
    assert (m.name, m.model) == (None, "m")
    assert _messages(caplog) == ["ignoring invalid settings.yaml[meta].name: Input should be a valid string"]


def test_parse_meta_non_mapping(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert parse_meta(["x"], source="meta.yaml") == MetaConfig()
    assert len(_messages(caplog)) == 1


def test_parse_meta_leaves_retry_alone(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = parse_meta({"name": "A", "retry": {"max_attempts": 0}}, source="s")
    assert m.retry is None and m.name == "A"
    assert _messages(caplog) == []


def test_meta_model_types_retry() -> None:
    # The field exists for the published schema.
    assert MetaConfig(retry={"max_attempts": 5}).retry.max_attempts == 5  # type: ignore[arg-type,union-attr]


def test_persona_coercions() -> None:
    p = validate_lenient(
        PersonaConfig, {"intro": None, "system_prompt": 5, "soul_prompt": "s"}, source="p"
    )
    assert (p.intro, p.system_prompt, p.soul_prompt, p.fallback_messages) == ("", "5", "s", None)


@pytest.mark.parametrize("value", [["a", "b"], "one", None])
def test_persona_fallback_shapes(value: object) -> None:
    assert PersonaConfig(fallback_messages=value).fallback_messages == value  # type: ignore[arg-type]


def test_persona_bad_fallback_item_dropped(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(PersonaConfig, {"fallback_messages": [1, "ok"]}, source="p")
    assert p.fallback_messages == ["ok"]
    assert len(_messages(caplog)) == 1


def test_registry() -> None:
    assert RegistrySpec().default == "default"
    assert validate_lenient(RegistrySpec, {"default": "coder"}, source="r").default == "coder"
    assert validate_lenient(RegistrySpec, {"default": None}, source="r").default == "default"
    assert validate_lenient(RegistrySpec, ["x"], source="r").default == "default"


def test_falsy_text_reads_as_unset() -> None:
    # Unquoted `no` / `off` / 0: every consumer treated a falsy value as unset.
    p = validate_lenient(PersonaConfig, {"intro": False, "system_prompt": 0}, source="p")
    assert (p.intro, p.system_prompt) == ("", "")
    assert parse_meta({"description": False}, source="s").description == ""
