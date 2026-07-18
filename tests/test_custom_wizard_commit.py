"""``commit_custom_provider`` (Task 5): the validate+persist+register helper
the wizard's "+ Add custom…" flow calls — kept a plain function so both the
TUI screen and the console path (Task 6) share it (DRY)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import ziro.llm.custom as custom


def test_commit_custom_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "custom_providers.json"
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    persisted: dict[str, str] = {}
    monkeypatch.setattr(custom, "persist_env",
                         lambda updates: persisted.update(updates), raising=False)
    monkeypatch.setattr(custom, "register_custom_providers", lambda providers: None, raising=False)

    custom.commit_custom_provider(
        label="acme", style="openai", base_url="https://api.acme/v1",
        api_key="sk-acme", extra_headers_json='{"X-Org":"foo"}',
        models_csv="acme-lg, acme-sm")

    data = json.loads(f.read_text("utf-8"))
    assert data["acme"] == {"style": "openai", "base_url": "https://api.acme/v1",
                            "headers": {"X-Org": "foo"}, "models": ["acme-lg", "acme-sm"]}
    assert persisted["ACME_API_KEY"] == "sk-acme"
    assert persisted["ACME_MODEL"] == "acme-lg"


def test_commit_rejects_builtin_label(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="openrouter", style="openai",
                                       base_url="x", api_key="k",
                                       extra_headers_json="", models_csv="m")


def test_commit_rejects_bad_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="openai", base_url="x",
                                       api_key="k", extra_headers_json="{bad",
                                       models_csv="m")


def test_commit_rejects_bad_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="bogus", base_url="x",
                                       api_key="k", extra_headers_json="",
                                       models_csv="m")


def test_commit_rejects_empty_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="openai", base_url="x",
                                       api_key="k", extra_headers_json="",
                                       models_csv="  , ,")


def test_commit_registers_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After commit, the label resolves through the real registry in this
    process — no restart needed (the wizard advances straight to the model
    section, which reads the live provider list)."""
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    monkeypatch.setattr(custom, "persist_env", lambda updates: None, raising=False)

    custom.commit_custom_provider(
        label="zzz-test-live", style="openai", base_url="https://api.zzz/v1",
        api_key="sk-zzz", extra_headers_json="", models_csv="zzz-model")

    import ziro.llm.registry as registry

    try:
        assert "zzz-test-live" in registry.available_providers()
        assert registry.get_provider("zzz-test-live").capabilities.list_models() == ["zzz-model"]
    finally:
        registry._PROVIDERS.pop("zzz-test-live", None)
