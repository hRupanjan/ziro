"""Theme files load through PaletteModel."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.tui.theme import BUILTIN_ZIRO, BUNDLED_THEMES, load_palette

SLOTS = "background: '#000'\nsurface: '#111'\npanel: '#222'\nforeground: '#eee'\nprimary: '#f00'\nsecondary: '#0f0'\nmuted: '#666'\nerror: '#f33'\n"


@pytest.mark.parametrize("path", sorted(BUNDLED_THEMES.glob("*.yaml")), ids=lambda p: p.stem)
def test_bundled_unchanged(path: Path) -> None:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    p = load_palette(path)
    assert (p.name, p.label) == (str(data.get("name") or path.stem), str(data.get("label") or p.name.title()))
    assert p.primary == data["primary"] and p.background == data["background"]


def test_bad_colour_falls_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    f = tmp_path / "x.yaml"
    f.write_text(SLOTS.replace("'#f00'", "nope").replace("'#666'", "12"), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = load_palette(f)
    assert (p.primary, p.muted, p.secondary) == (BUILTIN_ZIRO.primary, BUILTIN_ZIRO.muted, "#0f0")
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
