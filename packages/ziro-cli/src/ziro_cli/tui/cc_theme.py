"""Claude Code plugin themes as read-only Ziro palettes (D55, D90, D91).

A plugin theme is DATA: a JSON file (``{"name": ..., "base": "dark" | "light",
"overrides": {...}}``) shipped in a plugin's ``themes/`` folder. This module
turns one into a Ziro :class:`~ziro_cli.tui.theme.Palette` (the eight colour
slots the UI reads) and lists the palettes of the plugins that are active right
now. A theme is never code: it cannot run, it cannot reach the model and it
cannot fetch anything.

The rules that keep it DATA:

- the plugin importer (PR 1) parses the file; the parsed object is the only
  thing this module reads. No file is read again, no URL is ever fetched and
  nothing is ever evaluated;
- only the known keys are applied (the D55 table). Every other key becomes an
  import note instead of a colour;
- a colour must be a hex value or a colour NAME (a regex), and it must parse
  in both renderers (Textual and Rich);
- the file size, the key count and the label length are capped;
- a palette can never make the text unreadable: a minimum contrast against the
  background, the surface and the panel is enforced, so the consent and the
  approval screens (which read their colours from the active palette) always
  stay readable.

The trust rule: a theme is data, so it needs no consent of its own. But a
plugin that ships code (a hook, a stdio MCP server, a ``bin/``, a monitor) or
prompt text (an output style) must hold an unbroken trust record before ANY of
its content is used, and a plugin whose update waits for a new consent stays
off until it is re-consented. That is the same rule the output styles follow.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from ziro_cli.tui.theme import BUILTIN_ZIRO, Palette, _colour

# D55: the fixed Claude Code -> Ziro slot table. ``subtle`` comes BEFORE
# ``secondaryText`` because both map to ``muted``: the later one wins.
CC_KEY_TO_SLOT: dict[str, str] = {
    "claude": "primary",
    "error": "error",
    "text": "foreground",
    "background": "background",
    "subtle": "muted",
    "secondaryText": "muted",
    "border": "secondary",
}

# The base a ``base: "light"`` theme starts from (no light built-in existed).
LIGHT_BASE = Palette(
    name="cc-light", label="Light",
    background="#F7F7F2", surface="#EEEEE8", panel="#F2F2EC",
    foreground="#1C1D1A", primary="#3F6212", secondary="#6B6F68", muted="#8A8F86",
    error="#B42318",
    dark=False,
)

_SLOTS = ("background", "surface", "panel", "foreground", "primary", "secondary", "muted", "error")

# The caps on the plugin-provided data.
MAX_THEME_BYTES = 64 * 1024
MAX_OVERRIDE_KEYS = 32
MAX_LABEL_CHARS = 80

# The colour shapes we accept: a hex value or a colour NAME. Anything else is
# refused before it reaches a renderer.
_HEX_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _-]{0,31}$")

# The minimum contrast (the WCAG ratio) of a text slot against the background,
# the surface and the panel. The consent and the approval screens read their
# colours from the palette, so a slot that fails falls back to the base
# palette's value (and to a readable ink when that fails too). The accent is
# held to a lower bar on purpose: a saturated accent on a light background is
# legitimately below 4.5, and it is a border and a highlight, not body text.
_MIN_CONTRAST: dict[str, float] = {
    "foreground": 4.5,
    "primary": 2.0,
    "error": 3.0,
    "secondary": 2.5,
    "muted": 2.0,
}

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def theme_slug(stem: str) -> str:
    """The theme id part: the file stem, lowercased, with every character
    outside ``[a-z0-9_-]`` replaced by a dash."""
    return re.sub(r"[^a-z0-9_-]", "-", stem.lower())


def _safe_text(value: object, limit: int = 120) -> str:
    """A plugin-provided string made safe for a note: no control characters,
    bounded length."""
    return _CONTROL_RE.sub("", str(value))[:limit]


def _parse_colour(value: object) -> str | None:
    """The colour as a renderer-safe string, or None when it is not a colour."""
    if not isinstance(value, str):
        return None
    if not (_HEX_RE.match(value) or _NAME_RE.match(value)):
        return None
    try:
        checked = _colour(value)
    except ValueError:
        return None
    return checked if isinstance(checked, str) else None


def _rgb(value: str) -> tuple[float, float, float] | None:
    """The sRGB components (0..1) of a colour, or None when it cannot be read."""
    try:
        from textual.color import Color

        r, g, b = Color.parse(value).rgb
    except Exception:  # noqa: BLE001 - an unreadable colour has no components
        return None
    return (r / 255.0, g / 255.0, b / 255.0)


def _luminance(rgb: tuple[float, float, float]) -> float:
    """The relative luminance of an sRGB triple (WCAG)."""
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    """The WCAG contrast ratio of two colours (1.0 means identical)."""
    f, b = _rgb(fg), _rgb(bg)
    if f is None or b is None:
        return 0.0
    lf, lb = _luminance(f), _luminance(b)
    hi, lo = max(lf, lb), min(lf, lb)
    return (hi + 0.05) / (lo + 0.05)


def min_contrast_ratio(palette: Palette) -> float:
    """The worst contrast of a palette's guarded text slots against its own
    background, surface and panel."""
    surfaces = [getattr(palette, s) for s in ("background", "surface", "panel")]
    ratios = [
        contrast_ratio(getattr(palette, slot), surface)
        for slot in _MIN_CONTRAST
        for surface in surfaces
    ]
    return min(ratios) if ratios else 0.0


def _ink_or_paper(surfaces: list[str]) -> str:
    """Black or white, whichever reads better on every surface."""
    ink, paper = "#000000", "#FFFFFF"
    ink_worst = min(contrast_ratio(ink, s) for s in surfaces)
    paper_worst = min(contrast_ratio(paper, s) for s in surfaces)
    return ink if ink_worst >= paper_worst else paper


def _guard_contrast(slots: dict[str, str], base: Palette, slug: str) -> list[str]:
    """Keep every text slot readable on every surface of the palette.

    A palette is DATA, but it still paints the consent and the approval
    screens: a theme that hid the text (or the error colour) on the surface
    would make a security prompt unreadable BY DESIGN. Such a slot falls back
    to the base palette's value, or to a readable ink when that is not enough.
    """
    notes: list[str] = []
    surfaces = [slots["background"], slots["surface"], slots["panel"]]
    for slot, need in _MIN_CONTRAST.items():
        value = slots[slot]
        if min(contrast_ratio(value, s) for s in surfaces) >= need:
            continue
        fallback = getattr(base, slot)
        if min(contrast_ratio(fallback, s) for s in surfaces) >= need:
            slots[slot] = fallback
            notes.append(
                f'Theme "{slug}": "{slot}" is too low contrast on the background; '
                "using the default colour"
            )
        else:
            slots[slot] = _ink_or_paper(surfaces)
            notes.append(
                f'Theme "{slug}": "{slot}" is too low contrast on the background; '
                "using a readable colour"
            )
    return notes


def translate_cc_theme(
    data: object, *, theme_id: str, slug: str, label: str
) -> tuple[Palette | None, list[str]]:
    """A Claude Code theme object -> a Ziro palette (and the import notes).

    ``data`` is the parsed JSON of the theme file (PR 1's payload). A
    non-object yields no palette and one note. Nothing here raises.
    """
    if not isinstance(data, dict):
        return None, [f'Theme "{slug}": not a JSON object']

    notes: list[str] = []

    # The base palette: "light" starts from LIGHT_BASE, "dark" (or no base) from
    # the shipped Ziro palette, anything else is refused with a note.
    base_value = data.get("base")
    if base_value == "light":
        base = LIGHT_BASE
    elif base_value is None or base_value == "dark":
        base = BUILTIN_ZIRO
    else:
        base = BUILTIN_ZIRO
        notes.append(
            f'Theme "{slug}": base "{_safe_text(base_value, 40)}" is not dark or light; using dark'
        )

    # The overrides: only the known keys are applied, everything else is a note.
    raw_overrides = data.get("overrides")
    overrides: dict[str, object] = {}
    if isinstance(raw_overrides, dict):
        overrides = raw_overrides
    elif raw_overrides is not None:
        notes.append(f'Theme "{slug}": "overrides" is not an object; it is ignored')

    slots = {slot: getattr(base, slot) for slot in _SLOTS}
    for key, slot in CC_KEY_TO_SLOT.items():
        if key not in overrides:
            continue
        raw = overrides[key]
        colour = _parse_colour(raw)
        if colour is None:
            notes.append(
                f'Theme "{slug}": "{_safe_text(key, 40)}" is not a colour ({_safe_text(raw, 40)})'
            )
            continue
        slots[slot] = colour

    unknown = [key for key in overrides if key not in CC_KEY_TO_SLOT]
    if len(unknown) > MAX_OVERRIDE_KEYS:
        notes.append(
            f'Theme "{slug}": more than {MAX_OVERRIDE_KEYS} colour keys; the rest are ignored'
        )
        unknown = unknown[:MAX_OVERRIDE_KEYS]
    for key in unknown:
        notes.append(f'Theme "{slug}": key "{_safe_text(key, 40)}" has no Ziro equivalent')

    # A top-level key we do not know is ignored (the colour table is the whole
    # contract), but it is reported: a strict parse never hides what it saw.
    for key in data:
        if key not in ("name", "base", "overrides"):
            notes.append(f'Theme "{slug}": key "{_safe_text(key, 40)}" has no Ziro equivalent')

    notes.extend(_guard_contrast(slots, base, slug))
    palette = replace(base, name=theme_id, label=label, **slots)
    return palette, notes


def _label(data: object, stem: str) -> str:
    """The display label of a theme: the JSON ``name`` (a non-empty string) or
    the file stem. Control characters are dropped and the length is capped."""
    name = data.get("name") if isinstance(data, dict) else None
    label = name if isinstance(name, str) and name.strip() else stem
    return _CONTROL_RE.sub("", label).strip()[:MAX_LABEL_CHARS]


def _plugin_may_contribute(plugin: object) -> bool:
    """Whether a plugin's themes may be offered at all.

    A theme is data, so it needs no consent of its own. A plugin that ships
    code (a hook, a stdio MCP server, a ``bin/``, a monitor) or prompt text
    (an output style) must hold an unbroken trust record before ANY of its
    content is used, and a plugin whose update waits for a new consent stays
    off until it is re-consented.
    """
    from ziro.core import trust
    from ziro.plugins import consent, discovery

    if not consent.plugin_has_dangerous_grants(plugin):  # type: ignore[arg-type]
        return True
    base = discovery._plugin_dir(plugin)  # type: ignore[arg-type]
    if base is None:
        return False
    if plugin.id in discovery._pending_trust_ids():  # type: ignore[attr-defined]
        return False
    return trust.plugin_dangerous_allowed(
        plugin.id, base, headless=False,  # type: ignore[attr-defined]
        entry=getattr(plugin, "trust_entry", None),
    )


def _within_size_cap(plugin: object, rel: str) -> bool:
    """Whether the theme file is small enough to be read. A file that cannot
    be located is not the importer's business any more (the importer caps it
    too), so it passes."""
    from ziro.plugins import discovery

    base = discovery._plugin_dir(plugin)  # type: ignore[arg-type]
    if base is None:
        return True
    try:
        path = (base / rel).resolve()
        if not path.is_relative_to(base.resolve()):
            return False
        size = path.stat().st_size
    except (OSError, ValueError, RuntimeError):
        return True
    return size <= MAX_THEME_BYTES


def plugin_palettes() -> dict[str, Palette]:
    """The palettes of the plugin themes that are available right now.

    ``{}`` when the plugin registry is not built: the paint path must never
    force a plugin scan. Only an ACTIVE plugin offers its themes, and only a
    plugin that may contribute (see :func:`_plugin_may_contribute`) does.
    """
    from ziro.plugins import discovery
    from ziro.plugins.models import add_note

    if discovery._REGISTRY is None:
        return {}
    try:
        active = discovery.effective_active_ids(None)
    except Exception:  # noqa: BLE001 - a broken registry offers no theme
        return {}

    out: dict[str, Palette] = {}
    seen: set[str] = set()
    for plugin in discovery._surface_plugins():
        if plugin.id not in active:
            continue
        if not _plugin_may_contribute(plugin):
            continue
        segment = plugin.id.rsplit("/", 1)[-1] or plugin.id
        for comp in plugin.components:
            if comp.kind != "theme":
                continue
            stem = Path(comp.path).stem
            slug = theme_slug(stem)
            theme_id = f"{segment}:{slug}"
            if theme_id in seen:
                continue  # the first theme of an id wins
            seen.add(theme_id)
            if not _within_size_cap(plugin, comp.path):
                add_note(plugin, f'Theme "{slug}": the file is too large; it is ignored')
                continue
            data = comp.payload.get("config")
            palette, notes = translate_cc_theme(
                data, theme_id=theme_id, slug=slug, label=_label(data, stem)
            )
            for note in notes:
                add_note(plugin, note)
            if palette is not None:
                out[theme_id] = palette
    return out
