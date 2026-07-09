from typing import Annotated, Literal, Protocol, Union, runtime_checkable

from pydantic import BaseModel, Field


# --- Backend config classes (declared before PolicyRule so PolicyRule can reference AnyBackendConfig) ---

class BackendConfig(BaseModel):
    type: Literal["openai"] = "openai"
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"
    model: str = "google/gemini-2.5-flash-lite"
    temperature: float = 0.0
    max_tokens: int = 128
    max_concurrency: int = 4
    # If the backend errors (e.g. missing API key/model), fail_open=True lets the
    # text through (allowed) instead of blocking. Default False = fail closed (safe).
    fail_open: bool = False


class LocalClassifierConfig(BaseModel):
    type: Literal["local_classifier"] = "local_classifier"
    model_name: str = "protectai/deberta-v3-base-prompt-injection"
    device: str = "cpu"
    batch_size: int = 8
    injection_label: str = "INJECTION"
    threshold: float = 0.5
    # If the model can't be loaded/run, fail_open=True allows the text through
    # rather than blocking every request. Default False = fail closed (safe).
    fail_open: bool = False


class PresidioConfig(BaseModel):
    type: Literal["presidio"] = "presidio"
    languages: list[str] = ["en"]
    entities: list[str] = []   # empty = all supported entity types
    score_threshold: float = 0.5
    # If the analyzer can't be loaded (e.g. missing spaCy model), fail_open=True
    # allows the text through. Default False = fail closed (block on PII-checker error).
    fail_open: bool = False


class LlamaGuardConfig(BaseModel):
    type: Literal["llama_guard"] = "llama_guard"
    model_path: str
    n_ctx: int = 512
    n_threads: int = 4
    max_tokens: int = 32
    # Only block when a *violated* Llama Guard category code (e.g. "S1", "S9")
    # appears in this list. Empty = block on ANY unsafe verdict (legacy behaviour).
    # Scoping matters in this app: the coaching legitimately discusses depression,
    # guilt and worthlessness, so S6 (Specialized Advice) and S11 (Self-Harm) must
    # NOT be blocked on input — those route to the skill's crisis/wellbeing flow.
    block_categories: list[str] = []
    # If the GGUF model can't be loaded/run, fail_open=True allows the text through.
    # Default False = fail closed (safe).
    fail_open: bool = False


class RegexInjectionConfig(BaseModel):
    """Deterministic, zero-dependency prompt-injection detector.

    Implements the OWASP LLM Prompt Injection Prevention pattern set (as used by
    OpenRouter's regex guardrail) plus evasion detection: typoglycemia (scrambled
    middle letters), Base64/hex decoding, and character-spacing normalization.
    Runs locally with no model download and negligible latency.
    """
    type: Literal["regex_injection"] = "regex_injection"
    # Evasion detectors (all on by default).
    detect_typoglycemia: bool = True
    detect_base64: bool = True
    detect_hex: bool = True
    detect_char_spacing: bool = True
    # Minimum length of an encoded blob before we attempt to decode it (reduces
    # false positives on short incidental base64/hex-looking strings).
    min_encoded_len: int = 12
    # Optional overrides. Empty lists fall back to the built-in defaults.
    typoglycemia_targets: list[str] = []
    encoded_keywords: list[str] = []
    # Extra user-supplied case-insensitive regex patterns, appended to the built-ins.
    extra_patterns: list[str] = []


AnyBackendConfig = Annotated[
    Union[
        BackendConfig,
        LocalClassifierConfig,
        PresidioConfig,
        LlamaGuardConfig,
        RegexInjectionConfig,
    ],
    Field(discriminator="type"),
]


# --- Rule and policy models ---

class PolicyRule(BaseModel):
    name: str
    enabled: bool = True
    severity: Literal["block", "flag"] = "block"
    description: str
    refusal_message: str
    refusal_templates: list[str] = []
    backend: str  # name of a key in PolicyConfig.backends


class PolicyConfig(BaseModel):
    version: str = "1"
    enable_input_guard: bool = True
    enable_output_guard: bool = True
    backends: dict[str, AnyBackendConfig] = {}
    input_rules: list[PolicyRule] = []
    output_rules: list[PolicyRule] = []
    default_refusal_templates: list[str] = [
        "I'm unable to process that request.",
        "That request can't be handled right now.",
        "I can't help with that.",
    ]


class GuardrailDecision(BaseModel):
    allowed: bool
    reason: str
    category: str


@runtime_checkable
class GuardrailBackend(Protocol):
    """Structural contract for a guardrail backend — what ``GuardrailEvaluator``
    actually calls. Built-in backends (``make_backend``) satisfy it; SDK consumers
    implement it directly and inject instances via ``ziro.spec.Guardrails``."""

    def prepare_input(self, rule: "PolicyRule", text: str) -> object: ...

    def batch(self, inputs: list) -> "list[GuardrailDecision]": ...
