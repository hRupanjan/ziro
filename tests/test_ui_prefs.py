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


def test_a_value_that_cannot_be_serialized_never_raises(tmp_path, monkeypatch):
    """The prefs write is tolerant: a value JSON cannot hold is a log line, not
    a crash (the callers pass strings today, but the seam must hold)."""
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    assert ui_prefs._update_prefs(lambda d: d.__setitem__("theme", object())) is False
    assert ui_prefs.get_theme_pref() is None
