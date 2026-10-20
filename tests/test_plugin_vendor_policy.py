"""D102: vendor-specific plugin and marketplace lists live in one bundled data file."""
import importlib.resources
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

import ziro


@pytest.fixture(autouse=True)
def _clear_policy_cache():
    """The loader is cached: every test starts from an empty cache."""
    from ziro.plugins.vendor_policy import load_vendor_policy

    load_vendor_policy.cache_clear()
    yield
    load_vendor_policy.cache_clear()


def test_data_file_ships_inside_the_package():
    assert (importlib.resources.files("ziro.plugins") / "data" / "vendor_policy.yaml").is_file()


def test_loaded_values_are_the_cc_defaults():
    from ziro.plugins.vendor_policy import load_vendor_policy
    vp = load_vendor_policy()
    rp = vp.reserved_plugin_names
    assert rp.error_prefixes == ("claude-", "anthropic-", "anthropics-", "cc-plugin-")
    assert rp.error_exact == frozenset({"claude", "anthropic", "anthropics", "claude-code", "claude-mods"})
    assert rp.official_with == frozenset({"claude", "anthropic"})
    assert rp.warning_words == frozenset({"claude", "anthropic", "anthropics"})
    rm = vp.reserved_marketplace_names
    assert len(rm.names) == 8 and "life-sciences" in rm.names and rm.allowed_github_org == "anthropics"
    assert [(o.name, o.source, o.auto_update) for o in vp.official_marketplaces] == [
        ("claude-plugins-official", "github:anthropics/claude-plugins-official", True),
        ("knowledge-work-plugins", None, False), ("first-party-plugins", None, False)]
    assert load_vendor_policy() is vp


def test_marketplace_rules():
    from ziro.plugins.vendor_policy import load_vendor_policy
    rm = load_vendor_policy().reserved_marketplace_names
    assert rm.is_reserved("Anthropic-Official") and rm.is_reserved("official-claude-tools")
    assert rm.is_reserved("claude-plugins-official") and not rm.is_reserved("acme")
    assert rm.source_allowed("anthropics/claude-plugins-official")
    assert rm.source_allowed("https://github.com/anthropics/skills.git")
    assert rm.source_allowed("git@github.com:Anthropics/x.git")
    assert not rm.source_allowed("https://github.com/evil/x.git") and not rm.source_allowed("anthropics/a/b")


def test_official_auto_update_default():
    from ziro.plugins.vendor_policy import load_vendor_policy
    vp = load_vendor_policy()
    assert vp.official_auto_update("claude-plugins-official") is True
    assert not vp.official_auto_update("knowledge-work-plugins") and not vp.official_auto_update("first-party-plugins")
    assert not vp.official_auto_update("acme")


def test_no_other_module_hardcodes_vendor_lists():
    pattern = re.compile(r"claude-plugins-official|knowledge-work-plugins|first-party-plugins|cc-plugin-|claude-mods|life-sciences")
    root = Path(ziro.__file__).parent
    hits = [str(p) for p in root.rglob("*.py")
            if p.name != "vendor_policy.py" and pattern.search(p.read_text(encoding="utf-8"))]
    assert hits == []


# --- the loader never raises: a broken bundled file fails closed -------------------------------------

def _point_policy_at(monkeypatch, tmp_path, name: str, content: bytes) -> Path:
    """Make the loader read ``content`` instead of the bundled file."""
    from ziro.plugins import vendor_policy

    path = tmp_path / name
    path.write_bytes(content)
    monkeypatch.setattr(vendor_policy, "_policy_resource", lambda: path)
    return path


def test_missing_bundled_file_fails_closed(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    _point_policy_at(monkeypatch, tmp_path, "absent.yaml", b"")
    (tmp_path / "absent.yaml").unlink()
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")
    assert not vp.reserved_marketplace_names.source_allowed("https://github.com/anthropics/x.git")
    assert not vp.official_auto_update("anything")


def test_malformed_bundled_file_fails_closed(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    _point_policy_at(monkeypatch, tmp_path, "bad.yaml", b"reserved_plugin_names: [oops\n")
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")
    assert not vp.reserved_marketplace_names.source_allowed("anthropics/x")


def test_wrong_shaped_bundled_file_fails_closed(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    _point_policy_at(monkeypatch, tmp_path, "shape.yaml", b"reserved_plugin_names: 5\n")
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")


def test_fail_closed_policy_refuses_every_plugin_name():
    from ziro.plugins.vendor_policy import VendorPolicy

    rp = VendorPolicy.fail_closed().reserved_plugin_names
    assert rp.error_prefixes == ("",)  # the empty prefix matches every name
    assert not rp.warning_words


def test_non_utf8_bundled_file_fails_closed(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    _point_policy_at(monkeypatch, tmp_path, "bytes.yaml", b"\xff\xfe reserved: \x00\n")
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")
    with pytest.raises(ValidationError):
        vendor_policy.load_vendor_policy_strict()


def test_an_unexpected_error_fails_closed(monkeypatch):
    """Any error (not only a bad file) must refuse, never crash and never widen."""
    from ziro.plugins import vendor_policy

    def boom() -> object:
        raise TypeError("boom")

    monkeypatch.setattr(vendor_policy, "_policy_resource", boom)
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")
    assert not vp.reserved_marketplace_names.source_allowed("anthropics/x")


def test_the_read_is_bounded(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    # A valid policy padded past the limit: only the size guard can refuse it.
    bundled = (importlib.resources.files("ziro.plugins") / "data" / "vendor_policy.yaml").read_bytes()
    big = bundled + b"\n#" + b"x" * (vendor_policy.MAX_POLICY_BYTES + 16)
    path = _point_policy_at(monkeypatch, tmp_path, "big.yaml", big)
    assert path.stat().st_size > vendor_policy.MAX_POLICY_BYTES
    vp = vendor_policy.load_vendor_policy()  # never raises
    assert vp.reserved_marketplace_names.is_reserved("acme")
    with pytest.raises(ValidationError):
        vendor_policy.load_vendor_policy_strict()


def test_the_strict_loader_reports_a_broken_bundled_file(monkeypatch, tmp_path):
    from ziro.plugins import vendor_policy

    _point_policy_at(monkeypatch, tmp_path, "bad.yaml", b"reserved_plugin_names: 5\n")
    with pytest.raises(ValidationError):
        vendor_policy.load_vendor_policy_strict()

    _point_policy_at(monkeypatch, tmp_path, "absent.yaml", b"")
    (tmp_path / "absent.yaml").unlink()
    with pytest.raises(FileNotFoundError):
        vendor_policy.load_vendor_policy_strict()
