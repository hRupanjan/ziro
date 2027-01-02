"""The built-in provider catalog (F61)."""

from __future__ import annotations

import subprocess
import sys
from urllib.parse import urlparse

from ziro.llm.catalog import CATALOG, catalog_entry, catalog_key_names
from ziro.state.env_store import PROVIDER_ENV

_OPENCODE = {"opencode-zen", "opencode-go"}


def test_catalog_rows():
    ids = [row.id for row in CATALOG]
    assert ids == ["openrouter", "anthropic", "openai", "deepseek", "opencode-zen", "opencode-go", "ollama"]
    assert {row.id for row in CATALOG if row.builtin} == set(PROVIDER_ENV)
    for row in CATALOG:
        assert catalog_entry(row.id) is row
        if row.builtin:
            assert row.key_env == PROVIDER_ENV[row.id]["key"]
        assert {other.id for other in CATALOG if row.key_env and other.key_env == row.key_env} == (
            _OPENCODE if row.id in _OPENCODE else {row.id} if row.key_env else set())
        assert row.bearer is (row.id in _OPENCODE)
        assert row.suggested_model == ("deepseek-flash" if row.id == "deepseek" else "")
        assert row.ask_address is (row.id == "ollama")
        assert row.group == ("local" if row.id == "ollama" else "popular")
        for url in (row.base_url, row.key_url, row.check, row.models_url):
            if urlparse(url).netloc:
                assert url == "http://127.0.0.1:11434/v1" if row.id == "ollama" else url.startswith("https://")
    assert catalog_entry("DeepSeek") is None


def test_keyless_rows_have_no_key_name():
    assert [row.id for row in CATALOG if row.sign_in == "none"] == ["ollama"]
    assert [row.id for row in CATALOG if not row.key_env] == ["ollama"]
    assert catalog_key_names() == {
        "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY"}


def test_catalog_imports_no_config_and_no_sdk():
    probe = ("import sys, ziro.llm.catalog\n"
             "print([m for m in ('ziro.core.config', 'httpx', 'langchain_core', 'openai', 'anthropic')"
             " if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
