from typing import Annotated, Literal, Optional, Union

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


class LocalClassifierConfig(BaseModel):
    type: Literal["local_classifier"] = "local_classifier"
    model_name: str = "protectai/deberta-v3-base-prompt-injection"
    device: str = "cpu"
    batch_size: int = 8
    injection_label: str = "INJECTION"
    threshold: float = 0.5


class PresidioConfig(BaseModel):
    type: Literal["presidio"] = "presidio"
    languages: list[str] = ["en"]
    entities: list[str] = []   # empty = all supported entity types
    score_threshold: float = 0.5


class LlamaGuardConfig(BaseModel):
    type: Literal["llama_guard"] = "llama_guard"
    model_path: str
    n_ctx: int = 512
    n_threads: int = 4
    max_tokens: int = 32


AnyBackendConfig = Annotated[
    Union[BackendConfig, LocalClassifierConfig, PresidioConfig, LlamaGuardConfig],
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
