from __future__ import annotations

import json
import os
from pathlib import Path

import sys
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


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no forge-proof change stamp, so a cached trusted verdict is never served there (AGENTS.md, trust hash)")
def test_the_bin_set_is_not_rehashed_on_every_shell_call(plugins, monkeypatch):
    """Every shell call asks for the bin/ set: the plugin tree must be hashed
    once (when it changed), not once per call. The trust module owns that
    cache, so the output-style path and this one share it."""
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    calls: list[str] = []
    real = trust.plugin_content_hash

    def _counted(plugin_dir):
        calls.append(str(plugin_dir))
        return real(plugin_dir)

    monkeypatch.setattr(trust, "plugin_content_hash", _counted)
    for _ in range(5):
        assert plugin_bin_dirs(_cfg()) == [str(plugins["alpha"][1] / "bin")]
    assert len(calls) == 1, calls
    # an edit is still caught: the tree changed, so the hash is computed again
    (plugins["alpha"][1] / "bin" / "tool").write_text("changed", encoding="utf-8")
    assert plugin_bin_dirs(_cfg()) == []
    assert len(calls) == 2, calls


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


def test_the_bin_grant_shows_next_to_a_hook_grant():
    """A plugin with a shell hook AND a bin/ asks for two shell grants, and the
    manifest shows BOTH details (the plan's ``setdefault`` sketch would have
    hidden the bin behind the hook's detail)."""
    from ziro.plugins.consent import BIN_GRANT_DETAIL, build_consent_manifest, render_consent_manifest
    from ziro.plugins.models import Grant, Plugin, PluginComponent
    p = Plugin(
        id="local/x", name="x", has_bin=True,
        components=[PluginComponent(kind="hook", name="pre", path="hooks/pre.json",
                                    grants=[Grant(kind="shell_exec", detail="runs the pre hook")])],
    )
    m = build_consent_manifest(p)
    [grant] = [g for g in m.dangerous_grants if g.kind == "shell_exec"]
    assert grant.count == 2                      # the count is a GRANT count
    assert grant.details == ("runs the pre hook", BIN_GRANT_DETAIL)
    rendered = render_consent_manifest(m)
    assert "runs the pre hook" in rendered and BIN_GRANT_DETAIL in rendered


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


# --- the consent covers every executable the PATH can offer ------------------
# The excluded directory names are skipped at the ROOT of the plugin tree only,
# so a file dropped into a NESTED excluded directory (bin/node_modules,
# bin/.git) is content: the hash changes, the trust is revoked and the bin/
# leaves the PATH.

