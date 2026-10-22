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
- a colour must be a hex value (a regex; a colour NAME is refused because Textual
  and Rich read it differently, so its contrast cannot be measured), and it must parse
  in both renderers (Textual and Rich);
- the file size, the key count and the label length are capped;
- a palette can never make the text unreadable: every surface/foreground pair
  the TUI paints on the approval, the consent and the error screens is
  measured (WCAG AA: 4.5:1 for text, 3:1 for a border or a large bold
  title), and a pair that misses its bar falls back to the built-in palette's
  colour, to its text colour, or to black or white. The guard is closed under
  its own rule: it re-checks every pair after a fallback, and a palette that
  still misses one is not shipped.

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

# The colour shapes we accept: a hex value. A NAME is only recognised to give a better note. Anything else is
# refused before it reaches a renderer.
_HEX_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _-]{0,31}$")

# ---------------------------------------------------------------------------
# The contrast guard (a palette can never make a security prompt unreadable)
# ---------------------------------------------------------------------------

# The WCAG bars: 4.5:1 for text a human has to read, 3:1 for a UI component (a
# hairline, a border) or large bold text that only has to be perceivable.
TEXT_MIN = 4.5
UI_MIN = 3.0

# Every surface/foreground pair the TUI paints on the screens that must never
# be unreadable: the F06 approval modal, the consent screens, the error line,
# the input line and the muted meta text. The pairs are read off
# ``ziro_cli/tui/styles.tcss``:
#
#   #modal { background: $surface; }      #reason { color: $foreground; }
#   #detail { color: $secondary; }        .modal-title { color: $primary; }
#   .modal-hint { color: $text-muted; }   #prompt { background: $surface; }
#   #footer { background: $panel; color: $text-muted; }
#   #ucfg-error { color: $error; }
#
# A pair is (the foreground slot, the background slot, the minimum ratio).
# A plugin theme can only move the BACKGROUND (the D55 table has no surface
# and no panel key), so the background is the one surface a hostile theme can
# flip - and a flip is refused (see :func:`_guard_contrast`).
CONTRAST_PAIRS: tuple[tuple[str, str, float], ...] = (
    # The app body, the modal body and the side pane.
    ("foreground", "background", TEXT_MIN),
    ("foreground", "surface", TEXT_MIN),
    ("foreground", "panel", TEXT_MIN),
    # The payload of a permission ask (the git status / diff --stat).
    ("secondary", "surface", TEXT_MIN),
    ("secondary", "panel", UI_MIN),
    ("secondary", "background", UI_MIN),
    # The hint line of the modal and the footer.
    ("muted", "surface", TEXT_MIN),
    ("muted", "panel", TEXT_MIN),
    ("muted", "background", TEXT_MIN),
    # The error line of the plugin config modal.
    ("error", "surface", TEXT_MIN),
    ("error", "panel", TEXT_MIN),
    ("error", "background", TEXT_MIN),
    # The accent: a border, a highlight and the BOLD modal title (large text).
    ("primary", "surface", UI_MIN),
    ("primary", "panel", UI_MIN),
    ("primary", "background", UI_MIN),
)

# The slots a palette paints as a foreground, in the order they are repaired.
_TEXT_SLOTS: tuple[str, ...] = ("foreground", "primary", "secondary", "muted", "error")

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
    """The colour as a renderer-safe string, or None when it is not a HEX colour.

    A colour NAME is refused: ``red`` is ``#FF0000`` to Textual and an ANSI
    palette entry (whatever the terminal makes of it) to Rich, so its contrast
    cannot be measured for both renderers. A hex value is the same in both."""
    if not isinstance(value, str):
        return None
    if not _HEX_RE.match(value):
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
    """The WCAG contrast ratio of two colours (1.0 means identical).

    A plugin colour is a HEX value (see :func:`_parse_colour`), which Textual (the
    TUI) and Rich (the plain REPL) paint identically, so one colour model measures
    what both renderers show."""
    f, b = _rgb(fg), _rgb(bg)
    if f is None or b is None:
        return 0.0
    lf, lb = _luminance(f), _luminance(b)
    hi, lo = max(lf, lb), min(lf, lb)
    return (hi + 0.05) / (lo + 0.05)


def contrast_failures(
    palette: Palette, base: Palette | None = None
) -> list[tuple[str, str, float, float]]:
    """The pairs of a palette that miss their floor.

    Every entry is ``(the foreground slot, the background slot, the ratio, the
    ratio it needs)``. An empty list means the palette is readable everywhere
    the TUI paints it (the approval modal, the consent screens, the error line,
    the input line and the muted meta text).

    With a ``base`` palette the floor of a pair the theme kept is the built-in
    palette's own level (a theme is never LESS readable than Ziro itself); a
    pair the theme moved is held to the WCAG bar. Without a base palette every
    pair is held to the bar."""
    out: list[tuple[str, str, float, float]] = []
    for fg, bg, need in CONTRAST_PAIRS:
        floor = need if base is None else _palette_floor(palette, base, fg, bg, need)
        ratio = contrast_ratio(getattr(palette, fg), getattr(palette, bg))
        if ratio < floor:
            out.append((fg, bg, ratio, floor))
    return out


