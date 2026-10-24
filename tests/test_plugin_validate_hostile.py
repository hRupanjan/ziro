"""The validator is read-only and survives hostile trees (review pr7-t1-3a, batch 1)."""

import json
import os
import threading
import time
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from ziro.plugins.validate import MAX_FINDINGS_PER_LEVEL, ValidationReport, read_json_capped, validate_plugin_dir

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}
ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _plugin(tmp_path: Path, manifest: dict | None = None) -> Path:
    d = tmp_path / "plugin"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest or GOOD), encoding="utf-8")
    return d


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def _mcpb(path: Path, name: str = "srv") -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "name": name,
            "server": {"type": "node", "entry_point": "i.js", "mcp_config": {
                "command": "node", "args": ["${__dirname}/i.js", "${CLAUDE_PLUGIN_DATA}"]}},
        }))
        zf.writestr("i.js", "throw new Error('must never run')")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(h))
    return h


@pytest.mark.parametrize("plugin_name", ["p", "../../escape", "a/b", "x" * 300])
def test_validating_a_bundle_plugin_writes_nothing(tmp_path, home, monkeypatch, plugin_name):
    from ziro.plugins import bundles

    d = _plugin(tmp_path, {**GOOD, "name": plugin_name, "mcpServers": ["./srv.mcpb"]})
    _mcpb(d / "srv.mcpb")
    reached: list[str] = []
    real = bundles.bundle_server_config
    monkeypatch.setattr(bundles, "bundle_server_config", lambda *a, **k: (reached.append("x"), real(*a, **k))[1])
    before = _snapshot(home)
    r = validate_plugin_dir(d)
    assert reached, "the bundle code was never reached"
    assert not any("Import failed" in e for e in r.errors)
    assert _snapshot(home) == before == {}


def test_validating_a_bundle_plugin_does_not_hash_the_tree(tmp_path, home, monkeypatch):
    from ziro.core import trust

    d = _plugin(tmp_path, {**GOOD, "mcpServers": ["./srv.mcpb"]})
    _mcpb(d / "srv.mcpb")
    calls: list[Path] = []
    real = trust.plugin_content_hash
    monkeypatch.setattr(trust, "plugin_content_hash", lambda p: (calls.append(p), real(p))[1])
    validate_plugin_dir(d)
    assert calls == []


def _big(path: Path, size: int = 200 * 1024 * 1024) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(size)  # sparse: costs no disk


@pytest.mark.parametrize("rel", [
    "hooks/hooks.json", ".mcp.json", "skills/s/SKILL.md", "commands/c.md", "agents/a.md", "settings.json",
    ".claude-plugin/plugin.json",
])
def test_an_oversized_file_is_reported_and_never_held_in_memory(tmp_path, home, rel):
    d = _plugin(tmp_path)
    _big(d / rel)
    tracemalloc.start()
    try:
        r = validate_plugin_dir(d)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 40 * 1024 * 1024
    assert any("larger than" in e and Path(rel).name in e for e in r.errors), r.errors
    assert not any("Import failed" in e for e in r.errors)


@pytest.mark.parametrize("rel", ["hooks/hooks.json", ".mcp.json", "skills/s/SKILL.md", "commands/c.md",
                                 "settings.json", ".claude-plugin/plugin.json"])
def test_a_fifo_in_place_of_a_component_file_does_not_hang(tmp_path, home, rel):
    d = _plugin(tmp_path)
    (d / rel).parent.mkdir(parents=True, exist_ok=True)
    if (d / rel).exists():
        (d / rel).unlink()
    os.mkfifo(d / rel)
    out: list[object] = []
    t = threading.Thread(target=lambda: out.append(validate_plugin_dir(d)), daemon=True)
    t.start()
    t.join(15)
    assert out, "validate_plugin_dir hung on a FIFO"


def test_read_json_capped_never_hangs_on_a_fifo(tmp_path):
    fifo = tmp_path / "x.json"
    os.mkfifo(fifo)
    out: list[object] = []
    t = threading.Thread(target=lambda: out.append(read_json_capped(fifo)), daemon=True)
    t.start()
    t.join(5)
    assert out and out[0][0] is None and "not a regular file" in str(out[0][1])


def test_report_add_is_not_quadratic():
    r = ValidationReport(kind="plugin", path=Path("."))
    start = time.monotonic()
    for i in range(30000):
        r.add(("error", "warning", "note")[i % 3], f"message {i}")
    assert time.monotonic() - start < 1.5
    assert len(r.errors) == MAX_FINDINGS_PER_LEVEL + 1  # the cap note is one more finding


def test_a_directory_of_thousands_of_commands_is_capped(tmp_path, home):
    d = _plugin(tmp_path)
    (d / "commands").mkdir()
    for i in range(5100):
        (d / "commands" / f"c{i}.md").write_text("x", encoding="utf-8")
    start = time.monotonic()
    r = validate_plugin_dir(d)
    assert time.monotonic() - start < 30
    assert any("more than 5000" in m for m in r.warnings), (r.warnings, r.notes)


def test_odd_frontmatter_does_not_abort_the_other_findings(tmp_path, home):
    d = _plugin(tmp_path)
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\nwhen: 2001-13-45\n---\nbody", encoding="utf-8")
    (d / "skills" / "t").mkdir()
    (d / "skills" / "t" / "SKILL.md").write_text("---\nx: " + "[" * 30000 + "]" * 30000 + "\n---\nbody", encoding="utf-8")
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": f"bun {ROOT}/x.ts"}]}]}}), encoding="utf-8")
    r = validate_plugin_dir(d)
    assert not any("Import failed" in e for e in r.errors), r.errors
    assert any("unquoted" in w for w in r.warnings)


def _remove_deep(top):
    """Remove a tree thousands of levels deep without recursing. ``rm -rf`` is no help on Windows, and
    there the extended-length prefix lifts the 260-character limit."""
    prefix = "\\\\?\\" if os.name == "nt" else ""
    path = prefix + str(top)
    chain = [path]
    while True:
        with os.scandir(chain[-1]) as it:
            kids = [e.path for e in it if e.is_dir(follow_symlinks=False)]
        if not kids:
            break
        chain.append(kids[0])
    for p in reversed(chain):
        os.rmdir(p)


def test_a_very_deep_directory_does_not_abort_the_analysis(tmp_path, home):
    d = _plugin(tmp_path)
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": f"bun {ROOT}/x.ts"}]}]}}), encoding="utf-8")
    deep = d / "commands"
    deep.mkdir()
    cwd = os.getcwd()
    try:
        os.chdir(d / "commands" if deep.is_dir() else d)
        for _ in range(1500):  # iterative: os.makedirs itself recurses
            os.mkdir("a")
            os.chdir("a")
    finally:
        os.chdir(cwd)
    r = validate_plugin_dir(d)
    assert not any("Import failed" in e for e in r.errors), r.errors
    assert any("unquoted" in w for w in r.warnings)
    assert deep.is_dir()
    _remove_deep(deep)  # shutil.rmtree recurses; pytest's own cleanup would fail on it
