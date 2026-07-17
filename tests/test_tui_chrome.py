"""Tests for TUI chrome cleanup: ContextBadge widget + version helper (F-TUI-1)."""

from ziro.compaction.models import CompactionConfig
from app.tui.widgets import ContextBadge, HeaderBar, HeaderWorkspace, _ziro_version


def test_header_workspace_middle_truncates_keeping_ends():
    w = HeaderWorkspace()
    w.set_path(r"d:\Lab\PythonPractice\some\very\deep\nested\deepagent_test")
    assert "deepagent_test" in w.last_text  # basename kept
    # last_text carries a leading "[<muted-color>]" markup tag (see HeaderWorkspace.
    # set_path) before the elided text itself — check the drive letter right after it.
    body = w.last_text.split("]", 1)[1]
    assert body.startswith("d:") or body.startswith(r"d:\\")  # drive kept
    assert "…" in w.last_text                                              # elided middle


def test_header_workspace_escapes_brackets():
    w = HeaderWorkspace()
    w.set_path(r"d:\weird[name]\proj")
    assert r"\[" in w.last_text  # '[' escaped, never raw markup


def test_header_identity_carries_version():
    h = HeaderBar()
    h.set_session(agent="Generalist", model="minimax/minimax-m3")
    assert _ziro_version() in h.last_text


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
