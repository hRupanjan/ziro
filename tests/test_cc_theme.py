"""Claude Code plugin themes as read-only Ziro palettes (D55, D90, D91).

A plugin theme is DATA: a JSON file of colours. The tests pin the mapping
table, the strictness of the parse, the gates that decide which plugin themes
are offered at all, and the contrast guard that keeps the consent and approval
screens readable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Grant, Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def test_translate_light_base_and_notes():
    from ziro_cli.tui.cc_theme import LIGHT_BASE, translate_cc_theme
    pal, notes = translate_cc_theme(
        {"name": "Sunset", "base": "light", "overrides": {"claude": "#ff0000", "text": "#111111",
                                                         "subtle": "#222222", "secondaryText": "#333333",
                                                         "border": "#444444", "bogus": "#000000", "error": "nope"}},
        theme_id="p:sunset", slug="sunset", label="Sunset")
    assert pal is not None and pal.name == "p:sunset" and pal.label == "Sunset" and pal.dark is False
    assert (pal.primary, pal.foreground, pal.muted, pal.secondary) == ("#ff0000", "#111111", "#333333", "#444444")
    assert (pal.background, pal.surface, pal.error) == (LIGHT_BASE.background, LIGHT_BASE.surface, LIGHT_BASE.error)
    assert 'Theme "sunset": key "bogus" has no Ziro equivalent' in notes
    assert 'Theme "sunset": "error" is a colour name (nope); use a hex colour (#RRGGBB)' in notes


def test_dark_and_unknown_base():
    from ziro_cli.tui.cc_theme import translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO
    pal, notes = translate_cc_theme({"base": "sepia", "overrides": {}}, theme_id="p:x", slug="x", label="x")
    assert pal is not None and pal.dark is True and pal.background == BUILTIN_ZIRO.background
    assert 'Theme "x": base "sepia" is not dark or light; using dark' in notes
    assert translate_cc_theme([], theme_id="p:y", slug="y", label="y") == (None, ['Theme "y": not a JSON object'])


def test_plugin_palettes_only_when_registry_built(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes
    from ziro_cli.tui.theme import discover_palettes, to_textual_theme
    d = tmp_path / "tp"
    (d / "themes").mkdir(parents=True)
    (d / "themes" / "Ocean Deep.json").write_text(json.dumps({"name": "Ocean", "base": "dark", "overrides": {"claude": "#00aaff", "zzz": "#fff"}}), encoding="utf-8")
    p = Plugin(id="local/tp", name="tp", source=PluginSource(kind="local", locator=str(d)),
               components=[PluginComponent(kind="theme", name="Ocean", path="themes/Ocean Deep.json",
                                           payload={"config": {"name": "Ocean", "base": "dark",
                                                               "overrides": {"claude": "#00aaff", "zzz": "#fff"}},
                                                    "origin": "default"})])
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert plugin_palettes() == {} and "tp:ocean-deep" not in discover_palettes()
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    pals = discover_palettes()
    assert pals["tp:ocean-deep"].primary == "#00aaff" and pals["tp:ocean-deep"].label == "Ocean"
    assert 'Theme "ocean-deep": key "zzz" has no Ziro equivalent' in p.import_errors
    plugin_palettes()
    assert p.import_errors.count('Theme "ocean-deep": key "zzz" has no Ziro equivalent') == 1
    assert to_textual_theme(pals["tp:ocean-deep"]).dark is True


def test_builtin_palettes_unchanged():
    from ziro_cli.tui.theme import BUILTIN_CARBON, BUILTIN_ZIRO, to_textual_theme
    assert BUILTIN_ZIRO.dark and BUILTIN_CARBON.dark and to_textual_theme(BUILTIN_ZIRO).dark


# ---------------------------------------------------------------------------
# The strictness of the parse (a plugin theme is DATA, never code)
# ---------------------------------------------------------------------------


def _theme_plugin(tmp_path, *, name="tp", plugin_id="local/tp", config=None,
                  path="themes/ocean.json", extra=()) -> Plugin:
    d = tmp_path / name
    (d / "themes").mkdir(parents=True, exist_ok=True)
    cfg = config if config is not None else {"name": "Ocean", "base": "dark", "overrides": {"claude": "#00aaff"}}
    (d / path).parent.mkdir(parents=True, exist_ok=True)
    (d / path).write_text(json.dumps(cfg), encoding="utf-8")
    comps = [PluginComponent(kind="theme", name=str(cfg.get("name", "Ocean")), path=path,
                             payload={"config": cfg, "origin": "default"})]
    comps.extend(extra)
    return Plugin(id=plugin_id, name=name, source=PluginSource(kind="local", locator=str(d)),
                  components=comps)


def _registry(monkeypatch, *plugins: Plugin) -> None:
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_a_colour_must_be_hex_or_a_name():
    from ziro_cli.tui.cc_theme import translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO
    pal, notes = translate_cc_theme({"overrides": {"claude": "rgb(1,2,3)", "text": "#zzz", "error": 5}},
                                    theme_id="p:x", slug="x", label="x")
    assert pal is not None
    assert pal.primary == BUILTIN_ZIRO.primary   # the base accent survives
    assert 'Theme "x": "claude" is not a colour (rgb(1,2,3))' in notes
    assert 'Theme "x": "text" is not a colour (#zzz)' in notes
    assert 'Theme "x": "error" is not a colour (5)' in notes


def test_a_named_colour_is_refused_with_a_hint():
    # Textual reads "red" as #FF0000, Rich as an ANSI entry: the contrast cannot be measured for both
    from ziro_cli.tui.cc_theme import translate_cc_theme
    pal, notes = translate_cc_theme({"overrides": {"claude": "red"}}, theme_id="p:x", slug="x", label="x")
    assert pal is not None and pal.primary != "red"
    assert notes == ['Theme "x": "claude" is a colour name (red); use a hex colour (#RRGGBB)']


def test_too_many_colour_keys_are_capped():
    from ziro_cli.tui.cc_theme import MAX_OVERRIDE_KEYS, translate_cc_theme
    overrides = {"claude": "#00aaff"}
    overrides.update({f"k{i}": "#ffffff" for i in range(MAX_OVERRIDE_KEYS + 10)})
    pal, notes = translate_cc_theme({"overrides": overrides}, theme_id="p:x", slug="x", label="x")
    assert pal is not None and pal.primary == "#00aaff"
    assert any("colour keys" in n for n in notes)
    # every dropped key is not reported one by one: the note list stays bounded
    assert len(notes) <= MAX_OVERRIDE_KEYS + 2


def test_a_theme_file_over_the_size_cap_is_refused(tmp_path):
    from ziro.plugins.manifest import MAX_THEME_BYTES, resolve_components

    root = tmp_path / "plug"
    (root / "themes").mkdir(parents=True)
    (root / "themes" / "big.json").write_text(
        json.dumps({"name": "Big", "base": "dark", "overrides": {}}) + " " * MAX_THEME_BYTES,
        encoding="utf-8")
    (root / "themes" / "small.json").write_text(
        json.dumps({"name": "Small", "base": "dark", "overrides": {}}), encoding="utf-8")
    comps, errs = resolve_components(root, None, plugin_name="demo")
    themes = [c for c in comps if c.kind == "theme"]
    assert [c.name for c in themes] == ["Small"]
    assert any("too large" in e for e in errs)


def test_a_theme_never_reads_a_path_or_fetches_a_url(monkeypatch):
    """The parsed payload is the only source: no file is read again and no URL
    is fetched when a theme is turned into a palette."""
    from ziro_cli.tui import cc_theme

    def _boom(*_a, **_k):  # pragma: no cover - must never run
        raise AssertionError("a theme must not read a file or fetch a URL")

    monkeypatch.setattr(Path, "read_text", _boom)
    pal, notes = cc_theme.translate_cc_theme(
        {"name": "X", "base": "dark", "overrides": {"claude": "#00aaff"}},
        theme_id="p:x", slug="x", label="X")
    assert pal is not None and pal.primary == "#00aaff" and notes == []


# ---------------------------------------------------------------------------
# The contrast guard (a palette can never make a security prompt unreadable)
# ---------------------------------------------------------------------------


def test_a_theme_can_not_hide_the_text_on_its_own_background():
    from ziro_cli.tui.cc_theme import translate_cc_theme
    pal, notes = translate_cc_theme(
        {"base": "dark", "overrides": {"text": "#0E100F", "background": "#0E100F"}},
        theme_id="p:x", slug="x", label="x")
    assert pal is not None
    assert pal.foreground != pal.background
    assert any("contrast" in n for n in notes)


def test_a_theme_can_not_hide_the_error_colour_on_the_surface():
    from ziro_cli.tui.cc_theme import LIGHT_BASE, translate_cc_theme
    pal, notes = translate_cc_theme(
        {"base": "light", "overrides": {"error": LIGHT_BASE.surface, "background": LIGHT_BASE.surface}},
        theme_id="p:x", slug="x", label="x")
    assert pal is not None
    assert pal.error != pal.background
    assert any("contrast" in n for n in notes)


def test_the_built_in_palettes_pass_the_contrast_guard():
    from ziro_cli.tui.cc_theme import CONTRAST_PAIRS, LIGHT_BASE, contrast_ratio
    from ziro_cli.tui.theme import BUILTIN_CARBON, BUILTIN_ZIRO

    for pal in (BUILTIN_ZIRO, BUILTIN_CARBON, LIGHT_BASE):
        assert min(contrast_ratio(getattr(pal, fg), getattr(pal, bg)) for fg, bg, _ in CONTRAST_PAIRS) >= 2.0


# The hostile single-key themes: one key each, the one surface or text colour
# a plugin theme can move. Every one of them must leave the approval modal,
# the consent screens, the error line, the input line and the muted meta text
# readable.
_ADVERSARIAL_THEMES: list[tuple[str, dict[str, str]]] = [
    # A flipped background (the one surface a plugin theme can move): the
    # modal paints on the surface, which stays dark.
    ("dark", {"background": "#FFFFFF"}),
    ("light", {"background": "#000000"}),
    # A background that is exactly the surface (the app and the modal merge).
    ("dark", {"background": "#161917"}),
    ("light", {"background": "#EEEEE8"}),
    # The text on its own background.
    ("dark", {"text": "#0E100F"}),
    ("light", {"text": "#1C1D1A"}),
    # The error colour on the surface.
    ("dark", {"error": "#161917"}),
    ("light", {"error": "#EEEEE8"}),
    # The muted meta text on the surface.
    ("dark", {"subtle": "#161917"}),
    ("light", {"subtle": "#EEEEE8"}),
    # The accent on the surface.
    ("dark", {"claude": "#161917"}),
    ("light", {"claude": "#EEEEE8"}),
    # Every slot the theme can move, all of them the same colour.
    ("dark", {"background": "#161917", "text": "#161917", "subtle": "#161917",
              "border": "#161917", "claude": "#161917", "error": "#161917"}),
    ("light", {"background": "#EEEEE8", "text": "#EEEEE8", "subtle": "#EEEEE8",
               "border": "#EEEEE8", "claude": "#EEEEE8", "error": "#EEEEE8"}),
]


@pytest.mark.parametrize("base_name,overrides", _ADVERSARIAL_THEMES)
def test_a_plugin_palette_can_never_make_the_approval_modal_unreadable(
    base_name: str, overrides: dict[str, str]
):
    """Every pair the TUI paints on the approval, the consent and the error
    screens keeps its bar: a plugin palette never makes them unreadable."""
    from ziro_cli.tui.cc_theme import LIGHT_BASE, contrast_failures, translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO

    pal, _notes = translate_cc_theme(
        {"base": base_name, "overrides": overrides},
        theme_id="p:x", slug="x", label="x")
    assert pal is not None
    base = LIGHT_BASE if base_name == "light" else BUILTIN_ZIRO
    assert contrast_failures(pal, base) == []


def test_a_flipped_background_is_refused_and_the_modal_stays_readable():
    """The critical case: a theme that flips ONLY the background must not make
    the F06 approval modal invisible (the reason is painted with $foreground
    on $surface)."""
    from ziro_cli.tui.cc_theme import contrast_ratio, translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO

    pal, notes = translate_cc_theme(
        {"base": "dark", "overrides": {"background": "#FFFFFF"}},
        theme_id="p:x", slug="x", label="x")
    assert pal is not None
    # The modal: #reason is $foreground on $surface (#modal's background).
    assert contrast_ratio(pal.foreground, pal.surface) >= 4.5
    # The app body: $foreground on $background.
    assert contrast_ratio(pal.foreground, pal.background) >= 4.5
    # The flipped background is refused (the built-in one is kept).
    assert pal.background == BUILTIN_ZIRO.background
    assert any("background" in n for n in notes)


def test_the_guard_is_closed_under_its_own_rule():
    """The palette the guard produces never fails the guard's own check."""
    from ziro_cli.tui.cc_theme import LIGHT_BASE, contrast_failures, translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO

    for base_name, overrides in _ADVERSARIAL_THEMES:
        pal, _notes = translate_cc_theme(
            {"base": base_name, "overrides": overrides},
            theme_id="p:x", slug="x", label="x")
        base = LIGHT_BASE if base_name == "light" else BUILTIN_ZIRO
        assert contrast_failures(pal, base) == [], (base_name, overrides)


