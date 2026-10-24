"""Validator messages, bundle components and the one reserved-name rule (review pr7-t1-3a, batch 1b)."""

import json
import os
import threading
import time
from pathlib import Path

import pytest

from ziro.plugins.validate import (
    POLICY_UNAVAILABLE,
    ValidationReport,
    check_name,
    classify_import_note,
    has_unquoted_plugin_root,
    validate_plugin_dir,
)

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}
ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _plugin(tmp_path: Path, manifest: dict | str | None = None, *, name: str = "plugin") -> Path:
    d = tmp_path / name
    (d / ".claude-plugin").mkdir(parents=True)
    body = manifest if isinstance(manifest, str) else json.dumps(manifest or GOOD)
    (d / ".claude-plugin" / "plugin.json").write_text(body, encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


# --- bundle components that are not a ready local archive are not errors -----------------------

@pytest.mark.parametrize("ref", ["https://example.com/x.mcpb", "./missing.mcpb", "https://u:pw@h.example/x.mcpb"])
def test_a_bundle_that_is_not_a_ready_local_archive_is_not_an_error(tmp_path, ref):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "mcpServers": [ref]}))
    assert r.result() != "failed", r.errors
    assert not any("neither" in m for m in r.errors)
    assert not any("pw" in m for m in r.errors + r.warnings + r.notes)  # the credential is never shown


# --- one reserved-name rule, shared with the installer -----------------------------------------

NAMES = ["claudeofficial", "unofficial-claude", "claude_official", "claude-code", "claude_code", "anthropic-tools",
         "official-claude-tools", "my-plugin", "Claude Code", "acme", "claudette", "x-anthropic-y"]


@pytest.mark.parametrize("name", NAMES)
def test_validator_and_installer_agree_on_reserved_names(name):
    from ziro.plugins.marketplace import _vendor_plugin_name_reserved

    refused = any(f.level == "error" and "reserved" in f.message for f in check_name(name))
    assert refused == _vendor_plugin_name_reserved(name)


@pytest.mark.parametrize("name", ["claudeofficial", "unofficial-claude", "claude_official"])
def test_names_the_installer_refuses_are_errors_in_the_validator(name):
    assert any(f.level == "error" and "reserved" in f.message for f in check_name(name))


def test_a_fail_closed_policy_is_one_error_not_a_reserved_name(monkeypatch):
    from ziro.plugins import validate, vendor_policy

    closed = vendor_policy.VendorPolicy.fail_closed()
    monkeypatch.setattr(validate, "load_vendor_policy", lambda: closed)
    monkeypatch.setattr(vendor_policy, "load_vendor_policy", lambda: closed)
    out = check_name("my-plugin")
    assert [(f.level, f.message) for f in out] == [("error", POLICY_UNAVAILABLE)]


def test_a_broken_manifest_does_not_get_a_reserved_name_error_for_its_directory(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, "{not json", name="claude-tools"))
    assert not any("reserved" in m for m in r.errors), r.errors
    assert r.errors  # the manifest error itself


# --- messages are sanitised at the source ------------------------------------------------------

def test_messages_are_printable_ascii_and_bounded():
    r = ValidationReport(kind="plugin", path=Path("."))
    r.add("error", "a\x1b[2J\nerror: forged‮ b\ud800" + "z" * 1000)
    (msg,) = r.errors
    assert msg.isascii() and msg.isprintable() and "\x1b" not in msg and "\n" not in msg and len(msg) <= 400
    msg.encode("utf-8")


def test_a_hook_command_with_escapes_does_not_reach_the_report_raw(tmp_path):
    d = _plugin(tmp_path)
    (d / "hooks").mkdir()
    cmd = f"‮ {ROOT}\n\x1b[31m"
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": cmd}]}]}}), encoding="utf-8")
    r = validate_plugin_dir(d)
    (w,) = [m for m in r.warnings if "unquoted" in m]
    assert w.isascii() and "\x1b" not in w and "\n" not in w


