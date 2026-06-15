from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field


class PolicyRule(BaseModel):
    name: str
    enabled: bool = True
    severity: Literal["block", "flag"] = "block"
    description: str
    refusal_message: str
    refusal_templates: list[str] = []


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


AnyBackendConfig = Annotated[
    Union[BackendConfig, LocalClassifierConfig],
    Field(discriminator="type"),
]


class PolicyConfig(BaseModel):
    version: str = "1"
    enable_input_guard: bool = True
    enable_output_guard: bool = True
    backend: AnyBackendConfig = Field(default_factory=BackendConfig)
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
