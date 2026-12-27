"""`ziro agents ...`: every change lands in the user layer and takes effect (built-in agents too)."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

import ziro_cli.cli.manage_agents as ma
from ziro.core.agent_profiles import AGENTS_DIR, default_agent_id, get_agent_profile
from ziro.core.paths import resolve_user_root
from ziro.core.settings_io import read_settings


def _args(**kw: object) -> argparse.Namespace:
    base: dict[str, object] = {"name": None, "description": None, "model": None, "template": None, "no_copy": False}
    return argparse.Namespace(**{**base, **kw})


@pytest.fixture(autouse=True)
def _no_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ma, "_autosync_launch", lambda: None)


def test_changes_to_a_built_in_agent_take_effect_and_leave_the_package_alone() -> None:
    bundled = (AGENTS_DIR / "researcher" / "settings.yaml").read_bytes()
    assert ma.cmd_disable(_args(agent_id="researcher")) == 0
    assert ma.cmd_set_model(_args(agent_id="researcher", model="claude-sonnet-5")) == 0
    assert ma.cmd_set_provider(_args(agent_id="researcher", provider="anthropic")) == 0
    p = get_agent_profile("researcher")
    assert (p.enabled, p.model, p.provider, p.name) == (False, "claude-sonnet-5", "anthropic", "Researcher")
    assert p.load_tool_policy() == get_agent_profile("researcher").load_tool_policy()
    assert (AGENTS_DIR / "researcher" / "settings.yaml").read_bytes() == bundled

    assert ma.cmd_enable(_args(agent_id="researcher")) == 0
    assert ma.cmd_set_model(_args(agent_id="researcher", model="none")) == 0  # clears the bundled pin too
    p = get_agent_profile("researcher")
    assert (p.enabled, p.model) == (True, None)

    assert ma.cmd_remove(_args(agent_id="researcher")) == 0  # only the user's changes go
    assert get_agent_profile("researcher").model == "google/gemini-2.5-flash"
    assert ma.cmd_remove(_args(agent_id="researcher")) == 1


def test_only_a_trusted_project_can_override_the_key_and_that_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    d = tmp_path / ".ziro" / "agents" / "researcher"
    d.mkdir(parents=True)
    (d / "settings.yaml").write_text("meta:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    assert ma.cmd_disable(_args(agent_id="researcher")) == 0  # untrusted: it cannot turn the agent back on
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    assert ma.cmd_disable(_args(agent_id="researcher")) == 1
    assert "this project's" in capsys.readouterr().err


def test_a_users_legacy_meta_file_is_carried_over() -> None:
    d = resolve_user_root() / "agents" / "mine"
    d.mkdir(parents=True)
    (d / "meta.yaml").write_text("name: Mine\nmodel: gpt-4o\n", encoding="utf-8")
    assert ma.cmd_set_provider(_args(agent_id="mine", provider="openai")) == 0
    p = get_agent_profile("mine")
    assert (p.name, p.model, p.provider) == ("Mine", "gpt-4o", "openai")


def test_unknown_agent_errors() -> None:
    assert ma.cmd_set_provider(_args(agent_id="ghost", provider="anthropic")) == 1


def test_add_copies_the_template_but_not_a_projects_rules(tmp_path: Path) -> None:
    d = tmp_path / ".ziro" / "agents" / "default"
    d.mkdir(parents=True)
    (d / "settings.yaml").write_text("permissions:\n  default_action: allow\n  marker: x\n", encoding="utf-8")
    assert ma.cmd_add(_args(agent_id="helper", name="Helper", model="gpt-4o")) == 0
    made = read_settings(resolve_user_root() / "agents" / "helper")
    template = read_settings(AGENTS_DIR / "default")
    assert {k: v for k, v in made.items() if k != "meta"} == {k: v for k, v in template.items() if k != "meta"}
    p = get_agent_profile("helper")
    assert (p.name, p.model, p.enabled) == ("Helper", "gpt-4o", True)
    assert ma.cmd_add(_args(agent_id="helper")) == 1
    assert ma.cmd_add(_args(agent_id="other", template="ghost")) == 1


@pytest.mark.parametrize("bad", ["..", "../x", "a/b", "a\\b", ".hidden", ""])
def test_an_id_that_is_not_a_plain_name_is_refused(bad: str) -> None:
    for cmd in (ma.cmd_add, ma.cmd_remove, ma.cmd_remove_subagent):
        assert cmd(_args(agent_id=bad)) == 1


def test_set_default_and_its_reset_when_the_agent_goes() -> None:
    assert ma.cmd_add(_args(agent_id="helper", no_copy=True)) == 0
    assert ma.cmd_set_default(_args(agent_id="helper")) == 0
    assert default_agent_id() == "helper"
    assert ma.cmd_remove(_args(agent_id="helper")) == 0
    assert default_agent_id() == "default"
