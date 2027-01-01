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
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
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
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="openrouter", style="openai",
                                       base_url="x", api_key="k",
                                       extra_headers_json="", models_csv="m")


def test_commit_rejects_bad_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="openai", base_url="x",
                                       api_key="k", extra_headers_json="{bad",
                                       models_csv="m")


def test_commit_rejects_bad_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="bogus", base_url="x",
                                       api_key="k", extra_headers_json="",
                                       models_csv="m")


def test_commit_rejects_empty_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="openai", base_url="x",
                                       api_key="k", extra_headers_json="",
                                       models_csv="  , ,")


def test_commit_registers_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After commit, the label resolves through the real registry in this
    process — no restart needed (the wizard advances straight to the model
    section, which reads the live provider list)."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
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


def _form(label: str, base_url: str) -> None:
    custom.commit_custom_provider(label=label, style="openai", base_url=base_url, api_key="k",
                                  extra_headers_json="", models_csv="m")


def test_form_refuses_a_catalog_id_and_a_shared_key_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    monkeypatch.setattr(custom, "persist_env", lambda updates: None)
    monkeypatch.setattr(custom, "register_custom_providers", lambda providers: None)

    with pytest.raises(ValueError) as exc:
        _form("deepseek", "https://api.deepseek.com/v1")
    assert str(exc.value) == "'deepseek' is in the provider list. Pick it there, or use another name."
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        _form("OpenAI", "https://proxy.example/v1")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        _form("OpenAI", "")
    _form("my-corp", "https://a.example/v1")
    with pytest.raises(ValueError, match="my-corp"):
        _form("my_corp", "https://b.example/v1")
    assert set(custom.load_custom_providers()) == {"my-corp"}

    custom.save_custom_provider("opencode-zen", catalog="opencode-zen", style="anthropic",
                                base_url="https://opencode.ai/inference/anthropic", headers={}, models=["m"])
    _form("OpenCode", "https://opencode.ai/zen/v1")


def test_form_saves_an_existing_entry_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Entries from before the catalog keep working in the form, a clash included."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    monkeypatch.setattr(custom, "persist_env", lambda updates: None)
    monkeypatch.setattr(custom, "register_custom_providers", lambda providers: None)
    for label, url in (("deepseek", "https://api.deepseek.com/v1"), ("OpenAI", "https://proxy.example/v1")):
        custom.save_custom_provider(label, style="openai", base_url=url, headers={}, models=["old"])
        _form(label, url)
        assert custom.load_custom_providers()[label]["models"] == ["m"]


def test_form_shows_a_broken_file_and_saves_no_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    (tmp_path / "custom_providers.json").write_text("{oops", encoding="utf-8")
    saved: list[dict[str, str]] = []
    monkeypatch.setattr(custom, "persist_env", saved.append)
    with pytest.raises(custom.ProvidersFileError):
        _form("acme", "https://api.acme/v1")
    assert saved == []
