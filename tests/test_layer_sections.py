"""security / skills layer sections: same values as the dict reads."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core import resources as R
from ziro.fs.models import SENSITIVE_DENY_DEFAULTS


def _layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: dict) -> None:
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    monkeypatch.setattr(R, "resolve_config_layers", lambda: [tmp_path])
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)


@pytest.mark.parametrize("extra", [[], ["*.secret"], ["*.secret", ".env"], None])
def test_fs_deny_floor_characterization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: object) -> None:
    _layer(tmp_path, monkeypatch, {"security": {"fs_deny_paths": extra}})
    expected = list(SENSITIVE_DENY_DEFAULTS) + (list(extra) if isinstance(extra, list) else [])
    assert R.fs_deny_floor() == list(dict.fromkeys(expected))


@pytest.mark.parametrize("exts", [[".md", "py", "MD", ""], None, ["."]])
def test_ref_extensions_characterization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exts: object) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": exts}})
    raw = exts if isinstance(exts, list) else list(R.DEFAULT_SKILL_REF_EXTENSIONS)
    assert R.skill_ref_extensions() == frozenset(R._normalise_ext(e) for e in raw)


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


@pytest.mark.parametrize(
    ("value", "added"), [("*.secret", ["*.secret"]), ([".env", 7], [".env", "7"]), ({"a": 1}, ["a"])]
)
def test_security_coercions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: object, added: list[str]) -> None:
    _layer(tmp_path, monkeypatch, {"security": {"fs_deny_paths": value}})
    floor = R.fs_deny_floor()
    assert all(a in floor for a in added)
    assert all(d in floor for d in SENSITIVE_DENY_DEFAULTS)


def test_ref_extensions_one_string_narrows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": "md"}})
    assert R.skill_ref_extensions() == frozenset({".md"})


def test_ref_extensions_mapping_gives_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": {"md": True}}})
    assert R.skill_ref_extensions() == frozenset({".md"})  # like every restrictive list


def test_non_mapping_section_gives_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": ["x"], "security": "x"})
    assert R.skill_ref_extensions() == frozenset(R._normalise_ext(e) for e in R.DEFAULT_SKILL_REF_EXTENSIONS)
    assert R.fs_deny_floor() == list(dict.fromkeys(SENSITIVE_DENY_DEFAULTS))


def test_models_published() -> None:
    assert R.SecurityConfig().fs_deny_paths == []
    assert R.SkillsConfig().ref_extensions is None