def test_an_unencodable_name_is_a_message_that_encodes(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, '{"name": "a\\ud800b"}'))
    for m in r.errors + r.warnings + r.notes:
        m.encode("utf-8")


def test_a_url_without_a_scheme_never_shows_its_credential(tmp_path):
    d = _plugin(tmp_path)
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"x": {"url": "user:tok3n@host.example/mcp"}}}), encoding="utf-8")
    r = validate_plugin_dir(d)
    assert any("not an absolute URL" in m for m in r.errors)
    assert not any("tok3n" in m for m in r.errors)


def test_bad_char_class_is_written_with_escapes_and_still_matches():
    src = Path(__import__("ziro.plugins.validate", fromlist=["x"]).__file__).read_bytes()
    src.decode("ascii")  # no literal bidi characters in the source
    assert any(f.level == "error" and "bidi" in f.message for f in check_name("a‮b"))
    assert any(f.level == "error" and "bidi" in f.message for f in check_name("a‎b"))


# --- classification is anchored ----------------------------------------------------------------

@pytest.mark.parametrize("note,want", [
    ('skill "path not found: x" is odd', "note"),
    ("Bundled MCP server a path not found: b is not a valid URL", "warning"),
    ("skills path not found: ./x", "error"),
    ("commands path escapes plugin directory: ../x", "error"),
    ('agents path must start with "./": x', "error"),
    ("Plugin p has conflicting manifests", "error"),
    ("homepage is not a valid URL", "error"),
    ('command "a" is shadowed by a skill of the same name', "warning"),
    ("Bundled MCP server ./x.mcpb not found", "warning"),
    ("Bundled MCP server https://h/x.mcpb is not downloaded; reinstall the plugin to fetch it", "note"),
])
def test_classify_import_note_is_anchored(note, want):
    assert classify_import_note(note, from_manifest=False) == want


# --- the scanner's blind spots are pinned ------------------------------------------------------

@pytest.mark.parametrize("cmd,want", [
    (f'echo "$(cat {ROOT}/x)"', False),       # inside a substitution within quotes: counted as quoted
    (f'echo "`cat {ROOT}/x`"', False),
    (f"# {ROOT}/x", True),                     # a comment: counted as unquoted
    (f"cat <<EOF\n{ROOT}/x\nEOF", True),
    ("echo $CLAUDE_PLUGIN_ROOT/x", False),    # without braces: never looked at
])
def test_scanner_blind_spots_are_pinned(cmd, want):
    assert has_unquoted_plugin_root(cmd) is want


# --- hostile plugin paths and a broken userConfig ---------------------------------------------

def test_a_nul_byte_path_is_a_finding():
    from ziro.plugins.validate import validate_path

    (r,) = validate_path(Path("a\x00b"))
    assert r.errors


def test_a_fifo_as_the_plugin_dir_does_not_hang(tmp_path):
    fifo = tmp_path / "f"
    os.mkfifo(fifo)
    out: list[object] = []
    t = threading.Thread(target=lambda: out.append(validate_plugin_dir(fifo)), daemon=True)
    t.start()
    t.join(10)
    assert out


def test_many_mcp_servers_are_capped_and_fast(tmp_path):
    d = _plugin(tmp_path)
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {f"s{i}": {} for i in range(30000)}}), encoding="utf-8")
    start = time.monotonic()
    r = validate_plugin_dir(d)
    assert time.monotonic() - start < 20
    assert any("more than 5000" in m for m in r.warnings + r.notes + r.errors)


def test_a_broken_user_config_does_not_add_undeclared_reference_errors(tmp_path):
    d = _plugin(tmp_path, {**GOOD, "userConfig": "nope"})
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"x": {"command": "node", "args": ["${user_config.key}"]}}}),
                                 encoding="utf-8")
    r = validate_plugin_dir(d)
    assert r.errors and not any("undeclared" in m for m in r.errors)
