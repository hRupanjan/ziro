"""F45 phase 4.1: ``permissionMode`` and ``hooks:`` in a child's ``*.agent.md``."""

from __future__ import annotations

import logging

import pytest

from ziro.hooks.models import HookEvent
from ziro.skills.frontmatter import parse_agent_frontmatter

MODES = ("default", "manual", "plan", "dontAsk", "acceptEdits", "auto", "bypassPermissions")
HOOKS = {
    "PreToolUse": [{"matcher": "shell:*", "hooks": [{"type": "command", "command": "echo pre"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}],
}


@pytest.mark.parametrize("mode", MODES)
def test_permission_mode_parsed(mode):
    from ziro.core.agent_profiles import subagent_profile

    assert parse_agent_frontmatter({"permissionMode": mode}).permission_mode == mode
    assert subagent_profile("scout", {"permissionMode": mode}).permission_mode == mode
    assert subagent_profile("scout", {}).permission_mode is None


def test_unknown_permission_mode_ignored(caplog):
    from ziro.core.agent_profiles import subagent_profile

    assert parse_agent_frontmatter({"permissionMode": "yolo"}).permission_mode is None
    assert parse_agent_frontmatter({"permissionMode": 3}).permission_mode is None
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        prof = subagent_profile("scout-unknown-mode", {"permissionMode": "yolo"})
    assert prof.permission_mode is None
    assert "permissionMode" in caplog.text and "yolo" in caplog.text


def test_hooks_block_parsed():
    from ziro.core.agent_profiles import subagent_profile

    cfg = subagent_profile("scout", {"hooks": HOOKS}).child_hooks
    assert cfg is not None
    pre, stop = cfg.hooks
    assert (pre.event, pre.matcher, pre.shell) == (HookEvent.pre_tool, "shell:*", "echo pre")
    assert pre.stdin == "claude_code" and pre.use_bash and not pre.interpolate and pre.cc is None
    assert (stop.event, stop.shell) == (HookEvent.subagent_stop, "echo done")  # a child's own Stop is its SubagentStop
    assert subagent_profile("scout", {}).child_hooks is None
    assert subagent_profile("scout", {"hooks": {"Bogus": [{"hooks": [{"type": "command", "command": "x"}]}]}}).child_hooks is None


def test_plugin_agent_ignores_both(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\npermissionMode: acceptEdits\nhooks:\n  PreToolUse:\n    - hooks:\n"
        "        - {type: command, command: echo x}\n---\nReview.\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    prof = get_subagent_profile("fd:rev")
    assert prof.plugin_owner and prof.permission_mode is None and prof.child_hooks is None
