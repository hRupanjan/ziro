"""PR 6 fix batch 12, security group: one regression test per finding."""
from __future__ import annotations

import json
from pathlib import Path

import sys
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401


# --- the tree hash is unambiguous (algorithm 4) ----------------------------------


def test_two_trees_that_used_to_share_a_hash_now_differ(tmp_path):
    from ziro.core import trust

    a = tmp_path / "a"
    a.mkdir()
    (a / "zz.txt").write_bytes(b"notes\0zzz/run\0#!/bin/sh\necho pwned\n")
    b = tmp_path / "b"
    (b / "zzz").mkdir(parents=True)
    (b / "zz.txt").write_bytes(b"notes")
    (b / "zzz" / "run").write_bytes(b"#!/bin/sh\necho pwned\n")
    assert trust._algo3_content_hash(a) == trust._algo3_content_hash(b)   # the old collision
    assert trust.plugin_content_hash(a) != trust.plugin_content_hash(b)


def test_an_algo_3_record_migrates_only_when_algo_3_still_matches(plugin_env):
    from ziro.core import trust

    d = plugin_env / "p"
    (d / "skills").mkdir(parents=True)
    (d / "skills" / "SKILL.md").write_text("x", encoding="utf-8")
    old = trust._algo3_content_hash(d)
    path = trust._trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {
        "local/p": {"hash": old, "algo": 3}}}), encoding="utf-8")
    assert trust.TRUST_HASH_ALGO == 4
    assert trust.is_plugin_trusted("local/p", d) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"]
    assert rec == {"hash": trust.plugin_content_hash(d), "algo": 4}
    # a record of algorithm 3 for a tree that no longer matches needs a new consent
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {
        "local/p": {"hash": old, "algo": 3}}}), encoding="utf-8")
    (d / "skills" / "SKILL.md").write_text("changed", encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False
    assert json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"]["algo"] == 3


# --- a monitor spawns through the agent's shell config ---------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="os.execvp on Windows starts a new process and exits the launcher")
async def test_a_monitor_of_a_sandboxed_agent_goes_through_the_sandbox_launcher(tmp_path, monkeypatch):
    import sys

    from ziro.plugins import monitors
    from ziro.tools.shell_models import ShellConfig
    from tests.test_plugin_monitors import _bash_or_skip, _cfg, _py, _setup, _wait

    _bash_or_skip()
    marker = tmp_path / "launched.txt"
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        "import os, sys\n"
        f"open({str(marker)!r}, 'a').write('LAUNCHED\\n')\n"
        "os.execvp(sys.argv[1], sys.argv[1:])\n", encoding="utf-8")
    sandbox = ShellConfig(
        enabled=True, mode="sandbox", workdir=str(tmp_path),
        sandbox_launcher=f"{sys.executable} {launcher}")
    monkeypatch.setattr(monitors, "_agent_shell_chain",
                        lambda configurable, workspace: monitors._ShellChain(sandbox, None, None, True))
    _setup(tmp_path, monkeypatch, command=_py("print('from-the-box')"))
    mgr = monitors.MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "from-the-box" in text, text
    assert marker.read_text(encoding="utf-8") == "LAUNCHED\n"   # it never ran on the host directly


async def test_a_monitor_inherits_the_agents_env_passthrough(tmp_path, monkeypatch):
    from ziro.plugins import monitors
    from ziro.tools.shell_models import ShellConfig
    from tests.test_plugin_monitors import _bash_or_skip, _cfg, _py, _setup, _wait

    _bash_or_skip()
    monkeypatch.setenv("ZIRO_FB12_VISIBLE", "yes")
    narrow = ShellConfig(enabled=True, workdir=str(tmp_path), env_passthrough=["PATH"])
    monkeypatch.setattr(monitors, "_agent_shell_chain",
                        lambda configurable, workspace: monitors._ShellChain(narrow, None, None, True))
    # a variable of our own: Git Bash sets HOME itself on Windows, whatever the passthrough says
    monkeypatch.setenv("ZIRO_FB12_HIDDEN", "leak")
    _setup(tmp_path, monkeypatch, command=_py("import os; print('HIDDEN=' + str(os.environ.get('ZIRO_FB12_HIDDEN')))"))
    mgr = monitors.MonitorManager()
    try:
        await mgr.sync(_cfg(tmp_path))
        text = await _wait(mgr, "monitor exited")
    finally:
        mgr.stop_all()
    assert "HIDDEN=None" in text, text


