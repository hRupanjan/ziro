"""Update-check logic: opt-out, source-checkout, TTL cache, version compare."""

from __future__ import annotations

import json
import time

import pytest

from ziro.core import update_check as uc


@pytest.fixture(autouse=True)
def _cache(tmp_path, monkeypatch):
    """Isolate the on-disk cache per test."""
    monkeypatch.setattr(uc, "_CACHE_PATH", tmp_path / "update_check.json")
    monkeypatch.delenv(uc._OPT_OUT_ENV, raising=False)


def _wire(monkeypatch, *, installed, latest):
    monkeypatch.setattr(uc, "_installed", lambda: installed)
    monkeypatch.setattr(uc, "_fetch_latest", lambda: latest)


def test_newer_release_returns_info(monkeypatch):
    _wire(monkeypatch, installed="0.2.5", latest="0.3.0")
    info = uc.check_for_update()
    assert info is not None
    assert info.latest == "0.3.0"
    assert info.short_latest == "v0.3.0"


def test_up_to_date_returns_none(monkeypatch):
    _wire(monkeypatch, installed="0.3.0", latest="0.3.0")
    assert uc.check_for_update() is None


def test_dev_below_final_is_an_update(monkeypatch):
    # packaging.version, not string compare: 0.2.5.dev1 < 0.2.5.
    _wire(monkeypatch, installed="0.2.5.dev1", latest="0.2.5")
    assert uc.check_for_update() is not None


def test_opt_out_env_skips(monkeypatch):
    monkeypatch.setenv(uc._OPT_OUT_ENV, "1")
    _wire(monkeypatch, installed="0.2.5", latest="0.3.0")
    assert uc.check_for_update() is None


def test_source_checkout_skips(monkeypatch):
    # No installed dist (PackageNotFoundError path) → never fetches, never nags.
    _wire(monkeypatch, installed=None, latest="99.0.0")
    assert uc.check_for_update() is None


def test_offline_fetch_returns_none(monkeypatch):
    _wire(monkeypatch, installed="0.2.5", latest=None)
    assert uc.check_for_update() is None


def test_fresh_cache_skips_network(tmp_path, monkeypatch):
    uc._CACHE_PATH.write_text(json.dumps({"latest": "0.3.0"}), encoding="utf-8")
    monkeypatch.setattr(uc, "_installed", lambda: "0.2.5")

    def _boom():
        raise AssertionError("fetch called despite a fresh cache")

    monkeypatch.setattr(uc, "_fetch_latest", _boom)
    assert uc.check_for_update().latest == "0.3.0"


def test_stale_cache_refetches(tmp_path, monkeypatch):
    uc._CACHE_PATH.write_text(json.dumps({"latest": "0.2.5"}), encoding="utf-8")
    old = time.time() - (uc._CACHE_TTL_S + 10)
    import os

    os.utime(uc._CACHE_PATH, (old, old))
    _wire(monkeypatch, installed="0.2.5", latest="0.4.0")
    assert uc.check_for_update().latest == "0.4.0"


def test_upgrade_argv_targets_shared_index(monkeypatch):
    from ziro_cli.cli import upgrade

    argv = upgrade.upgrade_argv()
    assert argv[:5] == [__import__("sys").executable, "-m", "pip", "install", "--upgrade"]
    assert argv[-1] == "ziro"
    # Plain PyPI unless asked: a test build must never reach a normal upgrade.
    assert uc.PYPI_HOST == "pypi.org"
    assert not any("test.pypi.org" in a for a in argv)
    # test.pypi host → prod PyPI is the ONLY index; TestPyPI may serve just our
    # own project pages, so a squatted dependency there can never be resolved.
    monkeypatch.setattr(upgrade, "PYPI_HOST", "test.pypi.org")
    argv = upgrade.upgrade_argv()
    assert "--extra-index-url" not in argv
    assert argv[argv.index("--index-url") + 1] == "https://pypi.org/simple/"
    links = [argv[i + 1] for i, a in enumerate(argv) if a == "--find-links"]
    assert links == [
        "https://test.pypi.org/simple/ziro/",
        "https://test.pypi.org/simple/ziro-core/",
    ]
    # A custom release host serves our pages from that host, not TestPyPI.
    monkeypatch.setattr(upgrade, "PYPI_HOST", "pypi.example.com")
    assert "https://pypi.example.com/simple/ziro/" in upgrade.upgrade_argv()
    monkeypatch.setattr(upgrade, "PYPI_HOST", "pypi.org")
    assert "--find-links" not in upgrade.upgrade_argv()
