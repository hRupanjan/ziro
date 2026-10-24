import json
import os
import sys
import types
import zipfile
from pathlib import Path

import pytest

import ziro.plugins.discovery as disc
import ziro_cli.commands.builtins as b
from ziro.core import trust
from ziro.hooks import cc as hooks_cc
from ziro.plugins.inline import ENV_VAR, inline_id
from ziro_cli import main as M


class _Console:
    def __init__(self):
        self.lines: list[str] = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def _plugin(root: Path, name: str = "foo") -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx"}}}), encoding="utf-8")
    return d


def test_parser_repeatable():
    assert M._build_parser().parse_args(["--plugin-dir", "x", "--plugin-dir", "y.zip"]).plugin_dir == ["x", "y.zip"]
    assert M._build_parser().parse_args([]).plugin_dir is None


def test_apply_plugin_dirs(tmp_path):
    a, b2 = _plugin(tmp_path, "a"), _plugin(tmp_path, "b")
    env = {"ZIRO_PLUGIN_DIRS": "/pre/existing"}
    assert M._apply_plugin_dirs([str(a), str(b2), str(a)], env) is None
    assert env["ZIRO_PLUGIN_DIRS"] == os.pathsep.join([str(a.resolve()), str(b2.resolve()), "/pre/existing"])
    env2: dict[str, str] = {}
    assert M._apply_plugin_dirs(None, env2) is None and env2 == {}
    assert M._apply_plugin_dirs([str(tmp_path / "nope")], env2) == f"error: --plugin-dir {tmp_path / 'nope'} does not exist"
    assert env2 == {}


def test_a_relative_flag_path_is_written_absolute(tmp_path, monkeypatch):
    """The flag may be relative (the user typed it); the env value never is, so a later chdir
    or a child process cannot re-read it against another directory."""
    d = _plugin(tmp_path)
    monkeypatch.chdir(tmp_path)
    env: dict[str, str] = {}
    assert M._apply_plugin_dirs(["foo", "./foo"], env) is None
    parts = env["ZIRO_PLUGIN_DIRS"].split(os.pathsep)
    assert parts == [str(d.resolve())] and all(os.path.isabs(p) for p in parts)
    monkeypatch.chdir("/")
    from ziro.plugins.inline import plugin_dirs_from_env

    assert plugin_dirs_from_env(env) == [d.resolve()]


def test_a_tilde_flag_path_is_expanded_before_the_env_is_written(tmp_path, monkeypatch):
    d = _plugin(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    env: dict[str, str] = {}
    assert M._apply_plugin_dirs(["~/foo"], env) is None
    assert env["ZIRO_PLUGIN_DIRS"] == str(d.resolve())


def test_a_missing_path_leaves_the_env_untouched_even_after_a_good_one(tmp_path):
    good = _plugin(tmp_path)
    env = {"ZIRO_PLUGIN_DIRS": "/pre"}
    err = M._apply_plugin_dirs([str(good), str(tmp_path / "nope")], env)
    assert err is not None and err.endswith("does not exist")
    assert env == {"ZIRO_PLUGIN_DIRS": "/pre"}


def test_a_zip_flag_value_is_accepted_and_stays_a_zip_path(tmp_path):
    z = tmp_path / "zp.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("zp/.claude-plugin/plugin.json", json.dumps({"name": "zp"}))
    env: dict[str, str] = {}
    assert M._apply_plugin_dirs([str(z)], env) is None
    assert env["ZIRO_PLUGIN_DIRS"] == str(z.resolve())


def test_main_missing_dir_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ziro", "--plugin-dir", str(tmp_path / "nope"), "-p", "hi"])
    with pytest.raises(SystemExit) as e:
        M.main()
    assert e.value.code == 2 and "does not exist" in capsys.readouterr().err


def test_main_sets_env_before_headless_branch(tmp_path, monkeypatch):
    # -p, the TUI and the REPL all run after this point; the -p branch exits early here
    # (no user configured in the tmp ZIRO_HOME), after the env was already applied.
    d = _plugin(tmp_path)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", "")
    monkeypatch.setattr(sys, "argv", ["ziro", "--plugin-dir", str(d), "-p", "hi"])
    with pytest.raises(SystemExit) as e:
        M.main()
    assert e.value.code == 1
    assert os.environ["ZIRO_PLUGIN_DIRS"] == str(d.resolve())


def test_pr2_trust_command_trusts_an_inline_plugin(tmp_path, monkeypatch):
    """D65: no PR 7 trust command; PR 2's /plugins trust <id> covers inline/<name>
    (two commands: the first only shows the grants, the repeat records)."""
    d = _plugin(tmp_path)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", "")
    assert M._apply_plugin_dirs([str(d)]) is None
    disc.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={},
                         inline_dirs=[d])
    session = types.SimpleNamespace(thread_id="t", pending_coro=None, pending_plugin_install=None,
                                    pending_plugin_trust=None)
    con = _Console()
    b._plugins(session, f"trust {inline_id('foo', d.resolve())}", con)
    assert not trust.is_plugin_trusted(inline_id("foo", d.resolve()), d.resolve())
    b._plugins(session, f"trust {inline_id('foo', d.resolve())}", con)
    assert trust.is_plugin_trusted(inline_id("foo", d.resolve()), d.resolve())
    assert any("trusted" in line for line in con.lines)
    session.pending_coro.close()  # the queued hot-load is not awaited here


def test_the_flag_alone_grants_no_trust_and_headless_loads_only_safe_components(tmp_path, monkeypatch):
    d = _plugin(tmp_path)
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", "")
    assert M._apply_plugin_dirs([str(d)]) is None
    reg = disc.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={},
                         inline_dirs=[d])
    assert [p.id for p in reg.plugins()] == [inline_id("foo", d.resolve())]
    assert not trust.is_plugin_trusted(inline_id("foo", d.resolve()), d.resolve())
    assert not trust.plugin_dangerous_allowed(inline_id("foo", d.resolve()), d.resolve())
    assert disc.enabled_plugin_mcp_servers(active_ids={inline_id("foo", d.resolve())}) == {}
    assert disc.enabled_plugin_mcp_servers(headless=True, active_ids={inline_id("foo", d.resolve())}) == {}
    # the safe component (a skill) is still discovered
    assert any(c.kind == "skill" for c in reg.plugins()[0].components)
    # the content-hash trust applies afterwards
    trust.record_plugin_trust(inline_id("foo", d.resolve()), d.resolve())
    assert len(disc.enabled_plugin_mcp_servers(active_ids={inline_id("foo", d.resolve())})) == 1
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "other"}}}), encoding="utf-8")
    assert disc.enabled_plugin_mcp_servers(active_ids={inline_id("foo", d.resolve())}) == {}


def test_the_plugin_dir_list_does_not_reach_plugin_hooks(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "/some/where")
    assert ENV_VAR not in hooks_cc.allowed_env()


def test_the_plugin_dir_list_does_not_reach_mcp_children(monkeypatch):
    from ziro.tools import mcp_client

    monkeypatch.setenv(ENV_VAR, "/some/where")
    assert ENV_VAR not in mcp_client._child_env({})
    assert ENV_VAR not in mcp_client._helper_env({})
    assert mcp_client._child_env({"env": {"A": "1"}})["A"] == "1"