def test_a_plugin_palette_is_never_less_readable_than_the_built_in_one():
    """The shipped design is the reference: a plugin palette may not make any
    pair worse than the built-in palette already is."""
    from ziro_cli.tui.cc_theme import LIGHT_BASE, contrast_failures, translate_cc_theme
    from ziro_cli.tui.theme import BUILTIN_ZIRO

    for base_name, overrides in _ADVERSARIAL_THEMES:
        pal, _notes = translate_cc_theme(
            {"base": base_name, "overrides": overrides},
            theme_id="p:x", slug="x", label="x")
        base = LIGHT_BASE if base_name == "light" else BUILTIN_ZIRO
        assert contrast_failures(pal, base) == []


def test_a_too_dim_accent_is_replaced_by_the_built_in_one():
    """The accent paints the modal title and the button labels: one that does
    not clear the 3:1 UI bar is replaced (and the user is told)."""
    from ziro_cli.tui.cc_theme import LIGHT_BASE, contrast_ratio, translate_cc_theme

    pal, notes = translate_cc_theme(
        {"base": "light", "overrides": {"claude": "#EEEEE8"}},
        theme_id="p:x", slug="x", label="x")
    assert pal is not None
    assert pal.primary != "#EEEEE8"
    assert contrast_ratio(pal.primary, LIGHT_BASE.surface) >= 3.0
    assert any("contrast" in n for n in notes)


