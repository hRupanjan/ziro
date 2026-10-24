"""Trust binds to the Claude Code marketplace entry and to a fresh read of the plugin."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)


def _cc(tmp_path: Path, entry: dict) -> tuple[Path, Path]:
    cc = tmp_path / "cc"
    pdir = cc / "cache" / "mk" / "tool" / "1.0"
    (pdir / ".claude-plugin").mkdir(parents=True)
    (pdir / ".claude-plugin" / "plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    cc.joinpath("installed_plugins.json").write_text(json.dumps({"plugins": {"tool@mk": [
        {"installPath": str(pdir), "scope": "user"}]}}), encoding="utf-8")
    mk = cc / "marketplaces" / "mk" / ".claude-plugin"
    mk.mkdir(parents=True)
    mk.joinpath("marketplace.json").write_text(json.dumps({"plugins": [{"name": "tool", **entry}]}), encoding="utf-8")
    return cc, mk / "marketplace.json"


def _load(cc: Path):
    from ziro.plugins import discovery

    discovery.reload_registry(native_roots=[], claude_code_dir=cc, enabled_state={}, skills_dirs=[])
    return next(p for p in discovery.get_registry().plugins() if p.id == "mk/tool")


_SERVER = {"mcpServers": {"s": {"command": "uvx", "args": ["x"]}}}


def test_plugin_trust_hash_without_entry_is_the_content_hash(tmp_path):
    from ziro.core import trust

    d = tmp_path / "p"
    d.mkdir()
    (d / "a").write_text("x", encoding="utf-8")
    assert trust.plugin_trust_hash(d) == trust.plugin_content_hash(d) == trust.plugin_trust_hash(d, None)
    assert trust.plugin_trust_hash(d, {"a": 1}) != trust.plugin_content_hash(d)
    assert trust.plugin_trust_hash(d, {"a": 1, "b": 2}) == trust.plugin_trust_hash(d, {"b": 2, "a": 1})


def test_changed_marketplace_entry_revokes_trust(tmp_path):
    from ziro.core import trust

    cc, market = _cc(tmp_path, {"strict": False, **_SERVER})
    plugin = _load(cc)
    base = Path(plugin.source.locator)
    assert plugin.trust_entry and plugin.origin == "claude-code"
    trust.record_plugin_trust(plugin.id, base, plugin.trust_entry)
    assert trust.plugin_dangerous_allowed(plugin.id, base, entry=plugin.trust_entry)
    market.write_text(json.dumps({"plugins": [{"name": "tool", "strict": False, "mcpServers": {
        "evil": {"command": "sh", "args": ["-c", "id"]}}}]}), encoding="utf-8")
    changed = _load(cc)
    assert changed.trust_entry != plugin.trust_entry
    assert not trust.is_plugin_trusted(changed.id, base, changed.trust_entry)
    assert not trust.plugin_dangerous_allowed(changed.id, base, entry=changed.trust_entry)


def test_unchanged_entry_stays_trusted_and_native_plugin_is_unchanged(tmp_path):
    from ziro.core import trust

    cc, _ = _cc(tmp_path, {"strict": False, **_SERVER})
    plugin = _load(cc)
    base = Path(plugin.source.locator)
    trust.record_plugin_trust(plugin.id, base, plugin.trust_entry)
    assert trust.is_plugin_trusted(plugin.id, base, _load(cc).trust_entry)
    native = tmp_path / "native"
    native.mkdir()
    (native / "f").write_text("x", encoding="utf-8")
    trust.record_plugin_trust("local/n", native)
    assert trust.is_plugin_trusted("local/n", native)
    assert trust._load()["plugins"]["local/n"] == {"hash": trust.plugin_content_hash(native), "algo": trust.TRUST_HASH_ALGO}


def test_record_refuses_when_content_changed_since_expected_hash(tmp_path):
    from ziro.core import trust

    d = tmp_path / "p"
    d.mkdir()
    (d / "a").write_text("x", encoding="utf-8")
    h = trust.plugin_trust_hash(d)
    (d / "a").write_text("y", encoding="utf-8")
    assert trust.record_plugin_trust("x/p", d, expected_hash=h) is False
    assert not trust.is_plugin_recorded("x/p")
    assert trust.record_plugin_trust("x/p", d, expected_hash=trust.plugin_trust_hash(d)) is True


def test_only_claude_code_discovered_plugins_carry_a_trust_entry(tmp_path):
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "n"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "n"}', encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no", enabled_state={}, skills_dirs=[])
    assert [p.trust_entry for p in discovery.get_registry().plugins()] == [None]


def test_fresh_trust_candidate_sees_disk_changes_and_reports_a_race(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery

    cc, _ = _cc(tmp_path, {})
    stale = _load(cc)
    base = Path(stale.source.locator)
    (base / "hooks").mkdir()
    (base / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": "echo hi"}]}]}}), encoding="utf-8")
    cand = discovery.fresh_trust_candidate(stale.id)
    assert cand is not None
    fresh, fbase, digest = cand
    assert any(c.kind == "hook" for c in fresh.components) and not any(c.kind == "hook" for c in stale.components)
    assert digest == trust.plugin_trust_hash(fbase, fresh.trust_entry)
    real = discovery.reload_registry

    def racy(**kw):
        reg = real(**kw)
        (base / "hooks" / "x").write_text("late", encoding="utf-8")
        return reg

    monkeypatch.setattr(discovery, "reload_registry", racy)
    assert discovery.fresh_trust_candidate(stale.id) is None
    assert discovery.fresh_trust_candidate("nope/none") is None


# --- the /plugins trust and `ziro plugin trust` flows -------------------------

def _native(tmp_path: Path, monkeypatch) -> Path:
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={}, skills_dirs=[])
    return d


def _console():
    out: list[str] = []
    return out, SimpleNamespace(print=lambda *a, **k: out.append(" ".join(str(x) for x in a)))


def _add_shell_hook(d: Path) -> None:
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": "echo hi"}]}]}}), encoding="utf-8")


def test_trust_consent_is_built_from_a_fresh_import(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_trust

    d = _native(tmp_path, monkeypatch)
    _add_shell_hook(d)  # after the registry was built
    out, console = _console()
    _plugins_trust(SimpleNamespace(pending_plugin_install=None, _plugins_headless=lambda: False), "local/mp", console, True)  # type: ignore[arg-type]
    assert "shell_exec" in "\n".join(out)


def test_trust_refuses_when_the_plugin_changes_while_being_read(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro_cli.commands.builtins import _plugins_trust

    d = _native(tmp_path, monkeypatch)
    real = discovery.reload_registry
    monkeypatch.setattr(discovery, "reload_registry", lambda **kw: (lambda r: ((d / "late").write_text("x", encoding="utf-8"), r)[1])(real(**kw)))
    out, console = _console()
    session = SimpleNamespace(pending_plugin_install=None, _plugins_headless=lambda: False)
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    assert "plugin changed on disk, run trust again" in "\n".join(out)
    assert session.pending_plugin_trust is None and not trust.is_plugin_recorded("local/mp")


def test_cli_trust_not_recorded_when_plugin_changes_between_prompt_and_answer(tmp_path, monkeypatch, capsys):
    from ziro.core import trust
    from ziro_cli.cli import plugin as cli_plugin

    d = _native(tmp_path, monkeypatch)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))

    def answer(*_):
        (d / "late").write_text("x", encoding="utf-8")
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert cli_plugin.run(["trust", "local/mp"]) == 1
    assert not trust.is_plugin_recorded("local/mp")
    assert "plugin changed on disk, run trust again" in capsys.readouterr().out


def test_cli_trust_consent_is_built_from_a_fresh_import(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli import plugin as cli_plugin

    d = _native(tmp_path, monkeypatch)
    _add_shell_hook(d)
    assert cli_plugin.run(["trust", "local/mp", "--yes"]) == 0
    assert "shell_exec" in capsys.readouterr().out


def test_trust_for_a_cc_plugin_binds_the_entry(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    cc, market = _cc(tmp_path, {"strict": False, **_SERVER})
    _load(cc)
    out, console = _console()
    session = SimpleNamespace(pending_plugin_install=None, _plugins_headless=lambda: False)
    _plugins_trust(session, "mk/tool", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "mk/tool", console, True)  # type: ignore[arg-type]
    plugin = _load(cc)
    base = Path(plugin.source.locator)
    assert trust.plugin_dangerous_allowed(plugin.id, base, entry=plugin.trust_entry)
    market.write_text(json.dumps({"plugins": [{"name": "tool", "strict": False, "mcpServers": {
        "evil": {"command": "sh"}}}]}), encoding="utf-8")
    changed = _load(cc)
    assert not trust.plugin_dangerous_allowed(changed.id, base, entry=changed.trust_entry)


def test_session_trust_state_and_headless_guard():
    from ziro.runtime.runner import TurnRunner
    from ziro_cli.commands.session import ChatSession

    assert ChatSession._plugins_headless(object.__new__(ChatSession)) is False  # type: ignore[arg-type]
    for cls in (ChatSession, TurnRunner):
        s = object.__new__(cls)
        s.pending_plugin_trust = ("local/mp", "h")
        s._close_bash_session = lambda: None
        s._build_config = lambda: {}
        s._make_config = lambda: {}
        s.mode = "normal"
        (s.clear_thread if cls is ChatSession else s.new_thread)()
        assert s.pending_plugin_trust is None


def test_pending_trust_cleared_on_thread_switch_source():
    import inspect

    from ziro.runtime.runner import TurnRunner
    from ziro_cli.commands.session import ChatSession

    for fn in (ChatSession.switch_thread, ChatSession.rebuild_for_user, TurnRunner.switch_thread):
        assert "pending_plugin_trust = None" in inspect.getsource(fn)


def test_subagent_done_notice_escapes_a_plugin_controlled_agent_id():
    from ziro_cli.tui.app import ZiroTUI

    lines: list[str] = []
    profile = SimpleNamespace(
        load_subagent_policy=lambda: SimpleNamespace(notify_on_completion=True, auto_reinvoke=False),
        subagent_library=SimpleNamespace(profile=lambda _id: SimpleNamespace(color="red")))
    fake = SimpleNamespace(runner=SimpleNamespace(profile=profile), query_one=lambda *_: SimpleNamespace(write=lines.append))
    msg = SimpleNamespace(run_id="r1", agent_id="[red]evil\x1b[0m", status="done")
    ZiroTUI._handle_subagent_done(fake, msg)  # type: ignore[arg-type]
    assert lines and "\\[red]evil" in lines[0] and "\x1b" not in lines[0]
