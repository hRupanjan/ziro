"""Tests for TUI chrome cleanup: ContextBadge widget + version helper (F-TUI-1)."""

from ziro.compaction.models import CompactionConfig
from app.tui.widgets import ContextBadge, _ziro_version


def test_ziro_version_short():
    v = _ziro_version()
    assert v.startswith("v")
    assert v.count(".") <= 2  # short form, not the full dev+local string


def test_context_badge_hidden_until_usage():
    b = ContextBadge()
    b.configure(model="x", cfg=CompactionConfig(), provider=None)
    b.update_usage(None)
    assert b.display is False


def test_context_badge_shows_count_and_gauge_tooltip():
    b = ContextBadge()
    b.configure(model=None, cfg=CompactionConfig(), provider=None)
    b.update_usage(25_000)
    assert b.display is True
    assert "/" in b.last_text            # "<used> / <usable>"
    assert "K" in b.last_text            # K-formatted
    assert b.tooltip and "%" in str(b.tooltip)  # hover gauge carries a percentage
