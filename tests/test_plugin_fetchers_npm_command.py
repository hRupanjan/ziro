"""PR 5 Task 5: the ``npm`` and ``command`` plugin sources and the entry ``headersHelper``.

Ask-first (D18): a command never runs without an explicit yes for that exact
text, never headless (no approval callback) and never under
``ZIRO_STRICT_SECURITY``. Everything here is offline: the ``npm`` binary is a
fake on ``PATH``, every command is a local script and the archive download is
a stub.
"""

import io
import json
import sys
import time
import zipfile

import pytest

from tests.plugin_fx import fake_bin, plugin_env, plugin_tree  # noqa: F401


def _npm_fake(argv_path: str, src: str, marker: str) -> str:
    """A fake ``npm pack``: it records its argv, leaves a marker and packs a tree."""
    return (
        "import json, os, pathlib, sys, tarfile\n"
        f"pathlib.Path({marker!r}).write_text('ran')\n"
        f"pathlib.Path({argv_path!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "dest = pathlib.Path(sys.argv[sys.argv.index('--pack-destination') + 1])\n"
        "out = dest / 'acme-p-1.0.0.tgz'\n"
        "with tarfile.open(out, 'w:gz') as t:\n"
        f"    t.add({src!r}, arcname='package')\n"
        "print(out.name)\n"
    )


def _make_plugin_cmd(out_name: str) -> tuple[str, ...]:
    code = ("import json,pathlib;p=pathlib.Path('" + out_name + "');(p/'.claude-plugin').mkdir(parents=True);"
            "(p/'.claude-plugin'/'plugin.json').write_text(json.dumps({'name':'c'}))")
    return (sys.executable, "-c", code)


def _archive_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("p/.claude-plugin/plugin.json", "{}")
    return buf.getvalue()


# --- the npm source ------------------------------------------------------------


