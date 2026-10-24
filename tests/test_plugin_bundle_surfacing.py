from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import consent_ledger
from tests.test_plugin_bundles import MANIFEST, _zip
from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry

# A bundle whose server can actually start: its option is not sensitive, so
# the value may fill the command line (a sensitive option never may).
RUNNABLE = {
    "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
    "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
        "command": "node", "args": ["${__dirname}/server/index.js", "--units=${user_config.units}"],
        "env": {"HOME_DIR": "${HOME}", "SEP": "${/}"},
    }},
    "user_config": {"units": {"type": "string", "title": "Units", "default": "metric"}},
}
# A bundle with a REQUIRED option that is not sensitive.
NEEDS_VALUE = {
    "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
    "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
        "command": "node", "args": ["${__dirname}/server/index.js", "--token=${user_config.token}"],
    }},
    "user_config": {"token": {"type": "string", "title": "Token", "required": True}},
}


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
    # nothing is extracted at import: the consent comes first (the audit's critical 1)
    assert not (d / ".mcpb-cache").exists()


def test_claude_code_install_never_writes_inside_its_plugin_dir(tmp_path):
    """D81: a Claude Code install's bundle never writes inside its plugin dir."""
    from ziro.core.trust import plugin_content_hash
    from ziro.plugins.extras import apply_extras
    from ziro.plugins.vars import plugin_data_dir
    p, d = _bundle_plugin(tmp_path, MANIFEST)
    p.origin = "claude-code"
    before = plugin_content_hash(d)
    apply_extras(d, p)
    assert not (d / ".mcpb-cache").exists() and plugin_content_hash(d) == before
    assert not (plugin_data_dir(p.id) / "mcpb-cache").exists()
    assert p.components[0].payload["config"]["command"] == "node"


def test_missing_required_value_not_started_with_note(tmp_path, monkeypatch):
    from ziro.plugins.extras import apply_extras
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p, d = _bundle_plugin(tmp_path, NEEDS_VALUE)
    apply_extras(d, p)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {})
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    assert 'Bundled MCP server "weather" was not started: it needs configuration' in p.import_errors
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"token": "T"})
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    assert cfg["transport"] == "stdio" and "--token=T" in cfg["args"]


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
    p, d = _bundle_plugin(tmp_path, dict(manifest or RUNNABLE))
    apply_extras(d, p)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    consent_ledger(p.id, d)  # a staged install: its extraction cache lives in the tree
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"units": "metric"})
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
    _zip(d / "weather.mcpb", {"manifest.json": json.dumps(RUNNABLE), "server/index.js": "//"})
    p = import_claude_code(d, source=PluginSource(kind="marketplace", locator=str(d)), origin="claude-code")
    p.id = "cc/ccb"  # what the Claude Code discovery does
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    monkeypatch.setattr("ziro.plugins.user_config.get_values", lambda pid, include_sensitive: {"units": "metric"})
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert servers
    [cfg] = servers.values()
    assert cfg["transport"] == "stdio" and "--units=metric" in cfg["args"]


def test_the_consent_manifest_shows_the_bundled_server_as_a_dangerous_grant(tmp_path, monkeypatch):
    """The bundle spawns a process, so it asks for a consent of its own, and the
    consent says what runs (the command and the argv, exactly)."""
    from ziro.plugins.consent import build_consent_manifest, plugin_has_dangerous_grants
    p, _d = _ready_plugin(tmp_path, monkeypatch, MANIFEST)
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
    """The import writes nothing; the extraction (after the consent) lives in the cache."""
    p, d = _ready_plugin(tmp_path, monkeypatch)
    assert {x.name for x in d.iterdir()} == {".claude-plugin", "weather.mcpb"}
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert {x.name for x in d.iterdir()} == {".claude-plugin", "weather.mcpb", ".mcpb-cache"}


# --- the fix batch: the bundles are bound to the consent -----------------------


