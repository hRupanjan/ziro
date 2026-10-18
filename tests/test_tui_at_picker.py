from __future__ import annotations

import pytest

import os

from ziro_cli.tui.widgets import CommandSuggestions, at_insert, at_token


@pytest.mark.parametrize("before,expected", [
    ("look at @sr", "sr"),
    ("@", ""),
    ('see @"my d', '"my d'),
    ("email me@x", None),
    ("/model gpt", None),
    ("done @src/a.py ", None),
])
def test_at_token(before, expected):
    assert at_token(before) == expected


def test_at_insert_quotes_and_dirs():
    assert at_insert("src/a.py") == "@src/a.py "
    assert at_insert("my dir/b.md") == '@"my dir/b.md" '
    assert at_insert("src/") == "@src/"
    assert at_insert("my dir/") == '@"my dir/'


def test_compute_at_mode_ranks_paths():
    sug = CommandSuggestions([], paths_provider=lambda: ["src/", "src/ui/shot.png", "README.md"])
    items = sug._compute("look @shot")
    assert items[0][1] == "@src/ui/shot.png "
    assert sug.mode == "at" and sug.at_token_len == len("@shot")


from pathlib import Path

from ziro_cli.tui.widgets import paste_as_refs


@pytest.fixture
def files(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x")
    out = tmp_path / "My Pics"
    out.mkdir()
    (out / "a.png").write_bytes(b"x")
    (tmp_path / "b.png").write_bytes(b"x")
    return root, tmp_path


def test_paste_outside_file_becomes_absolute_ref(files):
    root, outside = files
    p = outside / "b.png"
    assert paste_as_refs(str(p), root) == f"@{p} "


def test_paste_inside_file_becomes_relative_ref(files):
    root, _ = files
    assert paste_as_refs(str(root / "src" / "a.py"), root) == "@src/a.py "


def test_paste_double_quoted_with_space(files):  # Windows Terminal
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(f'"{p}"', root) == f'@"{p}" '


def test_paste_single_quoted_with_trailing_space(files):  # GNOME Terminal
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(f"'{p}' ", root, posix=True) == f'@"{p}" '


def test_paste_backslash_escaped_space_posix(files):  # macOS Terminal, iTerm2
    root, outside = files
    p = outside / "My Pics" / "a.png"
    escaped = str(p).replace(" ", "\\ ")
    assert paste_as_refs(escaped, root, posix=True) == f'@"{p}" '


def test_paste_file_uri(files):  # some Linux file managers
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(p.as_uri(), root) == f'@"{p}" '


def test_paste_several_files(files):
    root, outside = files
    a, b = root / "src" / "a.py", outside / "b.png"
    assert paste_as_refs(f'"{a}" "{b}"', root) == f"@src/a.py @{b} "


def test_paste_of_prose_is_untouched(files):
    root, outside = files
    assert paste_as_refs(f"see {outside} and fix it", root) is None
    assert paste_as_refs("hello world", root) is None
    assert paste_as_refs("", root) is None


def test_paste_with_missing_file_is_untouched(files):
    root, outside = files
    assert paste_as_refs(f'"{outside / "b.png"}" "{outside / "nope.png"}"', root) is None


def test_paste_of_link_to_network_is_untouched(files, no_unc_probe, fake_links):
    root, outside = files
    fake_links({outside / "b.png": r"\\evil.example\share\x.png"})
    assert paste_as_refs(str(outside / "b.png"), root) is None


@pytest.mark.parametrize("text", [r"\\evil.example\share\a.png", r'"\\evil.example\s\My Pics\a.png"',
                                  "file://evil.example/share/a.png"])
def test_paste_of_network_path_is_untouched_and_not_probed(files, no_unc_probe, text):
    root, _ = files
    assert paste_as_refs(text, root) is None


# VS Code's terminal formats a dropped path for the shell it thinks is running.

def test_paste_vscode_powershell_call_operator(files):
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(f"& '{p}'", root, posix=False) == f'@"{p}" '


def test_paste_powershell_doubled_single_quote(files):
    root, outside = files
    p = outside / "My Pics" / "it's.png"
    p.write_bytes(b"x")
    escaped = str(p).replace("'", "''")
    assert paste_as_refs(f"& '{escaped}'", root, posix=False) == f'@"{p}" '


def test_ampersand_alone_is_prose(files):
    root, _ = files
    assert paste_as_refs("& something", root, posix=False) is None


@pytest.mark.skipif(os.name != "nt", reason="drive-letter paths exist only on Windows")
def test_paste_git_bash_and_wsl_drive_forms_on_windows(files):
    root, outside = files
    p = outside / "b.png"
    drive, rest = str(p)[0].lower(), str(p)[3:].replace("\\", "/")
    assert paste_as_refs(f"'/{drive}/{rest}'", root, posix=False) == f"@{p} "
    assert paste_as_refs(f"'/mnt/{drive}/{rest}'", root, posix=False) == f"@{p} "
