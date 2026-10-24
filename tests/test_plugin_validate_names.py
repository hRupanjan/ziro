from pathlib import Path

import pytest

from ziro.plugins.validate import ValidationReport, check_name, overall

RESERVED = "is reserved: it passes as one of Anthropic's own"
READS_AS = "reads as one of Anthropic's own"


def _msgs(findings, level):
    return [f.message for f in findings if f.level == level]


@pytest.mark.parametrize("name", [
    "claude", "Anthropic", "anthropics", "claude-code", "claude-mods", "claude-mem",
    "anthropic-tools", "anthropics-kit", "cc-plugin-x", "Claude_Code", "claude--code",
    "official-claude", "my-anthropic-official", "claude.official",
])
def test_reserved_names_are_errors(name):
    assert f'Plugin name "{name}" {RESERVED}' in _msgs(check_name(name), "error")


@pytest.mark.parametrize("name", ["my-claude-helper", "tools-for-anthropic", "bridge-anthropics"])
def test_brand_word_elsewhere_warns(name):
    findings = check_name(name)
    assert _msgs(findings, "error") == []
    assert _msgs(findings, "warning") == [f'Plugin name "{name}" {READS_AS}']


def test_clean_name_has_no_findings():
    assert check_name("feature-dev") == []


@pytest.mark.parametrize("name", ["has space", "a@b", "a:b", "a/b", "a\\b", "tab\tname", "bidi‮name", "nul\x00x"])
def test_forbidden_characters_are_errors(name):
    msg = (f'Plugin name "{name}" must not contain spaces, "@", ":", path separators, '
           "control or bidi characters")
    assert msg in _msgs(check_name(name), "error")


def test_empty_name_is_error():
    assert _msgs(check_name("   "), "error") == ["Plugin name is empty"]


def test_non_kebab_warns():
    assert _msgs(check_name("FeatureDev"), "warning") == [
        'Plugin name "FeatureDev" is not kebab-case (lowercase letters, digits and single hyphens)']


def test_marketplace_own_name_skips_reserved_rule():
    assert check_name("claude-plugins-official", what="Marketplace", reserved=False) == []
    assert _msgs(check_name("Bad Name", what="Marketplace", reserved=False), "warning") == [
        'Marketplace name "Bad Name" is not kebab-case (lowercase letters, digits and single hyphens)']


def test_report_dedupes_and_results():
    r = ValidationReport(kind="plugin", path=Path("."))
    r.add("warning", "w"); r.add("warning", "w"); r.add("error", "w"); r.add("note", "n")
    assert (r.warnings, r.errors, r.notes) == (["w"], [], ["n"])
    assert r.result() == "passed_with_warnings" and r.result(strict=True) == "failed"
    r.add("error", "e")
    assert r.result() == "failed"
    clean = ValidationReport(kind="marketplace", path=Path("."))
    assert overall([clean]) == "passed" and overall([clean, r]) == "failed" and overall([]) == "passed"


def test_rules_come_from_the_vendor_policy(monkeypatch):
    from ziro.plugins import validate
    from ziro.plugins.vendor_policy import ReservedPluginNames, load_vendor_policy
    custom = load_vendor_policy().model_copy(update={"reserved_plugin_names": ReservedPluginNames(
        error_prefixes=("acme-",), error_exact=frozenset({"acme"}), official_with=frozenset({"acme"}),
        warning_words=frozenset({"acme"}))})
    monkeypatch.setattr(validate, "load_vendor_policy", lambda: custom)
    from ziro.plugins import vendor_policy
    monkeypatch.setattr(vendor_policy, "load_vendor_policy", lambda: custom)  # the shared rule reads it here
    assert _msgs(check_name("acme-tools"), "error") == [f'Plugin name "acme-tools" {RESERVED}']
    assert _msgs(check_name("official-acme"), "error") == [f'Plugin name "official-acme" {RESERVED}']
    assert _msgs(check_name("my-acme-kit"), "warning") == [f'Plugin name "my-acme-kit" {READS_AS}']
    assert check_name("claude-code") == []          # nothing hardcoded in validate.py