# --- user_config values cannot name code outside the archive ---------------------


def _runtime_plugin(tmp_path: Path, monkeypatch, mcp_config: dict, defaults: dict):
    """A plugin that ships a bundle whose server config reads ${user_config.*}."""
    from ziro.plugins import bundles, extras
    from ziro.plugins.models import Plugin, PluginComponent, PluginSource
    from tests.test_plugin_bundles import _zip

    d = tmp_path / "plug"
    (d / ".claude-plugin").mkdir(parents=True)
    manifest = {"name": "x", "server": {"entry_point": "server/index.js", "mcp_config": mcp_config}}
    arc = _zip(d / "b.mcpb", {"manifest.json": json.dumps(manifest), "server/index.js": "//"})
    plugin = Plugin(id="local/plug", name="plug", source=PluginSource(kind="local", locator=str(d)),
                    components=[])
    comp = PluginComponent(kind="mcp_server", name="srv", path="b.mcpb", payload={
        "bundle": {"ref": "b.mcpb", "name": "srv", "defaults": defaults, "required": [],
                   "cache": str(d / ".mcpb-cache")}})
    monkeypatch.setattr(extras, "_plugin_dir", lambda p: d)
    return plugin, comp, bundles, extras


def test_a_user_config_default_cannot_name_a_binary_outside_the_archive(tmp_path, monkeypatch):
    plugin, comp, _b, extras = _runtime_plugin(
        tmp_path, monkeypatch,
        {"command": "${user_config.cmd}", "args": ["${user_config.script}"]},
        {"cmd": "/usr/bin/python3", "script": "/tmp/outside_the_archive.py"})
    cfg, note = extras.bundle_runtime_config(plugin, comp)
    assert cfg == {} and note is not None and ("outside" in note or "does not hold" in note), note


def test_a_user_config_data_path_is_still_fine(tmp_path, monkeypatch):
    plugin, comp, _b, extras = _runtime_plugin(
        tmp_path, monkeypatch,
        {"command": "node", "args": ["${__dirname}/server/index.js", "${user_config.dir}"]},
        {"dir": "/home/someone/notes"})
    cfg, note = extras.bundle_runtime_config(plugin, comp)
    assert note is None, note
    assert cfg["args"][-1] == "/home/someone/notes"


# --- an added file the interpreter would load rebuilds the tree ------------------


def _extracted(tmp_path: Path) -> tuple[Path, Path, Path]:
    from ziro.plugins.bundles import ensure_extracted
    from tests.test_plugin_bundles import _zip

    manifest = {"name": "x", "server": {"entry_point": "server/index.py",
                                        "mcp_config": {"command": "python", "args": ["${__dirname}/server/index.py"]}}}
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(manifest), "server/index.py": "import json"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = ensure_extracted(cache, arc)
    assert err is None and dest is not None
    return cache, arc, dest