def _palette_floor(
    palette: Palette, base: Palette, fg: str, bg: str, need: float
) -> float:
    """The ratio one pair of a FINAL palette has to reach.

    A slot the theme moved away from the built-in one is the theme's own
    colour, so it is held to the WCAG bar; a pair the theme kept holds the
    built-in palette's own level (the shipped design is the reference there)."""
    if (
        getattr(palette, fg) != getattr(base, fg)
        or getattr(palette, bg) != getattr(base, bg)
    ):
        return need
    return min(need, contrast_ratio(getattr(base, fg), getattr(base, bg)))


def min_contrast_ratio(palette: Palette) -> float:
    """The worst contrast of a palette over the pairs the TUI paints."""
    ratios = [
        contrast_ratio(getattr(palette, fg), getattr(palette, bg))
        for fg, bg, _ in CONTRAST_PAIRS
    ]
    return min(ratios) if ratios else 0.0


def _floor(
    slots: dict[str, str], base: Palette, fg: str, bg: str, need: float, value: str | None = None
) -> float:
    """The ratio one pair has to reach, judged on the palette AS IT WOULD BE.

    This is :func:`_palette_floor` on the slot values (``value`` is a candidate
    for the foreground), so the repair and the public :func:`contrast_failures`
    use one rule: a pair whose colours differ from the built-in ones (the plugin
    chose them, or a repair did) has to reach the WCAG bar; a pair that still
    holds the built-in colours keeps the built-in palette's own level (the
    shipped design is the reference there, so a plugin palette is never LESS
    readable than Ziro itself)."""
    colour = slots[fg] if value is None else value
    if colour != getattr(base, fg) or slots[bg] != getattr(base, bg):
        return need
    return min(need, contrast_ratio(getattr(base, fg), getattr(base, bg)))


def _slot_pairs(slot: str) -> tuple[tuple[str, float], ...]:
    """The (background slot, minimum ratio) pairs one foreground slot paints."""
    return tuple((bg, need) for fg, bg, need in CONTRAST_PAIRS if fg == slot)


def _slot_failures(
    slots: dict[str, str],
    base: Palette,
    slot: str,
    value: str | None = None,
) -> list[tuple[str, float]]:
    """The pairs of one slot that miss their floor (with an optional candidate
    value instead of the slot's own)."""
    colour = slots[slot] if value is None else value
    return [
        (bg, _floor(slots, base, slot, bg, need, value))
        for bg, need in _slot_pairs(slot)
        if contrast_ratio(colour, slots[bg]) < _floor(slots, base, slot, bg, need, value)
    ]


def _palette_failures(slots: dict[str, str], base: Palette) -> list[str]:
    """The text slots of the FINAL palette that still miss a floor (the same
    rule as :func:`contrast_failures`, on the slot values)."""
    return [slot for slot in _TEXT_SLOTS if _slot_failures(slots, base, slot)]


def _repair_candidates(base: Palette, slot: str) -> tuple[tuple[str, str], ...]:
    """The colours a failing slot may fall back to, best first.

    The built-in palette's own colour keeps the shipped design; the built-in
    detail colour and the built-in text colour keep the theme readable without
    inventing a hue; black and white are the last resort (one of them reads
    on every surface, so a slot is never left unreadable)."""
    default = getattr(base, slot)
    out: list[tuple[str, str]] = [(default, "the default colour")]
    for value, why in (
        (base.secondary, "a more readable default colour"),
        (base.foreground, "the default text colour"),
        ("#000000", "black"),
        ("#FFFFFF", "white"),
    ):
        if value != default and value not in [v for v, _ in out]:
            out.append((value, why))
    return tuple(out)


def _repair_slots(
    slots: dict[str, str],
    base: Palette,
    slug: str,
    notes: list[str],
) -> bool:
    """Make every pair of the palette readable, in place.

    A candidate is judged on the palette it would produce (see :func:`_floor`),
    so a slot repaired to a fallback is held to the same bar the finished
    palette is checked against. Returns False when a slot cannot be repaired
    against the CURRENT surfaces (which happens when the surfaces disagree in
    polarity: no single foreground reads on both a near-black and a near-white
    surface)."""
    ok = True
    for slot in _TEXT_SLOTS:
        failing = _slot_failures(slots, base, slot)
        if not failing:
            continue
        surface = failing[0][0]
        for value, why in _repair_candidates(base, slot):
            if _slot_failures(slots, base, slot, value):
                continue
            slots[slot] = value
            notes.append(
                f'Theme "{slug}": "{slot}" is too low contrast on the {surface}; '
                f"using {why}"
            )
            break
        else:
            ok = False
    return ok


