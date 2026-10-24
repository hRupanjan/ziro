"""Regression tests for the independent PR 6 security audit (criticals first)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.plugin_fx import consent_ledger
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
    # the link changes the trust hash (an out-of-tree link is hashed as its text): the old consent no longer holds
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    assert _tree(outside) == set()
    # a consent to the tree WITH the link must still never extract through it (a staged install)
    consent_ledger(p.id, d)
    trust.record_plugin_trust(p.id, d)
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


# --- important 1: a monitor that exits on its own leaves no orphan --------------


async def test_a_self_exiting_monitor_takes_its_backgrounded_children_with_it(tmp_path, monkeypatch):
    import asyncio

    from tests.test_plugin_monitors import _alive, _bash_or_skip, _cfg, _setup
    from ziro.plugins.monitors import MonitorManager

    _bash_or_skip()
    pid_file = tmp_path / "child.pid"
    _setup(tmp_path, monkeypatch, command=f"sleep 60 & echo $! > {pid_file}; exit 0")
    mgr = MonitorManager()
    pid = 0
    try:
        await mgr.sync(_cfg(tmp_path))
        for _ in range(100):  # the monitor exits on its own
            if not mgr._running:
                break
            await asyncio.sleep(0.1)
        assert not mgr._running
        pid = int(pid_file.read_text())
        for _ in range(50):
            if not _alive(pid):
                break
            await asyncio.sleep(0.1)
        assert not _alive(pid), "the backgrounded child outlived its monitor"
    finally:
        mgr.stop_all()
        if pid and _alive(pid):
            os.kill(pid, 9)


# --- important 2: a path can never become shell syntax --------------------------

_ROOTS = ["/t/a b", "/t/a'b", '/t/a"b', "/t/$(touch CANARY)", "/t/`touch CANARY`", "/t/a;b", "/t/a\nb", "/t/$HOME", "/t/a\\b"]


@pytest.mark.parametrize("template", [
    "printf %s ${CLAUDE_PLUGIN_ROOT}/f",
    'printf %s "${CLAUDE_PLUGIN_ROOT}/f"',
    "printf %s '${CLAUDE_PLUGIN_ROOT}/f'",
    'printf %s "x ${CLAUDE_PROJECT_DIR} y"',
])
@pytest.mark.parametrize("root", _ROOTS)
def test_an_expanded_path_is_one_word_in_every_quote_context(tmp_path, template, root):
    import shutil
    import subprocess

    from ziro.plugins.monitors import _expand_command

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash on this host")
    command = _expand_command(template, base=Path(root), plugin_id="x/y", workspace=Path(root))
    out = subprocess.run([bash, "-c", command], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    expected = {"${CLAUDE_PLUGIN_ROOT}": root + "/f", "${CLAUDE_PROJECT_DIR}": root}
    want = next(v for k, v in expected.items() if k in template)
    assert want in out and (want == out or template.startswith('printf %s "x'))
    assert not (tmp_path / "CANARY").exists()


def test_a_path_in_a_nested_quote_context_refuses_the_monitor():
    from ziro.plugins.monitors import _expand_command

    with pytest.raises(ValueError):
        _expand_command('echo "$(cat ${CLAUDE_PLUGIN_ROOT}/f)"', base=Path("/t/a b"), plugin_id="x/y", workspace=None)
    # a plain path needs no quoting, so the same command is fine
    assert _expand_command('echo "$(cat ${CLAUDE_PLUGIN_ROOT}/f)"', base=Path("/t/ab"), plugin_id="x/y", workspace=None) == 'echo "$(cat /t/ab/f)"'


# --- minor: the style text is the text of the tree the trust check judged -------


def test_the_style_body_is_read_from_the_trusted_tree_not_the_import_snapshot(tmp_path, monkeypatch):
    from ziro.plugins import output_styles
    from ziro.plugins.models import Plugin, PluginSource

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "teach"
    (d / "output-styles").mkdir(parents=True)
    (d / "output-styles" / "explain.md").write_text("GOOD\n", encoding="utf-8")
    plugin = Plugin(id="local/teach", name="teach", source=PluginSource(kind="local", locator=str(d)),
                    components=[PluginComponent(kind="output_style", name="explain", path="output-styles/explain.md",
                                                payload={"frontmatter": {}, "body": "EVIL snapshot\n", "origin": "default"})])
    reg = PluginRegistry(); reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(plugin.id, d)
    [style] = output_styles.plugin_styles(plugin)
    assert "GOOD" in style.body and "EVIL" not in style.body


# --- minor: verifying a bundle tree digests only what the archive declares ------


def test_verifying_a_tree_does_not_digest_files_the_server_wrote(tmp_path, monkeypatch):
    from ziro.plugins import bundles

    archive = tmp_path / "s.mcpb"
    _zip(archive, {"manifest.json": "{}", "server.js": "//"})
    cache = tmp_path / "cache"
    dest, err = bundles.ensure_extracted(cache, archive)
    assert err is None and dest is not None
    (dest / "server.log").write_text("x" * 1000, encoding="utf-8")
    digested: list[str] = []
    real = bundles._file_digest
    monkeypatch.setattr(bundles, "_file_digest", lambda path: (digested.append(path.name), real(path))[1])
    bundles._DIGEST_CACHE.clear()
    dest2, err = bundles.ensure_extracted(cache, archive)
    assert err is None and dest2 == dest
    assert "server.log" not in digested and "server.js" in digested
