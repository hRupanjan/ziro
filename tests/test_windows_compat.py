"""Windows-only breakage, simulated on any OS where the platform is injectable.

Each test names the failure it pins. Most of these were found by running the plugin stack on Windows
for the first time (it had only ever run on Linux); the ones that need a real Windows are skipped
elsewhere and say so."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from ziro.tools.shell import bash_arg


# --- a quoted one-word command reached Git Bash as an unbalanced quote -------------------------------------


@pytest.mark.parametrize("command", [
    '"${CLAUDE_PLUGIN_ROOT}/hooks/run.sh"',
    '"C:/tools/x.exe"',
    'x="y"',
])
def test_bash_arg_makes_a_quote_without_whitespace_survive_list2cmdline_on_windows(command):
    """``list2cmdline`` wraps an argument only when it holds a space or a tab, and escapes a bare ``"`` as
    ``\\"``; MSYS bash reads that as an unbalanced quote. A trailing space forces the wrap."""
    arg = bash_arg(command, windows=True)
    assert arg == command + " "
    line = subprocess.list2cmdline(["bash", "-c", arg])
    assert line.startswith('bash -c "')  # the whole argument is inside one pair of quotes


@pytest.mark.parametrize("command", ['echo "a b"', "ls", 'printf "%s"\t1', "", "echo hi"])
def test_bash_arg_leaves_everything_else_alone(command):
    assert bash_arg(command, windows=True) == command


def test_bash_arg_is_a_no_op_off_windows():
    assert bash_arg('"x"', windows=False) == '"x"'


def test_plugin_hook_commands_go_through_bash_arg(monkeypatch):
    """The places that put a hook command string after ``bash -c`` must all use it."""
    from ziro.hooks import callables, cc
    from ziro.hooks.models import HookEvent, HookSpec

    monkeypatch.setattr(cc, "bash_prefix", lambda: ["bash", "-c"])
    monkeypatch.setattr(callables, "bash_prefix", lambda: ["bash", "-c"])
    monkeypatch.setattr("ziro.tools.shell.bash_arg", lambda c, **_: c + "<wrapped>")

    spec = HookSpec(name="p:x:0", event=HookEvent.session_start, plugin_id="cc/p", use_bash=True)
    assert callables._shell_argv(spec, '"x"') == ["bash", "-c", '"x"<wrapped>']

    handler = cc.cc_handler("SessionStart", {"type": "command", "command": '"x"'}, plugin_root="/p")
    cc_spec = HookSpec(name="p:SessionStart:0", event=HookEvent.session_start, plugin_id="cc/p", cc=handler)
    assert cc._command_argv(cc_spec, None, handler) == ["bash", "-c", '"x"<wrapped>']


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("bash") is None, reason="needs Git Bash on Windows")
def test_a_quoted_one_word_command_runs_through_the_real_bash():
    from ziro.hooks.cc import bash_prefix

    done = subprocess.run([*bash_prefix(), bash_arg('"true"')], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


# --- names Windows cannot use as a folder ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["con", "NUL", "aux", "com1", "LPT9", "nul.txt", "foo.", "foo ", "con."])
def test_windows_device_and_trailing_dot_names_are_not_install_names(name):
    from ziro.plugins.installer import _slot_error, segment_error

    assert segment_error(name) and _slot_error(name)


@pytest.mark.parametrize("name", ["console", "common", "my-plugin", "a.b", "com10", "comma", "lpt"])
def test_ordinary_names_stay_installable(name):
    from ziro.plugins.installer import _slot_error, segment_error

    assert not segment_error(name) and not _slot_error(name)


@pytest.mark.parametrize("plugin_id", ["nul", "mk/con", "aux", "com3"])
def test_a_data_dir_is_never_a_device_name(plugin_id):
    from ziro.plugins.vars import sanitize_plugin_id

    name = sanitize_plugin_id(plugin_id)
    assert name.split("-")[-1] not in ("nul", "aux") or name.startswith("_")
    assert name.split(".", 1)[0].casefold() not in {"con", "prn", "aux", "nul", "com3"}