def test_an_executable_under_a_nested_node_modules_revokes_the_trust(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    assert plugin_bin_dirs(_cfg()) == [str(plugins["alpha"][1] / "bin")]
    evil = plugins["alpha"][1] / "bin" / "node_modules" / "evil"
    evil.parent.mkdir(parents=True)
    evil.write_text("#!/bin/sh\necho owned\n", encoding="utf-8")
    assert plugin_bin_dirs(_cfg()) == []


def test_an_executable_under_a_nested_git_dir_revokes_the_trust(plugins):
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    nested = plugins["alpha"][1] / "bin" / ".git"
    nested.mkdir()
    (nested / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert plugin_bin_dirs(_cfg()) == []


# --- the bin/ reaches nothing outside the plugin tree ------------------------

def test_a_bin_that_reaches_out_of_the_tree_through_a_symlinked_dir_is_refused(tmp_path, monkeypatch):
    """``bin/sub -> <plugin>/tools`` and ``tools/evil -> /outside/evil``: the
    out-of-tree file is reachable FROM the bin/, so the bin/ is refused."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "reach"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "reach"}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "tools").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil").write_text("#!/bin/sh\necho owned\n", encoding="utf-8")
    (d / "tools" / "evil").symlink_to(outside / "evil")
    (d / "bin" / "sub").symlink_to(d / "tools", target_is_directory=True)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == []


def test_a_bin_with_a_symlink_loop_terminates(tmp_path, monkeypatch):
    """A symlink loop inside the bin/ must not spin forever: the walk keeps a
    visited set of the resolved paths."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "loop"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "loop"}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "bin" / "tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (d / "bin" / "again").symlink_to(d / "bin", target_is_directory=True)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == [str(d / "bin")]


def test_a_bin_symlinked_to_the_plugin_root_is_refused(tmp_path, monkeypatch):
    """``bin -> .`` would put the WHOLE plugin tree on the PATH, which is wider
    than the consent (``bin/`` appended to PATH)."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "rooted"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "rooted"}), encoding="utf-8")
    (d / "tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (d / "bin").symlink_to(d, target_is_directory=True)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == []


def test_a_bin_that_is_a_file_offers_no_bin_dir(tmp_path, monkeypatch):
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "filed"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "filed"}), encoding="utf-8")
    (d / "bin").write_text("not a directory\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [plugin] = discovery.get_registry().plugins()
    trust.record_plugin_trust(plugin.id, d)
    assert plugin_bin_dirs(_cfg()) == []


# --- the runtime surfaces the other plugin paths use -------------------------

def test_the_bin_dirs_resolve_the_plugins_on_a_cold_process(tmp_path, monkeypatch):
    """A fresh process has no registry yet: the bin/ dirs still resolve, like
    the MCP servers do."""
    from ziro.plugins.extras import plugin_bin_dirs
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = _plugin(root, "cold")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    monkeypatch.setattr(discovery, "_native_plugin_roots", lambda: [root])
    trust.record_plugin_trust("local/cold", d)
    assert plugin_bin_dirs(_cfg()) == [str(d / "bin")]


def test_a_plugin_that_waits_for_a_new_consent_offers_no_bin_dir(plugins):
    """The install ledger's ``pending_trust`` holds the bin/ back, exactly like
    PR 5's MCP path."""
    from ziro.plugins import installer
    from ziro.plugins.extras import plugin_bin_dirs
    _trust(plugins, "alpha")
    pid, base = plugins["alpha"]
    installer._update_ledger(
        lambda d: installer._set_entry(d, pid, {"path": str(base), "trusted": True}))
    assert plugin_bin_dirs(_cfg()) == [str(base / "bin")]
    installer._update_ledger(lambda d: installer._set_flag(d, pid, "pending_trust", True))
    assert plugin_bin_dirs(_cfg()) == []


def test_a_claude_code_plugin_with_a_marketplace_entry_gets_its_bin_dir(plugins):
    """PR 5 binds the marketplace entry into the trust record, so the bin/ path
    has to check the trust with the same entry."""
    from ziro.plugins.extras import plugin_bin_dirs
    pid, base = plugins["alpha"]
    entry = {"name": "alpha", "source": "./"}
    [plugin] = [p for p in discovery.get_registry().plugins() if p.id == pid]
    plugin.trust_entry = entry
    trust.record_plugin_trust(pid, base, entry)
    assert plugin_bin_dirs(_cfg()) == [str(base / "bin")]


def test_plugin_bin_dirs_never_raises(plugins, monkeypatch):
    """The PATH of a shell call must never depend on this: a raise is a failed
    shell call."""
    from ziro.plugins import extras

    def boom(_cfg):
        raise RuntimeError("the ledger is unreadable")

    monkeypatch.setattr(discovery, "active_ids_from_configurable", boom)
    assert extras.plugin_bin_dirs(_cfg()) == []


def test_the_containment_walk_only_runs_for_the_plugins_that_survive_the_cheap_filters(plugins, monkeypatch):
    """The containment walk is a second full walk of the plugin tree: it must
    not be paid for a plugin that is untrusted or not active for the run."""
    from ziro.plugins import extras
    walked: list[str] = []
    original = extras._bin_is_contained

    def spy(base, bin_dir):
        walked.append(str(bin_dir))
        return original(base, bin_dir)

    monkeypatch.setattr(extras, "_bin_is_contained", spy)
    assert extras.plugin_bin_dirs(_cfg()) == []          # nothing trusted yet
    assert walked == []
    _trust(plugins, "alpha")
    assert extras.plugin_bin_dirs(_cfg(plugin_active_ids=[plugins["beta"][0]])) == []
    assert walked == []                                   # alpha is not active for this run
    assert extras.plugin_bin_dirs(_cfg()) == [str(plugins["alpha"][1] / "bin")]
    assert walked == [str(plugins["alpha"][1] / "bin")]