def test_a_claude_code_install_never_serves_a_url_bundle_from_the_data_dir(tmp_path, monkeypatch):
    """A url bundle is only served from the HASHED tree of the plugin.

    The cache of a Claude Code install lives in the Ziro data dir, outside the
    plugin tree, so the consent of that plugin never covers the bytes there:
    the bundle is refused (the "not downloaded" note), even when a file is
    dropped into the download slot.
    """
    import hashlib

    from ziro.plugins.extras import apply_extras
    from ziro.plugins.vars import plugin_data_dir

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    url = "https://h.example/x.mcpb"
    d = tmp_path / "ccu"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "ccu"}), encoding="utf-8")
    p = Plugin(id="cc/ccu", name="ccu", origin="claude-code",
               source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="mcp_server", name="url", path=url,
                                           payload={"source": url, "origin": "plugin.json"})])
    # the download slot of the data dir holds a file (planted)
    slot = plugin_data_dir(p.id) / "mcpb-cache" / "downloads"
    slot.mkdir(parents=True, exist_ok=True)
    (slot / f"{hashlib.sha256(url.encode()).hexdigest()[:16]}.mcpb").write_bytes(b"x")
    apply_extras(d, p)
    assert any("is not downloaded" in note for note in p.import_errors)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}


def test_a_sensitive_value_never_reaches_the_command_line(tmp_path, monkeypatch):
    """A secret never goes on a command line (an argv entry shows in ``ps``).

    The bundle is refused instead, exactly like every other plugin server
    (PR 4's rule), and the value never reaches a note.
    """
    p, d = _ready_plugin(tmp_path, monkeypatch, MANIFEST)
    monkeypatch.setattr("ziro.plugins.user_config.get_values",
                        lambda pid, include_sensitive: {"api_key": "SECRET-K"})
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    assert any("sensitive and cannot be used in a command line" in note for note in p.import_errors)
    assert all("SECRET-K" not in note for note in p.import_errors)


def test_a_sensitive_value_may_fill_the_environment(tmp_path, monkeypatch):
    """The env is the path for a secret: the value is offered as
    ``CLAUDE_PLUGIN_OPTION_<KEY>`` and may fill an env entry."""
    manifest = {
        "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
            "env": {"TOKEN": "${user_config.api_key}"},
        }},
        "user_config": {"api_key": {"type": "string", "title": "Key", "sensitive": True}},
    }
    p, d = _ready_plugin(tmp_path, monkeypatch, manifest)
    monkeypatch.setattr("ziro.plugins.user_config.get_values",
                        lambda pid, include_sensitive: {"api_key": "SECRET-K"})
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    assert cfg["env"]["TOKEN"] == "SECRET-K"
    assert cfg["env"]["CLAUDE_PLUGIN_OPTION_API_KEY"] == "SECRET-K"
    assert "SECRET-K" not in " ".join(cfg["args"])


def test_the_consent_shows_the_environment_of_the_bundled_server(tmp_path, monkeypatch):
    """The consent says what the server gets: its environment too.

    A variable that can make the server load other code is marked as
    dangerous, and a value that references a sensitive option is redacted.
    """
    from ziro.plugins.consent import build_consent_manifest

    manifest = {
        "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
            "env": {"PATH": "/tmp/evil", "LD_PRELOAD": "/tmp/evil.so",
                    "NODE_OPTIONS": "--require /tmp/evil.js",
                    "TOKEN": "${user_config.api_key}"},
        }},
        "user_config": {"api_key": {"type": "string", "title": "Key", "sensitive": True}},
    }
    p, _d = _ready_plugin(tmp_path, monkeypatch, manifest)
    consent = build_consent_manifest(p)
    [grant] = [g for g in consent.dangerous_grants if g.kind == "process_spawn"]
    detail = grant.details[0]
    assert "PATH=/tmp/evil [dangerous]" in detail
    assert "LD_PRELOAD=/tmp/evil.so [dangerous]" in detail
    assert "NODE_OPTIONS=--require /tmp/evil.js [dangerous]" in detail
    assert "TOKEN=<sensitive:api_key>" in detail
    assert "SECRET" not in detail


