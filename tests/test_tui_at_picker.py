from __future__ import annotations

import pytest

from app.tui.widgets import CommandSuggestions, at_insert, at_token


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
