"""Theme files load through PaletteModel."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro_cli.tui.theme import BUILTIN_ZIRO, BUNDLED_THEMES, load_palette

SLOTS = "background: '#000000'\nsurface: '#111111'\npanel: '#222222'\nforeground: '#eeeeee'\nprimary: '#ff0000'\nsecondary: '#00ff00'\nmuted: '#666666'\nerror: '#ff3333'\n"


@pytest.mark.parametrize("path", sorted(BUNDLED_THEMES.glob("*.yaml")), ids=lambda p: p.stem)
def test_bundled_unchanged(path: Path) -> None:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    p = load_palette(path)
    assert (p.name, p.label) == (str(data.get("name") or path.stem), str(data.get("label") or p.name.title()))
    assert p.primary == data["primary"] and p.background == data["background"]


def test_bad_colour_falls_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    f = tmp_path / "x.yaml"
    f.write_text(SLOTS.replace("'#ff0000'", "nope").replace("'#666666'", "12"), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = load_palette(f)
    assert (p.primary, p.muted, p.secondary) == (BUILTIN_ZIRO.primary, BUILTIN_ZIRO.muted, "#00ff00")
    assert len([r for r in caplog.records if r.name == "ziro.config"]) == 2


def test_missing_slot_still_raises(tmp_path: Path) -> None:
    f = tmp_path / "x.yaml"
    f.write_text("name: x\nprimary: '#fff'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_palette(f)


def test_label_defaults(tmp_path: Path) -> None:
    f = tmp_path / "my_theme.yaml"
    f.write_text(SLOTS, encoding="utf-8")
    assert (load_palette(f).name, load_palette(f).label) == ("my_theme", "My_Theme")


def test_numeric_name_is_text(tmp_path: Path) -> None:
    f = tmp_path / "x.yaml"
    f.write_text("name: 2024\n" + SLOTS, encoding="utf-8")
    assert load_palette(f).name == "2024"


@pytest.mark.parametrize("bad", ["'#aabbcc80'", "ansi_red", "transparent"])
def test_colour_rich_cannot_render_falls_back(tmp_path: Path, bad: str) -> None:
    # The palette also feeds Rich (classic mode); Rich rejects these.
    f = tmp_path / "x.yaml"
    f.write_text(SLOTS.replace("'#ff0000'", bad), encoding="utf-8")
    assert load_palette(f).primary == BUILTIN_ZIRO.primary