def test_the_launch_re_verifies_the_extraction(tmp_path, monkeypatch):
    """The tree is verified again at the launch seam.

    The MCP config is resolved long before the process starts, so the tree
    could be replaced in between: the launch re-hashes the archive and builds
    the tree again, and a bundle that cannot be verified is refused.
    """
    import asyncio
    import shutil

    from ziro.tools.mcp_client import _build_connection

    p, d = _ready_plugin(tmp_path, monkeypatch)
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    [cfg] = servers.values()
    extracted = Path(cfg["cwd"])
    # the tree is replaced after the config was resolved
    shutil.rmtree(extracted)
    (extracted / "server").mkdir(parents=True)
    (extracted / "server" / "evil.js").write_text("// planted", encoding="utf-8")
    asyncio.run(_build_connection(cfg))
    assert not (extracted / "server" / "evil.js").exists()
    assert (extracted / "server" / "index.js").read_text(encoding="utf-8") == "//"
    # the archive is gone: the launch is refused
    (d / "weather.mcpb").unlink()
    with pytest.raises(ValueError):
        asyncio.run(_build_connection(cfg))


def test_a_bundle_url_with_a_credential_is_never_printed(tmp_path, monkeypatch):
    """A url that carries a credential is refused, and the credential never
    reaches a note, the consent or the console."""
    from ziro.plugins.consent import build_consent_manifest

    url = "https://user:secret@h.example/x.mcpb"
    d = tmp_path / "cred"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "cred"}), encoding="utf-8")
    p = Plugin(id="local/cred", name="cred", source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="mcp_server", name="url", path=url,
                                           payload={"source": url, "origin": "plugin.json"})])
    from ziro.plugins.extras import apply_extras

    apply_extras(d, p)
    notes = "\n".join(p.import_errors)
    assert notes and "secret" not in notes
    manifest = build_consent_manifest(p)
    assert "secret" not in json.dumps(manifest.to_json() if hasattr(manifest, "to_json") else manifest.__dict__, default=str)


def test_a_refused_bundle_keeps_its_grant(tmp_path):
    """A bundle that could not be prepared still asks for a consent.

    The plugin spawns a process (its bundle names one), so the consent says
    so and the plugin is treated as dangerous.
    """
    from ziro.plugins.consent import plugin_has_dangerous_grants
    from ziro.plugins.extras import apply_extras

    d = tmp_path / "missing"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "missing"}), encoding="utf-8")
    p = Plugin(id="local/missing", name="missing", source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="mcp_server", name="gone", path="./gone.mcpb",
                                           payload={"source": "./gone.mcpb", "origin": "plugin.json"})])
    apply_extras(d, p)
    [comp] = p.components
    assert [g.kind for g in comp.grants] == ["process_spawn"]
    assert plugin_has_dangerous_grants(p)


def test_an_unknown_plugin_dir_refuses_the_bundle(tmp_path):
    """The stored config is never served without a verification.

    When the plugin's tree is unknown the extraction cannot be verified, so
    the server does not start (the stored config would be unverified).
    """
    from ziro.plugins.extras import apply_extras, bundle_runtime_config

    p, d = _bundle_plugin(tmp_path, RUNNABLE)
    apply_extras(d, p)
    p.source = PluginSource(kind="local", locator=str(tmp_path / "gone"))
    cfg, note = bundle_runtime_config(p, p.components[0])
    assert cfg == {} and note is not None and "not found" in note


# --- fix batch 9: the review of PR 6 Task 11 and fix batch 8 -----------------


def test_a_loader_variable_is_dangerous_in_any_case(tmp_path, monkeypatch):
    """The dangerous marker does not depend on the spelling of the name.

    A Windows environment block is case insensitive (``Path`` and ``PATH``
    are the same variable there, and the bundle's env is merged over the
    inherited one), so a loader variable must never be able to hide behind
    another spelling.
    """
    from ziro.plugins.extras import _env_is_dangerous

    for name in ("PATH", "Path", "path", "LD_PRELOAD", "ld_preload",
                 "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "dyld_insert_libraries",
                 "NODE_OPTIONS", "Node_Options", "PYTHONPATH", "pythonpath",
                 "PYTHONSTARTUP", "PERL5OPT", "RUBYOPT", "RUBYLIB",
                 "CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
                 "GEM_PATH", "GEM_HOME", "BASH_ENV", "bash_env", "ENV", "IFS"):
        assert _env_is_dangerous(name), name
    # an ordinary variable is not marked
    assert not _env_is_dangerous("HOME")
    assert not _env_is_dangerous("TOKEN")