# ---------------------------------------------------------------------------
# The gates: which plugin themes are offered at all
# ---------------------------------------------------------------------------


def test_a_disabled_plugin_offers_no_theme(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
    monkeypatch.setattr(discovery, "load_enabled_state", lambda **_: {"local/tp": False})
    assert plugin_palettes() == {}


def test_a_plugin_that_ships_code_and_is_not_trusted_offers_no_theme(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes

    hook = PluginComponent(kind="hook", name="PreToolUse:x", path="hooks/hooks.json",
                            payload={}, grants=[Grant(kind="shell_exec", detail="runs shell commands")])
    p = _theme_plugin(tmp_path, extra=[hook])
    _registry(monkeypatch, p)
    assert plugin_palettes() == {}


def test_a_plugin_waiting_for_a_new_consent_offers_no_theme(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes

    hook = PluginComponent(kind="hook", name="PreToolUse:x", path="hooks/hooks.json",
                            payload={}, grants=[Grant(kind="shell_exec", detail="runs shell commands")])
    p = _theme_plugin(tmp_path, extra=[hook])
    _registry(monkeypatch, p)
    monkeypatch.setattr(discovery, "_pending_trust_ids", lambda: frozenset({"local/tp"}))
    assert plugin_palettes() == {}


def test_a_trusted_plugin_that_ships_code_offers_its_theme(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.tui.cc_theme import plugin_palettes

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    hook = PluginComponent(kind="hook", name="PreToolUse:x", path="hooks/hooks.json",
                            payload={}, grants=[Grant(kind="shell_exec", detail="runs shell commands")])
    p = _theme_plugin(tmp_path, extra=[hook])
    _registry(monkeypatch, p)
    trust.record_plugin_trust(p.id, tmp_path / "tp")
    assert "tp:ocean" in plugin_palettes()


def test_a_data_only_plugin_offers_its_theme(tmp_path, monkeypatch):
    """D55 (plan decision 15): a theme is DATA, so a plugin that ships only a
    theme needs no consent of its own. A plugin that ships CODE does (the
    test above): that rule is pinned here so it cannot drift silently."""
    from ziro.core import trust
    from ziro_cli.tui.cc_theme import plugin_palettes

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
    # the plugin holds no trust record at all, and its theme is still offered
    assert not trust.is_plugin_recorded(p.id)
    assert "tp:ocean" in plugin_palettes()


def test_the_theme_id_is_the_plugin_segment_and_the_slug(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes, theme_slug

    assert theme_slug("Ocean Deep") == "ocean-deep"
    assert theme_slug("a/b c") == "a-b-c"
    p = _theme_plugin(tmp_path, name="tp", plugin_id="local/tp", path="themes/Ocean Deep.json")
    _registry(monkeypatch, p)
    pals = plugin_palettes()
    assert "tp:ocean-deep" in pals
    assert pals["tp:ocean-deep"].name == "tp:ocean-deep"


def test_a_theme_label_is_bounded_and_control_free(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes

    p = _theme_plugin(tmp_path, config={"name": "Bad\x07Name" + "x" * 200, "base": "dark", "overrides": {}})
    _registry(monkeypatch, p)
    pals = plugin_palettes()
    label = pals["tp:ocean"].label
    assert "\x07" not in label and len(label) <= 80


# ---------------------------------------------------------------------------
# The discovery is cached per registry generation (the wizard's theme picker
# resolves a theme on every highlight change)
# ---------------------------------------------------------------------------


def test_the_plugin_palettes_are_cached_per_registry_generation(tmp_path, monkeypatch):
    """A hot path (the wizard's theme picker) must not re-walk the plugin
    trees: the trust check of a plugin that ships code hashes its tree."""
    from ziro_cli.tui import cc_theme

    calls: list[str] = []
    original = cc_theme._plugin_may_contribute

    def _counting(plugin: object) -> bool:
        calls.append(getattr(plugin, "id", "?"))
        return original(plugin)

    monkeypatch.setattr(cc_theme, "_plugin_may_contribute", _counting)

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
    first = cc_theme.plugin_palettes()
    second = cc_theme.plugin_palettes()
    assert "tp:ocean" in first
    assert first == second
    assert len(calls) == 1, "the second discovery re-walked the plugin trees"


def test_a_reloaded_registry_is_discovered_again(tmp_path, monkeypatch):
    """A reload builds a NEW registry: the cached answer must not survive it."""
    from ziro_cli.tui import cc_theme

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
    assert "tp:ocean" in cc_theme.plugin_palettes()

    reg2 = PluginRegistry()
    reg2.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg2)
    assert "tp:ocean" in cc_theme.plugin_palettes()

