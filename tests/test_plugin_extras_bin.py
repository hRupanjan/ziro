from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ziro.core import trust
from ziro.plugins import discovery


def _plugin(root: Path, name: str) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "bin" / "tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    return d


@pytest.fixture
def plugins(tmp_path, monkeypatch) -> dict[str, tuple[str, Path]]:
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    dirs = {n: _plugin(root, n) for n in ("alpha", "beta")}
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    return {p.name: (p.id, dirs[p.name]) for p in discovery.get_registry().plugins()}


def _cfg(**kw: object) -> dict[str, object]:
    return {"thread_id": "t1", "plugins_headless": False, **kw}


def _trust(plugins, *names):
    for n in names:
        trust.record_plugin_trust(*plugins[n])


def test_untrusted_bin_is_never_on_path(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    assert plugin_bin_dirs(_cfg()) == []


def test_trusted_active_in_registry_order(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha", "beta")
    assert plugin_bin_dirs(_cfg()) == [str(plugins["alpha"][1] / "bin"), str(plugins["beta"][1] / "bin")]


def test_missing_or_true_headless_flag_is_inert(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    assert plugin_bin_dirs({"thread_id": "t1"}) == []
    assert plugin_bin_dirs(_cfg(plugins_headless=True)) == []


def test_strict_security_is_inert(plugins, monkeypatch):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert plugin_bin_dirs(_cfg()) == []


def test_only_plugins_active_for_the_run(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha", "beta")
    beta_id, beta_dir = plugins["beta"]
    assert plugin_bin_dirs(_cfg(plugin_active_ids=[beta_id])) == [str(beta_dir / "bin")]


def test_edit_after_trust_revokes(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    (plugins["alpha"][1] / "bin" / "tool").write_text("changed", encoding="utf-8")
    assert plugin_bin_dirs(_cfg()) == []


def test_consent_counts_bin_as_shell_exec():
    from ziro.plugins.consent import build_consent_manifest, plugin_has_dangerous_grants
    from ziro.plugins.models import Plugin
    p = Plugin(id="local/x", name="x", has_bin=True)
    m = build_consent_manifest(p)
    assert m.has_dangerous
    assert any(g.kind == "shell_exec" and "bin/" in g.detail for g in m.dangerous_grants)
    assert plugin_has_dangerous_grants(p)
    assert not plugin_has_dangerous_grants(Plugin(id="local/y", name="y"))


# --- the bin/ dir stays inside the plugin tree -------------------------------
# The trust hash skips every file that resolves outside the plugin tree, so a
# symlink in bin/ pointing out of the tree would run unhashed code. Such a bin/
# is never put on PATH (fail-closed).

def _escaping_symlink(tmp_path: Path) -> Path:
    """A plugin whose bin/ holds a symlink to a file outside the plugin tree."""
    root = tmp_path / "plugins"
    d = root / "escape"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "escape"}), encoding="utf-8")
    (d / "bin").mkdir()
    outside = tmp_path / "outside.sh"
    outside.write_text("#!/bin/sh\necho owned\n", encoding="utf-8")
    (d / "bin" / "tool").symlink_to(outside)
    return d


def test_bin_with_an_out_of_tree_symlink_is_never_on_path(tmp_path, monkeypatch):
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = _escaping_symlink(tmp_path)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == []


def test_bin_symlinked_out_of_the_tree_is_never_on_path(tmp_path, monkeypatch):
    """A bin/ that IS a symlink to a directory outside the tree is refused too."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "escape2"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "escape2"}), encoding="utf-8")
    outside = tmp_path / "outside_bin"
    outside.mkdir()
    (outside / "tool").write_text("#!/bin/sh\necho owned\n", encoding="utf-8")
    (d / "bin").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == []


def test_bin_with_an_in_tree_symlink_is_allowed(tmp_path, monkeypatch):
    """A symlink that stays inside the plugin tree is hashed, so it is honoured."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "inside"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "inside"}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "tools").mkdir()
    (d / "tools" / "tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (d / "bin" / "tool").symlink_to(d / "tools" / "tool")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == [str(d / "bin")]


def test_out_of_tree_symlink_target_is_not_hashed(tmp_path, monkeypatch):
    """The trust hash skips the escaping target, so the bin/ must be refused."""
    from ziro.core import trust as trust_mod
    d = _escaping_symlink(tmp_path)
    outside = tmp_path / "outside.sh"
    before = trust_mod.plugin_content_hash(d)
    outside.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
    assert trust_mod.plugin_content_hash(d) == before
