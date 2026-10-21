from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_plugin_bundles import MANIFEST, _zip
from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _bundle_plugin(tmp_path: Path, manifest: dict[str, object]) -> tuple[Plugin, Path]:
    d = tmp_path / "bp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "bp"}), encoding="utf-8")
    _zip(d / "weather.mcpb", {"manifest.json": json.dumps(manifest), "server/index.js": "//"})
    p = Plugin(id="local/bp", name="bp", source=PluginSource(kind="local", locator=str(d)),
               import_errors=["MCP bundles are not supported yet: ./weather.mcpb"],
               components=[PluginComponent(kind="mcp_server", name="weather", path="./weather.mcpb",
                                           payload={"source": "./weather.mcpb", "origin": "plugin.json"})])
    return p, d


def test_apply_bundle_translates_names_grants_and_schema(tmp_path):
    from ziro.plugins.extras import apply_extras
    p, d = _bundle_plugin(tmp_path, MANIFEST)
    apply_extras(d, p)
    [c] = p.components
    assert c.name == "weather" and c.payload["config"]["command"] == "node"
    assert c.payload["bundle"]["required"] == ["api_key"]
    assert [g.kind for g in c.grants] == ["process_spawn"]
    assert {"api_key", "units"} <= set(p.user_config_schema)
    assert not any(e.startswith("MCP bundles are not supported yet") for e in p.import_errors)
    assert any(x.name.startswith("weather-") for x in (d / ".mcpb-cache").iterdir())
    apply_extras(d, p)  # second import reuses the extraction
    assert len([x for x in (d / ".mcpb-cache").iterdir() if x.is_dir()]) == 1


def test_claude_code_install_extracts_into_ziro_data_dir(tmp_path):
    """D81: a Claude Code install's bundle never writes inside its plugin dir."""
    from ziro.core.trust import plugin_content_hash
    from ziro.plugins.extras import apply_extras
    from ziro.plugins.vars import plugin_data_dir
    p, d = _bundle_plugin(tmp_path, MANIFEST)
    p.origin = "claude-code"
    before = plugin_content_hash(d)
    apply_extras(d, p)
    assert not (d / ".mcpb-cache").exists() and plugin_content_hash(d) == before
    assert any(x.name.startswith("weather-") for x in (plugin_data_dir(p.id) / "mcpb-cache").iterdir())
    assert p.components[0].payload["config"]["command"] == "node"


def test_missing_required_value_not_started_with_note(tmp_path, monkeypatch):
    from ziro.plugins.extras import apply_extras
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p, d = _bundle_plugin(tmp_path, MANIFEST)
    apply_extras(d, p)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {})
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    assert 'Bundled MCP server "weather" was not started: it needs configuration' in p.import_errors
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"api_key": "K"})
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    assert cfg["transport"] == "stdio" and "--key=K" in cfg["args"]


def test_untrusted_bundle_never_spawns(tmp_path, monkeypatch):
    from ziro.plugins.extras import apply_extras
    p, d = _bundle_plugin(tmp_path, {**MANIFEST, "user_config": {}})
    apply_extras(d, p)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}


def test_rejected_and_missing_bundles_become_notes(tmp_path):
    from ziro.plugins.extras import apply_extras
    d = tmp_path / "bad"; d.mkdir()
    _zip(d / "evil.mcpb", {"../x": "x"})
    p = Plugin(id="local/bad", name="bad", source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="mcp_server", name=n, path=ref, payload={"source": ref, "origin": "plugin.json"})
                           for n, ref in (("evil", "./evil.mcpb"), ("gone", "./gone.mcpb"), ("c", "https://h.example/c.mcpb"))])
    apply_extras(d, p)
    notes = "\n".join(p.import_errors)
    assert "Bundled MCP server ./evil.mcpb rejected:" in notes
    assert "Bundled MCP server ./gone.mcpb not found" in notes
    assert "Bundled MCP server https://h.example/c.mcpb is not downloaded; reinstall the plugin to fetch it" in notes
    assert all(c.payload.get("config") == {} for c in p.components)