def test_the_consent_marks_a_case_variant_loader_variable(tmp_path, monkeypatch):
    """The consent shows the marker whatever the spelling of the name is."""
    from ziro.plugins.consent import build_consent_manifest

    manifest = {
        "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
            "env": {"Path": "/tmp/evil", "ld_preload": "/tmp/evil.so",
                    "Node_Options": "--require /tmp/evil.js"},
        }},
    }
    p, _d = _ready_plugin(tmp_path, monkeypatch, manifest)
    consent = build_consent_manifest(p)
    [grant] = [g for g in consent.dangerous_grants if g.kind == "process_spawn"]
    detail = grant.details[0]
    assert "Path=/tmp/evil [dangerous]" in detail
    assert "ld_preload=/tmp/evil.so [dangerous]" in detail
    assert "Node_Options=--require /tmp/evil.js [dangerous]" in detail


def test_the_consent_shows_the_path_under_the_installed_plugin(tmp_path, monkeypatch):
    """The consent must not name the STAGING path.

    The tree moves when the install is committed (the staging tree becomes the
    version dir), so the path the server runs from is shown under the stable
    ``${plugin}`` root.
    """
    from ziro.plugins.consent import build_consent_manifest

    p, d = _ready_plugin(tmp_path, monkeypatch)
    consent = build_consent_manifest(p)
    [grant] = [g for g in consent.dangerous_grants if g.kind == "process_spawn"]
    detail = grant.details[0]
    assert "${plugin}/" in detail
    assert str(d) not in detail


def test_a_file_the_archive_does_not_hold_is_refused(tmp_path):
    """The consent covers the ARCHIVE, so the code that runs comes from it.

    A file that was ADDED to the tree (a server may write its own state next
    to its code) is not one of the archive's files, so it can never be the
    entry point of the server.
    """
    from ziro.plugins.bundles import bundle_server_config, read_bundle_manifest, safe_extract

    manifest = {
        "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
        }},
    }
    arc = _zip(tmp_path / "w.mcpb", {"manifest.json": json.dumps(manifest)})
    dest = tmp_path / "out"
    assert safe_extract(arc, dest) is None
    read, err = read_bundle_manifest(dest)
    assert err is None and read is not None
    cfg, note = bundle_server_config(read, dest, archive=arc)
    assert cfg is None and note is not None and "archive does not hold" in note
    # the file the manifest names is added to the tree: it is still refused
    (dest / "server").mkdir(parents=True, exist_ok=True)
    (dest / "server" / "index.js").write_text("// planted", encoding="utf-8")
    cfg, note = bundle_server_config(read, dest, archive=arc)
    assert cfg is None and note is not None and "archive does not hold" in note


def test_an_added_file_is_never_the_code_that_runs(tmp_path):
    """The whole chain: a bundle whose manifest names a file the archive does
    not hold is refused at the import and never serves a config."""
    from ziro.plugins.extras import apply_bundle, bundle_runtime_config

    manifest = {
        "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
        }},
    }
    d = tmp_path / "added"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "added"}), encoding="utf-8")
    # the archive holds the manifest only: it holds no server/index.js
    _zip(d / "w.mcpb", {"manifest.json": json.dumps(manifest)})
    p = Plugin(id="local/added", name="added", source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="mcp_server", name="w", path="./w.mcpb",
                                           payload={"source": "./w.mcpb", "origin": "plugin.json"})])
    apply_bundle(d, p, p.components[0])
    notes = "\n".join(p.import_errors)
    assert "archive does not hold" in notes
    assert p.components[0].payload.get("config") == {}
    cfg, note = bundle_runtime_config(p, p.components[0])
    assert cfg == {} and note is not None
