"""The ``code`` section of an agent's settings (F60 Task 5): what it takes, and what an untrusted project may do to it."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ziro.code.bridge import MAX_CALLS_CEILING
from ziro.code.config import CodeConfig, load_code_config
from ziro.config_doctor import run_doctor
from ziro.core import agent_profiles as ap
from ziro.core import trust


@pytest.fixture
def proj(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return root


def _write(layer: Path, data: dict[str, object], *, split: bool = False) -> None:
    folder = layer / "agents/coder"
    folder.mkdir(parents=True, exist_ok=True)
    name, content = ("code_policy.yaml", data) if split else ("settings.yaml", {"code": data})
    (folder / name).write_text(yaml.safe_dump(content), encoding="utf-8")


def _home() -> Path:
    return Path(os.environ["ZIRO_HOME"])


def _coder() -> CodeConfig:
    return load_code_config(ap.get_agent_profile("coder"))


def test_the_default_is_off_for_every_agent_and_any_profile():
    assert all(load_code_config(p) == CodeConfig() for p in [*ap.all_agent_profiles(), *ap.all_subagent_profiles()])
    assert CodeConfig().model_dump() == {"mode": "off", "approvals": "call", "max_calls": 50}
    assert load_code_config(object()) == CodeConfig()  # type: ignore[arg-type]  # a host's profile without the loader


@pytest.mark.parametrize("split", [False, True], ids=["settings.yaml", "split file"])
def test_the_section_is_read(proj, split):
    _write(_home(), {"mode": "only", "approvals": "script", "max_calls": 9}, split=split)
    assert _coder() == CodeConfig(mode="only", approvals="script", max_calls=9)


def test_a_bare_off_is_off(proj):
    _write(_home(), {"mode": "only"})
    trust.record_trust(proj)
    (proj / ".ziro/agents/coder").mkdir(parents=True)
    (proj / ".ziro/agents/coder/settings.yaml").write_text("code:\n  mode: off\n", encoding="utf-8")
    trust.record_trust(proj)
    assert _coder().mode == "off"
    assert [i for i in run_doctor().issues if i.path.startswith("code")] == []


@pytest.mark.parametrize("user, project, expected", [
    ({}, {"mode": "only", "approvals": "script", "max_calls": 200}, ("off", "call", 50)),
    ({"mode": "mixed"}, {"mode": "only"}, ("mixed", "call", 50)),
    ({"mode": "only"}, {"mode": "mixed"}, ("mixed", "call", 50)),
    ({"mode": "only"}, {"mode": False}, ("off", "call", 50)),
    ({"mode": False}, {"mode": "only"}, ("off", "call", 50)),
    ({"mode": "only"}, {"mode": "everything"}, ("only", "call", 50)),
    ({"mode": "only"}, {"mode": ["off"]}, ("only", "call", 50)),
    ({"mode": "only", "approvals": "script"}, {"approvals": "call"}, ("only", "call", 50)),
    ({"mode": "only", "approvals": "call"}, {"approvals": "script"}, ("only", "call", 50)),
    ({"mode": "only", "max_calls": 20}, {"max_calls": 10}, ("only", "call", 10)),
    ({"mode": "only", "max_calls": 20}, {"max_calls": 30}, ("only", "call", 20)),
    ({"mode": "only", "max_calls": 20}, {"max_calls": "200"}, ("only", "call", 20)),
])
@pytest.mark.parametrize("split", [False, True], ids=["settings.yaml", "split file"])
def test_untrusted_project_can_only_narrow(proj, user, project, expected, split):
    _write(_home(), user)
    _write(proj / ".ziro", project, split=split)
    found = _coder()
    assert (found.mode, found.approvals, found.max_calls) == expected


def test_a_trusted_project_may_widen(proj):
    _write(proj / ".ziro", {"mode": "only", "approvals": "script", "max_calls": 200})
    assert _coder() == CodeConfig()
    trust.record_trust(proj)
    assert _coder() == CodeConfig(mode="only", approvals="script", max_calls=200)


def test_the_doctor_says_an_untrusted_project_only_narrows(proj):
    _write(proj / ".ziro", {"mode": "only"})
    (issue,) = [i for i in run_doctor().issues if i.path == "code.mode"]
    assert "untrusted" in issue.message and "tighten" in issue.effect


@pytest.mark.parametrize("bad", [201, 0, -1])
def test_max_calls_above_200_is_a_config_error(proj, bad):
    assert CodeConfig(max_calls=MAX_CALLS_CEILING).max_calls == 200
    with pytest.raises(ValidationError):
        CodeConfig(max_calls=bad)
    _write(_home(), {"max_calls": bad})
    assert [i.severity for i in run_doctor().issues if i.path == "code.max_calls"] == ["error"]


def test_a_misspelled_mode_is_a_config_error(proj):
    _write(_home(), {"mode": "on"})
    with pytest.raises(ValidationError):
        _coder()
    assert [i.severity for i in run_doctor().issues if i.path == "code.mode"] == ["error"]
