"""Regression tests for the independent PR 6 security audit (criticals first)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.test_plugin_bundle_surfacing import RUNNABLE, _bundle_plugin, _ready_plugin
from tests.test_plugin_bundles import _zip
from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.models import PluginComponent
from ziro.plugins.registry import PluginRegistry

pytestmark = pytest.mark.skipif(os.name == "nt", reason="symlinks")


def _tree(path: Path) -> set[str]:
    return {p.relative_to(path).as_posix() for p in path.rglob("*")} if path.exists() else set()


# --- critical 1: no extraction before the consent ------------------------------


def test_discovery_never_extracts_a_local_bundle(tmp_path):
    """import_claude_code (run for every discovered plugin) extracted at once."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "repo"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "r", "mcpServers": ["./a.mcpb", "./b.mcpb"]}), encoding="utf-8")
    for name in ("a", "b"):
        _zip(d / f"{name}.mcpb", {"manifest.json": json.dumps({**RUNNABLE, "name": name}), "server/index.js": "//"})
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    assert not (d / ".mcpb-cache").exists()
    # the consent still shows what would run
    servers = [c for c in p.components if c.kind == "mcp_server"]
    assert {c.name for c in servers} == {"a", "b"}
    assert all(c.payload["config"]["command"] == "node" for c in servers)


def test_a_symlinked_bundle_cache_is_never_written_through(tmp_path, monkeypatch):
    p, d = _ready_plugin(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (d / ".mcpb-cache").symlink_to(outside, target_is_directory=True)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    assert _tree(outside) == set()
    assert any("link" in e for e in p.import_errors)


def test_a_planted_temp_link_is_not_followed_by_the_extraction(tmp_path):
    from ziro.plugins import bundles

    outside = tmp_path / "outside"
    outside.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    archive = tmp_path / "s.mcpb"
    _zip(archive, {"manifest.json": "{}", "x": "1"})
    dest = cache / "t"
    # the temp name is pid + counter: a plugin can guess the next one
    nxt = next(bundles._TMP_COUNTER)
    (cache / f"t.tmp-{os.getpid()}-{nxt + 1}").symlink_to(outside, target_is_directory=True)
    assert bundles.safe_extract(archive, dest) is None
    assert _tree(outside) == set()


# --- critical 2: the archive has to be inside the hashed tree ------------------


def _bundle_at(tmp_path: Path, ref: str):
    manifest: dict[str, object] = dict(RUNNABLE)
    p, d = _bundle_plugin(tmp_path, manifest)
    (d / "weather.mcpb").rename(d / "moved.mcpb")
    target = d / ref
    target.parent.mkdir(parents=True, exist_ok=True)
    (d / "moved.mcpb").rename(target)
    p.components[0] = PluginComponent(kind="mcp_server", name="weather", path=ref,
                                      payload={"source": ref, "origin": "plugin.json"})
    return p, d


@pytest.mark.parametrize("ref", ["./node_modules/x/s.mcpb", "./.git/s.mcpb", "./.mcpb-cache/s.mcpb", "./a/../node_modules/s.mcpb"])
def test_an_archive_in_a_hash_excluded_dir_is_refused(tmp_path, ref):
    from ziro.plugins.extras import apply_extras

    p, d = _bundle_at(tmp_path, ref)
    apply_extras(d, p)
    [c] = p.components
    assert c.payload.get("bundle") is None and c.payload["config"] == {}
    assert [g.kind for g in c.grants] == ["process_spawn"]  # still reported as a spawn
    assert any("not found" in e for e in p.import_errors)


def test_an_archive_behind_a_symlinked_dir_is_refused(tmp_path):
    from ziro.plugins.extras import apply_extras

    p, d = _bundle_at(tmp_path, "./real/s.mcpb")
    (d / "link").symlink_to(d / "real", target_is_directory=True)
    p.components[0].payload["source"] = "./link/s.mcpb"
    apply_extras(d, p)
    assert p.components[0].payload.get("bundle") is None
    assert any("not found" in e for e in p.import_errors)


def test_an_archive_in_the_hashed_tree_is_still_accepted(tmp_path):
    from ziro.plugins.extras import apply_extras

    p, d = _bundle_at(tmp_path, "./sub/dir/s.mcpb")
    apply_extras(d, p)
    assert p.components[0].payload["bundle"]["sha256"]
    # and its bytes are covered by the trust hash
    before = trust.plugin_content_hash(d)
    (d / "sub/dir/s.mcpb").write_bytes(b"changed")
    assert trust.plugin_content_hash(d) != before