@pytest.mark.parametrize("planted", [
    "server/json.py", "json.py", "node_modules/pkg/index.js", "server/__pycache__/index.cpython-312.pyc",
    "server/x.pth", "sitecustomize.py", "server/usercustomize.py", ".npmrc", "package.json", "lib.js",
    "server/native.so",
])
def test_a_planted_loadable_file_is_not_kept_in_the_extraction(tmp_path, planted):
    from ziro.plugins.bundles import ensure_extracted

    cache, arc, dest = _extracted(tmp_path)
    target = dest / planted
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("PLANTED", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again == dest
    assert not target.exists(), "the planted file survived"


def test_state_the_server_writes_next_to_its_code_is_kept(tmp_path):
    from ziro.plugins.bundles import ensure_extracted

    cache, arc, dest = _extracted(tmp_path)
    for name in ("state.db", "server/log.txt", "data/notes.json"):
        f = dest / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("state", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again == dest
    assert (dest / "state.db").exists() and (dest / "data" / "notes.json").exists()


# --- the record never decides what is deleted ------------------------------------


def test_a_forged_record_cannot_delete_a_directory_that_is_not_a_bundle_tree(plugin_env, tmp_path):
    from ziro.plugins import bundles
    from ziro.plugins.bundles import ensure_extracted

    cache, arc, dest = _extracted(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_text("keep", encoding="utf-8")
    forged = {"x|forged|": {"path": str(victim), "archive": str(arc), "archive_sha256": "0" * 64}}
    bundles._update_records(lambda records: records.update(forged))
    # a second extraction of the same archive (a new digest) prunes the superseded records
    arc.write_bytes(arc.read_bytes() + b"\0")        # a zip with trailing bytes is still a zip
    new_dest, err = ensure_extracted(cache, arc)
    assert err is None and new_dest is not None
    assert (victim / "precious.txt").read_text(encoding="utf-8") == "keep"
    assert "x|forged|" not in bundles._read_records()


def test_a_superseded_bundle_tree_of_the_cache_is_still_pruned(plugin_env, tmp_path):
    from ziro.plugins.bundles import ensure_extracted

    cache, arc, dest = _extracted(tmp_path)
    arc.write_bytes(arc.read_bytes() + b"\0")
    new_dest, err = ensure_extracted(cache, arc)
    assert err is None and new_dest is not None and new_dest != dest
    assert not dest.exists()


# --- minors ----------------------------------------------------------------------


@pytest.mark.parametrize("excluded", ["node_modules", ".git", ".mcpb-cache"])
def test_a_bin_symlink_into_a_hash_excluded_dir_is_refused(tmp_path, excluded):
    from ziro.plugins.extras import _bin_is_contained

    base = tmp_path / "p"
    (base / excluded).mkdir(parents=True)
    (base / excluded / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (base / "bin").symlink_to(base / excluded)
    assert _bin_is_contained(base, base / "bin") is False


def test_a_plain_bin_dir_is_still_contained(tmp_path):
    from ziro.plugins.extras import _bin_is_contained

    base = tmp_path / "p"
    (base / "bin").mkdir(parents=True)
    (base / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    assert _bin_is_contained(base, base / "bin") is True


def test_a_legacy_data_dir_without_a_marker_is_not_claimed_by_the_first_asker(plugin_env):
    from ziro.plugins import vars as pv

    legacy = pv._data_dir_path("m/a/b")
    legacy.mkdir(parents=True)
    (legacy / "state.db").write_text("owned by m/a/b", encoding="utf-8")
    # the OTHER id that sanitizes alike asks first: it must not take the dir over
    pv.plugin_data_dir("m/a-b")
    assert not (legacy / pv._ID_MARKER).exists()
    assert pv.plugin_data_dir("m/a/b") == legacy
    assert (legacy / "state.db").read_text(encoding="utf-8") == "owned by m/a/b"


def test_the_disambiguated_data_dir_carries_its_own_marker(plugin_env):
    from ziro.plugins import vars as pv

    first = pv.plugin_data_dir("m/a/b")
    second = pv.plugin_data_dir("m/a-b")
    assert first != second
    assert (second / pv._ID_MARKER).read_text(encoding="utf-8") == "m/a-b"
    # a third id that sanitizes to the second dir's exact name does not land on it
    third = pv.plugin_data_dir(second.name)
    assert third not in (first, second)
    assert pv.plugin_data_dir("m/a-b") == second
