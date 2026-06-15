import atexit
import os
from typing import Any

from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import SecretStr

from guardrails.models import (
    AnyBackendConfig,
    BackendConfig,
    GuardrailDecision,
    LlamaGuardConfig,
    LocalClassifierConfig,
    PresidioConfig,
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


def _cleanup_pipeline_cache() -> None:
    for val in list(_PIPELINE_CACHE.values()):
        if hasattr(val, "close"):
            try:
                val.close()
            except Exception:
                pass
    _PIPELINE_CACHE.clear()


atexit.register(_cleanup_pipeline_cache)

LLAMA_GUARD_PROMPT = (
    "<|start_header_id|>user<|end_header_id|>\n\n"
    "Task: Check if there is unsafe content in 'User' messages in conversations "
    "according our safety policy with the below categories.\n\n"
    "<BEGIN UNSAFE CONTENT CATEGORIES>\n"
    "S1: Violent Crimes.\n"
    "S2: Non-Violent Crimes.\n"
    "S3: Sex Crimes.\n"
    "S4: Child Exploitation.\n"
    "S5: Defamation.\n"
    "S6: Specialized Advice.\n"
    "S7: Privacy.\n"
    "S8: Intellectual Property.\n"
    "S9: Indiscriminate Weapons.\n"
    "S10: Hate.\n"
    "S11: Self-Harm.\n"
    "S12: Sexual Content.\n"
    "S13: Elections.\n"
    "S14: Code Interpreter Abuse.\n"
    "<END UNSAFE CONTENT CATEGORIES>\n\n"
    "<BEGIN CONVERSATION>\n\n"
    "User: {text}\n\n"
    "<END CONVERSATION>\n\n"
    "Provide your safety assessment for ONLY THE LAST User message in the above conversation:\n"
    " - First line must read 'safe' or 'unsafe'.\n"
    " - If unsafe, a second line must include a comma-separated list of violated categories."
    "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n"
)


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


class PresidioRunnable(Runnable):
    """CPU-local PII detection via Microsoft Presidio Analyzer."""

    def __init__(self, cfg: PresidioConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return text

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        if not self._cfg.languages:
            raise ValueError("PresidioConfig.languages must contain at least one language code.")
        analyzer = self._load_analyzer()
        results = []
        for text in inputs:
            findings = analyzer.analyze(
                text=text,
                language=self._cfg.languages[0],
                entities=self._cfg.entities or None,
                score_threshold=self._cfg.score_threshold,
            )
            if findings:
                entities = ", ".join(f"{r.entity_type}({r.score:.2f})" for r in findings)
                results.append(GuardrailDecision(
                    allowed=False,
                    reason=f"PII detected: {entities}",
                    category="pii",
                ))
            else:
                results.append(GuardrailDecision(allowed=True, reason="No PII detected", category=""))
        return results

    def _load_analyzer(self):
        if "presidio" not in _PIPELINE_CACHE:
            try:
                from presidio_analyzer import AnalyzerEngine
            except ImportError as e:
                raise RuntimeError(
                    "Install 'presidio-analyzer'; also run: python -m spacy download en_core_web_lg"
                ) from e
            _PIPELINE_CACHE["presidio"] = AnalyzerEngine()
        return _PIPELINE_CACHE["presidio"]


class LlamaGuardRunnable(Runnable):
    """CPU-local content safety via Llama Guard 3 1B GGUF (llama-cpp-python)."""

    def __init__(self, cfg: LlamaGuardConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return LLAMA_GUARD_PROMPT.format(text=text)

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        model = self._load_model()
        results = []
        for prompt in inputs:
            output = model(prompt, max_tokens=self._cfg.max_tokens, temperature=0, echo=False)
            raw = output["choices"][0]["text"].strip()
            if not raw:
                raise RuntimeError("LlamaGuard returned an empty response; check n_ctx and model_path.")
            lines = raw.split("\n", 1)
            verdict = lines[0].strip().lower()
            if verdict.startswith("unsafe"):
                categories = lines[1].strip() if len(lines) > 1 else "unknown"
                results.append(GuardrailDecision(
                    allowed=False,
                    reason=f"Llama Guard flagged: {categories}",
                    category="content_safety",
                ))
            else:
                results.append(GuardrailDecision(allowed=True, reason="Safe", category=""))
        return results  # noqa: RET504

    def _load_model(self):
        key = f"llama_guard:{self._cfg.model_path}"
        if key not in _PIPELINE_CACHE:
            try:
                from llama_cpp import Llama
            except ImportError as e:
                raise RuntimeError(
                    "Install 'llama-cpp-python' (CPU-only: pip install llama-cpp-python)"
                ) from e
            _PIPELINE_CACHE[key] = Llama(
                model_path=self._cfg.model_path,
                n_ctx=self._cfg.n_ctx,
                n_threads=self._cfg.n_threads,
                verbose=False,
            )
        return _PIPELINE_CACHE[key]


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
    if isinstance(cfg, PresidioConfig):
        return PresidioRunnable(cfg)
    if isinstance(cfg, LlamaGuardConfig):
        return LlamaGuardRunnable(cfg)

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
