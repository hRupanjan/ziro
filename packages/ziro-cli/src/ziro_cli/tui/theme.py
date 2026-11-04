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

from collections.abc import Mapping

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import yaml
from loguru import logger
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import CodeBlock, Markdown
from rich.syntax import Syntax
from rich.theme import Theme as RichTheme
from textual.theme import Theme

if TYPE_CHECKING:
    from textual.app import App

from ziro.core.agent_models import _OptionalText
from ziro.core.paths import PROJECT_ROOT, resolve_user_root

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


# Per-palette Textual Theme cache so a palette maps to a stable object (and
# carbon maps to the legacy CARBON instance the back-compat tests pin). The
# key is the palette's CONTENT (its slots and its polarity), not its name: a
# plugin theme keeps its id across a reload, so a name-keyed cache would hand
# out the OLD colours after the theme file changed.
_THEME_CACHE: dict[tuple[object, ...], Theme] = {}


def _palette_key(p: Palette) -> tuple[object, ...]:
    """The cache key of a palette: its name, its polarity and its eight slots."""
    return (
        p.name,
        p.dark,
        p.background,
        p.surface,
        p.panel,
        p.foreground,
        p.primary,
        p.secondary,
        p.muted,
        p.error,
    )


def to_textual_theme(p: Palette) -> Theme:
    key = _palette_key(p)
    cached = _THEME_CACHE.get(key)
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
    _THEME_CACHE[key] = theme
    return theme


def to_rich_theme(p: Palette) -> RichTheme:
    return RichTheme({
        "you": f"bold {p.primary}",
        "agent": f"bold {p.secondary}",
        "meta": p.muted,
        "wordmark": f"bold {p.foreground}",
        "rule.line": p.primary,
    })


class _ThemedCodeBlock(CodeBlock):
    background = "default"

    @classmethod
    def create(cls, markdown: Markdown, token: Any) -> CodeBlock:
        block = super().create(markdown, token)
        block.background = getattr(markdown, "code_background", "default")  # type: ignore[attr-defined]
        return block

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield Syntax(str(self.text).rstrip(), self.lexer_name, theme=self.theme,
                     word_wrap=True, padding=1, background_color=self.background)


class ThemedMarkdown(Markdown):
    """Rich Markdown with code in the palette's colours.

    Rich's defaults draw inline code cyan on black and code blocks on Monokai's
    dark background: black boxes on a light theme. Here code blocks sit on the
    palette's surface with ANSI token colours, and inline code is bold foreground
    on the surface."""

    elements = {**Markdown.elements, "fence": _ThemedCodeBlock, "code_block": _ThemedCodeBlock}

    def __init__(self, markup: str, p: Palette | None = None, **kwargs: Any) -> None:
        p = p or active()
        super().__init__(markup, code_theme="ansi_dark" if p.dark else "ansi_light", **kwargs)
        self.code_background = p.surface
        self._theme = RichTheme({"markdown.code": f"bold {p.foreground} on {p.surface}"})

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # Inline code takes its style from the console theme, not from code_theme.
        with console.use_theme(self._theme):
            yield from super().__rich_console__(console, options)


# The legacy carbon Textual Theme — seed the cache so to_textual_theme(carbon) is it.
CARBON = to_textual_theme(BUILTIN_CARBON)

# Discovery roots (module-level so tests can monkeypatch them). Bundled themes
# ship next to this module (ziro_cli/tui/themes/) — file-relative, independent of
# APP_DIR's bundled-data-root meaning (which now points at the ziro package).
BUNDLED_THEMES = Path(__file__).resolve().parent / "themes"


def home_themes_dir() -> Path:
    """The current home's themes (``ZIRO_HOME``), read at call time."""
    return resolve_user_root() / "themes"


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
    _scan(home_themes_dir(), out)
    from ziro_cli.tui.cc_theme import plugin_palettes

    for name, pal in plugin_palettes().items():
        out.setdefault(name, pal)
    return out


def theme_choices(palettes: "Mapping[str, Palette] | None" = None) -> list[tuple[str, str]]:
    """The ONE list of themes: ``(name, label)`` per palette, sorted by name.

    Both ``/theme`` (D91) and the ``/settings`` theme picker read it, so the
    two can never drift apart. A caller that also needs the palettes passes
    its own ``discover_palettes()`` snapshot, so the names and the palettes
    come from ONE discovery (a theme that appears in between is not listed
    without being resolvable)."""
    found = discover_palettes() if palettes is None else palettes
    return sorted((name, pal.label) for name, pal in found.items())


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
    """Set the active palette. A str is resolved via discovery (KeyError if
    unknown); a Palette is taken as it is (the caller already resolved it, so
    a theme that vanishes in between can never race the apply)."""
    global _ACTIVE
    if isinstance(name_or_palette, Palette):
        _ACTIVE = name_or_palette
    else:
        _ACTIVE = discover_palettes()[name_or_palette]
    return _ACTIVE


def refresh_active() -> Palette:
    """Re-resolve the active palette from the current discovery.

    A plugin theme's palette object is REPLACED when the plugin registry is
    rebuilt (a plugin reload), so the colours that are painted are refreshed
    here. A theme that is gone (its plugin was removed) leaves the active
    palette alone: the user keeps the colours they had."""
    current = active()
    palette = discover_palettes().get(current.name)
    if palette is not None and palette != current:
        set_active(palette)
    return active()


def apply_theme(app: "App", name: "str | Palette | None" = None) -> bool:
    """Register + activate a palette's Textual theme on ``app`` and set it active.

    ``name`` None ⇒ use the current active palette. A ``Palette`` is applied
    as it is (the caller resolved it). Wrapped: failure returns False and the
    app keeps its built-in theme."""
    try:
        p = set_active(name) if name else active()
        theme = to_textual_theme(p)
        app.register_theme(theme)
        changed = getattr(app, "theme", None) != theme.name
        app.theme = theme.name
        if not changed:
            # The same theme name with new colours (a reloaded plugin theme):
            # the reactive watcher only fires on a NAME change, so the CSS
            # variables are refreshed by hand.
            refresh = getattr(app, "refresh_css", None)
            if callable(refresh):
                refresh()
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
