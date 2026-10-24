"""The on/off map of the plugins never fails open: a state file that exists but cannot be read must not read
as "every plugin on", and must not be written back over the disable flags it could not show."""

from __future__ import annotations

import json

import pytest

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "plugins_state.json"
    monkeypatch.setattr(disc, "_state_path", lambda: path)
    monkeypatch.setattr(disc, "_LAST_GOOD_STATE", None)
    reg = PluginRegistry()
    for pid in ("cc/a", "cc/b"):
        reg.add(Plugin(id=pid, name=pid[3:]))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    return path


def test_set_enabled_refuses_to_overwrite_a_state_it_could_not_read(state_file):
    state_file.write_text('{"cc/b": false, "cc/', encoding="utf-8")  # truncated
    before = state_file.read_bytes()
    with pytest.raises(OSError):
        disc.set_enabled("cc/a", True)
    assert state_file.read_bytes() == before


def test_set_enabled_still_writes_when_the_file_is_absent_or_valid(state_file):
    disc.set_enabled("cc/a", False)
    disc.set_enabled("cc/b", False)
    assert json.loads(state_file.read_text(encoding="utf-8")) == {"cc/a": False, "cc/b": False}


def test_activation_keeps_the_last_good_map_when_the_file_becomes_unreadable(state_file):
    state_file.write_text('{"cc/b": false}', encoding="utf-8")
    assert disc.effective_active_ids("t1") == {"cc/a"}
    state_file.write_text("{not json", encoding="utf-8")
    assert disc.effective_active_ids("t1") == {"cc/a"}  # cc/b stays off


def test_activation_without_any_good_map_turns_off_what_has_no_explicit_choice(state_file):
    state_file.write_text("{not json", encoding="utf-8")
    assert disc.effective_active_ids("t1") == set()
    state_file.write_text('{"cc/a": true}', encoding="utf-8")  # readable again: back to normal
    assert disc.effective_active_ids("t1") == {"cc/a", "cc/b"}


def test_an_explicit_thread_choice_still_wins_while_the_state_is_unreadable(state_file, monkeypatch):
    state_file.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {"cc/a": True})
    assert disc.effective_active_ids("t1") == {"cc/a"}


def test_the_enable_command_reports_an_unreadable_state_instead_of_crashing(state_file, monkeypatch, capsys):
    import argparse

    from ziro.plugins import installer
    from ziro_cli.cli import plugin as cli

    monkeypatch.setattr(installer, "_load_ledger", lambda: {"cc/a": {}})
    state_file.write_text("{not json", encoding="utf-8")
    assert cli._enable(argparse.Namespace(id="cc/a"), False) == 1
    assert "could not change cc/a" in capsys.readouterr().out
    assert state_file.read_text(encoding="utf-8") == "{not json"


def test_the_scan_shows_what_activation_does_when_the_state_is_unreadable(tmp_path, monkeypatch):
    """`plugin list` and the /plugins panel read `Plugin.enabled`: it said "on" for a plugin that activation
    keeps off, because the scan read the state with the lenient loader."""
    from tests.test_plugins_discovery import _make_plugin

    path = tmp_path / "plugins_state.json"
    monkeypatch.setattr(disc, "_state_path", lambda: path)
    monkeypatch.setattr(disc, "_LAST_GOOD_STATE", None)
    root = tmp_path / "plugins"
    for name in ("a", "b"):
        _make_plugin(root, name)

    def scan() -> dict[str, bool]:
        return {p.id: p.enabled for p in disc.discover_plugins(native_roots=[root], claude_code_dir=tmp_path / "nope")}

    path.write_text("{not json", encoding="utf-8")
    assert scan() == {"local/a": False, "local/b": False}  # no good map yet: nothing without a choice is on
    path.write_text('{"local/b": false}', encoding="utf-8")
    assert scan() == {"local/a": True, "local/b": False}
    path.write_text('{"local/b": fal', encoding="utf-8")  # unreadable again: the last good map stands in
    assert scan() == {"local/a": True, "local/b": False}
