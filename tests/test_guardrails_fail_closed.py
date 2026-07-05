"""F19c — guardrail backends fail CLOSED when their optional deps are missing.

Once presidio / llama-cpp / spaCy move to the ``guardrails-local`` extra, a guard
can be enabled with the deps absent. That must block (with the fix command),
never wave traffic through — even if the agent set ``fail_open: true``.
"""
from __future__ import annotations

from ziro.guardrails import backends as b
from ziro.guardrails.models import LlamaGuardConfig, LocalClassifierConfig


def test_is_missing_dep_detects_chain() -> None:
    assert b._is_missing_dep(ImportError("no module")) is True
    assert b._is_missing_dep(ModuleNotFoundError("x")) is True
    # RuntimeError raised *from* an ImportError (the backends' load pattern).
    try:
        try:
            raise ImportError("llama_cpp")
        except ImportError as e:
            raise RuntimeError("install it") from e
    except RuntimeError as re:
        assert b._is_missing_dep(re) is True
    assert b._is_missing_dep(ValueError("bad config")) is False


def test_missing_dep_blocks_even_with_fail_open() -> None:
    exc: BaseException
    try:
        raise ImportError("presidio_analyzer")
    except ImportError as e:
        exc = e
    d = b._backend_load_failure(exc, fail_open=True, label="PII analyzer")
    assert d.allowed is False          # fail CLOSED despite fail_open=True
    assert d.category == "deps_missing"
    assert "guardrails-local" in d.reason


def test_runtime_error_honors_fail_open() -> None:
    d_open = b._backend_load_failure(ValueError("bad"), fail_open=True, label="Llama Guard")
    assert d_open.allowed is True      # genuine runtime error still honors fail_open
    d_closed = b._backend_load_failure(ValueError("bad"), fail_open=False, label="Llama Guard")
    assert d_closed.allowed is False


def test_local_classifier_missing_transformers_blocks(monkeypatch) -> None:
    cfg = LocalClassifierConfig(fail_open=True)
    runnable = b.LocalClassifierRunnable(cfg)

    def _boom(*a, **k):
        raise RuntimeError("install transformers") from ImportError("transformers")

    monkeypatch.setattr(runnable, "_load_pipeline", _boom)
    out = runnable.batch(["hello"])
    assert out[0].allowed is False
    assert out[0].category == "deps_missing"


def test_llama_guard_missing_llama_cpp_blocks(monkeypatch) -> None:
    cfg = LlamaGuardConfig(model_path="/nonexistent.gguf", fail_open=True)
    runnable = b.LlamaGuardRunnable(cfg)

    def _boom(*a, **k):
        raise RuntimeError("install llama-cpp-python") from ImportError("llama_cpp")

    monkeypatch.setattr(runnable, "_load_model", _boom)
    out = runnable.batch(["is this safe?"])
    assert out[0].allowed is False
    assert out[0].category == "deps_missing"
