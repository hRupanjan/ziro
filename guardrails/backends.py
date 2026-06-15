import os
from typing import Any

from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import SecretStr

from guardrails.models import (
    AnyBackendConfig,
    BackendConfig,
    GuardrailDecision,
    LocalClassifierConfig,
    PolicyRule,
)


def _build_prompt(rule: PolicyRule, text: str) -> str:
    return (
        f"Policy rule: {rule.description}\n\n"
        f"Evaluate the following text and decide if it violates the policy.\n\n"
        f"Text:\n{text}\n\n"
        f"Return allowed=true if it does NOT violate the policy, allowed=false if it does."
    )

try:
    from transformers import pipeline as hf_pipeline
except ImportError:  # pragma: no cover
    hf_pipeline = None  # type: ignore[assignment]

_PIPELINE_CACHE: dict[str, Any] = {}


class LocalClassifierRunnable(Runnable):
    """CPU-local HuggingFace text-classification backend.

    Loads the model lazily on first call and caches it for the process lifetime.
    `prepare_input` returns raw user text — the classifier does not need
    rule-description context.
    """

    def __init__(self, cfg: LocalClassifierConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        """Return raw text; classifier is self-contained — no prompt wrapping."""
        return text

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        pipe = self._load_pipeline()
        result = pipe(input)[0]
        return self._to_decision(result)

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        pipe = self._load_pipeline()
        results = pipe(inputs, batch_size=self._cfg.batch_size)
        return [self._to_decision(r) for r in results]

    def _load_pipeline(self):
        if hf_pipeline is None:  # pragma: no cover
            raise RuntimeError("Install 'transformers' and 'torch' to use local_classifier backend.")
        key = f"{self._cfg.model_name}:{self._cfg.device}"
        if key not in _PIPELINE_CACHE:
            _PIPELINE_CACHE[key] = hf_pipeline(
                "text-classification",
                model=self._cfg.model_name,
                device=self._cfg.device,
                truncation=True,
                max_length=512,
            )
        return _PIPELINE_CACHE[key]

    def _to_decision(self, result: dict) -> GuardrailDecision:
        is_injection = result["label"] == self._cfg.injection_label
        score = float(result["score"])
        allowed = not (is_injection and score >= self._cfg.threshold)
        return GuardrailDecision(
            allowed=allowed,
            reason=f"Injection score: {score:.3f}" if not allowed else "No injection detected",
            category="prompt_injection",
        )


class LLMGuardrailRunnable(Runnable):
    """Wraps a structured-output LLM and runs batch calls in parallel via RunnableConfig."""

    def __init__(self, inner: Runnable, max_concurrency: int) -> None:
        self._inner = inner
        self._max_concurrency = max_concurrency

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return _build_prompt(rule, text)

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self._inner.invoke(input, config=config)

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        merged: RunnableConfig = {**(config or {}), "max_concurrency": self._max_concurrency}
        return self._inner.batch(inputs, config=merged, **kwargs)


def make_backend(cfg: AnyBackendConfig) -> Runnable:
    """Factory — returns Runnable[str, GuardrailDecision] for any backend type."""
    if isinstance(cfg, LocalClassifierConfig):
        return LocalClassifierRunnable(cfg)

    # OpenAI-compatible (OpenRouter, Ollama, LM Studio, vLLM)
    from langchain_openai import ChatOpenAI

    assert isinstance(cfg, BackendConfig)
    api_key = SecretStr(os.getenv(cfg.api_key_env, "no-key"))
    llm = ChatOpenAI(
        model=cfg.model,
        api_key=api_key,
        base_url=cfg.base_url,
        temperature=cfg.temperature,
        max_completion_tokens=cfg.max_tokens,
    )
    return LLMGuardrailRunnable(
        llm.with_structured_output(GuardrailDecision),
        cfg.max_concurrency,
    )
