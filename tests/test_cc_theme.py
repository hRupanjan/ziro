"""Claude Code plugin themes as read-only Ziro palettes (D55, D90, D91).

A plugin theme is DATA: a JSON file of colours. The tests pin the mapping
table, the strictness of the parse, the gates that decide which plugin themes
are offered at all, and the contrast guard that keeps the consent and approval
screens readable.
"""

from __future__ import annotations

import json
from pathlib import Path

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
    assert 'Theme "sunset": "error" is not a colour (nope)' in notes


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


def test_a_named_colour_is_accepted():
    from ziro_cli.tui.cc_theme import translate_cc_theme
    pal, notes = translate_cc_theme({"overrides": {"claude": "red"}}, theme_id="p:x", slug="x", label="x")
    assert pal is not None and pal.primary == "red"
    assert notes == []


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
    from ziro_cli.tui.cc_theme import LIGHT_BASE, min_contrast_ratio
    from ziro_cli.tui.theme import BUILTIN_CARBON, BUILTIN_ZIRO

    for pal in (BUILTIN_ZIRO, BUILTIN_CARBON, LIGHT_BASE):
        assert min_contrast_ratio(pal) >= 2.0


# ---------------------------------------------------------------------------
# The gates: which plugin themes are offered at all
# ---------------------------------------------------------------------------


def test_a_disabled_plugin_offers_no_theme(tmp_path, monkeypatch):
    from ziro_cli.tui.cc_theme import plugin_palettes

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
    monkeypatch.setattr(discovery, "load_enabled_state", lambda: {"local/tp": False})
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
    from ziro_cli.tui.cc_theme import plugin_palettes

    p = _theme_plugin(tmp_path)
    _registry(monkeypatch, p)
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
