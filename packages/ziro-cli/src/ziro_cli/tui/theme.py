"""Themes for the Ziro UI (TUI + REPL).

A theme is **data** — a YAML file of eight semantic color slots (roles, not literal
color names). This module owns the palette model, a loader, three-root discovery,
Textual+Rich converters, and a module-level *active palette* pointer that widgets
read at render time so a ``/theme`` switch recolors everything live.

Ziro (the shipped default, neon lime on ink) is synthesized in code
(``BUILTIN_ZIRO``) so the app is never themeless even if its YAML is absent.
Carbon (amber + steel) ships alongside it as the previous default.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import yaml
from loguru import logger
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from rich.theme import Theme as RichTheme
from textual.theme import Theme

if TYPE_CHECKING:
    from textual.app import App

from ziro.core.agent_models import _OptionalText
from ziro.core.paths import PROJECT_ROOT

# Brand literals. NEON and INK/BONE are the shared brand identity (byte-identical
# to apps/web/app/globals.css); the neutrals below are a three-step contrast ramp
# of the same desaturated green-grey. Neon is *punctuation* — the one accent, used
# for focus and the active thing — never for body text, or every element reads as
# the same green wash and nothing stands out.
NEON = "#C4F03C"       # accent: focus borders, the agent name, the active todo
ASH = "#8A8F86"        # structure: hairlines, section rules, detail text
SLATE = "#5F645D"      # dim: meta text, done todos, elapsed times
BONE = "#E8EAE3"       # body text
CRIMSON = "#E2564D"

# Back-compat carbon literals (some tests + the carbon palette reference these).
AMBER = "#E8A33D"
STEEL = "#6FA8C7"
MUTED = "#6B7280"
ERROR = "#C5524A"

_SLOTS = (
    "background", "surface", "panel", "foreground",
    "primary", "secondary", "muted", "error",
)


@dataclass(frozen=True)
class Palette:
    """A named set of UI color slots. Roles, not literal color names, so any
    palette maps cleanly onto the same widgets."""

    name: str
    label: str
    background: str
    surface: str
    panel: str
    foreground: str
    primary: str
    secondary: str
    muted: str
    error: str
    # D55: a light palette (a plugin theme with ``base: "light"``) is a dark
    # palette for the renderers unless this says otherwise.
    dark: bool = True


BUILTIN_ZIRO = Palette(
    name="ziro", label="Ziro",
    # Three background steps (ink → raised → a barely-lifted panel) and three text
    # steps (bone → ash → slate), so depth and hierarchy come from contrast rather
    # than from colouring everything with the accent.
    background="#0E100F", surface="#161917", panel="#121513",
    foreground=BONE, primary=NEON, secondary=ASH, muted=SLATE, error=CRIMSON,
)

BUILTIN_CARBON = Palette(
    name="carbon", label="Carbon",
    background="#0E0F13", surface="#15171C", panel="#1B1E25",
    foreground="#D7D3CA", primary=AMBER, secondary=STEEL, muted=MUTED, error=ERROR,
)


def _colour(value: object) -> object:
    from rich.color import Color as RichColor
    from rich.color import ColorParseError as RichColorParseError
    from textual.color import Color, ColorParseError

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("expected a colour such as '#C4F03C'")
    # Both renderers read the palette (Textual for the TUI, Rich for the plain
    # REPL), so a colour must parse in both.
    try:
        Color.parse(value)
        RichColor.parse(value)
    except (ColorParseError, RichColorParseError) as exc:
        raise ValueError(str(exc)) from exc
    return value


_Colour = Annotated[str | None, BeforeValidator(_colour, json_schema_input_type=str)]


class PaletteModel(BaseModel):
    """``tui/themes/<name>.yaml``: a name, a label and eight colour slots."""

    model_config = ConfigDict(json_schema_extra={"required": list(_SLOTS)})

    # ``_OptionalText`` matches the old ``str(x or default)`` reads (``name: 2024`` is text).
    name: _OptionalText = Field(default=None, description="Theme id for /theme. Defaults to the file name.")
    label: _OptionalText = Field(default=None, description="Display name. Defaults to the name, title-cased.")
    background: _Colour = Field(default=None, description="App background.")
    surface: _Colour = Field(default=None, description="Modals, the input box, tables.")
    panel: _Colour = Field(default=None, description="Side pane and footer.")
    foreground: _Colour = Field(default=None, description="Body text.")
    primary: _Colour = Field(default=None, description="The accent: focus borders, the agent name.")
    secondary: _Colour = Field(default=None, description="Hairlines, section rules, detail text.")
    muted: _Colour = Field(default=None, description="Meta text, done items.")
    error: _Colour = Field(default=None, description="Errors.")


def load_palette(path: Path) -> Palette:
    """Parse one theme YAML file into a Palette. Raises ValueError on a missing slot."""
    from ziro.schemas.lenient import validate_lenient

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"theme {path.name} is not a mapping")
    missing = [s for s in _SLOTS if not data.get(s)]
    if missing:
        raise ValueError(f"theme {path.name} missing slots: {', '.join(missing)}")
    m = validate_lenient(PaletteModel, data, source=path.name)
    name = str(m.name or path.stem)
    slots = {s: getattr(m, s) or getattr(BUILTIN_ZIRO, s) for s in _SLOTS}
    return Palette(name=name, label=str(m.label or name.title()), **slots)


# Per-name Textual Theme cache so a palette maps to a stable object (and carbon
# maps to the legacy CARBON instance the back-compat tests pin).
_THEME_CACHE: dict[str, Theme] = {}


def to_textual_theme(p: Palette) -> Theme:
    cached = _THEME_CACHE.get(p.name)
    if cached is not None:
        return cached
    theme = Theme(
        name=f"ziro-{p.name}",
        primary=p.primary, secondary=p.secondary, accent=p.primary,
        warning=p.primary, error=p.error, success=p.secondary,
        foreground=p.foreground, background=p.background,
        surface=p.surface, panel=p.panel, dark=p.dark,
        variables={"text-muted": p.muted, "border": p.secondary,
                   "border-blurred": p.muted},
    )
    _THEME_CACHE[p.name] = theme
    return theme


def to_rich_theme(p: Palette) -> RichTheme:
    return RichTheme({
        "you": f"bold {p.primary}",
        "agent": f"bold {p.secondary}",
        "meta": p.muted,
        "wordmark": f"bold {p.foreground}",
        "rule.line": p.primary,
    })


# The legacy carbon Textual Theme — seed the cache so to_textual_theme(carbon) is it.
CARBON = to_textual_theme(BUILTIN_CARBON)

# Discovery roots (module-level so tests can monkeypatch them). Bundled themes
# ship next to this module (ziro_cli/tui/themes/) — file-relative, independent of
# APP_DIR's bundled-data-root meaning (which now points at the ziro package).
BUNDLED_THEMES = Path(__file__).resolve().parent / "themes"
HOME_THEMES = Path.home() / ".ziro" / "themes"


def _scan(root: Path, out: dict[str, Palette]) -> None:
    if not root.is_dir():
        return
    for f in sorted(root.glob("*.yaml")):
        try:
            p = load_palette(f)
        except Exception as exc:  # noqa: BLE001 — one bad file must not break discovery
            logger.warning("skipping theme {}: {}", f.name, exc)
            continue
        out[p.name] = p  # later roots override earlier by name


def discover_palettes() -> dict[str, Palette]:
    """All themes by name, across the three roots (later overrides earlier).
    Ziro and carbon are always present even if no file defines them.

    D55: the plugin themes join the list (they are data, and a plugin theme is
    only offered when its plugin is active). A built-in, bundled, project or
    home theme with the same name wins: a plugin never shadows a theme the
    user owns."""
    out: dict[str, Palette] = {"ziro": BUILTIN_ZIRO, "carbon": BUILTIN_CARBON}
    _scan(BUNDLED_THEMES, out)
    _scan(PROJECT_ROOT / "themes", out)
    _scan(HOME_THEMES, out)
    from ziro_cli.tui.cc_theme import plugin_palettes

    for name, pal in plugin_palettes().items():
        out.setdefault(name, pal)
    return out


def theme_choices() -> list[tuple[str, str]]:
    """The ONE list of themes: ``(name, label)`` per palette, sorted by name.

    Both ``/theme`` (D91) and the ``/settings`` theme picker read it, so the
    two can never drift apart."""
    return sorted((name, pal.label) for name, pal in discover_palettes().items())


def resolve_theme(name: str | None) -> Palette | None:
    """The palette of ``name`` (None when it is not available: a plugin theme
    whose plugin is gone, a typo, an empty name)."""
    if not name:
        return None
    return discover_palettes().get(name)


_ACTIVE: Palette = BUILTIN_ZIRO


def active() -> Palette:
    return _ACTIVE


def set_active(name_or_palette: "str | Palette") -> Palette:
    """Set the active palette. A str is resolved via discovery (KeyError if unknown)."""
    global _ACTIVE
    if isinstance(name_or_palette, Palette):
        _ACTIVE = name_or_palette
    else:
        _ACTIVE = discover_palettes()[name_or_palette]
    return _ACTIVE


def apply_theme(app: "App", name: str | None = None) -> bool:
    """Register + activate a palette's Textual theme on ``app`` and set it active.

    ``name`` None ⇒ use the current active palette. Wrapped: failure returns False
    and the app keeps its built-in theme."""
    try:
        p = set_active(name) if name else active()
        theme = to_textual_theme(p)
        app.register_theme(theme)
        app.theme = theme.name
        return True
    except Exception:  # noqa: BLE001 — never fail startup on a cosmetic step
        return False


def theme_schema() -> dict[str, Any]:
    """Published schema for ``tui/themes/*.yaml``."""
    from ziro.schemas.finalize import finalize_schema

    return finalize_schema(
        PaletteModel.model_json_schema(mode="validation"),
        name="theme",
        title="Ziro TUI theme",
        description="A TUI colour palette: tui/themes/<name>.yaml.",
    )
