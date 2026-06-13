from typing import Literal

from pydantic import BaseModel


class PolicyRule(BaseModel):
    name: str
    enabled: bool = True
    severity: Literal["block", "flag"] = "block"
    description: str
    refusal_message: str


class BackendConfig(BaseModel):
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"
    model: str = "google/gemini-2.5-flash-lite"
    temperature: float = 0.0
    max_tokens: int = 128


class PolicyConfig(BaseModel):
    version: str = "1"
    enable_input_guard: bool = True
    enable_output_guard: bool = True
    backend: BackendConfig = BackendConfig()
    input_rules: list[PolicyRule] = []
    output_rules: list[PolicyRule] = []


class GuardrailDecision(BaseModel):
    allowed: bool
    reason: str
    category: str