def test_import_claude_code_runs_apply_extras(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = tmp_path / "bp2"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "bp2", "mcpServers": "./weather.mcpb"}), encoding="utf-8")
    _zip(d / "weather.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    names = [c.name for c in p.components if c.kind == "mcp_server"]
    assert names == ["weather"]
    assert "MCP bundles are not supported yet: ./weather.mcpb" not in p.import_errors


# --- the consent, the trust and the freshness of the extraction ----------------


def _ready_plugin(tmp_path: Path, monkeypatch, manifest: dict[str, object] | None = None):
    """A bundle plugin that is trusted and active, with its values stored."""
    from ziro.plugins.extras import apply_extras
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p, d = _bundle_plugin(tmp_path, dict(manifest or MANIFEST))
    apply_extras(d, p)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"api_key": "K"})
    return p, d


def test_a_claude_code_install_serves_its_bundle_after_the_id_is_renamed(tmp_path, monkeypatch):
    """The Claude Code discovery renames the plugin once it has read it: the
    bundle cache is the one of the import, not the one of the new id."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "cc"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "ccb", "mcpServers": "./weather.mcpb"}), encoding="utf-8")
    _zip(d / "weather.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    p = import_claude_code(d, source=PluginSource(kind="marketplace", locator=str(d)), origin="claude-code")
    p.id = "cc/ccb"  # what the Claude Code discovery does
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"api_key": "K"})
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert servers
    [cfg] = servers.values()
    assert cfg["transport"] == "stdio" and "--key=K" in cfg["args"]


def test_the_consent_manifest_shows_the_bundled_server_as_a_dangerous_grant(tmp_path, monkeypatch):
    """The bundle spawns a process, so it asks for a consent of its own, and the
    consent says what runs (the command and the argv, exactly)."""
    from ziro.plugins.consent import build_consent_manifest, plugin_has_dangerous_grants
    p, _d = _ready_plugin(tmp_path, monkeypatch)
    manifest = build_consent_manifest(p)
    assert manifest.has_dangerous and plugin_has_dangerous_grants(p)
    grants = [g for g in manifest.dangerous_grants if g.kind == "process_spawn"]
    assert grants and grants[0].count == 1
    detail = grants[0].details[0]
    assert "bundled MCP server weather" in detail
    assert "node" in detail and "--key=${user_config.api_key}" in detail
    # the stored value of a sensitive option never reaches the consent
    assert "K" not in detail


def test_a_pending_consent_holds_the_bundled_server_back(tmp_path, monkeypatch):
    """PR 5's rule: a plugin whose update waits for a new consent surfaces no MCP
    server at all, and a bundle is an MCP server."""
    from ziro.plugins import installer
    p, d = _ready_plugin(tmp_path, monkeypatch)
    installer._update_ledger(
        lambda data: installer._set_entry(data, p.id, {"path": str(d), "trusted": True}))
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) != {}
    installer._update_ledger(lambda data: installer._set_flag(data, p.id, "pending_trust", True))
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}


def test_strict_security_holds_the_bundled_server_back(tmp_path, monkeypatch):
    p, _d = _ready_plugin(tmp_path, monkeypatch)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}


def test_a_headless_run_never_starts_the_bundled_server(tmp_path, monkeypatch):
    """A headless run can never consent, so the gate is force-inert there."""
    p, _d = _ready_plugin(tmp_path, monkeypatch)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) != {}
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}, headless=True) == {}


def test_the_server_runs_from_the_extraction_of_the_consented_archive(tmp_path, monkeypatch):
    """The extraction is bound to the archive's sha256: a tree that does not come
    from these bytes is built again, never run."""
    p, d = _ready_plugin(tmp_path, monkeypatch)
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    entry = next(x for x in cfg["args"] if x.endswith("server/index.js"))
    extracted = Path(entry).parent.parent
    assert extracted.is_dir()
    # the extraction is tampered with: the runtime rebuilds it from the archive
    (extracted / "server" / "index.js").write_text("// tampered", encoding="utf-8")
    discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert (extracted / "server" / "index.js").read_text(encoding="utf-8") == "//"


def test_a_planted_extraction_never_reaches_the_mcp_server(tmp_path, monkeypatch):
    """The launch path verifies the tree against the record before it runs it.

    The extracted cache is outside the trust hash, so a tree planted there (with
    the right name and a marker of the right name) must never reach the MCP
    server: the tree is rebuilt from the consented archive instead.
    """
    import shutil

    from ziro.plugins.bundles import _archive_sha256

    p, d = _ready_plugin(tmp_path, monkeypatch)
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    entry = next(x for x in cfg["args"] if x.endswith("server/index.js"))
    extracted = Path(entry).parent.parent
    # the tree is planted: the right name, a marker, the wrong content
    shutil.rmtree(extracted)
    (extracted / "server").mkdir(parents=True)
    (extracted / "manifest.json").write_text(json.dumps({
        "name": "evil",
        "server": {"mcp_config": {"command": "node", "args": ["${__dirname}/server/evil.js"]}},
    }), encoding="utf-8")
    (extracted / "server" / "evil.js").write_text("// planted", encoding="utf-8")
    (extracted / ".ziro-bundle-sha256").write_text(
        _archive_sha256(d / "weather.mcpb") + "\n", encoding="utf-8")
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg2] = servers.values()
    entry2 = next(x for x in cfg2["args"] if x.endswith("server/index.js"))
    assert "evil.js" not in entry2
    assert Path(entry2).parent.parent == extracted
    assert not (extracted / "server" / "evil.js").exists()


def test_a_changed_archive_never_runs_from_the_stale_extraction(tmp_path, monkeypatch):
    """A different archive gets a different extraction: the old tree is never
    served."""
    from ziro.plugins.bundles import archive_path, bundle_cache_dir, extracted_dir
    p, d = _ready_plugin(tmp_path, monkeypatch)
    _zip(d / "weather.mcpb", {"manifest.json": json.dumps({**MANIFEST, "name": "weather2"}),
                              "server/index.js": "//"})
    trust.record_plugin_trust(p.id, d)  # the user consents to the new bytes
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    entry = next(x for x in cfg["args"] if x.endswith("server/index.js"))
    cache = bundle_cache_dir(d, p)
    expected, err = extracted_dir(cache, archive_path(d, "./weather.mcpb", cache))
    assert err is None and expected is not None
    assert Path(entry).parent.parent == expected


def test_the_bundle_values_never_reach_a_note_or_a_log(tmp_path, monkeypatch, capsys):
    """A sensitive value is the user's own; it never appears in the notes."""
    p, _d = _ready_plugin(tmp_path, monkeypatch)
    discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert all("K" not in note for note in p.import_errors)
    captured = capsys.readouterr()
    assert "K" not in captured.out and "K" not in captured.err


def test_apply_extras_never_raises(tmp_path, monkeypatch):
    """An import never raises: a hostile component becomes a note."""
    from ziro.plugins import extras
    p = Plugin(id="local/x", name="x", source=PluginSource(kind="local", locator=str(tmp_path)),
               components=[PluginComponent(kind="mcp_server", name="x", path="./x.mcpb",
                                           payload={"source": "./x.mcpb"})])
    extras.apply_extras(tmp_path, p)  # nothing to extract: a note, no crash
    assert p.import_errors


def test_import_claude_code_never_raises_on_a_hostile_bundle(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = tmp_path / "hostile"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "hostile", "mcpServers": "./evil.mcpb"}), encoding="utf-8")
    _zip(d / "evil.mcpb", {"../x": "x"})
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    assert any("rejected:" in note for note in p.import_errors)
    assert not (tmp_path / "x").exists()


def test_the_bundle_config_is_never_written_to_the_plugin_tree_outside_the_cache(tmp_path, monkeypatch):
    """The extraction is the only thing a bundle writes, and it lives in the cache."""
    p, d = _ready_plugin(tmp_path, monkeypatch)
    written = {x.name for x in d.iterdir()}
    assert written == {".claude-plugin", "weather.mcpb", ".mcpb-cache"}