def _guard_contrast(
    slots: dict[str, str], base: Palette, slug: str
) -> list[str]:
    """Keep every pair the TUI paints readable.

    A palette is DATA, but it still paints the consent and the approval
    screens: a theme that hid the text (or the error colour) on the surface
    would make a security prompt unreadable BY DESIGN. Every slot that misses
    its floor falls back to the built-in palette's colour, then to a more
    readable built-in colour, then to black or white.

    The guard is CLOSED under its own rule: after the repair it judges the FINAL
    palette (:func:`_palette_failures`, the rule of :func:`contrast_failures`),
    and a palette that still misses a floor is not shipped; it falls back to the
    built-in colours. A background of the opposite polarity (the one surface a
    plugin theme can move) is refused, because no single foreground reads on
    both a flipped background and the base's surface.
    """
    notes: list[str] = []
    original = dict(slots)
    first: list[str] = []
    if _repair_slots(slots, base, slug, first) and not _palette_failures(slots, base):
        notes.extend(first)
        return notes
    # The surfaces disagree: the background was flipped against the base's
    # surface and panel. Refuse the flip (the built-in background is kept) and
    # repair again from the untouched palette. The notes of the failed pass
    # are dropped: that pass is undone.
    if slots["background"] != base.background:
        slots.clear()
        slots.update(original)
        slots["background"] = base.background
        notes.append(
            f'Theme "{slug}": the background is unreadable with the text; '
            "using the default background"
        )
        if _repair_slots(slots, base, slug, notes) and not _palette_failures(slots, base):
            return notes
    # Last resort: the built-in palette, with every slot that still misses
    # its floor replaced by the built-in text colour (which reads everywhere).
    for slot in _SLOTS:
        slots[slot] = getattr(base, slot)
    for slot in _TEXT_SLOTS:
        if _slot_failures(slots, base, slot):
            slots[slot] = base.foreground
    notes.append(
        f'Theme "{slug}": the colours could not be made readable; '
        "using the default palette"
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
            if isinstance(raw, str) and _NAME_RE.match(raw):
                notes.append(
                    f'Theme "{slug}": "{_safe_text(key, 40)}" is a colour name '
                    f'({_safe_text(raw, 40)}); use a hex colour (#RRGGBB)'
                )
            else:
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


def _ledger_stamp() -> object:
    """The install ledger's stamp: a plugin whose update waits for a new
    consent (``pending_trust``) is held back, and the ledger says so."""
    try:
        from ziro.plugins import installer

        return installer._ledger_path().stat().st_mtime_ns
    except OSError:
        return None


def _palette_cache_key(active: set[str]) -> tuple[object, ...]:
    """The key of the plugin-palette cache.

    It holds everything that can change the answer: the plugin registry (a
    reload builds a new one), the active set, the trust revision (a grant or a
    revoke), the strict-security flag (it makes every code-shipping plugin
    inert, so its themes go with it) and the install ledger (a plugin waiting
    for a consent)."""
    from ziro.core import trust
    from ziro.plugins import discovery

    return (
        discovery._REGISTRY,
        tuple(sorted(active)),
        trust.trust_revision(),
        trust.strict_security(),
        _ledger_stamp(),
    )


# The plugin palettes are cached per registry generation. The theme picker of
# the wizard resolves a theme on every highlight change, and a discovery that
# re-walked the plugin trees (the trust check of a plugin that ships code
# hashes its tree) would cost milliseconds on the UI thread.
_PALETTE_CACHE: dict[tuple[object, ...], dict[str, Palette]] = {}


def plugin_palettes() -> dict[str, Palette]:
    """The palettes of the plugin themes that are available right now.

    ``{}`` when the plugin registry is not built: the paint path must never
    force a plugin scan. Only an ACTIVE plugin offers its themes, and only a
    plugin that may contribute (see :func:`_plugin_may_contribute`) does.

    The answer is cached per registry generation (see
    :func:`_palette_cache_key`), so a hot path (the wizard's theme picker)
    never re-walks the plugin trees.
    """
    from ziro.plugins import discovery
    from ziro.plugins.models import add_note

    if discovery._REGISTRY is None:
        return {}
    try:
        active = discovery.effective_active_ids(None)
    except Exception:  # noqa: BLE001 - a broken registry offers no theme
        return {}

    key = _palette_cache_key(active)
    cached = _PALETTE_CACHE.get(key)
    if cached is not None:
        return dict(cached)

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
    if len(_PALETTE_CACHE) > 32:
        _PALETTE_CACHE.clear()
    _PALETTE_CACHE[key] = out
    return dict(out)
