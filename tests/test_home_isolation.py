"""#223: every per-user path follows the current home (``ZIRO_HOME``), and the
test session never reads the developer's real home."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_user_themes_follow_ziro_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ziro_cli.tui.theme as theme_mod

    home = tmp_path / "home"
    (home / "themes").mkdir(parents=True)
    (home / "themes" / "homed.yaml").write_text(
        "name: homed\nlabel: Homed\nbackground: '#000'\nsurface: '#111'\n"
        "panel: '#222'\nforeground: '#fff'\nprimary: '#f0f'\nsecondary: '#0ff'\n"
        "muted: '#888'\nerror: '#f00'\n", encoding="utf-8")
    monkeypatch.setenv("ZIRO_HOME", str(home))
    assert "homed" in theme_mod.discover_palettes()


def test_import_time_paths_never_point_at_the_real_home() -> None:
    """Modules that snapshot the home at import (the custom provider registry,
    ``paths.USER_ROOT``) are imported during collection, before any per-test
    fixture runs, so the session must already point ``ZIRO_HOME`` away from the
    developer's real ``~/.ziro``."""
    from ziro.core import paths

    real = (Path.home() / ".ziro").resolve()
    assert paths.USER_ROOT.resolve() != real