def test_npm_pack_source(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import SourceSpec, fetch

    src = plugin_tree(plugin_env / "npmsrc", "p")
    argv_path = plugin_env / "argv.json"
    marker = plugin_env / "npm.ran"
    bindir = fake_bin(plugin_env / "bin", "npm", _npm_fake(str(argv_path), str(src), str(marker)))
    monkeypatch.setenv("PATH", str(bindir))
    spec = SourceSpec("npm", package="@acme/p", version="^1.0.0", registry="https://npm.example")
    assert fetch(spec, plugin_env / "d") == ""
    assert (plugin_env / "d" / ".claude-plugin" / "plugin.json").is_file()
    argv = json.loads(argv_path.read_text(encoding="utf-8"))
    assert argv[:2] == ["pack", "@acme/p@^1.0.0"] and argv[-2:] == ["--registry", "https://npm.example"]


def test_npm_pack_never_runs_a_lifecycle_script(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import SourceSpec, fetch

    src = plugin_tree(plugin_env / "npmsrc", "p")
    argv_path = plugin_env / "argv.json"
    bindir = fake_bin(plugin_env / "bin", "npm", _npm_fake(str(argv_path), str(src), str(plugin_env / "ran")))
    monkeypatch.setenv("PATH", str(bindir))
    fetch(SourceSpec("npm", package="p"), plugin_env / "d")
    argv = json.loads(argv_path.read_text(encoding="utf-8"))
    assert "--ignore-scripts" in argv


def test_npm_missing(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    (plugin_env / "empty").mkdir()
    monkeypatch.setenv("PATH", str(plugin_env / "empty"))
    with pytest.raises(FetchError, match="npm not found on PATH"):
        fetch(SourceSpec("npm", package="p"), plugin_env / "d")


@pytest.mark.parametrize("package", [
    "--registry=https://evil.example",       # an option, not a package
    "-x",
    "file:../elsewhere",                     # a local path spec
    "git+https://host/x.git",                # a git spec
    "https://evil.example/x.tgz",            # an url spec
    "p@1.0.0",                               # a spec inside a spec
    "@scope",                                # a scope without a name
    "with space",
])
def test_an_npm_package_that_is_not_a_package_name_is_refused(plugin_env, monkeypatch, package):
    from ziro.plugins import fetchers

    marker = plugin_env / "npm.ran"
    bindir = fake_bin(plugin_env / "bin", "npm", _npm_fake(str(plugin_env / "argv.json"), "/tmp/x", str(marker)))
    monkeypatch.setenv("PATH", str(bindir))
    with pytest.raises(fetchers.FetchError, match="npm package"):
        fetchers.fetch(fetchers.SourceSpec("npm", package=package), plugin_env / "d")
    assert not marker.exists()          # npm never ran
    assert not (plugin_env / "d").exists()


@pytest.mark.parametrize("version", ["1.0.0 --registry=https://evil.example", "1.0.0; rm -rf /", "-x"])
def test_an_npm_version_that_is_not_a_version_is_refused(plugin_env, monkeypatch, version):
    from ziro.plugins import fetchers

    marker = plugin_env / "npm.ran"
    bindir = fake_bin(plugin_env / "bin", "npm", _npm_fake(str(plugin_env / "argv.json"), "/tmp/x", str(marker)))
    monkeypatch.setenv("PATH", str(bindir))
    with pytest.raises(fetchers.FetchError, match="npm version"):
        fetchers.fetch(fetchers.SourceSpec("npm", package="p", version=version), plugin_env / "d")
    assert not marker.exists()


def test_an_npm_registry_that_is_not_https_is_refused(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    marker = plugin_env / "npm.ran"
    bindir = fake_bin(plugin_env / "bin", "npm", _npm_fake(str(plugin_env / "argv.json"), "/tmp/x", str(marker)))
    monkeypatch.setenv("PATH", str(bindir))
    with pytest.raises(fetchers.FetchError, match="https"):
        fetchers.fetch(fetchers.SourceSpec("npm", package="p", registry="http://npm.example"), plugin_env / "d")
    assert not marker.exists()


def test_a_failing_npm_pack_is_a_fetch_error(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    bindir = fake_bin(plugin_env / "bin", "npm", "import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)\n")
    monkeypatch.setenv("PATH", str(bindir))
    with pytest.raises(fetchers.FetchError, match="exit code 1"):
        fetchers.fetch(fetchers.SourceSpec("npm", package="p"), plugin_env / "d")
    assert not (plugin_env / "d").exists()


def test_an_npm_pack_without_a_tarball_is_a_fetch_error(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    bindir = fake_bin(plugin_env / "bin", "npm", "print('nothing')\n")
    monkeypatch.setenv("PATH", str(bindir))
    with pytest.raises(fetchers.FetchError, match="no tarball"):
        fetchers.fetch(fetchers.SourceSpec("npm", package="p"), plugin_env / "d")
    assert not (plugin_env / "d").exists()


# --- the command source (ask first) --------------------------------------------


def test_command_source_requires_exact_yes(plugin_env):
    from ziro.plugins.fetchers import COMMAND_REFUSED, FetchError, SourceSpec, approval_text, fetch

    spec = SourceSpec("command", command=_make_plugin_cmd("plug"))
    text = approval_text(spec)
    assert text is not None and "plugin.json" in text
    with pytest.raises(FetchError, match="refused"):
        fetch(spec, plugin_env / "d0", approve=None)
    with pytest.raises(FetchError, match="not approved"):
        fetch(spec, plugin_env / "d1", approve=lambda t: False)
    seen = []
    fetch(spec, plugin_env / "d2", approve=lambda t: (seen.append(t), True)[1])
    assert seen == [text] and (plugin_env / "d2" / ".claude-plugin" / "plugin.json").is_file()
    assert COMMAND_REFUSED.startswith("commands from plugin sources")


def test_command_source_refused_under_strict(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    with pytest.raises(FetchError, match="refused"):
        fetch(SourceSpec("command", command=_make_plugin_cmd("plug")), plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_a_command_is_refused_when_commands_may_not_run(plugin_env):
    """The auto-update path never runs a command (D60: no command during auto-update)."""
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    with pytest.raises(FetchError, match="refused"):
        fetch(SourceSpec("command", command=_make_plugin_cmd("plug")), plugin_env / "d",
              approve=lambda t: True, allow_commands=False)
    assert not (plugin_env / "d").exists()


def test_a_command_never_runs_without_the_approval(plugin_env):
    """A command source runs nothing when there is no approval callback."""
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch

    with pytest.raises(FetchError, match="refused"):
        fetch(SourceSpec("command", command=_make_plugin_cmd("plug")), plugin_env / "d")
    assert not (plugin_env / "d").exists()


def test_a_string_command_is_tokenized_into_an_argv_list(plugin_env):
    from ziro.plugins.fetchers import SourceSpec, approval_text, fetch

    script = plugin_env / "mk.py"
    script.write_text(
        "import json,pathlib\n"
        "p=pathlib.Path('plug');(p/'.claude-plugin').mkdir(parents=True)\n"
        "(p/'.claude-plugin'/'plugin.json').write_text(json.dumps({'name':'c'}))\n",
        encoding="utf-8",
    )
    text = f'"{sys.executable}" "{script}"'
    spec = SourceSpec("command", command=text)
    assert approval_text(spec) == text
    fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert (plugin_env / "d" / ".claude-plugin" / "plugin.json").is_file()


def test_a_command_never_runs_through_a_shell(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    seen: dict[str, object] = {}
    real = fetchers.subprocess.Popen

    def spy(*args, **kw):
        seen["argv"] = list(args[0]) if args else list(kw.get("args") or [])
        seen["shell"] = kw.get("shell", False)
        return real(*args, **kw)

    monkeypatch.setattr(fetchers.subprocess, "Popen", spy)
    fetchers.fetch(fetchers.SourceSpec("command", command=_make_plugin_cmd("plug")), plugin_env / "d",
                   approve=lambda t: True)
    assert seen["shell"] is False
    assert seen["argv"][:2] == [sys.executable, "-c"]


def test_a_command_runs_in_an_empty_staging_dir(plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch

    code = "import os,pathlib;pathlib.Path('cwd.txt').write_text(os.getcwd())"
    dest = plugin_env / "d"
    fetch(SourceSpec("command", command=(sys.executable, "-c", code)), dest, approve=lambda t: True)
    assert (dest / "cwd.txt").read_text(encoding="utf-8") == str(dest)


def test_a_command_failure_never_leaks_its_output(plugin_env):
    from ziro.plugins import fetchers

    spec = fetchers.SourceSpec(
        "command",
        command=(sys.executable, "-c", "import sys;print('s3cr3t'*1000);sys.stderr.write('s3cr3t');sys.exit(3)"),
    )
    with pytest.raises(fetchers.FetchError) as exc:
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert "s3cr3t" not in str(exc.value)
    assert "exit code 3" in str(exc.value)
    assert exc.value.__context__ is None
    assert not (plugin_env / "d").exists()


def test_a_command_that_writes_nothing_is_refused(plugin_env):
    from ziro.plugins import fetchers

    spec = fetchers.SourceSpec("command", command=(sys.executable, "-c", "pass"))
    with pytest.raises(fetchers.FetchError, match="command produced no files"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_a_command_inherits_only_the_allowlisted_environment(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import SourceSpec, fetch

    monkeypatch.setenv("OPENROUTER_API_KEY", "s3cr3t")
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    code = (
        "import os,pathlib;pathlib.Path('env.txt').write_text("
        "os.environ.get('OPENROUTER_API_KEY','none')+'|'+os.environ.get('ZIRO_LLM_PROVIDER','none'))"
    )
    dest = plugin_env / "d"
    fetch(SourceSpec("command", command=(sys.executable, "-c", code)), dest, approve=lambda t: True)
    assert (dest / "env.txt").read_text(encoding="utf-8") == "none|none"


def test_a_command_timeout_kills_the_process_group(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    monkeypatch.setattr(fetchers, "COMMAND_TIMEOUT_S", 1.0)
    marker = plugin_env / "late.txt"
    child = plugin_env / "child.py"
    child.write_text(
        "import pathlib,time\ntime.sleep(3)\npathlib.Path(%r).write_text('late')\n" % str(marker),
        encoding="utf-8",
    )
    code = "import subprocess,sys,time;subprocess.Popen([sys.executable,%r]);time.sleep(30)" % str(child)
    with pytest.raises(fetchers.FetchError, match="timed out"):
        fetchers.fetch(fetchers.SourceSpec("command", command=(sys.executable, "-c", code)),
                       plugin_env / "d", approve=lambda t: True)
    time.sleep(4)
    assert not marker.exists()          # the whole group was killed
    assert not (plugin_env / "d").exists()


def test_an_empty_command_is_refused(plugin_env):
    from ziro.plugins import fetchers

    with pytest.raises(fetchers.FetchError, match="empty command"):
        fetchers.fetch(fetchers.SourceSpec("command", command=""), plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_a_command_that_cannot_start_is_a_fetch_error(plugin_env):
    from ziro.plugins import fetchers

    spec = fetchers.SourceSpec("command", command=("ziro-no-such-command", "--x"))
    with pytest.raises(fetchers.FetchError, match="could not be started"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_a_command_that_is_too_long_to_show_is_refused(plugin_env):
    """The user has to see the whole command to say yes to it."""
    from ziro.plugins import fetchers

    spec = fetchers.SourceSpec("command", command="x" * (fetchers.MAX_COMMAND_CHARS + 1))
    with pytest.raises(fetchers.FetchError, match="too long"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_the_approval_text_can_be_rendered_without_control_characters(plugin_env):
    """A marketplace entry writes the command: it must not be able to repaint the prompt."""
    from ziro.plugins import fetchers

    spec = fetchers.SourceSpec("command", command="echo \x1b[31mred\x1b[0m")
    shown = fetchers.approval_display(spec)
    assert "\x1b" not in shown
    assert shown == fetchers.printable_ascii("echo \x1b[31mred\x1b[0m")
    assert fetchers.approval_display(fetchers.SourceSpec("git", url="u")) == ""


# --- the entry headers helper (ask first) -------------------------------------


def test_headers_helper_is_ask_first_and_merges(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    script = plugin_env / "helper.py"
    script.write_text('import json; print(json.dumps({"Authorization": "Bearer x"}))', encoding="utf-8")
    helper = f'"{sys.executable}" "{script}"'
    got: dict[str, object] = {}
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (got.update(kw), _archive_bytes())[1])
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers=(("X-A", "1"),), headers_helper=helper)
    assert fetchers.approval_text(spec) == helper
    with pytest.raises(fetchers.FetchError, match="refused"):
        fetchers.fetch(spec, plugin_env / "d0")
    assert got == {}
    fetchers.fetch(spec, plugin_env / "d1", approve=lambda t: t == helper)
    assert got["headers"] == {"X-A": "1", "Authorization": "Bearer x"}


def test_headers_helper_bad_output_fails_closed(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    script = plugin_env / "bad.py"
    script.write_text('print("not json")', encoding="utf-8")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: pytest.fail("must not download"))
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers_helper=f'"{sys.executable}" "{script}"')
    with pytest.raises(fetchers.FetchError, match="headersHelper failed"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_a_failing_headers_helper_never_downloads(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    script = plugin_env / "bad.py"
    script.write_text("import sys\nprint('s3cr3t')\nsys.exit(2)\n", encoding="utf-8")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: pytest.fail("must not download"))
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers_helper=f'"{sys.executable}" "{script}"')
    with pytest.raises(fetchers.FetchError, match="headersHelper failed") as exc:
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
    assert "s3cr3t" not in str(exc.value)
    assert exc.value.__context__ is None


def test_a_headers_helper_that_is_not_a_json_object_of_strings_fails_closed(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    script = plugin_env / "bad.py"
    script.write_text('import json; print(json.dumps({"Authorization": 7}))', encoding="utf-8")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: pytest.fail("must not download"))
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers_helper=f'"{sys.executable}" "{script}"')
    with pytest.raises(fetchers.FetchError, match="headersHelper failed"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)


def test_a_headers_helper_may_not_run_when_commands_may_not_run(plugin_env, monkeypatch):
    """D60: the helper runs only on a single-plugin install or update."""
    from ziro.plugins import fetchers

    script = plugin_env / "helper.py"
    script.write_text('import json; print(json.dumps({"Authorization": "Bearer x"}))', encoding="utf-8")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: pytest.fail("must not download"))
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers_helper=f'"{sys.executable}" "{script}"')
    with pytest.raises(fetchers.FetchError, match="refused"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True, allow_commands=False)


def test_the_headers_helper_runs_in_the_marketplace_dir(plugin_env, monkeypatch):
    from ziro.plugins import fetchers

    market = plugin_env / "market"
    market.mkdir()
    out = plugin_env / "cwd.txt"
    script = plugin_env / "helper.py"
    script.write_text(
        "import json,os,pathlib\n"
        f"pathlib.Path({str(out)!r}).write_text(os.getcwd())\n"
        "print(json.dumps({'X': '1'}))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: _archive_bytes())
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip",
                                headers_helper=f'"{sys.executable}" "{script}"')
    fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True, market_dir=market)
    assert out.read_text(encoding="utf-8") == str(market)
