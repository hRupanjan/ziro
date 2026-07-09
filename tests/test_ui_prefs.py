"""Tests for persisted UI preferences (``app/core/ui_prefs.py``)."""

from __future__ import annotations

import ziro.core.ui_prefs as ui_prefs


def test_theme_pref_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    assert ui_prefs.get_theme_pref() is None       # missing file → None
    ui_prefs.set_theme_pref("nord")
    assert ui_prefs.get_theme_pref() == "nord"


def test_corrupt_prefs_file_reads_as_empty(tmp_path, monkeypatch):
    p = tmp_path / "ui_prefs.json"
    p.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", p)
    assert ui_prefs.load_prefs() == {}
    assert ui_prefs.get_theme_pref() is None
    ui_prefs.set_theme_pref("gruvbox")
    assert ui_prefs.get_theme_pref() == "gruvbox"
