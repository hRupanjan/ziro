from __future__ import annotations

import pytest

from ziro.llm import capabilities as caps


@pytest.fixture(autouse=True)
def _reset():
    caps.reset_rejections()
    yield
    caps.reset_rejections()


def test_anthropic_static():
    assert caps.input_modalities("claude-sonnet-5-5", "anthropic") == frozenset({"text", "image", "file"})


@pytest.mark.parametrize("model,expected", [
    ("gpt-4o", {"text", "image", "file"}),
    ("gpt-5.1-mini", {"text", "image", "file"}),
    ("gpt-4o-audio-preview", {"text", "image", "file", "audio"}),
    ("gpt-3.5-turbo", {"text"}),
])
def test_openai_heuristic(model, expected):
    assert caps.input_modalities(model, "openai") == frozenset(expected)


def test_openrouter_from_catalog(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    spec = catalog.ModelSpec(
        id="google/gemini-x", context_length=1, max_completion_tokens=1,
        supported_parameters=frozenset(), input_modalities=frozenset({"text", "image", "video"}),
    )
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: spec if m == "google/gemini-x" else None)
    assert caps.input_modalities("google/gemini-x", "openrouter") == frozenset({"text", "image", "video"})
    assert caps.input_modalities("unknown/model", "openrouter") is None


def test_openrouter_image_param_implies_image(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    spec = catalog.ModelSpec(
        id="a/b", context_length=1, max_completion_tokens=1,
        supported_parameters=frozenset({"image_url"}), input_modalities=frozenset(),
    )
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: spec)
    assert caps.input_modalities("a/b", "openrouter") == frozenset({"image"})


def test_custom_default_text_only_and_configurable():
    from ziro.llm.custom import CustomCapabilities
    plain = CustomCapabilities(label="x", style="openai", base_url="", headers={}, models=[])
    assert plain.input_modalities("m") == frozenset({"text"})
    vision = CustomCapabilities(label="x", style="openai", base_url="", headers={}, models=[],
                                input_modalities=["text", "image"])
    assert vision.input_modalities("m") == frozenset({"text", "image"})


def test_rejection_map_subtracts_kinds():
    caps.mark_rejected("claude-x", "anthropic", {"image"})
    assert caps.input_modalities("claude-x", "anthropic") == frozenset({"text", "file"})
    assert caps.input_modalities("claude-y", "anthropic") == frozenset({"text", "image", "file"})


def test_rejection_on_unknown_model_yields_everything_but_rejected(monkeypatch):
    from ziro.llm.providers.openrouter import catalog
    monkeypatch.setattr(catalog, "get_model_spec", lambda m: None)
    caps.mark_rejected("u/m", "openrouter", {"image", "video"})
    assert caps.input_modalities("u/m", "openrouter") == frozenset({"text", "audio", "file"})


def test_no_model_is_unknown():
    assert caps.input_modalities(None) is None


def test_rejection_normalizes_default_provider(monkeypatch):
    # Marked with provider=None, looked up by the default provider's name (and back).
    from ziro.llm.registry import get_provider
    name = get_provider(None).name
    caps.mark_rejected("m-x", None, {"image"})
    assert "image" not in caps.input_modalities("m-x", name)
    caps.reset_rejections()
    caps.mark_rejected("m-x", name, {"image"})
    assert "image" not in caps.input_modalities("m-x", None)


def test_reset_rejections_for_one_thread():
    caps.mark_rejected("m-y", "anthropic", {"image"}, "t1")
    caps.mark_rejected("m-y", "anthropic", {"image"}, "t2")
    caps.reset_rejections("t1")
    assert caps.input_modalities("m-y", "anthropic", "t1") == frozenset({"text", "image", "file"})
    assert "image" not in caps.input_modalities("m-y", "anthropic", "t2")
